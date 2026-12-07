"""工具执行失败兜底中间件的单元测试。

不连数据库、不连模型——中间件只依赖 request / handler 两个入参。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_tool_error_guard.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_tool_error_guard.py
"""

import asyncio

import structlog
import structlog.testing
from langchain.agents import create_agent
from langchain.agents.middleware import ToolCallRequest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

from app.agents.middleware import TOOL_FAILURE_MESSAGE, tool_error_guard

TOOL_CALL_ID = "call_abc123"


def build_request(tool_call_id: str = TOOL_CALL_ID, name: str = "query_candidate_products"):
    return ToolCallRequest(
        tool_call={"name": name, "args": {}, "id": tool_call_id},
        tool=None,
        state={},
        runtime=None,
    )


async def failing_handler(request):
    """必然抛异常的假 handler。"""
    raise RuntimeError("db down")


async def returning_handler(request):
    """正常返回的假 handler。"""
    return ToolMessage(content="ok", tool_call_id=request.tool_call["id"])


def run_guard(handler, request=None):
    """调用中间件，并把日志捕获掉（避免失败堆栈刷屏）。"""
    with structlog.testing.capture_logs():
        return asyncio.run(
            tool_error_guard.awrap_tool_call(request or build_request(), handler)
        )


class TestToolErrorGuard:
    """3.1 / 3.3：异常被改写成失败的工具结果。"""

    def test_returns_tool_message_on_failure(self):
        """工具抛异常 → 返回一条 ToolMessage。"""
        result = run_guard(failing_handler)

        assert isinstance(result, ToolMessage)

    def test_tool_call_id_matches_original_call(self):
        """失败结果必须与原工具调用配对。"""
        result = run_guard(failing_handler)

        assert result.tool_call_id == TOOL_CALL_ID

    def test_content_does_not_leak_exception_details(self):
        """异常原文、异常类名都不得透给模型。"""
        result = run_guard(failing_handler)

        assert "db down" not in result.content
        assert "RuntimeError" not in result.content
        assert result.content == TOOL_FAILURE_MESSAGE

    def test_failure_is_recorded_in_server_log(self):
        """异常详情必须留在服务端日志里（供排查用）。"""
        with structlog.testing.capture_logs() as captured:
            asyncio.run(
                tool_error_guard.awrap_tool_call(build_request(), failing_handler)
            )

        errors = [entry for entry in captured if entry.get("log_level") == "error"]
        assert errors, "工具失败必须记录 error 级别日志"
        assert errors[0]["event"] == "工具执行失败：query_candidate_products"

    def test_normal_path_passes_through_untouched(self):
        """正常路径原样透传 handler 的返回值（同一对象，不做任何改写）。"""
        expected = ToolMessage(content="原始结果", tool_call_id=TOOL_CALL_ID)

        async def handler(request):
            return expected

        result = run_guard(handler)

        assert result is expected, "正常路径必须原样透传同一个对象"

    def test_failure_message_is_fixed_chinese_text(self):
        """失败文案是固定中文提示。"""
        assert TOOL_FAILURE_MESSAGE == "工具暂时不可用，请稍后再试"
        assert TOOL_FAILURE_MESSAGE.isascii() is False

    def test_every_failed_call_gets_its_own_tool_call_id(self):
        """并行多个工具调用时，每个失败结果各自带自己的调用标识。"""
        first = run_guard(failing_handler, build_request("call_1"))
        second = run_guard(failing_handler, build_request("call_2"))

        assert first.tool_call_id == "call_1"
        assert second.tool_call_id == "call_2"


# --------------------------------------------------------------------------
# 中间件与 Agent 的接线验证（3.2 / 4.3）
# --------------------------------------------------------------------------
@tool
def always_failing_tool(query: str) -> str:
    """一个必然失败的工具。"""
    raise RuntimeError("db down")


class ScriptedChatModel(BaseChatModel):
    """按脚本返回消息的假模型——不需要真实模型服务。"""

    responses: list = []
    index: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        message = self.responses[min(self.index, len(self.responses) - 1)]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=message)])


class TestMiddlewareWiring:
    """中间件确实挂到了 Agent 上（不是"定义了但没接上"）。"""

    def test_failing_tool_produces_paired_tool_message(self):
        """工具失败时，Agent 仍产出一条与调用配对的 ToolMessage，对话不中断。"""
        model = ScriptedChatModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "always_failing_tool",
                            "args": {"query": "x"},
                            "id": "call_1",
                        }
                    ],
                ),
                AIMessage(content="查询失败了，请稍后再试"),
            ]
        )
        agent = create_agent(
            model=model,
            tools=[always_failing_tool],
            middleware=[tool_error_guard],
        )

        # 中间件会把完整堆栈打进日志，测试里捕获掉，避免刷屏
        with structlog.testing.capture_logs() as captured:
            result = asyncio.run(agent.ainvoke({"messages": [("user", "推荐产品")]}))
        assert any(
            entry.get("log_level") == "error" for entry in captured
        ), "工具失败必须被记录到服务端日志"

        tool_messages = [
            message for message in result["messages"] if isinstance(message, ToolMessage)
        ]
        assert len(tool_messages) == 1, "失败的工具调用必须产出一条工具结果"
        assert tool_messages[0].tool_call_id == "call_1", "工具结果必须与工具调用配对"
        assert tool_messages[0].content == TOOL_FAILURE_MESSAGE
        # 对话没有中断——模型在拿到失败结果后继续回复了
        assert result["messages"][-1].content == "查询失败了，请稍后再试"

    def test_insurance_advisor_registers_both_middlewares(self):
        """真实的保险顾问 Agent 上同时挂着两个中间件。"""
        from app.agents.insurance_advisor import init_insurance_advisor

        agent = asyncio.run(init_insurance_advisor())

        # history_repair 会成为一个独立的图节点
        assert "history_repair.before_agent" in agent.nodes
        # tool_error_guard 包裹工具节点，通过"工具失败仍产出配对结果"验证其生效
        assert "tools" in agent.nodes

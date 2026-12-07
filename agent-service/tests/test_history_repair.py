"""对话历史自愈的单元测试。

覆盖两件事：
1.纯函数 `detect_orphan_messages` 能准确识别两类非法消息；
2.中间件 `history_repair` 把识别结果转成 `add_messages` 能识别的状态更新，
   且删除/改写都不打乱其余消息的相对顺序。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_history_repair.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_history_repair.py
"""

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    RemoveMessage,
    ToolMessage,
)
from langgraph.graph.message import add_messages

from app.agents.history import detect_orphan_messages
from app.agents.middleware import history_repair


def ai_with_calls(message_id: str, text: str = "", tool_call_ids: list[str] | None = None):
    """构造一条带 tool_calls 的助手消息。"""
    tool_calls = [
        {"name": "query_candidate_products", "args": {}, "id": call_id}
        for call_id in (tool_call_ids or [])
    ]
    return AIMessage(
        content=text,
        id=message_id,
        tool_calls=tool_calls,
    )


def tool_result(message_id: str, tool_call_id: str):
    return ToolMessage(content="结果", id=message_id, tool_call_id=tool_call_id)


def call_history_repair(messages: list):
    """调用 before_agent 钩子，返回状态更新（或 None）。"""
    return history_repair.before_agent({"messages": messages}, None)


class TestDetectOrphanMessages:
    """4.1：孤儿消息识别。"""

    def test_normal_history_returns_nothing(self):
        """每条工具调用都有对应结果 → 不动任何消息。"""
        messages = [
            HumanMessage(content="推荐保险产品", id="m1"),
            ai_with_calls("m2", tool_call_ids=["c1"]),
            tool_result("m3", "c1"),
            AIMessage(content="推荐这款", id="m4"),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert delete_ids == []
        assert rewrite_messages == []

    def test_orphan_ai_with_text_is_rewritten(self):
        """孤儿助手消息（有文本）→ 改写，不删除。"""
        messages = [
            HumanMessage(content="推荐保险产品", id="m1"),
            ai_with_calls("m2", text="我先查一下产品", tool_call_ids=["c1"]),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert delete_ids == []
        assert len(rewrite_messages) == 1
        assert rewrite_messages[0].id == "m2"
        assert rewrite_messages[0].text == "我先查一下产品"

    def test_orphan_ai_without_text_is_deleted(self):
        """孤儿助手消息（无文本）→ 删除。"""
        messages = [
            HumanMessage(content="推荐保险产品", id="m1"),
            ai_with_calls("m2", tool_call_ids=["c1"]),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert delete_ids == ["m2"]
        assert rewrite_messages == []

    def test_orphan_tool_message_is_deleted(self):
        """没有对应工具调用的工具结果 → 删除。"""
        messages = [
            HumanMessage(content="你好", id="m1"),
            AIMessage(content="你好呀", id="m2"),
            tool_result("m3", "c_unknown"),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert delete_ids == ["m3"]
        assert rewrite_messages == []

    def test_partially_answered_tool_call_is_orphan(self):
        """多个工具调用只回来一个结果 → 该助手消息仍是孤儿。

        它被删除后，原本挂在它下面的那条工具结果也失去了配对的工具调用，
        因此同样要删掉——否则历史里会留下"有工具结果、无工具调用"的非法序列。
        """
        messages = [
            ai_with_calls("m2", tool_call_ids=["c1", "c2"]),
            tool_result("m3", "c1"),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert "m2" in delete_ids
        assert "m3" in delete_ids
        assert rewrite_messages == []

    def test_tool_result_of_rewritten_ai_message_is_also_removed(self):
        """助手消息被改写后，它下面的工具结果也成了孤儿。"""
        messages = [
            ai_with_calls("m2", text="查一下", tool_call_ids=["c1", "c2"]),
            tool_result("m3", "c1"),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert rewrite_messages[0].id == "m2"
        assert delete_ids == ["m3"]

    def test_multiple_orphan_ai_messages_are_all_detected(self):
        """多条孤儿消息要一次全部识别出来。"""
        messages = [
            ai_with_calls("m1", text="有文本", tool_call_ids=["c1"]),
            ai_with_calls("m2", tool_call_ids=["c2"]),
        ]

        delete_ids, rewrite_messages = detect_orphan_messages(messages)

        assert delete_ids == ["m2"]
        assert [message.id for message in rewrite_messages] == ["m1"]


class TestHistoryRepairMiddleware:
    """4.2：中间件把识别结果转成状态更新。"""

    def test_normal_history_produces_no_update(self):
        """历史合法 → 不做任何修改。"""
        messages = [
            HumanMessage(content="推荐保险产品", id="m1"),
            ai_with_calls("m2", tool_call_ids=["c1"]),
            tool_result("m3", "c1"),
        ]

        assert call_history_repair(messages) is None

    def test_orphan_ai_is_replaced_by_same_id_text_message(self):
        """孤儿助手消息 → 同 id 的纯文本 AIMessage，tool_calls 为空。"""
        messages = [
            HumanMessage(content="推荐保险产品", id="m1"),
            ai_with_calls("m2", text="我先查一下产品", tool_call_ids=["c1"]),
        ]

        update = call_history_repair(messages)

        assert update is not None
        replaced = update["messages"][0]
        assert isinstance(replaced, AIMessage)
        assert replaced.id == "m2"
        assert replaced.text == "我先查一下产品"
        assert not replaced.tool_calls

    def test_orphan_ai_without_text_is_removed(self):
        """孤儿助手消息（无文本）→ RemoveMessage。"""
        messages = [
            HumanMessage(content="推荐保险产品", id="m1"),
            ai_with_calls("m2", tool_call_ids=["c1"]),
        ]

        update = call_history_repair(messages)

        assert update is not None
        removed = update["messages"][0]
        assert isinstance(removed, RemoveMessage)
        assert removed.id == "m2"

    def test_orphan_tool_message_is_removed(self):
        """孤儿工具结果 → RemoveMessage。"""
        messages = [
            AIMessage(content="你好呀", id="m2"),
            tool_result("m3", "c_unknown"),
        ]

        update = call_history_repair(messages)

        assert update is not None
        removed = update["messages"][0]
        assert isinstance(removed, RemoveMessage)
        assert removed.id == "m3"


class TestAddMessagesReducerBehaviour:
    """4.3：验证"删除不改顺序"这条前提。"""

    def test_remove_message_keeps_relative_order(self):
        """RemoveMessage 只删目标消息，其余消息相对顺序不变。"""
        history = [
            HumanMessage(content="第一个问题", id="m1"),
            AIMessage(content="第一个回答", id="m2"),
            HumanMessage(content="第二个问题", id="m3"),
        ]

        merged = add_messages(history, [RemoveMessage(id="m2")])

        assert len(merged) == 2
        assert [message.id for message in merged] == ["m1", "m3"]

    def test_same_id_replacement_keeps_position(self):
        """同 id 覆盖保留原位置。"""
        history = [
            HumanMessage(content="问题", id="m1"),
            ai_with_calls("m2", text="原文", tool_call_ids=["c1"]),
            AIMessage(content="结尾", id="m3"),
        ]

        merged = add_messages(
            history,
            [AIMessage(content="我先查一下产品", id="m2")],
        )

        assert len(merged) == 3
        assert [message.id for message in merged] == ["m1", "m2", "m3"]
        assert merged[1].text == "我先查一下产品"
        assert not merged[1].tool_calls

    def test_repair_update_applied_to_real_history(self):
        """把中间件的输出喂给 add_messages，结果合法且顺序不变。"""
        history = [
            HumanMessage(content="第一个问题", id="m1"),
            ai_with_calls("m2", text="我先查一下", tool_call_ids=["c1"]),
            AIMessage(content="第一个回答", id="m3"),
        ]

        update = call_history_repair(history)
        assert update is not None
        merged = add_messages(history, update["messages"])

        assert len(merged) == 3
        assert [message.id for message in merged] == ["m1", "m2", "m3"]
        assert not merged[1].tool_calls
        # 修复后不存在"有工具调用却没结果"的助手消息
        for message in merged:
            if isinstance(message, AIMessage):
                assert not message.tool_calls

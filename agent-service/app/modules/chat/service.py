import json
import uuid
from uuid import UUID

from fastapi.sse import ServerSentEvent
from langchain.messages import HumanMessage
from langchain_core.messages import AIMessage
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.error_contract import INTERNAL_ERROR_CODE
from app.common.thread_id import normalize_thread_id, thread_config
from app.core.exceptions import BusinessException, SystemException
from app.core.logging import get_logger
from app.core.messages import INTERNAL_ERROR_MESSAGE, SYSTEM_ERROR_MESSAGE
from app.infra.langfuse import (
    current_trace_id,
    get_callback_handler,
    observe,
)
from app.modules.chat_thread.repository import ChatThreadRepository
from app.observability.chat import chat_input, chat_trace_attributes
from app.modules.chat_thread.exceptions import ChatThreadNotFoundException
from .schema import ChatRequest
from ...agents.schemas import InsuranceAgentContext

logger = get_logger(__name__)

# 流内错误事件的契约（与 REST 错误响应同构）：
#   event: error
#   data: {"code": "<错误码>", "message": "<对客文案>"}
#
# **为什么错误码取自异常的归类结果，而不是写死的字面量：**
# 系统异常明明带着 SYSTEM_ERROR，到了 SSE 侧却变成 INTERNAL_ERROR，
# 监控按错误码聚合直接失真。所以这里一律读 `e.code`。
#
# **为什么不再补发一条 `event: message`：**
# 那会让前端把错误渲染成一个"外观与正常助手回复无异"的聊天气泡，
# 用户分不清"这是回答"还是"这是故障"。错误必须与助手回复在表现上可区分。
#
# **为什么错误文案取自 app/core/messages.py：**
# 对客文案的唯一事实来源，保证同一个失败原因在 REST 路径与 SSE 路径说同一句话。


class ChatService:

    def __init__(
        self,
        session: AsyncSession,
        agent: CompiledStateGraph,
        chat_request: ChatRequest | None = None,
    ):
        self.agent = agent
        self.repository = ChatThreadRepository(session)
        # 本轮请求体：由路由的依赖注入带入（响应开始之前就要校验会话可见性）
        self.chat_request = chat_request

    async def ensure_thread_visible(self, user_id: int, thread_id: str) -> str:
        """校验当前会话对当前用户可见，返回规范 thread_id；不可见时抛业务异常。

        **为什么这一步必须在响应开始之前做：**
        SSE 的响应头在第一个数据块之前就发出去了。一旦头已发出，
        就再也无法用 HTTP 状态码表达"会话不存在"——异常只会变成一个断掉的流，
        前端连错误码都拿不到（历史查询 / 删除 / 重命名三个入口不受影响，
        因为它们不是流式响应）。所以路由层先校验，再开始流。

        **为什么非法格式按"不存在"处理：**
        会话 ID 来自客户端，可能是任意字符串；chat_threads.id 是 UUID 列，
        非法格式直接丢给数据库查会在 asyncpg 层抛类型错误（500）。
        先归一：解析不了就是"查不到"，与其它三个入口的处理完全一致。

        刻意**不区分**"不存在"与"不属于你"，与其它三个入口保持一致。
        """
        try:
            thread_id_str = normalize_thread_id(thread_id)
        except ValueError as e:
            logger.warning(
                "会话 ID 不是合法 UUID，按不存在处理", thread_id=thread_id, reason=str(e)
            )
            raise ChatThreadNotFoundException() from e

        chat_thread = await self.repository.required_owner(user_id, UUID(thread_id_str))
        if not chat_thread:
            raise ChatThreadNotFoundException()
        return thread_id_str

    @observe(
        name="chat",
        input_extractor=chat_input,
        trace_attributes=chat_trace_attributes,
    )
    async def chat_stream(self, user_id: int, request: ChatRequest):
        """实现Agent流式对话的函数"""

        # 注意：会话归属校验已在路由层完成（见 ensure_thread_visible），
        # 这里不再重复查库 —— 流一旦开始，就再也没有机会表达"会话不存在"。

        # 1.组织消息
        _input = {"messages": [HumanMessage(request.message)]}

        # 3.组织config，实现会话记忆
        #    thread_id 交给会话记忆层必须是字符串（Checkpointer 的 thread_id 是 TEXT 主键），
        #    这里统一由 thread_config 归一，request.thread_id（UUID 对象）不再直接进 LangGraph。
        #    追踪用的会话标识（归一后的 thread_id）由观测采集策略算，见 app/observability/chat.py。
        config = thread_config(request.thread_id)

        context = InsuranceAgentContext(user_id=user_id)

        #    LangChain 侧的自动埋点（Agent 执行、其内部的 LLM 生成与工具调用）
        #    靠这个 handler 挂到 config 上。追踪未启用时它是 None —— 此时
        #    **不传 callbacks**，绝不用空列表去影响 LangChain 的行为。
        callback_handler = get_callback_handler()
        run_config = dict(config)
        if callback_handler is not None:
            run_config["callbacks"] = [callback_handler]

        # 4.调用Agent
        # 注意：SSE 的响应头在第一个数据块之前就发出去了，
        # 这里如果直接抛异常，前端只会拿到一个断掉的流，什么提示都看不到。
        # 所以模型/服务异常统一在这里兜住，转成一条用户看得懂的提示。
        # 建流和迭代都可能报错（前者是建流/配置阶段，后者是模型调用阶段），要一起包住。
        #
        # 根观测点由 `@observe` 装饰器开在**这个异步生成器**上：一轮对话 =
        # 一条追踪记录，观测点覆盖「建流 + 迭代取事件」整段，耗时有意义。
        # **不用 FastAPI 中间件开根观测点**——SSE 场景下中间件的 `call_next`
        # 在响应头发出后就返回了，观测点会在流开始前就结束。
        #
        # 入参摘要与 trace 级字段（用户 / 会话 / 环境 / 标签）由装饰器按
        # `app/observability/chat.py` 的采集策略写入——业务代码里一行观测
        # 调用都没有。
        try:
            stream = await self.agent.astream_events(
                _input,
                run_config,
                context=context,
                version="v3"
            )

            # 5.返回结果
            async for event in stream:
                method = event['method']
                # 判断事件类型，可以是messages、interrupts等等
                if method == 'messages':
                    data = event['params']['data'][0]
                    if isinstance(data, AIMessage):
                        yield ServerSentEvent(data=data.text, event="message")
                    elif data.get('delta') and data['delta'].get('text'):
                        yield ServerSentEvent(data=data['delta'].get('text'), event="message")
        except BusinessException as e:
            # 流内业务异常：必须携带它自己的业务错误码，
            # 否则用户的错会被说成"服务器内部错误"。
            logger.exception("业务异常，结束本轮流式响应")
            yield ServerSentEvent(
                data=json.dumps({"code": e.code, "message": e.message}, ensure_ascii=False),
                event="error",
            )
        except SystemException as e:
            # 系统异常（模型挂了、依赖挂了……）：真实原因已由底层打过堆栈，这里只补上下文
            logger.exception("系统异常，结束本轮流式响应")
            # 错误码取自异常自身（SYSTEM_ERROR），文案取系统异常的固定对客文案，
            # 与 REST 路径逐字一致。
            #
            # **已分类的故障不附带 trace_id**：业务异常与系统异常的错误码
            # 已经足够定位，前端也不必多解析一个它用不上的字段。
            yield ServerSentEvent(
                data=json.dumps({"code": e.code, "message": SYSTEM_ERROR_MESSAGE}, ensure_ascii=False),
                event="error",
            )
        except Exception:
            # 兜底：任何未预料的异常都不能让前端拿到断流
            logger.exception("对话流异常中断")
            # 未预期异常额外附带错误编号：优先取当前追踪记录的 id
            #（用户报障时能直接在 Langfuse UI 里搜到那一次请求），
            # 取不到则回退为本地生成的关联 id。
            yield ServerSentEvent(
                data=json.dumps(
                    {
                        "code": INTERNAL_ERROR_CODE,
                        "message": INTERNAL_ERROR_MESSAGE,
                        "trace_id": current_trace_id() or uuid.uuid4().hex,
                    },
                    ensure_ascii=False,
                ),
                event="error",
            )

        yield ServerSentEvent(data="END", event="done")

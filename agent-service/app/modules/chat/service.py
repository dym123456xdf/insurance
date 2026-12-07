import json

from fastapi.sse import ServerSentEvent
from langchain.messages import HumanMessage
from langchain_core.messages import AIMessage
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.thread_id import thread_config
from app.core.exceptions import SystemException
from app.core.logging import get_logger
from app.modules.chat_thread.repository import ChatThreadRepository
from app.modules.chat_thread.exceptions import ChatThreadNotFoundException
from .schema import ChatRequest
from ...agents.schemas import InsuranceAgentContext

logger = get_logger(__name__)

# 模型/服务异常时给用户看的话术。
# 刻意不把异常原文（如 401 鉴权失败详情）透给前端，只给一句友好的提示，
# 真实原因留在服务端日志里。
SERVICE_ERROR_MESSAGE = "智能助手暂时开小差了，请稍后再试~"


class ChatService:

    def __init__(self, session: AsyncSession, agent: CompiledStateGraph):
        self.agent = agent
        self.repository = ChatThreadRepository(session)

    async def chat_stream(self, user_id: int, request: ChatRequest):
        """实现Agent流式对话的函数"""

        # 1.校验，判断当前thread_id是否属于当前用户
        chat_thread = await self.repository.required_owner(user_id, request.thread_id)
        if not chat_thread:
            # 指定会话不属于当前用户
            raise ChatThreadNotFoundException()

        # 2.组织消息
        _input = {"messages": [HumanMessage(request.message)]}

        # 3.组织config，实现会话记忆
        #    thread_id 交给会话记忆层必须是字符串（Checkpointer 的 thread_id 是 TEXT 主键），
        #    这里统一由 thread_config 归一，request.thread_id（UUID 对象）不再直接进 LangGraph。
        config = thread_config(request.thread_id)

        context = InsuranceAgentContext(user_id=user_id)

        # 4.调用Agent
        # 注意：SSE 的响应头在第一个数据块之前就发出去了，
        # 这里如果直接抛异常，前端只会拿到一个断掉的流，什么提示都看不到。
        # 所以模型/服务异常统一在这里兜住，转成一条用户看得懂的提示。
        # 建流和迭代都可能报错（前者是建流/配置阶段，后者是模型调用阶段），要一起包住。
        try:
            stream = await self.agent.astream_events(
                _input,
                config,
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
        except SystemException as e:
            # 系统异常（模型挂了、依赖挂了……）：真实原因已由底层打过堆栈，这里只补上下文
            logger.exception("系统异常，结束本轮流式响应")
            # error 事件带结构化错误码，供前端做统一处理
            yield ServerSentEvent(
                data=json.dumps({"code": e.code, "message": SERVICE_ERROR_MESSAGE}, ensure_ascii=False),
                event="error",
            )
            # message 事件让当前前端也能直接把这句话显示在聊天气泡里
            yield ServerSentEvent(data=SERVICE_ERROR_MESSAGE, event="message")
        except Exception:
            # 兜底：任何未预料的异常都不能让前端拿到断流
            logger.exception("对话流异常中断")
            yield ServerSentEvent(
                data=json.dumps({"code": "INTERNAL_ERROR", "message": SERVICE_ERROR_MESSAGE}, ensure_ascii=False),
                event="error",
            )
            yield ServerSentEvent(data=SERVICE_ERROR_MESSAGE, event="message")

        yield ServerSentEvent(data="END", event="done")

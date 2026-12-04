from uuid import UUID

from langchain_core.messages import HumanMessage, AIMessage
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import SystemException
from app.core.logging import get_logger
from app.infra.errors import INFRASTRUCTURE_ERRORS

from .exceptions import ChatThreadNotFoundException
from .repository import ChatThreadRepository
from .models import ChatThread
from .schemas import ChatHistoryResponse, ChatMessageResponse

logger = get_logger(__name__)

class ChatThreadService:
    """业务层：会话的增删改查 + 历史消息查询"""

    def __init__(self, session: AsyncSession, agent: CompiledStateGraph):
        self.session = session
        self.repository = ChatThreadRepository(session)
        # LangGraph 编译后的图，用于读写会话状态（历史消息存在 checkpointer 里）
        self.agent = agent

    # 用上下文管理，开启事务，运行完成，自动commit，出现异常，自动rollback
    async def add(self, user_id: int , title: str) -> ChatThread:
        async with self.session.begin():
            # 创建对象，对象 映射 到数据库 一条数据
            chat_thread = ChatThread(user_id = user_id, title = title)
            # 新增对象，就是插入一条数据
            await self.repository.add(chat_thread)

            return chat_thread

    # 查询当前用户的所有会话
    async def list_by_user(self, user_id: int):
        return await self.repository.list_by_user_id(user_id)

    # 校验会话存在且属于当前用户，不满足就抛业务异常
    async def _require_owned_thread(self, user_id: int, thread_id: str) -> ChatThread:
        """校验会话存在且属于当前用户，返回会话对象。

        thread_id 来自 URL 路径，客户端可能传任意字符串；
        而 chat_threads.id 是 UUID 列，非法格式直接丢给数据库查，
        会在 asyncpg 层抛类型错误，最终变成 500 + traceback。
        所以先在业务层把 ID 解析成 UUID：解析不了就是"查不到"，
        记一条 warning 日志留痕，再按业务异常抛出去。

        日志和异常各管一件事：
        - 日志给后端排查用（谁在什么时候传了非法 ID）；
        - 异常给客户端用（拿到规范的 400 错误响应体，而不是一个空结果）。
        """
        try:
            uuid_id = UUID(thread_id)
        except ValueError as e:
            logger.warning("会话 ID 不是合法 UUID，按不存在处理", thread_id=thread_id, reason=str(e))
            raise ChatThreadNotFoundException() from e

        chat_thread = await self.repository.required_owner(user_id, uuid_id)
        if not chat_thread:
            # raise: 就是指扔出去一个异常，代码会立刻终止，结束运行，把异常扔给调用者
            raise ChatThreadNotFoundException()
        return chat_thread

    # 删除会话，同时删除该会话的历史消息
    async def remove(self, user_id: int, id: str):
        async with self.session.begin():
            # 1.查询会话，校验会话是否属于当前用户
            chat_thread = await self._require_owned_thread(user_id, id)
            # 2.删除会话的历史消息（State的所有的快照）
            #    checkpointer 用的是 psycopg 连接池，不走 SQLAlchemy，
            #    所以 get_session 里的收敛兜不住这里的失败。
            #    历史消息存储不可用 = "依赖挂了"，要在调用点显式收敛成系统异常（503），
            #    否则会漏到全局兜底变成 500，对前端和监控来说两回事。
            try:
                await self.agent.checkpointer.adelete_thread(id)
            except INFRASTRUCTURE_ERRORS as e:
                logger.exception("删除会话历史消息失败", thread_id=id)
                raise SystemException(cause=e) from e
            # 3.删除会话
            await self.repository.delete(chat_thread)

    # 重命名会话标题
    async def rename(self, user_id: int , id: str, title: str):
        async with self.session.begin():
            # 1.查询会话，校验会话是否属于当前用户
            chat_thread = await self._require_owned_thread(user_id, id)
            # 2.修改标题，并返回刷新后的最新数据
            return await self.repository.update_title(chat_thread, title)

    # 查询指定会话的历史消息
    async def get_chat_history(self, user_id: int, thread_id: str):
        # 1.校验当前会话是否属于当前用户
        chat_thread = await self._require_owned_thread(user_id, thread_id)
        # 2.查询会话历史：按 thread_id 从 checkpointer 里取出状态快照
        config = {"configurable": {"thread_id": thread_id}}
        state_snapshot = await self.agent.aget_state(config)

        # 3.封装历史消息
        messages = []
        for message in state_snapshot.values.get('messages', []):
            # 判断类型，决定role
            if isinstance(message, HumanMessage):
                role = "user"
            elif isinstance(message, AIMessage):
                role = "assistant"
            else:
                # 工具消息、系统消息等不返回给前端
                continue

            # 空内容（如空的 tool 消息）跳过
            if message.text:
                messages.append(ChatMessageResponse(role=role, content=message.text))


        return ChatHistoryResponse(
            thread_id = thread_id,
            messages = messages
        )

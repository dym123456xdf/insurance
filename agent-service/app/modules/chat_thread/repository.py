from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import ChatThread


class ChatThreadRepository:
    """数据访问层：只负责读写数据库，不含业务逻辑"""

    def __init__(self, session:AsyncSession):
        self.session = session

    # 加入会话（真正的 INSERT 由事务提交时触发）
    async def add(self, chat_thread: ChatThread):
        self.session.add(chat_thread)

    # 根据user_id查询会话，按最近更新排序
    async def list_by_user_id(self, user_id: int):
        threads = await self.session.scalars(
            # SELECT * FROM chat_threads WHERE user_id = 1 ORDER BY update_at DESC
            select(ChatThread)
            .where(ChatThread.user_id == user_id)
            .order_by(
                # 最近更新的排最前，其次按创建时间倒序
                ChatThread.updated_at.desc(),
                ChatThread.created_at.desc()
            )
        )
        # 返回列表
        return threads.all()

    # 删除会话
    async def delete(self, chat_thread: ChatThread):
        await self.session.delete(chat_thread)

    # 更新会话标题，并返回刷新后的最新对象
    async def update_title(self, chat_thread: ChatThread, title: str) -> ChatThread:
        # 1.修改标题
        chat_thread.title = title
        # 2.刷新数据：flush 把变更同步给数据库，refresh 再回读最新值
        await self.session.flush()
        await self.session.refresh(chat_thread)
        # 3.返回最新对象
        return chat_thread

    # 校验指定会话是否属于指定用户，查不到返回 None
    # id 传 UUID 对象而不是字符串：chat_threads.id 是 UUID 列，
    # 字符串会在 asyncpg 层抛类型错误（500 + traceback）。
    # ID 格式是否合法由业务层判断，这里只负责查库。
    async def required_owner(self, user_id: int, id: UUID) -> ChatThread | None:
        return await self.session.scalar(
            # SELECT * FROM chat_threads WHERE user_id = 1 AND id = '32'
            select(ChatThread)
            .where(ChatThread.id == id, ChatThread.user_id == user_id)
        )
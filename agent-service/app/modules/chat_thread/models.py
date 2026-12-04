from uuid import UUID, uuid4

from sqlalchemy import BigInteger, String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin, UpdateAtMixin


class ChatThread(Base, CreateAtMixin, UpdateAtMixin):
    """客服会话"""

    __tablename__ = "chat_threads"

    # 主键，UUID 类型，插入时自动生成
    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    # 归属用户 ID，用于数据隔离
    user_id: Mapped[int] = mapped_column(BigInteger)
    # 会话标题，最长 200 字符，可重命名
    title: Mapped[str] = mapped_column(
        String(200),
        # Python 层默认值：ORM 插入时若未赋 title，自动填 "新会话"
        default="新会话",
        # 数据库层默认值：建表时生成 DEFAULT '新会话'，绕过 ORM 直接写库也生效
        server_default="新会话",
    )
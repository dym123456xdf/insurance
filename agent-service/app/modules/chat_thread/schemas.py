from datetime import datetime
from uuid import UUID

from pydantic import Field, field_validator, BaseModel


class ChatThreadCreate(BaseModel):
    """创建会话请求"""

    # 会话标题，长度 1~200
    title: str = Field(default="新会话", min_length=1, max_length=200)

    # 入库前先去掉首尾空格，避免存进 " " 这种脏数据
    @field_validator("title", mode="before")
    @classmethod
    def normalize_title(cls, value: str) -> str:
        return value.strip()

class ChatThreadResponse(BaseModel):
    """会话响应"""

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime

from typing import Literal


class ChatMessageResponse(BaseModel):
    """历史消息"""

    # 消息角色：user=用户提问，assistant=AI 回复
    role: Literal["user", "assistant"]
    content: str


class ChatHistoryResponse(BaseModel):
    """会话历史响应"""

    thread_id: UUID
    messages: list[ChatMessageResponse]
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from .schemas import *
from .service import ChatThreadService

# 会话管理路由，统一前缀 /api/v1/chat-threads
router = APIRouter(prefix="/api/v1/chat-threads", tags=["会话管理的接口"])


# 依赖注入：拿到数据库会话 + 全局单例 agent，组装出 Service
def get_service(
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    agent = request.app.state.agent
    return ChatThreadService(session, agent)


# 创建会话，POST /api/v1/chat-threads
@router.post("", response_model=ChatThreadResponse)
async def create_chat_thread(
    request: ChatThreadCreate,
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: ChatThreadService = Depends(get_service),
):
    """创建会话"""

    return await service.add(user_id, request.title)


# 查询当前用户的会话列表，GET /api/v1/chat-threads
@router.get("", response_model=list[ChatThreadResponse])
async def list_by_user(
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: ChatThreadService = Depends(get_service),
):
    """查询会话列表"""

    return await service.list_by_user(user_id)


# 删除会话（连同历史消息），DELETE /api/v1/chat-threads/{thread_id}
@router.delete("/{thread_id}", status_code=204)
async def remove(
    thread_id: str,
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: ChatThreadService = Depends(get_service),
):
    """删除会话"""

    await service.remove(user_id, thread_id)


# 重命名会话，PATCH /api/v1/chat-threads/{thread_id}
@router.patch("/{thread_id}", response_model=ChatThreadResponse)
async def rename(
    thread_id: str,
    request: ChatThreadCreate,
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: ChatThreadService = Depends(get_service),
):
    """重命名会话"""

    return await service.rename(user_id, thread_id, request.title)

# 查询会话历史消息，GET /api/v1/chat-threads/{thread_id}/messages
@router.get("/{thread_id}/messages", response_model=ChatHistoryResponse)
async def rename(
    thread_id: str,
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: ChatThreadService = Depends(get_service),
):
    """查询当前用户的指定会话"""

    return await service.get_chat_history(user_id, thread_id)

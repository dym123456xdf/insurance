from typing import Annotated

from sqlalchemy.ext.asyncio import AsyncSession

from fastapi import APIRouter, Depends, Header, Request
from fastapi.sse import EventSourceResponse
from app.infra.database import get_session
from .schema import ChatRequest
from .service import ChatService

router = APIRouter(prefix="/api/v1/chat", tags=["与AI对话接口"])


async def get_chat_service(
    request: Request,
    body: ChatRequest,
    user_id: Annotated[int, Header(alias="x-user-id")],
    session: AsyncSession = Depends(get_session),
) -> ChatService:
    """组装 ChatService，并在**响应开始之前**完成会话可见性校验。

    **为什么校验放在依赖里而不是路由函数体里：**
    SSE 路由必须写成 async generator（FastAPI 的 SSE 支持据此接管响应），
    而生成器函数体要等到第一次迭代才执行 —— 那时响应头已经发出，
    "会话不存在"就再也无法用 HTTP 状态码表达，只能变成一个断掉的流
    （前端连错误码都拿不到）。依赖注入在路由函数之前执行，
    异常还能被全局 handler 翻译成 404 + CHAT_THREAD_NOT_FOUND。

    请求体也声明在这里（而不是路由函数里）：FastAPI 的请求体只能声明一次，
    声明两处会被当成"多个 body 字段"而把请求体包一层，破坏接口契约。
    """
    agent = request.app.state.agent
    service = ChatService(session, agent, body)
    # 会话不可见（不存在 / 不属于当前用户 / ID 非法）→ 404 + CHAT_THREAD_NOT_FOUND，
    # 与历史查询、历史删除、重命名三个入口完全一致。
    await service.ensure_thread_visible(user_id, body.thread_id)
    return service

# sse两步走：
# 1.响应类型response_class=EventSourceResponse，标记响应格式是event_stream格式
# 2.返回值必须用 ServerSentEvent 包装

@router.post("", response_class=EventSourceResponse)
async def chat(
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: ChatService=Depends(get_chat_service)
):
    # Generator, 用yield不断生成内容，形成动态列表
    async for sse in service.chat_stream(user_id, service.chat_request):
        yield sse

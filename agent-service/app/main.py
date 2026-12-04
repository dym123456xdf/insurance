"""FastAPI 应用入口：负责应用组装与资源生命周期管理。

三个设计原则：

1. **轻依赖在顶层，重依赖在启动期。**
   `app.agents` / `app.rag` 在 import 时就会创建 Milvus 客户端、加载嵌入模型，
   所以它们统一放到 lifespan 里导入——单纯 `import app.main`（跑单测、写脚本）
   不会误连外部服务。

2. **资源的开与关用 AsyncExitStack 配对。**
   谁后打开谁先关闭；中途初始化失败时，已经打开的资源也会按逆序自动回收，
   不会出现"池没开就去关"的脏操作，也不会让某个关闭异常掩盖真正的启动失败原因。

3. **路由注册统一收口。**
   所有 router 都在 `create_app()` 里注册，模块自身不依赖外部传入的 app 实例。
"""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.core.logging import configure_logging, get_logger

# 初始化日志系统
configure_logging(settings.logging.level)

logger = get_logger(__name__)

# 跨域白名单：前端开发服务器地址
CORS_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：启动时准备资源，关闭时按创建顺序的逆序释放。

    资源创建顺序：RAG(Milvus 客户端，import 时创建) → 业务库 → Checkpointer → Agent；
    释放顺序由 AsyncExitStack 保证为其逆序：Checkpointer → 业务库 → RAG。
    """
    logger.info("应用启动中", app_name=settings.app.name)

    # 重依赖延迟到启动期导入：app.rag 在 import 时就会创建 Milvus 客户端
    from app.agents.orchestrator import init_insurance_agent
    from app.infra.checkpointer import close_checkpointer, init_checkpointer
    from app.infra.database import check_database, close_database
    from app.rag import close_rag

    async with AsyncExitStack() as stack:
        # Milvus 客户端在 import 阶段就已经建好，先登记释放回调，
        # 这样后面任何一步失败都能把它回收掉，不至于泄漏连接
        stack.callback(close_rag)

        try:
            # 1.业务库：探活，确认连得上再对外服务
            await check_database()
            stack.push_async_callback(close_database)

            # 2.Checkpointer：LangGraph 会话记忆的快照存储（独立连接池）
            checkpointer = await init_checkpointer()
            stack.push_async_callback(close_checkpointer)

            # 3.Agent：全局单例，挂到 app.state 上供所有请求共享
            app.state.agent = await init_insurance_agent(checkpointer)
            app.state.checkpointer = checkpointer
        except Exception:
            # 启动失败：已打开的资源由 AsyncExitStack 逆序回收，这里只负责把原因说清楚
            logger.exception("应用启动失败")
            raise

        logger.info("应用启动完成", agent_ready=True)

        try:
            yield
        finally:
            # 收到关闭信号后先打日志，随后栈退出时按逆序释放资源
            logger.info("应用关闭中")


def create_app() -> FastAPI:
    """组装应用：中间件、异常处理、路由注册。

    抽成工厂函数的原因：测试里可以多次调用，拿到互相隔离的 app 实例，
    不会共享全局状态。
    """
    app = FastAPI(
        title=settings.app.name,
        debug=settings.app.debug,
        lifespan=lifespan,
    )

    # CORS 配置，解决前后端分离部署的跨域问题
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", summary="健康检测接口")
    async def health_check() -> dict[str, str]:
        # 健康检查是高频探针，只在 DEBUG 级别打印，避免刷屏
        logger.debug("执行健康检查")
        return {"status": "ok"}

    # 统一业务异常出口：把 ApplicationError 翻译成规范的错误响应
    @app.exception_handler(ApplicationError)
    async def handle_application_error(
        request: Request, exc: ApplicationError
    ) -> JSONResponse:
        logger.error(
            "处理业务异常",
            path=request.url.path,
            code=exc.code,
            message=exc.message,
        )
        return JSONResponse(
            status_code=exc.status_code,  # http状态码
            content={
                "code": exc.code,  # 错误码， error_code
                "message": exc.message,  # 错误消息，error_message
            },
        )

    # 路由注册：放在 app 创建之后，且统一在这里收口
    from app.modules.chat.router import router as chat_router
    from app.modules.chat_thread.router import router as chat_thread_router
    from app.modules.product.router import router as product_router

    app.include_router(chat_router)
    app.include_router(chat_thread_router)
    app.include_router(product_router)

    return app


app = create_app()


def run() -> None:
    """本地启动入口：uvicorn 跑 app.main:app。"""
    import sys

    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=settings.app.host,
        port=settings.app.port,
        reload=False,
        # Windows 下 asyncio 默认的 ProactorEventLoop 与 psycopg 不兼容，改用 Selector
        loop="asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
    )


if __name__ == "__main__":
    run()

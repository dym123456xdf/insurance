"""AI 智能客服服务入口。

启动方式：
    python -m app.main              # 直接启动
    uvicorn app.main:app --reload  # 开发热重载
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

# 兼容 `python app/main.py` 直接运行：把项目根目录补进 sys.path。
# 必须放在所有 app.* 导入之前，否则直接运行会报 ModuleNotFoundError: No module named 'app'
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.core.logging import configure_logging, get_logger
from app.infra.database import check_database, close_database
from app.modules.chat_thread.router import router as chat_thread_router
from app.modules.product.router import router as product_router

# 先配置日志再进入业务流程，保证启动/关闭阶段的结构化日志能正常输出
configure_logging(settings.logging.level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动时探活数据库，关闭时释放连接池。"""
    # Starlette 会把 app 实例作为位置参数传进来，此形参不能删
    logger.info("应用启动中...", app_name=settings.app.name, port=settings.app.port)
    try:
        await check_database()  # 探活失败直接中断启动，避免带病对外服务
        # TODO 待接入：在这里构建全局 Agent（编译 LangGraph + Postgres Checkpointer），
        # 挂到 app.state.agent 上，chat_thread 模块的依赖注入才能拿到它
        yield
    finally:
        logger.info("应用关闭中...")
        await close_database()


app = FastAPI(
    title=settings.app.name,
    debug=settings.app.debug,
    lifespan=lifespan,
)

# 创建 app 后统一注册路由：新增模块只需往这里加一行
for business_router in (product_router, chat_thread_router):
    app.include_router(business_router)


# ---------------------------------------------------------------------------
# 全局异常处理：保证前端拿到的错误结构永远一致
# ---------------------------------------------------------------------------
@app.exception_handler(ApplicationError)
async def handle_business_error(request: Request, exc: ApplicationError) -> JSONResponse:
    """业务异常统一出口。

    状态码、错误码、提示信息全部从异常对象上取（继承自 ApplicationError 的类属性），
    所以以后新增业务异常只要继承 ApplicationError 即可，这里一行都不用改。
    Starlette 会沿异常类型的 MRO 逐级查找处理器，所以子类异常同样能命中。
    """
    logger.warning(
        "业务异常",
        path=request.url.path,
        status_code=exc.status_code,
        # 错误码
        code=exc.code,
        # 错误信息
        detail=exc.message,
    )
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.message},
    )


@app.exception_handler(Exception)
async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    """兜底处理器：未预期的异常统一返回 500，堆栈只进日志、不外泄给前端。

    注意：APP_DEBUG=true 时 Starlette 会用自带的调试页（纯文本堆栈）代替这里的响应，
    这是框架行为，本处理器只在生产（debug=false）下生效。
    """
    # exc_info=True 让 structlog 把当前异常堆栈一起打进日志
    logger.error("未处理的异常", path=request.url.path, exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"code": "INTERNAL_SERVER_ERROR", "message": "服务器内部错误"},
    )


@app.get("/health", summary="健康检测接口", tags=["系统"])
async def health_check() -> dict[str, str]:
    """存活探针：仅表示进程正常，不校验数据库。"""
    # 用 debug 级别：健康探针是高频调用（K8s 默认每 10s 一次），
    # 打 INFO 会把日志刷满，真正的业务异常反而被淹没
    logger.debug("执行健康检查")
    return {"status": "ok"}


if __name__ == "__main__":
    # 直接传 app 对象，避免 uvicorn 二次导入 app.main 导致引擎/连接池重复创建
    uvicorn.run(
        app,
        host=settings.app.host,
        port=settings.app.port,
        log_config=None,  # 沿用 app.core.logging 的配置，不被 uvicorn 覆盖
    )

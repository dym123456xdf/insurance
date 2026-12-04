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

if __package__ in (None, ""):  # 兼容 `python app/main.py`，补上项目根路径
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn
from fastapi import FastAPI

from app.core.config import settings
from app.core.logging import configure_logging, get_logger
from app.infra.database import check_database, close_database
from app.modules.chat_thread.router import router as chat_thread_router
from app.modules.product.router import router as product_router

# 日志先于业务模块初始化，保证启动阶段也能打出结构化日志
configure_logging(settings.logging.level)
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动时探活数据库，关闭时释放连接池。"""
    # Starlette 会把 app 实例作为位置参数传进来，此形参不能删
    logger.info("应用启动中...", app_name=settings.app.name, port=settings.app.port)
    try:
        await check_database()  # 探活失败直接中断启动，避免带病对外服务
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

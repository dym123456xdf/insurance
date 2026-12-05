"""健康检查路由。

与 chat / chat_thread / product 同构：每个业务模块一个 router，
统一在 `app/modules/routers.py` 里汇总，由组装根遍历注册。
"""

from fastapi import APIRouter

from app.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/health", tags=["健康检测接口"])


@router.get("", summary="健康检测接口")
async def health_check() -> dict[str, str]:
    # 健康检查是高频探针，只在 DEBUG 级别打印，避免刷屏
    logger.debug("执行健康检查")
    return {"status": "ok"}

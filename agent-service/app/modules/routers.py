"""业务路由聚合表。

**新增业务模块只需在这里追加一行**——组装根（`app.main.create_app`）遍历
`ROUTERS` 统一注册，不需要知道任何具体模块的存在。

注意：本模块在 import 时会拉起全部业务 router 的 import 链，
这条链是轻的（只依赖 sqlalchemy / langchain_core），不会触发 Milvus
或模型客户端的创建——那些重依赖统一延迟到 `app.lifecycle` 的启动期。
"""

from fastapi import APIRouter

from app.modules.chat.router import router as chat_router
from app.modules.chat_thread.router import router as chat_thread_router
from app.modules.health.router import router as health_router
from app.modules.insurance_plan.router import router as insurance_plan_router
from app.modules.product.router import router as product_router

ROUTERS: tuple[APIRouter, ...] = (
    chat_router,
    chat_thread_router,
    product_router,
    insurance_plan_router,
    health_router,
)

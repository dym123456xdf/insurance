from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from app.modules.product.schemas import ProductResponse
from app.modules.product.service import ProductService

# 产品模块路由：所有接口统一挂在 /api/v1/products 前缀下
router = APIRouter(prefix="/api/v1/products", tags=["产品管理的相关接口"])


# 依赖注入：为每个请求创建带数据库会话的业务层实例
async def get_product_service(
    session: AsyncSession = Depends(get_session),
) -> ProductService:
    return ProductService(session)


# 查询产品列表；category 为可选的品类过滤条件
@router.get("", response_model=list[ProductResponse])
async def list_products(
    category: str | None = None,
    service: ProductService = Depends(get_product_service),
) -> list[ProductResponse]:
    return await service.list_products(category)

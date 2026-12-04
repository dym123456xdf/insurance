from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product.models import Product
from app.modules.product.repository import ProductRepository


class ProductService:
    """产品业务层，负责编排仓储层的查询并向上层返回结果"""

    def __init__(self, session: AsyncSession):
        # 由外部（依赖注入）传入的异步数据库会话
        self.session = session
        # 基于同一个 session 创建仓储实例，仓储负责真正执行 SQL
        self.repository = ProductRepository(session)

    async def list_products(
            self,
            category: str | None = None,
    ) -> list[Product]:
        """查询产品列表，不传分类则返回全部在售产品"""
        # 业务层只做编排，具体查询交给仓储层实现
        return await self.repository.find_by_category(category)

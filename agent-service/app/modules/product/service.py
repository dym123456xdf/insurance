from decimal import Decimal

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

    async def list_candidates(
            self,
            categories: list[str],
            premium_budget: Decimal | None = None,
            limit_per_category: int = 5,
    ) -> list[Product]:
        """查询可用于推荐的候选产品列表。

        premium_budget 是用户在对话中表达的保费预算（年缴），它是**保费上限**：
        只返回产品自身的**最低年缴保费** `<=` 该预算的产品（即 `min_premium <= premium_budget`）。
        不传则不按保费过滤。categories 为空表示不筛任何险种，返回空列表。
        """
        # 业务层只做编排，具体查询交给仓储层实现
        return await self.repository.find_candidates(
            categories,
            premium_budget,
            limit_per_category,
        )

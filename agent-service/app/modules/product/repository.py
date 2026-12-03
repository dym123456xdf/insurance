from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product.models import Product


class ProductRepository:
    """产品数据仓储，负责封装对 products 表的数据库操作"""

    def __init__(self, session: AsyncSession):
        # 由外部（依赖注入）传入的异步数据库会话
        self.session = session

    async def find_by_category(
        self,
        category: str | None = None,
    ) -> list[Product]:
        """按分类查询在售产品列表，不传分类则返回全部在售产品"""
        # 1.组装查询条件
        # 1.1.默认只查询active状态的产品
        conditions = [Product.status == "active"]
        # 1.2.如果有category，则添加category过滤
        if category:
            conditions.append(Product.category == category)

        # 2.查询产品列表
        # scalars：只取结果中的第一列（Product 对象），相当于 select 中的单实体查询
        products = await self.session.scalars(
            select(Product)
            .where(*conditions)
            .order_by(Product.id.asc())
        )
        # 3.一次性取出全部结果并返回
        return products.all()

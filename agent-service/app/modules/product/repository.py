from decimal import Decimal

from sqlalchemy import func, select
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

    async def find_candidates(
        self,
        categories: list[str],
        premium_budget: Decimal | None = None,
        limit_per_category: int = 5,
    ) -> list[Product]:
        """查询可用于推荐的候选产品列表。

        过滤规则：
        1.只查在售（status='active'）产品；
        2.险种必须落在 categories 集合内；
        3.给了 premium_budget（用户在对话中表达的保费预算，即**保费上限**）时，
          产品自身的最低年缴保费必须有值且 `<=` premium_budget；
          没给则不按保费过滤。

        比较的是产品自身的**最低年缴保费（起售保费）**，不是保费区间的上限。

        每个险种最多返回 limit_per_category 条，截断在 SQL 层用窗口函数完成
        （row_number() OVER (PARTITION BY category ORDER BY min_premium ASC NULLS LAST, id ASC)），
        排序键与截断键保持一致，避免"截断规则"和"排序规则"在两处漂移。
        """
        # 1.空险种集合直接短路返回，不查库
        if not categories:
            return []

        # 2.组装"排名"子查询：按险种分组，用窗口函数给每个险种内的产品编号
        ranked = select(
            Product.id,
            func.row_number()
            .over(
                partition_by=Product.category,
                order_by=(
                    Product.min_premium.asc().nulls_last(),
                    Product.id.asc(),
                ),
            )
            .label("rn"),
        ).where(
            Product.status == "active",
            Product.category.in_(categories),
        )
        # 2.1.给了保费上限时，追加"最低保费有值且不超过上限"的条件
        #     （NULL 的产品无法验证是否落在预算内，宁可不给推荐也不给错推荐）
        if premium_budget is not None:
            ranked = ranked.where(
                Product.min_premium.is_not(None),
                Product.min_premium <= premium_budget,
            )

        # 3.外层再 join 回完整产品行，只保留每个险种的前 limit_per_category 条
        ranked_sq = ranked.subquery()
        statement = (
            select(Product)
            .join(ranked_sq, ranked_sq.c.id == Product.id)
            .where(ranked_sq.c.rn <= limit_per_category)
            .order_by(
                Product.min_premium.asc().nulls_last(),
                Product.id.asc(),
            )
        )

        # 4.查询并一次性取出全部结果
        products = await self.session.scalars(statement)
        return products.all()

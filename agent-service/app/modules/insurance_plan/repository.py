"""保险方案的仓储层——**SQL 只出现在这一层**。

业务规则（校验、编排）在 service 层，本层只负责把数据取回来 / 写回去。
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.insurance_plan.models import InsurancePlan, InsurancePlanItem
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.product.models import Product


def sort_plan_items(items: list[InsurancePlanItemCreate]) -> list[InsurancePlanItemCreate]:
    """按模型给出的方案项顺序重排：priority 升序，相同值保持原始先后。

    落库顺序与返回给模型的摘要顺序必须一致，所以这条规则只写一处，
    仓储层与业务层都调用它（见 design.md 的 D7）。
    """
    return [
        item
        for _, item in sorted(
            enumerate(items),
            key=lambda pair: (pair[1].priority, pair[0]),
        )
    ]


@dataclass(frozen=True)
class InsurancePlanItemView:
    """方案项 + 从 `products` 表派生出来的产品信息（读取接口用）。

    方案项表里只存 `product_id`，产品名称、险种、保险公司这些**事实**
    在读取时 join 出来，永远不落一份副本，也永远不会被模型污染。
    """

    item: InsurancePlanItem
    product: Product


class InsurancePlanRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_products_by_ids(self, product_ids: list[int]) -> dict[int, Product]:
        """按 ID 批量取产品，返回 {产品标识: 产品}。

        刻意**不过滤在售状态**：校验要区分"产品不存在"和"产品已下架"，
        两种情况给模型的纠错提示完全不同，所以两种都得取回来再判
        （见 design.md 的 D4）。

        ID 列表为空时直接短路返回空字典，不查库。
        """
        # 1.空 ID 集合直接短路，不查库
        if not product_ids:
            return {}

        # 2.一次 IN 查询取回全部产品（含已下架）
        statement = select(Product).where(Product.id.in_(product_ids))
        products = await self.session.scalars(statement)

        # 3.按产品标识建索引返回
        return {product.id: product for product in products.all()}

    async def create(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlan:
        """保存方案与全部方案项。

        方案与方案项在**同一个 session 的同一事务**里写入（这里只 add + flush，
        提交由 service 统一做），失败不留半份数据。
        """
        # 1.按模型给出的方案项顺序重排：priority 升序，相同值保持原始先后
        ordered_items = sort_plan_items(data.items)

        # 2.方案总年缴预算 = 各方案项分配预算之和；一项都没汇总到就落空值
        item_budgets = [
            item.annual_premium_budget
            for item in data.items
            if item.annual_premium_budget is not None
        ]
        total_budget = (
            sum(item_budgets, Decimal("0"))
            if item_budgets
            else None
        )

        # 3.保存方案本体（flush 之后才有 id，供方案项引用）
        plan = InsurancePlan(
            user_id=user_id,
            plan_name=data.plan_name,
            summary=data.summary,
            insured_profile=data.insured_profile.model_dump(mode="json"),
            annual_premium_budget=total_budget,
        )
        self.session.add(plan)
        await self.session.flush()

        # 4.保存方案项，展示顺序归一化为 1..N 的连续序号
        plan_items = [
            InsurancePlanItem(
                plan_id=plan.id,
                product_id=item.product_id,
                priority=index,
                recommendation_reason=item.recommendation_reason,
                annual_premium_budget=item.annual_premium_budget,
            )
            for index, item in enumerate(ordered_items, start=1)
        ]
        self.session.add_all(plan_items)
        await self.session.flush()
        return plan

    async def find_plan_with_items(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> tuple[InsurancePlan | None, list[InsurancePlanItemView]]:
        """按 id + user_id 读方案及其方案项。

        归属校验**写进查询条件**：查不到即"不存在或不属于该用户"，两者不区分。
        方案项一次性取出（join `products` 带出产品信息），按展示顺序升序排列。
        """
        statement = (
            select(InsurancePlan, InsurancePlanItem, Product)
            .select_from(InsurancePlan)
            .outerjoin(
                InsurancePlanItem,
                InsurancePlanItem.plan_id == InsurancePlan.id,
            )
            .outerjoin(
                Product,
                Product.id == InsurancePlanItem.product_id,
            )
            .where(
                InsurancePlan.id == plan_id,
                InsurancePlan.user_id == user_id,
            )
            .order_by(InsurancePlanItem.priority.asc())
        )
        result = await self.session.execute(statement)
        rows = result.all()

        # 1.一行都没有 → 方案不存在或不属于该用户
        if not rows:
            return None, []

        # 2.方案本体取第一行（同一方案在多行里重复出现，取哪一行都一样）
        plan = rows[0][0]

        # 3.方案项按展示顺序升序；方案没有方案项时那一行的 item 为空，跳过
        item_views = [
            InsurancePlanItemView(item=row[1], product=row[2])
            for row in rows
            if row[1] is not None
        ]
        return plan, item_views

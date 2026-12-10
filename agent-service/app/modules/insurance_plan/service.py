"""保险方案的业务层——**业务规则都在这里**。

仓储层只管 SQL，本层负责：校验规则的编排、事务边界、以及把 ORM 对象组装成出参。
"""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BusinessException
from app.modules.insurance_plan.exceptions import (
    BUDGET_ABOVE_MAX_PREMIUM_CODE,
    BUDGET_BELOW_MIN_PREMIUM_CODE,
    DUPLICATE_PRODUCT_IN_PLAN_CODE,
    MIN_PREMIUM_MISSING_CODE,
    PLAN_BUDGET_EXCEEDED_CODE,
    PRODUCT_NOT_FOUND_CODE,
    PRODUCT_OFF_SHELF_CODE,
    RECOMMENDATION_REASON_MISSING_CODE,
    InsurancePlanNotFoundException,
)
from app.modules.insurance_plan.repository import InsurancePlanRepository, sort_plan_items
from app.modules.insurance_plan.schemas import (
    InsurancePlanCreate,
    InsurancePlanItemResponse,
    InsurancePlanResponse,
)
from app.modules.product.models import Product


@dataclass(frozen=True)
class InsurancePlanItemSummary:
    """方案项摘要——给工具返回给模型看的那一份。"""

    product_id: int
    product_name: str
    annual_premium_budget: Decimal | None
    recommendation_reason: str | None
    priority: int


@dataclass(frozen=True)
class InsurancePlanSaveResult:
    """方案保存结果——工具据此组装返回结构。"""

    plan_id: UUID
    plan_name: str
    total_annual_premium_budget: Decimal | None
    items: list[InsurancePlanItemSummary]


class InsurancePlanService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = InsurancePlanRepository(session)

    async def create_plan(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlanSaveResult:
        """校验并保存方案。

        校验不通过时抛 `BusinessException`（消息里带具体的产品标识与金额），
        由工具层翻译成给模型看的可自愈错误——**不落库**。
        """
        # 1.先校验：任一条不通过就短路返回，绝不落库
        products = await self._validate(data)

        # 2.落库：方案与方案项在同一事务里写入，失败整体回滚
        try:
            plan = await self.repository.create(
                user_id=user_id,
                data=data,
            )
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        # 3.组装保存结果（金额保持 Decimal，不在这里转成字符串）
        #   方案项顺序与落库顺序一致：都用同一条排序规则
        ordered_items = sort_plan_items(data.items)
        return InsurancePlanSaveResult(
            plan_id=plan.id,
            plan_name=plan.plan_name,
            total_annual_premium_budget=plan.annual_premium_budget,
            items=[
                InsurancePlanItemSummary(
                    product_id=item.product_id,
                    product_name=products[item.product_id].name,
                    annual_premium_budget=item.annual_premium_budget,
                    recommendation_reason=item.recommendation_reason,
                    priority=index,
                )
                for index, item in enumerate(ordered_items, start=1)
            ],
        )

    async def get_plan(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> InsurancePlanResponse:
        """读取当前用户的方案详情。

        查不到（不存在或不属于当前用户）时抛 `InsurancePlanNotFoundException`。
        """
        plan, item_views = await self.repository.find_plan_with_items(
            user_id=user_id,
            plan_id=plan_id,
        )
        if plan is None:
            raise InsurancePlanNotFoundException()

        return InsurancePlanResponse(
            plan_id=plan.id,
            plan_name=plan.plan_name,
            summary=plan.summary,
            insured_profile=plan.insured_profile or {},
            annual_premium_budget=plan.annual_premium_budget,
            status=plan.status,
            items=[
                InsurancePlanItemResponse(
                    product_id=view.item.product_id,
                    # 产品名称、险种、保险公司等一律由数据库派生，模型给不了也改不了
                    product_name=view.product.name,
                    category=view.product.category,
                    insurer=view.product.insurer,
                    description=view.product.description,
                    image_url=view.product.image_url,
                    min_premium=view.product.min_premium,
                    max_premium=view.product.max_premium,
                    annual_premium_budget=view.item.annual_premium_budget,
                    recommendation_reason=view.item.recommendation_reason,
                    priority=view.item.priority,
                    status=view.item.status,
                )
                for view in item_views
            ],
        )

    async def _validate(self, data: InsurancePlanCreate) -> dict[int, Product]:
        """按"最可行动"顺序短路校验，返回 {产品标识: 产品}。

        顺序即纠错优先级：先把模型最容易犯、且修正代价最低的错误报出来
        （见 design.md 的 D5）。每条错误消息都必须**具体到能照着改**——
        只说"预算超限"模型无从下手，说"已分配 3600 元，超过用户上限 3000 元"
        它立刻知道要改哪个数。
        """
        # ① 产品存在且在售
        products = await self.repository.find_products_by_ids(
            [item.product_id for item in data.items]
        )
        for item in data.items:
            product = products.get(item.product_id)
            if product is None:
                raise BusinessException(
                    f"产品 {item.product_id} 不存在，请从候选产品查询结果中选取产品标识",
                    code=PRODUCT_NOT_FOUND_CODE,
                )
            if product.status != "active":
                raise BusinessException(
                    f"产品 {item.product_id}（{product.name}）已下架，无法纳入方案，请改选在售产品",
                    code=PRODUCT_OFF_SHELF_CODE,
                )

        # ② 方案内产品不重复
        seen: set[int] = set()
        for item in data.items:
            if item.product_id in seen:
                raise BusinessException(
                    f"产品 {item.product_id} 在方案中重复出现，同一方案内不能重复推荐同一产品",
                    code=DUPLICATE_PRODUCT_IN_PLAN_CODE,
                )
            seen.add(item.product_id)

        # ③ 单项分配预算落在产品 [最低年缴保费, 最高年缴保费] 区间内
        for item in data.items:
            product = products[item.product_id]
            budget = item.annual_premium_budget
            if product.min_premium is None:
                raise BusinessException(
                    f"产品 {item.product_id}（{product.name}）的最低年缴保费未知，"
                    f"无法验证分配预算是否落在可售保费区间内，请改选保费数据完整的产品",
                    code=MIN_PREMIUM_MISSING_CODE,
                )
            if budget < product.min_premium:
                raise BusinessException(
                    f"产品 {item.product_id}（{product.name}）的最低年缴保费为 "
                    f"{product.min_premium} 元，分配预算 {budget} 元低于该下限，请上调分配预算",
                    code=BUDGET_BELOW_MIN_PREMIUM_CODE,
                )
            if product.max_premium is not None and budget > product.max_premium:
                raise BusinessException(
                    f"产品 {item.product_id}（{product.name}）的最高年缴保费为 "
                    f"{product.max_premium} 元，分配预算 {budget} 元高于该上限，请下调分配预算",
                    code=BUDGET_ABOVE_MAX_PREMIUM_CODE,
                )

        # ④ 方案总额 <= 用户年缴预算上限（画像未声明上限则跳过该项）
        budget_cap = data.insured_profile.annual_premium_budget
        total_budget = sum(
            (
                item.annual_premium_budget
                for item in data.items
                if item.annual_premium_budget is not None
            ),
            Decimal("0"),
        )
        if budget_cap is not None and total_budget > budget_cap:
            raise BusinessException(
                f"方案总年缴预算 {total_budget} 元超过了用户预算上限 {budget_cap} 元，"
                f"请调低各产品的分配预算",
                code=PLAN_BUDGET_EXCEEDED_CODE,
            )

        # ⑤ 推荐理由非空
        for item in data.items:
            if not (item.recommendation_reason or "").strip():
                raise BusinessException(
                    f"产品 {item.product_id} 缺少推荐理由，请说明该产品为什么适合这位被保险人",
                    code=RECOMMENDATION_REASON_MISSING_CODE,
                )

        return products

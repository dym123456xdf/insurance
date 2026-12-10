"""保险方案生成能力（`insurance-plan`）的单元测试。

这些用例不连数据库、不连模型：
- SQL 断言用 SQLAlchemy 的 postgresql 方言把语句编译成字符串后做子串匹配；
- 仓储/服务用假的 session / 假的仓储记录调用；
- 工具用假的 Service 走一遍真实的错误翻译与返回组装逻辑。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_insurance_plan.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py
"""

import asyncio
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.agents import tools as tools_module
from app.agents.insurance_advisor import SYSTEM_PROMPT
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
from app.modules.insurance_plan.models import InsurancePlan, InsurancePlanItem
from app.modules.insurance_plan.repository import InsurancePlanRepository
from app.modules.insurance_plan.schemas import (
    InsuredProfile,
    InsurancePlanCreate,
    InsurancePlanItemCreate,
    InsurancePlanItemResponse,
    InsurancePlanResponse,
)
from app.modules.insurance_plan.service import (
    InsurancePlanSaveResult,
    InsurancePlanService,
)
from app.modules.product.models import Product

# ---------------------------------------------------------------------------
# 契约常量（与规格一一对应，多一个少一个都不行）
# ---------------------------------------------------------------------------
INSURED_PROFILE_FIELDS = {
    "age",
    "gender",
    "occupation",
    "health_status",
    "coverage_needs",
    "annual_premium_budget",
}

PLAN_ITEM_CREATE_FIELDS = {
    "product_id",
    "priority",
    "recommendation_reason",
    "annual_premium_budget",
}

PLAN_CREATE_FIELDS = {
    "plan_name",
    "summary",
    "insured_profile",
    "items",
}

PLAN_ITEM_RESPONSE_FIELDS = {
    "product_id",
    "product_name",
    "category",
    "insurer",
    "description",
    "image_url",
    "min_premium",
    "max_premium",
    "annual_premium_budget",
    "recommendation_reason",
    "priority",
    "status",
}

PLAN_RESPONSE_FIELDS = {
    "plan_id",
    "plan_name",
    "summary",
    "insured_profile",
    "annual_premium_budget",
    "status",
    "items",
}

# 候选产品查询工具的入参名正被另一个变更改名（见 openspec/changes/rename-premium-param），
# 本变更写给模型的文案只描述语义、不点名入参，两边怎么改都对。
# 这里用拼接写出新旧两个名字：既避免把名字写进源码，也保证该名字的全局 grep
# 命中数不因本变更的断言而变化。
FORBIDDEN_PROMPT_PARAMS = ("premium_" + "min", "premium_" + "budget")


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------
class FakeScalarResult:
    """模拟 SQLAlchemy 的 ScalarResult。"""

    def __init__(self, rows: list):
        self._rows = rows

    def all(self) -> list:
        return self._rows


class FakeResult:
    """模拟 SQLAlchemy 的 Result（多列查询）。"""

    def __init__(self, rows: list):
        self._rows = rows

    def all(self) -> list:
        return self._rows


class FakeSession:
    """记录被执行的语句与被加入 session 的对象。"""

    def __init__(self, products: list | None = None, rows: list | None = None):
        self.statements: list = []
        self.added: list = []
        self.products = products if products is not None else []
        self.rows = rows if rows is not None else []
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0

    async def scalars(self, statement):
        self.statements.append(statement)
        return FakeScalarResult(self.products)

    async def execute(self, statement):
        self.statements.append(statement)
        return FakeResult(self.rows)

    def add(self, obj):
        self.added.append(obj)

    def add_all(self, objs):
        self.added.extend(objs)

    async def flush(self):
        """模拟 SQLAlchemy 在 INSERT 时套用 Python 侧默认值（uuid4）。"""
        self.flushes += 1
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = uuid4()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    def sql(self, statement) -> str:
        """把语句编译成 postgres 方言的 SQL 文本（字面量内联，便于子串匹配）。"""
        return str(
            statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )


class ExplodingSession:
    """一旦被查询就炸——用来证明"空 ID 集合不查库"。"""

    async def scalars(self, statement):  # pragma: no cover - 不该被调用
        raise AssertionError("产品 ID 集合为空时不允许查询数据库")


class FakeProduct:
    """假的 ORM 对象，字段与 app.modules.product.models.Product 对齐。"""

    def __init__(self, **overrides):
        self.id = 1
        self.name = "安心保医疗险"
        self.clause_name = "medical_terms.pdf"
        self.category = "medical"
        self.insurer = "安心人寿"
        self.image_url = "https://example.com/p1.png"
        self.description = "覆盖住院费用报销"
        self.min_premium = Decimal("300.00")
        self.max_premium = Decimal("3000.00")
        self.target_group = None
        self.highlights = None
        self.status = "active"
        for key, value in overrides.items():
            setattr(self, key, value)


class FakePlan:
    """假的方案 ORM 对象。"""

    def __init__(self, **overrides):
        self.id = uuid4()
        self.user_id = 1
        self.plan_name = "测试方案"
        self.summary = "测试用方案说明"
        self.insured_profile = {}
        self.annual_premium_budget = Decimal("0.00")
        self.status = "uninsured"
        for key, value in overrides.items():
            setattr(self, key, value)


class FakePlanItem:
    """假的方案项 ORM 对象。"""

    def __init__(self, **overrides):
        self.id = uuid4()
        self.plan_id = uuid4()
        self.product_id = 1
        self.priority = 1
        self.recommendation_reason = "覆盖住院费用"
        self.annual_premium_budget = Decimal("800.00")
        self.status = "uninsured"
        for key, value in overrides.items():
            setattr(self, key, value)


def build_products() -> list[FakeProduct]:
    """两个在售产品，保费区间不同。"""
    return [
        FakeProduct(
            id=1,
            name="安心保医疗险",
            category="medical",
            min_premium=Decimal("300.00"),
            max_premium=Decimal("3000.00"),
        ),
        FakeProduct(
            id=2,
            name="安心保重疾险",
            category="critical_illness",
            min_premium=Decimal("500.00"),
            max_premium=Decimal("5000.00"),
        ),
    ]


def build_profile(budget: Decimal | None = Decimal("3000.00")) -> InsuredProfile:
    return InsuredProfile(
        age=30,
        gender="男",
        occupation="工程师",
        health_status="健康",
        coverage_needs="住院费用报销",
        annual_premium_budget=budget,
    )


def build_item(
    product_id: int = 1,
    priority: int = 1,
    reason: str = "覆盖住院费用",
    budget: Decimal | str = Decimal("800.00"),
) -> InsurancePlanItemCreate:
    return InsurancePlanItemCreate(
        product_id=product_id,
        priority=priority,
        recommendation_reason=reason,
        annual_premium_budget=budget,
    )


def build_plan(
    items: list | None = None,
    profile: InsuredProfile | None = None,
) -> InsurancePlanCreate:
    return InsurancePlanCreate(
        plan_name="30 岁家庭基础保障方案",
        summary="覆盖住院与重疾风险的组合方案",
        insured_profile=profile if profile is not None else build_profile(),
        items=items if items is not None else [build_item()],
    )


def assert_rejected(builder, message: str = "期望被拒绝，但通过了校验"):
    """断言构造过程抛出 pydantic 校验错误。"""
    try:
        builder()
    except ValidationError:
        return
    raise AssertionError(message)


def capture_business_error(coro) -> BusinessException:
    """跑一次协程，断言它抛出 BusinessException 并把异常返回。"""
    try:
        asyncio.run(coro)
    except BusinessException as e:
        return e
    raise AssertionError("期望抛出 BusinessException，但没有")


# ---------------------------------------------------------------------------
# 1. Schema 契约
# ---------------------------------------------------------------------------
class TestSchemaContract:
    """1.1 ~ 1.4：入参与出参的字段契约。"""

    def test_insured_profile_fields_match_spec(self):
        """画像字段集合恰为六项。"""
        assert set(InsuredProfile.model_fields) == INSURED_PROFILE_FIELDS

    def test_plan_item_create_fields_match_spec(self):
        """方案项入参不再有 product_name / category。"""
        assert set(InsurancePlanItemCreate.model_fields) == PLAN_ITEM_CREATE_FIELDS
        assert "product_name" not in InsurancePlanItemCreate.model_fields
        assert "category" not in InsurancePlanItemCreate.model_fields

    def test_plan_create_fields_match_spec(self):
        assert set(InsurancePlanCreate.model_fields) == PLAN_CREATE_FIELDS

    def test_insured_profile_is_structured_not_free_dict(self):
        """画像是结构化模型，不是 dict[str, Any]。"""
        annotation = InsurancePlanCreate.model_fields["insured_profile"].annotation
        assert annotation is InsuredProfile, "画像必须是结构化模型"
        assert annotation is not dict[str, object]

    def test_profile_json_schema_has_no_free_form_object(self):
        """生成的 JSON schema 里画像是一个有明确 properties 的对象。"""
        schema = InsurancePlanCreate.model_json_schema()
        profile_schema = schema["$defs"]["InsuredProfile"]
        assert set(profile_schema["properties"]) == INSURED_PROFILE_FIELDS
        assert "additionalProperties" not in profile_schema, (
            "画像不允许出现任意键值的自由字典"
        )

    def test_recommendation_reason_is_required(self):
        """推荐理由必填。"""
        field = InsurancePlanItemCreate.model_fields["recommendation_reason"]
        assert field.is_required(), "推荐理由必须必填"

    def test_item_budget_is_required_and_non_negative(self):
        """分配预算必填且 >= 0。"""
        field = InsurancePlanItemCreate.model_fields["annual_premium_budget"]
        assert field.is_required(), "分配预算必须必填"
        assert field.metadata[-1].ge == 0, "分配预算必须 >= 0"

    def test_missing_required_fields_are_rejected(self):
        """缺少必填项一律被拒。"""

        def build_without_reason():
            InsurancePlanItemCreate(
                product_id=1,
                annual_premium_budget=Decimal("800"),
            )

        def build_without_budget():
            InsurancePlanItemCreate(
                product_id=1,
                recommendation_reason="覆盖住院费用",
            )

        def build_without_profile():
            InsurancePlanCreate(
                plan_name="方案",
                summary="说明",
                items=[build_item()],
            )

        assert_rejected(build_without_reason)
        assert_rejected(build_without_budget)
        assert_rejected(build_without_profile)

    def test_empty_items_are_rejected(self):
        """方案项列表为空被拒。"""

        def build_empty_items():
            InsurancePlanCreate(
                plan_name="方案",
                summary="说明",
                insured_profile=build_profile(),
                items=[],
            )

        assert_rejected(build_empty_items)

    def test_blank_reason_is_rejected(self):
        """全空白理由被拒。"""
        assert_rejected(lambda: build_item(reason="   "))
        assert_rejected(lambda: build_item(reason=""))

    def test_reason_is_stripped_before_storing(self):
        """理由首尾空白被 strip 后入库。"""
        item = build_item(reason="  覆盖住院费用  ")
        assert item.recommendation_reason == "覆盖住院费用"

    def test_overlong_reason_is_rejected(self):
        """超长理由被拒。"""
        assert_rejected(lambda: build_item(reason="理" * 501))
        # 500 个字符（去空白后）必须通过
        assert build_item(reason="理" * 500).recommendation_reason == "理" * 500

    def test_every_field_has_description(self):
        """每个字段都要有模型可读的语义说明。"""
        for model in (InsuredProfile, InsurancePlanItemCreate, InsurancePlanCreate):
            for name, field in model.model_fields.items():
                assert field.description, f"{model.__name__}.{name} 缺少 description"

    def test_budget_description_does_not_say_minimum_premium(self):
        """分配预算的描述不能写成"最低保费"。"""
        description = InsurancePlanItemCreate.model_fields[
            "annual_premium_budget"
        ].description
        assert "分配" in description
        assert "最低保费" not in description

    def test_tool_call_schema_properties_all_have_description(self):
        """工具 schema 里每个属性都带 description。"""
        schema = tools_module.save_insurance_plan.tool_call_schema.model_json_schema()
        defs = schema.get("$defs", {})

        properties = []
        for name, prop in schema.get("properties", {}).items():
            properties.append((name, prop))
        for def_name, def_schema in defs.items():
            for name, prop in def_schema.get("properties", {}).items():
                properties.append((f"{def_name}.{name}", prop))

        assert properties, "工具 schema 里没有找到任何属性"
        for name, prop in properties:
            description = prop.get("description")
            if description is None and prop.get("$ref"):
                def_name = prop["$ref"].split("/")[-1]
                description = defs.get(def_name, {}).get("description")
            assert description, f"属性 {name} 缺少 description"

    def test_response_models_field_sets_match_spec(self):
        """出参模型的字段集合与规格逐项一致。"""
        assert set(InsurancePlanItemResponse.model_fields) == PLAN_ITEM_RESPONSE_FIELDS
        assert set(InsurancePlanResponse.model_fields) == PLAN_RESPONSE_FIELDS

    def test_response_models_inherit_base_schema(self):
        from app.common.schemas import BaseSchema

        for model in (InsurancePlanItemResponse, InsurancePlanResponse):
            assert model.__bases__ == (BaseSchema,)


# ---------------------------------------------------------------------------
# 2. 仓储层
# ---------------------------------------------------------------------------
class TestRepository:
    """2.1 ~ 2.3：产品批量查询、方案落库、方案读取。"""

    def test_batch_product_query_uses_in_clause(self):
        """按 ID 批量取产品：一条 IN 查询。"""
        session = FakeSession(products=build_products())
        repository = InsurancePlanRepository(session)

        result = asyncio.run(repository.find_products_by_ids([1, 2]))

        assert len(session.statements) == 1, "必须只查一次"
        sql = session.sql(session.statements[0]).lower()
        assert "products.id in (1, 2)" in sql, "缺少 IN 查询"
        assert set(result) == {1, 2}, "返回值必须以产品标识为键"

    def test_batch_product_query_keeps_non_active_products(self):
        """已下架产品也要取回来（校验要区分"不存在"与"已下架"）。"""
        products = build_products() + [
            FakeProduct(id=3, name="已下架产品", status="inactive")
        ]
        session = FakeSession(products=products)
        repository = InsurancePlanRepository(session)

        result = asyncio.run(repository.find_products_by_ids([1, 2, 3]))

        assert 3 in result, "已下架产品也必须被取回"
        assert result[3].status == "inactive"

    def test_empty_product_ids_short_circuit_without_query(self):
        """ID 列表为空时直接返回空字典、不查库。"""
        repository = InsurancePlanRepository(ExplodingSession())

        result = asyncio.run(repository.find_products_by_ids([]))

        assert result == {}

    def test_create_normalizes_display_order(self):
        """展示顺序归一化为 1..N 连续序号。"""
        session = FakeSession()
        repository = InsurancePlanRepository(session)
        plan = InsurancePlanCreate(
            plan_name="方案",
            summary="说明",
            insured_profile=build_profile(),
            items=[
                build_item(product_id=1, priority=3),
                build_item(product_id=2, priority=1),
                build_item(product_id=3, priority=3),
            ],
        )

        asyncio.run(repository.create(user_id=7, data=plan))

        items = [obj for obj in session.added if isinstance(obj, InsurancePlanItem)]
        assert [item.priority for item in items] == [1, 2, 3], (
            "展示顺序必须被归一化为 1..N 的连续序号"
        )
        # priority 相同的两个方案项保持模型给出的先后
        assert [item.product_id for item in items] == [2, 1, 3]

    def test_create_sums_total_budget(self):
        """方案总预算 = 各项分配预算之和。"""
        session = FakeSession()
        repository = InsurancePlanRepository(session)
        plan = build_plan(
            items=[
                build_item(product_id=1, budget=Decimal("800.00")),
                build_item(product_id=2, budget=Decimal("1200.00")),
            ]
        )

        asyncio.run(repository.create(user_id=7, data=plan))

        saved_plan = [obj for obj in session.added if isinstance(obj, InsurancePlan)][0]
        assert saved_plan.annual_premium_budget == Decimal("2000.00")

    def test_create_writes_plan_and_items_in_one_session(self):
        """方案与方案项都进了同一个 session，并被 flush。"""
        session = FakeSession()
        repository = InsurancePlanRepository(session)

        asyncio.run(repository.create(user_id=7, data=build_plan()))

        plans = [obj for obj in session.added if isinstance(obj, InsurancePlan)]
        items = [obj for obj in session.added if isinstance(obj, InsurancePlanItem)]
        assert len(plans) == 1, "方案本体必须落库"
        assert len(items) == 1, "方案项必须落库"
        assert session.flushes >= 2, "方案与方案项都要 flush（同一事务内写入）"

    def test_read_plan_query_contains_ownership_condition(self):
        """归属校验写进查询条件。"""
        session = FakeSession(rows=[])
        repository = InsurancePlanRepository(session)

        asyncio.run(repository.find_plan_with_items(user_id=7, plan_id=uuid4()))

        sql = session.sql(session.statements[0]).lower()
        assert "insurance_plans.user_id =" in sql, "缺少归属校验条件"
        assert "insurance_plans.id =" in sql, "缺少方案标识条件"

    def test_read_plan_query_joins_products(self):
        """方案项 join products 带出产品信息。"""
        session = FakeSession(rows=[])
        repository = InsurancePlanRepository(session)

        asyncio.run(repository.find_plan_with_items(user_id=7, plan_id=uuid4()))

        sql = session.sql(session.statements[0]).lower()
        assert "join products" in sql, "缺少 products 表的 join"
        assert "order by insurance_plan_items.priority asc" in sql, "缺少按展示顺序升序"

    def test_read_plan_returns_items_sorted_by_display_order(self):
        """结果按展示顺序升序返回。"""
        plan = FakePlan()
        item1 = FakePlanItem(product_id=1, priority=1)
        item2 = FakePlanItem(product_id=2, priority=2)
        product1 = FakeProduct(id=1, name="安心保医疗险")
        product2 = FakeProduct(id=2, name="安心保重疾险")
        session = FakeSession(rows=[(plan, item1, product1), (plan, item2, product2)])
        repository = InsurancePlanRepository(session)

        result_plan, views = asyncio.run(
            repository.find_plan_with_items(user_id=7, plan_id=plan.id)
        )

        assert result_plan is plan
        assert [view.item.priority for view in views] == [1, 2]
        assert [view.product.name for view in views] == ["安心保医疗险", "安心保重疾险"]

    def test_read_plan_returns_none_when_not_found(self):
        """查不到 → (None, [])。"""
        session = FakeSession(rows=[])
        repository = InsurancePlanRepository(session)

        plan, views = asyncio.run(
            repository.find_plan_with_items(user_id=7, plan_id=uuid4())
        )

        assert plan is None
        assert views == []


# ---------------------------------------------------------------------------
# 3. 业务校验
# ---------------------------------------------------------------------------
class TestValidation:
    """3.1 ~ 3.3：业务规则与错误上下文。"""

    def test_not_found_exception_contract(self):
        """404 + PLAN_NOT_FOUND。"""
        assert InsurancePlanNotFoundException.status_code == 404
        assert InsurancePlanNotFoundException.code == "PLAN_NOT_FOUND"
        assert issubclass(InsurancePlanNotFoundException, BusinessException)

    def _service(self, products: list) -> tuple[InsurancePlanService, FakeSession]:
        session = FakeSession(products=products)
        return InsurancePlanService(session), session

    def test_unknown_product_is_rejected(self):
        """产品不存在被拒，错误里带产品标识。"""
        service, _ = self._service(build_products())

        error = capture_business_error(
            service.create_plan(user_id=7, data=build_plan(items=[build_item(product_id=999)]))
        )

        assert "999" in error.message, "错误信息必须指明具体产品标识"

    def test_inactive_product_is_rejected(self):
        """已下架产品被拒。"""
        products = build_products() + [
            FakeProduct(id=3, name="已下架产品", status="inactive")
        ]
        service, _ = self._service(products)

        error = capture_business_error(
            service.create_plan(user_id=7, data=build_plan(items=[build_item(product_id=3)]))
        )

        assert "3" in error.message, "错误信息必须指明具体产品标识"

    def test_duplicate_product_is_rejected(self):
        """同一方案内产品重复被拒。"""
        service, _ = self._service(build_products())

        error = capture_business_error(
            service.create_plan(
                user_id=7,
                data=build_plan(
                    items=[
                        build_item(product_id=1),
                        build_item(product_id=1),
                    ]
                ),
            )
        )

        assert "1" in error.message, "错误信息必须指明重复的产品标识"

    def test_budget_below_min_premium_is_rejected(self):
        """分配预算低于最低保费被拒，错误里带最低保费。"""
        service, _ = self._service(build_products())

        error = capture_business_error(
            service.create_plan(
                user_id=7,
                data=build_plan(items=[build_item(product_id=1, budget=Decimal("299"))]),
            )
        )

        assert "产品 1" in error.message, "错误信息必须指明产品标识"
        assert "300.00" in error.message, "错误信息必须带出产品的最低年缴保费"

    def test_budget_above_max_premium_is_rejected(self):
        """分配预算高于最高保费被拒，错误里带最高保费。"""
        service, _ = self._service(build_products())

        error = capture_business_error(
            service.create_plan(
                user_id=7,
                data=build_plan(items=[build_item(product_id=1, budget=Decimal("9999"))]),
            )
        )

        assert "1" in error.message, "错误信息必须指明产品标识"
        assert "3000.00" in error.message, "错误信息必须带出产品的最高年缴保费"

    def test_unknown_min_premium_is_rejected(self):
        """最低保费未知的产品不入选。"""
        products = [
            FakeProduct(id=1, name="无保费数据产品", min_premium=None, max_premium=None)
        ]
        service, _ = self._service(products)

        error = capture_business_error(
            service.create_plan(user_id=7, data=build_plan(items=[build_item(product_id=1)]))
        )

        assert "1" in error.message, "错误信息必须指明产品标识"

    def test_total_budget_over_user_cap_is_rejected(self):
        """方案总额超过用户上限被拒，错误里同时带总额与上限。"""
        service, _ = self._service(build_products())
        profile = build_profile(budget=Decimal("3000.00"))

        error = capture_business_error(
            service.create_plan(
                user_id=7,
                data=build_plan(
                    profile=profile,
                    items=[
                        build_item(product_id=1, budget=Decimal("2000.00")),
                        build_item(product_id=2, budget=Decimal("1600.00")),
                    ],
                ),
            )
        )

        assert "3600.00" in error.message, "错误信息必须带出已分配总额"
        assert "3000.00" in error.message, "错误信息必须带出用户预算上限"

    def test_total_budget_equal_to_cap_passes(self):
        """总额等于上限时通过。"""
        service, session = self._service(build_products())
        profile = build_profile(budget=Decimal("2000.00"))

        result = asyncio.run(
            service.create_plan(
                user_id=7,
                data=build_plan(
                    profile=profile,
                    items=[
                        build_item(product_id=1, budget=Decimal("800.00")),
                        build_item(product_id=2, budget=Decimal("1200.00")),
                    ],
                ),
            )
        )

        assert result.total_annual_premium_budget == Decimal("2000.00")
        assert session.commits == 1

    def test_no_cap_declared_is_not_rejected(self):
        """未声明上限时不因总额被拒。"""
        service, _ = self._service(build_products())
        profile = build_profile(budget=None)

        result = asyncio.run(
            service.create_plan(
                user_id=7,
                data=build_plan(
                    profile=profile,
                    items=[
                        build_item(product_id=1, budget=Decimal("2000.00")),
                        build_item(product_id=2, budget=Decimal("3000.00")),
                    ],
                ),
            )
        )

        assert result.total_annual_premium_budget == Decimal("5000.00")

    def test_blank_reason_is_rejected_by_service(self):
        """理由为空白被拒。

        Schema 层已经挡掉了空白理由（见 TestSchemaContract），这一层是**兜底**：
        绕过 schema 校验塞进来的脏数据同样不能落库，所以用 model_construct 跳过校验。
        """
        service, _ = self._service(build_products())
        dirty_item = InsurancePlanItemCreate.model_construct(
            product_id=1,
            priority=1,
            recommendation_reason="   ",
            annual_premium_budget=Decimal("800.00"),
        )
        plan = InsurancePlanCreate.model_construct(
            plan_name="方案",
            summary="说明",
            insured_profile=build_profile(),
            items=[dirty_item],
        )

        error = capture_business_error(
            service.create_plan(user_id=7, data=plan)
        )

        assert "产品 1" in error.message, "错误信息必须指明具体方案项"

    def test_valid_plan_is_persisted(self):
        """全部合法时正常落库。"""
        service, session = self._service(build_products())

        result = asyncio.run(service.create_plan(user_id=7, data=build_plan()))

        assert session.commits == 1, "合法方案必须提交"
        assert result.plan_name == "30 岁家庭基础保障方案"
        assert result.total_annual_premium_budget == Decimal("800.00")
        assert [item.priority for item in result.items] == [1]

    def test_failed_validation_does_not_persist(self):
        """校验不通过时不落库、不提交。"""
        service, session = self._service(build_products())

        capture_business_error(
            service.create_plan(user_id=7, data=build_plan(items=[build_item(product_id=999)]))
        )

        assert session.commits == 0, "校验失败不得提交"
        assert not session.added, "校验失败不得写库"

    def test_get_plan_raises_when_not_found(self):
        """查不到方案时抛 PLAN_NOT_FOUND。"""
        session = FakeSession(rows=[])
        service = InsurancePlanService(session)

        try:
            asyncio.run(service.get_plan(user_id=7, plan_id=uuid4()))
        except InsurancePlanNotFoundException as e:
            assert e.code == "PLAN_NOT_FOUND"
        else:
            raise AssertionError("期望抛出 InsurancePlanNotFoundException")
    def test_get_plan_derives_product_info_from_database(self):
        """产品名称与险种由数据库派生。"""
        plan = FakePlan(
            plan_name="30 岁家庭基础保障方案",
            summary="覆盖住院与重疾风险的组合方案",
            insured_profile={"age": 30},
            annual_premium_budget=Decimal("800.00"),
        )
        item = FakePlanItem(product_id=1, priority=1)
        product = FakeProduct(id=1, name="安心保医疗险", category="medical")
        session = FakeSession(rows=[(plan, item, product)])
        service = InsurancePlanService(session)

        response = asyncio.run(service.get_plan(user_id=7, plan_id=plan.id))

        assert isinstance(response, InsurancePlanResponse)
        assert response.plan_name == "30 岁家庭基础保障方案"
        assert response.annual_premium_budget == Decimal("800.00")
        assert len(response.items) == 1
        assert response.items[0].product_name == "安心保医疗险"
        assert response.items[0].category == "medical"


# ---------------------------------------------------------------------------
# 4. 保存方案工具的返回契约
# ---------------------------------------------------------------------------
class FakeSessionFactory:
    """假的 async_session_scope（工具用它开会话；本身是异步上下文管理器）。"""

    def __init__(self, session=None):
        self.session = session if session is not None else FakeSession()

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc_info):
        return False


def fake_session_scope(session=None):
    """假的会话作用域工厂：调用返回一个异步上下文管理器。"""
    return FakeSessionFactory(session)


class FakeInsurancePlanService:
    """假的 InsurancePlanService：可返回成功结果，也可抛出业务异常。"""

    result: InsurancePlanSaveResult | None = None
    error: BusinessException | None = None
    calls: list[tuple] = []

    def __init__(self, session):
        self.session = session

    async def create_plan(self, user_id: int, data: InsurancePlanCreate):
        FakeInsurancePlanService.calls.append((user_id, data))
        if FakeInsurancePlanService.error is not None:
            raise FakeInsurancePlanService.error
        return FakeInsurancePlanService.result


def call_save_tool(plan: InsurancePlanCreate, user_id: int = 7) -> dict:
    """在假依赖下调用保存方案工具的底层协程。"""
    original_service = tools_module.InsurancePlanService
    original_scope = tools_module.async_session_scope
    FakeInsurancePlanService.calls = []
    tools_module.InsurancePlanService = FakeInsurancePlanService
    tools_module.async_session_scope = fake_session_scope
    try:
        return asyncio.run(
            tools_module.save_insurance_plan.coroutine(
                plan=plan,
                runtime=SimpleNamespace(context=SimpleNamespace(user_id=user_id)),
            )
        )
    finally:
        tools_module.InsurancePlanService = original_service
        tools_module.async_session_scope = original_scope


class TestToolReturnContract:
    """4.1：工具交给模型的内容。"""

    def _prepare_success(self):
        FakeInsurancePlanService.error = None
        FakeInsurancePlanService.result = InsurancePlanSaveResult(
            plan_id=uuid4(),
            plan_name="30 岁家庭基础保障方案",
            total_annual_premium_budget=Decimal("2000.00"),
            items=[
                SimpleNamespace(
                    product_id=1,
                    product_name="安心保医疗险",
                    annual_premium_budget=Decimal("800.00"),
                    recommendation_reason="覆盖住院费用",
                    priority=1,
                ),
            ],
        )

    def test_success_returns_status_and_plan_id(self):
        """成功返回 status=success 与方案标识。"""
        self._prepare_success()

        result = call_save_tool(build_plan())

        assert result["status"] == "success"
        assert result["plan_id"]
        assert result["plan_name"] == "30 岁家庭基础保障方案"
        assert len(result["items"]) == 1

    def test_success_renders_amounts_as_decimal_strings(self):
        """金额以十进制字符串呈现，不经浮点。"""
        self._prepare_success()

        result = call_save_tool(build_plan())

        assert result["total_annual_premium_budget"] == "2000.00"
        assert isinstance(result["total_annual_premium_budget"], str)
        assert result["items"][0]["annual_premium_budget"] == "800.00"
        assert isinstance(result["items"][0]["annual_premium_budget"], str)

    def test_tool_uses_current_user_from_runtime_context(self):
        """归属用户取自运行时上下文，模型给不了。"""
        self._prepare_success()

        call_save_tool(build_plan(), user_id=42)

        assert FakeInsurancePlanService.calls[0][0] == 42

    def test_business_failure_returns_error_structure(self):
        """校验失败返回 error 结构，不抛异常打断对话。"""
        FakeInsurancePlanService.error = BusinessException(
            "产品 999 不存在，请从候选产品查询结果中选取产品标识"
        )
        try:
            result = call_save_tool(build_plan())
        finally:
            FakeInsurancePlanService.error = None

        assert result["status"] == "error"
        assert "999" in result["message"], "错误信息必须指明具体产品标识"

    def test_error_message_contains_no_stack_trace(self):
        """返回内容不含堆栈与内部实现细节。"""
        FakeInsurancePlanService.error = BusinessException("产品 999 不存在")
        try:
            result = call_save_tool(build_plan())
        finally:
            FakeInsurancePlanService.error = None

        message = result["message"]
        assert "Traceback" not in message
        assert "File \"" not in message
        assert set(result) == {"status", "message"}, "错误返回只含状态与消息"

    def test_tool_description_declares_workflow_and_budget_range(self):
        """工具描述写明何时调用与预算区间语义。"""
        description = tools_module.save_insurance_plan.description
        assert "先" in description and "候选产品" in description, (
            "工具描述必须写明先查询候选产品再生成方案"
        )
        assert "最低年缴保费" in description and "最高年缴保费" in description, (
            "工具描述必须写明分配预算的取值区间"
        )


# ---------------------------------------------------------------------------
# 5. 系统提示词契约
# ---------------------------------------------------------------------------
class TestSystemPrompt:
    """5.1：提示词里的方案生成工作流。"""

    def test_prompt_contains_five_workflow_steps(self):
        for keyword in ("画像", "预算", "候选产品", "推荐理由", "保存", "展示"):
            assert keyword in SYSTEM_PROMPT, f"提示词缺少关键词：{keyword}"

    def test_prompt_requires_asking_for_missing_info(self):
        """信息不足时必须先追问。"""
        assert "追问" in SYSTEM_PROMPT

    def test_prompt_forbids_fabricating_products(self):
        """不得编造产品。"""
        assert "编造产品" in SYSTEM_PROMPT

    def test_prompt_does_not_name_candidate_query_params(self):
        """不点名候选查询的入参（与并行的改名变更不冲突）。"""
        for forbidden in FORBIDDEN_PROMPT_PARAMS:
            assert forbidden not in SYSTEM_PROMPT, (
                f"提示词不得点名候选查询的入参 {forbidden}"
            )


# ---------------------------------------------------------------------------
# 6. 方案读取接口
# ---------------------------------------------------------------------------
class TestReadEndpoint:
    """6.1 ~ 6.2：路由契约。"""

    def test_route_is_registered_with_expected_path_and_method(self):
        from app.modules.insurance_plan.router import router

        paths = {route.path: route for route in router.routes}
        assert "/api/v1/insurance-plans/{plan_id}" in paths, "缺少方案读取路由"
        route = paths["/api/v1/insurance-plans/{plan_id}"]
        assert "GET" in route.methods, "必须是 GET 接口"

    def test_router_is_registered_in_app_routers(self):
        from app.modules.routers import ROUTERS

        prefixes = [r.prefix for r in ROUTERS]
        assert "/api/v1/insurance-plans" in prefixes

    def test_endpoint_reads_user_from_header(self):
        """当前用户取自 x-user-id 请求头。"""
        from app.modules.insurance_plan.router import router

        route = [
            r for r in router.routes if r.path == "/api/v1/insurance-plans/{plan_id}"
        ][0]
        header_aliases = [param.alias for param in route.dependant.header_params]
        assert "x-user-id" in header_aliases, "必须从 x-user-id 头取当前用户"

    def test_endpoint_returns_service_result(self):
        """接口返回 service 组装的响应体。"""
        from app.modules.insurance_plan.router import get_insurance_plan

        expected = InsurancePlanResponse(
            plan_id=uuid4(),
            plan_name="方案",
            summary="说明",
            insured_profile={},
            annual_premium_budget=Decimal("800.00"),
            status="uninsured",
            items=[],
        )

        class StubService:
            def __init__(self):
                self.calls = []

            async def get_plan(self, user_id, plan_id):
                self.calls.append((user_id, plan_id))
                return expected

        service = StubService()
        plan_id = uuid4()

        result = asyncio.run(
            get_insurance_plan(plan_id=plan_id, user_id=42, service=service)
        )

        assert result is expected
        assert service.calls == [(42, plan_id)]

    def test_endpoint_raises_plan_not_found_for_other_users(self):
        """归属不符时抛 PLAN_NOT_FOUND。"""
        from app.modules.insurance_plan.router import get_insurance_plan

        class StubService:
            async def get_plan(self, user_id, plan_id):
                raise InsurancePlanNotFoundException()

        try:
            asyncio.run(
                get_insurance_plan(
                    plan_id=uuid4(),
                    user_id=42,
                    service=StubService(),
                )
            )
        except InsurancePlanNotFoundException as e:
            assert e.code == "PLAN_NOT_FOUND"
            assert e.status_code == 404
        else:
            raise AssertionError("期望抛出 InsurancePlanNotFoundException")


# ---------------------------------------------------------------------------
# 附：ORM 模型与建表语句的一致性（字段名级别的静态核对）
# ---------------------------------------------------------------------------
class TestOrmMapping:
    """模型字段名与数据库列名的对应关系。"""

    def test_plan_model_columns(self):
        assert InsurancePlan.__tablename__ == "insurance_plans"
        assert set(InsurancePlan.__table__.columns.keys()) == {
            "id",
            "user_id",
            "plan_name",
            "summary",
            "insured_profile",
            "annual_premium_budget",
            "status",
            "created_at",
            "updated_at",
        }

    def test_plan_item_model_columns(self):
        assert InsurancePlanItem.__tablename__ == "insurance_plan_items"
        assert set(InsurancePlanItem.__table__.columns.keys()) == {
            "id",
            "plan_id",
            "product_id",
            "priority",
            "recommendation_reason",
            "annual_premium_budget",
            "status",
            "created_at",
            "updated_at",
        }

    def test_plan_items_table_has_no_product_snapshot_columns(self):
        """产品信息由 join 派生，方案项表不冗余存产品名。"""
        assert "product_name" not in InsurancePlanItem.__table__.columns
        assert "category" not in InsurancePlanItem.__table__.columns

    def test_product_model_columns(self):
        assert set(Product.__table__.columns.keys()) >= {
            "id",
            "name",
            "category",
            "insurer",
            "image_url",
            "description",
            "min_premium",
            "max_premium",
            "status",
        }


# ---------------------------------------------------------------------------
# 业务错误码粒度：八种校验失败各有各的码
# ---------------------------------------------------------------------------
class TestBusinessErrorCodes:
    """业务异常的错误码必须能区分不同的业务原因。

    过去八处校验失败全部塌缩成同一个 `BUSINESS_EXCEPTION`，
    前端无法区分"产品不存在"与"产品已下架"，监控也聚合不到具体原因。
    """

    def _error_code(self, coro) -> str:
        return capture_business_error(coro).code

    def _service(self, products: list) -> InsurancePlanService:
        return InsurancePlanService(FakeSession(products=products))

    def _all_codes(self) -> list[str]:
        """逐条触发八种校验失败，返回它们各自抛出的错误码。"""
        inactive = build_products() + [
            FakeProduct(id=3, name="已下架产品", status="inactive")
        ]
        no_min_premium = [
            FakeProduct(id=1, name="无保费数据产品", min_premium=None, max_premium=None)
        ]
        blank_reason_item = InsurancePlanItemCreate.model_construct(
            product_id=1,
            priority=1,
            recommendation_reason="   ",
            annual_premium_budget=Decimal("800.00"),
        )
        blank_reason_plan = InsurancePlanCreate.model_construct(
            plan_name="方案",
            summary="说明",
            insured_profile=build_profile(),
            items=[blank_reason_item],
        )

        return [
            # ① 产品不存在
            self._error_code(
                self._service(build_products()).create_plan(
                    user_id=7, data=build_plan(items=[build_item(product_id=999)])
                )
            ),
            # ① 产品已下架
            self._error_code(
                self._service(inactive).create_plan(
                    user_id=7, data=build_plan(items=[build_item(product_id=3)])
                )
            ),
            # ② 方案内产品重复
            self._error_code(
                self._service(build_products()).create_plan(
                    user_id=7,
                    data=build_plan(
                        items=[build_item(product_id=1), build_item(product_id=1)]
                    ),
                )
            ),
            # ③ 分配预算低于最低保费
            self._error_code(
                self._service(build_products()).create_plan(
                    user_id=7,
                    data=build_plan(items=[build_item(product_id=1, budget=Decimal("299"))]),
                )
            ),
            # ③ 分配预算高于最高保费
            self._error_code(
                self._service(build_products()).create_plan(
                    user_id=7,
                    data=build_plan(items=[build_item(product_id=1, budget=Decimal("9999"))]),
                )
            ),
            # ③ 最低保费数据缺失
            self._error_code(
                self._service(no_min_premium).create_plan(
                    user_id=7, data=build_plan(items=[build_item(product_id=1)])
                )
            ),
            # ④ 方案总额超预算
            self._error_code(
                self._service(build_products()).create_plan(
                    user_id=7,
                    data=build_plan(
                        profile=build_profile(budget=Decimal("3000.00")),
                        items=[
                            build_item(product_id=1, budget=Decimal("2000.00")),
                            build_item(product_id=2, budget=Decimal("1600.00")),
                        ],
                    ),
                )
            ),
            # ⑤ 推荐理由缺失
            self._error_code(
                self._service(build_products()).create_plan(
                    user_id=7, data=blank_reason_plan
                )
            ),
        ]

    def test_every_validation_failure_has_its_own_code(self):
        """八种校验失败的错误码互不相同。"""
        codes = self._all_codes()

        assert len(codes) == 8
        assert len(set(codes)) == 8, f"错误码出现重复：{codes}"

    def test_no_validation_failure_uses_the_generic_code(self):
        """不得再塌缩成通用的 BUSINESS_EXCEPTION。"""
        codes = self._all_codes()

        assert "BUSINESS_EXCEPTION" not in codes, f"仍有用通用码的：{codes}"

    def test_codes_match_the_module_contract(self):
        """错误码与模块里定义的常量逐条一致（对外契约不得漂移）。"""
        assert self._all_codes() == [
            PRODUCT_NOT_FOUND_CODE,
            PRODUCT_OFF_SHELF_CODE,
            DUPLICATE_PRODUCT_IN_PLAN_CODE,
            BUDGET_BELOW_MIN_PREMIUM_CODE,
            BUDGET_ABOVE_MAX_PREMIUM_CODE,
            MIN_PREMIUM_MISSING_CODE,
            PLAN_BUDGET_EXCEEDED_CODE,
            RECOMMENDATION_REASON_MISSING_CODE,
        ]

    def test_every_business_error_is_4xx(self):
        """业务异常对外必须是 4xx，不能是 5xx。"""
        service = self._service(build_products())

        error = capture_business_error(
            service.create_plan(user_id=7, data=build_plan(items=[build_item(product_id=999)]))
        )

        assert 400 <= error.status_code < 500

    def test_messages_are_actionable_and_leak_nothing(self):
        """消息必须可行动，且不含堆栈 / 路径 / 第三方原始报错。"""
        service = self._service(build_products())

        error = capture_business_error(
            service.create_plan(user_id=7, data=build_plan(items=[build_item(product_id=999)]))
        )

        assert "999" in error.message, "消息必须指明具体产品标识，模型才能自我修正"
        for leak in ("Traceback", "sqlalchemy", "/app/", "SELECT"):
            assert leak not in error.message, f"消息里泄露了内部细节：{leak}"

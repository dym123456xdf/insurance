"""候选产品查询能力 + 工具返回契约的单元测试。

这些用例不连数据库、不连模型：
- SQL 断言用 SQLAlchemy 的 postgresql 方言把语句编译成字符串后做子串匹配；
- 仓储/服务用假的 session / 假的仓储记录调用；
- 工具用假的 ORM 对象走一遍真实的转换逻辑。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_product_candidates.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_product_candidates.py
"""

import asyncio
from decimal import Decimal

from sqlalchemy.dialects import postgresql

from app.agents import tools as tools_module
from app.modules.product.repository import ProductRepository
from app.modules.product.schemas import ProductCandidate
from app.modules.product.service import ProductService

# ProductCandidate 的字段白名单（与规格一一对应，多一个少一个都不行）
EXPECTED_FIELDS = {
    "id",
    "name",
    "category",
    "insurer",
    "description",
    "min_premium",
    "max_premium",
    "target_group",
    "highlights",
}

# 保费入参改名前的旧参数名。拆成两段拼接，是为了让这个旧名在源码里不留连续字面量
# ——改名要彻底，全仓 grep 旧参数名必须零命中。
OLD_PREMIUM_PARAM_NAME = "premium_" + "min"


# --------------------------------------------------------------------------
# 测试替身
# --------------------------------------------------------------------------
class FakeScalarResult:
    """模拟 SQLAlchemy 的 ScalarResult。"""

    def __init__(self, rows: list):
        self._rows = rows

    def all(self) -> list:
        return self._rows


class RecordingSession:
    """记录被执行的语句，并可以返回预设结果。"""

    def __init__(self, rows: list | None = None):
        self.statements: list = []
        self._rows = rows or []

    async def scalars(self, statement):
        self.statements.append(statement)
        return FakeScalarResult(self._rows)

    def sql(self, statement) -> str:
        """把语句编译成 postgres 方言的 SQL 文本（字面量内联，便于子串匹配）。"""
        return str(
            statement.compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )


class ExplodingSession:
    """一旦被查询就炸——用来证明"空 categories 不查库"。"""

    async def scalars(self, statement):  # pragma: no cover - 不该被调用
        raise AssertionError("空 categories 时不允许查询数据库")


def build_repository(rows: list | None = None) -> tuple[ProductRepository, RecordingSession]:
    session = RecordingSession(rows)
    return ProductRepository(session), session


# --------------------------------------------------------------------------
# 1.1 / 1.3  仓储层：SQL 片段断言
# --------------------------------------------------------------------------
class TestFindCandidatesSql:
    """候选查询的 SQL 形态。"""

    def test_filters_by_category_and_active_status(self):
        """险种过滤 + 只看在售产品。"""
        repository, session = build_repository()

        asyncio.run(
            repository.find_candidates(["medical", "critical_illness"], Decimal("3000"), 5)
        )

        sql = session.sql(session.statements[0]).lower()
        assert "row_number()" in sql, "缺少窗口函数排名"
        assert "partition by products.category" in sql, "缺少按险种分区的窗口函数"
        assert "status = 'active'" in sql, "缺少在售状态过滤"
        assert "products.category in ('medical', 'critical_illness')" in sql, "缺少险种过滤"

    def test_premium_cap_condition_present_when_premium_budget_given(self):
        """给了保费上限时：最低保费必须有值且不超过上限。"""
        repository, session = build_repository()

        asyncio.run(repository.find_candidates(["medical"], Decimal("3000"), 5))

        sql = session.sql(session.statements[0]).lower()
        assert "min_premium is not null" in sql, "缺少最低保费非空条件"
        assert "min_premium <=" in sql, "缺少保费上限比较条件"

    def test_no_premium_condition_when_premium_budget_is_none(self):
        """没给保费上限时：不按保费过滤。"""
        repository, session = build_repository()

        asyncio.run(repository.find_candidates(["medical"], None, 5))

        sql = session.sql(session.statements[0]).lower()
        assert "min_premium <=" not in sql, "premium_budget 为 None 时不该出现保费比较条件"
        assert "min_premium is not null" not in sql, "premium_budget 为 None 时不该出现非空条件"

    def test_per_category_limit_condition(self):
        """每个险种最多返回 limit_per_category 条。"""
        repository, session = build_repository()

        asyncio.run(repository.find_candidates(["medical"], None, 3))

        sql = session.sql(session.statements[0]).lower()
        assert "rn <= 3" in sql, "缺少每险种截断条件"

    def test_default_limit_per_category_is_five(self):
        """limit_per_category 默认 5。"""
        repository, session = build_repository()

        asyncio.run(repository.find_candidates(["medical"], None))

        sql = session.sql(session.statements[0]).lower()
        assert "rn <= 5" in sql, "默认每险种上限应为 5"

    def test_result_ordered_by_premium_then_id(self):
        """结果按最低保费升序（同价按 id 升序），保费为空的排最后。"""
        repository, session = build_repository()

        asyncio.run(repository.find_candidates(["medical"], None, 5))

        sql = session.sql(session.statements[0]).lower()
        assert "order by products.min_premium asc nulls last, products.id asc" in sql


class TestFindCandidatesShortCircuit:
    """边界行为。"""

    def test_empty_categories_returns_empty_without_querying_db(self):
        """险种集合为空 → 直接返回空结果，不查库。"""
        repository = ProductRepository(ExplodingSession())

        result = asyncio.run(repository.find_candidates([], Decimal("3000"), 5))

        assert result == [], "空 categories 必须返回空列表"

    def test_returns_rows_from_session(self):
        """仓储原样返回查询结果。"""
        sentinel = object()
        repository, session = build_repository([sentinel])

        result = asyncio.run(repository.find_candidates(["medical"], None, 5))

        assert result == [sentinel]
        assert len(session.statements) == 1


# --------------------------------------------------------------------------
# 1.2 / 1.3  业务层：只做编排
# --------------------------------------------------------------------------
class RecordingRepository:
    """假仓储：记录调用参数，原样返回预设结果。"""

    def __init__(self, result=None):
        self.calls: list[tuple] = []
        self._result = result if result is not None else []

    async def find_candidates(self, categories, premium_budget, limit_per_category):
        self.calls.append((categories, premium_budget, limit_per_category))
        return self._result


class TestServiceDelegation:
    """业务层不写 SQL，只编排仓储。"""

    def test_list_candidates_delegates_to_repository(self):
        repository = RecordingRepository()
        service = ProductService(None)  # type: ignore[arg-type]
        service.repository = repository  # type: ignore[assignment]
        sentinel = object()
        repository._result = sentinel

        result = asyncio.run(
            service.list_candidates(["medical"], Decimal("3000"), 3)
        )

        assert repository.calls == [(["medical"], Decimal("3000"), 3)], (
            "业务层必须以原样参数调用仓储层"
        )
        assert result is sentinel, "业务层必须原样透传仓储层的返回值"

    def test_list_candidates_defaults(self):
        """默认参数透传给仓储层。"""
        repository = RecordingRepository()
        service = ProductService(None)  # type: ignore[arg-type]
        service.repository = repository  # type: ignore[assignment]

        asyncio.run(service.list_candidates(["life"]))

        assert repository.calls == [(["life"], None, 5)]


# --------------------------------------------------------------------------
# 2.1 / 2.2 / 2.3  工具返回契约
# --------------------------------------------------------------------------
class FakeProduct:
    """假的 ORM 对象，字段与 app.modules.product.models.Product 对齐。"""

    def __init__(self, **overrides):
        self.id = 1
        self.name = "安心保医疗险"
        self.clause_name = "medical_terms.pdf"
        self.category = "medical"
        self.insurer = "安心人寿"
        self.image_url = None
        self.description = None
        self.min_premium = Decimal("300.00")
        self.max_premium = Decimal("1000.00")
        self.target_group = None
        self.highlights = None
        self.status = "active"
        for key, value in overrides.items():
            setattr(self, key, value)


class FakeSessionFactory:
    """假的 async_session_scope（本身就是异步上下文管理器）。"""

    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc_info):
        return False


def fake_session_scope():
    """假的会话作用域工厂：调用返回一个异步上下文管理器。"""
    return FakeSessionFactory()


class FakeProductService:
    """假的 ProductService，记录调用并返回预设产品。"""

    products: list = []
    calls: list[tuple] = []

    def __init__(self, session):
        self.session = session

    async def list_candidates(self, categories, premium_budget, limit_per_category):
        FakeProductService.calls.append((categories, premium_budget, limit_per_category))
        return list(FakeProductService.products)


async def call_tool(products: list):
    """在假依赖下调用工具的底层协程，返回工具实际交给模型的内容。"""
    original_service = tools_module.ProductService
    original_scope = tools_module.async_session_scope
    FakeProductService.products = products
    FakeProductService.calls = []
    tools_module.ProductService = FakeProductService
    tools_module.async_session_scope = fake_session_scope
    try:
        return await tools_module.query_candidate_products.coroutine(
            categories=["medical"],
            premium_budget=Decimal("300.00"),
            limit_per_category=5,
        )
    finally:
        tools_module.ProductService = original_service
        tools_module.async_session_scope = original_scope


class TestProductCandidateSchema:
    """2.1：ProductCandidate 的字段契约。"""

    def test_field_set_matches_spec(self):
        assert set(ProductCandidate.model_fields) == EXPECTED_FIELDS

    def test_inherits_base_schema(self):
        from app.common.schemas import BaseSchema

        assert ProductCandidate.__bases__ == (BaseSchema,)

    def test_nullable_fields_accept_none(self):
        """可空字段必须允许 None。"""
        candidate = ProductCandidate(
            id=1,
            name="安心保医疗险",
            category="medical",
            insurer="安心人寿",
            description=None,
            min_premium=None,
            max_premium=None,
            target_group=None,
            highlights=None,
        )
        assert candidate.description is None
        assert candidate.min_premium is None
        assert candidate.highlights is None


class TestToolReturnContract:
    """2.2 / 2.3：工具交给模型的内容。"""

    def test_returns_exactly_the_agreed_fields(self):
        result = asyncio.run(call_tool([FakeProduct()]))

        assert len(result) == 1
        assert set(result[0].keys()) == EXPECTED_FIELDS, "字段集合必须不多不少"

    def test_decimal_is_rendered_as_decimal_string(self):
        """金额必须是十进制字符串，不能有浮点误差。"""
        result = asyncio.run(call_tool([FakeProduct(min_premium=Decimal("300.00"))]))

        assert result[0]["min_premium"] == "300.00"
        assert isinstance(result[0]["min_premium"], str)
        assert result[0]["max_premium"] == "1000.00"

    def test_internal_fields_are_not_exposed(self):
        """内部字段（文件名、图片、状态）不得出现在返回结果里。"""
        result = asyncio.run(call_tool([FakeProduct()]))

        for internal_field in ("clause_name", "image_url", "status", "created_at"):
            assert internal_field not in result[0], f"内部字段 {internal_field} 泄漏了"

    def test_nullable_fields_become_none_without_error(self):
        """简介、适用人群、亮点为空时正常返回 None，不抛异常。"""
        result = asyncio.run(
            call_tool(
                [
                    FakeProduct(
                        description=None,
                        target_group=None,
                        highlights=None,
                        image_url=None,
                    )
                ]
            )
        )

        assert result[0]["description"] is None
        assert result[0]["target_group"] is None
        assert result[0]["highlights"] is None

    def test_tool_calls_service_with_premium_budget_as_cap(self):
        """工具把 premium_budget 原样交给 service.list_candidates。"""
        asyncio.run(call_tool([]))

        assert FakeProductService.calls == [(["medical"], Decimal("300.00"), 5)]

    def test_docstring_declares_premium_budget_as_upper_bound(self):
        """docstring 必须明确 premium_budget 是保费上限，消除歧义。"""
        description = tools_module.query_candidate_products.description
        assert "保费上限" in description
        assert "默认5" in description

    def test_docstring_declares_budget_source(self):
        """入参说明必须写明该值来自用户在对话中表达的保费预算。"""
        description = tools_module.query_candidate_products.description
        assert "premium_budget" in description, "描述里必须出现新参数名 premium_budget"
        assert "用户在对话中表达的保费预算" in description, "描述里必须说明预算来源"

    def test_docstring_uses_explicit_comparison(self):
        """描述必须用显式不等式写清过滤方向。"""
        description = tools_module.query_candidate_products.description
        assert "min_premium <= premium_budget" in description, (
            "描述里必须写出显式比较式 min_premium <= premium_budget"
        )

    def test_docstring_does_not_mention_old_param_name(self):
        """旧参数名不得再出现在工具描述里（改名不能改一半）。"""
        description = tools_module.query_candidate_products.description
        assert OLD_PREMIUM_PARAM_NAME not in description, (
            f"工具描述里仍残留旧参数名 {OLD_PREMIUM_PARAM_NAME}"
        )

    def test_docstring_avoids_misreadable_wording(self):
        """描述不得出现「只返回最低…」这类会被读成"取最便宜一款"的措辞。"""
        description = tools_module.query_candidate_products.description
        assert "只返回最低" not in description, (
            "「只返回最低…」会把过滤规则误读为只取最便宜的一款"
        )


class TestToolDocstring:
    """docstring 的语义说明。"""

    def test_docstring_mentions_empty_categories_means_no_filter(self):
        description = tools_module.query_candidate_products.description
        assert "空列表" in description

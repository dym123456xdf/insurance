"""保险方案的入参与出参契约。

入参（`InsurancePlanCreate`）是**写给模型看的说明书**：
模型看不到我们的数据库，只能看到这份 schema，所以每个字段都必须写清
"从哪来、填什么、有什么约束"——没有 description 的字段模型只能靠名字猜。

出参（`InsurancePlanResponse`）是**从数据库派生**的：
产品名称、险种、保险公司这些事实只有一个来源，就是 `products` 表，
模型不参与（见 design.md 的 D2）。
"""

from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import Field, field_validator

from app.common.schemas import BaseSchema


class InsuredProfile(BaseSchema):
    """被保险人画像。

    刻意做成**结构化模型**而不是自由字典（见 design.md 的 D1）：
    自由字典在工具 schema 里就是 `additionalProperties: true` 的空壳，
    模型不知道该填哪些键；结构化后模型看到的是一份能逐项对号入座的表单。

    字段全部可选——用户没说的就不填。但 `annual_premium_budget` 是**用户年缴预算上限**，
    方案总预算的校验就靠它，缺了这项校验会被跳过。
    """

    age: int | None = Field(default=None, description="被保险人年龄（岁），用户未说明则留空")
    gender: str | None = Field(default=None, description="被保险人性别，取用户原话，如“男”、“女”")
    occupation: str | None = Field(default=None, description="被保险人职业或职业类别，取用户原话")
    health_status: str | None = Field(default=None, description="被保险人健康状况，如“健康”、“有高血压史”")
    coverage_needs: str | None = Field(default=None, description="被保险人的保障诉求，如“有住院费用报销需求”")
    annual_premium_budget: Decimal | None = Field(
        default=None,
        ge=0,
        description="用户可接受的年缴保费预算上限（单位：元）；用户未说明预算则留空，"
        "留空时系统不会以总预算为由拒绝方案",
    )


class InsurancePlanItemCreate(BaseSchema):
    """保险方案项（入参）。

    刻意**不含** `product_name` / `category`：这两个字段由系统从 `products` 表派生，
    模型填了也不落库，只会给模型制造一次填错的机会（见 design.md 的 D2）。
    """

    product_id: int = Field(
        description="保险产品标识，必须来自候选产品查询工具返回的结果，不允许凭空编造",
    )
    priority: int = Field(
        default=1,
        ge=1,
        description="展示顺序提示：数值越小越靠前；系统落库时会重排为 1..N 的连续序号，"
        "同名的先后按此处的给出顺序保留",
    )
    recommendation_reason: str = Field(
        min_length=1,
        max_length=500,
        description="推荐理由：说明该产品为什么适合这位被保险人的画像与保障诉求，"
        "1~500 个字符，不要留空、不要写“推荐该产品”这类空话",
    )
    annual_premium_budget: Decimal = Field(
        ge=0,
        description="分配给该产品的年缴预算（单位：元），即本方案打算为这一款产品花的钱；"
        "取值必须落在该产品的最低年缴保费与最高年缴保费之间",
    )

    @field_validator("recommendation_reason", mode="before")
    @classmethod
    def _normalize_recommendation_reason(cls, value: object) -> object:
        """先 strip 再判空，全空白理由直接拒绝。

        刻意写成显式校验器而不是依赖 `str_strip_whitespace` 配置与 `min_length`
        的生效顺序——那条路径的行为随 pydantic 版本与配置组合而变，
        只有这一行代码说了算（见 design.md 的 D10）。
        """
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                raise ValueError("推荐理由不能为空白")
            return stripped
        return value


class InsurancePlanCreate(BaseSchema):
    """保险方案（入参）。"""

    plan_name: str = Field(
        min_length=1,
        max_length=120,
        description="方案名称，取自用户的诉求，如“30 岁家庭基础保障方案”",
    )
    summary: str = Field(
        min_length=1,
        max_length=1000,
        description="方案说明：用一段话概括这个方案的整体保障思路与取舍，面向用户阅读",
    )
    insured_profile: InsuredProfile = Field(
        description="被保险人画像，各项取自用户对话中用户明确表达的信息；"
        "用户没说到的项留空，不要自行假设",
    )
    items: list[InsurancePlanItemCreate] = Field(
        min_length=1,
        description="方案项列表，至少一项；每项对应一款产品及其分配预算与推荐理由",
    )


class InsurancePlanItemResponse(BaseSchema):
    """保险方案项（出参）。

    产品名称、分类、保险公司、简介、图片、最低/最高年缴保费全部来自 `products` 表，
    与模型的输入无关。
    """

    product_id: int = Field(description="保险产品标识")
    product_name: str = Field(description="保险产品名称")
    category: str = Field(description="保险产品分类（险种）")
    insurer: str = Field(description="保险公司名称")
    description: str | None = Field(default=None, description="保险产品简介")
    image_url: str | None = Field(default=None, description="保险产品图片地址")
    min_premium: Decimal | None = Field(default=None, description="该产品的最低年缴保费（参考值）")
    max_premium: Decimal | None = Field(default=None, description="该产品的最高年缴保费（参考值）")
    annual_premium_budget: Decimal | None = Field(default=None, description="本方案分配给该产品的年缴预算")
    recommendation_reason: str | None = Field(default=None, description="推荐理由")
    priority: int = Field(description="展示顺序，从 1 开始的连续序号")
    status: str = Field(description="投保状态：uninsured（未投保）/ insured（已投保）")


class InsurancePlanResponse(BaseSchema):
    """保险方案（出参）。"""

    plan_id: UUID = Field(description="方案标识")
    plan_name: str = Field(description="方案名称")
    summary: str | None = Field(default=None, description="方案说明")
    insured_profile: dict[str, Any] = Field(default_factory=dict, description="被保险人画像")
    annual_premium_budget: Decimal | None = Field(
        default=None,
        description="方案总年缴预算，等于各方案项分配预算之和",
    )
    status: str = Field(description="方案状态：uninsured（未投保）/ applying（投保中）/ insured（已投保）")
    items: list[InsurancePlanItemResponse] = Field(default_factory=list, description="方案项列表")

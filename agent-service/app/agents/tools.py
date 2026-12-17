from __future__ import annotations
from langchain.tools import ToolRuntime, tool
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from app.agents.schemas import InsuranceAgentContext
from app.core.exceptions import BusinessException, SystemException
from app.core.logging import get_logger
from app.infra.database import async_session_scope
from app.infra.exceptions import INFRASTRUCTURE_EXCEPTIONS
from app.infra.langfuse import observe
from app.observability.agents import (
    candidate_products_input,
    candidate_products_output,
    retrieve_clause_input,
    retrieve_clause_output,
    save_plan_input,
    save_plan_output,
)
from app.modules.product.models import Product
from app.modules.product.schemas import ProductCandidate
from app.modules.product.service import ProductService
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.service import InsurancePlanService

logger = get_logger(__name__)

if TYPE_CHECKING:
    # 只在类型检查时导入：app.rag 包在导入时会构建 Milvus 客户端与向量模型，
    # 模块级导入会让"导入 Agent"变成"连 Milvus"，与 retrieve_insurance_clause
    # 内部按需导入的懒加载策略冲突。
    from app.rag.models import ParentChunk


@tool
@observe(
    name="tool:query_candidate_products",
    as_type="tool",
    input_extractor=candidate_products_input,
    output_extractor=candidate_products_output,
)
async def query_candidate_products(
    categories: list[str],
    premium_budget: Decimal | None = None,
    limit_per_category: int = 5
):
    """
    根据险种和保费条件查询可用于推荐的候选保险产品。当用户咨询具体保险产品或需要保险产品推荐时使用。

    Args:
        categories: 产品分类列表，可选值为 medical、critical_illness、life、accident。传空列表表示不筛任何险种。
        premium_budget: 用户在对话中表达的保费预算（年缴），可选参数。它是**保费上限**：只返回产品自身的**最低年缴保费** `<=` 该预算的产品（即 `min_premium <= premium_budget`）。
        limit_per_category: 每个险种最多返回的产品数量，可选参数，默认5。
    """
    # 依赖类故障在**产生失败的位置**收敛成 SystemException：
    # 工具不走 FastAPI 的依赖注入，get_session 里的收敛对它无效；
    # 若不在这里收敛，数据库故障会以原始 SQLAlchemyError 逃逸到工具兜底，
    # 被一律说成"工具暂时不可用" —— 错误码丢失，监控也聚合不到 SYSTEM_ERROR。
    try:
        async with async_session_scope() as session:
            # 1.初始化Service
            service = ProductService(session)
            # 2.调用Service，得到候选产品
            products: list[Product] = await service.list_candidates(
                categories,
                premium_budget,
                limit_per_category
            )
    except INFRASTRUCTURE_EXCEPTIONS as e:
        logger.exception("工具 query_candidate_products 的数据库操作失败")
        raise SystemException(cause=e) from e

    # 3.返回给AI：收敛成显式的字段契约（不含 ORM 内部字段），
    #   model_dump(mode="json") 让 Decimal 变成十进制字符串，金额不丢精度
    # 上报沿用**同一份字段契约**（见 app/observability/agents.py）：
    # 不含 ORM 内部字段、不含异常堆栈或内部路径。
    return [
        ProductCandidate.model_validate(p).model_dump(mode="json") for p in products
    ]

@tool
@observe(
    name="tool:retrieve_insurance_clause",
    as_type="tool",
    input_extractor=retrieve_clause_input,
    output_extractor=retrieve_clause_output,
)
async def retrieve_insurance_clause(
    query: str,
    k: int,
    product_id: int
):
    """查询指定保险产品的条款内容。

    Args:
        query: 需要从保险条款中查询的问题。
        k: 返回的文档的数量
        product_id: 保险产品ID。
    """
    # 1.导入Retriever
    from app.rag import retriever

    # 2.检索
    chunks: list[ParentChunk] = await retriever.retrieve(query, k, product_id)

    # 3.把查询到的ParentChunk变成字符串
    # **返回给模型的 results 保持完整原文**——截断只发生在上报路径
    # （见 app/observability/agents.py 的 retrieve_clause_output），
    # 否则模型看到的就是半条条款，检索质量无声下降且不报任何错。
    return [
        f"section_path: {chunk.section_path}\n content:{chunk.content}"
        for chunk in chunks
    ]


def _decimal_to_str(value: Decimal | None) -> str | None:
    """金额一律以十进制字符串呈现，绝不经过 float 转换（避免精度误差）。"""
    return None if value is None else format(value, "f")


@tool
@observe(
    name="tool:save_insurance_plan",
    as_type="tool",
    input_extractor=save_plan_input,
    output_extractor=save_plan_output,
)
async def save_insurance_plan(
    plan: InsurancePlanCreate,
    runtime: ToolRuntime[InsuranceAgentContext],
) -> dict[str, Any]:
    """
    保存当前用户的保险推荐方案（方案本体 + 方案项），用于把已经生成好的推荐方案落到数据库。

    何时调用：必须先用候选产品查询工具拿到真实产品，再基于这些产品生成分配预算与推荐理由，
    最后调用本工具保存。用户的年缴预算或保障诉求没问清楚时，先向用户追问，不要直接调用本工具。

    Args:
        plan: 方案对象。
            plan_name: 方案名称，取自用户的诉求，如“30 岁家庭基础保障方案”。
            summary: 方案说明，用一段话概括方案的整体保障思路与取舍。
            insured_profile: 被保险人画像，各项取自用户对话中用户明确表达的信息，用户没说的留空。
                age / gender / occupation / health_status / coverage_needs 分别是
                年龄、性别、职业、健康状况、保障诉求；
                annual_premium_budget 是用户给出的年缴预算上限，用户没说过预算就留空。
            items: 方案项列表，至少一项。
                product_id: 保险产品标识，取自候选产品查询工具返回的结果，禁止编造。
                priority: 展示顺序提示，数值越小越靠前。
                recommendation_reason: 推荐理由，说明该产品为什么适合这位被保险人的画像与诉求。
                annual_premium_budget: 分配给该产品的年缴预算，取值必须落在该产品的
                    最低年缴保费与最高年缴保费之间。
    """

    # 上报沿用**工具现有的字段边界**（见 app/observability/agents.py）：
    # 不含 ORM 内部字段、不含堆栈或内部路径；`runtime`（ToolRuntime）
    # 是调用上下文，不是业务入参，不进上报。
    try:
        async with async_session_scope() as session:
            service = InsurancePlanService(session)
            result = await service.create_plan(
                user_id=runtime.context.user_id,
                data=plan,
            )
    except BusinessException as e:
        # 业务校验失败不是"工具坏了"，而是"这版方案不合法"：
        # 把可据以自我修正的原因回给模型，让它改一版再试，而不是打断本轮对话。
        # 这里只回业务消息，不回堆栈与内部实现细节。
        return {
            "status": "error",
            "message": e.message,
        }
    except INFRASTRUCTURE_EXCEPTIONS as e:
        # 依赖类故障（数据库挂了）：归类为系统异常，错误码 SYSTEM_ERROR，
        # 与接口路径上的同一故障保持一致，监控才能聚合到一起。
        logger.exception("工具 save_insurance_plan 的数据库操作失败")
        raise SystemException(cause=e) from e

    return {
        "status": "success",
        "plan_id": str(result.plan_id),
        "plan_name": result.plan_name,
        "total_annual_premium_budget": _decimal_to_str(result.total_annual_premium_budget),
        "items": [
            {
                "product_id": item.product_id,
                "product_name": item.product_name,
                "annual_premium_budget": _decimal_to_str(item.annual_premium_budget),
                "recommendation_reason": item.recommendation_reason,
                "priority": item.priority,
            }
            for item in result.items
        ],
        "message": "保险方案保存成功",
    }

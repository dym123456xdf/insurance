from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from langchain.tools import tool

from app.infra.database import AsyncSessionFactory
from app.modules.product.models import Product
from app.modules.product.schemas import ProductCandidate
from app.modules.product.service import ProductService

if TYPE_CHECKING:
    # 只在类型检查时导入：app.rag 包在导入时会构建 Milvus 客户端与向量模型，
    # 模块级导入会让"导入 Agent"变成"连 Milvus"，与 retrieve_insurance_clause
    # 内部按需导入的懒加载策略冲突。
    from app.rag.models import ParentChunk


@tool
async def query_candidate_products(
    categories: list[str],
    premium_min: Decimal | None = None,
    limit_per_category: int = 5
):
    """
    根据险种和保费条件查询可用于推荐的候选保险产品。当用户咨询具体保险产品或需要保险产品推荐时使用。

    Args:
        categories: 产品分类列表，可选值为 medical、critical_illness、life、accident。传空列表表示不筛任何险种。
        premium_min: 保费上限，可选参数。它是一个**上限**：只返回最低年缴保费不大于该值的产品。
        limit_per_category: 每个险种最多返回的产品数量，可选参数，默认5。
    """

    async with AsyncSessionFactory() as session:
        # 1.初始化Service
        service = ProductService(session)
        # 2.调用Service，得到候选产品
        products: list[Product] = await service.list_candidates(
            categories,
            premium_min,
            limit_per_category
        )
        # 3.返回给AI：收敛成显式的字段契约（不含 ORM 内部字段），
        #   model_dump(mode="json") 让 Decimal 变成十进制字符串，金额不丢精度
        return [ProductCandidate.model_validate(p).model_dump(mode="json") for p in products]

@tool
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
    results = [
        f"section_path: {chunk.section_path}\n content:{chunk.content}"
        for chunk in chunks
    ]

    return results
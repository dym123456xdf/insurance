"""RAG 检索链路的观测采集策略。

**这里只回答一个问题：这一环要上报什么。** 上报的动作由
`app/infra/langfuse.py` 的装饰器完成——本模块的函数是纯粹的
「取数据 → 拼字典」，不碰 SDK、不发请求、不写日志。

链路与对应的观测点：

| 环节 | 观测点 | 采集策略 |
| --- | --- | --- |
| 查询改写 | `rag:query_rewrite` | `rewrite_input` / `rewrite_output` |
| 稠密召回 | `rag:recall_dense` | `recall_input` / `recall_output` |
| 稀疏召回 | `rag:recall_sparse` | `recall_input` / `recall_output` |
| RRF 融合 | `rag:rrf_fusion` | `rrf_input` / `rrf_output` |
| cross-encoder 精排 | `rag:rerank` | `rerank_input` / `rerank_output` |
| 父块展开 | `rag:parent_expansion` | `parent_expansion_input` / `parent_expansion_output` |
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from app.infra.langfuse import truncate_clause_content

if TYPE_CHECKING:
    from app.rag.fusion import Chunk


# --- 查询改写 ---------------------------------------------------------------


def rewrite_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """改写的入参摘要：用户这一轮问了什么。"""
    return {"query": params["query"]}


def rewrite_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """改写的出参摘要：改成了什么 + **这一次调用**的降级/缓存命中标记。

    两个标记跟着**结果对象**走（`app.rag.rewriter.RewriteQueries`），不读改写器
    实例上的诊断字段——改写器是全局单例，并发请求会互相覆盖那些字段。

    耗时不用在这里报：观测点本身的 duration 就是这一次调用的耗时。
    """
    degraded_reason = getattr(result, "degraded_reason", None)
    return {
        "queries": list(result),
        "query_count": len(result),
        "cache_hit": bool(getattr(result, "cache_hit", False)),
        "degraded": degraded_reason is not None,
        "degraded_reason": degraded_reason,
    }


# --- 多路召回 ---------------------------------------------------------------


def recall_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """召回的入参摘要：查的什么、限定的产品范围。

    这两个字段回答了「这次为什么没召回到条款」最常见的两个原因
    （范围不对 / 根本没召回）。
    """
    return {"query": params["query"], "product_id": params["product_id"]}


def recall_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """召回的出参摘要：召回了多少条。"""
    return {"product_id": params["product_id"], "hits": len(result)}


# --- RRF 融合 ---------------------------------------------------------------


def rrf_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """融合的入参摘要：几路来、每路几条、融合参数是什么。"""
    candidate_lists = params["candidate_lists"]
    return {
        "route_count": len(candidate_lists),
        "route_sizes": [len(items) for items in candidate_lists],
        "total_candidates": sum(len(items) for items in candidate_lists),
        "rrf_k": params["k"],
        "top_n": params["top_n"],
    }


def rrf_output(result: list["Chunk"], params: Mapping[str, Any]) -> dict[str, Any]:
    """融合的出参摘要：融合出多少条、分数落在什么区间。"""
    return {
        "fused_candidates": len(result),
        "max_score": result[0].score if result else None,
        "min_score": result[-1].score if result else None,
    }


# --- cross-encoder 精排 ----------------------------------------------------


def rerank_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """精排的入参摘要：重排的是哪条查询、多少个候选。"""
    return {"query": params["query"], "candidates": len(params["candidates"])}


def rerank_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """精排的出参摘要：**降级事实与降级原因**。

    这是「这次为什么没提质」在链路视图里的唯一答案来源——降级时
    `degraded=True` 且带原因，重排关闭时两者都是「不是降级」。
    """
    _ordered, meta = result
    return {
        "input": meta["input"],
        "degraded": meta["degraded"],
        "reason": meta["reason"],
        "elapsed_ms": meta["ms"],
    }


# --- 父块展开 ---------------------------------------------------------------


def parent_expansion_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """父块展开的入参摘要：要展开多少个子块。"""
    return {"candidates": len(params["candidates"])}


def parent_expansion_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """父块展开的出参摘要：展开出多少个父块 + 条款正文（截断后）。

    **截断只发生在上报路径**：交给模型的父块正文一个字都不改。在检索侧就地
    截断会让模型看到半条条款——检索质量无声下降，而且**不报任何错**。
    """
    return {
        "parent_count": len(result),
        "chunks": [
            {
                "section_path": getattr(chunk, "section_path", None),
                "content": truncate_clause_content(getattr(chunk, "content", "")),
            }
            for chunk in result
        ],
    }

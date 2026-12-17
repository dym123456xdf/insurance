"""意图识别与工具调用的观测采集策略。

**这里只回答一个问题：这一环要上报什么。** 上报的动作由
`app/infra/langfuse.py` 的装饰器完成——本模块的函数是纯粹的
「取数据 → 拼字典」，不碰 SDK、不发请求、不写日志。
"""

from __future__ import annotations

from typing import Any, Mapping

from app.infra.langfuse import truncate_clause_content


# --- 意图识别 ---------------------------------------------------------------


def intent_router_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """意图识别的入参摘要：用户这一轮问了什么。"""
    return {"query": params["query"]}


def intent_router_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """意图识别的出参摘要：识别成什么、走的是哪条路。

    **两条路径都要留痕**：寒暄规则命中（没调模型）同样是「意图识别」这一环，
    不能因为「没调用模型」就在链路上完全不留痕迹。

    寒暄路径的意图名要**重新匹配一次**（纯函数，无副作用）：返回给上层的只是
    固定回复文案，意图名不在返回值里。模型路径的意图与理由直接来自返回值。
    """
    intent = getattr(result, "intent", None)
    if intent is not None:
        return {
            "intent": intent,
            "reason": getattr(result, "reason", None),
            "path": "model",
        }

    # 延迟 import：`app.agents.intent_router` 反过来 import 本包的提取器，
    # 模块级互导会成环。
    from app.agents.intent_router import match_social_intent

    return {
        "intent": match_social_intent(params["query"]),
        "path": "social_rule",
    }


# --- 工具：候选产品 ---------------------------------------------------------


def candidate_products_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """候选产品工具的入参摘要：按什么条件筛。"""
    budget = params["premium_budget"]
    return {
        "categories": params["categories"],
        "premium_budget": str(budget) if budget is not None else None,
        "limit_per_category": params["limit_per_category"],
    }


def candidate_products_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """候选产品工具的出参摘要：沿用**工具自己的字段契约**。

    工具返回给模型的就已经是显式的字段契约（不含 ORM 内部字段），上报沿用
    同一份——不引入第二套字段口径。
    """
    return {"candidates": list(result), "count": len(result)}


# --- 工具：条款检索 ---------------------------------------------------------


def retrieve_clause_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """条款检索工具的入参摘要：查的什么、取几条、限定哪个产品。"""
    return {
        "query": params["query"],
        "k": params["k"],
        "product_id": params["product_id"],
    }


def retrieve_clause_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """条款检索工具的出参摘要：**上报视图**（条款正文按上限截断）。

    返回给模型的结果保持**完整原文**——截断只发生在上报路径，否则模型看到的
    就是半条条款，检索质量无声下降且不报任何错。
    """
    return {
        "chunks": [truncate_clause_content(chunk) for chunk in result],
        "count": len(result),
    }


# --- 工具：保存方案 ---------------------------------------------------------


def save_plan_input(params: Mapping[str, Any]) -> dict[str, Any]:
    """保存方案工具的入参摘要：方案本体。

    `runtime`（ToolRuntime）**不进上报**：它是调用上下文，不是业务入参。
    """
    return {"plan": params["plan"].model_dump(mode="json")}


def save_plan_output(result: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """保存方案工具的出参摘要：沿用**工具现有的字段边界**。

    不含 ORM 内部字段、不含异常堆栈或内部路径。业务异常分支返回的
    `{"status": "error", "message": ...}` 也是这个返回值，一并上报。
    """
    return dict(result)

"""对话链路根观测点的采集策略。

**这里只回答一个问题：这一轮对话要上报什么。** 上报的动作由
`app/infra/langfuse.py` 的装饰器完成——本模块的函数是纯粹的
「取数据 → 拼字典」，不碰 SDK、不发请求、不写日志。
"""

from __future__ import annotations

from typing import Any, Mapping

from app.common.thread_id import thread_config
from app.core.config import settings


def chat_input(params: Mapping[str, Any]) -> Any:
    """根观测点的入参摘要：用户这一轮问了什么。

    只报**用户提问原文**——请求体里的其它字段（会话 id 之类）属于 trace 级
    字段，见 `chat_trace_attributes`。
    """
    return params["request"].message


def chat_trace_attributes(params: Mapping[str, Any]) -> dict[str, Any]:
    """根观测点的 trace 级字段：用户 / 会话 / 环境 / 标签。

    `session_id` 取 **归一后** 的 thread_id（不是客户端原始入参）：归一后的值
    与 Checkpointer 的 thread_id、数据库里的 `chat_threads.id` 是同一个键，
    三处可以互相跳转；用原始入参会造出第四种写法。

    归一是纯函数（`thread_config` 只做校验 + 规范书写），这里重算一次不产生
    任何额外代价——业务侧算它是为了建会话记忆配置，这里算它是为了上报。
    """
    session_id = thread_config(params["request"].thread_id)["configurable"]["thread_id"]
    return {
        "user_id": str(params["user_id"]),
        "session_id": session_id,
        "environment": settings.observability.environment,
        "tags": ["chat"],
        "metadata": {"thread_id": session_id},
    }

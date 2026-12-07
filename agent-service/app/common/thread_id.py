"""会话 ID（thread_id）的归一入口与会话记忆配置构造。

为什么需要这一层：
会话记忆层（LangGraph / Checkpointer）的 `thread_id` 契约是**字符串**——
它是 checkpoint 表 `thread_id` 列（TEXT）的主键。如果把 `uuid.UUID` 对象传进去，
psycopg 会按 Python 类型选 OID（`uuid` 而非 `text`），SQL 层直接变成
`operator does not exist: text = uuid`，即 500；即使侥幸没炸，也会在
pydantic 序列化时刷 `PydanticSerializationUnexpectedValue` 告警。

所以约定：**进入会话记忆层之前，thread_id 必须是规范小写连字符 UUID 字符串**。
规范形式由 `str(UUID(value))` 产生——它同时干两件事：
1. 校验格式（非法输入抛 `ValueError`，由调用方按"会话不存在"处理）；
2. 归一书写变体（大写、带 `{}`、带 `urn:uuid:` 前缀 → 同一个规范字符串）。

分层约束：本模块属于最底层 `app/common/`，只依赖标准库 `uuid`，
MUST NOT import `app.modules` / `app.agents` / `langchain` / `langgraph`。
"""

from uuid import UUID

__all__ = ["normalize_thread_id", "thread_config"]


def normalize_thread_id(value: str | UUID) -> str:
    """把会话 ID 归一成规范小写连字符 UUID 字符串。

    - 入参是 `UUID` 对象 → 直接 `str(value)`；
    - 入参是 `str` → 先 `UUID(value)` 校验，再返回 `str(UUID(value))`；
    - `UUID(value)` 抛 `ValueError` 时**原样抛出**（不吞、不转成别的异常），
      由调用方决定怎么处理（既有语义是"按会话不存在处理"）。

    归一是幂等的：`normalize_thread_id(normalize_thread_id(x)) == normalize_thread_id(x)`。
    """
    if isinstance(value, UUID):
        return str(value)
    return str(UUID(value))


def thread_config(value: str | UUID) -> dict:
    """构造会话记忆配置，`thread_id` 永远是字符串。

    返回 `{"configurable": {"thread_id": <规范字符串>}}`。

    返回类型标注为 `dict` 而非 `RunnableConfig`：那只是给 `app/common/` 引入
    `langchain_core` 依赖换一个运行时零约束力的类型标注，不划算。
    """
    return {"configurable": {"thread_id": normalize_thread_id(value)}}

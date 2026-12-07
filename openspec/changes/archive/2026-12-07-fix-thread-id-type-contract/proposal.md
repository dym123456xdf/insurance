# Proposal

## Why

会话 ID（`thread_id`）在进入 LangGraph 时**类型不对**：应用层传的是 `uuid.UUID` **对象**，而 LangGraph / Checkpointer 的契约是**字符串**。

`app/modules/chat/schema.py:11` 把请求体里的 `thread_id` 声明为 `UUID`，Pydantic 会把 JSON 里的字符串解析成一个 `uuid.UUID` 实例；`app/modules/chat/service.py:43` 把这个实例原样塞进 LangGraph 的会话记忆配置：

```python
config = {"configurable": {"thread_id": request.thread_id}}   # ← 这是 UUID 对象，不是 str
```

LangGraph 的官方用法一直是字符串——`config = {"configurable": {"thread_id": "my-thread"}}`，因为 `thread_id` 是 Checkpointer 里 `TEXT` 列的**主键**。类型一旦不对，就会顺着两条路径炸：

1. **告警（本次要解决的表象）**：`uuid.UUID` 对象被 LangGraph 传播进 `config["metadata"]["thread_id"]`，再流进声明了 `thread_id: str` 的 pydantic 模型，序列化时告警：

   ```
   UserWarning: Pydantic serializer warnings:
     PydanticSerializationUnexpectedValue(Expected `str` - serialized value may not be as expected
       [field_name='thread_id', input_value=UUID('991aec9b-...'), input_type=UUID])
   ```

2. **潜在的 500（同一根因，当前被内部实现侥幸掩盖）**：Checkpointer 的 `checkpoints.thread_id` 是 `TEXT` 列，psycopg 绑 `uuid.UUID` 参数时带的 `uuid` 类型 OID，直接查就会炸：

   ```
   psycopg.errors.UndefinedFunction: operator does not exist: text = uuid
   ```

   （已在本机复现：同一份配置用 UUID 查得到、用字符串查不到、用 UUID 查直接抛上面这个错。）

更糟的是**两个入口对"键长什么样"的约定不一致**：`chat/service.py` 传 UUID 对象，`chat_thread/service.py`（查历史 / 删历史）传的是**URL 里的原始字符串**。今天没出事，是因为 LangGraph 在写 checkpoint 之前会自己把 `thread_id` 归一成 `str`（已验证：写入的行的键就是 `str(uuid)` 的规范小写形式）——但这是**依赖第三方内部实现细节**的侥幸：任何一次绕过这层归一、直接拿 UUID 去查 checkpoint 的调用，都会变成 500。

## What Changes

- **新增唯一的会话 ID 归一入口** `agent-service/app/common/thread_id.py`：
  - `normalize_thread_id(value: str | UUID) -> str`：把会话 ID 归一成**规范小写连字符 UUID 字符串**（`str(UUID(value))`）；输入非法格式时抛 `ValueError`，由调用方按既有语义转成"会话不存在"；
  - `thread_config(value: str | UUID) -> dict`：构造 LangGraph 的会话记忆配置，**`thread_id` 永远是字符串**。
- **`app/modules/chat/service.py`**：会话记忆配置改用 `thread_config(request.thread_id)`，`thread_id` 不再以 `UUID` 对象进入 LangGraph。
- **`app/modules/chat_thread/service.py`**：查历史（`aget_state`）与删历史（`adelete_thread`）改用**同一个规范字符串**作为 Checkpointer 键；`_require_owned_thread` 复用同一次解析结果，不重复解析、不改变"非法 ID 按不存在处理"的既有语义。
- **新增规格 `conversation-session`**：把「会话 ID 在进入 LangGraph / Checkpointer 前 MUST 是规范字符串」「同一会话在各入口 MUST 用同一个键」「MUST NOT 因此产生 pydantic 序列化告警」三条钉进规格。
- **新增单测** `agent-service/tests/test_thread_id.py`：覆盖归一函数的等价类（大小写、带花括号、带连字符）、配置构造的类型断言、以及"一次对话跑下来不产生 `PydanticSerializationUnexpectedValue` 告警"的回归断言。
- **明确不改**的部分：
  - 不改任何 HTTP 接口的路径、请求体、响应体、状态码与错误码；
  - 不改数据库 schema、不改 `chat_threads.id` 的 UUID 列、不改 Checkpointer 的表结构与行键（写入的键本来就是规范字符串，改动前后一致）；
  - 不改 `error-handling` / `agent-tool-execution` / `user-auth` / `product-catalog` / `insurance-plan` 五份既有规格；
  - 不引入新的第三方依赖。

## Capabilities

### New Capabilities

- `conversation-session`: 会话（thread）的身份契约——会话 ID 的规范形式（唯一的小写连字符 UUID 字符串）、进入 LangGraph / Checkpointer 前的类型要求（必须是字符串）、同一会话在"对话写入 / 历史查询 / 历史删除"三处必须使用同一个键，以及不得因此产生序列化告警。

### Modified Capabilities

（无）

## Impact

- **代码（新增/修改）**：
  - `agent-service/app/common/thread_id.py`（新增）——会话 ID 归一与会话记忆配置构造；
  - `agent-service/app/modules/chat/service.py`——SSE 对话入口的会话记忆配置；
  - `agent-service/app/modules/chat_thread/service.py`——历史查询与历史删除使用的 Checkpointer 键。
- **代码（不改，但需确认不受影响）**：
  - `agent-service/app/modules/chat/schema.py`——`ChatRequest.thread_id: UUID` **保持不变**：边界上用 UUID 做类型校验（非法格式自动 422）是好的，错的只是"校验完还拿它当 LangGraph 的键"；
  - `agent-service/app/modules/chat_thread/schemas.py`——`ChatHistoryResponse.thread_id: UUID` 保持不变（HTTP 响应体契约不变）。
- **测试（新增）**：`agent-service/tests/test_thread_id.py`。
- **数据 / 依赖**：无。数据库 schema 不变，无数据迁移，无新增第三方依赖。
- **行为变更（对外可见）**：
  - 服务端不再刷 `Pydantic serializer warnings ... field_name='thread_id'` 告警；
  - 客户端若传了**大写**或带花括号的 UUID，历史查询 / 历史删除现在能正确命中（此前用原始字符串作键会查不到）。`chat_threads.id` 仍是 UUID 列，HTTP 请求体格式不变。
- **风险点**：
  - **归一后键变了会不会读不到老会话**：写入侧今天就已经是规范字符串（LangGraph 内部归一），本次只是把这次归一**提前到应用层显式做**，写入的键**不变**，存量会话照常读得到。已实测验证：改动前的写入路径产出的行键就是 `str(uuid)`。
  - **`app/common/` 的分层**：`common` 是最底层（只被上层依赖），新增的 `thread_id.py` 只依赖标准库 `uuid`，不引入 `langchain` / `langgraph` / `app.modules` 依赖，不产生反向依赖。

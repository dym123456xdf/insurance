# Proposal

## Why

项目里其实**已经有**一个统一的 Schema 基类：`app/common/schemas.py` 的 `BaseSchema`（内含 `model_config = ConfigDict(from_attributes=True)`）。`product` 与 `chat_thread` 两个业务模块的 Schema 也都已经继承它。但仍有两处绕过基类、直接继承 `pydantic.BaseModel`：

| 位置 | 现状 |
| --- | --- |
| `app/modules/chat/schema.py` | `ChatRequest(BaseModel)` |
| `app/agents/schemas.py` | `RouteResult(BaseModel)` |
| `app/modules/product/schemas.py` | ✅ `ProductResponse(BaseSchema)` |
| `app/modules/chat_thread/schemas.py` | ✅ 全部 `BaseSchema` |

后果：

1. **公共配置只有一份定义，却不生效于全部 Schema**——`BaseSchema` 上加的任何配置（`from_attributes`、未来的别名生成、字符串裁剪、严格模式等）都需要逐个文件手动补，漏改不会有任何报错，只会静默行为不一致。
2. **`from_attributes=True` 无法全局生效**——目前 `chat_thread` / `product` 的响应 Schema 能从 SQLAlchemy ORM 对象直接构造（对应 Java 的 `BeanUtils.copyProperties`），`RouteResult` 这类模型则不行；将来若某个响应 Schema 需要从 ORM 构造，漏继承基类就会在运行时抛校验错误，而不是在写代码时被发现。
3. **新人无法判断「Schema 该继承谁」**——只能靠记忆或全局搜索 `BaseSchema` 来确认，模块越多越容易写错。

## What Changes

- **`app/modules/chat/schema.py`**：`ChatRequest` 由 `BaseModel` 改为继承 `app.common.schemas.BaseSchema`；删除随之失效的 `from pydantic import BaseModel`。
- **`app/agents/schemas.py`**：`RouteResult` 由 `BaseModel` 改为继承 `app.common.schemas.BaseSchema`；`Field` 的 import 保留。
- **明确不动**的部分（保持现状，仅做回归验证）：
  - `app/modules/product/schemas.py`、`app/modules/chat_thread/schemas.py`——已符合目标状态；
  - `app/common/schemas.py` 中 `BaseSchema` 的定义本身；
  - `app/common/schemas.py` 中 `PageResult(BaseModel, Generic[T])`——属于 common 层的泛型包装器，本次不纳入范围（它继承 `BaseSchema` 在技术上可行，但会让 `from_attributes` 等配置外溢到所有分页响应上，需单独评估后另起变更）。
- **明确不动**文件名：`app/modules/chat/schema.py` 保持单数 `schema.py`（与 `product/schemas.py`、`chat_thread/schemas.py` 的命名差异本次不处理，避免把一次基类统一的改动扩大成文件搬迁）。

**对外行为不变（明确承诺）**：所有接口的请求体校验规则、响应体结构与字段、生成的 OpenAPI schema、HTTP 状态码、错误码与错误文案，一律保持不变。本变更**只改类的继承关系**，不新增/删除/重命名任何字段，不改任何默认值、约束或校验器。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

（无）

本变更是**纯重构**：可观测行为没有任何改变——`BaseSchema` 相对 `BaseModel` 只多了一个 `model_config = ConfigDict(from_attributes=True)`，它只影响「从任意对象属性取值」的校验路径，不改变已有字段的类型、约束与序列化结果。因此既不新增 capability，也不修改现有 `error-handling` / `user-auth` 的任何 Requirement。

按 OpenSpec 规范，`.openspec.yaml` 标记 `skip_specs: true`，不生成 spec delta 文件——不为满足校验而编造需求。

## Impact

- **代码（修改）**：
  - `agent-service/app/modules/chat/schema.py`
  - `agent-service/app/agents/schemas.py`
- **代码（回归验证，不修改）**：
  - `agent-service/app/modules/product/schemas.py`
  - `agent-service/app/modules/chat_thread/schemas.py`
  - `agent-service/app/common/schemas.py`
- **调用方（不改代码，但需验证不受影响）**：
  - `app/modules/chat/router.py`、`app/modules/chat/service.py`——消费 `ChatRequest`；
  - `app/agents/intent_router.py`——把 `RouteResult` 作为 LangGraph `with_structured_output(..., method="function_calling")` 的结构化输出 schema。
- **分层**：`agents` → `common` 的依赖方向合法（`common` 只依赖 `core`，不反向依赖 `agents`），本次改动不引入新的层级倒挂。
- **依赖**：无新增第三方依赖。
- **风险点**：`RouteResult` 继承 `BaseSchema` 后会带上 `from_attributes=True`。该配置理论上不影响 Pydantic 生成 JSON Schema（即 function calling 的入参定义），但**必须实测**比对改前改后的 function schema 是否逐字段一致；若发现差异，则改用 `class RouteResult(BaseSchema)` + 局部 `model_config` 覆盖的方式处理（见 design.md）。

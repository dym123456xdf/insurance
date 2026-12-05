# Design

## Context

见 proposal.md - Why。此处只补充影响方案选择的技术现状：

- `BaseSchema` 定义在 `app/common/schemas.py`，内容只有一个 `model_config = ConfigDict(from_attributes=True)`，对 `BaseModel` 的字段、约束、序列化行为**零覆盖**。
- `app/common/__init__.py`、`app/agents/__init__.py`、`app/modules/__init__.py` 均为空文件，没有包级导出，因此基类的唯一引入方式是 `from app.common.schemas import BaseSchema`（与 `product/schemas.py`、`chat_thread/schemas.py` 现有写法一致）。
- `app/common/schemas.py` 只依赖 `pydantic`，不 import 任何项目内模块 → `agents → common` 的依赖方向不构成循环依赖，也不违反分层（`common` 只依赖 `core`，不反向依赖 `agents`）。
- `app/modules/product/models.py`、`app/modules/chat_thread/models.py`、`app/common/models.py` 里的 `Base` 是 **SQLAlchemy 的 `DeclarativeBase`**，与 Pydantic 的 `BaseModel` 无关，本次不涉及。
- `app/agents/schemas.py` 的 `RouteResult` 不只是普通 Schema：它被 `app/agents/intent_router.py` 用作 LangGraph `with_structured_output(RouteResult, method="function_calling")` 的结构化输出 schema，会被序列化成 OpenAI function 的入参定义下发给模型，再由 `PydanticToolsParser` 反向校验模型返回的 tool call 参数。**这条链路上多出来的 `model_config` 是否会改变下发给模型的 schema，必须实测确认。**

## Goals / Non-Goals

**Goals:**

- 让 `app/modules/` 与 `app/agents/` 下的全部 Pydantic Schema 继承同一个基类 `app.common.schemas.BaseSchema`，项目中不再出现「业务 Schema 直接继承 `pydantic.BaseModel`」的写法。
- 保证改动对模型侧（function calling 下发的 schema）与接口侧（请求体校验、响应体序列化、OpenAPI 文档）**完全无感**。
- 把「怎么验证」写死在任务里，让改动可被机械复核，而不是靠肉眼 diff 判断。

**Non-Goals:**

- 不重构 `BaseSchema` 自身的内容（不新增别名策略、严格模式、字符串裁剪等配置）——本次只统一「谁继承它」。
- 不统一 `app/common/schemas.py` 中 `PageResult` 的基类（见 proposal.md - What Changes）。
- 不重命名 `app/modules/chat/schema.py`、不调整 `modules` 包的目录结构。
- 不引入代码风格检查工具（如 ruff 的自定义规则）来强制该约定——那属于另一项变更。

## Decisions

### 决策 1：复用现有 `BaseSchema`，不新建第二个基类

**选择**：直接让 `ChatRequest` / `RouteResult` 继承 `app.common.schemas.BaseSchema`。

**理由**：`BaseSchema` 已经是项目内既定的「业务 Schema 基类」，`product` 与 `chat_thread` 两个模块都在用它。复用它是零成本的。

**备选方案与否决理由**：

| 备选 | 否决理由 |
| --- | --- |
| 在 `common` 下新建 `AgentSchema`（不含 `from_attributes`），让 `RouteResult` 用它 | 重新引入基类分裂——正是本次要消除的问题；且 `from_attributes` 对 LLM 结构化输出无副作用（见决策 2），没必要为它单开一个类 |
| 在 `common` 下新建 `RequestSchema` / `ResponseSchema` 按用途区分 | 本次改动的诉求是「统一」，不是「细分」；且项目目前没有按用途区分 Schema 的约定，凭空引入会与现有代码风格冲突 |

### 决策 2：`RouteResult` 继承 `BaseSchema` 时，不做 `model_config` 局部覆盖

**选择**：直接 `class RouteResult(BaseSchema)`，不写 `model_config = ConfigDict(...)` 去抵消 `from_attributes`。

**理由（已实测确认，非推测）**：在当前依赖版本（Pydantic v2 + langchain-core）下对比 `BaseModel` 与 `BaseSchema` 两个等价模型：

- `model_json_schema()` 逐字段完全一致（唯一差异是类名导致的 `title`，与基类无关）；
- `langchain_core.utils.function_calling.convert_to_openai_function()` 生成的 function 定义逐字段一致；
- `convert_to_openai_tool()` 生成的 tool 定义逐字段一致。

即 `from_attributes=True` **只影响「从对象属性取值」的校验路径**（本次实测：`model_validate(dataclass_instance)` 可用），**不影响任何 schema 生成**。因此它对下发给模型的 function calling 定义是无感的，无需抵消。

**备选方案与否决理由**：在 `RouteResult` 上显式写 `model_config = ConfigDict(from_attributes=False)` 以「保持与改前绝对一致」——技术上是零风险的，但属于「为了消除一个不存在的差异而引入样板代码」，会让读者误以为 `from_attributes` 对 LLM 链路有影响，反而增加认知负担。

### 决策 3：import 写法统一为 `from app.common.schemas import BaseSchema`

**选择**：绝对导入，不使用 `from app.common import BaseSchema`（`common/__init__.py` 为空，不导出任何名字），也不使用相对导入 `from ...common.schemas import BaseSchema`。

**理由**：与 `product/schemas.py`、`chat_thread/schemas.py` 现有写法逐字一致；`chat/schema.py` 内部目前用的是相对导入（`from .schema import ChatRequest` 在 router/service 中），但那是**模块内**引用，与**跨包**基类导入是两类事情，不受本次影响。

### 决策 4：验证靠「断言可比对」，不靠「肉眼 diff」

**选择**：把验证手段设计成**可机械执行**的断言，而不是「看看输出一样不一样」：

- 对 `ChatRequest`：用 `model_json_schema()` 比对改前/改后（改前的快照在改动前先存下来）；
- 对 `RouteResult`：用 `convert_to_openai_function()` 比对改前/改后的 function 定义 JSON（这是真正下发给模型的入参定义）；
- 对整体接口契约：拉起 app 后比对 `app.openapi()` 中相关路径的 requestBody schema。

**理由**：本次改动的核心承诺是「对外行为零变化」，而「零变化」是一个可断言的事实，不该停留在口头承诺。

### 决策 5：基类继承关系用静态检查兜底

**选择**：在任务里加一条 grep 校验——`app/modules/` 与 `app/agents/` 下不允许再出现 `BaseModel` 的直接继承与 `from pydantic import ... BaseModel` 的导入。

**理由**：这类约定靠人自觉必然回退，一条 grep 成本极低；且 `BaseSchema` 内部自己继承 `BaseModel` 是合法的，需把检查范围限定在 `modules/` 与 `agents/`。

## Risks / Trade-offs

- **[Risk] `RouteResult` 的 function calling schema 发生变化，导致模型意图识别结果漂移** → Mitigation：决策 4 已给出机械比对手段（`convert_to_openai_function` 前后逐字段比对），比对不通过则回滚 `RouteResult` 的改动（`ChatRequest` 的改动与之独立，可单独保留）；实测已预验证该风险不成立。
- **[Risk] `BaseSchema` 的 `from_attributes=True` 让请求体 `ChatRequest` 意外接受任意对象属性** → Mitigation：`from_attributes` 只在 `model_validate(obj)` 时生效，FastAPI 走的是 JSON body → dict 的路径，行为不变；且请求体走 dict 路径时该配置完全不参与。
- **[Risk] 有人误以为「继承 BaseSchema 就能从 ORM 构造」，给请求体 Schema 强加 ORM 语义** → Mitigation：本次不改 `BaseSchema` 的定义，语义边界不变；`product` / `chat_thread` 的响应 Schema 早已具备该能力，属于既有事实，不是本次引入。
- **[Trade-off] 改动收益集中在「一致性」，单次运行时收益为零** → 接受。这是消除技术债的典型形态：当下无感，未来每次新增 Schema 时少一次判断、少一处遗漏。
- **[Trade-off] `PageResult` 被留在 `BaseModel` 上，项目内仍存在一处「不是 BaseSchema 的 Pydantic 模型」** → 接受。`PageResult` 是分页包装器而非业务 Schema，且让它继承 `BaseSchema` 会把 `from_attributes` 外溢到所有分页响应上，属于另一个需要单独评估的决策（见 proposal.md - What Changes）。本次不处理，但**必须在任务里留一条说明**，避免后人误以为是漏改。
- **[Trade-off] `chat/schema.py` 文件名保持单数，与另两个模块的 `schemas.py` 不一致** → 接受（用户已确认）。文件名与基类继承是两件事，混在一起改会让 diff 的意图变模糊。

## Migration Plan

1. **改前快照**：先记录 `ChatRequest.model_json_schema()` 与 `convert_to_openai_function(RouteResult)` 的 JSON 输出，作为比对基准。
2. **改 `app/modules/chat/schema.py`**：`ChatRequest` 改继承 `BaseSchema`，清理 `BaseModel` import。
3. **改 `app/agents/schemas.py`**：`RouteResult` 改继承 `BaseSchema`。
4. **比对**：用改前快照与改后输出逐字段比对（schema 断言 + function 定义断言）。
5. **静态兜底**：grep 确认 `app/modules/`、`app/agents/` 下无 `BaseModel` 直接继承残留。
6. **冒烟**：拉起 app，确认 `app.openapi()` 正常生成、`GET /health` 与 `POST /chat`（流式）路径可用。

**回滚策略**：改动只涉及两个类的继承声明，回滚成本为「把两处基类改回 `BaseModel`」，无数据迁移、无配置变更、无对外契约影响，回滚安全。

## Open Questions

无。范围内的关键技术疑点（`from_attributes` 是否影响 function calling schema）已通过实测确认，不存在会改变方案或任务拆分的悬而未决问题。

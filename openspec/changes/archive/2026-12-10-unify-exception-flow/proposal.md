# Proposal

## Why

上一轮把**对外响应契约**统一了（`{"code", "message"}` + 全局 handler + 前端单一提取入口），但**异常流本身**仍有大量缺口：仓库里真正在跑的代码，绝大多数失败并不落在异常体系内，而是以各自的方式裸奔到边界。

全仓排查后的六类实锤问题：

**零、异常体系自己跟自己的文档矛盾。**
`app/core/exceptions.py` 里 `BusinessException` 的类文档明确写着"责任在**用户** → 4xx，前端提示用户改输入"，但同一段代码下面的实际默认值是：

```python
class BusinessException(Exception):
    status_code: int = 500                # 默认http状态码
    code: str = "BUSINESS_EXCEPTION"      # 默认错误码
    message: str = "服务器内部错误"         # 默认错误消息（对外可见）
```

**业务异常的默认 HTTP 状态码是 500，默认对外文案是"服务器内部错误"。** 也就是说，只要有人写一句 `raise BusinessException("产品不存在")"，用户看到的就是 **HTTP 500 + "服务器内部错误，请稍后重试"** —— 一个纯粹的用户输入问题，被对外表达成服务器故障。

今天还没炸出来，纯粹是因为 `app/modules/insurance_plan/service.py` 里那 8 处裸 `BusinessException` 只被 Agent 工具调用，而工具层恰好把它们 catch 掉了。但这是**一层巧合**，不是一层设计：只要新增一个直接暴露业务异常的接口、或那层 catch 被移除，同一个坑立刻生效。这正是"异常体系没有真正约束住异常流"的源头。

**一、第三方依赖故障没有统一归类，同一种故障在不同入口表现不一致。**
`app/infra/errors.py` 的 `INFRASTRUCTURE_ERRORS` 只覆盖了数据库（SQLAlchemy / psycopg）与 socket 层（`TimeoutError` / `ConnectionError` / `OSError`）。但项目真实依赖还有 Milvus（`pymilvus`）、重排服务（`httpx`）、模型服务（OpenAI 兼容 SDK）、Ollama —— 它们的异常类型一律不在清单里。结果：

| 故障 | 走 REST 接口 | 走 Agent 工具 / SSE |
|---|---|---|
| 数据库挂了 | 503 `SYSTEM_ERROR` ✅ | 工具里裸抛 `SQLAlchemyError` → `tool_error_guard` 兜成"工具暂时不可用" ❌ |
| Milvus 挂了 | 原始 `MilvusException` → 500 `INTERNAL_ERROR` ❌ | 同上 ❌ |
| 模型服务挂了 | 503 `SYSTEM_ERROR` ✅（`intent_router` / `chitchat` 已手动收敛） | `orchestrator.route_node` 把 `SystemException` 吞成一条**普通 AI 回复**，错误码彻底丢失 ❌ |

同一个"依赖挂了"，用户在不同入口看到的是"服务暂时不可用"、"工具暂时不可用"、"服务器内部错误"三种说法 —— **对客表达完全不友好**，监控上也没法用错误码聚合。

**二、未知异常（代码 bug）与"依赖故障"被混为一谈。**
`app/agents/middleware.py:42` 的 `except Exception` 把**所有**异常（包括 `AttributeError` 这种代码 bug）都说成"工具暂时不可用，请稍后再试"。用户会无限重试，而真正的 bug 被永久掩盖 —— 这正是"不符合异常体系"最典型的症状：异常体系存在，但没有真正约束住异常流。

**三、对客文案有五套，各说各话。**

| 位置 | 文案 | 场景 |
|---|---|---|
| `app/core/exceptions.py` | 服务暂时不可用，请稍后重试 | REST · 系统异常 |
| `app/common/error_responses.py` | 服务器内部错误，请稍后重试 | REST · 未知异常 |
| `app/modules/chat/service.py:22` | 智能助手暂时开小差了，请稍后再试~ | SSE · 模型故障 |
| `app/agents/orchestrator.py:42` | 智能助手暂时开小差了，请稍后再试~ | Agent · 意图识别失败（硬编码重复） |
| `app/agents/middleware.py:22` | 工具暂时不可用，请稍后再试 | Agent · 工具失败 |

同一个"服务故障"在 REST 路径与 SSE 路径说两套话；`orchestrator.py` 与 `chat/service.py` 逐字重复同一句常量却各写一份。

**四、流式对话（SSE）完全绕开了异常体系，前端还把错误当成了正常回复。**
`app/modules/chat/service.py` 在 SSE 响应头发出之后，只能靠 `except SystemException` / `except Exception` 两个分支手写兜底：错误码写死成字符串字面量 `"INTERNAL_ERROR"`，文案覆盖成上面的 `SERVICE_ERROR_MESSAGE`，且**没有 `BusinessException` 分支** —— 流中发生的业务异常会被说成"服务器内部错误"。

还有一处更隐蔽的：**`app/agents/orchestrator.py:30-45` 把意图识别阶段的 `SystemException` 吞成了一条普通 AI 回复**（`AIMessage(content="智能助手暂时开小差了，请稍后再试~")`）。这条路径下 `chat/service.py` 的错误分支根本不会触发 —— 没有 `error` 事件、没有错误码，错误被彻底包装成了一次"正常的助手回答"。

更糟的是前端：`frontend/src/api.ts` 的 `handleSseEvent` 只认 `message` / `interrupt` / `additional_info` 三种事件，**根本没有 `error` 分支**。后端明明发了 `event: error`，前端直接丢弃。错误最终是通过后端额外补发的 `event: message` 事件、以"AI 回复"的形态渲染进气泡的。用户看到的是"助手说了句『智能助手暂时开小差了』"，而不是"出错了" —— 用户不知道该重试、该换个问法、还是该找客服。

附带三个前端契约缺口：

1. `ApiError` 只带 `message` + `status`，后端下发的机器可读 `code`（`SYSTEM_ERROR` / `PLAN_NOT_FOUND` …）被整个丢弃，前端无法做差异化引导。
2. **网络层错误完全绕开了文案提取入口。** 9 处 `catch` 统一写成 `reason instanceof Error ? reason.message : '中文兜底'`，而 `fetch` 网络失败抛的是浏览器原生 `TypeError`（Chrome 的 `"Failed to fetch"`、Safari 的 `"Load failed"`），**那 9 个中文兜底全是死代码**，用户看到的是英文原文。同理，2xx 但响应体不是 JSON 时抛的 `SyntaxError`（`Unexpected token '<', "<!DOCTYPE "... is not valid JSON`）也原样上屏。
3. **流被截断被当成成功。** `streamChat` 的读循环只在 `done` 时退出，从不校验后端约定的收尾事件 `event: done`；服务端中途挂掉时，前端认为本轮正常结束，页面上留下半截回答且没有任何错误提示。读流中途断网抛的英文 `TypeError` 同样原样上屏。

另外，四个 fetch 包装函数各自复制了一份完全相同的错误处理块（`api.ts:72-76` / `96-100` / `122-126` / `216-220`），兜底文案还不一致（三个是"请求失败，请稍后重试"、聊天是"消息发送失败，请稍后重试"）；页面自己写的兜底文案（"产品加载失败"、"删除会话失败" …）因为兜底参数写死在 `api.ts` 里而**永远不会被触发**。

**五、业务异常的错误码粒度太粗，状态码不一致。**
`app/modules/insurance_plan/service.py` 里 8 处校验失败全部用 `BusinessException` 的默认 `code = "BUSINESS_EXCEPTION"` —— "产品不存在"、"产品已下架"、"预算超限"、"推荐理由为空"在错误码层面完全不可区分，前端无法给出针对性引导。同样语义"资源不存在或不属于当前用户"，`InsurancePlanNotFoundException` 是 404，`ChatThreadNotFoundException` 却是 400。

本变更把**异常流**整体收口：建立"失败来源 → 异常类型 → HTTP 语义 → 错误码 → 对客文案"的单一判定链，让业务异常、系统异常、未知异常三类各自有明确的归类规则与统一的对外表达，并把 SSE 流内错误也纳入同一套契约。

## What Changes

### 后端：异常归类

- **新增**统一的依赖故障判定清单，把 Milvus（`MilvusException`）与 HTTP 客户端（`httpx.HTTPError`，含 `TimeoutException`）纳入 `app/infra/errors.py` 的 `INFRASTRUCTURE_ERRORS`，让"依赖挂了"在任何入口都能被识别为系统异常。**刻意不**纳入 `Exception` 本身，也**不**纳入 RAG 层有意的降级信号 `RerankUnavailableError`（`rag-retrieval` 规格要求重排不可用时降级而非抛错）。
- **新增**统一的会话/工具层收敛：`app/agents/tools.py` 直接 `AsyncSessionFactory()` 开会话，绕过了 `get_session` 的收敛，数据库故障会以原始 `SQLAlchemyError` 逃逸；改为在工具层把依赖类故障收敛为 `SystemException`。
- **新增**"未知异常"与"系统故障"的显式区分：Agent 工具兜底（`tool_error_guard`）不再把代码 bug 说成"工具暂时不可用"，而是分别按依赖故障 / 未知异常记录日志并给出各自的固定文案。
- **新增**Agent 编排层不再把异常吞成普通 AI 回复：`app/agents/orchestrator.py` 的意图识别失败不再直接返回一条 `AIMessage`，而是让失败沿流内错误事件表达，错误码得以保留。

### 后端：异常体系与错误码

- **BREAKING**：修正 `BusinessException` 的默认值 —— 默认 HTTP 状态码由 500 改为 400，默认对外文案由"服务器内部错误"改为面向用户的兜底文案，与该类自己的文档语义对齐。
- **BREAKING**：`BusinessException` 增加可选 `code` 关键字参数，支持"一条消息 + 一个语义错误码"；不传时沿用类上的默认值，现有调用方式全部兼容。
- **BREAKING**：`app/modules/insurance_plan/service.py` 的 8 处校验失败改为携带语义化业务错误码（产品不存在 / 已下架 / 方案内重复 / 低于最低保费 / 高于最低保费 / 保费数据缺失 / 总额超预算 / 推荐理由缺失），不再全部塌缩成 `BUSINESS_EXCEPTION`。
- **BREAKING**：`ChatThreadNotFoundException` 的 HTTP 状态码由 400 改为 404，与"资源不存在"语义及 `InsurancePlanNotFoundException` 对齐。

### 后端：对客表达

- **新增**对客文案单一事实来源（放在 `app/core/`，最底层，供 chat / agents / common 共同引用），消除五处分散定义与 `orchestrator.py` / `chat/service.py` 的逐字重复。
- **BREAKING**：未知异常（500）的响应体在 `{"code", "message"}` 之外增加可选 `trace_id`，前端展示为"错误编号"，用户报障时可直接定位服务端日志。业务异常与系统异常的响应体结构不变。
- **BREAKING**：SSE 流内错误事件统一为 `{"code", "message"}`（与 REST 同构），错误码不再写死字面量；补齐 `BusinessException` 分支；**移除**后端额外补发的 `event: message` 错误文案事件（错误不应以"AI 回复"的形态出现）。

### 前端

- `ApiError` 增加 `code` 字段，后端下发的机器可读错误码不再被丢弃。
- `handleSseEvent` 增加 `error` 事件分支：SSE 流内错误被识别为错误并向上抛出，页面以错误提示呈现，**不再**渲染成正常的助手聊天气泡。
- **错误文案提取收敛为单一入口**：网络异常与 JSON 解析异常也走同一条提取路径，不再把浏览器英文原文透给用户；四个 fetch 包装函数共用一份错误处理实现，消除复制粘贴。
- **流完整性校验**：`streamChat` 校验后端的收尾事件，流被截断时按"对话中断"处理并给出可读提示，而不是静默当作成功。

### 不在本次范围

RAG 检索层与查询改写层的**有意降级**行为（单路召回失败降级、重排不可用降级、改写失败降级）全部保持不变 —— 那些是 `rag-retrieval` / `rag-query-rewriting` 规格明确要求的行为，不是异常流缺口。

## Capabilities

### New Capabilities

（无：本次不引入新的能力域，全部收敛进已有的 `error-handling`。）

### Modified Capabilities

- `error-handling`: 补充"失败来源 → 异常类型"的判定规则、依赖故障清单的扩展、SSE 流内错误契约、业务错误码粒度、未知异常的 `trace_id` 与对客文案单一来源。
- `agent-tool-execution`: 补充"工具执行失败时 MUST 区分依赖故障与未知异常"的要求（现状是一律兜成同一句"工具暂时不可用"）。
- `conversation-session`: 补充"会话不存在 MUST 返回 404"（现状 400，与"资源不存在"语义及同类异常不一致）。

## Impact

- 代码：
  - `agent-service/app/core/exceptions.py` —— `BusinessException` 默认值修正、增加 `code` kwarg。
  - `agent-service/app/core/messages.py`（新增）—— 对客文案常量的单一来源。
  - `agent-service/app/common/error_responses.py` —— 未知异常响应体增加 `trace_id`。
  - `agent-service/app/common/exception_handlers.py` —— 未知异常 handler 生成并返回 `trace_id`。
  - `agent-service/app/infra/errors.py` —— 依赖故障清单扩展（Milvus / httpx）。
  - `agent-service/app/agents/tools.py` —— 工具层依赖故障收敛为 `SystemException`。
  - `agent-service/app/agents/middleware.py` —— 区分依赖故障与未知异常的兜底。
  - `agent-service/app/agents/orchestrator.py` —— 引用统一文案常量。
  - `agent-service/app/modules/chat/service.py` —— SSE 错误事件统一契约、补 `BusinessException` 分支。
  - `agent-service/app/modules/chat_thread/exceptions.py` —— 状态码 400 → 404。
  - `agent-service/app/modules/insurance_plan/service.py` —— 业务错误码粒度细化。
  - `frontend/src/api.ts` —— `ApiError.code`、SSE `error` 事件分支、错误提取单一入口、流完整性校验。
  - `frontend/src/AdvisorPage.tsx` —— SSE 错误按错误提示呈现。
  - `frontend/src/HomePage.tsx` / `frontend/src/ApplicationPage.tsx` —— 网络异常文案收敛。
- API：
  - `CHAT_THREAD_NOT_FOUND` 的 HTTP 状态码 400 → **404**（破坏性）。
  - 未知异常响应体新增可选 `trace_id` 字段（破坏性：响应体不再严格只有两个字段）。
  - SSE 的 `event: error` 载荷统一为 `{"code", "message"}`；`event: message` 不再承载错误文案（破坏性）。
  - `insurance-plan` 相关校验失败的错误码由 `BUSINESS_EXCEPTION` 细化为具体码（破坏性）。
- 监控：错误码从 3 类（`BUSINESS_EXCEPTION` / `SYSTEM_ERROR` / `INTERNAL_ERROR`）扩展到可按业务语义聚合；500 响应带 `trace_id` 可与日志关联。
- 依赖与配置：无新增/移除依赖，无配置项变更。
- 测试：`agent-service` 沿用现有 `tests/` 纯 assert 风格（pytest 与标准库运行器双跑），新增异常归类与文案提取的用例。
- 文档：`README.md` 的错误响应章节需同步（若存在相关小节）。

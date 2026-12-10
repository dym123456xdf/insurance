# Design

## Context

上一轮变更（已归档为 `2026-12-04-unify-error-contract`）统一的是**对外响应契约**：所有错误响应体都是 `{"code", "message"}`，FastAPI 自带的 `HTTPException` 与 `RequestValidationError` 也被翻译成同一结构，前端抽出 `extractErrorMessage` 作为单一文案提取入口。

但那次变更处理的是"**异常已经变成响应**之后"的翻译规则，没有处理"**异常怎么产生**"这一层。仓库里的实际状况是：绝大多数失败并不主动进入异常体系，而是以各自的方式裸奔到边界，各自带一套自己的文案与状态码。

### 现状盘点：三类异常各自的实际情况

| 归类 | 设计意图 | 实际落地情况 |
|---|---|---|
| 业务异常 `BusinessException` | 4xx，用户改输入 | 默认值却是 **500 + "服务器内部错误"**；8 处调用全部塌缩成同一个错误码 `BUSINESS_EXCEPTION`；同语义异常状态码不一致（400 / 404） |
| 系统异常 `SystemException` | 503，依赖坏了 | 只有数据库与 socket 层被识别；Milvus / httpx / 模型 SDK 不在清单内；工具层直接 `AsyncSessionFactory()` 开会话绕过收敛 |
| 未知异常 `Exception` | 500，代码 bug | 全局兜底存在，但无关联 ID；Agent 工具兜底把代码 bug 一律说成"工具暂时不可用" |

### 六个具体的断点

**断点 1：`BusinessException` 的默认值与自己的文档矛盾。**

```python
class BusinessException(Exception):
    """业务异常：业务规则不满足（参数不对、资源不存在、状态不允许）。
    责任在**用户** → 4xx，前端提示用户改输入。
    """
    status_code: int = 500                # 默认http状态码
    message: str = "服务器内部错误"         # 默认错误消息（对外可见）
```

文档说 4xx，代码写 500。今天没暴露，纯粹是因为那 8 处调用恰好只在 Agent 工具路径上、且被工具层的 `except BusinessException` 提前 catch 掉了 —— **一层巧合，不是设计**。

**断点 2：依赖故障清单只覆盖了一半的依赖。**
`app/infra/errors.py` 的 `INFRASTRUCTURE_ERRORS` 含 `SQLAlchemyError` / `psycopg.Error` / `TimeoutError` / `ConnectionError` / `OSError`。项目还依赖 Milvus（`pymilvus`）、重排服务（`httpx`）、模型服务（OpenAI 兼容 SDK）、Ollama —— 它们的异常类型一个都不在清单里。

**断点 3：Agent 工具层绕开了数据库收敛。**
`app/agents/tools.py:37` 与 `:112` 直接 `async with AsyncSessionFactory() as session:`，不走 FastAPI 的 `get_session` 依赖 —— 而 `get_session` 里那段 `except INFRASTRUCTURE_ERRORS → SystemException` 的收敛恰恰只在依赖注入路径上生效。工具里的数据库故障以原始 `SQLAlchemyError` 逃逸，被 `tool_error_guard` 的 `except Exception` 兜成"工具暂时不可用"。

**断点 4：SSE 流内错误绕开了整个异常体系。**
SSE 的响应头在第一个数据块之前就发出去了，异常抛出去前端只能拿到一个断流。所以 `app/modules/chat/service.py` 手写了两个 `except` 分支：错误码写死成字符串字面量 `"INTERNAL_ERROR"`（不是从异常上读的 `e.code`），文案覆盖成模块内的 `SERVICE_ERROR_MESSAGE`，且**没有 `BusinessException` 分支** —— 流中发生的业务异常会被说成"服务器内部错误"。

**断点 5：前端把 SSE 错误帧整个丢了。**
`frontend/src/api.ts` 的 `handleSseEvent` 只有 `message` / `interrupt` / `additional_info` 三个分支，**没有 `error` 分支**。后端发的 `event: error` 被静默丢弃，结构化的错误码与文案从未进入 `extractErrorMessage`。错误最终是通过后端额外补发的 `event: message` 事件、以"AI 回复"的形态渲染进气泡的 —— 用户看到的是"助手说了句『智能助手暂时开小差了』"，而不是"出错了"。

**断点 6：Agent 编排层把异常吞成了普通 AI 回复。**
`app/agents/orchestrator.py:30-45` 捕获 `SystemException` 后返回 `Command(update={"messages": [AIMessage(content="智能助手暂时开小差了，请稍后再试~")]}, goto=END)`。这条路径下 `chat/service.py` 的错误分支**根本不会触发** —— 没有 `error` 事件、没有错误码，失败被彻底包装成了一次"正常的助手回答"。它的初衷（不让整轮会话崩掉）是好的，但降级方式选错了：**它把"故障"表达成了"回答"**。

### 一个必须守住的边界

RAG 检索层与查询改写层有大量**有意的降级**：`rag-retrieval` 规格要求"单路召回失败时记录错误并使用其余路的候选继续检索"，`rag-query-rewriting` 规格要求改写失败退回原查询。这些**不是**异常流缺口，本次**一个字都不改**。区分"故障降级"与"异常上抛"是本设计最核心的判断。

## Goals / Non-Goals

**Goals:**

- 建立**单一**的失败判定链：`失败来源 → 异常类型 → HTTP 语义 → 错误码 → 对客文案`，每一环都有唯一来源。
- 三类异常各自有明确边界：业务异常 = 用户的错（4xx）；系统异常 = 依赖的错（503）；未知异常 = 代码的错（500）。
- 对客文案有**唯一事实来源**，同一个故障在任何入口说同一句话。
- SSE 流内错误与 REST 错误遵循**同一套契约**（`{"code", "message"}`），前端只有一条处理路径。
- 用户报障时能给出可定位的线索（错误编号）。

**Non-Goals:**

- 不改动 RAG 检索层与查询改写层的降级行为（`rag-retrieval` / `rag-query-rewriting` 规格明确要求保持）。
- 不做请求参数校验错误（422）的字段级中文回传 —— 上一轮已决定只进日志，本次维持。
- 不改业务功能、不改接口的入参出参契约（除错误码与错误状态码）。
- 不引入熔断、重试、限流等韧性机制 —— 那是另一件事。
- 不改健康检查接口的语义（当前只返回 `{"status":"ok"}`，不探测依赖）。

## Decisions

### 决策 1：异常归类只看"责任归属"，不看"异常类型"

判定链的**唯一**依据是：这次失败是谁的错？

| 责任方 | 异常类型 | HTTP | 错误码 | 对客文案 |
|---|---|---|---|---|
| 用户（输入不合法、规则不满足、资源不属于他） | `BusinessException` | 4xx | 语义化业务码 | 具体、可行动（"产品 12 已下架，请改选在售产品"） |
| 依赖（DB / Milvus / 模型服务 / 第三方 HTTP 服务挂了） | `SystemException` | 503 | `SYSTEM_ERROR` | 固定："服务暂时不可用，请稍后重试" |
| 代码（bug、未归类） | `Exception` 兜底 | 500 | `INTERNAL_ERROR` | 固定 + 错误编号："服务器内部错误，请稍后重试" |

- **理由**：现有的 `BusinessException` / `SystemException` 并列设计本身是对的（"你做错了" vs "我这边坏了"，处置方式完全不同），问题只在于**没有被真正执行**。把判定依据固定成"责任归属"，就不需要每个调用点自己判断"这算业务还是系统"。
- **推论**：一个依赖挂了的场景，无论它发生在 REST 处理器、Agent 工具、RAG 检索还是 SSE 流里，归类结果都必须是 `SystemException` —— 这直接消灭了"同一故障三种说法"。

### 决策 2：`BusinessException` 的默认值必须与语义对齐

修正为 `status_code = 400`、`message = "请求无法处理，请检查后重试"`（用户改输入的兜底文案，不是"服务器内部错误"）。

- **理由**：默认值是"没人写清楚时的兜底"。业务异常的兜底文案必须是"你这边需要改一下"的语气；写成"服务器内部错误"就是**把用户的错说成系统的错**。这不只是文案问题 —— 状态码 500 会让监控把用户输入错误计入服务端故障率，让重试策略把用户的坏请求再打一遍。
- **同时**给 `BusinessException.__init__` 增加可选 `code` 关键字参数（`def __init__(self, message=None, *, code=None)`）：不传 `code` 时沿用类属性（子类覆盖仍生效），现有 8 处调用**不需要改就能工作**。加这个参数是因为"一条消息配一个语义码"是业务错误的常态，只靠子类会逼出一堆几乎一模一样的异常类。
- **备选方案**：为 8 类校验各建一个子类。更"Java 味"，但会产生 8 个只有 `code` 不同的类，且改动面大得多。放弃。

### 决策 3：业务错误码由模块自己定义，通用错误码由 core 统一定义

- 通用错误码（`SYSTEM_ERROR` / `INTERNAL_ERROR` / `HTTP_ERROR` / `VALIDATION_ERROR` / `BUSINESS_EXCEPTION`）放在 `app/core/exceptions.py` 旁边，因为它们跨模块共用。
- 模块自己的错误码（`PLAN_NOT_FOUND` / `CHAT_THREAD_NOT_FOUND` / `PRODUCT_NOT_FOUND` / `PREMIUM_BELOW_MIN` …）放在**各自模块**的 `exceptions.py` 里，与既有的 `InsurancePlanNotFoundException` / `ChatThreadNotFoundException` 同族。
- **理由**：错误码是对外契约的一部分，跟着模块走最不容易漂移；通用码放 core 则是"所有模块都要用"的判据。

### 决策 4：依赖故障清单扩展放 infra 层，且**刻意**排除两类东西

`app/infra/errors.py` 的 `INFRASTRUCTURE_ERRORS` 增加：

- `pymilvus.exceptions.MilvusException`（向量库故障）
- `httpx.HTTPError`（第三方 HTTP 服务故障；`httpx.TimeoutException` 是其子类，一并覆盖）

**刻意排除**：

- **`Exception` 本身** —— 代码 bug 不是依赖故障。`TypeError` / `AttributeError` 若被翻译成"服务暂时不可用"，线上就再也找不到了。这条边界上一轮已经确立，本次只是把新加的两项也守在同一条线内。
- **`RerankUnavailableError`** —— 它是 RAG 层**有意的降级信号**，不是故障。`rag-retrieval` 规格要求"重排不可用时降级为 RRF 序"，重排客户端自己先把 `httpx` 异常转成了 `RerankUnavailableError`（`app/rag/reranker.py:113-124`），外层根本看不到 `httpx` 异常 —— 所以把 `httpx.HTTPError` 加进清单**不会**破坏降级行为。

- **理由**：清单放 infra 层（只有它知道底层用了哪些库）这件事上一轮已经定过，本次只是补齐条目。
- **注意 `OSError` 的副作用**：清单里的 `OSError` 是 `FileNotFoundError` / `PermissionError` 等的父类，理论上文件 IO 错误会被误判为依赖故障。当前代码路径没有裸文件 IO，风险可接受；不在本次扩大或收窄。

### 决策 5：Agent 工具层显式收敛依赖故障

`app/agents/tools.py` 的两处 `AsyncSessionFactory()` 改为在工具内部把依赖类失败收敛成 `SystemException`：

```python
except INFRASTRUCTURE_ERRORS as e:
    raise SystemException(cause=e) from e
```

- **理由**：工具不走 FastAPI 依赖注入，`get_session` 的收敛对它无效。要么在工具层显式收敛，要么让原始异常一路裸奔到 `tool_error_guard` —— 后者会把"数据库挂了"说成"工具暂时不可用"，而且错误码彻底丢失。
- **为什么不用 `get_session`**：`get_session` 是 FastAPI `Depends` 依赖，工具是普通 async 函数，拿不到 `Request`。抽一个不依赖 FastAPI 的 `async_session_scope()` 上下文管理器（`app/infra/database.py`）让两边共用，是更彻底的做法。
- **备选方案**：把 `tool_error_guard` 改成按异常类型分派文案。治标 —— 错误码仍然丢失、监控仍然聚合不到 `SYSTEM_ERROR`。根因在产生端，不在消费端。

### 决策 6：未知异常与依赖故障在 Agent 兜底处分开

`app/agents/middleware.py` 的 `tool_error_guard`：

- `SystemException`（依赖故障）→ 给模型的文案是"服务暂时不可用"，日志 `logger.error` + `cause`；
- `BusinessException`（业务规则不满足）→ 给模型的文案是**该业务异常自己的消息**（它本来就是设计给模型看的，例如"产品 12 已下架，请改选在售产品"），模型可以据此自我修正；
- 其它（未知异常 / 代码 bug）→ 给模型的文案是"工具暂时不可用"，但日志以 `logger.exception` 记录**完整堆栈**。

- **理由**：现状是一个 `except Exception` 兜住全部，把代码 bug 也说成"工具暂时不可用"，用户会无限重试而 bug 被永久掩盖。这正是"不符合异常体系"的典型症状。分派之后：**依赖故障**是"等一会儿就好"，**业务失败**是"换个参数就好"，**代码 bug**是"我们得修" —— 三者对用户和运维的含义完全不同。
- **注意**：现有 `agent-tool-execution` 规格要求"传递给模型的内容 MUST NOT 包含异常原文"。业务异常的消息**不是**异常原文 —— 它是专门写给模型看的、已设计好的可行动提示（`insurance_plan` 的 8 条校验消息就是这种），不含堆栈、不含内部路径。这与规格不冲突。

### 决策 7：对客文案集中到 `app/core/messages.py`

新增 `app/core/messages.py` 作为**对客文案的唯一事实来源**，放 core 层（最底层，所有层都能引用）：

```python
SYSTEM_ERROR_MESSAGE = "服务暂时不可用，请稍后重试"
INTERNAL_ERROR_MESSAGE = "服务器内部错误，请稍后重试"
BUSINESS_FALLBACK_MESSAGE = "请求无法处理，请检查后重试"
CHAT_SERVICE_ERROR_MESSAGE = "智能助手暂时开小差了，请稍后再试~"
TOOL_FAILURE_MESSAGE = "工具暂时不可用，请稍后再试"
```

- **理由**：现在的文案散在五处（`core/exceptions.py`、`common/error_responses.py`、`modules/chat/service.py`、`agents/orchestrator.py`、`agents/middleware.py`），同一个"服务故障"在 REST 与 SSE 路径说两套话，`orchestrator.py` 与 `chat/service.py` 还逐字重复了同一句常量。
- **为什么放 core 而不是 `common/error_responses.py`**：`common` 在 core 之上，`core/exceptions.py` 里的 `SystemException.message` 要引用它就得 core → common 反向依赖，破坏分层。放 core 则 `common` → `core` 单向依赖，方向正确。
- **`common/error_responses.py` 改为从 core 导入并再导出**，保持既有导入路径可用，测试（`tests/test_error_responses.py`）不必改。

### 决策 8：未知异常带 `trace_id`，让用户报障有据可依

未知异常（500）的响应体在 `{"code", "message"}` 之外增加 `"trace_id"`；该 `trace_id` 同时写进服务端日志的每一条记录。

- **理由**：现在用户看到"服务器内部错误，请稍后重试"，报障时客服拿不到任何能定位日志的信息，只能靠时间戳猜。给一个错误编号，用户截图即可定位 —— 这是"对客友好"里很实在的一块。
- **为什么只给 500，不给 503 / 4xx**：503 与 4xx 是可预期的（依赖挂了 / 用户输入不对），排查靠告警即可；只有"代码 bug"才需要用户手里的线索。
- **响应体契约**：`code` 与 `message` 仍是**必备**字段，`trace_id` 是**可选附加**字段（仅未知异常出现）。`error-handling` 规格里"响应体只有 code 与 message"的措辞需要相应修改。

### 决策 9：SSE 错误事件与 REST 同构，且**不再**用 `event: message` 承载错误文案

`app/modules/chat/service.py` 的错误分支统一为：

```
event: error
data: {"code": "<错误码>", "message": "<对客文案>"}
```

并**移除**紧随其后的 `event: message` 错误文案事件。

- **理由一（契约统一）**：REST 与 SSE 用同一个 `{"code", "message"}` 结构，前端只有一条解析路径。现在 SSE 侧的 `code` 写死成字符串字面量 `"INTERNAL_ERROR"`，而不是读异常上的 `e.code` —— 系统异常明明有 `SYSTEM_ERROR`，到了 SSE 侧却变成 `INTERNAL_ERROR`，监控聚合直接失真。
- **理由二（补齐业务异常分支）**：流中若发生 `BusinessException`，现状会被 `except Exception` 兜成 `INTERNAL_ERROR`，把用户的错说成服务器故障。补齐分支后，流内业务异常带自己的语义错误码。
- **理由三（错误不该长得像回复）**：现状靠额外补发 `event: message` 让前端"把错误显示出来"，代价是**错误被渲染成正常的助手聊天气泡**。用户分不清"这是回答"还是"这是故障"。移除后，前端在 `error` 分支里以错误提示呈现（见决策 11），体验与语义都对齐。
- **为什么 SSE 侧仍需保留兜底**：SSE 响应头已发出，异常无法再转成 HTTP 状态码。流内错误只能靠流内事件传达 —— 这正是"错误事件契约"必须存在的原因。

### 决策 9b：Agent 编排层不得把异常吞成普通 AI 回复

`app/agents/orchestrator.py` 的 `route_node` 目前捕获 `SystemException` 后返回一条 `AIMessage(content="智能助手暂时开小差了，请稍后再试~")`。这条路径下 `chat/service.py` 的错误分支**根本不会触发** —— 没有 `error` 事件、没有错误码，失败被彻底包装成了一次"正常的助手回答"。

- **决定**：意图识别失败不再由编排层转成 AI 回复，而是让 `SystemException` 继续向上抛，由 `chat/service.py` 的流内错误分支统一翻译成 `{"code": "SYSTEM_ERROR", "message": ...}` 的错误事件。
- **理由**：编排层"降级成一句友好提示"的初衷是好的（不想给前端一个断流），但**降级的方式选错了** —— 它把"故障"表达成了"回答"。而流内错误事件机制（决策 9）已经能更好地表达这件事：错误码保留、可被前端识别为失败、页面能给出"重试"引导。
- **兼容性**：`route_node` 原本还承担"一个节点挂掉不该让整轮会话崩掉"的职责。这条职责由流内错误事件接管 —— 流不会崩，用户会看到一句明确的错误提示，而不是一句伪装成回答的话。
- **影响**：这条路径下的用户可见文案从"助手说了句『智能助手暂时开小差了』"变成"页面提示『智能助手暂时开小差了，请稍后再试~』"。文案内容不变，**表达形式**从"回答"变成"错误"—— 这正是本次要修的"对客表达友好"。

### 决策 10：`ChatThreadNotFoundException` 状态码 400 → 404

- **理由**：语义是"资源不存在或不属于当前用户"，与 `InsurancePlanNotFoundException`（404）完全同构，却用 400。400 在 HTTP 语义里是"请求格式没问题但内容不行"，而"这个会话对你不可见"是资源寻址失败的标准语义。
- **破坏性**：状态码变了。但前端按 `code` 与文案判断，不依赖这个状态码；`ApiError.status` 的 401 登录态判断也不受影响。
- **为什么统一 404 而不是统一 400**：404 + 统一文案"当前会话不存在 或者 不属于当前用户"本来就是**故意不区分**"不存在"与"不属于你"的（避免通过响应差异探测他人会话是否存在）。既然刻意模糊，状态码也应当统一到资源不存在。

### 决策 11：前端错误处理收敛为单一入口

`frontend/src/api.ts`：

- 抽出**一份**共用的错误处理实现（`toApiError(response, fallback)`），四个 fetch 包装函数（`request` / `authorizedBusinessRequest` / `agentRequest` / `streamChat`）共用，消灭现在的四份复制粘贴。
- **兜底文案由调用方传入**：`api.ts` 里写死的 `'请求失败，请稍后重试'` 让页面自己写的"产品加载失败"、"删除会话失败"等语境化文案**永远无法触发**。改为由页面传默认文案，语境信息才能到达用户。
- **网络异常与解析异常也走同一条路径**：`fetch` 失败抛的 `TypeError: Failed to fetch`、2xx 但响应体非 JSON 抛的 `SyntaxError`，都要被收敛成可读中文，而不是原样上屏。
- `ApiError` 增加 `code` 字段，保留后端下发的机器可读错误码。
- `handleSseEvent` 增加 `error` 分支：解析出 `{"code","message"}` 后抛出 `ApiError`，由页面的 `catch` 统一处理。
- **流完整性校验**：`streamChat` 校验后端的收尾事件（`event: done`）。流被截断（服务端中途挂掉）时按"对话中断"处理并给出可读提示，而不是静默当作成功、留下半截回答。

- **理由**：上一轮只做到了"提取逻辑统一"，没做到"**兜底文案可达**"与"**非 HTTP 错误也统一**"。这两点才是"对客表达友好"真正的短板 —— 用户最常遇到的恰恰是"点一下没反应"（网络失败），而那正是当前唯一会漏出英文原文的路径。

### 决策 12：页面层按错误码做差异化引导

前端拿到 `code` 后，`CHAT_THREAD_NOT_FOUND` 之类的业务错误可以引导用户新建会话 / 返回列表，而不是只丢一句"当前会话不存在"。

- **理由**：`code` 本来就是"机器可读"的错误码 —— 上一轮把它定义成对外契约的一部分，但前端只用了 `message`，`code` 一直没被消费。让它真正被用上，错误提示才能从"告知"升级为"引导"。
- **本次只做最小的差异化**（会话不存在 → 提示并允许新建会话），不做一整套错误码 → 交互映射表。

## Risks / Trade-offs

- [**BREAKING** 响应体不再严格只有 `code` + `message`（新增可选 `trace_id`）] → 上一轮的规格要求"响应体为 `{"code", "message"}`"，本次需要相应修改该条需求的措辞。风险面极小：前端提取函数只读 `message`，多一个字段不影响任何现有解析路径；`trace_id` 只在 500 时出现，其它响应体逐字节不变。
- [**BREAKING** SSE 移除 `event: message` 错误文案事件] → 必须与前端改动**同步上线**，否则错误在旧前端上完全不可见（`error` 事件被丢弃，且没有 `message` 事件兜底）。这是本变更唯一的强顺序依赖，前后端必须一起发。
- [**BREAKING** `CHAT_THREAD_NOT_FOUND` 400 → 404] → 确认过前端没有按该状态码做分支（只判断 401），`ApiError.status` 语义不变。若外部有别的消费方（本项目只有前端一个），需要同步告知。
- [**BREAKING** 业务错误码细化（`BUSINESS_EXCEPTION` → 8 个具体码）] → 前端若按 `code === 'BUSINESS_EXCEPTION'` 判断会失配。已确认前端当前**没有**任何地方按 `code` 判断；本次开始消费 `code` 时，一律用新码表。
- [把 `httpx.HTTPError` 加进依赖故障清单，可能误伤 RAG 降级路径] → 已核实：重排客户端在 `app/rag/reranker.py:113-124` 先把 `httpx` 异常转成 `RerankUnavailableError`，外层看不到 `httpx` 异常；且 `rag-retrieval` 规格的降级路径走的是 `asyncio.gather(return_exceptions=True)` 的局部捕获，不经过全局 handler。降级行为不受影响。
- [`BusinessException` 默认状态码由 500 改 400，会让某些未预期的调用点从 500 变 4xx] → 这是**期望内**的：那些调用点本来就抛的是业务异常。变更后它们才真正符合自己的语义。需在回归中逐条确认新的状态码。
- [把业务异常消息透给模型（决策 6），可能泄露内部信息] → 业务异常消息是**专门写给模型看**的（现有 8 条校验消息都是"请改选在售产品"这类可行动提示），不含堆栈、路径、SQL、第三方原始报错。落地时逐条复核 8 条消息的内容。
- [`trace_id` 需要在日志里可靠落盘，才能真正用于排障] → 用 `structlog` 的上下文字段绑定，保证同一次请求的所有日志都带上同一个 `trace_id`；日志格式与结构化输出已在 `app/core/logging.py` 统一。
- [前端兜底文案改为由调用方传入后，可能出现"某个页面忘了传"导致兜底为空] → 兜底参数设为**必填**，漏传在 TypeScript 编译期就会报错，不会静默退化成 `undefined`。
- [前端新增 `error` 分支后，页面需要把 SSE 错误渲染成错误提示而非聊天气泡，涉及 `AdvisorPage.tsx` 的状态处理改动] → 改动集中在 `sendMessage` / `submitPlanDecision` 两个 catch 块与一处渲染分支，回归范围可控。

## Migration Plan

1. 后端先行但不切换前端可见行为的部分：错误码细化、`BusinessException` 默认值修正、依赖清单扩展、工具层收敛、文案常量集中 —— 这些都是**向后兼容**的（唯一例外是 500 响应体多一个 `trace_id`，前端忽略未知字段即可）。
2. SSE 契约变更（移除 `event: message` 错误文案）与前端 `error` 分支**必须同时上线**。
3. 前端其余改动（单一入口、兜底文案由调用方传入、流完整性校验、错误码差异化引导）可独立于后端上线。

## Open Questions

以下两项已按"不改变本次要建的东西"定下结论，列出以备复核时推翻：

- **未知异常的 `trace_id` 是否也要放响应头**（便于网关日志关联）？**结论：只放响应体。** 响应头里多一个字段不改变用户能看到的错误编号，却要多改一处契约；收益仅在网关侧日志关联，而网关本来就能从自己的访问日志拿到请求。
- **系统错误码是否要细化到 `SYSTEM_ERROR_DATABASE` 这种粒度**（区分数据库 / 向量库 / 模型服务）？**结论：保持单一 `SYSTEM_ERROR`。** 依赖名只进服务端日志。细化会让错误码随部署拓扑漂移（换掉向量库实现就得改错误码），而这类信息在日志里按 `cause` 的类型就能精确区分。

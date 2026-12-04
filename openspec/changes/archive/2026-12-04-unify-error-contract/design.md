# Design

## Context

上一轮变更（已归档为 `2026-12-04-rename-application-error`）把异常体系重构成两类并列的异常，并加了全局兜底 handler：

- `BusinessException`（业务异常，责任在用户）→ 4xx
- `SystemException`（系统异常，责任在依赖方）→ 5xx
- `Exception`（兜底，代码 bug）→ 500

走这三个 handler 的错误，响应体已经是 `{"code": ..., "message": ...}`。但 FastAPI 自带的两类错误仍走它自己的 handler，响应体是 `{"detail": ...}`：

- `HTTPException`（404 路由不存在、405 方法不允许、401 未授权……）→ `{"detail": "Not Found"}`
- `RequestValidationError`（422 参数校验失败）→ `{"detail": [{type, loc, msg, input}, ...]}`

前端 `frontend/src/api.ts` 因此要在两种结构之间兼容，四个调用点各写各的：

| 函数 | 提取逻辑 | 422 时的实际结果 |
|---|---|---|
| `request()` | `error?.message ?? 兜底` | 退化成通用文案 |
| `authorizedBusinessRequest()` | `error?.message ?? 兜底` | 退化成通用文案 |
| `agentRequest()` | `error?.detail ?? error?.message ?? 兜底` | `detail` 是数组 → `message` = `"[object Object]"` |
| `streamChat()` | `error?.detail ?? error?.message ?? 兜底` | 同上 |

页面直接展示 `reason.message`（`AdvisorPage.tsx:82/111/132/154/184/260/298`、`HomePage.tsx:57`、`ApplicationPage.tsx:52`），所以 `[object Object]` 会真的显示给用户。

基础设施类失败目前只有 `SQLAlchemyError` 家族被收敛成 `SystemException`。已实测确认 `sqlalchemy.exc.TimeoutError`（连接池耗尽）是 `SQLAlchemyError` 子类，**已经是 503**。真正的缺口是另外两类：

- checkpointer 用的 psycopg 连接池（`app/infra/checkpointer.py`）抛的不是 SQLAlchemy 异常；
- asyncio 超时、socket 连接失败等也不在 `SQLAlchemyError` 体系内。

它们目前漏到全局兜底 handler，变成 500 "服务器内部错误"，但语义上和数据库失败完全一样：不是用户的错，是依赖挂了。

## Goals / Non-Goals

**Goals:**

- 后端所有错误响应统一为 `{"code", "message"}`，前端只需要面对一种结构。
- 基础设施类失败一律映射为系统异常（503 / `SYSTEM_ERROR`），不再以 500 暴露。
- 前端错误文案提取收敛到单一入口，消除 `[object Object]` 这类非文案内容。
- 保持 HTTP 状态码语义不变（401 仍是 401，前端按状态码判断登录态的逻辑不受影响）。

**Non-Goals:**

- 不改变业务异常与系统异常的分类标准、错误码取值与对外文案（`BusinessException` / `SystemException` 的语义维持上一轮的结论）。
- 不引入后端自动化测试框架（`agent-service` 当前没有测试体系，另立议题）。
- 不为 FastAPI 的校验错误做"字段级提示回传前端"——本次只把英文详情挪进日志，不做文案本地化。
- 不改动前端页面的错误展示位置与样式，只修文案本身。

## Decisions

### 决策 1：在后端统一契约，而不是让前端兼容多种形态

给 `HTTPException` 和 `RequestValidationError` 各注册一个 handler，把响应体转成 `{"code", "message"}`。

- 理由：前端兼容多种形态，本质是把后端的结构不一致转移给每个调用方。本次有四个调用点，已经漏出 `[object Object]` 这样的 bug——说明"兼容"这条路在实践中不可靠。后端统一后，前端只需读 `message`（仍保留健壮的提取函数作为防御，见决策 3）。
- 备选方案：只在前端修提取函数，后端不动。改动更小，但契约不一致的问题留在原地，以后新增接口还会踩同样的坑。

### 决策 2：422 的字段级详情只进日志，响应体给统一中文文案

`RequestValidationError` 的 `detail` 是字段级错误列表（`loc` / `msg` / `type`），`msg` 是英文（"Input should be a valid integer..."）。把它直接塞进 `message` 会让中文用户看到英文。

- 决定：响应体固定为 `{"code": "VALIDATION_ERROR", "message": "请求参数不合法"}`，字段级详情用 `logger.warning` 记录到服务端日志。
- 理由：对外文案面向的是普通用户，说"哪个字段错了、为什么错"对ta没有帮助；英文原文更糟。而排查问题需要的是详细信息，放日志正好。
- 备选方案：把字段级错误翻译成中文回传。需要维护一份 Pydantic 错误码到中文的映射表，且信息量大、容易再翻车，本次不做。

### 决策 3：前端保留健壮的提取函数，但收敛成单一入口

在 `frontend/src/api.ts` 抽出 `extractErrorMessage(body, fallback)`，四个调用点统一使用。它按顺序尝试：统一契约的 `message` → `detail` 是字符串时用它 → `detail` 是数组时取第一条的 `msg` → 都不是则用 `fallback`。

- 理由：即使后端统一了契约，前端仍然会遇到非本服务的错误响应——反向代理的 502 页面、网关返回的 HTML、非 JSON 文本。提取函数必须能优雅降级，不能因为结构不认识就崩掉或显示 `[object Object]`。
- 关键点：数组/对象**永远不直接**转成文案，只取字符串字段。这是消除 `[object Object]` 的根本保证，而不是"这里特殊处理一下"。
- 备选方案：直接用 `error?.message`。后端统一后它对绝大多数情况够用，但遇到代理错误页就彻底没有文案了。

### 决策 4：基础设施异常分类放在 infra 层

新增"哪些异常算基础设施类失败"的判定，放在 `app/infra/`（只有它知道底层用了哪些库），由 `get_session` 与 checkpointer 调用点共用。

- 理由：异常分类是"基础设施知识"——哪些库、哪些异常类型代表依赖故障，属于 infra 层的职责；放到 `app/core/exceptions.py` 会让 core 层反过来依赖 sqlalchemy / psycopg 这些具体库，破坏分层。
- 捕获范围：`SQLAlchemyError`（数据库）、`TimeoutError`（Python 3.11+ 起 `asyncio.TimeoutError` 即内置 `TimeoutError`，涵盖连接池等待超时）、`ConnectionError` 与 `OSError`（socket 层连接失败）。
- 刻意**不**捕获 `Exception`：那会把代码 bug 也翻译成"服务暂时不可用"，掩盖真问题（上一轮已明确这个边界）。
- 注意：`TimeoutError` 是内置 `OSError` 的子类，`ConnectionError` 也是 `OSError` 的子类，所以写 `OSError` 即可覆盖后两者。分类清单需要写清每项的含义，避免"为什么 TimeoutError 要单列"这类困惑。

### 决策 5：checkpointer 的失败在调用点收敛

`app/modules/chat_thread/service.py` 里删除会话时会调 `self.agent.checkpointer.adelete_thread(id)`，这一步用的是 psycopg 连接池，不走 SQLAlchemy。

- 决定：在该调用点包一层 try/except，把基础设施类异常收敛为 `SystemException`。
- 理由：checkpointer 是 LangGraph 的对象，包装整个 saver 不现实；失败点在业务代码里显式调用，就在那里显式收敛，最直接。
- 备选方案：包装 `AsyncPostgresSaver` 本身（写一个子类代理）。更彻底，但要覆盖 saver 的全部方法且容易漏，且 SSE 流里的调用在 LangGraph 内部，包装 saver 也拦不住。放弃。
- 边界说明：SSE 流内部的 checkpointer 访问（`aget_state`）由 `chat/service.py` 的 `except Exception` 兜底，转成流式错误提示，本次不额外细化（它已经不会漏 traceback 给客户端）。

### 决策 6：HTTP 状态码到中文文案的映射放在后端

`HTTPException` 的 `detail` 默认是英文（"Not Found" / "Method Not Allowed"）。后端按状态码映射成中文文案。

- 理由：前端是中文界面，英文文案直接暴露给用户不合适；而这段映射依赖"HTTP 语义的通用知识"，放后端更合适（后端本来就要产出 `message`）。
- 映射缺失时（未知状态码）用统一兜底文案，不把英文原文透出去。
- 异常自带了明确的 `detail` 字符串时优先用它——那通常是业务代码主动写的、已经想好怎么给用户看了。

## Risks / Trade-offs

- [404 / 405 / 422 的响应体结构变化（`{"detail"}` → `{"code","message"}`）会破坏未同步修改的调用方] → 已确认前端是唯一消费方，且本次同步修改 `api.ts` 的全部四个调用点；`ApiError.status` 语义不变，页面按 401 判断登录态的逻辑（`ApplicationPage.tsx:48`、`AdvisorPage.tsx:1180`）不受影响。
- [422 不再返回字段级错误，排查"为什么参数不合法"要多看一层日志] → 权衡后的取舍：英文原文对终端用户无意义，而详细信息在日志里一条不少。日志里带上路径与校验详情，排查成本可接受。
- [把 `TimeoutError` / `OSError` 归为基础设施失败，可能把某些本属代码 bug 的异常误判成 503] → 这两类异常在实践中几乎都是"等太久/连不上"，归为依赖故障是合理的；真正的代码 bug（TypeError、AttributeError）不在这两类里，仍走 500 兜底，语义边界清晰。
- [前端提取函数对未知结构只能回退到兜底文案，提示不够具体] → 可接受：未知结构意味着不是本服务的错误响应，本来也没有可展示的具体信息。
- [后端契约统一后，若将来引入网关/其他服务，前端需要重新适配] → 提取函数保留了多结构兼容能力，不会因为后端将来再变而崩掉。

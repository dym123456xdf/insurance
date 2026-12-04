# Proposal

## Why

上一轮把异常体系重构完成后（`BusinessException` / `SystemException` 并列 + 全局兜底 handler），还剩两个尾巴没解决：

**一、后端的错误响应体有两种形态。** 走 `main.py` 统一出口的异常（业务异常、系统异常、未预期异常）返回 `{"code": ..., "message": ...}`；但 FastAPI 自带的 `HTTPException`（404 / 405）与 `RequestValidationError`（422）走它自己的 handler，返回的是 `{"detail": ...}`。前端因此要在两个形态之间来回兼容。

**二、前端的错误文案提取逻辑散在四处且互相不一致，422 时会显示 "[object Object]"。** `frontend/src/api.ts` 里四个调用点各写各的：

| 位置 | 提取逻辑 | 遇到 422 时的结果 |
|---|---|---|
| `request()` | `error?.message ?? 兜底` | 退化成通用文案，丢掉具体信息 |
| `authorizedBusinessRequest()` | `error?.message ?? 兜底` | 同上 |
| `agentRequest()` | `error?.detail ?? error?.message ?? 兜底` | **detail 是数组** → `message` 变成 `"[object Object]"` |
| `streamChat()` | `error?.detail ?? error?.message ?? 兜底` | 同上 |

页面里这些文案是直接 `setError(reason.message)` 展示给用户的（`AdvisorPage.tsx` / `HomePage.tsx` / `ApplicationPage.tsx`），所以用户会看到 `[object Object]` 这种垃圾字符串。

**三、基础设施类失败的状态码不准。** 数据库相关的失败（连接失败、查询报错、提交失败、连接池耗尽超时）目前只有 `SQLAlchemyError` 家族会被收敛成 `SystemException`（503），其他形态的依赖故障——checkpointer 用的 psycopg 连接池、asyncio 超时、socket 连接失败——会漏到全局兜底 handler，变成 500 "服务器内部错误"。但它们的语义和数据库失败完全一样：**不是用户的错，是依赖挂了，用户稍后重试就行**。500 和 503 对前端和监控来说是两回事。

本变更把三件事一起收口：**后端统一错误响应契约 → 依赖故障统一映射为系统异常 → 前端按契约提取文案**。

## What Changes

- **BREAKING（对外契约）**：后端所有错误响应统一为 `{"code": string, "message": string}`。新增 `HTTPException` 与 `RequestValidationError` 两个 handler：
  - 404 / 405 等 HTTP 异常 → `{code: "HTTP_ERROR", message: <按状态码映射的中文文案或异常自带的 detail>}`，HTTP 状态码保持不变（401 仍是 401，前端按状态码判断登录态的逻辑不受影响）。
  - 422 请求参数校验失败 → `{code: "VALIDATION_ERROR", message: "请求参数不合法"}`，FastAPI 原本返回的字段级英文错误列表改为写进服务端日志，不返回给客户端。
- **BREAKING（对外契约）**：基础设施类失败统一映射为 `SystemException`（503 / `SYSTEM_ERROR`），不再以 500 暴露：
  - `get_session` 的捕获范围从 `SQLAlchemyError` 扩展到"基础设施类异常"（含连接池耗尽超时 `TimeoutError`、socket 层 `ConnectionError` / `OSError`）。
  - checkpointer（psycopg 连接池）的历史消息删除失败，收敛为 `SystemException`。
- 前端 `frontend/src/api.ts` 抽出**单一**错误文案提取函数，四个调用点统一使用；该函数兼容统一契约 `{"code","message"}`、FastAPI 校验错误 `{"detail": [{msg}]}`、FastAPI 通用错误 `{"detail": "..."}` 以及非 JSON 响应体，且**不会**把数组或对象直接转成文案（消除 `[object Object]`）。
- 前端原有的 `error?.detail ?? error?.message` 两套写法统一为新函数；`ApiError` 的 `status` 语义不变（401 判断继续可用）。

## Capabilities

### New Capabilities
- `error-handling`: 安心保后端对外错误响应的统一契约（响应体结构、错误码、状态码映射）、依赖故障到系统异常的映射规则，以及前端从错误响应中提取展示文案的行为。

### Modified Capabilities

（无：现有唯一能力 `user-auth` 讲的是登录交互，不涉及错误响应契约。）

## Impact

- 代码：
  - `agent-service/app/main.py` —— 新增 `HTTPException` / `RequestValidationError` handler；错误码常量；HTTP 状态码到中文文案的映射。
  - `agent-service/app/infra/database.py` —— `get_session` 的基础设施异常捕获范围；基础设施异常分类的归属（放在 infra 层，因为只有它知道底层用了哪些库）。
  - `agent-service/app/modules/chat_thread/service.py` —— checkpointer `adelete_thread` 失败的收敛。
  - `frontend/src/api.ts` —— 抽出错误文案提取函数，四个调用点统一使用。
- API：
  - 404 / 405 / 422 的响应体从 `{"detail": ...}` 变为 `{"code": ..., "message": ...}`（**破坏性**，但前端是唯一消费方，且本次同步修改）。
  - 422 的响应体不再包含字段级英文错误列表，改为统一中文文案 + 服务端日志。
  - HTTP 状态码语义完全不变（401/403/404/405/422 保持原值），前端按状态码做的判断不受影响。
  - 基础设施类失败的 500 → 503。
- 前端：页面上的错误提示文案会从 `[object Object]` / 通用兜底变为具体可读的中文文案。
- 依赖与配置：无新增/移除依赖，无配置项变更。
- 测试：`agent-service` 仍无自动化测试框架，本变更以手工构造错误路径验证；前端以 `npm run build`（含 `tsc` 类型检查）验证。
- 文档：仓库内无其它文档引用这些响应体结构，无需同步。

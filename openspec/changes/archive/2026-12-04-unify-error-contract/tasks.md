# Tasks

## 1. 后端统一错误响应契约

- [x] 1.1 在 `agent-service/app/main.py` 注册 `HTTPException` handler：响应状态码取 `exc.status_code`，响应体为 `{"code": "HTTP_ERROR", "message": <中文文案>}`。文案优先用异常自带的非空字符串 `detail`，否则按状态码映射（404→"请求的接口不存在"、405→"请求方法不被允许"、401→"未登录或登录已过期"、403→"没有访问权限"），未命中映射时用统一兜底文案，不透出英文原文。验证：请求不存在的路径返回 404 + `{"code":"HTTP_ERROR","message":"请求的接口不存在"}`；用错误方法访问已存在路径返回 405 + 同样的结构。
- [x] 1.2 在 `agent-service/app/main.py` 注册 `RequestValidationError` handler：响应状态码 422，响应体为 `{"code": "VALIDATION_ERROR", "message": "请求参数不合法"}`；字段级校验详情（`exc.errors()`）用 `logger.warning` 写入服务端日志，不返回客户端。验证：带非法 `x-user-id: abc` 请求会话列表，返回 422 + `{"code":"VALIDATION_ERROR","message":"请求参数不合法"}`，且响应体中不出现英文的 `msg` 文本。
- [x] 1.3 复核前三个 handler（`BusinessException` / `SystemException` / `Exception`）与新增两个 handler 的响应体结构完全一致（都是 `code` + `message` 两个字段），且 `ApiError.status` 依赖的 HTTP 状态码语义未变。验证：逐条构造异常路径，确认状态码与响应体结构符合 `specs/error-handling/spec.md` 的要求。

## 2. 基础设施类失败映射为系统异常

- [x] 2.1 在 `agent-service/app/infra/` 下新增基础设施异常分类（放在 infra 层而不是 core 层，因为只有它知道底层用了哪些库），明确列出"算依赖故障"的异常类型：数据库异常、连接池等待超时、内置 `TimeoutError`（Python 3.11+ 起 `asyncio.TimeoutError` 即它）、socket 层的 `ConnectionError` 与 `OSError`；并在注释中写明每项的含义与"刻意不捕获 `Exception`"的边界。验证：读代码确认清单里没有 `Exception` 本身，代码 bug 不在清单内。
- [x] 2.2 把 `agent-service/app/infra/database.py` 的 `get_session()` 的捕获范围由 `SQLAlchemyError` 扩展为第 2.1 步的分类，`SQLAlchemyError` 保持在列（连接池耗尽的 `sqlalchemy.exc.TimeoutError` 已是它的子类，实测确认）。验证：构造一条必然触发数据库异常的请求（查询不存在的表），返回 503 + `{"code":"SYSTEM_ERROR","message":"服务暂时不可用，请稍后重试"}`，且响应体不含数据库原始报错；服务端日志有完整堆栈。
- [x] 2.3 在 `agent-service/app/modules/chat_thread/service.py` 的 checkpointer 调用点（删除会话时的 `adelete_thread`）包一层，把基础设施类异常收敛为 `SystemException`，让删除会话在历史消息存储不可用时返回 503 而非 500。验证：构造 checkpointer 调用失败（或以 mock 触发），确认响应为 503 + `SYSTEM_ERROR`；正常删除会话仍返回 204。

## 3. 前端统一错误文案提取

- [x] 3.1 在 `frontend/src/api.ts` 新增 `extractErrorMessage(body, fallback)`：依次尝试统一契约的 `message` → `detail` 为字符串时取该字符串 → `detail` 为数组时取第一条的 `msg` 字符串 → 都不满足则返回 `fallback`。数组与对象 MUST NOT 直接转成文案。验证：对四种输入形态（`{code,message}`、`{detail:"文本"}`、`{detail:[{msg:"文本"}]}`、`null`）分别断言返回值正确，且数组输入的返回值不含 `[object Object]`。
- [x] 3.2 把 `request()`、`authorizedBusinessRequest()`、`agentRequest()`、`streamChat()` 四处内联的 `error?.detail ?? error?.message ?? ...` 全部替换为调用 `extractErrorMessage`，删除重复逻辑。验证：grep 确认 `api.ts` 中不再出现内联的 `error?.detail` / `error?.message` 提取写法；`ApiError` 的 `status` 构造参数不变。
- [x] 3.3 执行 `npm run build`（含 `tsc` 类型检查），确认类型检查与打包均无报错；`npm run lint` 亦无报错。验证：两条命令退出码均为 0。

## 4. 验证与回归

- [x] 4.1 后端全路径回归：启动真实服务，逐条触发业务异常（非法会话 ID）、系统异常（数据库错误）、参数校验失败（非法 `x-user-id`）、HTTP 异常（不存在的路径、错误方法）、未预期异常，确认各自的 HTTP 状态码与响应体结构符合 `specs/error-handling/spec.md`；确认所有响应体中都不含异常堆栈、英文校验详情或第三方服务原始报错。验证：逐条记录实际请求的响应码与 JSON。
- [x] 4.2 前端回归：启动前后端，用浏览器触发一次 422（非法 `x-user-id`）与一次业务异常，确认页面展示的是可读中文文案，且不出现 `[object Object]`、`undefined` 等非文案内容。验证：实际页面逐项断言。
- [x] 4.3 确认原有功能未回归：产品列表、会话增删改查、SSE 流式对话、健康检查均正常；`x-user-id` 非法仍返回 422（前端按状态码判断登录态的逻辑不受影响）。验证：实际请求均返回预期状态码。
- [x] 4.4 执行 `openspec validate unify-error-contract --strict`，确认 spec 与产物全部合规；同步更新 `openspec/specs/` 主规格（如需，归档时自动完成）。验证：validate 无报错。

## 5. 验证记录

### 5.1 后端响应码与响应体（真实服务逐条请求）

| 场景 | 请求 | 状态码 | 响应体 |
|---|---|---|---|
| 健康检查 | `GET /health` | 200 | `{"status":"ok"}` |
| 路由不存在 | `GET /api/v1/does-not-exist` | 404 | `{"code":"HTTP_ERROR","message":"请求的接口不存在"}` |
| 方法不允许 | `POST /health` | 405 | `{"code":"HTTP_ERROR","message":"请求方法不被允许"}` |
| 参数校验失败 | `GET /api/v1/chat-threads`（`x-user-id: abc`） | 422 | `{"code":"VALIDATION_ERROR","message":"请求参数不合法"}` |
| 业务异常 | `GET /api/v1/chat-threads/{uuid}/messages`（会话不存在） | 400 | `{"code":"CHAT_THREAD_NOT_FOUND","message":"当前会话不存在 或者 不属于当前用户"}` |
| 数据库故障 | 引擎指向死端口，查询必然失败 | 503 | `{"code":"SYSTEM_ERROR","message":"服务暂时不可用，请稍后重试"}` |
| checkpointer 故障 | `adelete_thread` 抛 `psycopg.OperationalError` | 503 | `{"code":"SYSTEM_ERROR","message":"服务暂时不可用，请稍后重试"}` |
| 未预期异常 | 抛 `RuntimeError` | 500 | `{"code":"INTERNAL_ERROR","message":"服务器内部错误，请稍后重试"}` |

- 所有响应体都只有 `code` + `message` 两个字段，不含堆栈、英文校验详情、第三方原始报错。
- 422 的字段级英文详情只出现在服务端日志（`logger.warning` 记录 `exc.errors()`）。
- 状态码语义未变：`ApiError.status` 仍是原值，前端 `isUnauthorized`（`status === 401`）逻辑不受影响。

### 5.2 前端（真实浏览器 + 真实后端）

- `extractErrorMessage` 对 12 种输入形态逐一断言通过：`{code,message}`、`{detail:"文本"}`、`{detail:[{msg:"文本"}]}`、`null`、`undefined`、`{}`、空串、非字符串 message、空数组、无 msg 的数组项、非对象。
- 浏览器实测：422 时页面展示"请求参数不合法"；业务异常时页面展示"当前会话不存在 或者 不属于当前用户"；两种情况下页面均不出现 `[object Object]`、`undefined`。
- 正常路径无回归：产品列表、会话增删改查（创建/重命名/查历史/删除/删除后再查）、SSE 流式对话、健康检查均正常。
- `npm run build`（含 `tsc`）与 `npm run lint` 退出码均为 0。


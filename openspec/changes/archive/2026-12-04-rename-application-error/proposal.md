# Proposal

## Why

`agent-service` 的业务异常基类叫 `ApplicationError`（应用业务异常基类），但它实际承载的语义是"业务规则不满足"——比如会话不存在（`ChatThreadNotFoundException`）。`Application` 这个词在 Python 生态里通常指整个应用（`app.main`、`app.core`），用它命名异常基类容易让人误以为这是"应用级/系统级"异常，与 `ModelCallError` 这类"上游依赖异常"混在一起时边界不清。把它改名为 `BusinessException`，让"业务异常 vs 外部依赖异常"这对概念在命名上直接自解释，后续新增业务异常时不再需要额外解释基类到底管什么。

## What Changes

- 将 `app/core/exceptions.py` 中的基类 `ApplicationError` 重命名为 `BusinessException`，默认错误码由 `APPLICATION_ERROR` 同步改为 `BUSINESS_EXCEPTION`，其余属性（`status_code`、`code`、`message`、`__init__` 签名与语义）保持不变。
- 将 `app/modules/chat_thread/exceptions.py` 中 `ChatThreadNotFoundException` 的基类改为 `BusinessException`，并同步更新 import。
- 将 `app/main.py` 中统一异常处理器的注册与处理函数改为 `BusinessException`，处理函数名由 `handle_application_error` 改为 `handle_business_exception`，日志文案中的类名引用同步更新。
- **BREAKING（内部契约）**：把 `ModelCallError` 泛化为 `SystemException`（系统异常），与 `BusinessException` 构成语义并列的两种异常——前者是"我依赖的组件出问题了"（上游模型挂了 / 数据库宕机 / 第三方库炸了），后者是"用户的输入或操作有问题"。`ModelCallError` 这个具体名字被移除，因为它无法覆盖非模型类的依赖故障。
- **BREAKING（内部契约）**：`main.py` 为 `SystemException` 补注册独立的异常处理器（503 / `SYSTEM_ERROR`），响应体结构由共享的 `_error_response()` 保证与业务异常一致。
- **BREAKING（内部契约）**：`SystemException.__init__` 不再接受 `message` 参数（对外文案固定为"服务暂时不可用，请稍后重试"），内部原因只通过 `cause` 传入；抛出点由 `ModelCallError(f"...{e}", cause=e)` 改为 `SystemException(cause=e)`，避免第三方服务的原始报错随响应体泄漏给浏览器。
- 不保留 `ApplicationError` 兼容别名（该名字在仓库内仅 3 处引用，均在本次改动范围内）。
- **BREAKING（内部契约）**：DB 层的异常在 `app/infra/database.py` 的 `get_session()` 依赖里统一收敛——`SQLAlchemyError` → `SystemException`（查询报错、提交失败、连接池耗尽、DB 宕机等一律 503 / `SYSTEM_ERROR`）。
- **BREAKING（内部契约）**：`main.py` 增加全局兜底 `@app.exception_handler(Exception)`，未预期的异常统一返回 500 + `{"code": "INTERNAL_ERROR", "message": "服务器内部错误，请稍后重试"}`；同时固定 `FastAPI(debug=False)`（Starlette 在 debug 模式下会绕过该 handler 直接回 traceback），并移除失去意义的 `APP_DEBUG` 配置项。
- 纯内部重构，不改变对外接口的 HTTP 状态码、错误响应体结构与各子类的错误码取值。

## Capabilities

### New Capabilities

（无：本次为纯重构，不引入新能力。）

### Modified Capabilities

（无：对外可观察行为不变，不涉及任何既有 spec 的需求变更。）

> 说明：本次变更不含任何 spec 增量，已在 `.openspec.yaml` 中声明 `skip_specs: true`。

## Impact

- 代码：
  - `agent-service/app/core/exceptions.py` —— 基类类名、默认错误码；`ModelCallError` 泛化为 `SystemException`，与 `BusinessException` 并列。
  - `agent-service/app/modules/chat_thread/exceptions.py` —— import 与基类引用。
  - `agent-service/app/main.py` —— import、两个异常处理器注册、共享的 `_error_response()`。
  - `agent-service/app/agents/intent_router.py`、`agent-service/app/agents/chitchat.py` —— 抛出点改为 `SystemException(cause=e) from e`。
  - `agent-service/app/agents/orchestrator.py`、`agent-service/app/modules/chat/service.py` —— 捕获点由 `ModelCallError` 放宽为 `SystemException`。
  - `agent-service/app/infra/database.py` —— `get_session()` 里把 `SQLAlchemyError` 收敛成 `SystemException`。
  - `agent-service/app/core/config.py`、`agent-service/.env`、`agent-service/.env.example` —— 移除 `APP_DEBUG`。
- API：无破坏性变更。响应体仍为 `{"code": ..., "message": ...}`，`status_code` 取自各异常类；默认错误码 `APPLICATION_ERROR` → `BUSINESS_EXCEPTION` 属字符串重命名，当前所有在用的异常子类均覆写了 `code`，实际响应中不会出现该默认值。前端不按错误码字符串分支（只读 `message` 与 HTTP 状态码），因此错误码从 `MODEL_CALL_FAILED` 变为 `SYSTEM_ERROR` 不影响前端。
- 安全：修复了多处信息泄漏——① 系统异常的 `message` 原本承载上游服务的原始报错，经统一出口返回时会把这些细节（含可能的鉴权信息）发给浏览器，现在对外文案固定、内部原因只进日志；② 固定 `debug=False` + 全局兜底 handler，未预期异常的完整 traceback 不再返回浏览器，只进服务端日志。
- 附带修复：`frontend/src/api.ts` 中一处 UTF-8/GBK 编码错乱的中文串（`'璇锋眰澶辫触锛岃璇锋眰鍚庝閲嶈瘯'`），该字符串会作为兜底提示直接显示给用户，已修正为"请求失败，请稍后重试"。
- 依赖与配置：无新增/移除依赖，无配置项变更。
- 测试：`agent-service` 当前无自动化测试覆盖，改动需以导入检查 + 手工触发异常路径的方式验证。
- 文档：仓库内无其它文档引用 `ApplicationError`，无需同步。

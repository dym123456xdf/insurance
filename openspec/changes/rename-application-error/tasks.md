# Tasks

## 1. 基类改名

- [x] 1.1 在 `agent-service/app/core/exceptions.py` 中把类 `ApplicationError` 重命名为 `BusinessException`，默认错误码由 `APPLICATION_ERROR` 改为 `BUSINESS_EXCEPTION`，类注释中的"应用业务异常基类"改为"业务异常基类"，`status_code` / `message` 默认值与 `__init__` 签名保持不变。验证：阅读该文件确认类名、默认错误码、构造逻辑三处一致。
- [x] 1.2 同一文件中把原 `ModelCallError` 泛化为 `SystemException`（系统异常），与业务异常基类构成语义并列的两个类（`SystemException` 直接继承 `Exception`），并在 docstring 里写明它们是两种并列语义。同时把 `SystemException.message` 固定为对外文案、`__init__` 只保留 `cause` 参数，避免第三方服务的原始报错随响应体泄漏。验证：grep `ApplicationError` / `ModelCallError` / `SystemError` 在该文件内零命中，`SystemException` 的 `status_code=503` / `code="SYSTEM_ERROR"` 正确，`SystemException("x")` 会因参数不合法抛 `TypeError`。

## 2. 业务模块异常同步

- [x] 2.1 在 `agent-service/app/modules/chat_thread/exceptions.py` 中把 `from app.core.exceptions import ApplicationError` 改为导入 `BusinessException`，并把 `ChatThreadNotFoundException(ApplicationError)` 的基类改为 `BusinessException`。验证：grep 确认该文件不再出现 `ApplicationError`，且 `status_code=400` / `code="CHAT_THREAD_NOT_FOUND"` / `message` 三项保持原值。

## 3. 统一异常处理器同步

- [x] 3.1 在 `agent-service/app/main.py` 中把 `from app.core.exceptions import ApplicationError` 改为导入 `BusinessException`，把 `@app.exception_handler(ApplicationError)` 改为 `@app.exception_handler(BusinessException)`。验证：grep 确认该文件不再出现 `ApplicationError`。
- [x] 3.2 把处理函数由 `handle_application_error` 改名为 `handle_business_exception`（含参数类型标注 `exc: ApplicationError` → `exc: BusinessException`），并把上方注释"把 ApplicationError 翻译成规范的错误响应"同步更新为 `BusinessException`。验证：文件中 `handle_business_exception` 与 `BusinessException` 拼写一致，响应体的 `status_code` / `code` / `message` 三个字段逻辑未改动。
- [x] 3.3 为并列的 `SystemException` 补注册独立的异常处理器，并把两种异常的响应体构造抽成共享的 `_error_response()`，保证对外契约一致（`SystemException` → 503 / `SYSTEM_ERROR`）。验证：grep 确认 `main.py` 中同时存在 `handle_business_exception` 与 `handle_system_error` 两个 handler，且都走 `_error_response()`。
- [x] 3.4 把 `app/agents/intent_router.py`、`app/agents/chitchat.py` 两处抛出点由 `ModelCallError(f"...{e}", cause=e) from e` 改为 `SystemException(cause=e) from e`，把内部细节从对外文案移到 `cause`；`app/agents/orchestrator.py`、`app/modules/chat/service.py` 两处捕获点由 `ModelCallError` 放宽为 `SystemException`（任何依赖故障都走同一条友好提示路径）。验证：grep 确认全仓无 `ModelCallError` / `SystemError` 残留。
- [x] 3.5 在 `app/infra/database.py` 的 `get_session()` 依赖里把 `SQLAlchemyError` 收敛成 `SystemException`（`raise SystemException(cause=e) from e`），只捕获 `SQLAlchemyError`，不误伤业务异常与代码 bug。验证：构造一条会触发 SQL 错误的请求，确认返回 503 + `SYSTEM_ERROR`，且服务端日志有"数据库操作失败"与完整堆栈。
- [x] 3.6 在 `main.py` 注册全局兜底 `@app.exception_handler(Exception)`，返回 500 + `{"code": "INTERNAL_ERROR", "message": "服务器内部错误，请稍后重试"}`，堆栈只进日志；同时把 `FastAPI(debug=...)` 固定为 `False`（Starlette 在 debug 模式下会绕过该 handler 直接回 traceback），并移除失去意义的 `APP_DEBUG` 配置项（`AppSettings` / `.env` / `.env.example`）。验证：构造一条抛 `TypeError` 的请求，确认响应体是干净的 JSON 而非 traceback，且 404 / 422 仍走 FastAPI 自带处理不受影响。

## 4. 验证与回归

- [x] 4.1 在 `agent-service` 目录执行全仓检索，确认除 `.venv` 与 `.git` 外不再出现 `ApplicationError`，同时确认 `BusinessException`、`BUSINESS_EXCEPTION`、`handle_business_exception` 三处新标识符均已就位。验证：grep 结果符合预期。
- [x] 4.2 执行导入检查，确认模块可正常加载且异常继承关系正确：在 `agent-service` 目录下运行 `python -c "from app.core.exceptions import BusinessException, ModelCallError; from app.modules.chat_thread.exceptions import ChatThreadNotFoundException; print(issubclass(ModelCallError, BusinessException), issubclass(ChatThreadNotFoundException, BusinessException), BusinessException().code)"`，期望输出 `True True BUSINESS_EXCEPTION`。
- [x] 4.3 验证统一异常出口仍生效：启动服务后触发一条业务异常路径（如访问一个不存在的会话 ID），确认响应体仍为 `{"code": "CHAT_THREAD_NOT_FOUND", "message": "..."}` 且 HTTP 状态码为 400。验证：实际请求返回预期 JSON 与状态码。
- [x] 4.4 验证 `SystemException` 的统一出口：构造一个抛出 `SystemException(cause=...)` 的临时路由，确认响应为 503 + `{"code": "SYSTEM_ERROR", "message": "服务暂时不可用，请稍后重试"}`，且 `cause` 里的内部细节没有出现在响应体中（只进日志）。验证：实际请求的 JSON 中不含内部细节字符串。
- [x] 4.5 修复 `frontend/src/api.ts` 中一处 UTF-8/GBK 编码错乱的兜底提示文案（原本会显示乱码给用户）。验证：三处兜底文案统一为"请求失败，请稍后重试"；对 `frontend/src`、`agent-service/app`、`openspec` 全量扫描常见乱码片段，零命中；`npm run build`（含 `tsc` 类型检查）通过。
- [x] 4.6 全链路回归：启动真实服务，确认产品列表、会话 CRUD、SSE 对话、健康检查均正常；非法会话 ID 返回 400 + `CHAT_THREAD_NOT_FOUND`；`x-user-id` 非法返回 422（FastAPI 自带校验，不受兜底 handler 影响）；404 仍返回 `{"detail":"Not Found"}`；服务端日志无异常堆栈泄漏到响应体。

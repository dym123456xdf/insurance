# Tasks

## 1. 测试基础设施与配置项调整

- [x] 1.1 在 `agent-service/pyproject.toml` 增加 uv dev 依赖组：`[dependency-groups] dev = ["pytest>=8.0", "pytest-asyncio>=0.24"]`，执行 `uv sync` 后确认 `uv run pytest --version` 可用，且生产依赖列表未被改动。验证：`uv run pytest --version` 输出 pytest 版本号；`pyproject.toml` 的 `[project].dependencies` 与变更前逐行一致。
  - ⚠️ 备注：`pyproject.toml` 已改好，`[project].dependencies` 生产依赖逐行未动；但**本环境无法执行 `uv sync`**——镜像站对 uv 客户端返回 403（curl 同 URL 返回 200），本地 wheel 安装也被权限策略拦截。**`uv.lock` 未更新**，需要在有网环境执行一次 `uv sync`（会补上 pytest 的锁文件条目）。
- [x] 1.2 新建 `agent-service/tests/` 目录与 `agent-service/tests/__init__.py`，新建 `agent-service/tests/conftest.py`（保证测试能 import `app` 包：把 `agent-service` 目录加入 `sys.path`）。验证：`cd agent-service && uv run python -c "import app.core.exceptions"` 在测试上下文中可导入成功。
- [x] 1.3 在 `agent-service/app/core/config.py` 中删除从未被使用的 `AppSettings.debug` 字段；新增 `AppSettings.cors_origins: list[str]`（对应环境变量 `CORS_ORIGINS`），默认值 `["http://localhost:5173", "http://127.0.0.1:5173"]`。该字段需用 `pydantic_settings.NoDecode` 注解禁用 JSON 自动解析，并用 `field_validator(mode="before")` 按逗号切分并 `strip` 每个元素。验证：`grep -rn "app.debug\|settings.app.debug" agent-service/app` 无结果；`CORS_ORIGINS=http://a.com,http://b.com uv run python -c "from app.core.config import settings; print(settings.app.cors_origins)"` 输出 `['http://a.com', 'http://b.com']`；不设该环境变量时输出默认值。
- [x] 1.4 在 `agent-service/.env.example` 补充 `CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173`（附一行中文注释说明用途与格式）。验证：文件内含该行，且 `.env.example` 其余内容未被改动。

## 2. 错误响应纯函数抽取（含单测）

- [x] 2.1 新建 `agent-service/app/common/error_responses.py`（落 **common** 层：对外错误契约与既有的 `common/schemas.py` 同族）：迁入错误码常量 `HTTP_ERROR_CODE = "HTTP_ERROR"`、`VALIDATION_ERROR_CODE = "VALIDATION_ERROR"`，HTTP 状态码 → 中文文案映射 `HTTP_STATUS_MESSAGES`、兜底文案 `HTTP_ERROR_FALLBACK_MESSAGE`、校验失败文案 `VALIDATION_ERROR_MESSAGE`；提供纯函数 `resolve_http_message(status_code: int, detail: Any) -> str` 与 `build_error_body(code: str, message: str) -> dict[str, str]`。该模块**不得 import FastAPI / Starlette**，只允许标准库（其中 `from http.client import responses as HTTP_STATUS_PHRASES` 用于识别 Starlette 自动填充的英文默认短语）。验证：`grep -n "fastapi\|starlette" agent-service/app/common/error_responses.py` 无匹配。
- [x] 2.2 新建 `agent-service/tests/test_error_responses.py`，用 pytest 覆盖 `resolve_http_message` 的全部分支：① 业务自定义 detail（非空且不等于英文默认短语）→ 原样返回；② 404 且 detail 为空或等于 "Not Found" → "请求的接口不存在"；③ 405 且 detail 等于 "Method Not Allowed" → "请求方法不被允许"；④ 401 → "未登录或登录已过期"；⑤ 403 → "没有访问权限"；⑥ 未收录的状态码（如 418）→ "请求失败，请稍后重试"；⑦ 英文默认短语**绝不**出现在结果中。验证：`cd agent-service && uv run pytest tests/test_error_responses.py -v` 全部通过。
  - ⚠️ 备注：测试文件已写好，但**本环境装不上 pytest**（见 1.1）。已用等价的标准库断言脚本逐条验证同一组分支（17 项断言全部通过），待有网环境装好 pytest 后再跑一次 `uv run pytest -v` 复核。
- [x] 2.3 在 `agent-service/tests/test_error_responses.py` 中追加 `build_error_body` 的断言：返回体恰好为 `{"code": ..., "message": ...}` 两个键，不含 `detail` / 堆栈等额外字段。验证：`uv run pytest tests/test_error_responses.py -v` 全部通过。

## 3. 异常处理器迁移

- [x] 3.1 新建 `agent-service/app/common/exception_handlers.py`（落 **common** 层：对应 Java 的 `common/web/GlobalExceptionHandler`，是全局横切的 web 公共机制），提供 `register_exception_handlers(app: FastAPI) -> None`，把 `main.py` 中 5 个 handler 原样迁入（`BusinessException` / `SystemException` / `Exception` / `HTTPException` / `RequestValidationError`）：响应体、HTTP 状态码、日志级别与日志文案一律不变；`HTTPException` 的 `headers=exc.headers` 必须保留；`RequestValidationError` 的字段级详情仍只进 `logger.warning`，不进响应体。验证：迁移后 `agent-service/app/main.py` 中不再出现 `@app.exception_handler` 装饰器（`grep -c "app.exception_handler" agent-service/app/main.py` 结果为 0）。
- [x] 3.2 迁入过程中把原 `_error_response(exc)` 改为调用 `error_responses.build_error_body(...)`（行为等价：`BusinessException` 取 `exc.code` / `exc.message` 与 `exc.status_code`，`SystemException` 同理），把原 `_http_exception_message(exc)` 改为在 handler 内解包 `exc.status_code` / `exc.detail` 后调用 `error_responses.resolve_http_message(...)`。验证：`grep -n "_error_response\|_http_exception_message" agent-service/app/common/exception_handlers.py` 中调用点全部指向 `app.common.error_responses`；响应体字段与状态码不变（见任务 10.2 的核对清单）。
- [x] 3.3 校验 common 层没有反向依赖：确认 `agent-service/app/common/` 下所有文件**不 import** `app.infra` / `app.agents` / `app.rag` / `app.modules`。验证：`grep -rn "from app\.\(infra\|agents\|rag\|modules\)" agent-service/app/common/` 无匹配；`grep -rn "from app.core" agent-service/app/common/` 命中（common → core 依赖成立）。

## 4. 跨域白名单迁移（不单独成文件）

- [x] 4.1 在 `agent-service/app/main.py` 的 `create_app()` 内装配 CORS：`allow_origins=settings.app.cors_origins`、`allow_credentials=True`、`allow_methods=["*"]`、`allow_headers=["*"]`；删除 `main.py` 中硬编码的 `CORS_ORIGINS` 常量。**不新建独立的 middleware 文件**——6 行参数不值得单开一个文件，装配中间件本就是组装根的职责。验证：`grep -rn "CORS_ORIGINS" agent-service/app` 仅命中 `config.py`（配置定义）与 `main.py`（取值使用）两处；`grep -rn "middleware.py" agent-service/app` 无匹配。

## 5. 应用生命周期迁移

- [x] 5.1 新建 `agent-service/app/lifecycle.py`（放 `app/` 根，**不是 `app/core/`**——它要编排 infra / rag / agents，放进 core 会让 core 反向依赖 infra，破坏单向分层），把 `main.py` 的 `lifespan` 上下文管理器原样迁入：资源初始化顺序保持 **业务库探活 → Checkpointer → Agent**；`AsyncExitStack` 的登记顺序保持 **RAG → 业务库 → Checkpointer**（关闭时自动逆序）；`app.state.agent` 与 `app.state.checkpointer` 的赋值仍发生在 `yield` 之前；重依赖（`app.agents.orchestrator` / `app.infra.checkpointer` / `app.infra.database` / `app.rag`）仍然**只在 lifespan 函数体内延迟 import**，模块顶层不得 import 它们。验证：`grep -n "^from app\.\|^import app\." agent-service/app/lifecycle.py` 无匹配（顶层无 app.* 导入）；`grep -n "from app" agent-service/app/lifecycle.py` 仅命中函数体内的延迟 import 行。
- [x] 5.2 校验分层未被破坏：① `agent-service/app/core/` 下所有文件**不 import** 任何项目内部包（core 是最底层叶子）；② `agent-service/app/common/` 下所有文件**只**允许 import `app.core`（common 在 core 之上），**不得** import `app.infra` / `app.rag` / `app.agents` / `app.modules`。验证：`grep -rn "from app\." agent-service/app/core/` 无匹配；`grep -rn "from app\.\(infra\|rag\|agents\|modules\)" agent-service/app/common/` 无匹配。
- [x] 5.3 迁移后确认「import `app.main` 不会连接外部服务」这一既有性质仍然成立：`app/main.py` 与其 import 链上不得触发 `app.rag`（Milvus 客户端）与 `app.agents`（模型客户端）的 import。验证：`cd agent-service && uv run python -c "import app.main; import sys; print('app.rag' in sys.modules, 'app.agents' in sys.modules)"` 输出 `False False`。

## 6. 健康检查模块与路由聚合表

- [x] 6.1 新建 `agent-service/app/modules/health/__init__.py` 与 `agent-service/app/modules/health/router.py`：`router = APIRouter(prefix="/health", tags=["健康检测"])`，提供 `GET /health` 返回 `{"status": "ok"}`，健康检查日志保持 `logger.debug` 级别（不刷屏）。验证：`grep -n "prefix=\"/health\"" agent-service/app/modules/health/router.py` 命中；接口路径与响应体与迁移前完全一致（见任务 9.2）。
- [x] 6.2 新建 `agent-service/app/modules/routers.py`，导出聚合表 `ROUTERS = (chat_router, chat_thread_router, product_router, health_router)`（每个 router 从各自模块导入），并加注释说明「新增业务模块只需在此处追加一行」。验证：`grep -n "health_router" agent-service/app/modules/routers.py` 命中；该模块的 import 链不引入 Milvus / 模型客户端。

## 7. 启动入口

- [x] 7.1 新建 `agent-service/app/cli.py`，提供 `run() -> None`：用 `settings.app.host` / `settings.app.port` 启动 uvicorn，导入路径保持 `"app.main:app"`，保留 Windows 下 `loop="asyncio:SelectorEventLoop"` 的兼容分支。验证：`cd agent-service && uv run python -m app.cli` 能起服务且监听 `settings.app.port`；`grep -n "app.main:app" agent-service/app/cli.py` 命中。
- [x] 7.2 在 `agent-service/app/main.py` 末尾保留 `if __name__ == "__main__":` 分支，委托调用 `app.cli.run()`（延迟 import，避免 `app.main` 顶层依赖 `app.cli`）。验证：`cd agent-service && uv run python -m app.main` 能起服务；`uvicorn app.main:app` 导入路径不变。

## 8. main.py 收敛为组装根

- [x] 8.1 重写 `agent-service/app/main.py`：`create_app()` 只做「创建 app（`title=settings.app.name`、`debug=False`、`lifespan=lifespan`）→ `add_middleware(CORSMiddleware, ...)` → `register_exception_handlers(app)` → 遍历 `ROUTERS` 调 `app.include_router(...)` → 返回 app」；文件末尾保留 `app = create_app()` 与 `__main__` 委托。删除文件中所有已迁出的常量、闭包函数与内嵌路由。验证：`wc -l agent-service/app/main.py` 显著小于迁移前（当前 290 行）；`grep -n "def \|^CORS\|^HTTP_" agent-service/app/main.py` 只剩 `create_app` / `run` 委托相关定义。
- [x] 8.2 更新 `agent-service/app/main.py` 顶部的模块 docstring：改为一张「各关注点该去哪个文件改」的导航表（错误响应契约 → `app/common/error_responses.py`；全局异常处理器 → `app/common/exception_handlers.py`；生命周期 → `app/lifecycle.py`；业务路由 → `app/modules/<模块>/router.py`；路由聚合 → `app/modules/routers.py`；启动入口 → `app/cli.py`；最底层能力（配置 / 日志 / 异常基类 / 模型客户端）→ `app/core/`；公共契约与基类 → `app/common/`），并保留「重依赖延迟到启动期」的原则说明。验证：docstring 中列出的每个文件路径都真实存在（逐个 `ls` 核对）。
- [x] 8.3 日志初始化位置收口：`configure_logging(settings.logging.level)` 从 `main.py` 模块级挪到 `create_app()` 内部第一步（保证任何日志输出前完成配置），`main.py` 顶层不再有模块级副作用调用。验证：启动服务后第一条日志即为结构化格式且不含重复的 handler 输出。

## 9. 模型客户端适配归位（core → infra）

- [x] 9.1 把 `agent-service/app/core/llm.py` 移到 `agent-service/app/infra/llm.py`（内容不变，只改归属），并把 4 处 import 从 `from app.core.llm import build_chat_model` 改为 `from app.infra.llm import build_chat_model`（`app/agents/intent_router.py`、`app/agents/chitchat.py`、`app/agents/insurance_advisor.py`、`app/rag/pipeline.py`）。验证：`grep -rn "from app.core.llm" agent-service/app` 无匹配；`grep -rn "from app.infra.llm" agent-service/app` 命中 4 处。
- [x] 9.2 在 `agent-service/app/infra/llm.py` 中新增 `build_embedding_model()`，构造 `OllamaEmbeddings`（`model=settings.rag.embedding_model`、`dimensions=settings.rag.embedding_dimensions`）；`OllamaEmbeddings` 的 import 放在函数体内（避免 `agents` 侧为了聊天模型而连带拉进 ollama 依赖）。验证：`grep -n "def build_embedding_model" agent-service/app/infra/llm.py` 命中。
- [x] 9.3 在 `agent-service/app/core/config.py` 的 `RAGSettings` 中新增 `embedding_model`（默认 `"qwen3-embedding:0.6b"`）与 `embedding_dimensions`（默认 `1024`），并在 `agent-service/.env.example` 补充 `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` 样例。默认值必须与原硬编码值**逐字一致**。验证：`.venv/bin/python -c "from app.core.config import settings; print(settings.rag.embedding_model, settings.rag.embedding_dimensions)"` 输出 `qwen3-embedding:0.6b 1024`。
- [x] 9.4 修改 `agent-service/app/rag/__init__.py`：把硬编码的 `OllamaEmbeddings(model="qwen3-embedding:0.6b", dimensions=1024)` 改为调用 `build_embedding_model()`；**构造时机不变**（仍在模块 import 期执行），其余初始化顺序（embeddings → vector_store → pipeline → retriever）完全不动。验证：`grep -n "OllamaEmbeddings" agent-service/app/rag/__init__.py` 无匹配；`grep -n "build_embedding_model" agent-service/app/rag/__init__.py` 命中。
- [x] 9.5 校验归位后的分层：`app/core/` 下三个文件（config / logging / exceptions）**零内部包依赖**；`app/infra/llm.py` 只依赖 `app.core.config` 与第三方 SDK。验证：`grep -rn "from app\." agent-service/app/core/` 无匹配；`grep -n "from app" agent-service/app/infra/llm.py` 仅命中 `from app.core.config import settings`。
- [x] 9.6 行为等价核对：启动服务，确认 `app.agents.insurance_advisor` 与 `app.rag.pipeline` 的初始化日志都正常出现（说明 chat model 与 embedding model 两处调用点都没被改坏），且 `GET /api/v1/chat-threads` 仍返回 200。验证：真实启动 `python -m app.main`，日志中「RAG Pipeline 初始化完成」与「保险顾问Agent初始化完毕」均出现，接口返回 200。

## 10. 行为等价核对与文档收尾

- [x] 10.1 启动服务并核对**启动/关闭生命周期**：启动日志顺序为「应用启动中 → 应用启动完成」，关闭时为「应用关闭中」；关闭过程中 Milvus / 业务库 / Checkpointer 的释放顺序为逆序（Checkpointer → 业务库 → RAG）。验证：启动 `uv run python -m app.cli` 后 Ctrl-C，观察日志顺序与 `agent_service` 无连接泄漏（进程退出后 Postgres / Milvus 连接数回落）。
- [x] 10.2 逐条核对**对外契约不变**（与迁移前逐项比对，响应体字段、状态码、错误码、文案必须完全一致）：① `GET /health` → 200 `{"status":"ok"}`；② 不存在的路径 → 404 `{"code":"HTTP_ERROR","message":"请求的接口不存在"}`（**不得**出现英文 "Not Found"）；③ 错误方法访问已存在路径 → 405 `{"code":"HTTP_ERROR","message":"请求方法不被允许"}`；④ 缺必填参数（如 `x-user-id: abc`）→ 422 `{"code":"VALIDATION_ERROR","message":"请求参数不合法"}`，响应体不含字段级英文详情；⑤ 业务异常（如访问不存在的会话）→ 4xx `{"code":"<业务错误码>","message":"<业务文案>"}`；⑥ 未预期异常 → 500 `{"code":"INTERNAL_ERROR","message":"服务器内部错误，请稍后重试"}`，响应体不含堆栈；⑦ 前端 `http://localhost:5173` 发起的预检请求返回 `Access-Control-Allow-Origin` 头。验证：逐条用 curl 记录实际响应并与迁移前留存的响应比对，全部一致。
- [x] 10.3 修正 `README.md` 中的后端启动命令：`uv run uvicorn main:app --reload --port 8001` → `uv run uvicorn app.main:app --reload --port 8001`（入口实际在 `app/main.py`，原命令路径有误）。验证：`grep -n "uvicorn" README.md` 显示的路径可真实启动服务。
- [x] 10.4 全量回归：执行 `cd agent-service && uv run pytest -v` 全部通过；并把本次重构整理为**单个** git 提交（`refactor(agent-service): 拆分 main.py 职责`），便于一条命令回滚。验证：`git show --stat HEAD` 显示本次改动的文件清单与预期一致。
  - ⚠️ 备注：`uv run pytest -v` 仍受 1.1 的环境限制未能执行（等价断言已用标准库脚本验证通过）。git 提交在分支 `refactor/main-single-responsibility` 上完成，未推送。

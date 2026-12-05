# Proposal

## Why

`agent-service/app/main.py` 目前是一个 290 行的「大杂烩」文件，同时承担了至少 6 个互不相干的职责：

| 职责 | 现在在哪 |
| --- | --- |
| 日志系统初始化 | 模块导入时的 `configure_logging(...)` |
| 跨域白名单配置 | 模块级常量 `CORS_ORIGINS` |
| 错误码常量与 HTTP 状态码中文文案表 | 模块级常量 + `_http_exception_message()` |
| 5 个全局异常处理器 | `create_app()` 内部的 5 个闭包 |
| 应用生命周期（Milvus / 业务库 / Checkpointer / Agent 的开与关） | `lifespan()` |
| 健康检查接口 | `create_app()` 内部的内嵌路由 |
| 路由注册 | `create_app()` 末尾的 3 行 `include_router` |
| 本地启动入口 | `run()` |

后果是：

1. **入口文件变成垃圾桶**——每新增一个业务模块，就要回到 `main.py` 里加两行 import + 一行 `include_router`，且这些 import 必须写在 `create_app()` 函数体内部（因为路由模块会触发重依赖的导入链）。
2. **异常处理逻辑无法单独测试**——5 个 handler 是 `create_app()` 内部的闭包，只能靠起一个真实 app + 造请求来验证，没有单元测试入口。
3. **配置与代码混杂**——`CORS_ORIGINS` 硬编码在入口文件里，而项目本身已经有 `app/core/config.py` 这套配置体系；`AppSettings.debug` 字段定义了却从未被使用（`main.py` 里硬编码 `debug=False`），是一个随时会被误用的地雷——一旦有人把 `APP_DEBUG` 打开，FastAPI 的 debug 模式会把完整 traceback 直接回给浏览器。

本次变更按**单一职责**原则重排文件结构：`main.py` 退化为纯「组装根」，其余关注点各自成模块。**对外行为保持完全不变**——接口路径、响应体结构、HTTP 状态码、错误码、日志语义、启动/关闭顺序全部一致，纯粹是内部结构的重新划分。

## What Changes

- 拆出 `app/common/error_responses.py`：错误码常量、HTTP 状态码 → 中文文案映射表、错误响应体构造逻辑。它是**对外错误契约**，与既有的 `common/schemas.py`（BaseSchema / PageResult）同族。**纯函数、不依赖 FastAPI**，可独立单测。
- 拆出 `app/common/exception_handlers.py`：`register_exception_handlers(app)`，集中注册 `BusinessException` / `SystemException` / `Exception` / `HTTPException` / `RequestValidationError` 这 5 个 handler，日志打点逻辑随 handler 一起迁移。对应 Java 的 `common/web/GlobalExceptionHandler`（Spring 全局 `@RestControllerAdvice` 的经典落点）。
- 拆出 `app/lifecycle.py`：`lifespan` 上下文管理器，承载「资源初始化顺序 + AsyncExitStack 逆序释放」这一项单一职责，逻辑原样迁移。**放在 `app/` 根**——它要编排 infra / rag / agents 的资源，位置在业务之上；放进 `common` 会让公共层反向依赖基础设施。
- 跨域白名单改由 `settings` 提供，新增 `CORS_ORIGINS` 环境变量（默认值为当前硬编码的两个 localhost:5173 地址，**默认行为不变**）；CORS 的装配保留在 `create_app()` 内（只有 6 行参数，不单独成文件）。
- 新增 `app/modules/health/router.py`：健康检查路由，与 `chat` / `chat_thread` / `product` 三个业务模块同构（`APIRouter` + `include_router`）。接口路径仍为 `GET /health`，响应体仍为 `{"status": "ok"}`。
- 新增 `app/modules/routers.py`：路由聚合表 `ROUTERS`，`main.py` 遍历注册——新增业务模块只改这一个文件。
- 拆出 `app/cli.py`：本地启动入口（`python -m app.cli`），负责 uvicorn 启动参数（host / port / Windows 事件循环兼容）。
- `app/main.py` 收敛为组装根：只保留 `create_app()`（创建 app → 装 CORS → 注册异常处理器 → 注册路由）与 `app = create_app()`，文件规模从 290 行降到 60 行左右。
- **`app/core` 移出 `llm.py`**：审查分层时发现 `core/llm.py`（封装 langchain_openai 的 MiniMax 兼容客户端）不符合 core 的判据——core 是「**所有层都要用**」的最底层能力，而它只被 `agents`（3 处）与 `rag`（1 处）使用，infra / modules / common 都不碰。按项目既有规则（`infra/errors.py` 的注释已明确「依赖具体库的适配放 infra，放 core 会破坏分层」），它应与 `infra/checkpointer.py`（封装 langgraph-checkpoint-postgres）同属 infra。本次一并移到 `app/infra/llm.py`。
- **顺带收口同一类分裂**：embedding 模型的构造原本硬编码在 `app/rag/__init__.py`（`OllamaEmbeddings(model="qwen3-embedding:0.6b", dimensions=1024)`），与 `build_chat_model` 是同一类事情却散在两处。一并收编为 `app/infra/llm.py` 的 `build_embedding_model()`，模型名与维度进 `RAGSettings`（**默认值与现状完全一致**）。
- 移走后 `app/core` 只剩 `config.py` / `logging.py` / `exceptions.py` 三个文件——**零内部包依赖、零第三方 AI SDK 依赖**，是名副其实的最底层叶子。
- 清理死配置：删除 `AppSettings.debug` 字段（定义了却从未被使用，且默认值 `True` 与 `main.py` 里硬编码的 `debug=False` 相互矛盾，容易被误用来打开 FastAPI debug 模式导致 traceback 外泄）。
- 修正 `README.md` 中的启动命令：`uvicorn main:app` → `uvicorn app.main:app`（当前路径写错了，入口实际在 `app/main.py`）。

**不变的部分（明确承诺）**：所有接口的路径、方法、请求参数、响应体结构、HTTP 状态码、错误码与错误文案，一律保持不变；启动期的资源初始化顺序（业务库 → Checkpointer → Agent）与关闭期的逆序释放顺序，一律保持不变。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

（无）

本变更是**纯重构**：可观测行为（对外契约、生命周期语义）没有任何改变，因此既不新增 capability，也不修改现有 `error-handling` / `user-auth` 的任何 Requirement。按 OpenSpec 规范，`.openspec.yaml` 标记 `skip_specs: true`，不生成 spec delta 文件——不为满足校验而编造需求。

## Impact

- **代码**（新增）：
  - `agent-service/app/common/error_responses.py`
  - `agent-service/app/common/exception_handlers.py`
  - `agent-service/app/lifecycle.py`
  - `agent-service/app/modules/health/router.py`、`agent-service/app/modules/health/__init__.py`
  - `agent-service/app/modules/routers.py`
  - `agent-service/app/cli.py`
- **代码**（修改）：
  - `agent-service/app/main.py` —— 瘦身为组装根。
  - `agent-service/app/core/config.py` —— 删除死字段 `AppSettings.debug`；新增 `AppSettings.cors_origins`（对应环境变量 `CORS_ORIGINS`）；`RAGSettings` 新增 `embedding_model` / `embedding_dimensions`（默认值与现状一致）。
  - `agent-service/app/core/llm.py` → **`agent-service/app/infra/llm.py`** —— 归位到 infra，并新增 `build_embedding_model()`。
  - `agent-service/app/agents/intent_router.py`、`app/agents/chitchat.py`、`app/agents/insurance_advisor.py`、`app/rag/pipeline.py` —— import 路径由 `app.core.llm` 改为 `app.infra.llm`。
  - `agent-service/app/rag/__init__.py` —— embedding 构造改为调用 `build_embedding_model()`（构造时机不变，仍在模块 import 期）。
  - `agent-service/.env.example` —— 补充 `CORS_ORIGINS` 样例。
  - `README.md` —— 修正后端启动命令。
- **API**：无任何变化（路径、状态码、响应体、错误码全部不变）。
- **配置**：新增 `CORS_ORIGINS`（可选，缺省时行为与当前一致）；`APP_DEBUG` 不新增也不生效。
- **依赖**：无新增/移除依赖。
- **测试**：`agent-service` 目前没有自动化测试框架。本变更以「行为等价」手工验证为主（错误路径逐条核对响应体与状态码、启动/关闭日志顺序、健康检查与 CORS 预检），并新增最小 pytest 测试集（dev 依赖组，不进生产依赖）覆盖新的 `error_responses` 纯函数。
- **兼容性**：入口地址 `app.main:app`（uvicorn 使用的 import 路径）保持不变；`python -m app.main` 仍然可用（`main.py` 末尾保留两行 `__main__` 委托，转调 `app.cli.run()`），另新增 `python -m app.cli` 作为等价入口。

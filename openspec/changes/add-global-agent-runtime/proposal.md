# Proposal

## Why

`GET /api/v1/chat-threads` 目前必然返回 500：`app/modules/chat_thread/router.py:19` 的依赖注入直接取 `request.app.state.agent`，而 `app/main.py` 的 lifespan 里只留了一行 TODO，全局 Agent 从未被构建、也从未挂到 `app.state` 上，于是 Starlette 的 `State` 抛出 `AttributeError: 'State' object has no attribute 'agent'`，兜底异常处理器只能返回 500 与一串堆栈。

更糟的是这个 500 是不分接口的：`get_service` 是五个会话接口共用的依赖，只要 Agent 缺失，连"查会话列表""建会话""改标题"这种纯数据库操作也一并挂掉；同时项目里还不存在任何 Agent 运行时代码（无 LangGraph 图、无 Postgres Checkpointer 接入），缺的不只是一个赋值。

## What Changes

- 新增 Agent 运行时模块 `app/modules/agent/`：负责构建全局单例 —— LangGraph 编译图（最小实现：一个调用 DeepSeek 的对话节点 + `add_messages` 消息聚合器）与 Postgres Checkpointer（`AsyncPostgresSaver`），并对外提供构建与释放的入口。
- 应用 lifespan 在启动阶段构建 Agent 并挂载到 `app.state.agent`（同时挂载 `app.state.checkpointer`），启动阶段幂等执行 Checkpointer 建表（`AsyncPostgresSaver.setup()`）；关闭阶段释放 Checkpointer 持有的数据库连接。
- Checkpointer 不可用（数据库层面故障）时，应用的启动行为与现有 `check_database()` 保持一致：直接中断启动，不带病对外服务。
- 模型不可用（`DEEPSEEK_API_KEY` 缺失或模型初始化异常）时降级处理：记录错误日志、服务照常启动，`app.state.agent` 保持为空，不影响商品等不依赖 Agent 的接口。
- 会话模块的依赖注入改为安全取值：Agent 缺失时抛出业务异常 `AgentNotReadyError`（HTTP 503，错误码 `AGENT_NOT_READY`），不再出现 `AttributeError` 与裸堆栈。
- 会话模块的接口按是否需要 Agent 分层：创建会话、查询会话列表、重命名会话为纯数据库操作，任何时候都可用；删除会话（需级联删除 Checkpointer 快照）与查询历史消息（需读取会话状态）依赖 Agent，未就绪时返回 503。
- 补充 `LLMSettings` 与数据库连接串的适配：Checkpointer 使用 psycopg 连接串，而现有 `settings.db.url` 是 `postgresql+asyncpg://` 形式，需要在运行时转换为 psycopg 可用的格式。

## Capabilities

### New Capabilities
- `agent-runtime`: 全局 Agent 运行时的生命周期契约 —— 启动期构建并注入应用状态、Checkpointer 的建表与释放、Agent 未就绪时对外的降级与错误契约。
- `chat-thread`: 会话管理接口的对外契约 —— 五个会话接口的可用性边界、对 Agent 的依赖关系、跨用户访问的拒绝语义、以及历史消息的返回结构。

### Modified Capabilities
（无：项目当前仅有 `user-auth` 规格，与本次变更无交集。）

## Impact

- 代码（新增）：
  - `agent-service/app/modules/agent/` —— Agent 运行时代码（模型初始化、图构建、Checkpointer 接入、构建/释放入口）。
- 代码（修改）：
  - `agent-service/app/main.py` —— lifespan 中构建/释放 Agent，移除 TODO；把构建结果挂到 `app.state`。
  - `agent-service/app/modules/chat_thread/router.py` —— 依赖注入安全取值。
  - `agent-service/app/modules/chat_thread/service.py` —— Agent 缺失时的业务异常出口。
  - `agent-service/app/modules/chat_thread/exceptions.py` —— 新增 `AgentNotReadyError`（503 / `AGENT_NOT_READY`）。
  - `agent-service/app/core/config.py` —— LLM 配置项（模型名、API Key、连接超时等）的补充。
- 接口行为变化：
  - `GET /api/v1/chat-threads`、`POST /api/v1/chat-threads`、`PATCH /api/v1/chat-threads/{thread_id}` —— 由 500 变为正常可用。
  - `DELETE /api/v1/chat-threads/{thread_id}`、`GET /api/v1/chat-threads/{thread_id}/messages` —— Agent 就绪时正常返回；未就绪时返回 503 + `{"code": "AGENT_NOT_READY", "message": "..."}`。
- 数据库：首次启动会在 `insurance` 库内创建 LangGraph Checkpointer 的表（`checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations`），由 Checkpointer 自身的迁移脚本管理，幂等执行。业务表结构不变。
- 依赖：不新增第三方依赖，使用已有的 `langgraph`、`langgraph-checkpoint-postgres`、`langchain-deepseek`、`psycopg[binary,pool]`。
- 配置：新增/沿用环境变量 `DEEPSEEK_API_KEY`、`CHAT_MODEL`（`LLMSettings` 已有字段，本次补充默认值与超时项）。
- 不涉及前端：`frontend/src/api.ts` 的调用签名与请求格式不变，接口由 500 变为 200/503。

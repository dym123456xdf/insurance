# Tasks

## 1. 基础设施：Checkpointer 的连接串与建表

- [ ] 1.1 在 `app/infra/` 下新增"给 psycopg 用的同步连接串"函数：把 `settings.db.url` 的 `postgresql+asyncpg://` 前缀转换为 `postgresql://`，保留用户 / 密码 / 库名的百分号编码，不改动 `settings.db.url` 本身。验证：打印该连接串，确认以 `postgresql://` 开头、不含 `+asyncpg`、结尾为数据库名。
- [ ] 1.2 新增 Checkpointer 工厂：用 `AsyncPostgresSaver.from_conn_string()` 创建实例并调用 `await saver.setup()` 完成幂等建表（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations`），以异步上下文管理器的形式对外暴露，保证连接在使用期间保持打开。验证：在一张干净库和一张已有这些表的库上各执行一次，均不抛异常，且表结构存在。

## 2. Agent 运行时模块

- [ ] 2.1 新建 `app/modules/agent/` 包，实现最小可用的 LangGraph 图：State 含 `messages` 通道并使用 `add_messages` 聚合器，一个 `chat` 节点调用 `ChatDeepSeek` 并返回 `{"messages": [response]}`，同时预留后续挂工具 / 检索节点的接缝。验证：编译后的图能打印出节点列表（包含 `chat`），且能对一条输入消息跑出一轮回复。
- [ ] 2.2 在同一模块内实现 `build_agent()` 与 `close_agent()`：`build_agent()` 创建 Checkpointer、编译图（`checkpointer=saver`）并返回 `(agent, checkpointer)`；`close_agent()` 按"先 Checkpointer、后业务连接池"的顺序释放资源。验证：连续执行一次 build → close → build → close 无异常，关闭后 Postgres 侧连接数回落到基线。
- [ ] 2.3 补充模型配置：扩展 `LLMSettings` 中模型调用所需的补充项（超时、最大重试次数等，取保守默认值），并在 API Key 为空时输出明确的缺失项日志。验证：不配置 `DEEPSEEK_API_KEY` 时，启动日志中出现点名该配置项的提示。

## 3. 启动与关闭生命周期接入

- [ ] 3.1 改造 `app/main.py` 的 lifespan：在 `check_database()` 之后构建 Agent，用 `AsyncExitStack` 持有 Checkpointer 的异步上下文，把 `agent` 与 `checkpointer` 挂到 `app.state`；Checkpointer 建表失败时中断启动，模型不可用时降级（记 error 日志、`app.state.agent` 置空、应用继续启动）。移除原有的 TODO 注释。验证：启动日志中要么出现"Agent 就绪"，要么出现明确的降级原因，且不会抛出未捕获异常。
- [ ] 3.2 改造 `app/main.py` 的关闭阶段：先退出 `AsyncExitStack` 释放 Checkpointer，再执行 `close_database()` 释放业务连接池。验证：停止服务时日志中的关闭顺序为"先 Checkpointer 后连接池"，且无连接重复关闭类的告警。

## 4. 会话模块的 Agent 依赖分层

- [ ] 4.1 在 `app/modules/chat_thread/exceptions.py` 新增 `AgentNotReadyError`：继承 `ApplicationError`，`status_code=503`、`code="AGENT_NOT_READY"`、中文 `message`。验证：该异常能被 `main.py` 已有的 `ApplicationError` 处理器命中，响应体为 `{"code": ..., "message": ...}` 结构。
- [ ] 4.2 改造 `ChatThreadService`：`__init__` 接受 `agent: CompiledStateGraph | None`；在 `remove()` 与 `get_chat_history()` 入口判断 Agent 为空时抛 `AgentNotReadyError`；创建 / 列表 / 重命名三个方法完全不触碰 Agent。验证：在 Agent 为空的条件下调用，前三个方法正常返回结果，后两个方法抛出 `AgentNotReadyError`（可用一次性脚本或 notebook 直接调用 service 层验证）。
- [ ] 4.3 改造 `chat_thread/router.py` 的 `get_service`：以安全取值方式拿到 Agent（可能为 `None`）并注入 Service，不再直接访问可能不存在的 `app.state.agent` 属性。验证：不配置模型时请求会话列表接口返回 200，而不是 500 + `AttributeError`。

## 5. 验证与回归

- [ ] 5.1 启动服务后回归五个会话接口：列表 / 创建 / 重命名返回 200；删除会话与查询历史消息在 Agent 就绪时返回 200（无消息的会话返回空消息列表而非报错）。验证：逐个调用接口并记录响应码与响应体。
- [ ] 5.2 降级回归：临时清空 `DEEPSEEK_API_KEY` 重启服务，确认服务仍能启动、商品列表接口返回 200、依赖 Agent 的两个接口返回 503 且错误码为 `AGENT_NOT_READY`、响应体不含堆栈或内部路径。验证：记录两次启动日志与三类接口的响应。
- [ ] 5.3 幂等性回归：在同一数据库上重复启动服务两次，确认 Checkpointer 建表不报错、相关表只有一份。验证：查询 `information_schema.tables` 确认表数量与预期一致。

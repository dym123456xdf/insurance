# Design

## Context

现状（已核实）：

- `app/main.py` 的 lifespan 在 `await check_database()` 之后留了一行 TODO —— 全局 Agent（LangGraph 编译图 + Postgres Checkpointer）从未被构建，`app.state.agent` 从未被赋值。
- `app/modules/chat_thread/router.py:19` 的 `get_service` 直接取 `request.app.state.agent`，Starlette 的 `State` 在键不存在时抛 `AttributeError`，最终表现为 500 + 裸堆栈。
- `get_service` 是五个会话接口（创建 / 列表 / 删除 / 重命名 / 历史消息）共用的依赖，所以 Agent 缺失会让全部会话接口一起挂掉，其中三个其实是纯数据库操作。
- `app/modules/chat_thread/service.py` 消费 Agent 的方式已经定型：删除会话用 `agent.checkpointer.adelete_thread(thread_id)`，查询历史用 `agent.aget_state(config)`。
- 代码库里没有任何 Agent 运行时代码，`app/modules/` 下只有 `product` 与 `chat_thread` 两个模块。

环境与依赖（已核实）：

- `langgraph 1.2.25`、`langgraph-checkpoint-postgres 3.2.1`、`langchain-deepseek 1.2.1`、`psycopg[binary,pool]` 均已安装，无需新增依赖。
- `AsyncPostgresSaver.from_conn_string()` 是 `@asynccontextmanager`，连接随上下文退出而关闭；`setup()` 幂等建表（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations`）。
- `settings.db.url` 是 SQLAlchemy 用的 `postgresql+asyncpg://...`；Checkpointer 走 psycopg，需要 `postgresql://...`，驱动后缀必须转换。
- `ChatDeepSeek` 在未显式传 `api_key` 时从环境变量 `DEEPSEEK_API_KEY` 读取；`LLMSettings` 已有 `api_key` 与 `chat_model` 字段。
- 部署侧只有一个 Postgres 实例（`docker-compose.yml` 的 `postgres` 服务，`POSTGRES_DB=insurance`），`02-init-agent-schema.sql` 里的 `chat_threads`、`parent_chunks` 与业务表同库，因此 Checkpointer 的表也落在 `insurance` 库。

## Goals / Non-Goals

**Goals:**

- 把"全局 Agent"从一个 TODO 变成真实存在的运行时：启动期构建、挂载到 `app.state`、关闭期释放。
- 让会话接口的失败模式变得可预期：要么正常返回，要么返回带业务错误码的 503，不再出现 `AttributeError` 与裸堆栈。
- 让不依赖 Agent 的接口（商品列表、会话创建 / 列表 / 重命名）在任何情况下都可用。
- 为后续的流式聊天接口预留好接缝：`app.state.agent`（编译后的图）+ `app.state.checkpointer`（会话状态存储）。

**Non-Goals:**

- 不实现前端已调用但后端尚不存在的 `POST /api/v1/chat`（SSE 流式对话、`interrupt` / `additional_info` 事件）——那是独立且体量较大的功能，留给后续变更。
- 不实现 RAG 检索（Milvus）、工具调用、中断编排（保险计划确认流程）。
- 不引入独立的 Agent 数据库实例，不改动现有业务表结构。
- 不改动 `product` 模块与 `frontend`。

## Decisions

### 决策 1：Agent 运行时独立成 `app/modules/agent/` 模块，只对外暴露"构建 / 释放"两个入口

`main.py` 只负责编排：启动期调用构建入口拿到 Agent 与 Checkpointer，挂到 `app.state`；关闭期调用释放入口。

- 理由：`main.py` 保持"入口 + 编排 + 全局异常处理"的单一职责；LangGraph 的细节不外泄到业务模块。对应 Java 里 `ApplicationContext` 启动时初始化单例 Bean 的写法。
- 备选方案：直接把 TODO 填成十几行构建代码。改动最小，但 `main.py` 会迅速膨胀，且这段逻辑无法被独立测试。

### 决策 2：Agent 形态 = LangGraph `StateGraph`（`messages` 通道 + `add_messages` 聚合器）+ 单个对话节点调用 `ChatDeepSeek`，Checkpointer 用 `AsyncPostgresSaver`

- 理由：`chat_thread/service.py` 已经是"消费编译后的图"的口径（`agent.checkpointer`、`agent.aget_state`），沿用这个形态对业务层改动最小，图与 checkpointer 的接缝天然对齐；Checkpointer 与业务表同库，不新增部署组件。
- 备选方案 A：只引入 Checkpointer，历史消息改用 `checkpointer.aget_tuple(config)` 读裸 checkpoint 字典自行解析。会把"读会话状态"退化成解析 LangGraph 的内部存储格式，且后续聊天接口仍然需要一个编译后的图，等于把复杂度挪到业务层。放弃。
- 备选方案 B：用 `MemorySaver`。进程重启后会话历史全部丢失，与"会话状态持久化"的要求冲突。放弃。

### 决策 3：Checkpointer 的异步上下文由 lifespan 内的 `AsyncExitStack` 持有

`AsyncPostgresSaver.from_conn_string()` 是异步上下文管理器，连接必须在其上下文存活期间可用，因此不能在启动函数里"用完就关"。lifespan 本身是异步上下文管理器，天然可以在 `yield` 期间保持上下文打开：用 `AsyncExitStack` 把 saver 的 enter/exit 与 lifespan 的退出对齐，关闭顺序为"先关 Checkpointer 连接，再关业务数据库连接池"。

- 理由：释放逻辑交给库自己封装的上下文退出，不手动调 `conn.close()`，避免漏掉 psycopg 的清理步骤。
- 备选方案：手动管理 `saver.conn` 的关闭。可行但绕开了库的封装，属于易错写法。放弃。

### 决策 4：在基础设施层把 SQLAlchemy 连接串转成 psycopg 连接串

`settings.db.url` 是 `postgresql+asyncpg://user:pass@host:port/db`，Checkpointer 需要 `postgresql://user:pass@host:port/db`。转换放在 `app/infra/`（与 `database.py` 同层）完成，暴露一个"给 psycopg 用的同步连接串"。

- 理由：驱动后缀是 SQLAlchemy 的方言标记，对 psycopg 无效甚至会直接报错；转换属于基础设施细节，不该散落到 `modules/agent` 里各写一遍。
- 备选方案：为 Checkpointer 单独加一套 `AGENT_DB_*` 配置项。当前部署只有一个 Postgres 实例，Agent 表与业务表同库，引入第二套连接配置只会制造"两个库配置不一致"的运维负担。放弃（拆分 agent 库时再引入，届时只需替换连接串来源）。

### 决策 5：Agent 构建失败时降级 —— 应用照常启动，依赖 Agent 的接口返回 503 + `AGENT_NOT_READY`

构建分两步，后果不同：

- **Checkpointer 建表失败**（数据库层面故障）→ 中断启动，与现有 `check_database()` 的"带病不出门"策略一致。
- **模型不可用**（`DEEPSEEK_API_KEY` 缺失或模型初始化异常）→ 记 error 日志，`app.state.agent` 保持为空，应用继续启动。

- 理由：模型 Key 缺失是配置问题，不应该让商品列表这类与 Agent 无关的接口一起不可用；同时对外用明确的业务错误码，前端能区分"依赖未就绪"和"服务器故障"。
- 备选方案 A：Agent 构建失败一律 fail-fast。风格上与 `check_database()` 一致，但一个模型配置问题会让整个服务不可用，可用性代价过高。放弃。
- 备选方案 B：继续抛 500。前端无法区分语义，也不符合"服务没挂、只是依赖没就绪"的真实状态。放弃。

### 决策 6：会话接口按"是否需要 Agent"分层，`ChatThreadService` 接受 `agent` 为 `None`

`ChatThreadService.__init__(session, agent: CompiledStateGraph | None)`：创建 / 列表 / 重命名三个方法完全不碰 agent；删除会话与查询历史在 `agent is None` 时抛 `AgentNotReadyError`。依赖注入改为安全取值（`getattr(request.app.state, "agent", None)`），不再直接访问可能不存在的属性。

- 理由：`get_service` 是共享依赖，只要它要求 Agent 就绪，所有接口一起挂。让"Agent 依赖"下沉到真正需要它的方法，才能实现"三个接口恒可用、两个接口明确 503"。
- 备选方案：给每个接口各写一套 `Depends`。样板代码翻倍，且后续新增与 Agent 相关的接口时容易漏掉 Agent 就绪判断。放弃。

### 决策 7：新增 `AgentNotReadyError`（HTTP 503 / `AGENT_NOT_READY`），与既有业务异常同构

放在 `app/modules/chat_thread/exceptions.py`，继承 `ApplicationError`，复用 `main.py` 已有的 `ApplicationError` 处理器，响应体为 `{"code": ..., "message": ...}`。

- 理由：与现有 `ChatThreadNotFoundError` 完全同构，新增业务异常时全局处理器一行都不用改；异常在依赖解析阶段抛出，由 Starlette 的异常中间件捕获，能稳定产出结构化响应（现在的 `AttributeError` 走的是兜底路径，只剩 500 与堆栈）。
- 备选方案：直接抛 `HTTPException`。会绕过项目"统一业务异常出口"的既有约定，响应体变成 `{"detail": ...}`，与其它业务错误结构不一致。放弃。

### 决策 8：`app.state.agent` 与 `app.state.checkpointer` 分开挂载

- 理由：会话状态的读写（删除快照、读历史）本质是存储职责，与 LLM 图解耦后，即便模型不可用，理论上仍可单独提供状态读写能力；同时后续聊天接口直接取 `app.state.agent` 即可，无需再改注入结构。
- 说明：本次实现中历史消息仍通过 `agent.aget_state(config)` 读取（保持与既有 service 代码一致），`app.state.checkpointer` 主要是为后续"图不可用时仍可读状态"与清理快照留出接缝。

## Risks / Trade-offs

- [本地或 CI 环境未配置 `DEEPSEEK_API_KEY`，Agent 长期处于未就绪状态，容易被误认为"接口坏了"] → 启动日志用 error 级别明确打印缺失的配置项与失败原因；会话历史与删除接口返回 503 并带明确错误码，而不是让人对着 500 猜原因。
- [模型构造成功但首次真实调用失败（Key 无效、额度不足）] → 构造期不报错，只有真正发起对话才暴露；本次不实现聊天接口，该风险暂不暴露，留待实现聊天接口的变更处理。
- [psycopg 连接串转换写错，导致 Checkpointer 建表失败] → 建表失败属于基础设施故障，按 fail-fast 中断启动并在日志中打印脱敏后的连接串，便于快速定位。
- [Checkpointer 的 4 张表落在业务库中] → 表由 LangGraph 自带的迁移脚本管理且幂等，不触碰任何业务表；已在 `agent-runtime` 规格的持久化要求中固化该行为。
- [降级策略可能掩盖配置错误，让问题长期潜伏] → 降级只影响依赖 Agent 的两个接口，且必留 error 日志；本次不做 `/ready` 探针（存活探针 `/health` 语义保持不变），需要时可在后续变更补充。
- [LangGraph / psycopg 升级可能改变 API] → 依赖版本已在 `pyproject.toml` 中固定下限，本次不调整版本。

# Proposal

## Why

当前这套服务**只有日志、没有链路**。一次用户提问会穿过意图路由、Agent 编排、工具调用、RAG 检索（改写 → 多路召回 → RRF 融合 → 重排 → 父块展开）、MiniMax 生成这一整串环节，日志把它们按时间切成了互不相干的行——想回答「这次为什么慢」「为什么没召回到条款」「这次到底花了多少 token」，只能靠人肉在几百行日志里拼时间线。

已有的两个基准确认了问题规模：

- 检索链路本身的 p95 就有 **2219ms**，而查询改写打开后涨到 **8719ms**（+6500ms）——这个结论是用 `rag_retrieval_done` 事件里的一堆字段统计出来的，不是用链路视图看出来的；
- 改写、缓存命中、重排降级各自都有独立的事件名契约（`rag_query_rewrite_degraded`、`rag_rerank_degraded` …），但这些事件**彼此之间没有父子关系**，谁快谁慢、谁包含谁，只能靠时间戳猜。

接入 Langfuse 之后，这些事件变成一棵有层级的调用树：一条 trace = 一轮对话，节点上带耗时、token 用量、工具入参出参、检索命中的条款正文。定位问题从"翻日志"变成"看一棵树"。

**为什么现在做**：本机已经跑起来一套自建的 Langfuse（`langfuse/langfuse:4.5.0`，全部容器在本机），数据不出本机，接入成本只剩下 SDK 与埋点本身。而且接入之后能顺带解决一个现存缺陷——对外错误响应里的 `trace_id` 现在是纯随机 `uuid4().hex`，除了和日志里的同一行关联之外**没有任何查询价值**；接到 Langfuse 之后它就是一个能在 UI 里直接搜到的 trace。

## What Changes

- **新增依赖** `langfuse`（锁定 `>=4.5,<5`，实际解析到 **4.18.0**）。
  - 为什么不锁 v5：官方明确要求服务端 **≥ 4.59** 或 Cloud 才能用 v5 SDK；本机服务端是 **4.5.0**，用 v5 属于不受支持的组合。
  - 为什么不是严格对齐的 4.5.1：4.5.1 是 2025-08 的版本，v4 线此后仍有大量修复。已实测 4.5.1 与 4.18.0 的公开 API 面**完全一致**（`observe` / `start_as_current_observation` / `propagate_attributes` / `update_current_span` / `update_current_generation` / `flush` / `shutdown`），因此代码写在这套 API 上，两个版本都能跑，且**升 v5 时不需要改埋点代码**。
  - 已实测服务端 4.5.0 存在 v4 SDK 的 span 导出端点 `POST /api/public/otel/v1/traces`（返回 401 而非 404，说明路由存在）。
- **新增能力 `llm-observability`**，定义一条对话链路上的追踪契约：
  - **trace 边界 = 一轮对话**（一次 `POST /api/v1/chat`），trace 级字段携带 `user_id`、`session_id`（= 规范化的 `thread_id`）、`environment`、`release`、`tags`；
  - **span 层级**覆盖：意图路由 → Agent 编排 → 工具调用 → RAG 检索（改写 / 稠密召回 / 稀疏召回 / RRF 融合 / 重排 / 父块展开）→ LLM 生成；
  - **上报范围**：用户提问与模型回答**全文**；检索命中的条款正文**截断**后上报（长度可配，默认 2000 字符）；工具入参出参按现有错误契约的字段边界上报（不含 ORM 内部字段、不含异常堆栈）；
  - **上报失败 MUST NOT 影响业务**——Langfuse 挂了、密钥错了、网络不通，对话照常走完，只是没有链路记录；
  - **可关闭**：`LANGFUSE_ENABLED=false` 时所有埋点为空操作，链路的请求/响应形态与未引入可观测性之前完全一致；
  - **端点 MUST 是本机自建实例**：追踪数据（含条款正文与用户对话内容）MUST NOT 离开本机，这是 `rag-embedding` 与 `rag-retrieval` 既有约束的延续。
- **新增配置组 `ObservabilitySettings`**：`LANGFUSE_ENABLED` / `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` / `LANGFUSE_ENVIRONMENT` / `LANGFUSE_RELEASE` / `LANGFUSE_SAMPLE_RATE` / `LANGFUSE_CLAUSE_CONTENT_MAX_CHARS`。
- **新增 `app/infra/langfuse.py`**：按本项目「infra = 一个第三方库一个文件」的既有分层封装 SDK（客户端单例、启停、`observe` 观测点装饰器、trace 级属性传播），并把 LangChain 的 `CallbackHandler` 接进 `astream_events`——LangChain 侧的 LLM 生成与工具调用**自动埋点**；RAG 检索与重排这些非 LangChain 环节用**装饰器**挂在**既有函数**上。
- **埋点方式 = Langfuse SDK 自带的 `@observe` 装饰器**，不手写 `start_as_current_observation` 上下文管理器：观测点的开启、父子层级、出错标记与结束时机全部由 SDK 负责（同步函数 / 协程 / 异步生成器三种形态都覆盖）。调用点不被 `with` 打断——**业务代码里只剩下业务代码**。
- **最小侵入原则**：观测点 MUST 挂在**已经存在的**函数上——MUST NOT 为了埋点新增业务函数，MUST NOT 改变业务调用结构、控制流或返回值。追踪开关关闭时，业务代码的形态与引入追踪之前**逐字一致**。
- **`error-handling` 的 `trace_id` 打通**：未预期异常对外暴露的错误编号改为**当前 Langfuse trace 的 id**（无追踪记录时回退为本地生成的关联 id），使客服拿着用户报障的编号能直接在 Langfuse UI 里定位到那一轮的完整链路。涉及两处：流内错误事件（未预期异常分支）与 REST 错误响应体。已分类的业务异常与系统异常**不附带**该编号——它们的错误码已经足够定位，加一个内部编号只会让前端多解析一个用不上的字段。
- **不改变现有日志**：structlog 事件与 `rag_retrieval_done` / `rag_query_rewrite_degraded` / `rag_rerank_degraded` 等事件名契约原样保留——评测链路与 CI 门禁依赖它们，Langfuse 是**新增的第二个出口**，不是替代。

## Capabilities

### New Capabilities

- `llm-observability`: 定义 LLM 调用链路的追踪契约——trace 的边界与上下文字段、span 的层级与稳定命名、各观测点的覆盖范围、上报内容的上报范围与截断规则、上报失败时的降级行为、追踪开关的关闭语义，以及「追踪数据不得离开本机」的端点约束。

### Modified Capabilities

- `error-handling`: 两处 requirement 的 `trace_id` 取值来源发生变化——
  - 「错误响应体结构统一」：未预期异常对外附加的 `trace_id` MUST 关联到一条可查询的追踪记录；追踪后端不可用或本轮未产生追踪记录时回退为本地生成的关联 id，且该 id 的形态与「不含内部实现细节」的约束不变；
  - 「流式对话的流内错误遵循统一错误契约」：流内错误事件在**未预期异常**时 SHALL 附带同规则的 `trace_id`；业务异常与系统异常 MUST NOT 附带。

> 注：`rag-retrieval` 与 `rag-query-rewriting` 的 requirement 不变。这两条 spec 里的「日志 MUST NOT 包含条款正文」约束的是**日志**出口，本变更不改动日志内容；而「条款正文不得离开本机」的约束，通过新增能力里「端点 MUST 是本机自建实例」的 requirement 来延续，不需要修改那两条 spec。

## Impact

- **代码（新增）**：
  - `agent-service/app/infra/langfuse.py`（新）——SDK 封装：客户端单例与启停、开关判定、`observe` 观测点装饰器（摘要由提取器算好后经装饰器写入，不导出手动写入入口）、trace 级属性传播、条款正文截断函数；
- **代码（修改）**：
  - `agent-service/app/core/config.py`（修改）——新增 `ObservabilitySettings` 并挂到 `Settings`；
  - `agent-service/app/lifecycle.py`（修改）——启动期初始化 Langfuse 客户端、关闭期 flush + shutdown；
  - `agent-service/app/modules/chat/service.py`（修改）——一轮对话的根观测点（`@observe` 装饰在 `chat_stream` 上）、trace 级字段、LangChain `CallbackHandler` 接入；
  - `agent-service/app/agents/intent_router.py`（修改）——意图路由节点观测点（`@observe` 装饰在 `route` 上）；
  - `agent-service/app/agents/tools.py`（修改）——三个工具的观测点（`@observe`，`as_type="tool"`）；
  - `agent-service/app/rag/rewriter.py`（修改）——查询改写环节观测点（`@observe` 装饰在 `rewrite` 上，含降级与缓存命中标记）；
  - `agent-service/app/rag/retriever.py`（修改）——检索链路各环节观测点（`@observe` 装饰在既有方法上：稠密召回 / 稀疏召回 / 重排 / 父块展开）；
  - `agent-service/app/rag/fusion.py`（修改）——RRF 融合环节观测点（`@observe` 装饰在 `rrf_fuse` 上）；
  - `agent-service/app/common/exception_handlers.py`（修改）——未预期异常的 `trace_id` 取当前 Langfuse trace id，无则回退本地关联 id；
  - `agent-service/pyproject.toml`（修改）——新增 `langfuse` 依赖；
  - `agent-service/.env.example`（修改）——补 `LANGFUSE_*` 配置样例与说明；
- **依赖**：`langfuse>=4.5,<5`（新增）。
- **外部系统**：本机 Docker 自建的 Langfuse v4.5.0（`http://localhost:3000`）。**本仓库不纳入其编排**——它已经在本机跑着，仓库侧只通过 `.env` 配置 `LANGFUSE_HOST` 与项目 API Key 连接。需要新增的运维动作只有一件：在 Langfuse UI 里建项目并生成 API Key。
- **测试（新增）**：`agent-service/tests/test_observability.py`——开关关闭时埋点为空操作、条款正文截断、trace 上下文字段、`trace_id` 回退路径（全部不连真实 Langfuse 服务）。
- **风险点**：
  - **观测性拖慢主链路**：SDK 默认后台批量上报，但 SDK 构造与埋点调用仍在请求路径上。对策：埋点全部用非阻塞调用、`LANGFUSE_SAMPLE_RATE` 提供采样开关、`LANGFUSE_ENABLED` 提供总开关；
  - **埋点侵入业务代码**：装饰器本身不侵入，但「为了挂观测点而新增包装方法」会。对策：观测点一律挂在既有函数上（D14），不为埋点新增业务函数；代码评审把「新增只被观测点调用的业务函数」列为红线；
  - **追踪数据把条款正文写进存储**：条款正文按配置长度截断（默认 2000 字符/条）后仍可能撑大 ClickHouse 存储。对策：截断上限可配、`LANGFUSE_SAMPLE_RATE` 可采样、端点限定本机；
  - **密钥写错导致启动失败**：SDK 客户端构造失败 MUST NOT 阻塞应用启动——降级为「未启用追踪」并记 warning，应用照常提供对话服务；
  - **SDK 与服务端版本不匹配**：已实测服务端 4.5.0 的 `POST /api/public/otel/v1/traces` 路由存在（401 而非 404），且 SDK 侧导出失败只打日志不影响业务。

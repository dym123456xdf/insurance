# Design

## Context

**动机见 proposal.md 的 Why**，此处只记录约束设计的技术事实。

### 现状

- 服务里**唯一的可观测出口是 structlog 日志**。关键结论都是靠日志事件字段统计出来的——检索 p95 从 2219ms 涨到 8719ms 这个判断，来自 `rag_retrieval_done` 事件里的一堆平铺字段。
- 日志事件名（`rag_retrieval_done` / `rag_query_rewrite_degraded` / `rag_rerank_degraded` / `rag_query_rewrite_cache_hit` …）是**评测链路与 CI 门禁的消费契约**，不是给人看的日志。改动它们会破坏 `add-rag-retrieval-eval` 变更建立的评测基线。
- 对外错误响应里的 `trace_id` 目前是 `uuid.uuid4().hex`，只绑进 structlog contextvars，与任何可查询的记录无关联。

### 项目既有约定（必须遵守）

| 约定 | 出处 | 对本设计的影响 |
| --- | --- | --- |
| `infra` 层 = 「封装某个第三方库，一个库一个文件」 | `app/infra/llm.py` 的模块 docstring | Langfuse SDK 的封装放 `app/infra/langfuse.py`，不放 `core` |
| `core` 层 = 「所有层都要用的最底层能力」 | `app/core/config.py` | 配置放 `core/config.py`；Langfuse 客户端**不放** core（只有 agents/rag/modules 用） |
| 重依赖延迟到启动期 | `app/main.py` 设计原则 1 | 客户端构造放 lifespan，不在模块 import 期 |
| 生命周期用 `AsyncExitStack` 配对开与关 | `app/lifecycle.py` | Langfuse 的 flush/shutdown 挂到同一个 `AsyncExitStack` |
| 新功能默认关闭，直到被证明有收益 | `RAGSettings.query_rewrite_enabled` | 可观测性是例外，理由见 D12 |
| 第三方调用失败 MUST NOT 变成业务故障 | `app/agents/middleware.py` 的 `tool_error_guard` | 追踪失败降级为「无追踪」，业务照常 |
| 条款正文与用户对话内容不得离开本机 | `rag-embedding` / `rag-retrieval` 两条 spec | 追踪端点必须是本机自建实例（D11） |

### 已核实的外部事实

这些不是推测，是本次变更前实测/查阅得到的结论，直接决定了下面的取舍：

1. **服务端是 Langfuse v4.5.0**（本机 Docker，`langfuse/langfuse:4.5.0`）。`GET /api/public/health` 返回 `{"status":"OK","version":"4.5.0"}`。
2. **服务端存在 SDK v4 的 span 导出端点**：`POST /api/public/otel/v1/traces` 返回 **401**（而随机不存在的路径返回 **404**），说明路由存在、只是缺鉴权。
3. **SDK v5 不适用**：官方明确 v5 需要服务端 ≥ 4.59 或 Cloud。v4.5.0 不满足。
4. **SDK 4.5.1 与 4.18.0 的公开 API 面完全一致**：两者都有 `observe` / `start_as_current_observation` / `propagate_attributes` / `update_current_span` / `update_current_generation` / `flush` / `shutdown`，**都没有** `update_current_trace`；两者都有 `set_current_trace_io`（v5 移除）。埋点代码写在 v4 线内，升 v5 时不需要改。
5. **`langfuse.langchain.CallbackHandler` 通过 `trace.get_current_span()` 取当前 OTel span 作为父节点**（`CallbackHandler.py:303`）——这意味着只要我们在同一 OTel context 里开了根观测点，CallbackHandler 产出的 span 自动成为子节点，**不需要手工传 trace_id**。
6. **`CallbackHandler` 内部用 `get_client()` 取客户端**，而 `get_client()` 的规则是：进程内**恰好 1 个** `Langfuse` 实例时返回保留原凭据的派生客户端；**≥2 个**实例时返回**禁用追踪**的客户端（防跨项目串号）。→ 直接约束了 D2。
7. **OTel context 是 contextvar 实现的**，asyncio 创建子任务时自动继承 → LangGraph 节点即使在别的 task 里执行，父子关系依然成立。
8. **SDK v4.18.0 的 `langfuse.observe` 支持三种函数形态**：同步函数、协程、**异步生成器**。异步生成器走 `_handle_observe_result` → `_ContextPreservedAsyncGeneratorWrapper`：观测点在**函数被调用时开启**（不是第一次迭代时），在生成器耗尽或被关闭时结束；每次 `__anext__` 都在 `contextvars.copy_context()` 保存的上下文里执行 → 生成器体内的字段写入打到的是正确的观测点。→ SSE 的根观测点可以直接装饰在 `chat_stream` 这个异步生成器上，不需要另写一层包装。
9. **`observe` 支持特殊 kwarg `langfuse_public_key`**：SDK 按 public key 从全局注册表精确取客户端（`get_client(public_key=...)`）；取不到时返回 `tracing_enabled=False` 的**禁用客户端**——安全（不会把数据发到别处），但这一路埋点会被丢弃。
10. **`observe` 默认会捕获入参与出参**（受环境变量 `LANGFUSE_OBSERVE_DECORATOR_IO_CAPTURE_ENABLED` 控制，默认开）。本项目 MUST 显式传 `capture_input=False` / `capture_output=False`——自动捕获会把 ORM 对象与**完整的条款正文**拖进上报内容，越过「上报边界」这条线。
11. **`LangfuseResourceManager.__new__` 按 public key 去重**：同一个 key 反复构造 `Langfuse(...)` 只会拿到**同一个** resource manager，`_instances` 的条目数不会增长。所以 SDK 内部为「派生客户端」而构造的那些 `Langfuse` 对象**不会**把进程内的实例数推到 2 → D2 的「≥2 个实例就静默丢弃埋点」只在**真的用了第二个 public key** 时才会触发。
12. **`asyncio.to_thread` 会 `copy_context()` 传播 contextvars**：在 `to_thread` 里跑的同步函数照样能拿到调用点的当前 span → 阻塞检索（Milvus gRPC）可以直接装饰**既有**同步方法，不必为了埋点新写一层 async 包装。

## Goals / Non-Goals

**Goals:**

- 一轮对话产生一条可查询的 trace，链路各环节有层级化、可读出耗时的观测点。
- 埋点方式与项目既有分层一致，新增代码集中在一个文件里。
- 追踪是**旁路**：它挂掉、没配、被关掉，业务行为一字不变。
- **埋点不侵入业务逻辑**：观测点以装饰器挂在**既有函数**上，不为埋点新增业务函数、不改业务调用结构与控制流。
- 追踪数据留在本机（沿用条款正文不得离开本机的既有约束）。
- 用户报障时拿到的 `trace_id` 能直接在 Langfuse UI 里定位到那一轮。

**Non-Goals:**

- **不做分布式追踪**（没有跨服务调用链，不引入 W3C traceparent 透传）。
- **不做评测**。Langfuse 是排查工具，不是质量指标来源——`hit_rate@5` / `MRR@5` 仍然由 `evals/run_retrieval_eval` 产出，门禁阈值仍然只看那两个数。
- **不替换日志**。structlog 事件与事件名契约原样保留；Langfuse 是新增的第二个出口。
- **不改 SSE 错误事件的既有字段集合**（除未预期异常时可选附带 `trace_id`，见 D10）。
- **不把 Langfuse 的编排纳入本仓库**。它已经在本机跑着，仓库侧只配地址与密钥。
- **不接 Langfuse Datasets / Experiments / Online Evaluation**。本项目的评测链路已自成体系。

## Decisions

### D1 — SDK 锁 `langfuse>=4.5,<5`（实际解析到 4.18.0）

**选择**：4.18.0。

**理由**：

- 服务端是 4.5.0，v5 SDK 官方要求服务端 ≥ 4.59 → v5 是不受支持的组合，直接排除。
- 4.5.1 与 4.18.0 的 API 面完全一致（见 Context 事实 4），所以「用 4.18.0」与「用 4.5.1」写出来的**埋点代码一模一样**。
- 4.5.1 是 2025-08 的版本，v4 线此后仍有大量修复（4.18.0 是 v4 线最后一次功能更新）。既然代码不用改，就没有理由停在旧版。

**考虑过的替代方案**：

| 方案 | 否决理由 |
| --- | --- |
| `langfuse==5.3.0` | 服务端 4.5.0 不满足官方要求；且 v5 移除了 `update_current_trace`，本项目本来也没用（v4 线也没有），实际影响是零——但版本约束本身是硬伤 |
| `langfuse==4.5.1` 严格对齐 | 代码与 4.18.0 完全相同，却放弃 v4 线后续全部修复，没有收益 |
| 不锁上限 `langfuse>=4.5` | 未来 `pip install -U` 会把 SDK 升到 v5，而服务端还在 4.5.0 → 静默的不受支持组合。上限 `<5` 是刻意的护栏 |

**落地**：`pyproject.toml` 写 `langfuse>=4.5,<5`，`uv.lock` 锁到 4.18.0。

### D2 — 全进程只允许存在一个 `Langfuse` 客户端实例

**选择**：客户端由 `app/infra/langfuse.py` 的模块级单例持有，**全进程只构造一次**，任何其他位置 MUST NOT 再 `Langfuse(...)`。

**理由**：这是 SDK 的硬约束，不是风格偏好。`langfuse.langchain.CallbackHandler.__init__` 内部走 `get_client()`；而 `get_client()` 在进程内存在 ≥2 个客户端实例时，会**返回一个 `tracing_enabled=False` 的假客户端**（SDK 为防跨项目串号而做的保护）。后果是：CallbackHandler 的埋点被整体静默丢弃——而现象只是「工具和 LLM 调用没出现在 trace 里」，排查起来极其困难。

单实例还有一个附带好处：`get_client()` 在只有 1 个实例时返回的是**保留原凭据的派生客户端**（`_create_client_from_instance` 会把 `secret_key` / `base_url` / `tracer_provider` / `span_exporter` 一并带过去），所以**我们不需要把密钥写进 `os.environ`**——项目用 pydantic-settings 读 `.env`，不污染进程环境变量。派生客户端与原客户端共用同一个 span exporter，因此不会重复上报、后台线程也只有一套。

**落地点**：`app/infra/langfuse.py` 提供 `get_client()`，内部用模块级变量做单例保护；`CallbackHandler` 也由这个模块创建并复用。

**再加一道保险**：装饰器调用时 MUST 把本客户端的 public key 透传给 SDK（`langfuse_public_key` 特殊 kwarg，见事实 9），让 SDK 按 key **精确**取到我们这一个客户端。即使将来进程里真的出现了第二个 public key，埋点也只会退化成「这一路没有记录」，而不是「静默丢数据 + 一句看不懂的 warning」。

### D3 — 分层落位：`app/infra/langfuse.py`

**选择**：新增一个文件专门封装 Langfuse SDK，暴露：

| 导出 | 职责 |
| --- | --- |
| `get_client()` | 返回进程唯一的客户端；未启用时返回 `None` |
| `is_tracing_enabled()` | 开关 + 凭据完整性 + 客户端可用性的合并判定 |
| `get_callback_handler()` | 返回可复用的 `CallbackHandler`（未启用时返回 `None`） |
| `observe(name=..., as_type=...)` | **观测点装饰器**：底层是 SDK 自带的 `langfuse.observe`；追踪未启用时是**真正的空操作**（根本不进 SDK 的装饰器） |
| `propagate_trace_attributes(...)` | 设置 trace 级上下文字段并传播给此后创建的子观测点 |
| `truncate_clause_content(text)` | 条款正文上报前的截断 |
| `current_trace_id()` | 当前 trace id，取不到时返回 `None` |
| `shutdown_langfuse()` | flush + shutdown，挂在 lifespan 的 `AsyncExitStack` 上 |

**理由**：`infra` 的定义是「封装某个第三方库，一个库一个文件」（`app/infra/llm.py` 的 docstring 已经把这条讲清楚了）。Langfuse SDK 完全同质。不放 `core` 是因为 `core` 的判据是「所有层都要用」，而只有 `agents` / `rag` / `modules` 用得上。

**为什么不让业务代码直接 `from langfuse import observe`**：三个理由叠加，缺一不可——

1. **开关判断、异常兜底、截断规则会被散落在 6 个文件里重复三遍**——每多一处重复，就多一处「关掉开关后仍会发请求」的漏网；
2. **SDK 的装饰器在调用时通过全局注册表解析客户端**，而 `get_client()` 在注册表为空时会**按环境变量新建一个客户端**。本项目的 `.env` 会被 `pymilvus` 在 import 时 `load_dotenv()` 灌进 `os.environ`——那意味着「追踪未启用」时，SDK 可能拿环境变量里的 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_HOST` 造一个客户端，**也许是指向 `cloud.langfuse.com` 的**，把用户提问与条款正文发到公网，直接违反「追踪数据不得离开本机」这条硬约束。统一收口之后，「关闭时是真正的空操作」才可验证：**关闭时根本不进 SDK 的装饰器**，不建客户端、不开观测点、不发请求；
3. **客户端钉住**（见 D2）需要把 public key 注入 SDK 的特殊 kwarg，业务代码不该知道这件事。

### D4 — 埋点方式：SDK 自带的 `@observe` 装饰器 + LangChain 的 CallbackHandler

**选择**：所有观测点一律用 **SDK 自带的 `langfuse.observe`**（经 `app/infra/langfuse.py` 的 `observe` 包装），**不手写 `start_as_current_observation` 上下文管理器**；LangChain 能看见的那部分调用（Agent 执行、其内部的 LLM 生成、工具调用）额外由 `CallbackHandler` 自动埋点。

**理由**：

- **装饰器把三件事收在函数定义上**：开观测点 → 跑函数 → 收观测点（含出错标记）。调用点不再被 `with observe_span(...) as span:` 打断——**业务代码里只剩下业务代码**。这正是本变更「不侵入业务逻辑」诉求的技术前提（见 D14）。
- **层级、出错标记、结束时机全部由 SDK 负责**，不自己实现一遍。SDK 已经处理好了三种函数形态，包括 SSE 场景最麻烦的异步生成器（事实 8）。
- **CallbackHandler 已经把 model 名、token 用量、工具入参出参、每次 LLM 轮的耗时都记好了**。手写这些既重复又容易漏字段（尤其 token 用量——手写要从 `response_metadata` 里刨，而 reasoning 模型还有 `output_token_details.reasoning` 这种嵌套结构）。
- **但 RAG 检索链路根本不经过 LangChain**：`ParentChunkRetriever` 直接调 `vector_store.client.search()`（Milvus gRPC），`LlamaCppReranker` 直接发 HTTP 到本机 llama-server。LangChain 对这些完全不可见，只能自己挂观测点——但「自己挂」不等于「手写上下文管理器」，用装饰器挂即可。

**为什么 CallbackHandler 能自动挂到根观测点下**（这是整套方案能成立的关键）：CallbackHandler 内部用 `trace.get_current_span()` 取当前 OTel span 作为父节点（Context 事实 5）。因此只要根观测点在同一 OTel context 里开着，CallbackHandler 产出的 span 自动成为子节点，不需要手工传 `trace_id`。而 OTel context 是 contextvar 实现的，asyncio 子任务自动继承（事实 7）→ LangGraph 节点在哪个 task 执行都不影响父子关系。

**关键约束**：CallbackHandler 的 scope 是 **LangChain 的 run 树**。`route_node` 是 LangGraph 调用的**普通 Python 函数**，不是 Runnable，LangChain 的 callback 不会自动流到 `router.route()` 里面调用的 `self.route_model.invoke(...)`——所以意图识别与查询改写这两处**必须显式传 `config={"callbacks": [handler]}`**。这是最容易漏掉的一处。

**考虑过的替代方案**：

| 方案 | 否决理由 |
| --- | --- |
| 全部手写 span（`with client.start_as_current_observation(...)`） | 层级、出错标记、异步生成器的生命周期全要自己实现一遍；调用点被 `with` 打断，业务代码变形；token 用量与模型名的采集逻辑要在 3 个地方各写一遍，且必然与 SDK 的口径不一致 |
| 只用 CallbackHandler | RAG 检索链路不经过 LangChain，LangChain 对它完全不可见 |

### D5 — 根 trace 的生命周期：装饰在 `ChatService.chat_stream` 上

**选择**：在 `chat_stream` 上挂 `@observe(name="chat")` 装饰器，把「建流 + 迭代取事件」整段包进去。观测点在**函数被调用时开启**、在生成器耗尽或被关闭时结束（事实 8）。

**理由**：一轮对话 = 一条 trace，这是最自然的边界。根观测点必须覆盖**从建流到最后一个 chunk 产出**的完整过程，耗时才有意义。

**为什么不用 FastAPI 中间件开根观测点**：SSE 场景下中间件的 `call_next` 在**响应头发出后就返回**了 StreamingResponse 对象，响应体是之后才被迭代的。中间件里的观测点会在流开始前就结束 → 根观测点的耗时变成「响应头准备时间」，而流式对话的绝大部分耗时发生在之后。观测点会在事件真正发生前就结束。

**async generator 的 contextvar 语义**（曾经是个坑，现在由 SDK 兜住）：PEP 568（每个生成器独立的 context）从未实现，所以 async generator 里的 `with` 进入/退出会作用在**调用方 task 的 context** 上。但 SDK 的 `_ContextPreservedAsyncGeneratorWrapper` 用 `contextvars.copy_context()` 把上下文**保存**下来，每次 `__anext__` 都在保存的上下文里执行（事实 8）→ 生成器体内的字段写入打到的是正确的观测点，不会串到别的请求上。

**替代方案**：在路由依赖里开根观测点、在服务里关。否决——依赖注入在响应开始前执行，而 SSE 没有「响应结束」的回调点来关观测点。

### D6 — trace 级上下文字段用 `propagate_attributes`

**选择**：在根观测点内部立刻用 `app.infra.langfuse.propagate_trace_attributes(...)`（底层是 SDK 的 `propagate_attributes`）设置 `user_id` / `session_id` / `metadata` / `tags` / `environment`。

**理由**：这是 SDK 推荐的 trace 级属性传播方式——它会**同时**设置当前观测点的属性**并传播给此后创建的所有子观测点**。而 `propagate_attributes` 只影响进入该 context **之后**创建的观测点（已存在的不会被回溯更新），所以必须紧跟在根观测点之后调用。

**注意**：SDK v4 线**没有** `update_current_trace()` 这个方法（只有 v3 有）。用 `propagate_attributes` 是 v4 线的正确等价物。

**为什么包一层而不是业务代码直接 import**：追踪未启用时，本项目的封装返回**空上下文**（`contextlib.nullcontext()`）——连一次 OTel 上下文的挂载都不做。业务代码那层 `with` 因此在开关关闭时是真正的空操作，调用形态与引入追踪之前逐字一致。

### D7 — 会话标识复用 `thread_config` 的归一结果

**选择**：`session_id` 取 `app/common/thread_id.py` 的 `thread_config(request.thread_id)` 归一后的值，MUST NOT 使用客户端原始入参。

**理由**：`conversation-session` spec 已经规定会话 ID 的唯一规范形式是「小写带连字符的 UUID 字符串」，且 `thread_config` 是全项目进入 LangGraph 之前的归一入口。复用它，追踪记录里的 `session_id` 与 Checkpointer 里的 `thread_id`、与数据库里的 `chat_threads.id` 是**同一个键**，三处可以互相跳转。用原始入参会造出第四种写法。

### D8 — 条款正文截断只发生在上报路径

**选择**：截断在**构造上报内容时**做，MUST NOT 就地修改业务对象。

**具体做法**：`ParentChunkRetriever.retrieve()` 返回的是交给模型的原始 chunk，**一个字都不能改**。埋点时另建一份「上报视图」——把 `chunk.content` 截断后放进观测点的 input/output，MUST NOT 写回 `chunk.content`。

**理由**：这是本变更最容易踩的坑。条款正文是模型回答质量的基础，`retrieve_insurance_clause` 工具把它返回给模型；一旦在 `retrieve()` 里就地截断，模型看到的就是半条条款，检索质量无声下降——而且**不会报任何错**。截断上限可配（`LANGFUSE_CLAUSE_CONTENT_MAX_CHARS`，默认 2000）只该影响「写进追踪存储多少」。

### D9 — 三层降级：客户端构造失败、埋点自身异常、上报失败

**选择**：

1. **客户端构造失败**（密钥缺失、地址不可达、SDK 内部异常）→ `app/infra/langfuse.py` 捕获，记一条 warning，标记「追踪未启用」，**应用照常启动**。绝不因为追踪配置问题让服务起不来。
2. **埋点自身异常**（开观测点失败、update 失败）→ 装饰器路径上有两层兜底：SDK 的装饰器自己捕获埋点异常、把观测点标成 ERROR 后**原样重新抛出业务异常**（不会把业务异常吞掉）；本项目装饰器内部把摘要写进观测点的那一步（`client.update_current_span(...)`）另有一层 `try/except` 兜底。**只兜埋点自己的异常**，绝不连带吞掉业务异常——这是 `tool_error_guard` 里已经踩过的坑（「`except Exception` 兜住全部，把代码 bug 说成工具不可用」）。
3. **上报失败**（网络不通、401、500）→ SDK 自己是后台批量上报，导出失败只写 SDK 自己的 logger，天然不影响业务。SDK 4.18.0 起观测点导出走 OTLP 端点，失败不会重试到阻塞业务。

**为什么第 1 条尤其重要**：Langfuse 是本项目**唯一一个可以整体缺席而业务完全不受影响的外部依赖**。密钥写错、服务没起、忘了升级服务端——这些都必须是「少一层链路」而不是「服务不可用」。

### D10 — `trace_id` 打通：SSE 错误事件与 REST 错误响应

**选择**：把对外暴露的错误编号与 Langfuse trace id 打通，让用户报障时拿到的编号能直接搜到链路。

**机制**：

- SSE 路径：未预期异常的错误事件在根观测点**仍然打开时**发出（错误事件是在 `chat_stream` 的观测点作用域内 yield 的），因此 `current_trace_id()` 一定拿得到 → `trace_id` = trace id。
- REST 路径：目前没有根观测点（中间件方案已被 D5 否决），`trace_id` 回退为本地生成的关联 id——**与现状行为一致**，不改变任何字段集合。
- 无论哪条路径，取不到 trace id 时 MUST 回退为本地关联 id，**MUST NOT 缺省或改变响应体的字段集合**。

**为什么不把 `trace_id` 加进所有流内错误事件**：流内错误事件的载荷 MUST 与接口错误响应同构，而接口错误响应的 `trace_id` 是**未预期异常才有的可选第三字段**。业务异常与系统异常是**已分类**的故障（用户看得懂「会话不存在」「服务暂时不可用」），给它们附一个内部追踪编号没有意义，也会让前端多解析一个它不用的字段。所以只有未分类异常那一条分支带 `trace_id`。

### D11 — 追踪端点必须是本机自建实例

**选择**：`LANGFUSE_HOST` 可配置，但默认 `http://localhost:3000`，且**在文档与配置注释里明确写「MUST NOT 指向公网 SaaS」**。

**理由**：上报内容包含用户提问、模型回答与保险条款正文。`rag-embedding` 与 `rag-retrieval` 两条 spec 已经确立了「条款正文与用户对话内容不得离开本机」的约束；追踪是这条链路上的**新增出口**，如果指向 `cloud.langfuse.com` 就等于开了个后门。本机自建的 Langfuse 满足这条约束。

**为什么不在代码里强制校验 host 是本机地址**：本机自建实例也可能用 `host.docker.internal` 或内网 IP 之类的地址，字符串前缀校验会误伤。约束靠**默认�� + 文档 + 配置注释**表达，并在 `.env.example` 里写清楚。

### D12 — `LANGFUSE_ENABLED` 默认 `true`，但凭据缺失自动降级

**选择**：`LANGFUSE_ENABLED` 默认 `true`；同时**当 public key / secret key 任一缺失时，自动降级为「追踪未启用」并记 warning**。

**理由**：项目里有「新功能默认关闭」的先例（`QUERY_REWRITE_ENABLED`），但那条规则针对的是**会改变业务行为**的新功能（改写会改变召回结果与延迟，需要评测数据证明收益）。可观测性**不改变业务行为**，它的价值恰恰在「出事的时候它得在」。默认关闭等于默认在最需要的时候没有链路。

而「默认 true」又不等于「默认发请求」——凭据缺失就自动降级，所以不配就是「不生效」，配了就是「生效」，不需要用户额外理解一个开关的默认值语义。`LANGFUSE_ENABLED=false` 保留为「配了但显式关掉」的语义。

### D13 — 采样：`LANGFUSE_SAMPLE_RATE` 默认 `1.0`

**选择**：默认全采样，配置项透传给 SDK。

**理由**：默认全采样才能观察到「长尾的那一次慢请求」。采样是给生产环境降存储成本用的旋钮，不是默认行为。同时它也是「追踪存储膨胀」这个风险的缓解手段之一（见 Risks）。

### D14 — 最小侵入：观测点 MUST 挂在既有函数上

**选择**：所有观测点以装饰器形式挂在**已经存在的**函数上。MUST NOT 为了埋点新增业务函数，MUST NOT 因为埋点改变业务调用结构、控制流或返回值。

**理由**：可观测性是旁路，它的存在 MUST NOT 让业务代码变形。一个为了挂观测点而抽出来的包装方法，会让后来读代码的人分不清「这个函数是业务的一部分，还是为了埋点才存在的」——半年后没人敢删它，而它一旦被删，埋点就跟着断。

**落位表**（观测点 → 挂载的既有函数）：

| 观测点 | 挂载的既有函数 | 位置 |
| --- | --- | --- |
| `chat` | `ChatService.chat_stream` | `app/modules/chat/service.py` |
| `intent_router` | `IntentRouter.route` | `app/agents/intent_router.py` |
| `tool:query_candidate_products` | `query_candidate_products` | `app/agents/tools.py` |
| `tool:retrieve_insurance_clause` | `retrieve_insurance_clause` | `app/agents/tools.py` |
| `tool:save_insurance_plan` | `save_insurance_plan` | `app/agents/tools.py` |
| `rag:query_rewrite` | `LLMQueryRewriter.rewrite`（改写关闭时走 `NullQueryRewriter.rewrite`） | `app/rag/rewriter.py` |
| `rag:recall_dense` | `ParentChunkRetriever._search_dense` | `app/rag/retriever.py` |
| `rag:recall_sparse` | `ParentChunkRetriever._search_sparse` | `app/rag/retriever.py` |
| `rag:rrf_fusion` | `fusion.rrf_fuse` | `app/rag/fusion.py` |
| `rag:rerank` | `ParentChunkRetriever._rerank` | `app/rag/retriever.py` |
| `rag:parent_expansion` | `ParentChunkRetriever._expand_parents` | `app/rag/retriever.py` |
| 保险顾问 Agent 执行、其内部的 LLM 生成、工具调用 | LangChain 的 run 树 | `CallbackHandler` 自动埋点，业务代码零改动 |

**两处需要特别说明的落位**：

- **`rag:recall_dense` / `rag:recall_sparse` 挂在同步的 `_search_dense` / `_search_sparse` 上**：它们经 `asyncio.to_thread` 执行，而 `to_thread` 会 `copy_context()` 传播 contextvars（事实 12）→ 线程里的观测点照样挂在调用点的当前观测点之下，父子关系正确。**不需要为了埋点新写一层 async 包装**。
- **`rag:query_rewrite` 挂在 `LLMQueryRewriter.rewrite` 上**：降级与缓存命中的标记在**这一次调用内部**写入，而不是靠调用方回头去读改写器上的 `last_degraded_reason` 属性——后者是全局单例上的诊断字段，并发请求会互相覆盖（`last_cache_hit` 本来就有这个问题）。把观测点挂在改写器内部，顺手把这个竞态也消掉了。降级原因随**这一次调用的结果**（`_RewriteOutcome`）一起往上传，不经过任何跨请求的共享状态。
- **改写关闭时观测点仍然产出**（落在 `NullQueryRewriter.rewrite` 上）：查询改写是检索链路上的**一个环节**，关掉改写时它仍然在链路上占一格——链路视图里必须能区分「改写没开」与「改写这一环压根没跑」。两个实现都是既有函数，都满足「业务链路本来就会调用」。

**唯一的例外**：`app/rag/fusion.py` 的 docstring 把 `rrf_fuse` 称作「纯函数」。挂上装饰器之后，它在追踪开启时会创建观测点——**追踪关闭时仍然是彻底的空操作**（根本不进 SDK 的装饰器），所以「纯函数」的性质在默认配置下不变。这个取舍是为了避免在 retriever 里新写一个只为埋点存在的包装方法。

**怎么验收这条**：观测点落在哪个函数，MUST 能从代码里的 `@observe` 装饰器**一眼看出来**，而不是靠翻调用链去找 `with`。

### D15 — 采集策略外置：装饰器 + 提取器，业务代码零观测调用

**选择**：观测点的**声明**留在业务函数上（`@observe(...)`），但**采集什么**（入参摘要、出参摘要、trace 级字段）全部搬进 `app/observability/` 下的**提取器**。业务代码里**一行**观测调用都不留；封装层也**不导出**任何「手动写观测点」的入口，唯一的写入通道是装饰器内部。

**理由**：D14 解决了「观测点不挂在为埋点而生的函数上」，但没解决「业务函数体内还写着观测调用」。后者仍然是横切逻辑漏进业务层：算法文件里混着「算指标」的代码，读代码的人分不清哪行是业务、哪行是上报；而每加一个指标就要动一次业务文件。

拆成三个角色之后：

| 角色 | 位置 | 职责 |
| --- | --- | --- |
| 装饰器 | `app/infra/langfuse.py` 的 `observe` | 何时采集、怎么写进观测点、怎么上报 |
| **提取器** | `app/observability/{rag,agents,chat}.py` | **采集什么**（纯函数：取数据 → 拼字典） |
| 业务函数 | `app/rag/` `app/agents/` `app/modules/` | 只算自己的结果 |

**三条硬约束**：

1. **能���入参/返回值推导出来的，一律用提取器，不在业务代码里手写。**
   `rrf_fuse` 的候选条数、召回路数、精排降级事实、工具出参——全部从
   「入参」或「返回值」推导，不再由业务代码主动上报。
2. **函数内部才能拿到的中间状态，让它跟着返回值走。**
   改写的「有没有降级」「有没有命中缓存」不是入参、也不是列表本身能表达的 →
   改写器返回 `RewriteQueries`（`list[str]` 的子类，额外带两个标记），
   提取器从返回值上读。**既不用读改写器实例上的跨请求诊断字段**（全局单例，
   并发会互相覆盖），**也不用让业务代码写一行观测调用**。
3. **追踪关闭时提取器根本不执行。**
   参数绑定、指标计算、字典构造全都不发生——「关闭时是真正的空操作」
   从「返回值不写」升级成「一次都不算」。这正是「先算好再丢掉」和
   「压根不���」的区别。

**采集插在函数体内部，不在装饰器外层**：观测点是 SDK 在**函数被调用那一刻**
开启的。采集必须发生在它之后——早一步写进去的是**父**观测点，晚一步观测点
已经结束。因此装饰器把「采集」包在**被装饰函数**的外面（SDK 装饰的是这个
包装后的函数），而不是包在自己的外面。

**采集失败的隔离**：提取器抛异常 → 记一条 warning → **业务照常返回**。
只吞采集自身的异常，绝不连带吞掉业务异常（`tool_error_guard` 里已经踩过
「`except Exception` 兜住全部，把代码 bug 说成工具不可用」的坑）。

**代价**：提取器要能从入参/返回值推导出指标 occasionally 需要**重算**一次
纯函数（如寒暄意图名要重新匹配一次、`thread_config` 要再归一一次）。这些都是
**纯函数、零副作用、零 IO**，代价可以忽略；换来的是业务代码完全干净。

**怎么验收这条**：业务模块（`app/rag/` `app/agents/` `app/modules/`）里
MUST NOT 出现手动写观测点的调用（`update_current_span(...)` /
`propagate_trace_attributes(...)`）——由 `tests/test_observability.py` 的 AST
扫描锁定，同时锁定封装层不导出 `update_observation`。

## Risks / Trade-offs

| 风险 | 缓解 |
| --- | --- |
| **埋点调用本身拖慢主链路**。每个观测点都有 SDK 调用开销 | SDK 走后台批量上报，埋点调用只是入队；`LANGFUSE_SAMPLE_RATE` 提供采样降级；`LANGFUSE_ENABLED=false` 提供彻底关闭 |
| **追踪存储膨胀**。条款正文按 2000 字符/条 × 每轮若干条 | 截断上限可配（D8）；采样可降级；`LANGFUSE_RELEASE` + `LANGFUSE_ENVIRONMENT` 让不同环境的存储可以分开看/清 |
| **误改 SDK 客户端实例数导致埋点被静默丢弃**（D2 的 SDK 保护机制） | 客户端只由 `app/infra/langfuse.py` 构造；单测断言「重复调用 `get_client()` 返回同一实例」；代码评审把「新增 `Langfuse(...)` 字面量」列为红线 |
| **SDK 与服务端版本漂移**。服务端 4.5.0 + SDK 4.18.0 是官方支持矩阵内的组合，但 4.18.0 比 4.5.0 新 | 已实测服务端 OTLP 端点存在（Context 事实 2）；SDK 导出失败只写日志不影响业务（D9 第 3 条）；升级服务端到 ≥4.59 后可直接升 SDK v5，埋点代码无需改动（Context 事实 4） |
| **条款正文进了追踪存储**。追踪存储是 ClickHouse，不是日志文件 | 端点限定本机自建（D11）；截断可控（D8）；上报内容不含凭据 |
| **双份可观测出口造成认知分裂**：日志与 Langfuse 说法不一致 | 日志是「事件流契约」（被评测消费），Langfuse 是「链路视图」（给人看）。两者职责不同，不合并——日志的事件名与字段**一个字都不改** |
| **async generator 里的 contextvar 泄漏窗口**（D5） | SDK 的 `_ContextPreservedAsyncGeneratorWrapper` 逐次迭代保存并恢复上下文（事实 8），层级不会串台；若将来在 SSE 消费侧加埋点，需重新评估 |
| **埋点侵入业务代码**（D14） | 观测点一律用装饰器挂在既有函数上；不新增业务函数、不改调用结构；开关关闭时业务代码形态逐字不变 |

## Migration Plan

1. **前置（人工，一次性）**：在 Langfuse UI（`http://localhost:3000`）里建项目，生成 API Key（public key + secret key），拿到项目 id。**本仓库不负责编排 Langfuse 服务**——它已经在本机跑着。
2. **代码落地**：按 tasks.md 顺序实施。依赖加进 `pyproject.toml` 后跑 `uv lock` / `uv sync`。
3. **配置**：`.env` 里加 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST=http://localhost:3000`；`.env.example` 同步补样例与说明。
4. **验证**：起服务发一轮对话 → Langfuse UI 里能看到 trace → 检查 span 层级是否符合预期（根 trace 下挂 agent / tool / rag 子节点）。
5. **回滚**：把 `LANGFUSE_ENABLED=false` 写进 `.env` 重启即可，业务行为回到未引入追踪的状态（requirement 已保证「关闭时行为不变」）。回滚**不需要**回退代码、不需要停 Langfuse 服务。

## Open Questions

- **`LANGFUSE_RELEASE` 的取值来源**：design 暂定取 git commit short sha 或手工配置的版本号。git sha 需要在启动时执行一次 `git rev-parse`——在 Docker 镜像里 git 可能不存在，因此暂定「优先读环境变量，未配置则留空」，不引入运行时 git 调用。若后续确实需要按版本切分 trace，再单独处理。

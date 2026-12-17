# Tasks

> 实施约定：测试文件一律用**纯 assert**（不用 pytest 专有 fixture / `pytest.raises`），保证 `pytest` 与 `tests/run_tests_stdlib.py` 两套运行器行为一致（见 `tests/run_tests_stdlib.py` 的模块 docstring）。
> 测试**不连真实 Langfuse 服务**：全部靠注入替身与开关关闭来验证。

## 1. 依赖与配置项

- [x] 1.1 在 `agent-service/pyproject.toml` 的 `dependencies` 中加入 `langfuse>=4.5,<5`，执行 `uv lock && uv sync` 后验证：`uv.lock` 中 langfuse 解析为 **4.18.0**（不是 4.5.1、也不是 5.x），且 `uv run python -c "import langfuse; print(langfuse.__version__)"` 输出 `4.18.0`
- [x] 1.2 在 `agent-service/app/core/config.py` 新增 `ObservabilitySettings`（alias 依次为 `LANGFUSE_ENABLED` / `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` / `LANGFUSE_ENVIRONMENT` / `LANGFUSE_RELEASE` / `LANGFUSE_SAMPLE_RATE` / `LANGFUSE_CLAUSE_CONTENT_MAX_CHARS`）并挂到 `Settings.observability`；默认值：`ENABLED=true`、`HOST=http://localhost:3000`、`ENVIRONMENT=local`、`SAMPLE_RATE=1.0`、`CLAUSE_CONTENT_MAX_CHARS=2000`、两个 key 为空串。验证：`tests/test_observability.py` 中新增的「配置默认值与覆盖」用例通过（用 `monkeypatch` 之外的方式——直接构造 `ObservabilitySettings` 实例传值断言）
- [x] 1.3 在 `agent-service/.env.example` 补 `LANGFUSE_*` 全部样例与说明，其中必须写明三件事：① `LANGFUSE_HOST` 必须是**本机自建实例**、MUST NOT 指向 `cloud.langfuse.com`（上报内容含条款正文与用户对话内容，指向云端等于让它们离开本机）；② 密钥从 Langfuse UI 的项目设置里取；③ 把 `LANGFUSE_ENABLED=false` 作为「临时关闭追踪」的开关写明。验证：`.env.example` 里 8 个配置项齐全且每项都有注释说明
- [x] 1.4 在 `agent-service/README.md` 补一节「可观测性（Langfuse）」，写明：服务端为本机 Docker 自建的 Langfuse v4.5.0、SDK 锁在 v4 线的原因（v5 要求服务端 ≥ 4.59）、本地首次接入的三步（建项目取密钥 → 写 `.env` → 起服务发一轮对话看 trace）、以及「关掉追踪只需 `LANGFUSE_ENABLED=false`」的应急手段。验证：README 里该节包含上述四要点

## 2. SDK 封装层（`app/infra/langfuse.py`）

- [x] 2.1 新建 `agent-service/app/infra/langfuse.py`，实现进程内**唯一**的 `Langfuse` 客户端（模块级单例 + 构造失败降级）：公开 key / secret key 任一为空、或客户端构造抛异常时，记一条 warning 并把追踪标记为「未启用」，**MUST NOT 抛出异常**、MUST NOT 影响应用启动。导出 `get_client()`（无客户端时返回 `None`）与 `is_tracing_enabled()`。验证：`tests/test_observability.py` 中新增的「凭据缺失时 `is_tracing_enabled()` 为假且 `get_client()` 返回 None」用例通过
- [x] 2.2 在同一文件实现 `observe(name=..., as_type=...)` **观测点装饰器**（底层是 SDK 自带的 `langfuse.observe`；提取器算好的摘要由装饰器内部直接调 `client.update_current_span(...)` 写入，**不导出**手动写入入口）：`observe` 在追踪未启用时**根本不进 SDK 的装饰器**（不建客户端、不开观测点、不发请求，函数原样返回）；埋点自身抛异常时业务异常仍然向上抛出（MUST NOT 连带吞掉业务异常）；显式传 `capture_input=False` / `capture_output=False`——自动捕获会把 ORM 对象与**完整的条款正文**拖进上报内容，越过「上报边界」；把本客户端的 public key 以 `langfuse_public_key` 传给 SDK **钉住客户端**（绕开「进程内 ≥2 个客户端实例 → SDK 返回禁用追踪的假客户端 → 埋点被静默丢弃」的保护机制）。同文件实现 `truncate_clause_content(text)`——按 `LANGFUSE_CLAUSE_CONTENT_MAX_CHARS` 截断并返回字符串，**原字符串 MUST NOT 被就地修改**；实现 `current_trace_id()`（取不到返回 `None`）。验证：新增用例「埋点抛异常时业务异常仍然向上抛出」「截断后长度不超限且原串不变」「关闭时装饰器是空操作」
- [x] 2.3 在同一文件实现 `get_callback_handler()`：返回可复用的 `langfuse.langchain.CallbackHandler` 单例（未启用时返回 `None`）。**关键约束**：全进程 MUST NOT 出现第二个 `Langfuse(...)` 构造——SDK 的 `get_client()` 在进程内存在 ≥2 个客户端实例时会返回**禁用追踪**的假客户端，导致 CallbackHandler 的埋点被静默丢弃。验证：新增用例「连续两次 `get_client()` 返回同一对象」「`get_callback_handler()` 两次返回同一对象」
- [x] 2.4 在同一文件实现 `shutdown_langfuse()`：`flush()` + `shutdown()`，重复调用 MUST 安全（幂等）。验证：新增用例「未启用时调用 `shutdown_langfuse()` 不抛异常」「重复调用不抛异常」
- [x] 2.5 在 `tests/test_observability.py` 顶部加注释说明本文件测试**不连真实 Langfuse**：全部用开关关闭 + 替身对象验证。验证：`python -m pytest tests/test_observability.py` 与 `python -m tests.run_tests_stdlib test_observability` **两套运行器都通过**

## 3. 对话链路埋点（trace 根 + LangChain 侧）

- [x] 3.1 在 `agent-service/app/modules/chat/service.py` 的 `chat_stream` 上挂 `@observe(name="chat")` **装饰器**（底层是 SDK 自带的 `langfuse.observe`）：根观测点在**函数被调用时开启**、在生成器耗尽或关闭时结束，MUST 覆盖「建流 + 迭代取事件」整段（MUST NOT 用 FastAPI 中间件开根观测点——SSE 场景下中间件会在响应头发出后就返回，观测点提前结束，耗时失真）。观测点的 `input` 为用户提问原文；紧接其后用 `propagate_trace_attributes(...)` 设置 `user_id`、`session_id`、`environment`、`tags`、`metadata`。`session_id` MUST 取 `thread_config(request.thread_id)` 归一后的值，MUST NOT 用客户端原始入参。验证：新增用例「`session_id` 为归一后的 UUID 而非原始入参」
- [x] 3.2 在同一文件的 `astream_events` 调用里挂上 `get_callback_handler()`（`config={"callbacks": [handler]}`），使保险顾问 Agent 的执行、其内部的 LLM 生成与三个工具调用**自动埋点**并成为根观测点的子节点。追踪未启用时 handler 为 `None`，MUST NOT 传空 callbacks 影响行为。验证：新增用例「未启用追踪时 `astream_events` 的 config 不含 callbacks 或含空列表」
- [x] 3.3 在 `agent-service/app/agents/intent_router.py` 的 `route()` 上挂 `@observe(name="intent_router")`，并把 `get_callback_handler()` 通过 `config={"callbacks": [handler]}` **显式**传给 `self.route_model.invoke(...)`。**这一处 MUST NOT 依赖自动传播**——`route_node` 是 LangGraph 调用的普通 Python 函数而非 Runnable，LangChain 的 callback 不会自动流进来。寒暄规则命中路径（未调用模型）也要产出观测点。验证：新增用例「寒暄路径同样产生观测点」「意图识别的模型调用携带 callback」
- [x] 3.4 在 `agent-service/app/rag/rewriter.py` 的 `LLMQueryRewriter.rewrite` 上挂 `@observe(name="rag:query_rewrite")`，并把 `get_callback_handler()` 显式传给 `model.ainvoke(...)`；改写降级（`EVENT_DEGRADED`）与缓存命中（`EVENT_CACHE_HIT`）MUST 在观测点上体现为可查的标记，且标记 MUST 在**这一次调用内部**写入（MUST NOT 依赖改写器实例上跨请求的诊断字段——改写器是全局单例，并发请求会互相覆盖）。验证：新增用例「改写调用携带 callback」「降级路径的观测点标记为降级」

## 4. 工具与 RAG 检索链路埋点

- [x] 4.1 在 `agent-service/app/agents/tools.py` 的三个工具（`query_candidate_products` / `retrieve_insurance_clause` / `save_insurance_plan`）各挂 `@observe(name="tool:<工具名>", as_type="tool")`，记录工具名、入参与出参。出参 MUST 沿用各工具**现有**的字段边界（MUST NOT 带出 ORM 内部字段、MUST NOT 带出异常堆栈或内部路径）。验证：新增用例「工具出参不含堆栈与内部路径」
- [x] 4.2 在 `agent-service/app/rag/retriever.py` 为检索链路的各子环节产出观测点：稠密召回、稀疏召回、精排重排、父块展开（查询改写与 RRF 融合分别落在 `app/rag/rewriter.py` 与 `app/rag/fusion.py`——见 4.5 / 4.6 的收敛任务）。精排观测点 MUST 记录**是否降级及降级原因**（对应既有事件 `rag_rerank_degraded`）；召回观测点 MUST 记录产品过滤条件与召回条数。验证：新增用例「精排降级时观测点记录降级事实与原因」
- [x] 4.3 **（关键，防静默降质）**在 `agent-service/app/rag/retriever.py` 实现条款正文的**上报视图**：命中条款的正文按 `LANGFUSE_CLAUSE_CONTENT_MAX_CHARS` 截断后放进观测点，而 `retrieve()` 返回给 `retrieve_insurance_clause` 工具的 `chunk.content` MUST 保持**完整原文、一字不改**。MUST NOT 在 `retrieve()` 内就地截断 `chunk.content`——那会让模型看到半条条款，检索质量无声下降且不报任何错。验证：新增回归用例「构造一条超长条款，`retrieve()` 返回的正文长度不变、而观测点里的正文长度不超过上限」
- [x] 4.4 在 `tests/test_observability.py` 中补齐本组用例后，验证 `python -m pytest tests/test_observability.py` 与 `python -m tests.run_tests_stdlib test_observability` **两套运行器都通过**

- [x] 4.5 **（最小侵入收敛，D14）**把 `rag:query_rewrite` 观测点从 `ParentChunkRetriever._rewrite` 迁到**既有的** `LLMQueryRewriter.rewrite` 上，并**删除 `_rewrite`** 这个只为埋点而存在的包装方法；改写的降级与缓存命中标记 MUST 在**这一次调用内部**写入观测点（MUST NOT 依赖改写器实例上跨请求的诊断字段——改写器是全局单例，并发请求会互相覆盖）。验证：`app/rag/retriever.py` 里不再有 `_rewrite`；`rag:query_rewrite` 观测点仍出现在检索链路上；检索链路的耗时与返回结果 MUST NOT 变化
- [x] 4.6 **（最小侵入收敛，D14）**把 `rag:rrf_fusion` 从新增的 `_fuse` 迁到**既有的** `fusion.rrf_fuse` 上并删除 `_fuse`；把 `rag:recall_dense` / `rag:recall_sparse` 从新增的 `_recall_dense` / `_recall_sparse` 迁到**既有的** `_search_dense` / `_search_sparse` 上并删除这两个包装方法——`_recall` 的调用形态 MUST NOT 改变（仍是 `asyncio.to_thread(self._search_dense, ...)`；`to_thread` 会 `copy_context()` 传播 contextvars，线程里的观测点层级照样正确）。验证：`app/rag/retriever.py` 的改动收敛为「既有方法上加装饰器」；`tests/test_rag_retriever.py` MUST 保持全绿；检索结果与耗时 MUST NOT 变化

## 5. `trace_id` 打通

- [x] 5.1 在 `agent-service/app/common/exception_handlers.py` 的未预期异常分支：对外的 `trace_id` 改为**优先取当前 Langfuse trace id**（`current_trace_id()`），取不到时回退为现有的 `uuid.uuid4().hex`。回退时错误响应体的字段集合 MUST 与追踪可用时**完全一致**（MUST NOT 缺省 `trace_id`、MUST NOT 为空）。验证：新增用例「无追踪记录时 `trace_id` 仍存在且非空」「有追踪记录时 `trace_id` 等于该 trace id」
- [x] 5.2 在 `agent-service/app/modules/chat/service.py` 的流内错误分支：`except Exception`（未分类异常）发出的错误事件额外附带 `trace_id`；`BusinessException` 与 `SystemException` 两个分支 MUST NOT 附带（它们是已分类故障，错误码已足够定位）。`trace_id` 取当前 trace id，取不到回退本地关联 id。验证：新增用例「未分类异常的错误事件带 `trace_id`」「业务异常与系统异常的错误事件只有 `code` 与 `message` 两个字段」
- [x] 5.3 在 `tests/test_error_response_shapes.py`（或 `test_observability.py`）中补齐本组用例后，验证 `python -m pytest tests/test_error_response_shapes.py tests/test_observability.py` 与对应的 `run_tests_stdlib` 调用**两套运行器都通过**

## 6. 生命周期与降级

- [x] 6.1 在 `agent-service/app/lifecycle.py` 的 lifespan 里接入 Langfuse：启动期构造客户端（失败只记 warning，**MUST NOT 阻塞应用启动**），并把 `shutdown_langfuse` 注册到现有的 `AsyncExitStack`（`stack.callback`），使关闭时 flush + shutdown 按逆序执行。验证：新增用例「启动期客户端构造失败时应用仍能完成启动流程」
- [x] 6.2 验证「关闭时行为不变」这条 requirement：`LANGFUSE_ENABLED=false` 时（a）不向 Langfuse 发出任何请求、(b) 对话的响应内容与错误码不变、(c) 现有日志事件与字段**一字未改**。验证：新增用例「开关关闭时 `observe` 装饰器为空操作且不发请求」「开关关闭时错误响应体字段集合不变」，并在 `tests/test_observability.py` 里断言既有日志事件名常量（如 `EVENT_RERANK_DEGRADED` / `EVENT_DEGRADED`）**未被改动**

## 7. 端到端验证

- [x] 7.1 **人工前置**：在 Langfuse UI（`http://localhost:3000`）建项目并生成 API Key，写入 `agent-service/.env` 的 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`（本仓库**不负责**编排 Langfuse 服务，它已在本机 Docker 中运行）。验证：`.env` 中两��� key 非空，且 Langfuse UI 的项目设置里能看到同一对 key
- [x] 7.2 起服务发一轮**会触发 RAG 检索**的提问（如「买完多久能退」），在 Langfuse UI 里验证：存在一条根 trace；其下挂有意图识别、Agent、工具调用、检索子环节（改写 / 稠密召回 / 稀疏召回 / 融合 / 精排 / 父块展开）、模型生成这些子节点；父子层级正确；精排观测点上有耗时与降级标记；模型生成观测点上有模型名与 token 用量
- [x] 7.3 在同一条 trace 上验证上报范围：用户提问与模型回答为**全文**；命中条款正文被截断到 `LANGFUSE_CLAUSE_CONTENT_MAX_CHARS` 以内；任何字段中都不出现密钥、数据库口令、异常堆栈或内部路径
- [x] 7.4 把 `LANGFUSE_ENABLED=false` 重启服务，再发同一提问，验证：对话正常完成、响应与关前一致、Langfuse UI 里**没有**新增 trace；同时把 `LANGFUSE_ENABLED=true` 恢复
- [x] 7.5 跑一遍既有测试套件确认无回归：`python -m pytest tests/`（或 `python -m tests.run_tests_stdlib`），验证全部通过，重点关注 `test_rag_retriever.py` / `test_rag_rewriter.py` / `test_error_response_shapes.py` / `test_tool_error_guard.py`

- [x] 7.6 验证「最小侵入」（D14）：MUST NOT 存在「只被观测点调用」的业务函数——每一个 `@observe` 装饰器都挂在**业务链路本来就会调用**的函数上；`app/rag/retriever.py` / `app/rag/rewriter.py` / `app/rag/fusion.py` / `app/agents/tools.py` / `app/agents/intent_router.py` / `app/modules/chat/service.py` 的改动 MUST NOT 包含业务调用结构的改写。验证：逐个列出 `@observe` 装饰器所在的函数，确认每一个都在业务链路上被调用

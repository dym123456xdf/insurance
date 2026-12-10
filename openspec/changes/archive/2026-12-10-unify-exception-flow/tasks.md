# Tasks

## 1. 后端：异常体系基础（默认值、错误码参数、对客文案单一来源）

- [x] 1.1 修正 `agent-service/app/core/exceptions.py` 的 `BusinessException`：默认 `status_code` 由 `500` 改为 `400`，默认 `message` 由 `"服务器内部错误"` 改为面向用户的兜底文案（如"请求无法处理，请检查后重试"），并在类文档中写明"默认值必须与本类语义一致"这一约束。验证：读代码确认默认值已改；`tests/test_exception_hierarchy.py` 断言 `BusinessException().status_code == 400` 且 `BusinessException().status_code < 500`。
- [x] 1.2 给 `BusinessException.__init__` 增加可选 `code` 关键字参数（`def __init__(self, message: str | None = None, *, code: str | None = None)`）：不传 `code` 时沿用类属性（子类覆盖仍生效），传了则实例级覆盖。不改动 `message` 的现有位置参数用法。验证：`tests/test_exception_hierarchy.py` 断言 `BusinessException("x").code == "BUSINESS_EXCEPTION"`、`BusinessException("x", code="PLAN_NOT_FOUND").code == "PLAN_NOT_FOUND"`、以及子类 `InsurancePlanNotFoundException().code == "PLAN_NOT_FOUND"` 仍成立。
- [x] 1.3 新增 `agent-service/app/core/messages.py` 作为对客文案的唯一事实来源，收纳系统异常文案、未预期异常文案、业务异常兜底文案、流式对话服务故障文案、工具失败文案五个常量；每个常量写清"用于哪一类失败"。验证：读代码确认五个常量齐备且无重复定义。
- [x] 1.4 让 `agent-service/app/core/exceptions.py` 的 `SystemException.message` 与 `agent-service/app/common/error_responses.py` 的 `INTERNAL_ERROR_MESSAGE` 改为引用 `app/core/messages.py` 的常量（保持 `common` → `core` 的单向依赖），`common/error_responses.py` 再导出这些名字以保持既有导入路径可用。验证：`tests/test_error_responses.py` 全部用例仍通过（不改动该测试文件）；`tests/test_exception_hierarchy.py` 断言 `SystemException().message` 与 `messages.SYSTEM_ERROR_MESSAGE` 相等。
- [x] 1.5 新增 `agent-service/tests/test_exception_hierarchy.py`（纯 assert 风格，与 `tests/run_tests_stdlib.py` 双跑兼容），覆盖：业务异常默认 4xx、默认文案不是"服务器内部错误"、`code` 关键字参数的行为、子类 `code` 覆盖仍然有效、系统异常文案固定不可覆盖。验证：`.venv/bin/python -m tests.run_tests_stdlib test_exception_hierarchy` 输出 `N passed, 0 failed`。

## 2. 后端：依赖故障判定清单扩展与产生端收敛

- [x] 2.1 扩展 `agent-service/app/infra/errors.py` 的 `INFRASTRUCTURE_ERRORS`：加入 `pymilvus.exceptions.MilvusException` 与 `httpx.HTTPError`（`httpx.TimeoutException` 是其子类，一并覆盖）；在注释中写清每项含义，并**显式写明**刻意排除的两类：`Exception` 本身（代码缺陷不是依赖故障）与 RAG 层的降级信号 `RerankUnavailableError`（重排不可用时降级是既有规格要求的行为）。验证：读代码确认清单里没有 `Exception` 也没有 `RerankUnavailableError`。
- [x] 2.2 在 `agent-service/app/infra/database.py` 抽出不依赖 FastAPI 的会话作用域（`async_session_scope()`），供 `get_session` 与 Agent 工具共用；`get_session` 改为基于它实现，原有"基础设施异常 → `SystemException`"的收敛行为 MUST NOT 改变。验证：`tests/test_error_responses.py` 与现有全部测试仍通过。
- [x] 2.3 改造 `agent-service/app/agents/tools.py` 的两处会话使用（`query_candidate_products` 与 `save_insurance_plan`）：改用 2.2 的会话作用域，并在作用域内把依赖类失败收敛为 `SystemException(cause=e)`（`raise ... from e`）。验证：读代码确认两处都不再直接裸用 `AsyncSessionFactory()`；构造数据库不可用场景，工具路径上的失败被归类为系统异常而非未归类异常。
- [x] 2.4 复核 `agent-service/app/rag/` 全链路，确认 RAG 的**有意降级**行为未被 2.1 破坏：单路召回失败降级（`retriever.py` 的 `asyncio.gather(return_exceptions=True)`）、重排不可用降级（`reranker.py`）、查询改写失败降级（`rewriter.py`）三处 MUST 保持原样。验证：跑 `tests/test_rag_retriever.py`、`tests/test_rag_reranker.py`、`tests/test_rag_rewriter.py` 全部通过；读 `rag/reranker.py` 确认 `httpx` 异常仍在客户端层先转成 `RerankUnavailableError`。

## 3. 后端：业务错误码粒度与状态码语义

- [x] 3.1 在 `agent-service/app/modules/insurance_plan/exceptions.py` 定义该模块的业务错误码常量（产品不存在 / 产品已下架 / 方案内产品重复 / 分配预算低于最低保费 / 分配预算高于最高保费 / 最低保费数据缺失 / 方案总额超预算 / 推荐理由缺失），并在注释中写明"错误码是对外契约，不得随手更改"。验证：读代码确认八个错误码齐备且互不相同。
- [x] 3.2 把 `agent-service/app/modules/insurance_plan/service.py` 的 8 处 `raise BusinessException(...)` 全部改为携带对应业务错误码；**逐条复核消息内容**，确认每条都是可行动提示、且不含堆栈 / 路径 / 第三方原始报错。验证：`tests/test_insurance_plan.py` 全部通过；新增断言逐条校验 8 种校验失败各自抛出的 `code` 互不相同，且 `status_code` 均为 4xx。
- [x] 3.3 把 `agent-service/app/modules/chat_thread/exceptions.py` 的 `ChatThreadNotFoundException.status_code` 由 `400` 改为 `404`，并确认其 `message` 保持"不区分不存在与不属于你"的模糊表述。验证：读代码确认状态码已改；请求不存在的会话返回 404 + `{"code":"CHAT_THREAD_NOT_FOUND","message":"当前会话不存在 或者 不属于当前用户"}`。
- [x] 3.4 全仓扫描 `raise BusinessException`，确认没有遗留未指定错误码的调用点（模块自己的具名异常子类除外）。验证：`grep -rn "raise BusinessException" app/` 的每一处都带 `code=` 参数。

## 4. 后端：未预期异常的错误编号

- [x] 4.1 在 `agent-service/app/common/exception_handlers.py` 的未预期异常处理器里生成一个错误编号（UUID 或同等不可预测值），写入响应体的 `trace_id` 字段，并同时通过日志上下文绑定，使该次请求的所有日志都带上同一个编号。验证：构造一个未预期异常，响应体为 `{"code":"INTERNAL_ERROR","message":"服务器内部错误，请稍后重试","trace_id":"..."}`，且服务端日志中同一编号贯穿出现。
- [x] 4.2 复核 `trace_id` 不含堆栈、路径、SQL 或第三方原始报错；确认业务异常与系统异常的响应体**逐字节不变**（不带 `trace_id`）。验证：读代码确认 `trace_id` 只在未预期异常分支产生；`tests/test_error_responses.py` 全部通过。
- [x] 4.3 在 `agent-service/tests/test_error_responses.py` 之外新增针对错误响应结构的断言（业务异常 / 系统异常 / 未预期异常三种响应体的字段集合）。验证：新增用例通过。

## 5. 后端：流式对话的流内错误契约

- [x] 5.1 改造 `agent-service/app/modules/chat/service.py` 的错误分支：新增 `BusinessException` 分支；`SystemException` 分支的错误码改为读取异常自身的 `e.code`（而非写死的字符串字面量）；未预期异常分支的错误码使用统一常量。三个分支的错误文案统一取自 `app/core/messages.py`。验证：读代码确认不再出现字面量 `"INTERNAL_ERROR"`；构造三类失败分别确认流内错误事件的 `code` 分别为业务码 / `SYSTEM_ERROR` / `INTERNAL_ERROR`。
- [x] 5.2 移除错误分支中额外补发的 `event: message` 错误文案事件 —— 错误 MUST NOT 以普通对话消息的形式呈现。验证：读代码确认错误分支只发 `event: error`；流内失败时前端收到的消息序列中不含那条错误文案。
- [x] 5.3 复核流内错误事件的载荷结构为 `{"code": ..., "message": ...}`，与接口错误响应同构；确认正常收尾事件（`event: done`）不受影响。验证：读代码确认载荷结构；正常对话的流序列不变。
- [x] 5.4 改造 `agent-service/app/agents/orchestrator.py` 的意图识别失败分支：不再把 `SystemException` 吞成一条普通 `AIMessage`，而是让异常继续向上抛，由 5.1 的流内错误分支统一翻译；同时把该分支里硬编码的重复文案改为引用 `app/core/messages.py`。验证：读代码确认编排层不再返回那条 AI 回复、且文案常量只有一处定义；模拟意图识别模型不可用，流内发出错误事件且错误码为 `SYSTEM_ERROR`。

## 6. 前端：错误提取单一入口与错误码透传

- [x] 6.1 在 `frontend/src/api.ts` 给 `ApiError` 增加 `code` 字段（机器可读错误码），保留现有 `message` 与 `status` 语义不变（`status === 401` 的登录态判断不受影响）。验证：`npm run build`（含 `tsc`）通过。
- [x] 6.2 在 `frontend/src/api.ts` 抽出一份共用的错误处理实现，替换 `request` / `authorizedBusinessRequest` / `agentRequest` / `streamChat` 四处复制粘贴的错误处理块；**兜底文案改为由调用方传入**（必填参数，漏传在编译期报错），使页面自己写的语境化默认文案（如"产品加载失败"、"删除会话失败"）真正可达。验证：读代码确认四处不再各自复制；删除一个接口的兜底参数后 `tsc` 报"缺少参数"。
- [x] 6.3 让**网络层失败**（`fetch` 抛错）与**响应体解析失败**（成功状态码但响应体非 JSON）也走同一条文案提取路径，收敛为可读中文，不再把浏览器 / 运行时的原始英文错误上屏。验证：读代码确认两处异常被捕获并转换；浏览器断网后页面展示中文提示而非 "Failed to fetch"。
- [x] 6.4 修正 `frontend/src/api.ts` 中 `request` 包装函数缺少 `204` 空响应体处理的问题（另两个包装函数已有）。验证：读代码确认三处行为一致。
- [x] 6.5 执行 `npm run build`（含 `tsc` 类型检查）与 `npm run lint`，确认均无报错。验证：两条命令退出码均为 0。

## 7. 前端：识别流内错误事件与流完整性

- [x] 7.1 在 `frontend/src/api.ts` 的 SSE 事件处理里增加 `error` 事件分支：解析错误载荷的 `code` 与 `message`，抛出携带错误码的错误对象，沿用统一文案提取路径。验证：读代码确认存在 `error` 分支；构造一个错误事件，前端以失败结束本轮并带上错误码。
- [x] 7.2 在 `frontend/src/api.ts` 的 `streamChat` 中校验流的正常收尾：流未正常结束（连接中断、服务端提前结束）时按失败处理并给出可读提示，MUST NOT 把半截回答当作完整回复。验证：读代码确认有收尾校验；中途断开连接时页面出现失败提示而非静默结束。
- [x] 7.3 调整 `frontend/src/AdvisorPage.tsx`：流式失败以错误提示呈现，MUST NOT 渲染成正常的助手聊天气泡；并按错误码对"会话不存在"这类业务错误给出可区分的引导。验证：读代码确认失败分支走错误渲染路径；浏览器实测一次流内故障，页面展示错误提示而非助手回复气泡。
- [x] 7.4 执行 `npm run build` 与 `npm run lint`，确认无报错。验证：两条命令退出码均为 0。

## 8. 回归与验证

- [x] 8.1 后端全路径回归：逐条触发并记录实际状态码与响应体 —— 业务异常（不存在会话、非法会话 ID）、系统异常（数据库不可用、向量库不可用、模型服务不可用）、参数校验失败（非法 `x-user-id`）、HTTP 异常（不存在路径、错误方法）、未预期异常、流内业务异常、流内系统异常、意图识别模型不可用。确认每一条都符合 `specs/error-handling/spec.md`，且所有响应体中都不含异常堆栈、英文校验详情或第三方原始报错。验证：逐条记录实际请求的响应码与 JSON，汇入本文件的验证记录章节。
- [x] 8.2 回归同一依赖故障在不同入口的表现一致性：数据库不可用时，接口路径与 Agent 工具路径 MUST 都表现为 503 / `SYSTEM_ERROR`。验证：两条路径分别构造并记录结果。
- [x] 8.3 确认原有功能未回归：产品列表、会话增删改查、SSE 流式对话、健康检查、RAG 检索与查询改写降级均正常；RAG 的三处有意降级行为 MUST 未被 2.1 破坏。验证：实际请求均返回预期结果；`tests/` 全部用例通过。
- [x] 8.4 运行后端全部测试（pytest 与标准库运行器双跑）：`.venv/bin/python -m pytest tests/ -q` 与 `.venv/bin/python -m tests.run_tests_stdlib`。验证：两套运行器均报 0 failed。
- [x] 8.5 执行 `openspec validate unify-exception-flow --strict`，确认 spec 与产物全部合规。验证：validate 无报错。

## 9. 文档

- [x] 9.1 复核 `README.md` 中的错误响应相关小节：若描述了响应体结构、错误码表或错误处理流程，按本次变更更新（新增 `trace_id`、业务错误码细化、会话 404、流内错误契约）。验证：README 中不存在与实现不符的描述。
- [x] 9.2 复核 `agent-service/app/core/exceptions.py`、`app/core/messages.py`、`app/infra/errors.py` 的注释：确认"哪些异常算依赖故障""为什么业务异常默认是 4xx""为什么工具失败要分三类"这些**为什么**都写在代码里，而不是只写在 design.md 里。验证：逐个文件通读注释，确认每条关键约束都有对应的"为什么"说明。

## 验证记录（2026-12-10）

回归环境：Docker（postgres + milvus + minio + etcd + attu）、本机 Ollama（bge-m3）、
两个后端实例 —— **8001**（默认配置，全依赖可用）与 **8002**（`MINIMAX_BASE_URL` 指向
不可达地址，模拟模型服务不可用）。前端用 vite dev server（`VITE_BACKEND_PORT=8002`）
配合 Playwright 实测。

### 8.1 后端全路径回归：实际状态码与响应体

| 场景 | 请求 | 实际状态码 | 实际响应体 |
|---|---|---|---|
| 健康检查 | `GET /health` | 200 | `{"status":"ok"}` |
| 产品列表（未回归） | `GET /api/v1/products` | 200 | 12 个产品，字段完整 |
| 会话增删改查（未回归） | `POST/GET/PATCH/DELETE /api/v1/chat-threads*` | 200 / 204 | 正常返回会话对象 |
| 业务异常 · 会话不存在（历史） | `GET /api/v1/chat-threads/{uuid}/messages` | **404** | `{"code":"CHAT_THREAD_NOT_FOUND","message":"当前会话不存在 或者 不属于当前用户"}` |
| 业务异常 · 非法会话 ID | `GET /api/v1/chat-threads/not-a-uuid/messages` | **404** | 同上 |
| 业务异常 · 会话不存在（重命名） | `PATCH /api/v1/chat-threads/{uuid}` | **404** | 同上 |
| 业务异常 · 会话不存在（删除） | `DELETE /api/v1/chat-threads/{uuid}` | **404** | 同上 |
| 业务异常 · 业务异常进入流内对话入口 | `POST /api/v1/chat`（不存在的会话） | **404** | `{"code":"CHAT_THREAD_NOT_FOUND","message":"当前会话不存在 或者 不属于当前用户"}` |
| 业务异常 · 非法会话 ID 进入流内对话入口 | `POST /api/v1/chat`（`thread_id=not-a-uuid`） | **404** | 同上 |
| 业务异常 · 方案不存在 | `GET /api/v1/insurance-plans/{uuid}` | **404** | `{"code":"PLAN_NOT_FOUND","message":"保险方案不存在 或 不属于当前用户"}` |
| 参数校验失败（非法 `x-user-id`） | `GET /api/v1/chat-threads`（`x-user-id: abc`） | 422 | `{"code":"VALIDATION_ERROR","message":"请求参数不合法"}` |
| 参数校验失败（缺少必填头） | `GET /api/v1/chat-threads` | 422 | 同上 |
| HTTP 异常 · 不存在路径 | `GET /api/v1/no-such-endpoint` | 404 | `{"code":"HTTP_ERROR","message":"请求的接口不存在"}` |
| HTTP 异常 · 错误方法 | `POST /api/v1/products` | 405 | `{"code":"HTTP_ERROR","message":"请求方法不被允许"}` |
| 未预期异常 | 构造一个未归类的异常（见 `tests/test_error_response_shapes.py`） | 500 | `{"code":"INTERNAL_ERROR","message":"服务器内部错误，请稍后重试","trace_id":"<32位hex>"}` |
| 系统异常 · 模型服务不可用（意图识别阶段） | `POST /api/v1/chat`（8002 实例） | 200（SSE） | `event: error` → `{"code":"SYSTEM_ERROR","message":"服务暂时不可用，请稍后重试"}`，随后 `event: done` |
| 系统异常 · 数据库不可用 | 会话工厂换成"一执行就抛 `SQLAlchemyError`"的假实现（见 `tests/test_dependency_failure.py`） | **503** | `{"code":"SYSTEM_ERROR","message":"服务暂时不可用，请稍后重试"}` |
| 流内业务异常 | `BusinessException` 在流中抛出 | 200（SSE） | `event: error` → `{"code":"<业务码>","message":"<该业务异常自己的消息>"}` |
| 正常流式对话 | `POST /api/v1/chat`（8001 实例） | 200（SSE） | 一串 `event: message` → `event: done`（含 RAG 条款检索结果，未回归） |

所有响应体均**不含**异常堆栈、英文校验详情或第三方原始报错。

**向量库不可用**：本仓库里 Milvus 只在两处被调用 —— 检索召回（`rag/retriever.py`，
被 `asyncio.gather(return_exceptions=True)` 的**单路降级**包住）与离线入库
（`rag/pipeline.py`，不在请求路径上）。因此向量库故障**不会**变成错误响应，
而是被既有的降级契约吸收 —— 这正是本次变更"不在本次范围"里明确保留的行为。
一旦它出现在别的路径上，`MilvusException` 已在 `INFRASTRUCTURE_ERRORS` 清单内，
会按系统异常收敛为 503 / `SYSTEM_ERROR`。

### 8.2 同一依赖故障在不同入口的表现一致性

| 入口 | 构造方式 | 结果 |
|---|---|---|
| 接口路径 | 假会话工厂 → `GET /products` | 503 + `SYSTEM_ERROR` |
| Agent 工具路径 | 假会话工厂 → `query_candidate_products` | `SystemException`（`code=SYSTEM_ERROR`，`status_code=503`，真实原因在 `cause`） |

两条路径的错误码与状态码**完全一致**（`tests/test_dependency_failure.py` 断言
`rest["code"] == tool.code == "SYSTEM_ERROR"`），监控可聚合到同一个码。
注意：SSE 的响应头一旦发出就无法再表达 HTTP 状态码，所以工具路径上的依赖故障
以"流内 `SYSTEM_ERROR` 错误事件 + 服务端日志 `error_kind=dependency_failure`"呈现，
而不是 503 —— 这是 SSE 协议本身的限制，不是归类不一致。

### 8.3 原有功能未回归

- 产品列表：200，12 个产品，字段完整；
- 会话增删改查：全部正常；
- SSE 流式对话：正常返回 `event: message` 序列 + `event: done`，且**带上了 RAG 条款检索结果**
  （等待期 180 日等），说明检索链路没被 2.1 的清单扩展破坏；
- 健康检查：200 `{"status":"ok"}`；
- RAG 三处有意降级：`tests/test_rag_retriever.py::test_single_path_failure_does_not_break_retrieval`、
  `tests/test_rag_retriever.py::test_rerank_unavailable_degrades_to_rrf_order`、
  `tests/test_rag_rewriter.py::test_connection_failure_degrades` 等用例全部通过。

### 8.4 测试双跑

- `.venv/bin/python -m pytest tests/ -q` → **363 passed**
- `.venv/bin/python -m tests.run_tests_stdlib` → **363 passed, 0 failed**

### 8.5 openspec 校验

`openspec validate unify-exception-flow --strict` → `Change 'unify-exception-flow' is valid`

### 前端实测（Playwright + vite dev server，代理到 8002）

| 场景 | 页面表现 |
|---|---|
| 流内系统异常（模型服务不可用） | 顶部红色错误提示条「服务暂时不可用，请稍后重试」；**助手聊天气泡数量为 0**（错误没有被渲染成助手回复） |
| 会话不存在（`CHAT_THREAD_NOT_FOUND`） | 错误提示条「当前会话不存在 或者 不属于当前用户，请新建咨询后重试」+ 提示条内的「新建咨询」按钮；助手气泡数量为 0 |
| 正常对话 | 助手气泡正常渲染，`event: done` 收尾 |

截图：`/tmp/ui-error2.png`（流内故障）、`/tmp/ui-notfound.png`（会话不存在）。

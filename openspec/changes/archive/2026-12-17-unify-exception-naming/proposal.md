# Proposal

## Why

后端的异常体系里，"error" 这个词被当成了三种不同东西的统称，导致**见名不知义**：

| 现状 | 它到底是什么 | 问题 |
| --- | --- | --- |
| `app/infra/errors.py` | 一份"哪些第三方异常算依赖故障"的**类型清单**（`INFRASTRUCTURE_ERRORS`），里面一个异常类都没定义 | 文件名叫 `errors`，读者以为里面有异常类；实际它只是"清单"。更糟的是它与 `app/core/exceptions.py`（真正定义 `BusinessException` / `SystemException` 的地方）、`app/modules/*/exceptions.py` 并列出现，**三处都叫"异常相关文件"，却分属三种语义** |
| `app/common/error_responses.py` | 机器可读的**错误码** + 响应体**字段形状** + 三条**对客文案** + 两个纯函数 | 三重身份混在一个文件里，而名字只承诺了其中最不占的那一重（"响应"）—— 它里面**一个响应对象都没有**，`build_error_body` 返回的是 `dict`。更要命的是它与 `app/core/messages.py`（自称"对客文案的唯一事实来源"）**在文案上重叠**：`HTTP_STATUS_MESSAGES` / `HTTP_ERROR_FALLBACK_MESSAGE` / `VALIDATION_ERROR_MESSAGE` 三条文案住在 `common/`，而 `INTERNAL_ERROR_MESSAGE` 被**定义在 core、又在 common 再导出一次** —— 同一句话有两条导入路径，`core/messages.py` 的"唯一事实来源"因此是假的 |
| `app/common/exception_handlers.py` | FastAPI 全局**异常处理器**的注册 | 名字准确 |
| `RerankUnavailableError` / `GoldenSetError` / `EmbeddingConfigError` | 三个**自定义异常类**，后缀却是 `Error` | 与项目内已有的 `BusinessException` / `SystemException` / `ChatThreadNotFoundException` / `InsurancePlanNotFoundException` **后缀不一致**。上一轮 `rename-application-error` 变更已把基类统一到 `Exception` 后缀，这三个是漏网的 |

同时，异常类的**归属**也不清晰：

- `EmbeddingConfigError` 定义在 `app/core/embedding.py` —— 一个"配置校验"模块里夹着一个异常类；
- `RerankUnavailableError` 定义在 `app/rag/reranker.py` —— 一个 HTTP 客户端模块里夹着一个异常类；
- `GoldenSetError` 定义在 `app/rag/eval/golden_set.py` —— 一个"评测集加载"模块里夹着一个异常类。

而项目**已经确立了**一条约定（`app/modules/insurance_plan/exceptions.py` 与 `app/modules/chat_thread/exceptions.py` 都是独立文件）：**模块自己的异常类放在该模块的 `exceptions.py` 里**。这三个类违反了它，于是"异常在哪定义"只能靠 grep 全仓才知道。

本次变更把"异常"这件事的命名与归属统一成一条可查的规则：**文件名一律 `exceptions.py`，类名一律 `...Exception` 后缀，模块自己的异常归自己的 `exceptions.py`**；同时把"错误码 / 对客文案 / 响应体形状"三样东西各归其位，让 `core/messages.py` 的"唯一事实来源"这句话**变成真的**。这不改任何对外行为。

## What Changes

### 后端：文件重命名（对外无影响，纯内部）

- `app/infra/errors.py` → **`app/infra/exceptions.py`**。它仍是"依赖故障异常清单"，但文件名如实表达"这里讲的是异常"，与 `app/core/exceptions.py`、`app/modules/*/exceptions.py` 归为同一族。
- `app/common/error_responses.py` → **`app/common/error_contract.py`**。改名理由：文件里**没有任何响应对象**（`build_error_body` 返回 `dict`），它装的是"对外错误契约"——错误码取值、响应体字段集合、以及状态码到文案的映射规则。仓库里这个词已经在用（README 标题就是「错误响应契约」、`main.py` 的索引表写着"对外错误契约"），文件名跟上这个叫法，读者不用读 docstring 才知道它是什么。

### 后端：三类东西各归其位

按**"给谁看"**切分，一条内容只允许有一个家：

| 内容 | 归谁 | 为什么 |
| --- | --- | --- |
| 机器可读的错误码（`HTTP_ERROR` / `VALIDATION_ERROR` / `INTERNAL_ERROR`） | `common/error_contract.py` | 对外契约的一部分，前端按它分支 |
| 对客文案（人读的那句话） | `core/messages.py` | 唯一事实来源，core 层放得下所有层都能引用 |
| 响应体字段集合（`{"code","message"}` + 可选 `trace_id`） | `common/error_contract.py` | 对外契约的一部分 |
| 状态码 → 文案的映射规则 | `common/error_contract.py` | 规则（纯函数），不是文案本身 |

具体动作：

- `HTTP_STATUS_MESSAGES`、`HTTP_ERROR_FALLBACK_MESSAGE`、`VALIDATION_ERROR_MESSAGE` 三条**文案**从 `common/error_responses.py` **移到 `core/messages.py`**。`core/messages.py` 原本就自称"对客文案的唯一事实来源"，这三条的缺席让它成为一句空话；移过去之后这句话才成立。
- 删除 `common/error_responses.py` 里对 `INTERNAL_ERROR_MESSAGE` 的**再导出**（它本来就在 `core/messages.py` 定义）。`exception_handlers.py` 改为直接从 `app.core.messages` 导入。消除"同一常量两条导入路径"。
- `app/common/error_contract.py` 的 docstring 写明它与 `exception_handlers.py`（运行时注册）、`core/messages.py`（文案来源）三者的分工边界；`app/main.py` 的"想改什么去哪个文件"表格同步更新为四行。

### 后端：常量与类名重命名

- `INFRASTRUCTURE_ERRORS` → **`INFRASTRUCTURE_EXCEPTIONS`**。清单里的元素全是异常类型（`SQLAlchemyError`、`MilvusException`…），用 `EXCEPTIONS` 才与实际内容一致；`ERRORS` 会让人以为装的是错误对象。
- `RerankUnavailableError` → **`RerankUnavailableException`**、`GoldenSetError` → **`GoldenSetException`**、`EmbeddingConfigError` → **`EmbeddingConfigException`**：统一 `...Exception` 后缀，与项目内已有四个异常类一致，也与 Java 的 `BizException` / `SysException` 命名习惯一致（异常类一律 `Exception` 结尾是 Java 社区的强约定，`Error` 在 Java 里是 JVM 级致命错误的语义，`OutOfMemoryError` / `StackOverflowError` —— 用在可捕获的业务异常上是误导）。

### 后端：异常类归位到模块的 `exceptions.py`

- `RerankUnavailableException` 从 `app/rag/reranker.py` 移到新文件 **`app/rag/exceptions.py`**。
- `GoldenSetException` 从 `app/rag/eval/golden_set.py` 移到新文件 **`app/rag/eval/exceptions.py`**。
- `EmbeddingConfigException` 从 `app/core/embedding.py` 移到 **`app/core/exceptions.py`**（它本就属于 core 层，与 `BusinessException` / `SystemException` 同居）。

### 保持不变的部分（明确记录，避免以后重复讨论）

- **对外契约零变化**：HTTP 状态码、错误码字符串（`SYSTEM_ERROR` / `INTERNAL_ERROR` / `HTTP_ERROR` / `VALIDATION_ERROR` / 业务码）、响应体结构（`{"code", "message"}` 与可选 `trace_id`）、SSE `event: error` 载荷，全部逐字不变。前端**无需任何改动**。
- `INFRASTRUCTURE_EXCEPTIONS` 清单的**成员与顺序不变**，仍然刻意不含 `Exception` 本身、也不含 `RerankUnavailableException`（RAG 有意降级信号）。
- `EmbeddingConfigException` 仍然继承 `ValueError`（启动期配置错误，不是对外 5xx）——只改名字，不改基类语义。
- **文案的值逐字不变**：`HTTP_STATUS_MESSAGES` 的四项、`HTTP_ERROR_FALLBACK_MESSAGE`、`VALIDATION_ERROR_MESSAGE` 只是**搬家**，一个字都不改。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `error-handling`: 新增一条需求，把"异常类命名后缀"与"异常类归属哪个文件"钉进规格 —— 这是本次变更真正要长期生效的部分，否则下一次加异常又会飘。

## Impact

- 代码（后端）：
  - `agent-service/app/infra/errors.py` → `agent-service/app/infra/exceptions.py`（文件重命名 + `INFRASTRUCTURE_ERRORS` → `INFRASTRUCTURE_EXCEPTIONS`）。
  - `agent-service/app/core/exceptions.py` —— 新增 `EmbeddingConfigException`（从 `core/embedding.py` 移入）。
  - `agent-service/app/core/embedding.py` —— 移除 `EmbeddingConfigError` 定义，改为从 `app/core/exceptions.py` 导入。
  - `agent-service/app/rag/exceptions.py`（新增）—— `RerankUnavailableException`。
  - `agent-service/app/rag/reranker.py` —— 移除异常类定义，改为导入。
  - `agent-service/app/rag/eval/exceptions.py`（新增）—— `GoldenSetException`。
  - `agent-service/app/rag/eval/golden_set.py` —— 移除异常类定义，改为导入。
  - `agent-service/app/rag/retriever.py`、`agent-service/app/rag/__init__.py` —— 更新导入路径与类名。
  - `agent-service/app/infra/database.py`、`agent-service/app/agents/tools.py`、`agent-service/app/modules/chat_thread/service.py` —— 更新 `INFRASTRUCTURE_ERRORS` 的导入与使用。
  - `agent-service/app/common/error_responses.py` → **`agent-service/app/common/error_contract.py`**（重命名 + 三条文案移出 + 删除 `INTERNAL_ERROR_MESSAGE` 再导出）。
  - `agent-service/app/core/messages.py` —— 接收 `HTTP_STATUS_MESSAGES` / `HTTP_ERROR_FALLBACK_MESSAGE` / `VALIDATION_ERROR_MESSAGE` 三条文案。
  - `agent-service/app/common/exception_handlers.py` —— `INTERNAL_ERROR_MESSAGE` 改为直接从 `app.core.messages` 导入；docstring 补分工边界。
  - `agent-service/app/main.py` —— "想改什么去哪个文件"表格扩为四行（异常类 / 对客文案 / 对外错误契约 / 异常处理器）。
- 测试：`agent-service/tests/test_dependency_failure.py`、`test_rag_reranker.py`、`test_rag_retriever.py`、`test_rag_eval_golden_set.py`、`test_embedding_config.py` —— 同步新类名与新导入路径；`test_error_responses.py`、`test_error_response_shapes.py` —— 更新对 `error_contract` 的导入路径。
- API：**无任何变化**（对内重命名 + 内部搬家，前端零改动）。
- 依赖与配置：无新增/移除依赖，无配置项变更。
- 文档：`README.md` 的错误响应契约章节需同步引用路径（若提及）。

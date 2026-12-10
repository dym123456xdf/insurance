# Tasks

## 1. 后端：infra 清单文件与常量重命名

- [x] 1.1 把 `agent-service/app/infra/errors.py` 重命名为 `agent-service/app/infra/exceptions.py`（`git mv`），并把常量 `INFRASTRUCTURE_ERRORS` 重命名为 `INFRASTRUCTURE_EXCEPTIONS`；同步更新该文件 docstring 中所有 `infra/errors.py` 的自指、以及 `app/infra/llm.py:14` 处引用 `infra/errors.py` 的那句注释。**清单的成员、顺序与"刻意不含 `Exception` / `RerankUnavailableError`"的说明逐字保留。** 验证：读文件确认常量名已改、成员未变、docstring 里不再出现 `infra/errors.py`。
- [x] 1.2 更新 `INFRASTRUCTURE_EXCEPTIONS` 的全部导入点与使用点：`app/infra/database.py`（import + `except` + docstring 里的 `app.infra.errors` 字样）、`app/agents/tools.py`（import + 两处 `except`）、`app/modules/chat_thread/service.py`（import + 一处 `except`）。验证：`grep -rn "INFRASTRUCTURE_ERRORS\|infra.errors\|infra/errors" agent-service/app/` 零命中。

## 2. 后端：异常类后缀统一为 Exception

- [x] 2.1 把 `app/rag/reranker.py` 中的 `RerankUnavailableError` 重命名为 `RerankUnavailableException`，更新 `app/rag/reranker.py` 内 4 处 `raise`、模块 docstring 里的类名引用。类定义的**删除**在 3.2 完成（与归位一并做，避免出现"改名后又在原地留一份"的中间态）。验证：读文件确认类名已改、4 处 raise 全部同步。
- [x] 2.2 把 `app/rag/eval/golden_set.py` 中的 `GoldenSetError` 重命名为 `GoldenSetException`，同步该文件内全部 `raise`（9 处）与 `__all__` 条目、docstring 里的类名引用。验证：`grep -c "GoldenSetException" app/rag/eval/golden_set.py` 与 `grep -c "GoldenSetError" ` 结果符合预期（后者为 0）。
- [x] 2.3 把 `app/core/embedding.py` 中的 `EmbeddingConfigError` 重命名为 `EmbeddingConfigException`，**基类仍为 `ValueError`**（docstring 里"用 ValueError 而不是 BusinessException / SystemException"的说明逐字保留，只把类名代换掉）。验证：读文件确认类名已改、基类未变。
- [x] 2.4 确认全仓不再有以 `Error` 结尾的自定义异常类：`app/core/exceptions.py` 的 `BusinessException` / `SystemException`、`app/modules/insurance_plan/exceptions.py` 的 `InsurancePlanNotFoundException`、`app/modules/chat_thread/exceptions.py` 的 `ChatThreadNotFoundException` 均已符合约定，无需改动。验证：`grep -rn "^class .*Error" agent-service/app/` 零命中。

## 3. 后端：异常类归位到各层的 exceptions.py

- [x] 3.1 新增 `agent-service/app/rag/exceptions.py`，把 `RerankUnavailableException`（含其 docstring）移入。**该文件 MUST NOT import `app.rag` 的任何其它名字**（`app/rag/__init__.py` 是 PEP 562 懒加载装配层，导入它会创建 Milvus 客户端）；在 docstring 里写明这条约束。验证：读文件确认无 `app.rag` 导入；`python -c "import app.rag.exceptions"` 不创建 Milvus 客户端。
- [x] 3.2 更新 `app/rag/reranker.py`：删除本地异常类定义，改为 `from app.rag.exceptions import RerankUnavailableException`；确认 4 处 `raise` 指向新导入的类。
- [x] 3.3 更新 `app/rag/retriever.py` 的导入（`from app.rag.reranker import LlamaCppReranker, Reranker, RerankUnavailableError` → 从 `app.rag.exceptions` 导入异常类）与 `except RerankUnavailableError as exc:` 分支。
- [x] 3.4 新增 `agent-service/app/rag/eval/exceptions.py`，把 `GoldenSetException`（含其 docstring）移入。**该文件 MUST 只含纯异常类定义**，满足 `app/rag/eval/__init__.py` 的"本包只 import 标准库"约束。验证：读文件确认无第三方库导入。
- [x] 3.5 更新 `app/rag/eval/golden_set.py`：删除本地异常类定义与 `__all__` 里的 `GoldenSetError` 条目，改为从 `app.rag.eval.exceptions` 导入 `GoldenSetException`；确认 9 处 `raise` 全部同步。
- [x] 3.6 把 `EmbeddingConfigException` 移入 `agent-service/app/core/exceptions.py`，更新 `app/core/embedding.py` 的导入（`from app.core.exceptions import EmbeddingConfigException`）与 `app/rag/__init__.py:28` 的导入块。验证：读 `app/core/exceptions.py` 确认三个类同处一文件；`app/core/embedding.py` 不再定义异常类。

## 4. 后端：对外错误契约模块改名与文案归位

- [x] 4.1 把 `agent-service/app/common/error_responses.py` 重命名为 `agent-service/app/common/error_contract.py`（`git mv`）。验证：`ls agent-service/app/common/` 中存在 `error_contract.py` 且不存在 `error_responses.py`。
- [x] 4.2 把三条**对客文案**从 `app/common/error_contract.py` 移到 `app/core/messages.py`：`HTTP_STATUS_MESSAGES`（映射表，四项逐字保留）、`HTTP_ERROR_FALLBACK_MESSAGE`、`VALIDATION_ERROR_MESSAGE`。**字符串值逐字不改**，只搬家。在 `core/messages.py` 里为每条补一句"这条文案什么时候用"的注释。验证：读两文件确认文案都在 `core/messages.py`，且 `grep` 五个文案串（"未登录或登录已过期" / "没有访问权限" / "请求的接口不存在" / "请求方法不被允许" / "请求失败，请稍后重试" / "请求参数不合法"）全仓只命中 `core/messages.py`。
- [x] 4.3 删除 `app/common/error_contract.py` 里对 `INTERNAL_ERROR_MESSAGE` 的再导出（`from app.core.messages import INTERNAL_ERROR_MESSAGE` 及其 `__all__` 条目与注释）。验证：`grep -n "INTERNAL_ERROR_MESSAGE" app/common/error_contract.py` 零命中。
- [x] 4.4 更新 `app/common/exception_handlers.py`：`INTERNAL_ERROR_MESSAGE` 改为直接从 `app.core.messages` 导入；`HTTP_ERROR_CODE` / `VALIDATION_ERROR_CODE` / `INTERNAL_ERROR_CODE` / `VALIDATION_ERROR_MESSAGE` 按新归属分别从 `app.common.error_contract` 与 `app.core.messages` 导入。验证：读该文件的 import 块，确认每个名字只有一个来源。
- [x] 4.5 更新 `app/modules/chat/service.py`：`INTERNAL_ERROR_CODE` 的导入路径改为 `app.common.error_contract`。验证：读该文件确认导入正确。
- [x] 4.6 更新 `app/common/error_contract.py` 的模块 docstring：写明它装的是**对外错误契约**（错误码 + 响应体字段集合 + 翻译规则），不装对客文案（文案在 `app/core/messages.py`），也不做运行时注册（那是 `app.common.exception_handlers`）。验证：读 docstring 确认三者分工表述到位。

## 5. 后端：文档与索引表同步

- [x] 5.1 在 `agent-service/app/common/exception_handlers.py` 的模块 docstring 里补上分工说明（它负责把异常接到错误契约上，契约本身在 `app.common.error_contract`、文案在 `app.core.messages`）。
- [x] 5.2 更新 `agent-service/app/main.py` 顶部"想改什么 / 去哪个文件"表格为四行：异常类（`app/core/exceptions.py`、`app/infra/exceptions.py`）、对客文案（`app/core/messages.py`）、对外错误契约（`app/common/error_contract.py`）、全局异常处理器（`app/common/exception_handlers.py`）。
- [x] 5.3 更新 `agent-service/app/core/messages.py` 的模块 docstring：把"分散在五处"改为"分散在两处"（`core/messages.py` 与各模块的具名异常类），并写明本模块装的是**全部**对客文案（含 HTTP 状态码文案表与兜底文案）。
- [x] 5.4 复核 `README.md` 的「错误响应契约」章节：确认其中提到的文件路径在本次重命名后仍然正确，并确认"对客文案的唯一事实来源是 `app/core/messages.py`"这句话**现在是真的**（三条文案已归位）。无需改动则明确记下"已复核，无改动"。

## 6. 测试同步与回归

- [x] 6.1 更新 `agent-service/tests/test_dependency_failure.py`：导入路径 `app.infra.errors` → `app.infra.exceptions`，常量名 `INFRASTRUCTURE_ERRORS` → `INFRASTRUCTURE_EXCEPTIONS`（含 5 处引用与断言），`RerankUnavailableError` → `RerankUnavailableException`。确认"刻意不含 `Exception` 本身"与"刻意不含 `RerankUnavailableException`"两条断言仍然成立。
- [x] 6.2 更新 `agent-service/tests/test_rag_reranker.py`、`tests/test_rag_retriever.py`、`tests/test_rag_eval_golden_set.py`、`tests/test_embedding_config.py` 中的异常类名与导入路径。
- [x] 6.3 更新 `agent-service/tests/test_error_responses.py`、`tests/test_error_response_shapes.py`：导入路径 `app.common.error_responses` → `app.common.error_contract`；从 `app.common.error_contract` 导入的**文案常量**改为从 `app.core.messages` 导入。
- [x] 6.4 执行后端全量测试双跑：`.venv/bin/python -m pytest tests/ -q` 与 `.venv/bin/python -m tests.run_tests_stdlib`。验证：两套运行器均报 0 failed，且用例数与重命名前一致。
- [x] 6.5 执行导入检查：`.venv/bin/python -c "from app.main import app; from app.infra.exceptions import INFRASTRUCTURE_EXCEPTIONS; from app.core.exceptions import BusinessException, SystemException, EmbeddingConfigException; from app.rag.exceptions import RerankUnavailableException; from app.rag.eval.exceptions import GoldenSetException; from app.core.messages import INTERNAL_ERROR_MESSAGE, HTTP_STATUS_MESSAGES, HTTP_ERROR_FALLBACK_MESSAGE, VALIDATION_ERROR_MESSAGE; from app.common.error_contract import HTTP_ERROR_CODE, INTERNAL_ERROR_CODE, build_error_body; print(len(INFRASTRUCTURE_EXCEPTIONS))"`。期望输出清单长度（与重命名前一致）且无异常。
- [x] 6.6 回归确认对外契约未变：构造一条业务异常（访问不存在的会话）与一条系统异常，确认响应体仍为 `{"code": "CHAT_THREAD_NOT_FOUND", "message": "..."}` / `{"code": "SYSTEM_ERROR", "message": "服务暂时不可用，请稍后重试"}`，状态码分别为 404 / 503。**并逐条比对文案**：404 仍是"请求的接口不存在"、405 仍是"请求方法不被允许"、422 仍是"请求参数不合法"、未命中映射仍是"请求失败，请稍后重试"。
- [x] 6.7 确认前端无需改动：`git diff --stat frontend/` 为空。

## 7. 规格与归档

- [x] 7.1 执行 `openspec validate unify-exception-naming --strict`，确认 spec 增量与产物全部合规。
- [x] 7.2 复核 `openspec/changes/unify-exception-naming/specs/error-handling/spec.md` 的 Requirement 与实现一致：文件名为 `exceptions.py`、类名以 `Exception` 结尾、模块异常归本模块 `exceptions.py`、清单元素全是异常类型、清单刻意排除项保持排除、**对客文案集中在唯一来源且错误契约模块不含文案**。

## 验证记录（2026-12-10）

回归环境：Docker（postgres + milvus + minio + etcd + attu）、本机 Ollama（bge-m3），
后端实例 **8010**（第一轮：异常类改名与归位）与 **8012**（第二轮：契约模块改名与文案归位），
两者都是最终代码形态。

### 6.4 测试双跑

- `.venv/bin/python -m pytest tests/ -q` → **364 passed**
- `.venv/bin/python -m tests.run_tests_stdlib` → **364 passed, 0 failed**

用例数与重命名前完全一致（`git stash` 后在 HEAD 上跑同样得到 364 passed）。

### 6.5 导入检查

```
清单长度: 7
EmbeddingConfigException 基类: (EmbeddingConfigException, ValueError, Exception)
routes: 9
```

第二轮（契约改名 + 文案归位）后再次执行：

```
清单长度: 7
HTTP_STATUS_MESSAGES: {401: '未登录或登录已过期', 403: '没有访问权限', 404: '请求的接口不存在', 405: '请求方法不被允许'}
routes: 9
```

文案映射表的四项值与搬家前逐字一致。

`app.rag.exceptions` 与 `app.rag.eval.exceptions` 单独导入后 `sys.modules` 中
**无任何 milvus 相关模块** —— 满足 `app/rag/__init__.py` 与 `app/rag/eval/__init__.py`
的「导入不得连 Milvus」约束。

### 6.6 对外契约回归（实例 8012 实际请求）

| 场景 | 请求 | 实际状态码 | 实际响应体 |
|---|---|---|---|
| 业务异常 · 会话不存在（历史查询） | `GET /api/v1/chat-threads/<随机 UUID>/messages` | **404** | `{"code":"CHAT_THREAD_NOT_FOUND","message":"当前会话不存在 或者 不属于当前用户"}` |
| 业务异常 · 非法会话 ID | 同上，`thread_id=not-a-uuid` | **404** | 同上 |
| 业务异常 · 删除不存在的会话 | `DELETE /api/v1/chat-threads/<随机 UUID>` | **404** | 同上 |
| 业务异常 · 重命名不存在的会话 | `PATCH /api/v1/chat-threads/<随机 UUID>` | **404** | 同上 |
| 业务异常 · 进入流式对话入口 | `POST /api/v1/chat`（不存在的会话） | **404** | 同上（响应头发出前拦截） |
| 参数校验失败 | `GET /api/v1/chat-threads`（`x-user-id: abc`） | **422** | `{"code":"VALIDATION_ERROR","message":"请求参数不合法"}` |
| HTTP 异常 · 不存在的路径 | `GET /api/v1/no-such-endpoint` | **404** | `{"code":"HTTP_ERROR","message":"请求的接口不存在"}` |
| HTTP 异常 · 错误方法 | `POST /api/v1/products` | **405** | `{"code":"HTTP_ERROR","message":"请求方法不被允许"}` |
| 系统异常 · 数据库不可用 | `DB_PORT=5999` 起实例 | 启动失败（探活即失败，设计如此） | — |
| 系统异常 · 运行期数据库故障 | `tests/test_dependency_failure.py` 假会话工厂 | **503** | `{"code":"SYSTEM_ERROR","message":"服务暂时不可用，请稍后重试"}` |
| 正常流式对话 | `POST /api/v1/chat` | **200**（SSE） | `event: message` → `event: done` |
| 正常接口 | `GET /api/v1/products` | **200** | 12 个产品 |

### 6.7 前端零改动

`git diff --stat frontend/` 为空 —— 对外契约未变，前端无需任何修改。

### 7.1 openspec 校验

`openspec validate unify-exception-naming --strict` → `Change 'unify-exception-naming' is valid`

### 5.4 README 复核

`README.md` 的「错误响应契约」章节只引用 `app/core/messages.py`，从未提及
`error_responses.py` —— 无需改动，已复核。

更重要的是：README 里那句"**对客文案的唯一事实来源是
`agent-service/app/core/messages.py`**"，在本次之前**是假的**（有三条文案住在
`common/error_responses.py`），本次把三条文案归位之后，这句话**才变成真的**。

### 4.2 文案唯一性验证

六条对客文案串全仓扫描，**每条只在 `app/core/messages.py` 出现一次**
（测试文件里的是断言字面量，不是定义）：

| 文案 | 定义位置 |
|---|---|
| "未登录或登录已过期" | `app/core/messages.py:57` |
| "没有访问权限" | `app/core/messages.py:58` |
| "请求的接口不存在" | `app/core/messages.py:59` |
| "请求方法不被允许" | `app/core/messages.py:60` |
| "请求失败，请稍后重试" | `app/core/messages.py:65` |
| "请求参数不合法" | `app/core/messages.py:69` |

### 6.6 对外契约回归（第二轮，实例 8012 实际请求）

搬家后逐条比对文案与状态码，与第一轮**完全一致**：

| 场景 | 请求 | 实际状态码 | 实际响应体 |
|---|---|---|---|
| HTTP 异常 · 不存在的路径 | `GET /api/v1/no-such-endpoint` | **404** | `{"code":"HTTP_ERROR","message":"请求的接口不存在"}` |
| HTTP 异常 · 错误方法 | `POST /api/v1/products` | **405** | `{"code":"HTTP_ERROR","message":"请求方法不被允许"}` |
| 参数校验失败 | `GET /api/v1/chat-threads`（`x-user-id: abc`） | **422** | `{"code":"VALIDATION_ERROR","message":"请求参数不合法"}` |
| 业务异常 · 会话不存在 | `GET /api/v1/chat-threads/<随机 UUID>/messages` | **404** | `{"code":"CHAT_THREAD_NOT_FOUND","message":"当前会话不存在 或者 不属于当前用户"}` |
| 业务异常 · 进入流式对话入口 | `POST /api/v1/chat`（不存在的会话） | **404** | 同上（响应头发出前拦截） |
| 正常流式对话 | `POST /api/v1/chat` | **200**（SSE） | `event: message` → `event: done` |
| 正常接口 | `GET /api/v1/products` | **200** | 12 个产品 |

未命中状态码映射时的兜底文案（"请求失败，请稍后重试"）由
`tests/test_error_responses.py` 的 `test_unmapped_status_code_uses_fallback` 覆盖，
搬家后仍通过。

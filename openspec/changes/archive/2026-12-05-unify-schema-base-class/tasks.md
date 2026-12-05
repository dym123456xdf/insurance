# Tasks

## 1. 约定固化与改前基线快照

- [x] 1.1 在 `agent-service/app/common/schemas.py` 的 `BaseSchema` docstring 中写明项目约定：**所有业务 Schema（`app/modules/` 与 `app/agents/` 下的 Pydantic 模型）MUST 继承 `BaseSchema`，MUST NOT 直接继承 `pydantic.BaseModel`**；并说明 `from_attributes=True` 的用途（允许用 ORM 对象构造 Schema，对应 Java 的 `BeanUtils.copyProperties`）。仅改注释，**不改 `BaseSchema` 的任何行为**（`model_config` 内容与继承关系保持原样）。同时在同文件 `PageResult` 的 docstring 中注明「`PageResult` 本次未改为继承 `BaseSchema`（`from_attributes` 会外溢到所有分页响应），待单独评估」——避免后人误判为漏改。验证：`git diff agent-service/app/common/schemas.py` 中除 docstring 外无任何逻辑改动（`model_config` 行与 `BaseModel` 继承行逐字未变）。

- [x] 1.2 **在改动代码之前**生成「改前基线快照」并落盘到 `agent-service/tests/fixtures/schema_baseline.json`，内容为两个契约快照：① `ChatRequest.model_json_schema()`；② `convert_to_openai_function(RouteResult)`（这才是真正下发给模型的 function calling 入参定义）。执行：
  ```bash
  cd agent-service && mkdir -p tests/fixtures && .venv/bin/python -c "
  import json, pathlib
  from app.modules.chat.schema import ChatRequest
  from app.agents.schemas import RouteResult
  from langchain_core.utils.function_calling import convert_to_openai_function
  baseline = {
      'chat_request_json_schema': ChatRequest.model_json_schema(),
      'route_result_openai_function': convert_to_openai_function(RouteResult),
  }
  pathlib.Path('tests/fixtures/schema_baseline.json').write_text(
      json.dumps(baseline, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
  print('baseline written')
  "
  ```
  验证：① `tests/fixtures/schema_baseline.json` 存在且含 `chat_request_json_schema`、`route_result_openai_function` 两个 key；② 该脚本可正常导入 `app.modules.chat.schema` 与 `app.agents.schemas`（二者均为轻量导入，不得触发 Milvus / 模型客户端初始化——脚本执行后 `app.rag` 不在 `sys.modules` 中）。

## 2. chat 模块的 Schema 基类统一

- [x] 2.1 在 `agent-service/app/modules/chat/schema.py` 中，把 `ChatRequest` 的基类由 `pydantic.BaseModel` 改为 `app.common.schemas.BaseSchema`：`from pydantic import Field, BaseModel` → `from pydantic import Field`，新增 `from app.common.schemas import BaseSchema`，类声明改为 `class ChatRequest(BaseSchema):`。**只改继承关系**：`thread_id: UUID`、`message: str = Field(min_length=1)`、docstring 一律逐字不动；文件名 `schema.py` 保持不变（不重命名为 `schemas.py`）。验证：`git diff agent-service/app/modules/chat/schema.py` 中除 import 与类声明外无其它改动行。

- [x] 2.2 在 `agent-service/app/modules/chat/router.py` 与 `agent-service/app/modules/chat/service.py` 中确认 `from .schema import ChatRequest` 的引用仍然有效（**不改这两个文件**），且 `ChatRequest` 的构造与字段访问行为不变。验证：`.venv/bin/python -c "from app.modules.chat.router import router; from app.modules.chat.service import ChatService; print('imports ok')"` 正常输出 `imports ok`，无 ImportError。

## 3. agents 模块的 Schema 基类统一

- [x] 3.1 在 `agent-service/app/agents/schemas.py` 中，把 `RouteResult` 的基类由 `pydantic.BaseModel` 改为 `app.common.schemas.BaseSchema`：`from pydantic import BaseModel, Field` → `from pydantic import Field`，新增 `from app.common.schemas import BaseSchema`，类声明改为 `class RouteResult(BaseSchema):`。**只改继承关系**：`intent: Intent = Field(description=...)`、`reason: str = Field(description=...)`、两处 `description` 文案、docstring 一律逐字不动；`Intent` 类型别名与 `InsuranceAgentState`（继承 LangGraph 的 `MessagesState`，非 Pydantic 模型）不动。验证：`git diff agent-service/app/agents/schemas.py` 中除 import 与类声明外无其它改动行。

- [x] 3.2 确认 `app/agents/intent_router.py` 中 `with_structured_output(RouteResult, method="function_calling")` 的调用**无需改动**（**不改这个文件**），且 `RouteResult` 仍可作为结构化输出 schema 正常构造。验证：`.venv/bin/python -c "
from app.agents.schemas import RouteResult
from langchain_core.utils.function_calling import convert_to_openai_function
import json
fn = convert_to_openai_function(RouteResult)
assert fn['parameters']['properties']['intent']['enum'] == ['chitchat','recommendation_plan','claim','human_handoff','fallback']
assert fn['parameters']['properties']['reason']['description'] == '判断该意图的理由'
print('function schema ok')
"` 正常输出 `function schema ok`。

## 4. 契约一致性回归测试

- [x] 4.1 新建 `agent-service/tests/test_schema_base.py`，包含四类断言：① **基类归属**——`ChatRequest.__mro__` 含 `BaseSchema` 且不含 `BaseModel` 直接继承（`ChatRequest.__bases__ == (BaseSchema,)`），`RouteResult.__bases__ == (BaseSchema,)`；② **schema 未变**——`ChatRequest.model_json_schema()` 与 `tests/fixtures/schema_baseline.json` 的 `chat_request_json_schema` **逐字段相等**（JSON 归一化后比较）；③ **function calling 未变**——`convert_to_openai_function(RouteResult)` 与基线的 `route_result_openai_function` **逐字段相等**；④ **无遗漏**——`app/modules/` 与 `app/agents/` 下不存在直接继承 `pydantic.BaseModel` 的类（用 AST 遍历各模块的 `py` 文件检查 `class` 语句的基类）。验证：`.venv/bin/python -m pytest tests/test_schema_base.py -v` 全部通过。
  - ⚠️ 备注：本环境 `.venv` 中**未安装 pytest**（`python -m pytest` 报 `No module named pytest`），需要在有网环境执行 `uv sync` 后再跑。若 pytest 仍不可用，用等价的标准库断言脚本逐条验证同一组断言（把 pytest 用例降级为 `assert` 即可，无需第三方依赖），并在测试文件中保留 pytest 写法。

- [x] 4.2 在 `agent-service/tests/test_schema_base.py` 中追加「既有模块不受影响」的回归断言：`ProductResponse`、`ChatThreadCreate`、`ChatThreadResponse`、`ChatMessageResponse`、`ChatHistoryResponse` 的基类均为 `BaseSchema`（防止本次改动误伤已合规的模块）。验证：同 4.1 的执行方式，断言全部通过。

## 5. 集成验证与静态兜底

- [x] 5.1 静态兜底：`app/modules/` 与 `app/agents/` 下 MUST NOT 再出现 `from pydantic import ... BaseModel`，也 MUST NOT 出现直接继承 `BaseModel` 的类声明。验证：`grep -rn "BaseModel" agent-service/app/modules agent-service/app/agents` 仅命中 `BaseSchema` 相关的匹配（`BaseSchema` 不含 `BaseModel` 子串，故应**零匹配**）；`grep -rn "BaseModel" agent-service/app/common/schemas.py` 命中 `BaseSchema` 的定义行与 `PageResult` 的基类行各一处——前者是合法定义，后者是**有意保留**，需在任务备注中说明。
  - ⚠️ 实测修正（任务 1.1 执行后）：`common/schemas.py` 实际命中 **4 行**——① `from pydantic import BaseModel, ConfigDict`（合法，`BaseSchema` 定义所需）；② `class BaseSchema(BaseModel)`（合法定义）；③ `BaseSchema` docstring 中的 `MUST NOT 直接继承 pydantic.BaseModel`（**约定文字本身**，非代码）；④ `class PageResult(BaseModel, Generic[T])`（**有意保留**，理由见 `PageResult` docstring）。原文写「命中两处」是撰写时未预见到 1.1 会把 `pydantic.BaseModel` 这个词写进 docstring，故以本条实测为准。真正要保证的是：`app/modules/` 与 `app/agents/` 下**零匹配**（已实测通过）。

- [x] 5.2 接口契约不变：拉起应用生成 OpenAPI 文档，确认 `POST /chat` 的 requestBody schema、`GET /products`（或产品列表接口）的响应 schema 均正常生成且字段未增减。验证：`.venv/bin/python -c "
from app.main import app
spec = app.openapi()
paths = list(spec['paths'])
assert '/chat' in paths or '/chat/stream' in paths, paths
print('openapi ok:', paths)
"` 正常输出且路径列表符合预期；该命令**不得**触发 Milvus / 模型客户端连接（执行后 `app.rag` 不在 `sys.modules` 中）。
  - ⚠️ 实测修正：实际路由带 `/api/v1` 前缀，路径为 `/api/v1/chat`、`/api/v1/chat-threads`、`/api/v1/products`、`/health`，**原文的 `'/chat'` 断言不成立**（已失败过一次）。以本条为准，断言应为 `assert '/api/v1/chat' in paths`。此外补充一条更强的契约断言：OpenAPI 中 `components.schemas.ChatRequest` 与改前基线 `chat_request_json_schema` **逐字段相等**（实测 `True`）；`ProductResponse` / `ChatThreadResponse` / `ChatHistoryResponse` 响应 schema 正常生成、字段未增减。实测 `app.rag` 与 `app.agents` 均**未**被 `import app.main` 触发加载。

- [x] 5.3 全量回归：运行已有测试，确认未破坏既有行为。验证：`.venv/bin/python -m pytest tests/ -v` 全部通过（`tests/test_error_responses.py` 为既有测试，必须保持通过）；pytest 不可用时按 4.1 的降级方式用标准库断言脚本跑同一组用例。
  - ⚠️ 实测：本环境 `uv sync` 仍因镜像站 403 无法安装 pytest（`aiostream>=0.7.1` 在 `pypi.tuna.tsinghua.edu.cn` 上 403）。已按 4.1 的降级约定，用标准库 runner 加载**同一份测试文件**并逐个执行其断言方法：**21 passed, 0 failed**（新增 `test_schema_base.py` 9 条 + 既有 `test_error_responses.py` 12 条）。测试文件本身不 `import pytest`、不使用任何 fixture，因此该结果与 pytest 运行等价。需在有网环境执行 `uv sync` 后再跑一次 `uv run pytest tests/ -v` 复核。

- [x] 5.4 分层未被破坏：`app/agents/` 依赖 `app/common/` 是合法的（`common` 只依赖 `core`），本次不得引入循环依赖。验证：`.venv/bin/python -c "
import sys
import app.agents.schemas
import app.common.schemas
print('common loaded:', 'app.common.schemas' in sys.modules)
print('no cycle ok')
"` 正常输出；且 `grep -rn "from app\." agent-service/app/common/` 的命中项中 MUST NOT 出现 `app.agents`。

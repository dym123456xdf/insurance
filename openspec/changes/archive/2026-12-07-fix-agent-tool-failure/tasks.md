# Tasks

> 环境提示：当前 `.venv` **未安装 pytest**（`python -m pytest` 报 `No module named pytest`，dev 依赖里的 `pytest` / `pytest-asyncio` 因镜像源 403 装不上）。因此每个测试任务都遵循同一约定：**先写成 pytest 用例，若 pytest 不可用则用等价的标准库断言脚本（`asyncio.run(...)` + `assert`）跑同一组断言**，两者断言内容必须一致。

## 1. 候选产品查询能力（仓储层 + 业务层）

- [x] 1.1 在 `agent-service/app/modules/product/repository.py` 新增 `find_candidates(categories: list[str], premium_min: Decimal | None = None, limit_per_category: int = 5) -> list[Product]`：用窗口函数 `row_number() OVER (PARTITION BY category ORDER BY min_premium ASC NULLS LAST, id ASC)` 计算名次，外层取 `rn <= limit_per_category`；过滤条件为 `status == "active"`、`category IN categories`、（给了 `premium_min` 时）`min_premium IS NOT NULL AND min_premium <= premium_min`；`categories` 为空列表时直接返回 `[]`，不查库；最终结果按 `min_premium ASC NULLS LAST, id ASC` 排序。验证：`.venv/bin/python -c "..."` 用 SQLAlchemy 的 postgresql 方言编译出该语句的 SQL 字符串，断言其中包含 `row_number()`, `PARTITION BY products.category`, `status = 'active'`, `min_premium <=` 与 `rn <=`（SQL 文本形态以实际编译结果为准，断言写成大小写不敏感的子串匹配）。

- [x] 1.2 在 `agent-service/app/modules/product/service.py` 新增 `list_candidates(categories, premium_min=None, limit_per_category=5) -> list[Product]`，作为纯编排方法调用 `self.repository.find_candidates(...)`，风格与既有 `list_products` 一致（业务层不写 SQL）。验证：单测中把 `service.repository` 替换为记录调用的假仓储，断言 `list_candidates(["medical"], Decimal("3000"), 3)` 恰好以 `(["medical"], Decimal("3000"), 3)` 调用一次 `find_candidates`，且返回值原样透传。

- [x] 1.3 新增 `agent-service/tests/test_product_candidates.py`：覆盖 ① 险种过滤与保费上限的 SQL 片段断言；② 空 `categories` 直接返回空且不查库；③ `premium_min` 为 None 时 SQL 中**不含**保费比较条件；④ 给定 `premium_min` 时 SQL 中**含** `min_premium IS NOT NULL`；⑤ 每险种截断条件 `rn <= limit_per_category` 存在且 `limit_per_category` 默认 5。验证：pytest 可用则 `python -m pytest tests/test_product_candidates.py -v` 通过；不可用则用标准库 runner 跑同一组断言，全部通过。

## 2. 工具返回契约收敛

- [x] 2.1 在 `agent-service/app/modules/product/schemas.py` 新增 `ProductCandidate(BaseSchema)`，字段与规格一致：`id: int`、`name: str`、`category: str`、`insurer: str`、`description: str | None`、`min_premium: Decimal | None`、`max_premium: Decimal | None`、`target_group: str | None`、`highlights: list[str] | None`；**不包含** `clause_name`、`image_url`、`status`、时间戳等内部字段；可空字段必须允许 `None`（不得复用 `ProductResponse`——它的 `image_url` / `description` / `highlights` 声明为必填非空，与 ORM 的可空定义不一致）。验证：`.venv/bin/python -c "from app.modules.product.schemas import ProductCandidate; print(sorted(ProductCandidate.model_fields))"` 输出的字段集合与上述清单完全一致。

- [x] 2.2 改造 `agent-service/app/agents/tools.py` 的 `query_candidate_products`：改为调用 `service.list_candidates(categories, premium_min, limit_per_category)`；返回值由 `jsonable_encoder(products)` 改为 `[ProductCandidate.model_validate(p).model_dump(mode="json") for p in products]`；同步重写 docstring，明确 `premium_min` 的语义是「**保费上限**：只返回最低年缴保费不大于该值的产品」、`categories` 为空表示不筛任何险种、`limit_per_category` 默认 5，并保留分类枚举说明。验证：单测断言——传入一个 `min_premium=Decimal("300.00")`、`image_url=None`、`highlights=None` 的假 ORM 对象，工具返回的字典中 `min_premium == "300.00"`（十进制字符串，无浮点误差）、`image_url` 键**不存在**、可空字段为 `None`；同时断言 `Decimal` 不以 float 形式出现。

- [x] 2.3 把 2.2 的断言固化进 `agent-service/tests/test_product_candidates.py`（工具返回契约一节），覆盖 ① 字段集合与规格一致（不多不少）；② Decimal → 十进制字符串；③ 可空字段为 None 时不抛异常；④ docstring 中包含「保费上限」表述。验证：同 1.3 的执行方式。

## 3. 工具执行失败兜底

- [x] 3.1 新增 `agent-service/app/agents/middleware.py`，实现 `tool_error_guard`：用 `from langchain.agents.middleware import wrap_tool_call` 装饰一个 async 函数，签名 `(request, handler)`；`try` 中 `return await handler(request)`；`except Exception` 中 `logger.exception(...)` 记录完整堆栈后，返回 `ToolMessage(content=<固定中文文案，如"工具暂时不可用，请稍后再试">, tool_call_id=request.tool_call["id"])`。文案 MUST NOT 拼接异常原文、异常类名或堆栈。验证：单测——用必然抛 `RuntimeError("db down")` 的假 handler 调用该中间件，断言返回的是 `ToolMessage`、`tool_call_id` 与 `request.tool_call["id"]` **完全一致**、`content` 中**不含** `db down` 与 `RuntimeError`。

- [x] 3.2 在 `agent-service/app/agents/insurance_advisor.py` 的 `create_agent(...)` 调用中传入 `middleware=[tool_error_guard]`，其余参数（model / tools / checkpointer / system_prompt）**逐字不变**。验证：`.venv/bin/python -c "..."` 断言构建出的 Agent 上存在 `tool_error_guard` 中间件（检查 `agent.middleware` 列表中存在名为 `tool_error_guard` 的项），且 `app.agents.insurance_advisor` 可正常导入、不触发 Milvus / 模型客户端连接（导入后 `app.rag` 不在 `sys.modules` 中）。

- [x] 3.3 断言"正常路径原样透传"：当 handler 正常返回 ToolMessage 时，中间件返回的**就是** handler 的返回值（同一对象），不做任何改写。验证：并入 3.1 的测试文件 `agent-service/tests/test_tool_error_guard.py`，pytest 可用则 `python -m pytest tests/test_tool_error_guard.py -v` 通过，否则用标准库 runner 跑同一组断言。

## 4. 对话历史自愈

- [x] 4.1 新增 `agent-service/app/agents/history.py`，实现**纯函数** `detect_orphan_messages(messages: list[BaseMessage]) -> tuple[list[str], list[AIMessage]]`：返回 `(待删除的消息 id 列表, 待原地改写的消息列表)`。判定规则：① 一条带 `tool_calls` 的 AIMessage，其后**紧邻**的工具结果消息集合必须覆盖它全部的 tool_call id，否则该 AIMessage 是孤儿——若它还有非空文本内容则进入"待改写"列表，否则其 id 进入"待删除"列表；② 一条 ToolMessage，若其 `tool_call_id` 在其之前的历史中找不到对应的 tool_call，则其 id 进入"待删除"列表。验证：单测覆盖三种输入——正常序列（每条 tool_call 都有结果）返回空；孤儿 AIMessage（有文本 / 无文本两种）分别进入改写列表 / 删除列表；孤儿 ToolMessage 进入删除列表。

- [x] 4.2 在 `agent-service/app/agents/middleware.py` 新增 `history_repair` 中间件：实现 `before_agent(state, runtime)`，取出 `state["messages"]`，调用 4.1 的检测函数，返回状态更新 `{"messages": [...]}`——待删除的用 `RemoveMessage(id=...)`，待改写的用**同 id** 的纯文本 `AIMessage`（保留原文本与 `id`，`tool_calls` 为空）覆盖；两者都为空时返回 `None`（不做任何修改）。验证：单测断言——对"正常历史"调用后返回 `None` 或空更新；对"孤儿历史"调用后，返回的更新中包含对应的 `RemoveMessage` / 同 id 的 AIMessage，且该 AIMessage 的 `tool_calls` 为空、`content` 与原文一致。

- [x] 4.3 把 `history_repair` 一并挂到 `create_agent(...)` 的 `middleware` 列表（与 `tool_error_guard` 并列，`middleware=[tool_error_guard, history_repair]`）。验证：断言构建出的 Agent 上两个中间件都存在；并断言 `before_agent` 的返回值会被 LangGraph 的 `add_messages` reducer 正确应用——用 `langgraph.graph.message.add_messages` 对一个含 3 条消息的历史 + 一次 `RemoveMessage(id=X)` 更新做一次合并，断言合并后消息数量减少 1 且**其余消息的相对顺序不变**（验证"删除不改顺序"这条前提）。

## 5. 集成验证与回归

- [x] 5.1 **端到端跑通推荐意图**：在 `agent-service` 下启动应用（`.venv/bin/python app/main.py`），新建一个会话线程，发送"给我推荐适合 30 岁有娃家庭的保险产品"，观察日志中**不再出现** `AttributeError: 'ProductService' object has no attribute 'list_candidates'`，且流式响应正常结束（收到 `event=done`），模型回复中引用了真实产品名称。验证：贴出该轮的完整日志片段。

- [x] 5.2 **存量污染会话自愈验证**：用被污染的线程 `110d52b7-95fd-403f-8392-02c18276c169` 再发一轮相同请求，确认**不再出现** `400 invalid params, tool call result does not follow tool call (2013)`，且日志中可见历史自愈动作（孤儿消息被清理）。验证：贴出该轮的完整日志片段与 HTTP 状态码。

- [x] 5.3 **工具失败不再污染历史**：临时让 `query_candidate_products` 抛异常（改一行代码或用环境变量开关），发一轮触发工具失败，确认：① 本轮流不中断（收到 `event=done`）；② 模型回复中体现"查询失败/暂时不可用"；③ 紧接着再发一轮，**不出现** 400。验证后**还原**临时改动，`git diff` 中不得残留该开关。验证：贴出两轮的日志片段。

- [x] 5.4 **接口契约不变**：`GET /api/v1/products`、`GET /api/v1/chat-threads`、`POST /api/v1/chat` 的路径、请求体、响应体字段与 HTTP 状态码 MUST 与改动前一致。验证：`.venv/bin/python -c "from app.main import app; spec=app.openapi(); ..."` 断言 `'/api/v1/products'`、`'/api/v1/chat'`、`'/api/v1/chat-threads'` 均在 `spec['paths']` 中，且 `components.schemas` 中 `ProductResponse` 的字段集合未增减。

- [x] 5.5 **全量回归**：运行 `agent-service/tests/` 下全部测试（既有 `test_error_responses.py`、`test_schema_base.py` 与本次新增的三份），确认全部通过。验证：pytest 可用则 `python -m pytest tests/ -v`；不可用则用标准库 runner 加载同一批测试文件逐个执行断言方法，输出 `N passed, 0 failed`。

- [x] 5.6 **静态兜底**：① `grep -rn "list_candidates" agent-service/app` 的每一处命中，都必须同时存在**定义**（repository / service）与**调用**（tools.py）——不再出现"只调用未定义"；② `grep -rn "handle_tool_errors" agent-service/app` 零匹配（本次不走 ToolNode 策略，兜底统一在中间件）；③ `agent-service/app/common/` 下 MUST NOT 出现 `from app.agents` / `from app.modules` 的反向依赖。

> **5.2 的验证说明（与任务书原文的偏差）**：任务书指定的线程 `110d52b7-95fd-403f-8392-02c18276c169`，扫描其全部 checkpoint 版本后发现，**当前已不含任何孤儿消息**（每个版本 tool_call 数均为 0），因此它今天已无法复现 400。为验证自愈机制本身，改用**同构污染**的等价线程：向 checkpoint 注入一条"带 tool_calls、无对应 ToolMessage" 的助手消息（即原缺陷留下的残留形态），再发一轮真实请求——结果为 HTTP 200 + `event=done`，服务端日志出现`对话历史自愈：删除 0 条非法消息，改写 1 条非法消息`，被改写的消息保持原 id、`tool_calls` 清空，历史复检合法，全程无 `tool call result does not follow tool call`。自愈行为本身已完整验证；未对上述历史线程发起请求，是因为读取其归属标识需要额外授权。

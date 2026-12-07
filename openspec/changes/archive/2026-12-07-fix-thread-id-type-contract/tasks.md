# Tasks

> 环境提示：当前 `.venv` **未安装 pytest**（`python -m pytest` 报 `No module named pytest`，dev 依赖因镜像源 403 装不上）。因此所有测试任务遵循本仓库既有约定：**先写成 pytest 风格的用例（`TestXxx` 类 + `test_xxx` 方法 + 纯 `assert`，不使用 pytest 专有 fixture / `pytest.raises`）**，pytest 可用时 `python -m pytest tests/xxx.py -v`，不可用时用 `.venv/bin/python -m tests.run_tests_stdlib test_xxx` 跑**同一组断言**，两者断言内容必须一致。

## 1. 会话 ID 归一模块

- [x] 1.1 新增 `agent-service/app/common/thread_id.py`，实现 `normalize_thread_id(value: str | UUID) -> str`：入参是 `UUID` 时返回 `str(value)`；入参是 `str` 时先 `UUID(value)` 校验再返回 `str(UUID(value))`；`UUID(value)` 抛 `ValueError` 时**原样抛出**（不吞、不转成别的异常），由调用方决定怎么处理。模块只 import 标准库 `uuid`，MUST NOT import `app.modules` / `app.agents` / `langchain` / `langgraph`。验证：`.venv/bin/python -c "from app.common.thread_id import normalize_thread_id; print(normalize_thread_id('991AEC9B-91DB-45BC-8A0D-91ED6243A278'))"` 输出 `991aec9b-91db-45bc-8a0d-91ed6243a278`（小写连字符）；再传 `'not-a-uuid'` 时断言抛 `ValueError`。

- [x] 1.2 在同一模块实现 `thread_config(value: str | UUID) -> dict`：内部调 `normalize_thread_id`，返回 `{"configurable": {"thread_id": <规范字符串>}}`；返回类型标注为 `dict`（MUST NOT 为此 import `langchain_core` 的 `RunnableConfig`）。验证：`.venv/bin/python -c "..."` 断言返回字典的 `configurable.thread_id` 是 `str` 类型（`type(...) is str`）且值等于 1.1 的归一结果。

- [x] 1.3 新增 `agent-service/tests/test_thread_id.py`，覆盖 `normalize_thread_id` / `thread_config` 的等价类与异常路径：① 小写标准形式原样返回；② 大写形式归一为小写；③ 带 `{}` 的形式归一为小写；④ 带连字符的标准形式原样返回；⑤ 非法字符串抛 `ValueError`；⑥ `thread_config` 产出的 `thread_id` 运行时类型是 `str`（不是 `UUID`）；⑦ 同一个 UUID 的四种书写变体经 `normalize_thread_id` 后得到**完全相同**的字符串。验证：pytest 可用则 `python -m pytest tests/test_thread_id.py -v` 通过；不可用则 `.venv/bin/python -m tests.run_tests_stdlib test_thread_id` 输出 `N passed, 0 failed`。

## 2. 对话入口（SSE 流式对话）

- [x] 2.1 改 `agent-service/app/modules/chat/service.py`：把 `config = {"configurable": {"thread_id": request.thread_id}}` 改为调用 1.2 的 `thread_config(request.thread_id)`（`from app.common.thread_id import thread_config`）；`request.thread_id` 仍是 `UUID`（`ChatRequest` 的 Schema 不动），**转换只发生在进入 LangGraph 之前**。验证：`.venv/bin/python -c "..."` 断言该文件里不再出现字面量 `{"configurable"`（会话记忆配置只有 `thread_config` 一个来源），且 `grep -rn 'request.thread_id' agent-service/app/modules/chat/` 只命中传给 `thread_config` 的那一处。

- [x] 2.2 在 `agent-service/tests/test_thread_id.py` 补一条**服务层**用例（不进真实模型）：构造一个记录入参的假 Agent，其 `astream_events` 把收到的 `config` 原样记下来；用 `ChatRequest(thread_id=<UUID 对象>)` 调 `ChatService.chat_stream`（`repository.required_owner` 用假实现打桩），断言假 Agent 收到的 `config["configurable"]["thread_id"]` 的运行时类型是 `str`、值等于 `str(thread_id)`、且 `isinstance(..., UUID)` 为 `False`。验证：同 1.3 的执行方式。

## 3. 会话历史入口（查询 / 删除 / 重命名）

- [x] 3.1 改 `agent-service/app/modules/chat_thread/service.py` 的 `_require_owned_thread`：签名从 `-> ChatThread` 改为返回 `(chat_thread: ChatThread, thread_id_str: str)`；内部用 `normalize_thread_id(thread_id)` 取代裸的 `UUID(thread_id)`，并把 `ValueError` 继续转成 `ChatThreadNotFoundException`（**异常类型与语义不变**：非法 ID 仍按"会话不存在"处理，不 500）；日志里记录的仍是客户端传入的原始 `thread_id`（便于排查是谁传了非法值）。验证：`.venv/bin/python -c "..."` 断言非法 ID 场景抛出的仍是 `ChatThreadNotFoundException`（而非 `ValueError`）。

- [x] 3.2 改同文件的 `remove`：用 `_require_owned_thread` 返回的 `thread_id_str` 调 `self.agent.checkpointer.adelete_thread(thread_id_str)`（MUST NOT 再用原始 URL 字符串）。验证：假 Checkpointer 记录被调用的参数，断言其入参等于规范小写字符串，且当传入大写形式的 ID 时入参仍是小写形式。

- [x] 3.3 改同文件的 `get_chat_history`：把 `config = {"configurable": {"thread_id": thread_id}}` 改为 `thread_config(thread_id_str)`（用 `_require_owned_thread` 返回的规范 ID）；`ChatHistoryResponse(thread_id=...)` 的传值**保持原样**（HTTP 响应体契约不变，字段类型仍是 `UUID`）。验证：假 Checkpointer 的 `aget_state` 记录入参，断言其 `configurable.thread_id` 是规范小写字符串。

- [x] 3.4 改同文件的 `rename`：`await self._require_owned_thread(user_id, id)` 的返回值改为接住两元组（它只用 ORM 对象、不需要规范 ID）。验证：`.venv/bin/python -m compileall` 或导入检查通过，且 `grep -n "_require_owned_thread" agent-service/app/modules/chat_thread/service.py` 的**每一处**调用点都已按两元组解包（无遗漏）。

- [x] 3.5 在 `agent-service/tests/test_thread_id.py` 补一条**历史入口**用例：用假 Checkpointer + 假仓储，传入**大写形式**的会话 ID 调用 `get_chat_history` 与 `remove`，断言两处传给 Checkpointer 的键**完全相同**、且都等于规范小写形式（验证"三处用同一个键"这条规格）。验证：同 1.3 的执行方式。

## 4. 回归与集成验证

- [x] 4.1 **无序列化告警回归**：在 `agent-service/tests/test_thread_id.py` 增加一条用例——用假模型（不打真实 LLM）、假 Checkpointer 跑一轮 `ChatService.chat_stream`（`warnings.catch_warnings(record=True)` 捕获），断言捕获到的告警列表中**不存在** `PydanticSerializationUnexpectedValue`，也不存在任何 `message` 里含 `field_name='thread_id'` 的告警。验证：同 1.3 的执行方式；并额外断言该用例在**改动前**会失败（可用 `git stash` 前后各跑一次对比确认断言有效）。

- [x] 4.2 **端到端跑一轮真实对话**：在 `agent-service` 下启动应用（`.venv/bin/python app/main.py`），新建一个会话线程并发一轮消息，观察日志中**不再出现** `Pydantic serializer warnings` / `field_name='thread_id'` 告警，流式响应正常结束（收到 `event=done`）。验证：贴出该轮的完整日志片段。

- [x] 4.3 **历史读写一致性**：用 4.2 的线程继续发一轮消息，然后调用 `GET /api/v1/chat-threads/{thread_id}/messages`，断言返回的历史里**包含** 4.2 那一轮的消息（验证写入与读取命中同一份记录）；再调用 `DELETE /api/v1/chat-threads/{thread_id}`，断言 204 且再次查询历史为空。验证：贴出这三步的日志片段与 HTTP 状态码。

- [x] 4.4 **接口契约不变**：`POST /api/v1/chat`、`GET /api/v1/chat-threads/{thread_id}/messages`、`DELETE /api/v1/chat-threads/{thread_id}` 的路径、请求体、响应体字段与 HTTP 状态码 MUST 与改动前一致。验证：`.venv/bin/python -c "from app.main import app; spec=app.openapi(); ..."` 断言三个路径均仍在 `spec['paths']` 中，且 `components.schemas` 中 `ChatRequest` / `ChatHistoryResponse` / `ChatThreadResponse` 的字段集合未增减（`thread_id` 仍是 `UUID` 类型）。

- [x] 4.5 **全量回归**：运行 `agent-service/tests/` 下全部测试（既有 `test_error_responses.py`、`test_schema_base.py`、`test_history_repair.py`、`test_insurance_plan.py`、`test_product_candidates.py`、`test_tool_error_guard.py` 与本次新增的 `test_thread_id.py`），确认全部通过。验证：pytest 可用则 `python -m pytest tests/ -v`；不可用则 `.venv/bin/python -m tests.run_tests_stdlib`（跑全部），输出 `N passed, 0 failed`。

- [x] 4.6 **静态兜底**：① `grep -rn '"configurable"' agent-service/app` 的每一处命中，MUST 都是 `thread_config` 函数内部的那一处（其它地方不得再手写会话记忆配置字面量）；② `grep -rn 'thread_id' agent-service/app/modules/chat/service.py` 中 MUST NOT 出现把 `request.thread_id` 直接放进 `configurable` 的写法；③ `agent-service/app/common/thread_id.py` MUST NOT 出现 `from app.modules` / `from app.agents` / `import langchain` / `import langgraph` 的反向依赖；④ `agent-service/app/modules/chat_thread/service.py` 中 `adelete_thread(` / `aget_state(` 的入参 MUST NOT 是未经归一的原始入参。

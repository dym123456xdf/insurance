# Proposal

## Why

保险推荐意图（`intent=recommendation_plan`）在实际调用中连续踩了三个坑，且第二个坑会把会话**永久污染**：

1. **工具调用直接抛 AttributeError**

   `app/agents/tools.py:31` 调用 `service.list_candidates(categories, premium_min, limit_per_category)`，但重构后的 `ProductService` 只有 `list_products()`，仓储层只有 `find_by_category()`——`list_candidates` **从未被实现过**。产品模块在 `09c3dd4 feat(agent-service): 新增产品业务层与路由层` 改造成 repository/service 分层时，候选产品查询这条能力整体缺失，而 Agent 侧仍按旧接口调用。表现是整轮推荐流在第一个工具调用处直接崩掉。

2. **工具异常冒泡 → 会话历史被写坏 → 之后每一轮都 400**

   LangGraph 的 ToolNode 默认 `handle_tool_errors` 策略是**直接抛出**。工具一抛异常，模型那条带 `tool_calls` 的 AIMessage 已经被写进 checkpoint，但**没有生成对应的 ToolMessage**。这条"孤儿"AIMessage 留在会话历史里，下一轮请求发给 MiniMax 时被模型网关拒绝：

   ```
   400 invalid params, tool call result does not follow tool call (2013)
   ```

   关键点：**即使把工具修好，这条被污染的历史仍会一直 400**，用户只能新建会话才能恢复。日志里两次报错相隔 15 秒、且第二次发生在另一个全新请求上，正是这个链路。

3. **参数语义自相矛盾**

   `premium_min` 名字意为"保费下限"，docstring 却写"保费上限，只返回最低保费小于该值的产品"。模型读的是 docstring，会按"上限"理解并传值；而任何按"下限"理解的实现都会查错——同一份代码里两种理解必然对不上，等于把一个隐式 bug 交给模型去踩。

## What Changes

- **补齐候选产品查询能力**（根因修复）：
  - `ProductRepository` 新增 `find_candidates(categories, premium_min, limit_per_category)`：按 `status='active'` + 险种集合 + 最低保费上限过滤，**每个险种最多返回 `limit_per_category` 条**；
  - `ProductService` 新增 `list_candidates(...)` 编排上述仓储调用，与 `list_products` 同风格；
  - `app/agents/tools.py` 的 `query_candidate_products` 改为调用新方法。
- **统一工具入参语义**（消除名字与描述的矛盾）：`premium_min` **参数名保持不变**，语义统一为「产品**最低保费 ≤ premium_min** 的才算候选」，docstring 与实现严格对齐；`categories` 为空列表时返回空结果。
- **工具执行异常统一由中间件兜底**：新增 `wrap_tool_call` 中间件，捕获工具抛出的所有异常，返回一条**带对应 `tool_call_id`** 的 ToolMessage（内容为可展示给用户的中文提示），保证「每个 tool_call 必有对应 tool 结果」这条消息序列不变量恒成立。异常原文只进服务端日志，不透给模型。
- **会话历史自愈**：Agent 执行前扫描历史消息，识别并清理两类非法消息——① 带 `tool_calls` 却没有对应 ToolMessage 的**孤儿 AIMessage**（且内容为空时直接删除，有文本时原地改写为纯文本消息，保留其在历史中的位置）；② 没有对应 tool_call 的**孤儿 ToolMessage**（直接删除）。让已经被污染的历史会话恢复可用，而不是只能新建会话。
- **明确不改**的部分：
  - 不改工具入参名称（`premium_min` 不重命名），避免无谓的模型侧 schema 变更；
  - 不改任何 HTTP 接口的路径、请求体、响应体、HTTP 状态码与错误码；
  - 不改 `error-handling` 契约——工具失败由 Agent 在对话流内降级回答，不走 HTTP 错误响应；
  - 不引入新的第三方依赖（`langchain` 1.5.2 已内置 `wrap_tool_call` 中间件能力）。

## Capabilities

### New Capabilities

- `product-catalog`: 候选保险产品查询的契约——入参语义（险种集合、最低保费上限、每险种限额）、过滤规则（仅在售）、空入参与边界值的处理方式。
- `agent-tool-execution`: Agent 工具调用执行的契约——工具失败时的降级行为（必定产出带 `tool_call_id` 的 ToolMessage、异常不外泄）、对话消息序列的完整性不变量（每个 tool_call 必有对应工具结果）、以及被污染历史的自愈行为。

### Modified Capabilities

（无）

现有 `error-handling` / `user-auth` 两份规格的 Requirement 均不变：本次不新增、不修改任何 HTTP 层错误契约。

## Impact

- **代码（新增/修改）**：
  - `agent-service/app/modules/product/repository.py`——新增 `find_candidates`；
  - `agent-service/app/modules/product/service.py`——新增 `list_candidates`；
  - `agent-service/app/agents/tools.py`——改调 `list_candidates`，统一 `premium_min` docstring 语义；
  - `agent-service/app/agents/middleware.py`（新增）——`tool_error_guard`（`wrap_tool_call`）与 `history_repair`（`before_agent`）；
  - `agent-service/app/agents/insurance_advisor.py`——把上述中间件挂到 `create_agent`；
  - `agent-service/app/agents/history.py`（新增）——孤儿消息识别与改写的纯函数，便于单测。
- **代码（不改，但需确认不受影响）**：
  - `agent-service/app/modules/chat/service.py`——SSE 流式对话的异常兜底逻辑保持原样；
  - `agent-service/app/modules/product/router.py`——产品列表接口不受影响。
- **数据**：只读查询，无数据库 schema 变更，无迁移。
- **依赖**：无新增第三方依赖。
- **行为变更（对外可见）**：
  - 工具失败时对话不再断流，Agent 会收到一条"查询失败"的工具结果并据此向用户说明（此前是整轮 500/断流 + 后续轮次持续 400）；
  - 已被污染的历史会话在下一轮对话时自动恢复（此前持续 400）。
- **风险点**：
  - 历史自愈会**删除**历史中的孤儿 AIMessage / ToolMessage。这些消息本就没有有效工具结果，用户当时看到的也是失败提示，删除不损失有效信息；但属于"改写用户历史"，需在实现时保证只针对非法消息，不触碰正常消息；
  - `premium_min` 的语义以"上限"为准落地，若 `products.min_premium` 存在大量 NULL，需明确 NULL 是否算候选（本次约定：**给了保费上限时，NULL 的产品不入选**，理由是无法验证其在预算内）。

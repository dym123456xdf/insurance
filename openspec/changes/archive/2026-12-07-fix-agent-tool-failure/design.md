# Design

## Context

见 proposal.md 的 Why。此处只补充影响技术选型的现状事实：

| 现状 | 事实 | 对设计的影响 |
| --- | --- | --- |
| 产品模块分层 | `app/modules/product/` 已是 `router → service → repository` 三层，`ProductService` 只有 `list_products`，`ProductRepository` 只有 `find_by_category` | 候选查询沿用既有分层补两个方法，不引入新层 |
| 数据库 | Postgres（`postgresql+asyncpg`），`products` 表含 `status` / `category` / `min_premium` 等列 | 每险种截断可用窗口函数一次完成 |
| Agent 构建 | `app/agents/insurance_advisor.py` 用 `create_agent(model, tools, checkpointer=True, system_prompt=...)` 构建；`create_agent` 的签名**不暴露** `handle_tool_errors` | 无法直接配置 ToolNode 的错误策略 → 走 middleware 扩展点 |
| LangChain 版本 | `langchain` 1.5.2，已内置 `wrap_tool_call` / `before_agent` 中间件钩子 | 无需新增依赖即可实现兜底与自愈 |
| 消息合并语义 | LangGraph 的 `add_messages` reducer：**无 id 时自动补 UUID**、**同 id 覆盖且保留原位置**、`RemoveMessage(id=...)` 删除 | 历史自愈可以"原地改写"非法消息，不必重排历史 |
| 工具返回值 | 现 `query_candidate_products` 返回 `jsonable_encoder(products)`，直接对 ORM 对象列表编码 | 需要收敛成显式的字段契约（见 D3） |

## Goals / Non-Goals

**Goals:**

- 让"推荐保险产品"这一意图能真正跑通：工具可用、结果正确、模型拿到的数据干净。
- 让**工具失败不再是会话级灾难**：一次工具异常只降级当前一轮，且不留下会让后续对话永久 400 的历史。
- 让**已经被污染的历史会话自动恢复**，用户不需要手工新建会话。
- 三处修复（候选查询能力、工具兜底、历史自愈）各自可独立单测，不依赖真实模型与数据库。

**Non-Goals:**

- 不改任何 HTTP 接口契约，不改 `error-handling` / `user-auth` 规格。
- 不重构 Agent 编排（orchestrator）、意图路由、RAG 检索。
- 不做工具的自动重试（重试语义涉及幂等性与费用，超出本次范围；失败即降级更简单可控）。
- 不引入"工具失败"的专门监控指标（当前以服务端日志为准，见 Open Questions）。
- **不修** `ProductResponse` 与 ORM 字段可空性不一致的问题（见 Risks 中"顺带发现"）。

## Decisions

### D1. 每险种截断在 SQL 层用窗口函数完成

**决策**：仓储层用 `row_number() OVER (PARTITION BY category ORDER BY min_premium ASC NULLS LAST, id ASC)` 计算名次，外层取 `rn <= limit_per_category`，排序键与截断键一致。

```sql
SELECT p.* FROM products p
JOIN (
  SELECT id, row_number() OVER (
           PARTITION BY category
           ORDER BY min_premium ASC NULLS LAST, id ASC
         ) AS rn
  FROM products
  WHERE status = 'active' AND category = ANY(:categories)
    AND (:premium_min IS NULL OR (min_premium IS NOT NULL AND min_premium <= :premium_min))
) t ON t.id = p.id
WHERE t.rn <= :limit
ORDER BY min_premium ASC NULLS LAST, id ASC
```

**备选与否决理由**：

| 备选 | 否决理由 |
| --- | --- |
| 查出全部命中行后在 Python 里分组截断 | 把全量行拉回应用内存再丢弃；数据量增长后是无谓的 IO 与内存开销；截断规则散落在 Python 侧，与 SQL 侧的排序规则容易漂移 |
| `DISTINCT ON (category)` + LATERVAL 取前 N | Postgres 专有语法，SQLAlchemy 表达别扭；可读性差于窗口函数 |
| 先按险种循环查询 N 次 | N 次往返查询，险种数不可控 |

**取舍**：窗口函数依赖 Postgres 8.4+（窗口函数）与 `NULLS LAST` 语法。本项目数据库就是 Postgres，且实现被隔离在 `ProductRepository` 内，将来换库只需替换这一个方法。

### D2. 工具失败兜底用 `wrap_tool_call` 中间件，而不是 ToolNode 的 `handle_tool_errors`

**决策**：新增一个中间件，包裹所有工具调用；捕获异常后返回一条**带原 `tool_call_id`** 的 ToolMessage。

```python
@wrap_tool_call
async def tool_error_guard(request, handler):
    try:
        return await handler(request)
    except Exception:
        logger.exception("工具执行失败：%s", request.tool_call["name"])
        return ToolMessage(
            content=TOOL_FAILURE_MESSAGE,          # 面向模型的固定文案
            tool_call_id=request.tool_call["id"],   # 关键：与原调用配对
        )
```

**备选与否决理由**：

| 备选 | 否决理由 |
| --- | --- |
| `ToolNode(..., handle_tool_errors=...)` | `create_agent` 不暴露该参数，工具节点由 `create_agent` 内部构造；要改策略就得自行拼装并替换 Agent 内部节点，侵入性大、升级易碎 |
| 每个工具函数内部 `try/except` | 每个新工具都要记得写，漏写一处就重新引入"异常冒泡 → 历史污染"；本次问题的本质就是漏写 |
| 在 `ChatService` 里捕获异常 | 只能保证 SSE 不断流，**保证不了产生 ToolMessage**——历史照样被污染，400 照旧 |

**为什么中间件能保证消息配对**：ToolNode 在工具执行结束后统一把结果包成 ToolMessage 并写入状态。中间件把"抛异常"改写成"返回一个 ToolMessage"，ToolNode 走的是同一条正常路径，因此 `tool_call` 与 `tool_result` 天然一一对应。这是本次修复的核心不变量。

**兜底范围**：捕获 `Exception`（不含 `BaseException`）。理由：工具内部的任何失败（包括代码 bug）都不该让历史被写坏。代价是可能掩盖真实缺陷——用"服务端日志记录完整堆栈 + 返回给模型的文案固定且不含异常细节"来对冲。

### D3. 工具返回结构收敛为显式字段契约

**决策**：新增 `ProductCandidate` Schema（继承 `BaseSchema`，`from_attributes=True`），字段为：产品标识、名称、分类、保险公司、简介、最低/最高年缴保费、适用人群、产品亮点。工具返回 `[ProductCandidate.model_validate(p).model_dump(mode="json") for p in products]`。

**为什么不用现成的 `ProductResponse`**：`ProductResponse` 把 `image_url` / `description` / `highlights` 声明为**必填非空**，而 ORM 模型里它们是 `Mapped[str | None]` / `Mapped[list[str] | None]`。直接复用会在数据含 NULL 时抛校验错误。（顺带发现：这意味着现有的 `GET /api/v1/products` 在 `image_url` 为 NULL 时同样会 500——**本次不修**，见 Risks。）

**为什么 `mode="json"`**：Pydantic 的 JSON 模式把 `Decimal` 序列化为十进制字符串（`"300.00"`），既保证金额不被浮点转换吃掉精度，又让结果直接可 JSON 序列化。

### D4. 历史自愈放在 Agent 的 `before_agent` 中间件钩子

**决策**：`before_agent(state, runtime)` 在模型节点之前运行，检查历史消息并返回状态更新。

**备选与否决理由**：

| 备选 | 否决理由 |
| --- | --- |
| 在 `ChatService` 里读 checkpoint 并改写 | ChatService 不该知道"消息序列合法性"这种 Agent 内部细节；且要与 Agent 的 state 语义保持两处一致 |
| 在 checkpointer 写入时过滤 | 写路径上做过滤会影响所有消费者（历史查询接口也要看到完整历史）；且**修不了已经写进去的历史** |
| 在模型调用前做一次"消息合法性断言"，不合法就整轮丢弃历史 | 粗暴：会把正常的历史一起丢掉，用户体验更差 |

**修复手法**（依赖 `add_messages` 的同 id 覆盖语义）：

| 非法消息 | 处理 |
| --- | --- |
| 助手消息带 `tool_calls`，但其后没有对应的工具结果 | 若该消息另有可展示文本 → 用**同 id** 的纯文本 AIMessage 覆盖（保留其在历史中的位置，不丢内容）；若文本为空 → `RemoveMessage(id=...)` 删除 |
| 工具结果消息没有对应的工具调用 | `RemoveMessage(id=...)` 删除 |

**为什么不用"补一条假的工具结果"**：模型网关要求工具结果**紧跟**在对应的助手消息之后，而 `before_agent` 只能把新消息追加到历史末尾，补出来的结果位置不对，仍会被拒。

**为什么"同 id 覆盖"比"删除再追加"好**：删除会让该位置塌陷，后续两条连续的用户消息相邻，部分模型网关对此更严格；原地覆盖保持了历史的原始形状。

### D5. `premium_min` 保留参数名，语义统一为"最低保费上限"

**决策**：参数名不变（避免无谓的模型侧 schema 变更与已有调用方改动），语义统一为 `min_premium <= premium_min`，并把 docstring 改写成与实现完全一致的表述（含"该参数是保费上限"这句提示，消除歧义）。

**取舍**：名字（`premium_min`）与含义（上限）仍然不完全对齐，这是保留参数名的代价。彻底对齐需要重命名为 `premium_max`，属于模型侧 schema 变更，等本功能真正上线、积累使用反馈后再单独评估。

**NULL 最低保费的取舍**：给定预算时排除 `min_premium IS NULL` 的产品——无法验证其是否在预算内，宁可不给推荐也不给错推荐；未给定预算时保留，并让字段以空值呈现。

## Risks / Trade-offs

- **中间件捕获所有异常，可能掩盖代码缺陷** → 完整堆栈只进服务端日志（`logger.exception`），失败文案固定且不含异常细节；失败结果里带上工具名，便于定位是哪条工具挂了。
- **历史自愈会改写用户历史（不可逆）** → 只针对两类非法消息；这些消息本就没有有效工具结果，用户当时看到的也是失败提示，不损失有效信息。正常消息一律不动。
- **窗口函数依赖 Postgres 方言** → 实现隔离在 `ProductRepository.find_candidates` 一个方法内，换库时只改这一处。
- **候选产品被 SQL 过滤后可能为空** → 工具返回空数组是正常结果，模型据此向用户说明"暂无匹配产品"，不应视为异常。
- **顺带发现（本次不修）**：`ProductResponse` 的 `image_url` / `description` / `highlights` 声明为必填非空，与 ORM 的可空定义不一致，`GET /api/v1/products` 在这些字段为 NULL 时会 500。建议另起变更统一为 `| None` 并给默认值。

## Migration Plan

1. **无数据库迁移**：只读查询，不改 schema。
2. **发布顺序**：后端代码一次性发布即可——三处改动（候选查询、工具兜底、历史自愈）互相独立，无先后依赖。
3. **存量会话**：已被污染的历史在用户**下一次发起对话**时由 `before_agent` 自动修复，无需人工介入；修复前该线程的所有请求都会 400，修复后恢复正常。
4. **回滚**：直接回滚代码即可。已修复的历史不回滚（被删掉的是非法消息，无恢复价值）；未修复的历史在回滚后仍然 400——即回到当前状态，不产生新损失。

## Open Questions

- 是否为"工具执行失败"增加专门的结构化指标（而非仅日志）——可后置，不影响本次规格与实现。
- `products` 表中 `min_premium` 为 NULL 的实际占比未知——若占比很高，"给定预算时排除 NULL"的策略需要复盘（可先按现策略上线，看推荐结果的丰富度再调）。

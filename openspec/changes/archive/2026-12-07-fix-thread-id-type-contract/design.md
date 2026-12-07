# Design

## Context

见 proposal.md - Why。这里只补充落到设计层面的约束：

1. **LangGraph 的 `thread_id` 契约是"字符串"，而且这个契约是有代价的**。它不只是"能塞进去就行"：`thread_id` 是 Checkpointer 里 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 三张表的**主键列**，类型是 `TEXT`。psycopg 绑参数时按 Python 类型选 OID——`str` 走 unknown/text，`uuid.UUID` 走 `uuid` OID，于是 `WHERE thread_id = $1` 会变成 `text = uuid`，Postgres 直接报 `operator does not exist: text = uuid`。**"传错类型"在 SQL 层不是降级，是 500。**

2. **今天没炸，是靠第三方内部实现细节侥幸挡住的**。实测：LangGraph 在写 checkpoint 之前会自己把 `thread_id` 归一成 `str`，所以落库的行键是规范字符串；查询侧 `aget_state` / `get_state` 也会归一。但**裸 Checkpointer API（`aget_tuple` / `adelete_thread`）不归一**——`chat_thread/service.py` 用的正是后者，它今天传的是原始 URL 字符串，侥幸没出事只是因为客户端传的一直是小写规范形式。

3. **两个入口对"键长什么样"的约定本来就不一致**：`chat/service.py` 传 UUID 对象，`chat_thread/service.py` 传原始字符串。这次要把"键的形式"变成**一个显式约定**，而不是各处各自打算。

4. **`app/common/` 的定位**是"公共契约与基类"（`BaseSchema`、ORM Base、错误契约），且它是最底层——不允许反向依赖 `app.modules` / `app.agents`。会话 ID 的规范形式正好属于"公共契约"，且归一函数是纯函数、只依赖标准库 `uuid`，放这里不破坏分层。

## Goals / Non-Goals

**Goals:**

- 会话 ID 进入会话记忆层时**类型一定是 `str`**，且形式一定是规范小写连字符 UUID——不依赖任何第三方组件的隐式兜底。
- "对话写入 / 历史查询 / 历史删除"三处共用**同一个**键，且这个键由**同一处代码**产生。
- 非法会话 ID 的处理语义与今天完全一致（按"会话不存在"处理，走业务异常，不 500）。
- 有一个**能在开发期就红**的断言：不只是"日志里没有告警"，而是"配置里的 `thread_id` 就是 `str`"。

**Non-Goals:**

- 不改 HTTP 接口契约（路径、请求体、响应体、状态码、错误码一律不动）。
- 不改数据库 schema，不改 `chat_threads.id` 的 UUID 列，不动 Checkpointer 的表结构。
- 不改"会话归属校验"这套逻辑本身（`required_owner` 的语义、异常类型、文案都不动）。
- 不做"两种形式都兼容"的过渡层——归一是幂等的，不需要兼容。

## Decisions

### D1：归一在应用层显式做，不依赖 LangGraph 的隐式归一

**选择**：在进入 LangGraph / Checkpointer 之前，应用层自己把会话 ID 归一成字符串。

**理由**：LangGraph 内部的归一是**实现细节**——它目前只在 `Pregel` 的部分路径（写 checkpoint、`get_state`）上做，裸 Checkpointer API 不做。依赖它，等于把"500 还是告警"这件事的答案交给第三方下一个版本会不会改。今天已经能实测到"用 UUID 查 checkpoint 直接 500"，这就是这条依赖的代价。

**考虑过的替代方案**：

- *在 `ChatRequest` 里把 `thread_id` 改成 `str`*：见 D3，否决。
- *包一层 Checkpointer 装饰器，把所有 `thread_id` 参数洗成 str*：覆盖面更广（连第三方内部的调用也一起洗），但它拦不住"配置里传 UUID"这件事——配置不是参数，装饰器管不到；而且要实现 `BaseCheckpointSaver` 的全套方法转发，复杂度与收益不成比例。更重要的是：配置里的 UUID 正是告警的源头，装饰器解决不了告警。
- *升级 LangGraph 版本，指望上游修*：不可控，且本次的目标是让自己的代码符合契约，而不是等上游。

### D2：归一逻辑只有一处，配置只有一处构造

**选择**：新增 `agent-service/app/common/thread_id.py`，对外暴露两个纯函数：

- `normalize_thread_id(value: str | UUID) -> str`——归一为 `str(UUID(value))`；
- `thread_config(value: str | UUID) -> dict`——构造 `{"configurable": {"thread_id": <规范字符串>}}`。

所有需要会话记忆配置的地方一律调 `thread_config(...)`，不再各自手写字典字面量。

**理由**：本次问题的本质是"同一个概念在多处各自表达"。把表达收进一个函数后，**类型错误在结构上就不可能再发生**——没有第二个地方能塞进一个 UUID 对象。这比"在每个调用点记得加 `str()`"可靠得多：后者靠人记得，前者靠结构。

**考虑过的替代方案**：

- *只在 `chat/service.py` 里补一个 `str()`*：治标。`chat_thread/service.py` 的两处仍然用原始字符串，"键的形式"仍然有两个来源，且大写 UUID 依然会漏删/漏查。
- *做成 `app/common/thread_id.py` 的一个类（如 `ThreadId` 值对象）*：值对象能把"归一后的字符串"和"原始输入"一起带着走，但在本项目里只有两个模块、三处调用点要区分它们，引入类反而增加理解成本；`str` 在这里语义已经足够清楚。

### D3：请求 Schema 保持 `UUID` 不变

**选择**：`ChatRequest.thread_id: UUID` 保持不变。

**理由**：UUID 类型在这里承担的是**边界校验**——客户端传个非法格式的 ID，Pydantic 会自动返回 422，这是白拿的好处。错的不是"用 UUID 做校验"，而是"校验完还拿这个对象当 LangGraph 的键"。把它改成 `str` 反而要把格式校验接回自己手里（自己 try/except、自己决定错误码），是把框架已经做好的事重新手写一遍。

**边界**：`ChatHistoryResponse.thread_id: UUID` 同样不动——HTTP 响应体里 UUID 序列化成规范小写字符串，和 Checkpointer 的键天然一致。

### D4：规范形式取 `str(UUID(value))`，而不是"原样返回"或"简单 `str()`"

**选择**：无论输入是 `str` 还是 `UUID`，一律走 `str(UUID(value))`。

**理由**：

- `UUID(value)` 会**校验**格式，非法输入抛 `ValueError`——正好复用既有语义（"非法 ID 按不存在处理"），不需要另写一套正则。
- `str(UUID(...))` 输出的是**小写连字符**形式，与 `ChatHistoryResponse` 序列化出来的 ID、与 Checkpointer 里已经落库的行键**完全一致**。这是关键：归一后的键必须和存量行键逐字相同，否则改完就读不到老会话了。
- 只做 `str()`（不做 `UUID()` 归一）的话，大写输入会得到大写的键，与存量行键（小写）不一致 → 读不到老会话。

**考虑过的替代方案**：

- *原样返回输入字符串*：等于不归一，大写 / 带花括号 / 带 `urn:uuid:` 前缀的输入会各自分裂成不同的键。
- *`value.strip().lower()`*：不校验格式，非法 ID 会一路流到 SQL 层炸掉，把"按不存在处理"的既有语义丢掉。

### D5：`_require_owned_thread` 复用解析结果，把规范 ID 一起返回

**选择**：`_require_owned_thread` 从"只返回 ORM 对象"改为"返回 `(会话对象, 规范会话 ID)`"，调用方直接拿规范 ID 去拼 Checkpointer 键。

**理由**：`_require_owned_thread` 现在已经做了一次 `UUID(thread_id)` 解析 + 一次 `ValueError → ChatThreadNotFoundException` 的转换。如果 `remove` / `get_chat_history` 各自再调一次 `normalize_thread_id`，就等于**把同一份解析做了两遍、把同一份异常处理写了两遍**——两遍之间只要有一遍忘了包 try/except，非法 ID 就会从"业务异常"退化成"500"，正好是本次要消灭的那类问题。返回两元组让"解析一次、复用一次"成为结构上的事实。

**取舍**：返回两元组比返回单个对象稍显啰嗦。备选是让调用方自己解析并各自处理异常（啰嗦且易错，见上），或引入一个 `NamedTuple` 包装（多一层类型但可读性更好）。本次选两元组 + 明确的变量名（`chat_thread, thread_id_str`），因为它把"这是一个二元组"的成本暴露在签名上，不引入新类型。

### D6：`thread_config` 只返回字典，不返回 `RunnableConfig`

**选择**：`thread_config` 的返回类型标注为 `dict`（不 import `langchain_core`）。

**理由**：`app/common/` 是最底层，让它为了一个类型标注去依赖 `langchain_core` 不划算——`RunnableConfig` 本身只是个 `TypedDict`，运行时没有任何约束力，靠类型标注保证不了正确性。真正的保证来自"这个函数只会产出字符串"这件事本身。

### D7：回归断言打在"类型"和"无告警"两个点上

**选择**：单测同时断言 ① 交给会话记忆层的 `thread_id` 的**运行时类型是 `str`**；② 跑一轮对话（用假模型 + 假 Checkpointer）时，`warnings.catch_warnings(record=True)` 里**不出现** `PydanticSerializationUnexpectedValue`。

**理由**：只断言"没有告警"太弱——告警只是症状，第三方换实现可能就不告警了，但类型契约仍然是错的；只断言"类型是 str"又太窄——用户真正感知到的是那条刷屏的告警。两个都断言，才既锁住契约又锁住表象。

## Risks / Trade-offs

- **[归一后的键与存量行键不一致，导致老会话读不到]** → 已实测验证：改动前写入侧产出的行键就是 `str(uuid)`（用 UUID 跑一轮对话后，用字符串形式能查到同一行），本次只是把这次归一**提前**到应用层显式做，键**不变**。tasks 里保留一条"写入后用规范串能查到"的断言兜底。
- **[大写 / 带花括号的 ID 行为变化]** → 之前是"查不到 / 删不掉"（静默失效），之后是"正常命中"。这是修复而非回归；HTTP 请求体格式与 `chat_threads.id` 列类型均不变。
- **[`_require_owned_thread` 返回值从 1 个变 2 个，可能漏改调用点]** → 调用点只有 `remove` / `rename` / `get_chat_history` 三处，且都在同一个文件内；tasks 里用 grep 断言 + 全量回归兜底。
- **[`app/common/` 是否越界]** → 新模块只 import 标准库 `uuid`，不 import `app.modules` / `app.agents` / `langchain` / `langgraph`；tasks 里加一条"反向依赖零命中"的静态断言。
- **[单测环境没有 pytest]** → 沿用本仓库既有约定（见 `2026-12-07-fix-agent-tool-failure` 的 tasks 开头说明）：先写 pytest 用例，pytest 不可用时用等价的标准库 runner 跑同一组断言，断言内容必须一致。

## Migration Plan

- 无数据迁移、无 schema 变更、无新增依赖。
- 上线即生效：改动全在应用层，Checkpointer 里的存量行键不变，不需要回填。
- 回滚：`git revert` 本次提交即可；无外部状态需要恢复。

## Open Questions

（无——本次的取值都已定：归一函数放 `app/common/`、请求 Schema 保持 UUID、归一形式取 `str(UUID(value))`、配置统一由 `thread_config` 构造。）

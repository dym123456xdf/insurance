# Design

## Context

上一轮变更 `unify-exception-flow`（已归档为 `2026-12-10-unify-exception-flow`）把异常**流**收口了：业务异常 / 系统异常 / 未预期异常三类归类规则落地，`trace_id` 落地，错误码粒度细化，SSE 流内错误契约与 REST 同构。

那一轮统一的是**行为**（哪些失败归哪类、对外说什么），没有统一**命名**。结果是仓库里"异常"这件事有四种叫法：

```text
app/core/exceptions.py              ← 定义 BusinessException / SystemException（异常基类）
app/core/messages.py                ← 对客文案（自称"唯一事实来源"，但漏了三条）
app/infra/errors.py                ← 只含 INFRASTRUCTURE_ERRORS 一个常量（第三方异常类型清单）
app/common/exception_handlers.py    ← FastAPI 异常处理器注册
app/common/error_responses.py      ← 错误码 + 响应体字段集合 + 三条文案 + 两个纯函数
```

外加三个后缀不一致的自定义异常类：`RerankUnavailableError`、`GoldenSetError`、`EmbeddingConfigError`。

这次要定的是**命名与归属规则**，让"异常在哪、叫什么"可查；同时把"错误码 / 对客文案 / 响应体形状"三样东西各归其位。

## Goals / Non-Goals

**Goals:**

- 后端所有与异常相关的**文件名**统一为 `exceptions.py`（`infra/` 与 `rag/` 两处新增/重命名）。
- 后端所有自定义**异常类名**统一以 `Exception` 结尾。
- 后端所有**自定义异常类的归属**遵循"模块自己的异常放自己的 `exceptions.py`"。
- 后端所有**对客文案**集中在 `core/messages.py` 一处，让它自称的"唯一事实来源"名副其实。
- `app/common/error_responses.py` → `app/common/error_contract.py`，文件名与内容对齐。
- 把上述规则写进 `error-handling` 规格，使其可被后续变更持续遵守。
- 对外契约（状态码 / 错误码 / 响应体 / SSE 载荷）**逐字不变**，前端零改动。

**Non-Goals:**

- 不改动异常**分类逻辑**（哪些失败算依赖故障、哪些算业务失败）——那是上一轮已经定死的事。
- 不重命名对外错误**码字符串**（`SYSTEM_ERROR` 等）——它们是对外契约，前端与监控都在消费。
- 不改动任何**文案的值**（本次只是把三条文案搬个家）。
- 不动前端任何文件。
- 不做 `app/modules/chat/schema.py` → `schemas.py` 这类单复数统一 —— 那是另一件事，与异常命名无关。

## Decisions

### D1：`app/infra/errors.py` → `app/infra/exceptions.py`

**理由**：仓库里"异常相关文件"分属三种语义，且都出现在 `exceptions` / `errors` 这两个词上：

- `core/exceptions.py` = 定义异常基类；
- `modules/*/exceptions.py` = 定义该模块自己的异常；
- `infra/errors.py` = **不含任何异常类**，只是一份"第三方异常类型清单"。

`errors.py` 这个名字既不表达"这里有异常类"，也不表达"这里是清单"，只表达"这里跟错误有关"——正是"见名不知义"。改名为 `exceptions.py` 后，`app/**/exceptions.py` 收敛为**同一个语义族**：都在讲异常（要么定义，要么归类）。

**替代方案**：改名为 `app/infra/exception_types.py`（更精确地表达"第三方异常类型清单"）。**未采用**：清单里的元素确实都是异常类型，但 `exception_types` 这个词在 Python 生态里没有惯例（`types` 模块是标准库，有专门含义），反而增加认知负担。而"异常归类清单"放在 `exceptions.py` 下，配合 docstring 说明，与项目既有风格一致。

### D2：`INFRASTRUCTURE_ERRORS` → `INFRASTRUCTURE_EXCEPTIONS`

**理由**：常量的值是一个 `tuple[type[BaseException], ...]`，每一个元素都是**异常类**。叫 `ERRORS` 会让人以为装的是错误对象或错误消息。改后 `except INFRASTRUCTURE_EXCEPTIONS as e:` 读起来也更准。

### D3：三个 `*Error` 类统一改为 `*Exception`

**理由**：

1. **项目内已有约定**：仓库里已有的四个自定义异常类（`BusinessException`、`SystemException`、`ChatThreadNotFoundException`、`InsurancePlanNotFoundException`）全部是 `Exception` 后缀。`rename-application-error` 变更把 `ApplicationError` / `ModelCallError` 改成 `BusinessException` / `SystemException` 时，docstring 里明确写了"命名上和 Java 的 `BizException` / `SysException` 是一路：都以 `Exception` 结尾，一眼能看出是异常类而不是普通对象"。这三个 `*Error` 是那次变更的漏网之鱼 —— 前后不一致本身就是缺陷。
2. **Java 语义**：`Error` 在 Java 里是 JVM 级致命错误（`OutOfMemoryError`、`StackOverflowError`），意味着"不可恢复、进程该死了"。`RerankUnavailableException`（重排服务连不上 → 降级）、`GoldenSetException`（评测集文件格式错）、`EmbeddingConfigException`（配置维度对不上）全都是**可捕获、可恢复、可解释**的失败，用 `Error` 后缀会误导读者以为它们不可处理。

**为什么不统一成 `Error`**：Python 标准库用 `Error`（`ValueError`、`KeyError`），但那是标准库的既有风格，无法更改；项目自有代码没有理由去对抗自己已经确立的 `Exception` 后缀约定。

**注意**：`EmbeddingConfigException` 的**基类仍然是 `ValueError`** —— 它是启动期配置错误，不是对外 5xx，这层语义与命名是两回事，不在本次改动范围。

### D4：异常类归位到模块的 `exceptions.py`

**理由**：`app/modules/insurance_plan/exceptions.py` 与 `app/modules/chat_thread/exceptions.py` 已经确立了"模块自己的异常放自己的 `exceptions.py`"这条约定。三个漏网的类各藏在一个功能模块里：

| 现在 | 归属 |
| --- | --- |
| `EmbeddingConfigError` 在 `app/core/embedding.py` | core 层 → `app/core/exceptions.py` |
| `RerankUnavailableError` 在 `app/rag/reranker.py` | rag 层 → `app/rag/exceptions.py`（新增） |
| `GoldenSetError` in `app/rag/eval/golden_set.py` | rag/eval 层 → `app/rag/eval/exceptions.py`（新增） |

归位后，"这个模块会抛哪些自定义异常"只需看一个文件。

**为什么不把三个类都塞进 `core/exceptions.py`**：`core` 的定义是"所有层都要用的最底层能力"，而 `RerankUnavailableException` 只有 RAG 层用、`GoldenSetException` 只有评测用。放进 core 会让 core 变成杂物袋，也违背上一轮 `refactor-main-single-responsibility` 确立的分层判据。**按层各自建 `exceptions.py`** 既满足归属规则，又不破坏分层。

### D5：`error_responses.py` → `error_contract.py`，并把文案归位到 `core/messages.py`

**理由（三层，逐层递进）：**

**第一层 —— 名字不副实。** `error_responses.py` 里**一个响应对象都没有**：

```text
HTTP_ERROR_CODE / VALIDATION_ERROR_CODE / INTERNAL_ERROR_CODE   机器可读的错误码
HTTP_STATUS_MESSAGES / HTTP_ERROR_FALLBACK_MESSAGE / VALIDATION_ERROR_MESSAGE   文案
resolve_http_message() / build_error_body()                      两个纯函数
```

`build_error_body` 返回的是 `dict`，不是 `Response`。名字承诺"响应"，交付的是"规则"。而"规则"这件事，仓库里本来就叫另一个词 —— README 标题是「错误响应契约」、`main.py` 的索引表写着"对外错误契约"。改名为 `error_contract.py`，文件名跟上仓库已有的叫法。

**第二层 —— 文案的"唯一事实来源"是假的。** `app/core/messages.py` 的 docstring 第一行写着"对客文案的**唯一事实来源**"，但有三条对客文案并不在它这儿：`HTTP_STATUS_MESSAGES`、`HTTP_ERROR_FALLBACK_MESSAGE`、`VALIDATION_ERROR_MESSAGE` 住在 `common/error_responses.py`。README 里也把"对客文案的唯一事实来源是 `app/core/messages.py`"写成了对外约定。**一个被文档承诺为唯一的地方，必须真的是唯一的**，否则下一个加文案的人会不知道该往哪放。

**第三层 —— 同一常量两条导入路径。** `INTERNAL_ERROR_MESSAGE` 定义在 `core/messages.py`，`error_responses.py` 又 `from app.core.messages import INTERNAL_ERROR_MESSAGE` 再导出一次（注释说是"为了保持既有导入路径 `from app.common.error_responses import INTERNAL_ERROR_MESSAGE` 继续可用"）。结果：`exception_handlers.py` 从 `error_responses` 拿它，`modules/chat/service.py` 从 `core.messages` 拿它。同一句话两个家 —— 这正是"边界不清"的典型症状，也是上面第二层的直接后果。

**最终切分（按"给谁看"）：**

| 内容 | 归谁 | 理由 |
| --- | --- | --- |
| 机器可读的错误码 | `common/error_contract.py` | 对外契约，前端按它分支 |
| 响应体字段集合 | `common/error_contract.py` | 对外契约，前后端硬约定 |
| 状态码 → 文案的映射**规则** | `common/error_contract.py` | 纯函数规则，不是文案本身 |
| 对客**文案** | `core/messages.py` | 唯一事实来源，core 层放得下所有层都能引用 |

一句话：**错误码是给机器读的，文案是给人读的，各有一个家。**

**为什么文案往 core 走、不往 common 走**：三条文案都是"用户会看到的那句话"，与 `SYSTEM_ERROR_MESSAGE` / `INTERNAL_ERROR_MESSAGE` / `BUSINESS_FALLBACK_MESSAGE` 是**同一类东西**。把它们按"谁用"（只有 `error_contract` 用）分层，等于承认"文案有两套来源"；按"是什么"分层（一律是文案），才有一条能背下来的规则。而且 `core/messages.py` 已经在 core 层承载了其它对客文案，方向一致。

**为什么 `HTTP_STATUS_MESSAGES` 这张表整体搬走、而不是拆开**：它是"状态码 → 文案"的**映射表**，值全是文案、键全是 HTTP 状态码。拆成"表在 common、值在 core"会让一张表跨两个文件，反而更难查。整张搬走，`resolve_http_message` 在 `error_contract.py` 里从 `core.messages` 导入这张表即可 —— 依赖方向仍是 common → core，与既有分层一致。

**替代方案：保持 `error_responses.py` 不动，只在注释里写清分工。** 未采用：那只解决了"读者要读 docstring 才知道"的问题，没解决第二层（文案两处）与第三层（常量两条路径）。而且三个问题同源 —— 根源是**一个文件同时装了三种身份不同的东西**，拆文件才是根治。

**替代方案：把 `error_contract.py` 也改名成 `error_codes.py`。** 未采用：它不只装错误码，还装响应体字段集合与翻译规则，`error_codes` 会重新变成一个不副实的名字。

### D6：`core/messages.py` 的自我定位从"口号"变成"事实"

**理由**：`core/messages.py` 的 docstring 第一行是"对客文案的**唯一事实来源**"，同时它自己的注释里又说"反过来若放在 `common/error_responses.py`，`core/exceptions.py` 里的 `SystemException.message` 就要反向依赖 common，破坏分层"。这两句合起来已经点明了 core 层的判据：**core 放的是所有层都要用的东西**。

三条文案搬进来之后，这个定位才名副其实。要同步更新 docstring 里"分散在五处"那段描述（现在是**分散在两处**：`core/messages.py` 与各模块的具名异常类）与 README 里对应的表述。

### D7：`exception_handlers.py` 的分工边界写进注释

**理由**：三者都在 `app/common/` 或 `app/core/` 下，读者要读完整段 docstring 才知道分工：

- `core/exceptions.py` = **异常是什么**（类型、语义、状态码、错误码）；
- `core/messages.py` = **对用户说什么**（文案）；
- `common/error_contract.py` = **对外长什么样**（错误码、字段集合、翻译规则）；
- `common/exception_handlers.py` = **什么时候用哪一种**（运行时注册，把异常接到契约上）。

分工本身是合理的，只是没写出来。这次在两个文件的 docstring 里各写一句"我负责什么、不负责什么"，并在 `app/main.py` 的"想改什么去哪个文件"表格里把四者分开列出。

### D8：把命名规则写进 `error-handling` 规格

**理由**：本仓库的规格里已经有类似的"命名即契约"先例 —— `product-catalog` 规格里有一条 Requirement 专门约束"候选产品查询工具的入参 MUST 命名为 `premium_budget`"，理由是"模型读工具 schema 时只能看到参数名与 description"。异常类名虽然不进模型上下文，但它是**维护者读代码时的第一入口**：一个后缀不一致的异常类名，会让人误判它的严重性（见 D3）。

所以新增一条 Requirement，约束三件事：文件名为 `exceptions.py`、类名以 `Exception` 结尾、模块异常归本模块 `exceptions.py`。这样下次有人写 `class FooError`，规格会挡住它。

## Risks / Trade-offs

- **[改动面看起来不小，但全是机械重命名]** —— `INFRASTRUCTURE_EXCEPTIONS` 与三个异常类名共影响约 12 个源文件与 5 个测试文件。风险不在逻辑，在于**漏改一处导入导致启动即崩**。缓解：每处改动都跑 `.venv/bin/python -m pytest tests/ -q` 与 `.venv/bin/python -m tests.run_tests_stdlib` 双跑；`app/main.py` 的 import 检查覆盖了大部分导入链。
- **[`RerankUnavailableException` 归位到 `app/rag/exceptions.py` 会引入新的导入方向]** —— `app/rag/__init__.py` 采用 PEP 562 懒加载，`app/rag/exceptions.py` 若被 `app/rag/__init__.py` 导入，不应触发 Milvus 客户端创建。缓解：新文件只含一个纯异常类定义，**不 import 任何 `app.rag` 的其它名字**，无循环导入风险；在 `app/rag/exceptions.py` 的 docstring 里写明"本模块不得 import `app.rag` 的其它名字"。
- **[`app/rag/eval/` 的导入约束]** —— `app/rag/eval/__init__.py` 明确要求该包内模块"只 import 标准库、MUST NOT 触发 Milvus 客户端创建"。新增的 `app/rag/eval/exceptions.py` 只含一个纯异常类定义，满足该约束。
- **[`app/core/embedding.py` 与 `app/core/exceptions.py` 的依赖方向]** —— `core/exceptions.py` 现在会依赖 `core/messages.py`（它已经依赖了），而 `core/embedding.py` 依赖 `core/exceptions.py`。两者同层，无反向依赖，无循环。
- **[改类名会不会破坏日志聚合 / 监控]** —— 类名只出现在 `logger.exception(...)` 的堆栈里，不作为日志字段或错误码出现；错误码字符串全部不变。监控不受影响。
- **[`EmbeddingConfigException` 仍继承 `ValueError` 会让人困惑]** —— 名字是 `...Exception`、基类是 `ValueError`，看着别扭。接受：`ValueError` 承载的是"这是启动期配置值不合法"这层语义，与"用什么后缀命名"无关。D3 的理由是**类名后缀的一致性**，不是要改基类。
- **[三条文案搬进 `core/messages.py` 后，它变得更"胖"了]** —— 从 5 个常量变成 5 个常量 + 1 张映射表 + 2 个常量。接受：它装的是同一类东西（对客文案），而"文案唯一来源"这个属性比"文件小"更值钱；拆成 `messages.py` + `http_messages.py` 会让"文案有两处"变成"文案有三处"。
- **[`resolve_http_message` 留在 `error_contract.py`、但它要用的文案表搬到了 `core/messages.py`，会不会割裂]** —— 接受：函数是**规则**，表是**数据**，规则与数据本来就可以分居。`error_contract.py` 从 `core.messages` 导入那张表即可，依赖方向仍是 common → core，与既有分层一致。读者要改"401 显示什么"时，grep 文案串会直接命中 `core/messages.py`，不会迷路。
- **[删除 `INTERNAL_ERROR_MESSAGE` 的再导出，可能有漏改的导入点]** —— 它当时加再导出就是为了"保持既有导入路径可用"，说明确实有人这么用。缓解：全仓 grep 该常量名，逐个改为从 `app.core.messages` 导入；测试双跑 + 真实起服务验证。
- **[`error_contract.py` 这个新名字，仓库里没人用过]** —— 接受："契约"一词在 README 与 `main.py` 索引表里已经是既成叫法（"错误响应契约" / "对外错误契约"），文件名跟上已有词汇比另造新词更稳。
- **[文案搬家会不会动到对外文案的值]** —— 不会：本次只搬位置，字符串逐字保留；任务清单里单列一条验证项，回归时逐条比对响应体文案与重命名前一致。

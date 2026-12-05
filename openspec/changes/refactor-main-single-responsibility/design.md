# Design

## Context

现状见 proposal.md 的 Why。此处只补充**影响技术方案选择的几个具体约束**：

1. **`app.main` 必须在 import 时是「轻」的**。`app.main` 的模块级代码里有 `app = create_app()`，而 `create_app()` 内部会 import 三个业务 router。已确认这些 router 的 import 链是轻的（`app.modules.*.router` → `service` → `repository`/`models` → 只依赖 `sqlalchemy` / `langchain_core`），**不触碰** `app.rag`（import 即建 Milvus 客户端）与 `app.agents`（import 即建模型客户端）。真正重的依赖只在 `lifespan` 里被延迟 import。拆分后必须保持这一性质：`import app.main` 不连外部服务。
2. **`app.state.agent` / `app.state.checkpointer` 是业务模块的隐式契约**。`app/modules/chat/router.py` 通过 `request.app.state.agent` 取全局 Agent 单例。lifespan 拆到独立模块后，赋值的**时机**（启动期、yield 之前）必须一字不变，否则请求会在 `app.state.agent` 上取到 `AttributeError`。
3. **`BusinessException` / `SystemException` 定义在 `app/core/exceptions.py`，不属于本次改动范围**，但 `main.py` 里的 handler 直接消费它们的 `status_code` / `code` / `message` / `cause` 四个属性，拆分时不能改动这个读取契约。
4. **项目无自动化测试框架**（`agent-service` 下无 `tests/`、无 `pytest` 依赖），因此「行为等价」目前只能靠人工构造请求来验证。

## 分层准则（本项目的分层定义）

```
app/core/     最底层：所有层都要用的基础能力，不依赖任何项目内部包
              config(配置) logging(日志) exceptions(异常体系) llm(模型客户端)
                  ↑
app/common/   core 之上的公共层：跨业务复用的【接口层契约与基类】
              models(Base/Mixin) schemas(BaseSchema/PageResult)
                  ↑
app/infra/ app/agents/ app/rag/    第三方库封装与领域能力
                  ↑
app/modules/  业务逻辑：chat / chat_thread / product
                  ↑
app/（根）     装配层：main(组装) / lifecycle(资源) / cli(启动)
```

| 包 | 定位 | 判据 | 当前内容 |
| --- | --- | --- | --- |
| `app/core` | **最底层的基础能力** | 「所有层都要用、且**不依赖任何项目内部包**」 | `config.py`、`logging.py`、`exceptions.py`（本次移出 `llm.py`） |
| `app/common` | **core 之上的公共层**（接口层契约与基类） | 「跨业务模块复用、面向接口契约的公共组件」 | `models.py`（Base / CreateAtMixin / UpdateAtMixin）、`schemas.py`（BaseSchema / PageResult） |
| `app/infra` | 具体依赖的封装 | 「封装某个第三方库，一个库一个文件」 | `database.py`、`checkpointer.py`、`errors.py`（本次新增 `llm.py`） |
| `app/agents` / `app/rag` | 领域能力 | 「AI 编排」与「检索增强」 | — |
| `app/modules` | **业务逻辑** | 「对外提供业务接口」 | `chat` / `chat_thread` / `product` |
| `app/`（根） | **应用装配层** | 「依赖所有层，负责把它们拼起来」 | `main.py`（组装根） |

**现状与目标的一处偏差**：当前 `app/common/*` 并不 import 任何项目内部包，实际是 `core` 的**并列叶子**，而不是「core 之上」。本次变更新增 `common/exception_handlers.py`（import `core.exceptions` / `core.logging`）后，`common → core` 这条依赖链才真正成立，与分层定义对齐。

**另一处偏差：`core/llm.py`**。它封装的是 `langchain_openai` 的 `ChatOpenAI` + MiniMax 的 OpenAI 兼容协议——按上表判据，它属于 `infra`（「封装某个第三方库」）而非 `core`（「所有层都要用」）。项目自己的 `infra/errors.py` 已经确立了这条先例（"core 层不该反向依赖这些具体库，放到 core 会破坏分层"），且 `infra/checkpointer.py`（封装 langgraph-checkpoint-postgres）与它是完全同质的适配壳。本次一并归位，详见 D9。

**三条必须守住的约束**（本次重构不得破坏）：

1. `core` 继续**不 import 任何项目内部包**——它是叶子。一旦 `core` 里出现 `from app.infra...` 或 `from app.common...`，就会破坏分层甚至形成包级环。
2. `common` 可以依赖 `core`（它在 core 之上），但**不得依赖 `infra` / `agents` / `rag` / `modules`**——否则公共层会反向依赖业务层。
3. `modules` 只做业务逻辑，不放跨业务的通用机制。

## Goals / Non-Goals

**Goals:**

- `app/main.py` 只做「组装」：创建 app → 装中间件 → 注册异常处理器 → 注册路由 → 返回 app。
- 每个被抽出的模块有**单一且可命名**的职责，且**依赖方向单一**：被抽出的模块不反向依赖 `app.main`。
- 抽出后的「纯逻辑」（错误响应体构造、状态码文案映射）**不依赖 FastAPI**，可被单元测试直接调用。
- 保持**行为等价**：接口路径、状态码、响应体、错误码、日志语义、启动/关闭顺序全部不变。
- 保持**分层不倒挂**：`core` 继续不 import 任何项目内部包；`common` 只依赖 `core`；第三方 SDK 适配一律在 `infra`（本次把 `core/llm.py` 归位过去）；应用装配层（`app/` 根）负责依赖 infra / agents / rag。

**Non-Goals:**

- 不改变错误处理**策略**（哪些异常映射成什么错误码）——那是 `error-handling` spec 的事，本变更一行不改。
- 不引入依赖注入框架（`Depends` 之外的 DI 容器）、不引入插件注册表、不做多应用/多租户改造。
- 不做目录结构的整体大改（`app/modules/*` 的业务分层、`app/infra` 的分层都不动）。
- 不给业务模块（chat / chat_thread / product）做重构。
- 不改 `app/core`（最底层基础能力）的既有语义——本次只**移出** `llm.py`，不新增、不改写 config / logging / exceptions 三个文件的行为。
- 不把业务逻辑下沉到 `common`：公共层只放「跨业务复用的接口层契约与机制」。
- 不改造 `app/infra` 既有三个文件的实现（database / checkpointer / errors），只**新增** `llm.py`。
- 不追求测试覆盖率指标；本次只要求纯函数部分有单测。

## Decisions

### D1. 分层落位：core 保持最底层，公共契约进 common，业务归 modules，装配留 app 根

| 新模块 | 位置 | 理由 |
| --- | --- | --- |
| 错误响应体构造 + 状态码文案映射 | `app/common/error_responses.py` | 它是**对外错误契约**（`{"code","message"}` + 状态码文案表）——跨业务复用的公共契约，和既有的 `common/schemas.py`（BaseSchema / PageResult）同族；且依赖 `core.exceptions` 的语义，正好落在 core 之上 |
| 5 个异常处理器注册 | `app/common/exception_handlers.py` | 全局横切的 **web 公共机制**，对应 Java 的 `common/web/GlobalExceptionHandler`（Spring 全局 `@RestControllerAdvice` 的经典落点）；依赖 `common.error_responses` 与 `core.*`，是「core 之上、业务之下」的公共层 |
| 应用生命周期 | `app/lifecycle.py`（**app 根**） | 它要编排 `infra.database` / `infra.checkpointer` / `rag` / `agents.orchestrator`——位置在业务之上；放 `common` 会让公共层依赖基础设施，放 `core` 会让最底层反向依赖 infra |
| 健康检查路由 | `app/modules/health/router.py` | 它是一个**对外可见的业务接口**，与 chat / product 同构，才能享受统一的 `include_router` 注册 |
| 路由聚合表 | `app/modules/routers.py` | 聚合表属于 modules 包自身的职责，由被聚合者自己汇总 |
| 本地启动入口 | `app/cli.py` | 进程级入口，与组装无关，与 `main.py` / `lifecycle.py` 同级 |

**`app/core` 本次零新增**：config / logging / exceptions / llm 已经把「最底层基础能力」占全了，本次要拆出来的四件事没有一件属于这一层——错误契约与异常适配属于**公共层**，资源编排属于**装配层**，健康检查属于**业务层**。

**备选方案（已否决）**：把错误响应体做成 pydantic 模型 `ErrorResponse(BaseSchema)` 加进 `common/schemas.py`。技术上可行（能让 OpenAPI 文档声明统一的错误响应结构），但那会**改变对外契约**（OpenAPI schema 变化），属于新增能力而非纯重构，超出本变更范围；列为后续独立变更。

**备选方案（已否决）**：把健康检查放进 `app/core/health.py` 或 `app/common/health.py`。不采纳——它是 HTTP 业务接口，与其他 HTTP 接口同处 `modules/` 才能统一注册。

### D2. 注册方式：显式 `register_xxx(app)` 函数，不做自动发现

需要 FastAPI `app` 对象才能注册的部分（异常处理器）对外暴露 `register_exception_handlers(app: FastAPI) -> None`，由 `create_app()` 依次调用。

**CORS 不单独成文件**：它只是 6 行参数（`allow_origins` / `allow_credentials` / `allow_methods` / `allow_headers`），而「装配中间件」本就是 `create_app()` 的职责——`create_app()` 里直接 `app.add_middleware(CORSMiddleware, ...)`，白名单取自 `settings.app.cors_origins`。为 6 行代码单开一个 `app/core/middleware.py` 属于过度拆分；将来真要加限流 / 请求 ID 中间件时再抽也不迟。

**备选方案**：
- *装饰器自动注册*（导入即注册到全局列表）→ 需要全局可变状态，测试之间会互相污染，且 import 顺序决定注册顺序，不可读。**不采纳**。
- *FastAPI 的 `include_router` 之外再包一层自研插件体系* → 过度设计。**不采纳**。

### D3. 路由聚合表放在 `app/modules/routers.py`，而不是 `main.py`

```python
# app/modules/routers.py
ROUTERS = (chat_router, chat_thread_router, product_router, health_router)
```

`main.py` 只写 `for router in ROUTERS: app.include_router(router)`。这样**新增业务模块时只需要改 `app/modules/routers.py` 一个文件**，`main.py` 永远不用动——这正是本次重构想消除的耦合。

**备选方案**：在 `main.py` 里逐个 `include_router`（显式、可读性最好）。**不采纳**，因为它没有解决「每加模块就改入口文件」的原始痛点；4 个模块的显式列表已经够短，聚合表同样一眼可见。

**注意**：`app/modules/routers.py` 在 import 时会拉起全部业务 router 的 import 链——已确认这条链是轻的（见 Context 第 1 条），不引入 Milvus / 模型客户端连接。

### D4. `error_responses.py` 保持纯函数，不 import FastAPI / Starlette

原来 `_http_exception_message(exc: HTTPException)` 直接吃 Starlette 异常对象。为了让它可单测，改成吃**原始数据**：

```python
def resolve_http_message(status_code: int, detail: Any) -> str: ...
def build_error_body(code: str, message: str) -> dict[str, str]: ...
```

`HTTPException` 的解包（取 `exc.detail` / `exc.status_code`）留在 `exception_handlers.py` 里做。

**关键等价性约束**：原实现依赖 Starlette 在 `detail` 为空时自动填入的英文短语（`http.client.responses` 里的标准短语），通过「`detail == 默认短语`」来识别「这不是业务代码写的文案」。拆开后 `resolve_http_message` 内部仍需 `from http.client import responses as HTTP_STATUS_PHRASES` 做同样的比对，**否则 404/405 会把英文 "Not Found" 透到中文界面上**——这是本变更最容易踩的坑。

### D5. 跨域白名单入配置，但默认值保持不变

新增 `AppSettings.cors_origins: list[str]`，环境变量 `CORS_ORIGINS`，默认值 `["http://localhost:5173", "http://127.0.0.1:5173"]`（与当前硬编码完全一致）。

**技术细节（易踩坑）**：pydantic-settings 对 `list[str]` 这类复杂类型的环境变量值默认按 **JSON** 解析，`CORS_ORIGINS=http://a,http://b` 会直接抛 `SettingsError`。解决方案是给字段加 `NoDecode` 注解（pydantic-settings ≥ 2.3 提供，当前锁定 2.14，满足），再用 `field_validator(mode="before")` 手动按逗号切分并 `strip`。

**备选方案**：配置项存成 `str`，切分逻辑放在 `middleware.py` 里做。**不采纳**——配置解析属于配置层的职责，放 middleware 会让「配置长什么样」这件事分散在两处。

### D6. 删除 `AppSettings.debug` 死字段，而不是把它接成开关

该字段定义了 `default=True`，但 `main.py` 里是硬编码 `debug=False`，且带着明确的注释说明「FastAPI 的 debug 开关会把完整 traceback 直接回给浏览器，必须关掉」。

**备选方案**：保留字段并接线（`debug=settings.app.debug`，同时把默认值改成 `False`）。**不采纳**——一个「默认关闭但随时可被环境变量打开」的 traceback 泄漏开关，对一个保险业务的服务没有价值；安全默认值应该是「代码里根本没有这个开关」。**不采纳**的理由是：把安全策略交给环境变量，等于把安全策略交给部署环境。

### D7. 启动入口：`app/cli.py` 提供 `run()`，`main.py` 保留 `__main__` 委托

`app/cli.py` 负责 uvicorn 启动参数（host / port / Windows 下 `SelectorEventLoop` 兼容）。`app/main.py` 末尾保留：

```python
if __name__ == "__main__":
    from app.cli import run
    run()
```

这样 `python -m app.main` 与 `python -m app.cli` 都可用，uvicorn 使用的 `app.main:app` 导入路径也不变。

### D8. 引入最小 pytest 测试集，只覆盖纯函数

新增 `[dependency-groups] dev = ["pytest", "pytest-asyncio"]`（uv 的 dev 依赖组，不进生产依赖），新建 `agent-service/tests/`，只测 `app/common/error_responses.py` 的文案映射与响应体构造（无需启动服务、无需外部依赖）。

**理由**：本次重构的核心主张之一是「异常处理逻辑从闭包变成了可单测的纯函数」，不配测试这个主张就落不了地；而纯函数测试是零基础设施成本的（不需要起 app、不需要连 Milvus/Postgres）。

**备选方案**：不引入任何测试依赖，全部手工验证。**代价**：文案映射这类「分支多、错了不易发现」的逻辑没有回归网。**不采纳**，但如果评审认为不应该为一次重构引入测试框架，**唯一需要删除的是本条对应的 task**，其余任务不受影响。

### D9. `core/llm.py` 归位到 `infra/llm.py`，并收编 embedding 构造

**决策**：`app/core/llm.py` → `app/infra/llm.py`；同时把散落在 `app/rag/__init__.py` 的 embedding 构造收编为同文件的 `build_embedding_model()`。

**理由（三条）**：

1. **按项目自己的 infra 判据**：infra = 「封装某个第三方库，一个库一个文件」。`llm.py` 封装的是 `langchain_openai` 的 `ChatOpenAI` + MiniMax 的 OpenAI 兼容协议；`infra/checkpointer.py` 封装 `langgraph-checkpoint-postgres` + psycopg 连接池——两者是完全同质的「AI 生态第三方 SDK 适配壳」，却分处两个包。
2. **core 的判据它不满足**：core = 「所有层都要用」。`build_chat_model` 的调用方只有 `agents`（intent_router / chitchat / insurance_advisor）与 `rag`（pipeline）——infra、modules、common 都不碰模型客户端。`core` 里另外三个文件（config / logging / exceptions）全部满足「所有层都要用」，只有它是个例外。
3. **项目已有先例**：`infra/errors.py` 的模块注释明确写着"core 层不该反向依赖这些具体库，放到 core 会破坏分层"——同一条规则对 `llm.py` 同样成立。

**收益**：移走后 `app/core` 只剩 `config.py` / `logging.py` / `exceptions.py`，三者**零内部包依赖、零第三方 AI SDK 依赖**——是名副其实的最底层叶子。`app/infra` 则收齐了四个第三方封装：`database`（SQLAlchemy+asyncpg）、`checkpointer`（psycopg+langgraph）、`errors`（基础设施异常分类）、`llm`（langchain_openai+MiniMax）。

**顺带收口 embedding**：embedding 构造原本硬编码在 `app/rag/__init__.py`（`OllamaEmbeddings(model="qwen3-embedding:0.6b", dimensions=1024)`），与 `build_chat_model` 属同一类事情却散在两处。收编后模型名与维度进 `RAGSettings`（`EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS`），**默认值与现状完全一致**，行为等价。

**备选方案**：
- *留在 core，把 core 的语义改成「基础能力（含 AI 客户端）」* → **不采纳**。这会让 core 变成杂物袋，并且让「core 里放什么」的判据从"所有层都要用"退化成"看起来像底层"。
- *新建 `app/llm/` 专门包* → **不采纳**。23 行代码不值得一个包，而且它就是 infra 的语义。
- *移进 `app/agents/`* → **不采纳**。`rag` 也要用它，会造成 `rag → agents` 的反向依赖（agents 是编排层，rag 是被编排的资源层）。

**依赖方向校验**：移位后新增的依赖边是 `agents → infra.llm` 与 `rag → infra.llm`——两者都在 infra 之上，方向正确、无环。`infra.llm → core.config` 沿用既有 `infra → core` 方向。

## Risks / Trade-offs

- **[重构漂移：handler 的注册顺序或响应体发生细微变化]** → 缓解：把 5 个 handler 的实现**原样搬运**（只改 import 路径与闭包→模块级函数），并在任务清单里逐条列出「行为等价核对项」（状态码、响应体字段、日志级别与文案）；纯函数部分用单测锁死。
- **[新模块放错层，破坏既有分层]** → 缓解：任务里加机器可查的分层断言——① `grep -rn "from app\." agent-service/app/core/` 无匹配（core 是叶子，移出 `llm.py` 后连内部包引用都没有）；② `grep -rn "from app\.\(infra\|agents\|rag\|modules\)" agent-service/app/common/` 无匹配（公共层不得反向依赖业务与基础设施）；③ `grep -rn "from app\.core" agent-service/app/infra/` 有匹配、`grep -rn "from app\.\(infra\|agents\|rag\|modules\)" agent-service/app/core/` 无匹配。
- **[移动 `llm.py` 时漏改 import 路径]** → 缓解：`grep -rn "from app.core.llm" agent-service/app` 必须无匹配；启动服务时 agents 与 rag 都要能正常初始化（`app.agents.insurance_advisor` / `app.rag.pipeline` 的初始化日志都出现）。
- **[embedding 收编时改了模型名或维度，导致向量维度对不上]** → 缓解：默认值必须与原硬编码值逐字一致（`qwen3-embedding:0.6b` / `1024`），且收编前后 Milvus collection 不重建（维度不变，向量库无需迁移）。
- **[`resolve_http_message` 漏掉 Starlette 默认英文短语的比对]** → 缓解：把「404 不返回 `Not Found`」「405 不返回 `Method Not Allowed`」写成显式的验收场景，单测直接断言。
- **[`CORS_ORIGINS` 解析失败导致服务启动即崩]** → 缓解：字段带默认值，`.env` 不写也能起；解析异常在 `settings` 构造时抛错（fail-fast，且有明确报错信息）；`.env.example` 补充样例。
- **[`app.state.agent` 赋值时机被改坏]** → 缓解：lifespan 的 `yield` 之前完成赋值这一约束写进任务清单；启动日志顺序（启动中 → 启动完成 → 关闭中）作为验收项。
- **[引入 pytest 依赖]** → 缓解：放进 uv 的 dev 依赖组，不进生产依赖；`tests/` 目录不参与运行时导入路径。
- **[OpenAPI 文档中健康检查的 tag 变化]** → 缓解：路径与响应体不变，只影响 `/docs` 的分组展示，不影响任何调用方。
- **[拆分后文件数量增加，新人不确定改哪个文件]** → 缓解：`app/main.py` 顶部的模块 docstring 改为一张「各关注点该去哪个文件改」的导航表。
- **[`skip_specs: true` 意味着本次变更没有 spec 层面的验收标准]** → 缓解：把所有可观测行为写成 tasks.md 里的「行为等价核对项」，等价于把验收清单落在任务里。

## Migration Plan

纯代码重构，无数据迁移、无接口迁移、无配置强制变更。

1. 按 tasks.md 顺序逐个新建模块并迁移代码（每一步保持仓库可运行）。
2. 每迁移完一个关注点，跑一次手工核对（健康检查 + 一条业务接口 + 一条错误路径）。
3. 全部迁移完成后，跑一次全量核对并整理为单个提交（`refactor(agent-service): 拆分 main.py 职责`）。
4. **回滚**：单提交 revert 即可，无外部副作用。

## Open Questions

（无：所有影响方案与任务拆解的决策均已在 D1–D9 中定稿。）

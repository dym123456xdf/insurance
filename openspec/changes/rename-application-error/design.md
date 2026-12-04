# Design

## Context

当前 `agent-service` 的异常体系只有一个文件里的两个类（见 `agent-service/app/core/exceptions.py`）：

- `ApplicationError`（基类）：默认 `status_code=500`、`code="APPLICATION_ERROR"`、`message="服务器内部错误"`。
- `ModelCallError(ApplicationError)`：上游模型服务异常，`status_code=502`、`code="MODEL_CALL_FAILED"`，额外带 `cause` 字段。

业务侧的 `ChatThreadNotFoundException` 在 `agent-service/app/modules/chat_thread/exceptions.py`，继承同一个基类，`status_code=400`、`code="CHAT_THREAD_NOT_FOUND"`。

`agent-service/app/main.py` 里通过 `@app.exception_handler(ApplicationError)` 把整族业务异常统一翻译成 `{"code": ..., "message": ...}` 的 JSON 响应。

> 实施过程中的修正：`ModelCallError` 原先挂在 `ApplicationError` 之下，属于用继承表达"同一种异常"，掩盖了两者归因不同的事实。实施时改为与 `BusinessException` 并列，并进一步把 `ModelCallError` 泛化成 `SystemException`（见决策 3），为它在 `main.py` 补了独立的 handler。

引用面很小：全仓库（排除 `.venv` 与 `.git`）只有 3 个文件引用 `ApplicationError`，没有跨服务的调用方、没有对外导出的 SDK 接口、`frontend` 也没有按错误码字符串做分支。因此这次改名的影响面是封闭且可控的。改动动机见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 基类名 `BusinessException` 与其承载的语义（业务规则不满足）一致，类名、默认错误码、异常处理器函数名三者自洽。
- 一次性把仓库内所有引用改干净，不留新旧两套名字并存。
- 严格保持对外可观察行为不变：HTTP 状态码、响应体结构、各子类的 `code` 取值都不变。

**Non-Goals:**

- 不调整异常层级结构（`ModelCallError` 仍继承业务异常基类，不新设独立的顶层异常）。
- 不改各子类的 `status_code` / `code` / `message` 取值。
- 不改动 `main.py` 中异常处理器的注册位置、响应体格式与日志字段。
- 不引入 `ApplicationError` 兼容别名。
- 不为这次重构补自动化测试（`agent-service` 当前没有测试框架与测试目录，属于另立议题）。

## Decisions

### 决策 1：基类直接改名，不保留兼容别名

把 `ApplicationError` 重命名为 `BusinessException`，不做 `ApplicationError = BusinessException` 的别名兜底。

- 理由：仓库内引用仅 3 处，全部在本次改动范围内；别名没有任何外部消费方保护它，却会让"到底哪个是正式名字"这件事持续含糊。一次性改干净更符合"重构就应该留下可读代码"的原则。
- 备选方案：保留别名过渡。适用于有外部包依赖本项目的情况，但本项目 `agent-service` 是自包含的后端服务，无对外发布，收益为零、成本为长期认知负担，放弃。
- 备选方案：新建 `BusinessException` 并让 `ApplicationError` 作为其子类保留（"软过渡"）。这样 `except ApplicationError` 仍能捕获新异常，但会制造两个语义完全相同的基类，且与"不保留别名"的诉求相悖，放弃。

### 决策 2：默认错误码同步改为 `BUSINESS_EXCEPTION`

基类的默认 `code` 由 `APPLICATION_ERROR` 改为 `BUSINESS_EXCEPTION`。

- 理由：错误码是对外暴露的字符串契约，同步改名才能让"类名 / 错误码 / 处理函数名"读起来是同一件事；否则会出现"抛 `BusinessException` 但返回 `APPLICATION_ERROR`"的割裂感。
- 兼容性核对：默认错误码只有在某个异常子类**没有**覆写 `code` 时才会出现在响应里。当前仓库中两个在用的子类（`ModelCallError`、`ChatThreadNotFoundException`）都显式覆写了 `code`，因此实际响应体中不会出现该默认值，对前端没有任何影响。前端源码中也不存在对该错误码字符串的引用。
- 备选方案：保留 `APPLICATION_ERROR` 不变。可以把"对外契约零变化"做到极致，但与决策 1"一次性改干净"的精神不一致，放弃。

### 决策 3：`SystemException` 与 `BusinessException` 是并列关系，不建立继承

`SystemException` 直接继承 `Exception`，不继承 `BusinessException`。两者是**语义上的两种并列类型**：

- 业务异常 → 责任在**用户**（输入/操作有问题），前端提示用户改；
- 系统异常 → 责任在**我依赖的组件**（上游模型挂了、数据库宕机、第三方库炸了），前端提示用户重试。

- 理由：继承表达的是"is-a"关系，而这两者之间没有。系统异常不是"业务异常的一种"，把两者挂成父子会让 `except BusinessException` 同时捕获到基础设施故障，掩盖错误的归因，也让人误以为可以统一用一种提示语。
- 命名选择：`ModelCallError` 太具体——真实生产环境里"上游模型挂了""DB 宕机""第三方库炸了"本质是同一类问题（不是用户的错，是我依赖的东西坏了），用一个具体名字当通用出口会导致每加一种依赖就多一个类。统一抽象为 `SystemException`（系统异常），对应 Java 里 `BizException` vs `SysException` 的分野。
- 命名细节：以 `Exception` 结尾，一眼能看出是异常类而不是普通对象；也避开了与 Python 内置异常 `SystemError` 同名带来的遮蔽风险（内置 `SystemError` 是解释器级错误，语义完全无关）。
- 代价：不能再靠"一个基类 + 一个 handler"覆盖全部可对外异常。`main.py` 需要为两种异常各注册一个 handler，响应体结构由一个共享的 `_error_response()` 函数保证一致。
- 备选方案：抽一个共同的技术基类（如 `AppError`）承载 `status_code`/`code`/`message`，两者并列继承它。语义上更整齐，但会引入第三个名字——而这次改名的初衷就是去掉 `ApplicationError` 这种"应用级"含义含混的命名，再加一个含混的基类名收益不大，故不采用。
- 附带约束：`SystemException.message` 固定为对外文案、**不允许被覆盖**（`__init__` 只接受 `cause`），内部原因只放 `cause`。原因见 proposal 的 Impact 一节。

### 决策 4：异常处理器函数同步改名

`main.py` 中的 `handle_application_error` 改名为 `handle_business_exception`，注释中"把 ApplicationError 翻译成规范的错误响应"同步更新。

- 理由：函数名直接暴露在 FastAPI 注册的处理器上，与基类名保持一致才能让读者一眼确认"注册的是哪个基类"。
- 注意：函数名是内部实现细节，`@app.exception_handler(...)` 装饰器注册的是异常类而非函数名，改名不影响任何对外路由。

### 决策 5：`SystemException.message` 固定为对外文案，内部原因只走 `cause`

`SystemException.__init__` 不再接受 `message` 参数，只保留 `cause`；抛出点由 `SystemError(f"...{e}", cause=e)` 改为 `SystemException(cause=e)`。

- 理由：`message` 会原样出现在错误响应体里并发到浏览器。原先把第三方服务的原始报错（如 401 鉴权详情）拼进 `message`，一旦该异常经 `main.py` 的统一出口返回，就会把上游细节（含可能的密钥、URL）泄漏给客户端。改成"文案固定 + 原因走 `cause`"后，泄漏通道在构造期就被堵死。
- 代价：无法为不同调用场景定制客户端文案。实际不需要——所有系统异常对用户都是同一句"服务暂时不可用，请稍后重试"，区分环节只对日志有意义。
- 与既有做法一致：`app/modules/chat/service.py` 的 SSE 分支本来就是用固定的 `SERVICE_ERROR_MESSAGE` 而非 `e.message` 回给前端，本次只是把这个约定下沉到异常类本身。

### 决策 6：DB 层异常在 `get_session` 收敛，全局再兜一层 `Exception`

两处收口，配合关闭 Starlette 的 debug 模式，保证"错误详情只进服务端日志"：

1. **DB 层收敛**：在 `app/infra/database.py` 的 `get_session()` 依赖里包一层 `except SQLAlchemyError → SystemException`。
   - 理由：FastAPI 的依赖注入在 `yield` 之后，路由函数里抛出的异常会被抛回生成器，所以在 `yield` 外包一层 try/except 就能覆盖本次请求里**所有**数据库层面的失败（查询报错、提交失败、连接池耗尽、DB 宕机），一个 choke point 收口，不用在每个 repository 方法里重复写 try/except。
   - 只捕获 `SQLAlchemyError`：它精确代表"数据库出错了"。业务异常、系统异常本身不是数据库错误；代码 bug（`TypeError` 之类）也不该被翻译成"服务暂时不可用"，它们各有各的路径。
   - 备选方案：在每个 repository 方法里逐个包 try/except。改动分散、容易漏，且 commit 失败发生在 service 层的事务块里，repository 根本包不到。
2. **全局兜底**：`main.py` 注册 `@app.exception_handler(Exception)`，任何没被上面两类接住的异常统一返回 500 + `{"code": "INTERNAL_ERROR", "message": "服务器内部错误，请稍后重试"}`，完整堆栈写进服务端日志。
3. **关闭 debug 模式**：`FastAPI(debug=False)`。
   - 关键原因：Starlette 的 `ServerErrorMiddleware` 在 `debug=True` 时会**绕过**注册的 `Exception` handler，直接返回自己的 traceback 页面。也就是说，光注册 catch-all 是不够的，必须同时关掉 debug。
   - FastAPI 的 `debug` 开关只有这一个作用（`applications.py` 里仅用于给 Starlette 的两个中间件传参），所以关掉它不影响别的行为。
   - 连带影响：`APP_DEBUG` 配置项失去意义，从 `AppSettings`、`.env`、`.env.example` 中移除（settings 配了 `extra="ignore"`，残留的 `APP_DEBUG` 不会报错）。
   - 备选方案：保留 `APP_DEBUG` 开关、默认值改 `False`。仍可被人误开，一旦打开 traceback 就会重新外泄，且 catch-all 会静默失效。固定 `debug=False` 的保证更强。
3. **不受影响的路径**：FastAPI 自带的 `HTTPException`（404/405）和 `RequestValidationError`（422）由内层 `ExceptionMiddleware` 各自处理，走不到兜底 handler，行为保持原样。

## Risks / Trade-offs

- [默认错误码从 `APPLICATION_ERROR` 变为 `BUSINESS_EXCEPTION`，属于对外响应体的字符串变更] → 已核对：当前两个在用的异常子类都覆写了 `code`，该默认值不会出现在任何实际响应中；前端无按错误码分支的逻辑。若后续新增异常子类直接继承基类默认值，响应中的 `code` 将是 `BUSINESS_EXCEPTION`，这是本次期望的语义。
- [遗漏某处引用导致运行期 `NameError` / `ImportError`] → 仓库内引用面已用全量 grep 确认只有 3 个文件；实施阶段以"全仓 grep `ApplicationError` 零命中 + 应用可正常导入启动"作为验证关卡。
- [未保留兼容别名，若有仓库外的脚本/分支引用旧名会失败] → 本项目后端为自包含服务，无对外发布渠道，已确认仓库外无引用；若确有遗漏，影响是显式的 `ImportError`（启动即失败），而非静默行为差异，容易发现。
- [不做自动化测试，重构正确性依赖人工验证] → 改动为纯标识符替换，且 `agent-service` 当前本就没有测试体系；本次以导入检查 + 实际触发一条业务异常路径（会话不存在）作为验收，避免为一个命名重构单独引入测试框架。
- [类名 `BusinessException` 未完全覆盖 `ModelCallError` 的语义（见决策 3）] → 接受该拉伸；`ModelCallError` 的文档字符串已明确说明它与"业务异常"的区别，语义边界不会丢失。

## Migration Plan

1. 改动集中在 3 个 Python 文件，无数据库迁移、无配置变更、无 API 契约破坏。
2. 部署时随常规版本发布即可，无需灰度或双写。
3. 回滚策略：直接 revert 本次改动即可恢复 `ApplicationError`；因不保留别名且无外部消费方，回滚不存在兼容残留问题。

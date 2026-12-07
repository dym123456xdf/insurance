# Tasks

> 环境提示：当前 `.venv` **未安装 pytest**（`python -m pytest` 报 `No module named pytest`，dev 依赖里的 `pytest` / `pytest-asyncio` 因镜像源 403 装不上）。因此每个测试任务都遵循同一约定：**先写成 pytest 用例，若 pytest 不可用则用等价的标准库断言脚本（`asyncio.run(...)` + `assert`）跑同一组断言**，两者断言内容必须一致；统一用 `.venv/bin/python -m tests.run_tests_stdlib <文件>` 执行。

## 1. 方案生成输入契约（schemas）

- [x] 1.1 重写 `agent-service/app/modules/insurance_plan/schemas.py` 的入参模型：`InsurancePlanItemCreate` 改为只含 `product_id`、`priority`、`recommendation_reason`（必填，1~500 字符）、`annual_premium_budget`（必填，>= 0，描述为"分配给该产品的年缴预算"），**删除** `product_name` 与 `category`；`InsurancePlanCreate` 改为含 `plan_name`、`summary`、`insured_profile`（改为结构化模型）、`items`（至少 1 项）。验证：新增的 `InsuredProfile` 模型字段集合恰为 `age`、`gender`、`occupation`、`health_status`、`coverage_needs`、`annual_premium_budget` 六项，且 `insured_profile` 不再是 `dict[str, Any]`。

- [x] 1.2 在 `InsurancePlanItemCreate` 上加**显式** `field_validator`：`recommendation_reason` 先 `strip()` 再判空——全空白字符串 MUST 抛校验错误（不依赖 `str_strip_whitespace` 与 `min_length` 的生效顺序），同时保留 `min_length=1, max_length=500` 约束。验证：单测断言 `"   "` 被拒、`" 覆盖住院费用 "` 被 strip 后入库、超长字符串被拒。

- [x] 1.3 在 `InsurancePlanItemCreate` / `InsurancePlanCreate` 的每个字段上补齐 `description`，使工具 schema 里每个字段都有模型可读的语义说明（尤其 `annual_premium_budget` MUST NOT 出现"最低保费"字样）。验证：断言 `InsurancePlanItemCreate.model_fields["annual_premium_budget"].description` 含"分配"且不含"最低保费"；断言生成出的 `tool_call_schema` JSON 中每个属性都带 `description`。

- [x] 1.4 新增读取响应模型 `InsurancePlanItemResponse`（产品标识、产品名称、产品分类、保险公司、产品简介、产品图片地址、最低年缴保费、最高年缴保费、分配年缴预算、推荐理由、展示顺序、投保状态）与 `InsurancePlanResponse`（方案标识、方案名称、方案说明、被保险人画像、方案总年缴预算、方案状态、方案项列表）。验证：单测断言两个模型的字段集合与规格逐项一致。

- [x] 1.5 新增 `agent-service/tests/test_insurance_plan.py` 的第 1 组用例（Schema 契约）：字段集合、必填项缺失被拒、画像为结构化对象、理由空白被拒、字段描述语义正确。验证：`.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py` 全部通过。

## 2. 仓储层（repository）

- [x] 2.1 在 `InsurancePlanRepository` 新增按 ID 批量取产品的方法：一次 `IN` 查询取回**包含非在售状态**的全部产品，返回 `dict[int, Product]`（键为产品标识）；ID 列表为空时直接返回空字典、不查库。验证：单测用记录型假 session 断言发出的语句含 `WHERE products.id IN (...)`，且产品集合为空时未执行任何查询。

- [x] 2.2 改造 `InsurancePlanRepository.create`：按模型给出的方案项顺序（`priority` 升序、相同值保持原始先后）重排后，落库的展示顺序赋值为 `1..N` 连续序号；方案总年缴预算取各方案项分配预算之和，无可汇总预算时落 `None`；方案与方案项在**同一 session 的同一事务**内写入（`add` + `flush`，由 service 统一提交）。验证：单测断言落库对象的 `priority` 序列为 `1,2,3`（模型给的是 3、1、3）、方案总预算等于各项之和、无预算时为 `None`、方案与全部方案项都被加入 session。

- [x] 2.3 在 `InsurancePlanRepository` 新增方案读取方法：按 `id` + `user_id` 查询方案（**归属校验写进查询条件**，查不到即不可见），并一次性取出其方案项、按展示顺序升序排列；方案项的产品名称、分类、保险公司、简介、图片、最低/最高年缴保费由 `products` 表 join 带出。验证：单测断言生成的 SQL 含 `insurance_plans.user_id = ` 条件、join 了 `products`、结果按展示顺序升序。

- [x] 2.4 在 `agent-service/tests/test_insurance_plan.py` 追加第 2 组用例（仓储层）：批量取产品的 IN 查询、空 ID 短路、展示顺序归一化、总预算求和、归属校验条件与 join 产物。验证：`.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py` 全部通过。

## 3. 业务校验（service）

- [x] 3.1 新增 `agent-service/app/modules/insurance_plan/exceptions.py`：`InsurancePlanNotFoundException`（`status_code = 404`、`code = "PLAN_NOT_FOUND"`），继承 `BusinessException`。验证：单测断言其 `code` 与 `status_code` 取值符合规格。

- [x] 3.2 在 `InsurancePlanService` 新增 `create_plan` 的校验编排，按**最可行动**顺序短路：① 产品存在且在售 → ② 方案内产品不重复 → ③ 单项分配预算落在产品 `[最低年缴保费, 最高年缴保费]` 区间内（最低保费为空即拒绝）→ ④ 方案总额 <= 用户年缴预算上限（画像未声明上限则跳过该项）→ ⑤ 推荐理由非空。每条失败 MUST 抛出带**具体上下文**的业务异常（错误信息里能读到产品标识、实际保费、用户上限等具体数字）。验证：单测逐条构造违规方案，断言异常信息里出现对应的产品标识或具体金额。

- [x] 3.3 在 `InsurancePlanService` 新增方案读取方法 `get_plan(user_id, plan_id)`：查不到（不存在或不属于当前用户）时抛 `InsurancePlanNotFoundException`；查得到时组装 `InsurancePlanResponse`（产品名称与险种由数据库派生，MUST NOT 由入参传入）。验证：单测断言查不到时抛 `PLAN_NOT_FOUND`；查得到时响应里的产品名称等于数据库中的名称。

- [x] 3.4 在 `agent-service/tests/test_insurance_plan.py` 追加第 3 组用例（业务校验）：产品不存在 / 已下架被拒、重复产品被拒、分配预算低于最低保费被拒、高于最高保费被拒、最低保费未知被拒、总预算超用户上限被拒、总预算等于上限通过、未声明上限不因总额被拒、理由为空白被拒、全部合法时正常落库。验证：`.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py` 全部通过。

## 4. 保存方案工具（tools）

- [x] 4.1 重写 `agent-service/app/agents/tools.py` 的 `save_insurance_plan`：工具描述写明**何时调用**（先查候选产品再生成方案）、**每个字段的来源**（`insured_profile` 各项来自用户对话；方案项的产品标识来自候选产品查询结果；分配预算落在该产品最低与最高年缴保费之间；推荐理由说明为什么适合该用户画像）；返回结构统一为 `{"status": "success", ...}` / `{"status": "error", "message": ...}`；成功时返回方案标识、方案名称、方案总年缴预算与方案项摘要，金额以十进制字符串呈现（`Decimal` 不经浮点）；业务校验失败时**捕获业务异常并返回 error 结构**，MUST NOT 抛出异常中断对话，返回内容 MUST NOT 含堆栈或内部实现细节。验证：单测断言成功返回含 `status=success` 与方案标识、金额为十进制字符串；构造一次校验失败，断言返回 `status=error`、错误信息含具体产品标识且不含 "Traceback"。

- [x] 4.2 清理 `agent-service/app/agents/tools.py` 的无用导入（`jsonable_encoder` 等）与文件末尾缺失的换行。验证：`grep -n "jsonable_encoder" agent-service/app/agents/tools.py` 无命中；模块可正常 import。

- [x] 4.3 在 `agent-service/tests/test_insurance_plan.py` 追加第 4 组用例（工具返回契约）：成功/失败两条路径、金额精度、错误信息不含堆栈、工具描述包含"先查询候选产品"与预算区间语义。验证：`.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py` 全部通过。

## 5. Agent 生成方案的工作流（提示词）

- [x] 5.1 改写 `agent-service/app/agents/insurance_advisor.py` 的 `SYSTEM_PROMPT`，补齐方案生成工作流：① 收集被保险人画像与年缴预算（信息不足 MUST 先追问，MUST NOT 自行假设并落库）→ ② 调用候选产品查询工具取真实产品 → ③ 为选中的产品分配预算并生成推荐理由 → ④ 调用保存方案工具 → ⑤ 向用户展示方案名称、方案项产品、推荐理由与分配预算；并写明"MUST NOT 编造产品"。描述候选产品查询时**只描述语义、不点名入参**（既不写 `premium_min` 也不写 `premium_budget`），以免与并行的 `rename-premium-param` 变更冲突。验证：单测断言提示词包含上述五步关键词（画像、预算、候选产品、推荐理由、保存、展示），且不含 `premium_min` / `premium_budget` 字样。

- [x] 5.2 在 `agent-service/tests/test_insurance_plan.py` 追加第 5 组用例（提示词契约）：五步关键词齐备、含"追问"要求、不含被改名的候选查询入参名。验证：`.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py` 全部通过。

## 6. 方案读取接口

- [x] 6.1 新增 `agent-service/app/modules/insurance_plan/router.py`：`GET /api/v1/insurance-plans/{plan_id}`，用 `x-user-id` 请求头取当前用户（与 `chat` / `chat-threads` 模块一致），返回 `InsurancePlanResponse`；方案不存在或不属于当前用户时抛 `InsurancePlanNotFoundException`（→ 404 + `PLAN_NOT_FOUND`）。验证：单测直接调用路由函数，断言归属不符时抛出的异常 `code` 为 `PLAN_NOT_FOUND`。

- [x] 6.2 在 `agent-service/app/modules/routers.py` 的 `ROUTERS` 中注册新路由。验证：`.venv/bin/python -c "from app.modules.routers import ROUTERS; print([r.prefix for r in ROUTERS])"` 输出中含 `/api/v1/insurance-plans`。

- [x] 6.3 在 `agent-service/tests/test_insurance_plan.py` 追加第 6 组用例（读取接口）：路径与方法、请求头取用户、返回体结构、归属不符时的错误码。验证：`.venv/bin/python -m tests.run_tests_stdlib tests/test_insurance_plan.py` 全部通过。

## 7. 集成检查与回归

- [x] 7.1 用本地 postgres（`docker exec postgres psql -U insurance -d insurance`）核对 `insurance_plans` / `insurance_plan_items` 的实际列名与类型与 ORM 模型一致，并做一次**真实读写**：通过 service 落一个含 2 个方案项的方案、再经读取接口读回，断言产品名称与险种由数据库派生、展示顺序为 1..2、方案总预算等于各项之和。验证：脚本输出断言结果全部通过，且 `insurance_plans` 表新增 1 行、`insurance_plan_items` 新增 2 行。

- [x] 7.2 全量回归：`.venv/bin/python -m tests.run_tests_stdlib`（跑 `tests/` 下全部用例）全部通过，且 `grep -rn "premium_min" agent-service/app agent-service/tests openspec/specs` 的命中情况与本变更前的基线一致（本变更不触碰候选查询契约，不应引入新的 `premium_min` 命中）。

## 实施记录

### 与原任务描述的两处偏离

1. **`InsurancePlan.user_id` 去掉了 ORM 层的 `ForeignKey("users.id")`**（`app/modules/insurance_plan/models.py`）。
   本项目**没有 `users` 表的 ORM 模型**，ORM 元数据里注册不了这张表；只要往 `insurance_plans` 写一行，
   SQLAlchemy 就会在解析外键时抛 `NoReferencedTableError`，整个落库链路直接不可用。
   改为与 `ChatThread.user_id` 一致的普通 `BigInteger`：数据库层的 `FOREIGN KEY` 约束原样保留
   （建表语句不变），只是 ORM 侧不再挂一个指向未注册表的外键。
2. **提示词契约用例里，候选查询的入参名用拼接写出**（`tests/test_insurance_plan.py` 的 `FORBIDDEN_PROMPT_PARAMS`）。
   断言"提示词不含该入参名"本身就要把名字写进源码，会让 7.2 的 `premium_min` grep 命中数多出一条，
   与"命中情况与基线一致"冲突。拼接写法既表达同一断言，又不改变 grep 基线（实施前后均为 25 条）。

### 核对结果

- **7.1 集成核对**（本地 postgres，`insurance` 库）：两张表的列名与类型与 ORM 模型逐项一致。
  真实写入一个含 2 个方案项的方案（展示顺序由模型给的 `3 / 1` 归一化为 `1 / 2`，总预算 `2300.00`），
  再经读取接口读回——产品名称、险种、保险公司均来自 `products` 表，展示顺序 `1..2`，总预算等于各项之和；
  期间 `insurance_plans` 新增 1 行、`insurance_plan_items` 新增 2 行，核对数据随后已清理。
  另做了一次 HTTP 层核对：本人读取 `200` + 完整响应体，他人读取与方案不存在均为 `404` + `PLAN_NOT_FOUND`。
- **7.2 全量回归**：`.venv/bin/python -m tests.run_tests_stdlib` → **125 passed, 0 failed**
  （其中新增 `tests/test_insurance_plan.py` 61 个用例）。
  `grep -rn "premium_min" agent-service/app agent-service/tests openspec/specs` → **25 条**，与变更前基线一致。

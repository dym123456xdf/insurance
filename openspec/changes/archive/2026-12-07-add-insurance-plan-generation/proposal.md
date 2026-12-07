# Proposal

## Why

候选产品查询工具已经能把**真实产品数据**交给 Agent，但「产品数据到手 → 生成方案 → 方案落库」这一段目前是断的：

- **入参没有语义**。`save_insurance_plan` 的工具 schema 里，`insured_profile` 是个 `additionalProperties: true` 的空壳对象，模型不知道该往里填什么；`product_name` / `category` 是必填项却**不落库**（模型白填，还可能编错）；`recommendation_reason` 与 `annual_premium_budget` 都是可选——而"生成推荐理由、分配预算"恰恰是本能力的主线。
- **落库前没有任何校验**。模型可以凭空给出不存在的 `product_id`（撞外键报 500）、可以给一款最低年缴保费 5000 元的产品分配 300 元预算、可以把总预算分配到超出用户预算 3 倍——这些数据都会原样写进 `insurance_plans` / `insurance_plan_items`。方案表是给用户看的东西，脏数据比没有方案更糟。
- **方案存下来就没人看得到**。工具返回 `plan_id` 之后没有读取路径，前端 `getInsurancePlan` 调用的 `/insurance-plans/{planId}` 目前后端并不存在。

## What Changes

- **工具入参重构为"模型填得对"的形态**：
  - `insured_profile` 从自由字典改为**结构化画像**（年龄 / 性别 / 职业 / 健康状况 / 保障诉求 / 用户年缴预算上限），模型看得见字段与含义，不用猜键名。
  - 方案项 `product_id`、`recommendation_reason`、`annual_premium_budget` 改为**必填**；`recommendation_reason` 的语义从"最低保费"纠正为"分配给该产品的年缴预算"。
  - **移除**模型侧的 `product_name` / `category`——产品名称与险种一律由数据库派生，杜绝"推荐理由写的是 A 产品、库里记的是 B 产品"。
  - 工具描述与各字段描述补齐工作流语义（何时调用、先查候选产品、预算怎么分）。
- **新增落库前的业务校验**（任一不通过则**不落库**，并向模型返回可据以自我修正的结构化错误）：
  - 方案项产品必须存在且为在售状态；
  - 单项分配预算必须落在该产品 `[最低年缴保费, 最高年缴保费]` 区间内，最低保费未知的产品不入选；
  - 方案总预算（各项分配之和）不得超过用户画像中声明的年缴预算上限；
  - 同一方案内产品不得重复；
  - 推荐理由必须非空且长度受限。
- **落库口径收敛**：方案项展示顺序按模型给出的顺序重排为 `1..N` 连续序号；方案总预算落库到 `insurance_plans.annual_premium_budget`；方案与方案项在同一事务内写入，失败不留半份数据。
- **工具返回契约明确**：成功返回方案标识、名称、总预算与方案项摘要（金额为十进制字符串）；业务校验失败返回 `status=error` 与可读原因，**不抛异常打断对话**，让模型有机会改一版再试。
- **Agent 系统提示词补齐方案生成工作流**：收集画像与预算 → 查询候选产品 → 分配预算并生成理由 → 保存方案 → 展示方案；信息不足时先追问而不是自行假设。
- **新增方案读取接口** `GET /api/v1/insurance-plans/{plan_id}`：返回方案与方案项（含产品名称、险种、简介、图片、最低/最高保费、分配预算、推荐理由、展示顺序），并校验方案归属当前用户，不属于或不存在时返回 404。

## Capabilities

### New Capabilities

- `insurance-plan`: 保险方案的生成与保存契约——方案生成的输入结构（结构化画像 + 方案项）、产品选择与预算分配的校验规则、推荐理由的产出要求、方案的原子化落库、方案读取接口，以及 Agent 生成方案的工作流约定。

### Modified Capabilities

（无）

## Impact

- **代码（新增/修改）**：
  - `agent-service/app/modules/insurance_plan/schemas.py`——重写入参契约，新增结构化画像与读取响应模型；
  - `agent-service/app/modules/insurance_plan/service.py`——新增校验编排（产品合法性、预算区间、总预算上限、重复项、理由非空）；
  - `agent-service/app/modules/insurance_plan/repository.py`——新增产品批量查询、方案项按序落库、方案读取查询；
  - `agent-service/app/modules/insurance_plan/exceptions.py`（新）、`router.py`（新）——方案读取接口；
  - `agent-service/app/agents/tools.py`——`save_insurance_plan` 入参描述、校验失败的结构化返回、返回摘要；
  - `agent-service/app/agents/insurance_advisor.py`——系统提示词补齐方案生成工作流；
  - `agent-service/app/modules/routers.py`——注册新路由。
- **测试（新增）**：`agent-service/tests/test_insurance_plan.py`——覆盖校验规则、落库顺序、工具返回契约与读取接口的归属校验（沿用仓库既有约定：不连数据库、不连模型，用标准库 runner 跑同一组断言）。
- **接口**：新增 `GET /api/v1/insurance-plans/{plan_id}`；不改动任何既有接口的路径、请求体、响应体与状态码。
- **数据 / 依赖**：数据库 schema **不变**（`insurance_plans` / `insurance_plan_items` 建表语句已在 `deploy/postgres/init/01-init-biz-schema.sql` 中就位），无数据迁移，无新增第三方依赖。
- **风险点**：
  - **入参是模型侧 schema 变更**：新增必填字段后，模型必须补齐才能通过校验；工具描述已写明各字段来源与取值规则，校验失败会返回可自愈的错误提示，模型可据此重试。
  - **严格校验可能挡住合理方案**：预算区间规则依赖产品 `min_premium` / `max_premium` 的数据质量；缺失时按"无法验证即不推荐"处理，与候选产品查询的既有口径一致。

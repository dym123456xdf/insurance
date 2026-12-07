# Proposal

## Why

工具 `query_candidate_products` 的入参 `premium_min` **名不副实**。它的真实语义是「用户在对话框中表达的保费预算上限」，真正生效的过滤规则是 `Product.min_premium <= premium_min`——这里的 `min` 修饰的是**产品自身的最低保费**，而参数名里的 `min` 反而被读成「这个值本身是保费下限」。模型读工具 schema 时只能看到参数名与 description，名字与语义相反，就会把预期带偏（传值方向错、过滤方向错）。

更根本的是：这个值**来自用户在对话框里说的预算**（由模型从对话中抽取后作为工具入参传入），但代码三层（工具 / 业务 / 仓储）都叫 `premium_min`，没有任何一层表达"这是用户预算"这层含义——维护者也只能靠 docstring 逐句猜。

## What Changes

- **BREAKING**（模型侧工具 schema 变更）：`query_candidate_products` 的入参 `premium_min` 重命名为 `premium_budget`——**见名知义**：用户在对话中表达的保费预算。过滤规则、返回结果、调用方式均不变，只是名字换了。
- 业务层 `ProductService.list_candidates` 与仓储层 `ProductRepository.find_candidates` 的同名参数**同步重命名**（内部调用链，不对外暴露），保证全链路一个叫法。
- 工具入参描述改写为**无歧义**的显式不等式表述（`min_premium <= premium_budget`），并说明两件事：① 该值来自用户在对话中表达的保费预算；② 比较的是产品自身的**最低年缴保费（起售保费）**，不是保费区间的上限。
- `service.py` / `repository.py` 的 docstring 与工具层**逐字对齐**，消除三处各说各话。
- 规格 `product-catalog`：「候选产品查询的入参语义」改用新参数名与显式不等式；「保费未知的产品在给定预算时不入选」的措辞对齐；**新增**「候选产品查询工具的入参命名与描述」Requirement，把"见名知义 + 无歧义"两条约束钉进规格。
- 单测同步改名并新增断言：旧参数名不得再出现；新参数名与显式不等式必须出现在工具描述里。
- **合并** `clarify-premium-min-semantics`：该变更的 proposal 明确写了"不重命名 `premium_min`"，并在 Open Questions 里把"是否改名"列为待评估的独立变更——本次正是那个独立变更。其文案澄清内容（显式不等式表述、三层 docstring 对齐、单测钉措辞）全部并入本变更，该目录一并删除，避免两份规格 delta 互相矛盾。
- **明确不改**的部分：
  - 不改过滤行为：仍是 `min_premium IS NOT NULL AND min_premium <= 预算`，NULL 最低保费的产品在给定预算时依旧不入选；
  - 不改排序（`min_premium ASC NULLS LAST, id ASC`）、不改每险种截断（`rn <= limit_per_category`，默认 5）、不改返回字段（`ProductCandidate` 九个字段）；
  - 不改任何 HTTP 接口的路径、请求体、响应体、状态码与错误码；
  - 不改 `error-handling` / `agent-tool-execution` / `user-auth` 三份规格。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `product-catalog`: 「候选产品查询的入参语义」Requirement 的参数名（`premium_min` → `premium_budget`）与措辞；「保费未知的产品在给定预算时不入选」Requirement 的措辞；新增「候选产品查询工具的入参命名与描述」Requirement。

## Impact

- **代码（修改）**：
  - `agent-service/app/agents/tools.py`——`query_candidate_products` 的**函数签名参数名**与 docstring；
  - `agent-service/app/modules/product/service.py`——`list_candidates` 的参数名与 docstring；
  - `agent-service/app/modules/product/repository.py`——`find_candidates` 的参数名与 docstring（SQL 构造逻辑不动）。
- **测试（修改）**：
  - `agent-service/tests/test_product_candidates.py`——假仓储 / 假服务的形参名、工具调用点、用例名与断言文案同步改名；新增"旧名不得出现"与"新名 + 显式不等式必须在描述里"的断言。
- **规格（修改）**：
  - `openspec/specs/product-catalog/spec.md`——经本次变更在**归档阶段**同步（本变更只写 delta，不直接改主规格）。
- **变更目录（删除）**：
  - `openspec/changes/clarify-premium-min-semantics/`——内容并入本变更后删除。
- **数据 / 依赖**：无。数据库 schema 不变，无新增第三方依赖，无数据迁移。
- **风险点**：
  - **模型侧 schema 变更**：改名后模型必须用新参数名 `premium_budget` 传参。模型每次调用都依据最新的工具 schema 生成入参，属于**自愈**型变更，但需要实测确认旧 checkpoint / 旧会话续聊不受影响（详见 design.md 的风险条目）。
  - **改名只改一半**：漏改某一层会导致调用链传参对不上，因此在 tasks 中用 `grep` 零残留断言 + 全量回归兜底。

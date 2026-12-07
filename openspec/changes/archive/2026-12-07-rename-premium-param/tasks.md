# Tasks

> 环境提示：当前 `.venv` **未安装 pytest**（`python -m pytest` 报 `No module named pytest`）。因此每个测试任务都遵循既有约定：**先写成 pytest 用例，若 pytest 不可用则用等价的标准库 runner 跑同一组断言**（`.venv/bin/python -m tests.run_tests_stdlib`），两者断言内容必须一致。
>
> 主规格 `openspec/specs/product-catalog/spec.md` 由**归档流程**（`openspec archive`）同步，本变更只写 delta，不直接改主规格——因此"旧名零残留"的 grep 只针对代码与测试目录。

## 1. 工具层：入参改名与描述改写（模型可见的第一现场）

- [x] 1.1 改写 `agent-service/app/agents/tools.py` 中 `query_candidate_products` 的**函数签名**：参数 `premium_min` 改名为 `premium_budget`（位置、类型、默认值 `None` 均不变），并把函数体内 `service.list_candidates(categories, premium_min, limit_per_category)` 的实参同步改为 `premium_budget`。**不改**参数顺序、不加兼容别名。验证：`grep -n "premium_min" agent-service/app/agents/tools.py` 零命中。
- [x] 1.2 改写同一函数 docstring 中 `premium_budget` 的说明为：「用户在对话中表达的保费预算（年缴），可选参数。它是**保费上限**：只返回产品自身的**最低年缴保费** `<=` 该预算的产品（即 `min_premium <= premium_budget`）」；`categories`（传空列表表示不筛任何险种）与 `limit_per_category`（默认5）的说明**逐字不动**。验证：`git diff -U0 agent-service/app/agents/tools.py` 的改动行全部落在函数签名与 `"""` 文档串内，无其它非注释代码改动。
- [x] 1.3 同步 `agent-service/tests/test_product_candidates.py` 的工具描述用例：把 `test_docstring_declares_premium_min_as_upper_bound` 改名为 `test_docstring_declares_premium_budget_as_upper_bound`，并补齐断言——① description 含 `premium_budget`；② description 含显式比较式 `min_premium <= premium_budget`；③ description **不含**旧参数名 `premium_min`；④ description **不含**「只返回最低」这类会把过滤规则误读为"取最便宜一款"的表述。保留既有的「保费上限」「默认5」「空列表」三条断言不动。验证：pytest 可用则 `.venv/bin/python -m pytest tests/test_product_candidates.py -v` 通过；不可用则 `.venv/bin/python -m tests.run_tests_stdlib test_product_candidates` 输出 `0 failed`。

## 2. 业务层与仓储层：参数改名与 docstring 对齐

- [x] 2.1 改写 `agent-service/app/modules/product/service.py` 中 `list_candidates` 的参数 `premium_min` → `premium_budget`（签名、默认值、编排逻辑一行不改，调用仓储层时同步传新名），docstring 中的语义说明改为与任务 1.2 **同一句话**（显式不等式 + 比较对象说明 + 预算来源），保留「不传则不按保费过滤」「categories 为空表示不筛任何险种，返回空列表」两句现有说明。验证：`grep -n "premium_min" agent-service/app/modules/product/service.py` 零命中；`git diff -U0` 的改动行仅落在签名、实参与 docstring 内。
- [x] 2.2 改写 `agent-service/app/modules/product/repository.py` 中 `find_candidates` 的参数 `premium_min` → `premium_budget`，docstring 过滤规则第 3 条改为「给了 `premium_budget`（用户在对话中表达的保费预算，即**保费上限**）时，产品自身的最低年缴保费必须有值且 `<=` `premium_budget`；没给则不按保费过滤」，并补一句说明比较的是**产品自身的最低年缴保费（起售保费）**、不是保费区间的上限。**SQL 构造逻辑一行不改**——过滤条件仍是 `Product.min_premium.is_not(None)` 与 `Product.min_premium <= premium_budget`，排序仍是 `min_premium ASC NULLS LAST, id ASC`，截断仍是 `rn <= limit_per_category`。验证：`git diff -U0 agent-service/app/modules/product/repository.py` 的非注释改动**仅**为参数名与变量名（形参 1 处、条件 1 处），无新增/删除任何 SQL 条件。
- [x] 2.3 同步 `agent-service/tests/test_product_candidates.py` 中随参数名变化的测试替身与用例：假仓储 `RecordingRepository.find_candidates`、假服务 `FakeProductService.list_candidates` 的形参名改为 `premium_budget`；`call_tool` 调用工具时改用 `premium_budget=Decimal("300.00")`；用例 `test_premium_cap_condition_present_when_premium_min_given` / `test_no_premium_condition_when_premium_min_is_none` / `test_tool_calls_service_with_premium_min_as_cap` 改名，断言文案中的旧名一并替换。验证：`grep -n "premium_min" agent-service/tests/test_product_candidates.py` 零命中；同一测试文件全部用例通过（pytest 或 stdlib runner，输出 `0 failed`）。

## 3. 变更收口与回归核对

> 说明：被本变更并入的 `openspec/changes/clarify-premium-min-semantics/` 目录**已在规划阶段删除**（其文案澄清内容已由本变更的 proposal / design / specs / tasks 承接），实现阶段无需再处理。

- [x] 3.1 全仓零残留核对：`grep -rn "premium_min" agent-service/app agent-service/tests` **零命中**（`openspec/changes/archive/` 下的历史归档制品与 `openspec/specs/` 主规格保留原样：主规格在归档阶段才同步）。验证：命令输出为空。
- [x] 3.2 行为零变化核对：用 SQLAlchemy 的 postgresql 方言把 `find_candidates` 的语句编译成 SQL 字符串，断言其中仍含 `min_premium is not null`、`min_premium <=`、`row_number()`、`partition by products.category`、`rn <=`；并确认排序仍是 `order by products.min_premium asc nulls last, products.id asc`。验证：编译输出的断言全部成立；且 `git diff agent-service/app/modules/product/repository.py` 的非注释改动仅为变量改名。
- [x] 3.3 全量回归：`agent-service/tests/` 下全部测试（`test_error_responses.py`、`test_history_repair.py`、`test_product_candidates.py`、`test_schema_base.py`、`test_tool_error_guard.py`）全部通过，确认改名未影响工具链、历史自愈与错误响应等既有行为。验证：pytest 可用则 `.venv/bin/python -m pytest tests/ -v` 通过；不可用则 `.venv/bin/python -m tests.run_tests_stdlib` 输出 `0 failed`。
- [x] 3.4 变更制品自检：`openspec validate rename-premium-param --strict` 通过，且 `openspec status --change rename-premium-param` 显示全部制品就绪、`applyRequires`（tasks）满足。验证：两条命令均无报错。

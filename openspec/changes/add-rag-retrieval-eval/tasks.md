# Tasks

## 1. 指标纯函数

- [ ] 1.1 新增 `agent-service/app/rag/eval/__init__.py` 与 `agent-service/app/rag/eval/metrics.py`，实现 `hit_rate_at_k(results, expected, k)`、`recall_at_k(...)`、`mrr_at_k(...)`、`ndcg_at_k(...)` 四个纯函数。**签名约定**：`results` 是返回项的有序列表，每项带 `section_path`；`expected` 是 `list[list[str]]`（可接受的多个期望路径）。验证：`import app.rag.eval.metrics` 成功，且导入过程不建立 Milvus 连接（不 import `app.rag` 包根）
- [ ] 1.2 实现命中判定为 `section_path` 数组**逐元素相等**；实现 recall 为「命中的期望路径数 / 期望路径总数」；实现 MRR 为「第一条命中结果的倒序排名」；实现 nDCG 为「折扣累积增益 / 理想排序折扣累积增益」。验证：手算 3 个用例的数字与实现输出一致
- [ ] 1.3 处理边界：`k` 大于结果长度、结果为空、`expected` 为空列表、同一期望路径在结果中出现多次（只计一次）。验证：边界用例均有确定输出而非抛异常
- [ ] 1.4 新增 `agent-service/tests/test_rag_eval_metrics.py`（纯 `assert`、不连外部服务），覆盖：命中/未命中、k 截断、多期望路径的 recall 比例、无命中 MRR=0、章节路径不完全相等不算命中、重复出现只计一次、多次调用结果一致。验证：`.venv/bin/python -m tests.run_tests_stdlib test_rag_eval_metrics` 输出 `N passed, 0 failed`
- [ ] 1.5 在 `agent-service/app/rag/eval/metrics.py` 顶部写明本模块**不依赖** Milvus / httpx / structlog 的理由（`app/rag/__init__.py` 在导入时即建 Milvus 客户端并做指纹校验，评测模块 import 它会被拖进外部依赖）。验证：模块 docstring 里能读到该约束

## 2. 评测集数据契约

- [ ] 2.1 新增 `agent-service/app/rag/eval/golden_set.py`：定义 `GoldenCase` 数据类与 `load_golden_set(path)` 加载器，校验必填字段（`id` / `product_id` / `query` / `expected_section_paths` 非空）、`id` 唯一、`expected_section_paths` 每项为非空字符串列表。验证：加载合法文件成功
- [ ] 2.2 实现「未人工校验条目不计入指标」：`verified` 为 false 的用例在 `load_golden_set` 返回结果中带上标记，由上层过滤。验证：`verified: false` 的用例不出现在参与计算的用例集合里
- [ ] 2.3 实现「引用不存在的产品时报错」：加载器接收一个合法 `product_id` 集合，不在集合内的 `product_id` 抛错并指出该 id。验证：构造非法用例时抛错信息含该 `product_id`
- [ ] 2.4 实现 fixture 指纹比对：加载 `data/eval/fixtures/index.json`（登记每个 fixture 的 sha256 与 product_id），计算实际 fixture 的 sha256 并比对；不一致时把该产品的用例标记为 `needs_revalidation`。验证：改一个字符后该产品用例被标记
- [ ] 2.5 新增 `agent-service/tests/test_rag_eval_golden_set.py`，覆盖：合法加载、缺字段报错、`id` 重复报错、非法 `product_id` 报错、未校验条目被剔除、fixture 指纹失配被标记。验证：`.venv/bin/python -m tests.run_tests_stdlib test_rag_eval_golden_set` 输出 `N passed, 0 failed`
- [ ] 2.6 新增 `agent-service/data/eval/golden_set.jsonl` 的**空骨架**（仅表头说明与 0 条用例的合法空文件）与 `agent-service/data/eval/fixtures/index.json` 空骨架，保证仓库结构完整。验证：`load_golden_set` 对空文件返回空列表而非报错

## 3. 条款 fixture 与入库链路拆分

- [ ] 3.1 修改 `agent-service/app/rag/pipeline.py`：把入库拆为 `ingest_markdown(product, markdown)`（切分 → 写 Milvus 子块 + PostgreSQL 父块）与 `ingest(product)`（解析 PDF → 调 `ingest_markdown`）。**MUST NOT 改变原 `ingest` 的行为**。验证：既有测试全绿 + 走一次真实 `ingest`（需 MinerU token）产出的父块数与改动前一致
- [ ] 3.2 新增 `agent-service/evals/__init__.py` 与 `agent-service/evals/fixtures_to_collection.py`：读 `data/eval/fixtures/<product_id>.md` → 按 `product_id` 从 `products` 表取产品行 → 调 `ingest_markdown` 入库；支持「重复执行时先清掉该产品的旧子块与旧父块」（复用 `RAGPipeline` 里已有的删除逻辑）。验证：连续跑两次，collection 中该产品的子块数与父块数不翻倍
- [ ] 3.3 生成条款 fixture：对 `products` 表中选定的产品各跑一次 `RAGPipeline.ingest` 的解析阶段，把得到的 Markdown 落盘为 `agent-service/data/eval/fixtures/<product_id>.md`，并计算 sha256 写入 `data/eval/fixtures/index.json`。验证：`index.json` 中每个 sha256 与 `shasum -a 256` 输出一致
- [ ] 3.4 在 `agent-service/.gitignore` 中忽略 `agent-service/data/eval/reports/`（评测报告不进 git），但**不忽略** `fixtures/` 与 `golden_set.jsonl`。验证：`git status` 中报告目录不出现、fixture 与评测集出现
- [ ] 3.5 在 `agent-service/app/rag/pipeline.py` 与 `agent-service/evals/fixtures_to_collection.py` 的 docstring 中记录「fixture 是固化输入、MinerU 只在生成 fixture 时用一次」的分工。验证：两处 docstring 都写明该约束

## 4. 评测运行器

- [ ] 4.1 在 `agent-service/app/core/config.py` 的 `RAGSettings` 新增 `EVAL_MIN_HIT_RATE_AT_5`（`EVAL_MIN_HIT_RATE_AT_5`，默认 `0.0`）与 `EVAL_MIN_MRR_AT_5`（`EVAL_MIN_MRR_AT_5`，默认 `0.0`），并写明「它是门禁阈值 / 默认 0 表示只记录不拦截 / 调高会让更多提交变红」。验证：`grep -n "EVAL_MIN" app/core/config.py` 命中
- [ ] 4.2 新增 `agent-service/evals/run_retrieval_eval.py`：加载评测集与 fixture → 入库（调用 3.2 的脚本）→ 逐条调用 `ParentChunkRetriever.retrieve(query, k, product_id)` → 算指标 → 输出人读表格 + 逐条明细。**MUST NOT 修改被测链路的配置或数据**。验证：跑一次能打出每条用例的期望路径与实际返回路径
- [ ] 4.3 在运行器中用 `structlog.testing.capture_logs()` 统计事件名为 `rag_rerank_degraded` 的 warning 事件数与 `reason` 分布，写进报告。验证：人为停掉 llama-server 跑一次，报告的「降级次数」大于 0；服务在时为 0
- [ ] 4.4 输出 JSON 报告到 `agent-service/data/eval/reports/<时间戳>.json`，包含：评测集标识与规模、各项指标数值与绝对命中数、检索延迟的 p50/p95、降级次数与原因、运行时环境（embedding 模型名、重排模型名、两项阈值取值）。验证：报告文件存在且字段齐全
- [ ] 4.5 退出码逻辑：所有门禁指标达到阈值 → 退出码 0；任一不达标 → 退出码非 0，并在输出中写明「指标名 / 实际值 / 阈值 / 差距」。验证：把阈值临时调到高于实测值跑一次，退出码非 0 且输出含差距
- [ ] 4.6 在 `agent-service/.env.example` 补两个阈值项样例与一行说明「默认 0 = 只记录不拦截」。验证：`grep -n "EVAL_MIN" .env.example` 命中
- [ ] 4.7 记录检索延迟时统一用「检索调用到返回」的单次耗时，说明该口径包含重排时间（不含 embedding/入库等准备时间）。验证：报告里的延迟字段旁有口径说明

## 5. 评测集构建

- [ ] 5.1 新增 `agent-service/evals/generate_golden_candidates.py`：读某产品的 fixture Markdown → 用 `build_chat_model` 分批生成候选问题（每条问题带**期望章节路径**，提示模型只能引用 fixture 里真实存在的章节标题）→ 输出 `data/eval/candidates/<product_id>.jsonl`，每条含 `query` / `expected_section_paths` / `source: "llm-generated"` / `verified: false`。验证：对一份 fixture 跑一次，产出非空候选
- [ ] 5.2 在 5.1 的提示词中明确要求：期望章节路径必须逐字来自该 Markdown 的标题层级、不确定就少生成、每批不超过 N 条以免截断。验证：抽查 10 条候选的期望路径是否都能在 fixture 的标题里找到
- [ ] 5.3 人工校验候选：逐条打开 fixture 对应章节确认问题合理、期望路径正确；把通过的条目标为 `verified: true` 并写入 `data/eval/golden_set.jsonl`；对问法不自然或期望路径有误的条目直接丢弃。验证：最终 `golden_set.jsonl` 中 `verified: false` 的条目数为 0
- [ ] 5.4 覆盖多个产品与险种：最终评测集覆盖至少 3 个产品、至少 2 种险种；每条用例的 `product_id` 必须落在 `products` 表已 seed 的 1~12 内。验证：用 2.1 的加载器加载最终文件成功，且覆盖统计满足要求
- [ ] 5.5 补充一批 `human-written` 的口语化问题（不依赖 LLM），覆盖高频口语问法（「能报吗」「要等多久」「理赔要什么材料」），`source` 标为 `human-written`。验证：`golden_set.jsonl` 中两种 `source` 都存在
- [ ] 5.6 在 `agent-service/data/eval/README.md` 说明评测集的维护方式：怎么加新用例、什么时候需要重新校验（条款 fixture 变更时）、LLM 候选必须人工校验的约定。验证：README 里三条约定齐全

## 6. 建立基线并定阈值

- [ ] 6.1 本地跑一次完整评测（阈值保持 0），产出首份基线报告。验证：报告生成成功且所有用例都跑完
- [ ] 6.2 **人工核对**基线报告：逐条看未命中的用例，判断是「检索确实没召回」还是「标注错了」。对标注有误的回到 5.3 修正；对确实没召回的记录现象。验证：每个未命中用例都有明确归因记录（写进 `data/eval/README.md` 的「首轮基线核对记录」小节）
- [ ] 6.3 **只有在 6.2 完成后**才把 `EVAL_MIN_HIT_RATE_AT_5` 与 `EVAL_MIN_MRR_AT_5` 写回实测基线值（略微下调留余量），并在 `.env.example` 注释里写明「该值来自 <日期> 的基线实测」。验证：再次跑评测，退出码为 0（指标达标）
- [ ] 6.4 记录基线的延迟数据（p50 / p95）与重排耗时，与 `add-hybrid-retrieval-rrf-rerank` design.md 里记录的本机基线对照，确认没有异常放大。验证：对照结论写进 `data/eval/README.md`

## 6.5 消融网格（必测矩阵，见 design.md D11）

> 这组任务是 `add-hybrid-retrieval-rrf-rerank` 的 D8 交给本变更的**必答项**：
> 「重排到底值不值得开」「RRF 到底伤不伤召回」必须有数据，不能靠默认配置说了算。
> 5 个配置：`dense_only` / `sparse_only` / `hybrid_rrf` / `dense_rerank` / `hybrid_rerank`。

- [ ] 6.5.1 在评测运行器里支持按配置跑（配置名 + 该配置下走哪几路召回 / 是否融合 / 是否重排），5 个配置各自独立跑完整 golden set，产出**一行指标**。验证：一次运行产出 5 行对比表
- [ ] 6.5.2 报告里补上 `add-hybrid-retrieval-rrf-rerank` 的检索日志字段（`dense_hits` / `sparse_hits` / `fused_candidates` / `rerank_input` / `rerank_ms` / `rerank_degraded` / `parent_count` / `elapsed_ms`）与降级率（按事件名 `rag_rerank_degraded` 统计）。验证：报告里能看到每个配置的降级率
- [ ] 6.5.3 **答第 1 问**：比 `hybrid_rrf` 与 `dense_only` 的 Recall@100。若 `hybrid_rrf` 更低 → 结论写进报告：**融合在伤害召回**，建议调大 `RECALL_TOP_K` 或对弱路降权
- [ ] 6.5.4 **答第 2 问**：比 `hybrid_rerank` 相对 `hybrid_rrf` 的 nDCG@10 增益 **与** 延迟增量。若增益 < 0.02 而延迟 +2s → 结论写进报告：**建议把 `RERANK_ENABLED` 调成 `false`**（配置级调整，MUST NOT 改代码）
- [ ] 6.5.5 **答第 3 问**：报告按 query 类型**分层**统计（精确引用型 vs 语义改写型），不用总体均值下结论。验证：报告里有分层小节
- [ ] 6.5.6 把三个结论写进 `data/eval/README.md`，并回写到 `add-hybrid-retrieval-rrf-rerank` 的 design.md「本机实测基线」小节

## 7. 持续集成门禁

- [ ] 7.1 新增 `.github/workflows/retrieval-eval.yml`：触发条件为「对 `agent-service/app/rag/**`、`agent-service/evals/**`、`agent-service/data/eval/**` 的变更」+ `workflow_dispatch` 手动触发；job timeout 设 30 分钟。验证：工作流文件能被 GitHub 解析（`gh workflow view` 或本地 yaml 解析通过）
- [ ] 7.2 工作流起 PostgreSQL 与 Milvus：复用 `docker compose -f deploy/docker-compose.yml up -d postgres etcd minio milvus`，等待健康检查通过后再继续；**不启 attu**。验证：日志里出现 Milvus 健康检查通过的记录
- [ ] 7.3 工作流起 Ollama 并拉 `bge-m3`，等待服务就绪。验证：`/api/tags` 返回包含 `bge-m3`
- [ ] 7.4 工作流下载 `bge-reranker-v2-m3` 的 GGUF Q8_0 权重：先试 HuggingFace 官方地址，失败则 fallback `hf-mirror.com`；下载后用 sha256 `a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3` 校验，不一致即失败。**MUST NOT 在下载失败时跳过评测**。验证：故意改错 sha256 时 job 失败
- [ ] 7.5 工作流起 llama-server（`ghcr.io/ggml-org/llama.cpp:server` 镜像），挂载下载的权重，暴露 `/v1/rerank`，并**沿用本机实测的三个必填参数**：`--embedding --pooling rank --reranking`，以及 `--batch-size 2048 --ubatch-size 2048`（`ubatch` 不够大会 500 `input (519 tokens) is too large to process`）。验证：容器 `/health` 返回 ok
- [ ] 7.6 工作流跑评测：装依赖 → 跑 `evals/fixtures_to_collection.py` 入库 → 跑 `evals/run_retrieval_eval.py`；把 JSON 报告用 `actions/upload-artifact` 上传（保留 14 天）；评测退出码非 0 时 job 失败。验证：本地模拟「指标不达标」时该步骤的退出码非 0
- [ ] 7.7 在工作流里明确写出「服务未就绪 = 失败」：任一服务在超时内未就绪时 job 直接失败，MUST NOT 跳过后报告成功。验证：把某个服务的健康检查等待时间改成 1 秒，job 失败而非通过

## 8. 文档

- [ ] 8.1 在项目根 `README.md` 增加「检索评测」小节：写明评测命令（`.venv/bin/python -m evals.run_retrieval_eval`）、它产出什么、阈值在哪配、报告在哪看、以及「评测结果不可信时先查标注」这条排查顺序。验证：README 里四个信息点齐全
- [ ] 8.2 在 `README.md` 记录 CI 工作流的职责边界：它测**检索质量**，不测答案质量（生成侧评测是另一件事），以及首次落地时阈值是 0（只跑不拦）。验证：README 里写明这两点

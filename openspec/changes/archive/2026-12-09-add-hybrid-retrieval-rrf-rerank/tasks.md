# Tasks

## 1. 本地 cross-encoder 环境准备

- [x] 1.1 安装 llama.cpp：`brew install llama.cpp` → 1.1.1（含 ggml 1.2.0、libomp）。验证：`llama-server --version` ✅ 已通过
- [x] 1.2 下载 GGUF 权重（走 hf-mirror，HF 主站本机不可达）→ `~/models/bge-reranker-v2-m3-Q8_0.gguf`。验证：体积 635,676,416 B（606.2 MiB），sha256 `a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3` 与 HF LFS id 一致 ✅ 已通过
- [x] 1.3 启动 reranker 服务：`llama-server -m ~/models/bge-reranker-v2-m3-Q8_0.gguf --embedding --pooling rank --reranking --batch-size 2048 --ubatch-size 2048 --host 127.0.0.1 --port 8081`。验证：`/health` 返回 `{"status":"ok"}`（加载完成前是 503 `Loading model`，不是失败）✅ 已通过（实测加载约 2s，n_slots=4 / n_ctx_slot=8192 / kv_unified=true）
- [x] 1.4 手测 `/v1/rerank`：验证排序正确（等待期条款 3.15 > 无关条款 -10.53）✅ 已通过；**并实证 `--ubatch-size` 必填**：同一 824 字长条款，默认 512 时 HTTP 500 `input (519 tokens) is too large to process`，调大到 2048 后 HTTP 200 / 0.18s ✅ 已通过
- [x] 1.5 记录实测基线（写入 design.md「本机实测基线」小节）：
  - 进程 footprint 174MB（Q8_0）/ 220MB（Q4_K_M）；权重走 mmap 的 file-backed page cache，**实测不增加 swap**（5025→5017MiB）
  - 重排延迟：10 条 0.70s / 20 条 1.38s / 30 条 2.09s（约 70ms/候选，CPU 无 Metal 加速）
  - Q4_K_M 与 Q8_0 top-5 排序完全一致，但**不更快也不更省进程内存** → 维持默认 Q8_0 ✅ 已通过

## 2. RRF 融合纯函数

- [x] 2.1 新增 `agent-service/app/rag/fusion.py`（纯函数，不依赖 Milvus / 模型 / 网络）：`rrf_fuse(candidate_lists: list[list[Chunk]], k: int = 60, top_n: int | None = None) -> list[Chunk]`，其中 `Chunk` 是一个带稳定 id 与 payload 的轻量 dataclass（id 用于跨路去重，payload 保留原文与元数据）。验证：能 import 且不触发任何外部连接
- [x] 2.2 实现融合规则：`score(d) = Σ 1/(k + rank_i(d))`，rank 从 1 开始；跨路按 id 去重并累加贡献；按分数降序排序；分数相同时按**首次出现顺序**稳定排序（保证结果可复现）。验证：`top_n` 参数生效，超出则截断
- [x] 2.3 新增 `agent-service/tests/test_rag_fusion.py`，按现有测试风格（纯 assert、不连外部服务）覆盖：两路都命中 vs 单路命中、原始分数不参与计算、跨路去重与分数累加、`k` 可配置、`top_n` 截断、空候选列表、全部空列表、单路列表（退化为按名次倒序）。验证：`.venv/bin/python -m tests.run_tests_stdlib test_rag_fusion` 输出全绿
- [x] 2.4 扩展 `test_rag_fusion.py`，锁定 RRF 的两条边界语义（对应 spec 的两个 scenario）：
  - 「多路优势不是无条件保证」：`RRF_K=1` 时，单路第 1 名（`1/2`）的分数 MUST 高于双路末位（`2/(1+rank)`）——防止后续有人把「命中多路 ⇒ 分数更高」当不变量来依赖；
  - 「融合结果受候选上限约束」：`top_n` 截断后 MUST 保留融合分数靠前的候选。
  验证：`.venv/bin/python -m tests.run_tests_stdlib test_rag_fusion` 输出全绿

## 3. Reranker HTTP 客户端

- [x] 3.1 新增 `agent-service/app/rag/reranker.py`：定义 `Reranker` 协议（`rerank(query, documents, top_n) -> list[(index, score)]`）与 `LlamaCppReranker` 实现。请求：`POST {base_url}/v1/rerank`，body `{"model": ..., "query": ..., "documents": [...], "top_n": N}`；响应解析 `results[].index` 与 `relevance_score`（**同时兼容 `score` 字段名**）。验证：请求体字段与 llama-server 文档一致
- [x] 3.2 定义 `RerankUnavailableError`（连接失败 / 超时 / 非 2xx / 响应体无法解析时抛出，异常信息带原因）；MUST NOT 把 `httpx` 的原始异常直接透给上层以外的业务语义。验证：四种失败路径都抛该异常
- [x] 3.3 新增 `agent-service/tests/test_rag_reranker.py`（**桩掉网络，不发真请求**）：覆盖正常解析、`score` 字段兼容、索引顺序与 top_n 截断、连接失败、超时、非 2xx、响应体非法 JSON。验证：`.venv/bin/python -m tests.run_tests_stdlib test_rag_reranker` 输出全绿
- [x] 3.4 在 `agent-service/pyproject.toml` 中显式声明 `httpx` 依赖（目前是 langchain 的传递依赖，不能依赖传递依赖）。验证：`grep -n httpx pyproject.toml` 命中

## 4. 配置项

- [x] 4.1 修改 `agent-service/app/core/config.py` 的 `RAGSettings`，新增：`rerank_enabled`（`RERANK_ENABLED`，默认 `true`）、`rerank_base_url`（`RERANK_BASE_URL`，默认 `http://127.0.0.1:8081`）、`rerank_model`（`RERANK_MODEL`，默认 `bge-reranker-v2-m3`）、`rerank_timeout`（`RERANK_TIMEOUT`，**默认 `10.0` 秒**——⚠️ 计划里写的 2.0 秒低于本机实测的「30 条候选 ≈ 2.09s」，照抄会让默认配置 100% 触发降级、重排形同虚设；已实测确认）、`rerank_top_n`（`RERANK_TOP_N`，默认 `30`）、`recall_top_k`（`RECALL_TOP_K`，默认 `50`，单路召回量）、`rrf_k`（`RRF_K`，默认 `60`）。每项写清「它是干什么的 / 调大调小的后果」
- [x] 4.2 修改 `agent-service/.env.example`：补齐上述 7 个配置项样例值，并在注释里写明本地 reranker 的启动命令（含 `--embedding --pooling rank --reranking` 与 `--batch-size 2048 --ubatch-size 2048` 两个必填参数及原因）与权重下载命令（hf-mirror）。验证：`grep -n "RERANK\|RRF_K\|RECALL_TOP_K" .env.example` 全部命中

## 5. Retriever 改造成多路召回 + RRF + 重排

- [x] 5.1 修改 `agent-service/app/rag/retriever.py`：**删除** `create_cross_encoder_ranker()`（Milvus 内置 DashScope `gte-rerank-v2` rerank function）。验证：`grep -rn "dashscope\|gte-rerank" app/` 无命中
- [x] 5.2 实现稠密路召回：用 `vector_store.embeddings.embed_query(query)` 取查询向量 → `vector_store.client.search(collection_name, data=[vec], anns_field="dense", filter=f"product_id == {product_id}", limit=recall_top_k, output_fields=[...])`。验证：能返回子块及其 `parent_id`
- [x] 5.3 实现稀疏路召回：`vector_store.client.search(collection_name, data=[query], anns_field="sparse", filter=..., limit=recall_top_k, ...)`（Milvus full-text search，原始文本直接检索 sparse 字段，走 collection 已建的 BM25 中文 analyzer）。验证：能返回 BM25 命中的子块
- [x] 5.4 两路召回**并行执行**（`asyncio.gather`），任一路异常只记录日志并使用其余路的候选，MUST NOT 让单路失败导致整个检索失败。验证：构造一路抛异常的用例，另一路的候选仍进入融合
- [x] 5.5 组装融合：把两路结果转成 `fusion.rrf_fuse` 需要的统一候选结构（稳定 id 用 Milvus 主键，payload 保留 `page_content` 与 `metadata`），调用 `rrf_fuse(..., k=settings.rag.rrf_k)` 得到融合序，截断到 `rerank_top_n`
- [x] 5.6 接入重排：`rerank_enabled` 为 true 时调用 `LlamaCppReranker.rerank(query, documents, top_n)`，用返回的分数重排融合候选；捕获 `RerankUnavailableError` → 降级为 RRF 序 + WARN 日志（含原因）。MUST NOT 因重排失败让检索整体失败
- [x] 5.7 父块展开保持既有语义：按重排后的子块顺序取 `parent_id` → 去重保序 → 查 `parent_chunks` → 按去重后的顺序返回；查不到的 `parent_id` 跳过而不抛错；返回数量不超过 `k`
- [x] 5.8 补可观测日志：记录每路召回数、融合候选数、送入重排的候选数、重排耗时、是否降级及原因、最终返回父块数。验证：跑一次检索，日志里能看到上述字段
- [x] 5.9 验证「关闭重排」这一等公民运行模式（`RERANK_ENABLED=false`）：双路召回 + RRF 融合照常执行 → MUST NOT 发出任何重排请求（可用桩验证零调用）→ 结果按 RRF 序返回 → 检索不失败 → MUST NOT 记录降级告警。验证：`.env` 里设 `RERANK_ENABLED=false` 跑一次检索，行为符合上述全部条件

## 6. 移除向量库端的云端重排配置

- [x] 6.1 修改 `deploy/milvus/user.yaml`：删除 `function.rerank.model.providers.ali`（含失效的 DashScope key）。**MUST NOT 动 BM25 相关配置**（BM25 由 collection schema 决定，与 user.yaml 无关）。验证：`grep -n "dashscope\|rerank" deploy/milvus/user.yaml` 无命中
- [x] 6.2 重启 Milvus 并确认 collection 仍正常可用（dense + sparse 双字段、BM25 analyzer 都在，schema 未变、不需要重建、不需要重新入库）。验证：`describe_collection` 返回的字段与改动前一致，`list_collections` 中 `insurance_collection` 仍在

## 7. 端到端验证与回归

- [x] 7.1 入库验证：确保有可检索的子块（无子块时按 `RAGPipeline.ingest` 灌入一份产品条款）。验证：collection 计数 > 0
- [x] 7.2 走完整链路 `retrieve_insurance_clause(query, k=3, product_id=X)`：验证返回父块顺序由 cross-encoder 分数决定（对照 `/v1/rerank` 的手工打分），且日志无「降级」
- [x] 7.3 降级路径验证：停掉 `llama-server` 后重跑同一查询。验证：检索**正常返回**（非空、非异常），日志出现「重排降级」及原因
- [x] 7.4 单路失败验证：临时把稀疏路的 `anns_field` 改错（或 mock 抛异常），验证稠密路候选仍进入融合、检索不失败
- [x] 7.5 跑全量测试：`.venv/bin/python -m tests.run_tests_stdlib` 输出 `N passed, 0 failed`（原有 161 条 + 本次新增）。验证：无回归
- [x] 7.6 固定并记录检索链路的**事件名与分段观测字段名**，作为 `add-rag-retrieval-eval` 的评测报告消费契约。事件名：`rag_retrieval_done`（info）/ `rag_rerank_degraded`（warning，含 `reason`）/ `rag_recall_path_failed`（warning，含 `path`）。字段名：每路召回数 / 融合候选数 / 送重排候选数 / 重排耗时 / 是否降级 / 降级原因 / 最终父块数。验证：已写入 README「观测字段」小节；`structlog.testing.capture_logs()` 实测可捕获（`event` / `log_level` / 结构化字段齐全）；**事件名与字段名一旦发布 MUST NOT 随意更名**（评测报告按事件名捕获、按字段名归因）

## 8. 文档

- [x] 8.1 在项目根 `README.md` 增加「本地重排模型（bge-reranker-v2-m3）」小节：写明 `brew install llama.cpp` → 下载 GGUF（hf-mirror）→ 启动命令（含三个必填 flag 与两个 batch 参数）→ `curl /health` 与 `/v1/rerank` 自测命令；并明确「量化体积实际为 Q8_0 ≈ 606MiB / Q4_K_M ≈ 418MiB，截图里的 <200MB 不成立」
- [x] 8.2 在 README 记录「检索链路说明」：稠密路 + BM25 路 → RRF(k=60) → cross-encoder 重排(候选≤30) → 父块展开；并写明降级行为（reranker 不在 → 退化为 RRF 排序，检索不失败）
- [x] 8.3 在 README 写明**两级分工**：RRF 是「合并 + 剪枝」（不承诺顺序质量），cross-encoder 是「唯一的精排环节」；以及 `RERANK_ENABLED=false` 是一等公民运行模式（退化为纯 RRF 序，非异常）

## 9. 与评测变更的衔接（消融网格）

> 本组任务在第 1~8 组完成后执行。目标是让「重排到底值不值得开」「RRF 到底伤不伤召回」这两个问题有数据答案，而不是靠设计假设。

- [x] 9.1 向 `add-rag-retrieval-eval` 交付 D8 的 5 配置消融网格定义：配置（dense only / sparse only / hybrid(RRF) / dense+rerank / hybrid+rerank）、指标口径（hit_rate@k、recall@k、MRR、nDCG@k、延迟）、以及本变更 7.6 固化的观测字段名。验证：`add-rag-retrieval-eval` 的评测运行器能跑出全部 5 个配置的对比表
- [x] 9.2 记录基线指标。**已完成的部分**：链路基线（两路召回数 / 融合候选数 / 重排耗时 / 总耗时 / 分数区间）已写入 design.md「本机实测基线」小节（2026-12-08 实测）。**未完成的部分**：5 个配置各自的 hit_rate/recall/MRR/nDCG 需要 golden set，**由 `add-rag-retrieval-eval` 提供**，本任务在评测变更落地后补齐。验证：design.md 里两组基线数据都在
  - **2026-12-09 补齐**：`add-rag-retrieval-eval` 落地后，159 条用例 / 4 产品 / 4 险种跑出 6 行对比表（5 个消融配置 + production 基准），已写入 design.md「消融网格实测结论」小节。验证通过
- [x] 9.3 依据评测结论在**配置层**调整 `RERANK_ENABLED` / `RERANK_TOP_N` / `RECALL_TOP_K` —— MUST NOT 需要改代码；若结论是「关掉重排」，则把 `RERANK_ENABLED` 默认值改为 `false` 并在 design.md 记录理由。验证：调整后重跑评测，指标与延迟符合结论预期
  - **2026-12-09 结论：三个配置都维持现状，一个都没改**。依据：① 重排增益 +0.0739 远大于 0.02 → `RERANK_ENABLED` 保持 `true`；② 候选池 30 → 100 只涨 +0.0028 却慢 60% → `RERANK_TOP_N` 保持 `30`；③ Recall@100 已饱和，调大 `RECALL_TOP_K` 对融合伤害无效 → 保持 `50`。验证：按此配置复跑评测，hit@5 0.9874 / MRR@5 0.9041 / p50 1609 ms，与结论预期一致

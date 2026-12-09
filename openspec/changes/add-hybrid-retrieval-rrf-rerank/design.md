# Design

## Context

见 `proposal.md` - Why（动机）。这里只记录影响实现方案的现状事实与调研结论：

**现有链路**：`app/agents/tools.py::retrieve_insurance_clause` → `app/rag/__init__.py` 的全局 `retriever` → `app/rag/retriever.py::ParentChunkRetriever.retrieve()` → Milvus `asimilarity_search(query, k=k, fetch_k=10, expr="product_id == X", reranker=<DashScope gte-rerank-v2>)` → 取 `parent_id` 去重 → PostgreSQL `parent_chunks` 查父块 → 按检索顺序返回。

**collection 现状**：`insurance_collection` 由 `langchain_milvus` 的 `Milvus(builtin_function=BM25BuiltInFunction(analyzer_params={"type": "chinese"}), vector_field=["dense", "sparse"])` 创建，即**已经具备 dense + BM25 sparse 双向量字段**，中文 analyzer 已生效。这意味着稀疏路召回不需要改 schema、不需要重建 collection、不需要重新入库。

**已实测的失效点**（上一个变更 `switch-embedding-to-bge-m3` 的任务 5.2 记录）：走 `ParentChunkRetriever` 完整链路时 rerank 返回 `401 InvalidApiKey`——`deploy/milvus/user.yaml` 里的 DashScope key 已失效。

**本机环境事实**：
- MacBook Pro M4 / 16GB，**arm64**；docker 29.8.0（aarch64）。
- Ollama 0.40.21 在跑，`bge-m3`（1024 维）已拉取。**Ollama 没有 `/api/rerank` 端点**（实测 `POST /api/rerank` → `404 page not found`）。
- HF 主站不可达（`curl` 返回 `000`），**`hf-mirror.com` 与 `modelscope.cn` 可达**（均返回 200）。
- Python 3.14.5 venv。实测：`torch` 有 cp314/macos-arm64 wheel（2.11.0），但 **`onnxruntime` 没有 cp314/macos-arm64 wheel**（`pip download` 报 "No matching distribution"）。
- `brew install llama.cpp` 可用（当前稳定版 **1.1.1**，尚未安装）。

**2026 年本地 rerank 方案调研结论**（决定了 D1）：

| 方案 | 本机可用性 | 结论 |
|---|---|---|
| HuggingFace TEI | 官方镜像**只有 amd64**（`ghcr.io/v2/.../manifests/cpu-1.8` 的 platform 列表只有 `linux/amd64`），本机 arm64 需模拟 | 否决 |
| Ollama | 无 `/api/rerank` 端点 | 否决 |
| vLLM / Xinference | 部署重（容器 + 模型管理），rerank 非主场景 | 否决（本次） |
| 进程内 torch + FlagEmbedding | 可行但给 agent-service venv 加数百 MB 依赖，且 FlagEmbedding 与 transformers 5.x 存在版本耦合风险 | 否决（本次） |
| **llama.cpp `llama-server` + GGUF** | arm64 原生、`brew` 可装、`/v1/rerank` 开箱可用 | **采纳** |

**GGUF 量化档位实测体积**（`gpustack/bge-reranker-v2-m3-GGUF`，来自 HF API `?blobs=true`）：

| 量化 | 体积 |
|---|---|
| FP16 | 1106 MiB |
| Q2_K | 349.5 MiB |
| Q4_K_M | 418.1 MiB |
| Q8_0 | 606.2 MiB |

> ⚠️ **截图里的"量化后体积 <200MB"对本模型不成立**：最小的 Q2_K 也有 349MiB（567M 参数 int4 ≈ 280MiB + 元数据/词表）。规划磁盘与内存预算时以实测体积为准，不要按 <200MB 估。

## 本机实测基线（2026-12-08，Apple M4 / 16GB / macOS）

不是估算，是在这台机器上真跑出来的数字（llama.cpp 1.1.1 + `gpustack/bge-reranker-v2-m3-GGUF`）：

**权重与校验**

| 档位 | 文件大小 | sha256（前 16 位） |
|---|---|---|
| Q8_0 | 635,676,416 B = 606.2 MiB | `a43c7c9b11a4c151` ✅ 与 HF LFS id 一致 |
| Q4_K_M | 438,376,864 B = 418.1 MiB | — |

**内存占用（关键结论：几乎不占 swap）**

- 进程 footprint（`footprint -p`）：**174 MB**（Q8_0）/ 220 MB（Q4_K_M）。
- `vmmap` 显示 `mapped file 797.3M virtual / 33.7M resident`——**权重是 mmap 出来的 file-backed 页，落在 page cache 里，macOS 在内存紧张时可以随时回收，不产生 swap**。
- 实测：连续 3 次 30 条重排前后，`vm.swapusage` 从 5025.06MiB → 5017.06MiB（**不升反降**）。
- 结论：在这台已经 swap 了 5GB 的机器上，起 reranker **不会加剧内存压力**——因为它用的是可回收的 page cache，而不是匿名内存。

**重排延迟（30 条候选 × 376 字中文条款，本机 CPU，n_threads=4）**

| 候选数 | 耗时 |
|---|---|
| 10 | 0.70 s |
| 20 | 1.38 s |
| 30 | 2.09 s |

线性关系，约 **70ms / 候选**。BERT 类 cross-encoder 在 llama.cpp 走 CPU（无 Metal 加速），这是延迟的主要来源。

**排序正确性**：query「等待期是多久，期间内出险赔不赔」× 30 条合成条款 → top-2 命中「等待期」「犹豫期」，符合语义。

**Q8_0 vs Q4_K_M（推翻预期）**

| | Q8_0 | Q4_K_M |
|---|---|---|
| 30 条耗时 | 2.08–2.16 s | 2.17–2.35 s |
| 进程 footprint | 174 MB | 220 MB |
| top-5 排序 | — | 与 Q8_0 **完全一致（5/5 重合）** |

Q4_K_M **既不更快、也没更省进程内存**，唯一优势是磁盘少占 190MB。本机磁盘余量 155GB，**没有理由牺牲质量换磁盘** → 默认 Q8_0。

**`--ubatch-size` 的必要性（已实证）**：同一份 824 字长条款做单条重排——

- 默认（`n_ubatch=512`，日志会打 `setting n_batch = n_ubatch = 512`）：**HTTP 500** `input (519 tokens) is too large to process`，整个请求 3ms 内失败；
- 调大到 2048：**HTTP 200，0.18s**，且短而对题的条款正确排前（2.08 vs 0.05）。

→ **`--batch-size 2048 --ubatch-size 2048` 是必选项，不是优化项。**

**检索链路端到端实测（2026-12-08，本机，product 1 已入库 330 父块 / 354 子块）**

query：「重疾险的等待期是多久，等待期内出险赔不赔」，`k=3`、`product_id=1`：

| 环节 | 实测 |
|---|---|
| 稠密路召回 | 50 条 |
| 稀疏路（BM25）召回 | 50 条 |
| RRF 融合后（截断到 `RERANK_TOP_N`） | 30 条 |
| 重排耗时 | **2.17s**（30 条，CPU） |
| 检索总耗时 | **2.25s**（其中召回+融合仅 113ms） |
| 重排分数区间 | 最高 +2.30 / 最低 -6.22 |
| 最终父块顺序 | 与 cross-encoder 分数序**逐项一致**（已用同一批候选独立复算比对） |

> **重排占了总耗时的 96%**，召回+融合加起来 113ms。所以「要不要开重排」这个决策
> 几乎等价于「要不要多花 2.2s」——这就是 D8 里把 `RERANK_ENABLED` 做成配置开关的
> 原因，也是评测必须量化重排增益的原因。

**降级路径实测**：把 reranker 指向没人监听的端口 → `rag_rerank_degraded` 告警、
`rerank_degraded=True`、检索**正常返回 3 个父块**，总耗时降到 113ms（不重排）。

**单路失败实测**：稀疏路抛异常 → `rag_recall_path_failed` 告警、`sparse_hits=0`、
`dense_hits=50`，稠密路候选照常进入融合，检索**正常返回**。

## 消融网格实测结论（2026-12-09，由 `add-rag-retrieval-eval` 回写）

D8 规定「质量结论由评测集给出」，三个必答问题现在都有数据了。
评测集：**159 条用例 / 4 个产品 / 4 种险种**（critical_illness、medical、life、accident），
全部人工核对过条款原文。5 个消融配置**候选池统一 100**（否则不可比，且 Recall@100 会被池子卡住）；
另跑一次生产配置（池 30）作为基准。

| 配置 | hit@5 | recall@5 | mrr@5 | ndcg@10 | recall@100 | p50(ms) |
| --- | --- | --- | --- | --- | --- | --- |
| **production**（池 30） | **0.9874** | **0.9696** | **0.9041** | 0.9168 | 0.9937 | **1609** |
| dense_only（池 100） | 0.9623 | 0.9444 | 0.8486 | 0.8747 | 1.0000 | 42 |
| sparse_only（池 100） | 0.7862 | 0.7631 | 0.6483 | 0.6987 | 0.9140 | 7 |
| hybrid_rrf（池 100） | 0.9434 | 0.9235 | 0.8146 | 0.8457 | 1.0000 | 38 |
| dense_rerank（池 100） | 0.9874 | 0.9696 | 0.9048 | 0.9194 | 1.0000 | 2459 |
| hybrid_rerank（池 100） | 0.9874 | 0.9696 | 0.9051 | 0.9196 | 1.0000 | 2572 |

### 问 1：融合是否伤害召回？——**伤害排序质量，但 D11 规定的判据看不见**

按 D11 的判据（比 Recall@100）：hybrid_rrf 1.0000 = dense_only 1.0000 →「没有伤害」。
**但 top-5 段全线变差**：hit@5 −0.0189、recall@5 −0.0209、mrr@5 −0.0340、ndcg@10 −0.0290。

**D11 的判据太粗**：Recall@100 在候选池 100 下两边都饱和，检测不到真实存在的伤害。
评测运行器的 Q1 结论已改成**同时比 top-5 段指标**。

机制与 D8 的预判一致：「RRF 对各路等权重，弱路的候选会挤掉强路的好文档」。
**调大 `RECALL_TOP_K` 对此没用**（Recall@100 已饱和），要减少伤害得**对弱路降权**（加权 RRF）。

实例级证据（不只是均值上的 −0.02）：用例 `cri-001-043`「赔款金额一时定不下来，会先付一部分吗」
在 `dense_only` 里排第 10、重排后是**第 1 位**，但**双路 RRF 融合后它从 production 的候选池里整个消失**
（池 30，连 hit@100 都是 0）——同一轮里它在 `sparse_only` 完全召不回。
目标小节被无关的 BM25 候选挤出池子，这就是「融合在伤害」的具体形态。

### 问 2：重排增益值不值延迟？——**值，保持 `RERANK_ENABLED=true`**

`hybrid_rerank` 相对 `hybrid_rrf`：nDCG@10 **+0.0739**、p50 **+2535 ms**。
判据（增益 < 0.02 且延迟 ≥ 2s）不满足 → 保持开启。

另外两条**配置级**结论：

- **开着重排时融合几乎不贡献**：dense_rerank 0.9194 vs hybrid_rerank 0.9196（+0.0002），
  且 hybrid 还慢 114 ms。这正是 D8 说的「RRF 只承诺合并剪枝，cross-encoder 才是唯一提质环节」。
  **但先别关稀疏路**——本次评测集的精确型用例 dense 路也能满分，
  说明评测集里没有真正考验 BM25 的专名/条款号型 query，「稀疏路没用」的证据不足。
- **不要把候选池从 30 调大**：池 30 → 100，nDCG@10 只涨 +0.0028，p50 却从 1609 ms 涨到 2572 ms（+60%）。
  维持 `RERANK_TOP_N=30` / `RECALL_TOP_K=50`。

### 问 3：分层表现——BM25 精确型满分、语义型塌掉

| 配置 | 精确引用型（n=73）hit@5 / ndcg@10 | 语义改写型（n=86）hit@5 / ndcg@10 |
| --- | --- | --- |
| sparse_only | 1.0000 / 0.9356 | **0.6047 / 0.4977** |
| hybrid_rrf | 1.0000 / 0.9714 | 0.8953 / 0.7391 |
| hybrid_rerank | 1.0000 / 0.9762 | 0.9767 / 0.8715 |

重排的增益高度集中在语义型：精确型 **+0.0048**、语义型 **+0.1324**、总体 **+0.0739**。
**总体均值同时高估了重排在精确型上的价值（约 15 倍）、低估了它在语义型上的价值（约 44%）**——
两个方向相反的效应互相抵消，看均值会得出「重排只值 +7 个点」的错误结论。

### 门禁阈值（已落地）

`EVAL_MIN_HIT_RATE_AT_5=0.95`（基线 0.9874）、`EVAL_MIN_MRR_AT_5=0.88`（基线 0.9041）。
真正起作用的是 MRR——hit_rate@5 在召回这一项上接近饱和（159 条只漏 2 条），
MRR 衡量的是排序质量。实测「关掉重排」会把 MRR@5 打到 0.815，0.88 能抓住这种真退化。

> 复跑记录：2026-12-09 22:12 用同一套 fixture、同一个重排模型重跑全网格，
> 与 18:44 那轮**未命中用例完全一致**（同样 2 条、同样的名次），
> 指标一致到小数点后 3 位（差异只出现在 BM25 的平局顺序上），说明评测可复现。

## 融合与重排的分工（联网调研结论，2026-12-08）

「多路召回 → RRF 融合 → cross-encoder 重排」不是三选一，也不是两个互斥方案，而是**串联的三级**。一个容易踩的误解是把 RRF 和 cross-encoder 当成「融合重排的两种做法」——实际上它们分属不同层级：

| 阶段 | 职责 | 读正文？ | 成本 | 可否缺席 |
|---|---|---|---|---|
| 多路召回 | 决定候选池里**有什么** —— 质量天花板 | 否 | 各路一次 search | 否（本项目是双路） |
| RRF 融合 | 合并多路 + **去重** + **剪枝**到固定候选数 | 否，只看名次 | ~0ms，纯 CPU | 仅当只有一路时（此时是空操作） |
| cross-encoder 重排 | 在候选池内**精排**，决定谁在前 | 是，逐对精读 | 本机 70ms/候选 | 可以（降级为 RRF 序） |

二选一发生在**每一层内部**：融合层选 RRF 还是归一化加权分数，重排层选 cross-encoder 还是 ColBERT / LLM-as-reranker。**跨层不是二选一**。

**关键实证（联网调研的消融实验汇总）**：

1. **融合可能伤到强召回器**：RRF 对两路**等权重**。当某一路明显更弱时，弱路的候选会挤掉强路的好文档，融合后的 Recall@100 可能**低于**单路；而重排只能重排池内文档，捞不回被挤掉的 → 融合可能成为净负收益。
2. **重排的收益取决于召回器强弱**：召回器越弱，重排增益越大；召回器已经很强时重排增益小甚至为负（实验中出现过 `dense+rerank` 打平甚至反超 `dense-only` 的情况）。
3. **候选池深度决定重排上限**：正确条款没进池，重排永远救不回来；重排 10~20 条常常不如重排 50 条，因为池子太浅。
4. **实测收益区间很宽**：常见报告是 `hybrid+rerank` 相对 `hybrid` 在 nDCG@10 上 +0.03~+0.09，但也有 +0.007（延迟却 ×56）的情况 —— **收益区间太宽，必须实测，不能照搬别人结论**。
5. **保险条款场景要额外打折**：条款检索里「第 X 条」「某专名」这类**精确引用型** query 恰好是 BM25 稀疏路的强项、cross-encoder 的弱项，总体均值会**高估**重排收益。

**因此本设计对两级的定位**（落到 D8）：

- RRF = **零成本的合并 + 剪枝器**，**不承担提质责任**；
- cross-encoder = **唯一的提质环节**，也是唯一需要被实验证伪的环节。

## Goals / Non-Goals

**Goals:**
- 检索链路端到端可用：不再依赖任何失效的云端 key。
- 多路召回 + RRF 融合（**合并/剪枝**）+ cross-encoder 精排（**唯一提质环节**），且每一环都可单测；两级的质量收益由 `add-rag-retrieval-eval` 的消融网格用数据判定，不靠设计假设。
- 重排服务不可用时检索**不失败**（可用性优先于排序质量）。
- 条款内容与用户 query 全程不出本机。

**Non-Goals:**
- 不换 embedding 模型（仍是 `bge-m3`），不动 collection schema，不重建向量库。
- 不做 LLM 查询改写（query expansion）多路召回——RRF 实现天然支持 N 路，加一路只需加一个 `search` 调用，留作后续扩展。
- 不做 MMR 多样性去冗余、不做召回质量自动化评测集（先上正确性契约，评测集另开变更 `add-rag-retrieval-eval`，该变更以本变更为前置）。
- 不做加权 RRF / 学习式融合、不做 ColBERT 等 late-interaction 备选重排、不做「两路并集直接喂重排」——理由见 D8。
- 不做远程 rerank API（SiliconFlow / Cohere / Voyage）接入——与 `rag-embedding` 的本地化约束冲突；架构上 reranker 是可插拔的 HTTP 客户端，将来要接只需加一个 provider 实现。

## Decisions

### D1：cross-encoder 用 `llama-server` + GGUF，以 HTTP 客户端接入

- **方案**：`brew install llama.cpp` 装 `llama-server`，用 `gpustack/bge-reranker-v2-m3-GGUF` 的 **Q8_0**（606MiB）权重启动：

  ```
  llama-server -m <model>.gguf \
    --embedding --pooling rank --reranking \
    --batch-size 2048 --ubatch-size 2048 \
    --host 127.0.0.1 --port 8081
  ```

  agent-service 侧新增 `app/rag/reranker.py`，`POST {base_url}/v1/rerank`，body `{"model": "...", "query": "...", "documents": [...], "top_n": N}`，解析 `{"results": [{"index": int, "relevance_score": float}]}`。
- **理由**：arm64 原生、零 Python 依赖（重量全在独立进程里，agent-service 保持轻）、接口是 Jina 兼容格式（社区通用）、模型与引擎可独立升级。
- **关键细节（踩坑点，必须写进启动脚本与文档）**：
  - `--embedding --pooling rank --reranking` **三个 flag 缺一不可**。`--reranking` 只开端点，`--pooling rank` 才让模型对 query–passage 对打分（不加会返回退化分数）。
  - **必须显式调大 batch**：`llama-server` 默认物理 batch 512 tokens，超长 query+passage 对会返回 HTTP 500（`input (840 tokens) is too large to process`），且**一个坏 pair 会让整批请求失败**。`--batch-size 2048 --ubatch-size 2048` 可覆盖，且实测常驻内存无明显变化。
  - `/health` 在模型加载完成前返回 **503**，客户端要区分"还没起来"和"挂了"。
- **备选与否决理由**：
  - TEI 容器：amd64-only，本机跑不了 → 否决。
  - Ollama：无 rerank 端点 → 否决。
  - 进程内 torch：给业务服务引入数百 MB 依赖与 transformers 版本耦合，且 Python 3.14 上的生态成熟度存疑 → 否决。
  - 走云 API：条款出本机，与既有 spec 冲突 → 否决。
- **量化档位**：默认 **Q8_0**（排序质量最好）。实测 Q4_K_M 在本机**既不更快、进程 footprint 也不更小**，唯一优势是磁盘少 190MB——本机磁盘余量 155GB，没有理由为省磁盘牺牲质量。**MUST NOT** 用 Q2_K 及以下（质量塌陷）。

### D2：RRF 融合放应用层，纯函数实现

- **方案**：新增 `app/rag/fusion.py::rrf_fuse(candidate_lists, k=60, top_n=None)`。输入是"多路 → 各自有序的候选列表"，输出是按 RRF 分数降序的候选列表。

  `score(d) = Σ_{i ∈ paths that contain d} 1 / (k + rank_i(d))`，`rank` 从 1 开始。
- **理由**：
  1. **只看排名不看分数**：BM25 分数无上界、余弦在 [-1,1]，直接加权相加量纲不一致，且分数分布随语料漂移；RRF 只用名次，天然免疫。这是 2026 年混合检索的默认做法。
  2. **多路名次只有应用层拿得到**：Milvus 内置 hybrid search 在服务端就把两路加权融合掉了，返回给应用层的只有一个混合分数，应用层无法再对"多路"做二次融合。
  3. **可单测**：`rrf_fuse` 是纯函数（输入 list，输出 list），不连 Milvus、不连模型，完全符合本仓库"测试不连外部服务"的约定。
  4. **可扩展**：加第三路（例如 LLM 查询改写）只需再加一路 `search` + 把列表传进 `rrf_fuse`，函数本身不用改。
- **`k` 的取值**：默认 **60**（业界惯例，Elasticsearch / 主流 RAG 框架默认值）。`k` 越大 → 各路的贡献越"平权"；`k` 越小 → 头部的名次差异被放大。
- **备选与否决理由**：
  - Milvus 内置 `RRFRanker`：只能融合两路（dense + sparse 的一次 hybrid search），且融合结果在服务端、拿不到每路名次 → 与"多路 + 应用层融合"的目标冲突 → 否决。
  - 分数归一化后加权求和（normalized weighted fusion）：需要每路的分数分布，BM25 分数难归一化，且需要评测集调权重 → 复杂度换不来确定性 → 否决。
- **与「保留 Milvus 内置 hybrid」的对比（备选与否决理由）**：若只想要「混合召回 + 重排」的最简形态，可以**保留 Milvus 内置 hybrid search**（服务端已完成融合）**只替换失效的 rerank**，本变更的增量就只剩「换掉 DashScope」。本次仍选应用层显式双路，理由是 **每路可观测**（「哪一路掉质量了」可定位）+ 纯函数可单测 + 为第三路留扩展点 —— **不是因为「应用层 RRF 融合质量更好」**，调研没有证据支持这一点。

### D3：多路召回 = 稠密向量路 + BM25 稀疏路，两路都带 product_id 过滤

- **方案**：在 `ParentChunkRetriever` 里显式发两次 `client.search()`：
  - 稠密路：`data=[embed_query(query)]`, `anns_field="dense"`；
  - 稀疏路：`data=[query]`（**原始文本**）, `anns_field="sparse"`——Milvus full-text search 会用 BM25 函数把文本转成稀疏向量再检索；
  - 两路都带 `filter=f"product_id == {product_id}"`。
- **理由**：collection 已建好 dense/sparse 双字段与中文 analyzer，零 schema 变更；两路互补（专名/条款编号 vs 语义改写）是 2026 年混合检索的默认组合。
- **关键约束**：**过滤必须在检索时做**（`filter` 参数），MUST NOT 先召回再过滤——先召回后过滤会让 `limit` 被别的产品占满，有效结果变少。
- **备选与否决理由**：
  - 保留 Milvus 内置 hybrid search（当前做法）：只做一路"看起来像两路"的混合，拿不到每路名次 → 与 D2 冲突 → 否决。
  - 加第三路 LLM 查询改写：收益不确定（多一次 LLM 调用的延迟 + 成本），本次先留扩展点 → 列为 Non-Goal。

### D4：重排结果到父块的展开语义保持不变，但顺序来源变了

- **现有语义**（保持）：子块 → 取 `parent_id` → 去重保序 → 查 PostgreSQL `parent_chunks` → 按 `parent_ids` 顺序返回。
- **变化**：去重前的**子块顺序**从"Milvus 混合分"变成"cross-encoder 分数序"（降级时为 RRF 序）。因此同一个父块出现的位置 = 它最佳子块的位置，语义更正确（原来也是这个语义，只是排序依据变了）。
- **父块去重后数量可能少于 `k`**：多个子块可能属于同一父块。这是既有行为，不改。

### D5：重排不可用时降级而不是失败

- **方案**：`Reranker.rerank()` 遇到连接失败 / 超时 / 非 2xx，抛 `RerankUnavailableError`；`ParentChunkRetriever` 捕获后 **降级为直接使用 RRF 排序**（取前 `k`），记录 WARN 日志，检索正常返回。
- **理由**：精排是"锦上添花"，不是"生死攸关"。`llama-server` 可能没启动、可能在加载模型（503）、可能端口被占。让这些情况导致整个工具调用失败，是把一个可选优化变成硬依赖。
- **代价**：降级时排序质量下降（RRF 序 ≠ 精排序），用户无感但排序变差——这是有意的取舍，可用日志事后统计降级率。
- **备选与否决理由**：
  - 重排失败即抛错：一次模型没起来就让保险顾问答不了问题 → 否决。
  - 重排失败即返回空结果：更糟 → 否决。

### D6：候选数上限是硬约束，不是建议

- **方案**：`RERANK_TOP_N`（默认 **30**）限制送进 cross-encoder 的候选数；每路 `RECALL_TOP_K`（默认 **50**）限制单路召回量。
- **理由**：cross-encoder 是 O(候选数 × 文本长度²) 的开销。**本机实测延迟线性增长：10 条 0.70s / 20 条 1.38s / 30 条 2.09s（约 70ms 一条）**。业界参考：100 篇重排约 45–95ms（T4 GPU），1000 篇约 890ms；也有项目实测 2114 篇语料、depth 20 下重排增加 2.1–2.3s p50，最终因超 1.0s 预算直接关掉了重排。
- **结论**：候选数**必须**在配置里显式存在且有上限默认值，否则"多加一路召回"就会线性放大延迟。
- **默认值取舍**：本项目检索是 Agent 的一次工具调用，30 条 = +2.1s（对话体感明显）；20 条 = +1.4s（排序质量损失很小，因为 RRF 融合后的头部本来就更集中）。**默认取 30（质量优先），并在配置注释里写明"响应优先就调到 15~20"**。

### D7：重排输入用子块全文（含章节路径前缀）

- **方案**：送入 reranker 的 `documents` 用子块的 `page_content`——现有入库时已经把 `section_path` 前置拼到正文里了，天然带章节语义，无需额外拼装。
- **注意**：`llama-server` 侧 8k 上下文不是问题，但**物理 batch 512 tokens 的坑是真问题**（D1），所以启动参数里的 `--batch-size 2048` 不是可选项。

### D8：RRF 只承诺「合并与剪枝」，重排才是提质环节；质量结论由评测集给出

- **决策**：
  1. `rrf_fuse` 的契约**只保证**「多路去重」「只看名次」「稳定排序」「可截断」，**不承诺**「融合后的顺序比单路更好」。
  2. `RERANK_ENABLED` 默认 `true`（质量优先），但**允许仅靠配置**关掉重排、退回纯 RRF 序。这正是调研结论的落地形态 —— **「只做融合不做重排」是一个一等公民运行模式，不是异常路径**。
  3. 本变更的验收口径 = **契约正确 + 输出可被评测消费**；**质量验收**由 `add-rag-retrieval-eval` 的消融网格给出。
- **消融网格（交付给 `add-rag-retrieval-eval`）**：至少包含 5 个配置，各自独立度量：

  | 配置 | 用途 |
  |---|---|
  | dense only | 单路基线（最强单路） |
  | sparse only | 单路基线（BM25 专名路） |
  | hybrid (RRF) | 验证融合**是否伤害**召回 |
  | dense + rerank | 验证「跳过融合」是否更好 |
  | hybrid + rerank | 完整链路 |

  关键判据：
  - **hybrid 的 Recall@100 是否 ≥ 最强单路的 Recall@100**。若更低 → RRF 在挤掉好文档，需调大 `RECALL_TOP_K`（给池子留余量），必要时才对弱路降权（本次不预先实现加权 RRF，等评测结论）。
  - **hybrid+rerank 相对 hybrid 的 nDCG@10 增益**，以及**延迟增量**（本机 70ms/候选 × 候选数）。若增益 < 0.02 而延迟 +2s，按响应体验应把 `RERANK_ENABLED` 调成 `false`。
  - 按 query 类型**分层**统计（精确引用型 vs 语义改写型），**不用总体均值下结论**。
- **不做的事**（明确划界，避免过度设计）：
  - 不实现加权 RRF / 学习式融合 —— 无评测数据支撑，调不出好参数；
  - 不实现 ColBERT 等 late-interaction 备选重排 —— 部署与复杂度成本高，cross-encoder 先跑通再谈；
  - 不实现「把两路并集直接喂重排」—— 候选翻倍 → 本机延迟从 2.09s 涨到约 4s，不可接受。RRF 的现实价值正是**零成本地把并集剪到固定候选数**。

## Risks / Trade-offs

- **[重排服务未启动 → 排序质量静默下降]** → 降级路径保证可用性；日志记录 `rerank degraded` 与原因，用日志统计降级率，而不是让用户"感觉今天答得不好"。
- **[重排增加延迟]** → D6 的候选数上限 + 本机 llama-server；**本机实测 30 条候选 = +2.09s**（CPU，70ms/候选）。日志记录重排耗时，超过阈值打 WARN；响应敏感场景把 `RERANK_TOP_N` 降到 15~20（1.0~1.4s）。**重排是否值得开，最终由 D8 的评测数据决定**（增益 < 0.02 而延迟 +2s → 关掉）。
- **[RRF 等权融合可能挤掉强路的好文档]** → 这是本变更最大的质量风险，且**只在评测集上才看得见**（调研中出现过融合后 Recall@100 低于单路、导致 `dense+rerank` 反超 `hybrid+rerank` 的案例）。缓解：评测网格必须单独报告 hybrid 的 Recall@100；发现下降时优先调大 `RECALL_TOP_K`（给池子留余量），必要时才对弱路降权。**本次不预先实现加权 RRF**。
- **[重排在「精确引用型」query 上收益小]** → 保险条款里「第 X 条」「某专名」类查询是稀疏路强项、cross-encoder 弱项，总体指标会**高估**收益。缓解：评测集分层统计 + `RERANK_ENABLED` / `RERANK_TOP_N` 可配（响应敏感场景直接关重排）。
- **[候选池深度不足会封死重排的收益上限]** → `RECALL_TOP_K`（50）与 `RERANK_TOP_N`（30）的关系需要评测校准：池子太浅，重排只能「重排错的集合」。缓解：两者都是配置项，先按默认值跑评测再定。
- **[GGUF 量化精度损失]** → 默认 Q8_0；Q4_K_M 作为内存吃紧时的退路；MUST NOT 低于 Q4。
- **[BM25 中文分词质量]** → collection 的 analyzer 已用 `{"type": "chinese"}`；BM25 路的价值在于专名/编号，若后续发现分词拖垮召回上限，再考虑换成自定义词典——本次不处理。
- **[两路都召不到 → 返回空]** → 现有行为不变（`retrieve` 返回空列表，工具返回空给模型）；重排不改变这一点。
- **[HF 主站不可达]** → 权重下载走 `hf-mirror.com`；命令写进 README 与 `.env.example` 注释。

## Migration Plan

1. **装引擎**：`brew install llama.cpp` → `llama-server --version`。
2. **下权重**：`curl -L -o bge-reranker-v2-m3-Q8_0.gguf https://hf-mirror.com/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/bge-reranker-v2-m3-Q8_0.gguf`（约 606MiB），校验体积与 sha256。
3. **起服务**：`llama-server -m ... --embedding --pooling rank --reranking --batch-size 2048 --ubatch-size 2048 --host 127.0.0.1 --port 8081`；`curl localhost:8081/health` 返回 `{"status":"ok"}`（模型加载前是 503）。
4. **手测接口**：`POST /v1/rerank` 传一条"等待期"与一条"免责"条款，确认相关条款 `relevance_score` 更高。
5. **改代码**：按 `tasks.md` 顺序实现（RRF 纯函数 → reranker 客户端 → retriever 多路召回 → 配置 → 删 DashScope）。
6. **改 Milvus 配置**：`deploy/milvus/user.yaml` 移除 DashScope rerank provider（**不影响 BM25**，BM25 由 collection schema 决定，与 user.yaml 无关），重启 Milvus。
7. **端到端验证**：子块入库 → 走 `retrieve_insurance_clause` → 确认返回父块顺序由重排决定，且日志中无降级。
8. **回滚**：把 `.env` 里 `RERANK_ENABLED=false` 关掉重排（退化为纯 RRF 排序），无需改代码；DashScope 重排**不恢复**（key 已失效）。
9. **质量验收（依赖 `add-rag-retrieval-eval`）**：跑 D8 的 5 配置消融网格 → 输出各配置的 hit_rate/recall/MRR/nDCG + 延迟 → 据此在**配置层**（不改代码）调整 `RERANK_ENABLED` / `RERANK_TOP_N` / `RECALL_TOP_K` → 把结论回写本文件。

## Open Questions

- 评测集已由 `add-rag-retrieval-eval` 变更承接（该变更**以本变更落地为前置**）。本变更只需保证**分段观测字段齐备且字段名稳定**，让评测报告能把「指标掉了」归因到具体环节（见 tasks 7.6）。**三个问题（D8）已由 2026-12-09 的消融网格回答**，结论见上文「消融网格实测结论」小节：
  ① **融合确实伤害了排序质量**（top-5 段指标全线下降 1.9~3.4 个点），但 D11 原定的「比 Recall@100」判据因饱和而看不见——判据已修正为同时比 top-5 段；
  ② **重排增益 +0.0739 值得 +2535 ms**，保持 `RERANK_ENABLED=true`；候选池维持 30 不要调大；
  ③ **BM25 精确型满分、语义型塌掉（0.4977）**，重排的增益集中在语义型（+0.1324）。
- `llama-server` 是否要做成开机自启（launchd / docker compose 服务）？本次先按手工启动 + 降级兜底，自动化留给运维层。
- 第三路召回（LLM 查询改写）是否值得引入？待评测集数据出来后再定。

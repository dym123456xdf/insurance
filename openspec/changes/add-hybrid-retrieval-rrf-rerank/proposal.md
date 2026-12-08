# Proposal

## Why

保险条款检索目前是**一条腿走路**，而且那条腿还瘸了。

- **只有一路召回**：当前 `ParentChunkRetriever` 只做一次 dense 向量检索（`asimilarity_search`），靠 `Milvus` 内置的 hybrid search 把 dense + BM25 sparse 两路揉在一起。这不是真正的"多路召回"——两路的原始排名在 Milvus 内部就被加权融合掉了，应用层拿不到每路的名次，也就没法做后续的 RRF 融合、更没法做"某路召回质量突然掉了"的可观测性分析。
- **重排环节是坏的**：重排走的是 Milvus 内置 rerank function（`deploy/milvus/user.yaml` 里配的 DashScope `gte-rerank-v2`），但那个 key **已失效，实测返回 `401 InvalidApiKey`**。也就是说当前链路是「向量召回 → 重排直接失败」，整条检索在生产上是不可用的。
- **重排模型选型不对**：截图里的 `bge-reranker-v2-m3`（BAAI / 2024-03 / 567M / 8k / Apache 2.0）才是中文社区主流选择：多语言（100+ 语言，含中文）、长上下文（8k，条款长句不截断）、Apache 2.0 可商用、量化后体积小、部署成本低。`gte-rerank-v2` 是云厂商托管模型，要 key、要联网、条款内容要出本机——与本项目 `rag-embedding` spec 里"条款与对话内容 MUST NOT 离开本机"的既有约束直接冲突。

2026 年本地跑 `bge-reranker-v2-m3` 的**主流做法**已经收敛：`llama.cpp` 的 `llama-server` + GGUF 量化权重（`--embedding --pooling rank --reranking`，暴露 `/v1/rerank`）。理由很硬：

- HuggingFace TEI 官方镜像**只有 amd64**，本机 M4 是 arm64，跑不了（要 qemu 模拟，慢到不可用）；
- Ollama **没有 `/api/rerank` 端点**（实测 404），它只能做 embedding；
- vLLM / Xinference 部署重，且 rerank 不是它们的主场景。

而「多路召回 → RRF 融合 → cross-encoder 重排」也已经是 2026 年 RAG 检索层的标准三段式：稀疏路抓专名/条款编号，稠密路抓语义改写，RRF 用**排名**（而不是分数）融合两者（BM25 分数无界、余弦在 [-1,1]，加权相加量纲不一致且会漂移），最后用 cross-encoder 做"最后一公里"精排。

## What Changes

- **移除失效的 DashScope 重排**：删除 `app/rag/retriever.py` 中的 `create_cross_encoder_ranker()`（Milvus 内置 `FunctionType.RERANK` + `provider="ali"`）与 `deploy/milvus/user.yaml` 里的 DashScope 凭据。**BREAKING**：重排不再由 Milvus 承担。
- **召回改为应用层显式的多路并行**：
  - 路 1 **稠密语义路**：`bge-m3` 向量 → `client.search(anns_field="dense")`；
  - 路 2 **稀疏关键词路**：原始 query 文本 → `client.search(anns_field="sparse")`（Milvus full-text search，走 collection 里已建好的 BM25 中文 analyzer）；
  - 两路都带 `product_id == {product_id}` 过滤条件，MUST NOT 先召回再过滤。
- **新增 RRF 融合**：新增纯函数 `rrf_fuse()`，`score(d) = Σ 1/(k + rank_i(d))`，`k` 默认 60 可配置。融合只看名次不看分数。**为什么放应用层**：多路的原始名次只有应用层拿得到；且纯函数可单测，符合本仓库"测试不连外部服务"的既有约定。
- **新增 cross-encoder 重排**：新增 `app/rag/reranker.py`，通过 HTTP 调用本地 `llama-server` 的 `/v1/rerank`（Jina 兼容格式：`{model, query, documents, top_n}` → `results[].index/relevance_score`），模型默认 `bge-reranker-v2-m3`。送入重排的候选数默认 30（可配置），避免重排延迟随候选数爆炸。
- **重排不可用时降级**：reranker 连接失败 / 超时 / 5xx 时，检索 MUST NOT 整体失败，降级为直接使用 RRF 排序结果，并在日志中记录降级原因与 warn 级别。
- **新增配置项**（`RAGSettings`）：`RERANK_ENABLED` / `RERANK_BASE_URL` / `RERANK_MODEL` / `RERANK_TIMEOUT` / `RERANK_TOP_N` / `RECALL_TOP_K` / `RRF_K`。
- **检索可观测性**：日志记录每一路的召回数、融合后候选数、重排耗时、是否降级、最终返回数。
- **明确两级分工与验收口径**：RRF 定位为「零成本的合并 + 剪枝」，**不承诺融合后的顺序质量**；cross-encoder 定位为「**唯一的提质环节**」，也是唯一需要被实验证伪的环节。二者**串联而非二选一**（二选一发生在每一层内部）。本变更的验收是「契约正确 + 观测字段齐备」，**质量结论由 `add-rag-retrieval-eval` 的消融网格给出**；同时支持**仅通过配置**关闭重排、退回纯 RRF 序（`RERANK_ENABLED=false` 是一等公民运行模式，不是异常路径）。

## Capabilities

### New Capabilities

- `rag-retrieval`: 定义 RAG 检索层的能力契约——多路召回（稠密语义路 + 稀疏关键词路）、RRF 排名融合、基于本地 cross-encoder（`bge-reranker-v2-m3`）的重排、重排不可用时的降级、以及重排结果到父块的有序展开。

### Modified Capabilities

（无。`rag-embedding` 覆盖的是向量化链路，本次不动 embedding 模型与向量库 schema。）

## Impact

- **代码（新增/修改）**：
  - `agent-service/app/rag/retriever.py`——重写召回链路（多路搜索 → RRF → 重排 → 父块展开），删除 DashScope rerank；
  - `agent-service/app/rag/fusion.py`（新）——RRF 融合纯函数；
  - `agent-service/app/rag/reranker.py`（新）——llama-server `/v1/rerank` HTTP 客户端与错误类型；
  - `agent-service/app/core/config.py`——`RAGSettings` 新增检索/重排配置项；
  - `agent-service/.env.example`——新增配置项样例与本地 reranker 启动说明；
- **基础设施**：`deploy/milvus/user.yaml` 移除 DashScope rerank provider；本机新增 `llama-server` 常驻进程（`brew install llama.cpp`）+ GGUF 权重文件；**Milvus collection schema 不变**（dense/sparse 双字段与 BM25 analyzer 都在，稀疏路直接复用）。
- **测试（新增）**：`agent-service/tests/test_rag_fusion.py`（RRF 纯函数全分支）、`agent-service/tests/test_rag_reranker.py`（HTTP 请求/响应解析/降级，桩掉网络）。
- **依赖**：不引入新的 Python 依赖——重排走 HTTP，`httpx` 已是 `langchain`/`langchain-ollama` 的传递依赖（需在 `pyproject.toml` 中显式声明）。
- **风险点**：
  - **重排引入延迟**：cross-encoder 精排是 O(候选数 × 文本长度²) 的开销。本项目候选数默认压到 30，`llama-server` 跑在本机，延迟可控；但仍需在日志中记录耗时以便观察。**重排是否值得开由评测数据决定**（调研实测增益区间从 +0.007 到 +0.09 nDCG@10 都有，而延迟是硬开销）。
  - **融合可能反而伤害召回**：RRF 对两路等权重，弱路的候选会挤掉强路的好文档，融合后 Recall@100 可能低于单路，而重排只能重排池内文档、捞不回被挤掉的。这是本变更最大的质量风险，**只能靠评测集发现**，故本变更 MUST 输出稳定的分段观测字段供 `add-rag-retrieval-eval` 归因。
  - **`llama-server` 未启动时检索质量下降但不中断**：降级路径保证可用性，但排序质量会退回 RRF——这是有意的取舍，检索永远不能因为"精排服务没起来"而整体失败。
  - **GGUF 量化精度损失**：Q4_K_M 比 Q8_0 小约 30% 内存但排序质量有可测下降；默认推荐 Q8_0（606MiB，模型常驻约 800MiB），本机 16GB 内存无压力。

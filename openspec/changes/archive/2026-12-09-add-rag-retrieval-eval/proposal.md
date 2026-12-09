# Proposal

## Why

检索层马上要换成「多路召回 → RRF 融合 → cross-encoder 重排」（见进行中的 `add-hybrid-retrieval-rrf-rerank`），但项目里**没有任何能回答「检索到底变好了吗」的机制**：没有基准数据集、没有指标、仓库连 CI 都没有。

后果是具体的：`RRF_K` 取 20 还是 60、`RECALL_TOP_K` 放宽到多少、重排候选数 30 还是 50、要不要上 query 改写——全都只能凭手感调。而 `rag-embedding` spec 里反复强调的那类**静默失真**（换 embedding 模型维度相同却不重建 collection，旧向量留在库里，检索结果全是噪声且不报错），恰恰是**只有指标能发现**、靠看 demo 永远发现不了的问题。

评测集还必须**先于**后续的检索优化落地：没有 recall@k 基线，就无法判断 query 改写（`add-rag-query-rewriting`）到底带来多少收益，只能看 demo「感觉变好了」就上线。

## What Changes

- **新增 golden set 评测集**：`agent-service/data/eval/golden_set.jsonl`，每行一条「用户问题 → 期望命中的条款章节路径」。
  - 内容来源：LLM 基于条款正文批量生成候选问答，**人工逐条校验**后入库（LLM 只负责提效，不负责正确性）。
  - 覆盖 `products` 表中已 seed 的 12 个产品（`product_id` 1~12），按险种（medical / critical_illness / accident / life）分层抽样，初始目标 60~100 条。
- **新增预解析条款 fixture**：`agent-service/data/eval/fixtures/<product_id>.md`，存 MinerU 解析后的条款 Markdown。入库路径**不再依赖 MinerU 云端**，评测结果因此可复现、CI 可离线执行。
- **新增纯函数指标模块** `agent-service/app/rag/eval/metrics.py`：计算 hit_rate@k、recall@k、MRR@nDCG@k、检索延迟分位数。纯函数、不连外部服务，可按仓库既有约定单测。
- **新增评测运行器** `agent-service/evals/run_retrieval_eval.py`：读 golden set → 调 `ParentChunkRetriever.retrieve()` → 算指标 → 输出人读表格 + JSON 报告 → **以退出码表达是否达标**（阈值可配），任何 CI 都能直接接。
- **新增 GitHub Actions 工作流** `.github/workflows/retrieval-eval.yml`：起 Milvus / PostgreSQL / Ollama(`bge-m3`) / llama-server(`bge-reranker-v2-m3`) 四个依赖 → 入库 fixture → 跑评测 → 指标低于阈值则 job 失败。这是本仓库**第一个** CI 工作流。
- **新增评测结果可观测**：检索链路的日志字段（各路召回数、融合候选数、重排耗时、是否降级）落进评测报告，便于把「指标掉了」归因到具体环节。

## Capabilities

### New Capabilities
- `rag-retrieval-eval`: 定义 RAG 检索层的评测能力契约——评测集的数据契约与覆盖要求、指标定义与计算口径、评测运行器的执行契约与达标阈值、CI 中的评测门禁，以及评测过程中对本地服务可用性的依赖。

### Modified Capabilities
（无。`rag-retrieval` 描述的是检索链路本身的行为，本次不动它的任何 requirement——评测是**旁路**能力，只读地调用检索链路，不改变检索语义。）

## Impact

- **代码（新增）**：
  - `agent-service/app/rag/eval/__init__.py`、`metrics.py`（新）——指标纯函数；
  - `agent-service/app/rag/eval/golden_set.py`（新）——评测集数据契约的加载与校验（字段缺失/格式错/引用了不存在的 product_id 都要报错）；
  - `agent-service/evals/run_retrieval_eval.py`（新）——评测运行器；
  - `agent-service/evals/fixtures_to_collection.py`（新）——把条款 Markdown fixture 切分入库（复用 `RAGPipeline._chunk` 的切分逻辑，跳过 MinerU 解析）；
- **数据（新增）**：`agent-service/data/eval/golden_set.jsonl`、`agent-service/data/eval/fixtures/*.md`；
- **CI（新增）**：`.github/workflows/retrieval-eval.yml`；
- **配置**：`RAGSettings` 新增 `EVAL_MIN_HIT_RATE_AT_5`（默认 `0.80`）、`EVAL_MIN_MRR_AT_5`（默认 `0.60`）两个阈值项；
- **依赖**：不引入新的 Python 第三方依赖（`httpx` 已是传递依赖，会随 `add-hybrid-retrieval-rrf-rerank` 显式声明）；
- **前置依赖**：本变更**依赖 `add-hybrid-retrieval-rrf-rerank` 先落地**——评测要测的是「多路召回 + RRF + 重排」这条链路，链路没实现时评测无从谈起；
- **风险点**：
  - **CI 里跑不动**：Milvus standalone + Ollama 拉 `bge-m3` + llama.cpp 拉 GGUF 权重，CI 机器上首次拉模型约 2~3 GB，且 `bge-m3` 走 CPU 推理、M4 上 30 条重排实测 2.09s——评测 60 条用例的耗时在 CI 上会明显高于本地。设计里必须给出 CI 的时长预期与「超时即失败」的明确口径；
  - **评测集会漂移**：条款 PDF 更新后章节路径会变，golden set 的 `expected_section_paths` 就会失配，变成「假失败」。设计里必须给出 fixture 与 golden set 的版本绑定与失效检测；
  - **LLM 生成的标注有噪声**：人工校验能压住，但不能压到零。设计里必须说明「golden set 本身也是被测对象」——指标异常时要先怀疑标注，不能直接改检索代码。

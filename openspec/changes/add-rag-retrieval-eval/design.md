# Design

## Context

见 `proposal.md` - Why（动机）。这里只记录影响实现方案的现状事实与约束。

**被测对象**：`ParentChunkRetriever.retrieve(query, k, product_id) -> list[ParentChunk]`（`app/rag/retriever.py`）。`ParentChunk`（`app/rag/models.py`）自带两个可用作标注锚点的字段：

- `section_path: list[str]`——由 `RAGPipeline._chunk` 用 `MarkdownHeaderTextSplitter` 切出的标题路径，如 `["第六章 保险责任", "6.1 住院医疗"]`；
- `content: str`——父块正文。

父块存 PostgreSQL（`parent_chunks` 表），子块存 Milvus（`insurance_collection`），所以**一次检索需要向量库 + 数据库两个存储都在位**。

**数据现状**：

- `deploy/postgres/init/01-init-biz-schema.sql` 已 seed 12 个产品，`id` 1~12，险种覆盖 medical / critical_illness / accident / life。评测集直接引用这些 `product_id`。
- `agent-service/data/raw/kb/` 下有 10 份条款 PDF（对应 12 个产品，产品 4/5、10/11 共用同一份 PDF）。
- **PDF 解析走 MinerU 云端**（`RAGPipeline._parse_and_optimize`，需要 `MINERU_TOKEN`），再走一次 MiniMax 把解析结果整理成规范 Markdown。这条链路依赖密钥、依赖外网、每次结果都可能有细微差异。

**仓库现状**：

- **没有任何 CI**（无 `.github/`），没有 Makefile。测试靠 `agent-service/tests/run_tests_stdlib.py` 这个标准库运行器跑（约定：纯 `assert`、不连外部服务）。
- 依赖管理用 `uv`，Python 3.14，`dev` group 里只有 pytest / pytest-asyncio。
- 日志用 structlog（`app/core/logging.py`），`wrapper_class=structlog.stdlib.BoundLogger`。

**本机实测基线**（来自 `add-hybrid-retrieval-rrf-rerank` 的 design.md，同一台机器）：30 条候选重排 2.09s（约 70ms/候选，CPU 无 Metal 加速）；`bge-m3` 在 Ollama 中约 1.2GB；`bge-reranker-v2-m3` GGUF Q8_0 606.2 MiB，sha256 前 16 位 `a43c7c9b11a4c151`。

## Goals / Non-Goals

**Goals:**

- 任何一次检索链路的改动，都能用**同一条命令**得出可比较的指标数字，而不是靠体感。
- 指标计算本身是纯函数，能被仓库既有的「不连外部服务」的测试方式覆盖。
- 评测在持续集成中**能失败**：指标掉了就红，不达标绝不静默放过。
- 评测结果可追溯：报告里能看到「当时用的是哪个 embedding 模型、哪个重排模型、阈值是多少」。

**Non-Goals:**

- 不做答案质量评测（是否 hallucinate、答案是否 grounded）——那是 RAG 链路另一段（生成侧）的事，本变更只测**检索**。
- 不追求「评测覆盖全部 12 个产品」——先覆盖代表性产品并跑通链路，规模可后续扩。
- 不引入 LLM-as-judge 打分——本次只用可确定性复现的检索指标。
- 不改被测检索链路的任何实现逻辑（只加一条机器可读的降级日志事件，见 D6）。

## Decisions

### D1: golden set 用 JSONL，逐行一条用例

**选择**：`agent-service/data/eval/golden_set.jsonl`，每行一个 JSON 对象。

**理由**：JSONL 可以被 `git diff` 逐行审阅（一条用例一行，评审时能看清改了哪条标注），加载时逐行解析、坏行不影响其它行，比一个 3000 行的大 JSON 数组好维护得多。

**用例字段**：

| 字段 | 说明 |
| --- | --- |
| `id` | 稳定标识，如 `med-006-01`（险种-序号） |
| `product_id` | 引用 `products` 表的 id |
| `query` | 用户视角的自然语言问题（口语化，不是条款原句） |
| `expected_section_paths` | 期望命中的章节路径数组，`list[list[str]]`（外层是「可接受的多个答案」） |
| `source` | `llm-generated` / `human-written` |
| `verified` | 是否已人工校验；`false` 的条目不计入指标 |

`expected_section_paths` 写成「多个可接受路径」而不是「唯一正确答案」，是因为用户问「住院能报吗」这类问题，条款里往往有多个相关章节都算对——强行只标一个会把合理的召回判成未命中。

**备选**：CSV（中文正文里的逗号/换行转义麻烦）、YAML（需要额外依赖，解析慢且报错信息不友好）。

### D2: 命中判据 = `section_path` 数组完全相等

**选择**：返回结果的 `section_path` 与期望路径**逐元素相等**才算命中。

**理由**：`section_path` 是由标题层级唯一决定的稳定锚点（`MarkdownHeaderTextSplitter` 按 `#`~`####` 切），不像 `content` 正文会随排版微调。完全相等判据最严，不会虚高。

**代价**：条款 Markdown 的标题一旦被改动，`section_path` 就变，标注全失配。这是可接受的——因为条款 fixture 本身是入库的**输入**，改了 fixture 就等于改了被测语料，此时评测集本来就该重新校验（见 D3 的失效检测）。

**备选**：关键词包含匹配（宽松，容错高，但会出现「返回了一段包含『等待期』三个字但根本不是讲等待期的条款」也算命中，门禁失去意义）；路径前缀匹配（`["第六章 保险责任"]` 命中所有子节，粒度太粗）。

### D3: 条款内容以预解析 Markdown fixture 入库，golden set 与 fixture 用内容指纹绑定

**选择**：

- `agent-service/data/eval/fixtures/<product_id>.md`——MinerU 解析 + MiniMax 整理后的条款 Markdown，提交进仓库；
- `agent-service/data/eval/fixtures/<product_id>.md.sha256`——该 fixture 的内容指纹；
- golden set 里不重复存指纹，而是由运行器在加载时比对：fixture 的 sha256 与 `fixtures/index.json` 里登记的不一致 → 该产品的用例标记 `needs_revalidation`，**不计入指标**，并在报告中列出。

**理由**：MinerU + MiniMax 的解析链路依赖密钥、依赖外网、每次跑出来的 Markdown 可能有细微差异。把解析结果**固化进仓库**后，评测的输入是完全确定的——同一份 fixture 在本地和 CI 里产生同样的子块、同样的向量。

**为什么用 sha256 而不是 git 版本**：条款 fixture 是数据文件，可能因为格式调整被重写；sha256 明确回答「这份条款文本相对标注时有没有变过」。git 版本号答不了这个问题（改了再改回来版本号就变了，但内容其实一样——那种情况 sha256 反而正确）。

**备选**：CI 里现场跑 MinerU（要密钥、要外网、结果不确定 → 评测不可复现，直接否决）；把 PDF 提交进仓库然后 CI 解析（同样依赖 MinerU）。

### D4: 给 `RAGPipeline` 拆出「从 Markdown 入库」的入口

**选择**：在 `app/rag/pipeline.py` 中把入库拆成两步：

```
ingest(product)                 # 解析 PDF → 调下面那个
  └─ ingest_markdown(product, markdown)   # 切分 → 写 Milvus 子块 + PostgreSQL 父块
```

**理由**：评测只需要「切分 + 入库」，不需要「解析」。拆出 `ingest_markdown` 后，评测脚本可以直接拿 fixture 调它，**一行 MinerU 代码都不用碰**。

这是**纯重构**：原 `ingest` 的行为（解析 → 优化 → 切分 → 入库）完全不变，`ingest_markdown` 就是原来 `ingest` 的后半段。这是本变更唯一碰到的生产代码，触碰面被压到最小。

**备选**：评测脚本自己复制一份切分逻辑（→ 两份实现会漂移，评测测的就不是线上那套了，否决）；让评测脚本直接调 Milvus/PostgreSQL 写原始数据（→ 绕过了生产入库逻辑，父块 id 就对不上，否决）。

### D5: 指标模块是纯函数，放在 `app/rag/eval/` 而不是 `evals/`

**选择**：`agent-service/app/rag/eval/metrics.py` 定义指标纯函数，`agent-service/evals/` 只放「跑评测」的脚本（读数据、连服务、算指标、出报告）。

**理由**：指标函数是纯的（输入 = 返回结果 + 期望路径，输出 = 数字），按仓库约定应该能被 `tests/run_tests_stdlib.py` 覆盖——那意味着它必须能被 `import`，所以要在 `app/` 包下而不是 `evals/` 脚本目录里。`evals/` 下的东西是「跑一次」的工具，不进包。

**依赖方向**：`app/rag/eval/` 只依赖标准库和 `app/rag/models.py` 的类型，不依赖 Milvus / httpx / structlog，这样单测导入它时不会连带初始化向量库（`app/rag/__init__.py` 在导入时就会建 Milvus 客户端并做指纹校验——**评测相关模块绝不能 import `app.rag` 包根**，否则单测会被拖进外部依赖）。

### D6: 降级次数靠捕获 structlog 事件统计，不改检索链路的状态

**选择**：评测运行器用 `structlog.testing.capture_logs()` 包住整个评测过程，统计事件名为 `rag_rerank_degraded` 的 warning 事件数量与 `reason` 字段。

**理由**：降级是 `ParentChunkRetriever` 内部的**行为**，给它加一个「计数器」字段就等于让生产代码为评测而改结构，违反「评测 MUST NOT 改变被测检索链路的行为」。捕获日志是非侵入式的。

**代价**：`add-hybrid-retrieval-rrf-rerank` 的任务 5.8 必须把降级日志写成**稳定的事件名 + 结构化字段**（`rag_rerank_degraded`，含 `reason`），而不是一段人读的中文句子。这是本变更对该变更的前置要求，已写进 tasks 的前置检查项。

**备选**：在 retriever 上挂一个可选的统计回调（生产代码多一个可注入点，侵入性更大）。

### D7: 指标阈值先建基线、再定门禁值

**选择**：门禁阈值走配置项 `EVAL_MIN_HIT_RATE_AT_5`（默认 `0.0`）与 `EVAL_MIN_MRR_AT_5`（默认 `0.0`），**默认值故意为 0**。

**理由**：这是必须承认的先后顺序问题——**在有第一条基线数字之前，任何非零阈值都是拍脑袋定的**。如果一上来就写 `hit_rate@5 ≥ 0.8`，很可能第一次跑就红，而红的原因既可能是检索差、也可能是标注错、也可能是 fixture 与标注对不上——无法区分。

所以流程是：**第一次跑（阈值 0）→ 人工核对报告，确认是标注问题还是检索问题 → 确认无误后把实测基线值写回配置 → 从此以后阈值就是门禁**。tasks 里把这一步拆成两个独立任务，中间强制人工确认。

### D8: CI 用 `deploy/docker-compose.yml` 起基础设施 + 两个模型容器

**选择**：工作流 `.github/workflows/retrieval-eval.yml` 的 `services:` / 步骤：

| 依赖 | 方式 |
| --- | --- |
| PostgreSQL | `docker compose -f deploy/docker-compose.yml up -d postgres`（用现成的 init sql 建 schema + seed 产品） |
| Milvus | `docker compose -f deploy/docker-compose.yml up -d etcd minio milvus`（standalone 模式，`start_period: 90s`） |
| Ollama（`bge-m3`） | `ollama/ollama` 容器 + `ollama pull bge-m3` |
| llama-server（重排） | `ghcr.io/ggml-org/llama.cpp:server` 容器，挂载 CI 里下载的 GGUF 权重 |

**为什么复用现成的 compose 而不是 CI 里另写一套**：仓库已经有一份跑通过的 Milvus 编排（etcd + minio + user.yaml 挂载），CI 另写一套会漂移。compose 里 `attu` 是 UI，CI 不需要，不启。

**GGUF 权重的获取**：CI step 里从 HuggingFace / hf-mirror 下载 `gpustack/bge-reranker-v2-m3-GGUF` 的 Q8_0 文件，用**已实测的 sha256** 校验：

```
a43c7c9b11a4c1517e5bf95151960e1621d1b72f7a493364b01e386cf1aaa1d3
```

**为什么不在仓库里存权重**：606 MiB 的二进制进 git 会让每次 clone 都变重，且模型有版本迭代，git 里放权重等于把「代码版本」和「模型版本」耦合死在一个提交里。

**下载失败的处置**：先试 HF 官方地址，失败则 fallback 到 `hf-mirror.com`（本机实测 HF 主站不可达、hf-mirror 可达）。两者都失败 → **job 失败**，MUST NOT 跳过评测。

### D9: 评测在 CI 上跑全量用例，但用「单进程串行 + 复用一次 embedding」控制时长

**选择**：评测运行器在一个进程里串行跑完全部用例，但**复用同一个 `ParentChunkRetriever` 实例**（Milvus 客户端、embedding 客户端都只建一次）。

**理由**：本机实测重排 30 条候选要 2.09s，重排是**唯一**的耗时大头（召回走本地 Milvus，是毫秒级）。60 条用例 × 约 2s ≈ 2 分钟，加上模型下载与 Milvus 冷启动，整 job 预期 **10~15 分钟**。job timeout 设 30 分钟。

并行跑多条用例在 CPU 上不会更快（重排本身吃满 CPU），只会让延迟统计失真——而延迟分位数正是我们要测的东西之一。

### D10: 报告落 JSON 到本地目录，CI 侧作为 artifact 上传

**选择**：评测运行器把 JSON 报告写到 `agent-service/data/eval/reports/<时间戳>.json`（该目录进 `.gitignore`），CI 用 `actions/upload-artifact` 上传。

**理由**：报告里含逐条用例明细与召回的条款正文片段——这些是**数据**，不该进 git（且条款正文的分发范围受 `rag-embedding` spec 的「不出本机」约束 spirit 约束）。CI 里留一份 artifact 就够追溯。

### D11: 消融网格——本变更必须回答的三个问题（来自 `add-hybrid-retrieval-rrf-rerank` 的 D8）

**来源**：`add-hybrid-retrieval-rrf-rerank` 落地后，它的 D8 规定「质量结论由本变更的消融网格给出」。本节把那份网格固化下来，作为本变更的**必测矩阵**。

**为什么是必测而不是可选**：检索链路的各级职责不是设计假设，是待验证的结论——

- RRF 只承诺「合并 + 去重 + 剪枝」，**不承诺**顺序质量；
- cross-encoder 是**唯一**的提质环节，也是唯一需要被证伪的环节；
- 融合**可能反而伤害召回**（RRF 等权，弱路的候选会挤掉强路的好文档；重排只能重排池内文档，捞不回被挤掉的）。

所以「重排到底值不值得开」「RRF 到底伤不伤召回」必须有数据，不能靠默认配置说了算。

**5 配置矩阵**（每个配置独立跑完整 golden set，出独立的一行指标）：

| 配置 | 怎么跑 | 回答什么问题 |
| --- | --- | --- |
| `dense_only` | 只跑稠密路（`RERANK_ENABLED=false` + 跳过稀疏路） | 最强单路的基线 |
| `sparse_only` | 只跑 BM25 稀疏路 | BM25 专名路的基线 |
| `hybrid_rrf` | 两路 + RRF，**不重排** | 融合**是否伤害**召回 |
| `dense_rerank` | 稠密路 + 重排，**不融合** | 「跳过融合」是否更好 |
| `hybrid_rerank` | 完整链路 | 最终形态 |

**三个必答问题与判据**：

1. **融合是否伤害召回？** → 比 `hybrid_rrf` 的 **Recall@100** 与 `dense_only` 的 Recall@100。
   若 `hybrid_rrf` 更低 → RRF 在挤掉好文档 → 调大 `RECALL_TOP_K`，或对弱路降权（本次不预先实现加权 RRF）。
2. **重排增益值不值延迟？** → `hybrid_rerank` 相对 `hybrid_rrf` 的 nDCG@10 增益 **对比** 延迟增量（本机约 70ms/候选）。
   若增益 < 0.02 而延迟 +2s → 按响应体验把 `RERANK_ENABLED` 调成 `false`（**配置级调整，不改代码**）。
3. **精确引用型 query 的分层表现？** → 报告**按 query 类型分层**统计（精确引用型 vs 语义改写型），**不用总体均值下结论**。
   保险条款里「第 X 条」「某专名」类查询是 BM25 稀疏路的强项、cross-encoder 的弱项，总体均值会高估重排收益。

**报告字段**（消费 `add-hybrid-retrieval-rrf-rerank` 的检索日志契约，见其 tasks 7.6）：

| 事件名 | 取哪些字段 |
| --- | --- |
| `rag_retrieval_done` | `dense_hits` `sparse_hits` `fused_candidates` `rerank_input` `rerank_ms` `rerank_degraded` `rerank_reason` `parent_count` `elapsed_ms` |
| `rag_rerank_degraded` | `reason`（统计降级率——降级率不为 0 的配置不能用于横向比较） |
| `rag_recall_path_failed` | `path` `reason`（某一路挂了就说明该配置的数据不可信） |

> 这些事件名与字段名是**已冻结的契约**：`add-hybrid-retrieval-rrf-rerank` 已按此实现，
> 并且 `structlog.testing.capture_logs()` 能正常捕获（已实测：`event` / `log_level` /
> 结构化字段都在）。

**对 D6 的补充**：`rag_rerank_degraded` 用的是 **warning 级别 + `reason` 字段**，
与 D6 要求的「稳定事件名 + 结构化字段」一致——降级率统计按事件名 `== "rag_rerank_degraded"`
且 `log_level == "warning"` 过滤。

## Risks / Trade-offs

- **[CI 环境拉不动模型（GGUF / bge-m3）]** → 双源 fallback（HF → hf-mirror）+ sha256 强校验 + 下载失败即 job 失败（不跳过）；同时把「模型体积」写进工作流注释，避免以后有人以为模型是几百 MB。
- **[Milvus 冷启动慢导致 job 假超时]** → 沿用 compose 里已有的 `start_period: 90s` 与健康检查；job timeout 30 分钟；启动完成后额外打一次 `describe_collection` 确认 collection 存在再建。
- **[golden set 标注有噪声，指标异常时误判成检索退化]** → 阈值流程（D7）要求第一次跑必须人工核对；报告里逐条明细让人能直接看出「命中的是不是那一段」；发现标注问题就改标注，不要改检索代码。
- **[条款 fixture 与标注失配]** → sha256 指纹比对，失配的用例标记 `needs_revalidation` 并从指标里剔除（而不是让它们变成假失败）。
- **[CPU 上重排慢，评测时长波动]** → 实测 70ms/候选是稳定的线性关系，波动主要来自 CI 机器规格；报告里记录延迟分位数，异常时先看是不是机器问题。
- **[本变更要改一行生产代码（`RAGPipeline` 拆入口）]** → 拆法是纯重构，`ingest` 的行为不变；任务里要求用既有测试 + 一次真实入库验证 `ingest` 行为未变。
- **[评测集规模小（几十条）导致指标方差大]** → 报告里同时给绝对命中数与比率，不只给比率；接受小规模下的波动，靠「同一份评测集反复跑做 A/B 对比」而不是靠绝对值的微小变化来判断改动好坏。
- **[CI 门禁会卡住别人的 PR]** → 首次落地时阈值设为 0（只跑不拦），确认基线后再把阈值提到实测值——避免一上线就把所有 PR 变红。

## Migration Plan

1. 先合入基础设施（fixture、golden set、指标纯函数、运行器），**阈值保持 0**，本地跑出基线报告。
2. 人工核对基线报告，确认标注无误 → 把实测基线值写回配置。
3. 再合入 CI 工作流，此时门禁生效。
4. 回滚：删掉 `.github/workflows/retrieval-eval.yml` 即可，检索链路本身不受影响；`RAGPipeline` 的拆分是向后兼容的重构，不需要回滚。

## Open Questions

- CI 触发时机（每次 PR / 仅 `main` / 手动触发）——默认按「PR 与 `main` push 都触发 + 允许手动触发」落地，属于可在工作流文件里随时改的配置项，不影响 spec 与任务拆分。
- 评测集后续是否扩到全部 12 个产品——属于规模迭代，本次先覆盖代表性产品。

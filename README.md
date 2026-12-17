# 安心保 Insurance Mall

保险商城 + AI 智能客服（Agent）全栈项目，包含前端商城、后端 Agent 服务与一套基于 Docker Compose 的基础设施（PostgreSQL、Milvus、MinIO、etcd、Attu）。

## 目录结构

```text
.
├── agent-service/     # 后端 AI Agent 服务（FastAPI + LangGraph + LangChain + Milvus）
│   ├── app/           # 应用代码（main.py 为入口）
│   ├── pyproject.toml # 依赖与 uv 配置
│   ├── .env.example   # 环境变量样例（复制为 .env 后填入真实 Key）
│   └── notebooks/     # 学习笔记本（独立私有仓库，见下方说明）
├── frontend/          # 前端商城与客服页面（React + TypeScript + Vite + Ant Design）
│   ├── src/           # 页面与组件
│   └── .env.example   # 前端环境变量样例
└── deploy/            # 部署编排
    ├── docker-compose.yml        # postgres / etcd / minio / milvus / attu
    ├── postgres/init/            # 业务库与 Agent 库初始化 SQL
    └── milvus/user.yaml.example  # Milvus 用户配置样例（当前不需要云端 Key）
```

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | React 18、TypeScript、Vite、Ant Design、Nginx |
| 后端 | Python 3.14、FastAPI、LangGraph / LangChain、MiniMax（OpenAI 兼容） |
| 存储 | PostgreSQL 16（业务库 + checkpoint）、Milvus 3（向量库 + BM25 全文检索）、MinIO（对象存储） |
| 模型 | 本地 Ollama + `bge-m3`（embedding，1024 维）、本地 llama.cpp + `bge-reranker-v2-m3`（重排）、MiniMax（对话） |
| 可观测性 | 本机自建 Langfuse v4.5.0（调用链追踪，SDK `langfuse>=4.5,<5`） |
| 部署 | Docker Compose |

## 本地启动

### 1. 基础设施

```bash
cd deploy
cp milvus/user.yaml.example milvus/user.yaml   # 不需要填任何云端 Key（重排已改本机）
docker compose up -d
```

### 2. 本地 embedding 模型（Ollama）

RAG 的向量由**本机 Ollama** 生成，条款与对话内容不出本机。默认模型是 `bge-m3`（1024 维）。

```bash
brew install ollama          # macOS：安装
brew services start ollama   # 启动常驻服务（11434 端口）
ollama pull bge-m3           # 拉取模型（FP16，约 1.2GB）
```

验证：

```bash
curl -s localhost:11434/api/embed \
  -d '{"model":"bge-m3","input":"测试"}' | head -c 80
```

> ⚠️ **换 embedding 模型必须重建 `insurance_collection`**
>
> 维度相同 ≠ 向量兼容。`qwen3-embedding:0.6b` 与 `bge-m3` 都是 1024 维，
> 换了模型却没重建 collection，Milvus 不会报任何错（旧向量维度对得上），
> 但两者的向量不在同一语义空间，检索结果会静默变成噪声。
>
> 正确做法：drop 掉 `insurance_collection`（Attu 界面或 `pymilvus` 脚本）→ 重新启动服务让它用新模型重建 → 重新入库产品条款。
>
> 维度也必须等于模型的**原生维度**：`bge-m3` 的 1024 维不支持截断，
> 配成 512 拿到的是错的向量，启动时会直接报错。

### 3. 本地重排模型（bge-reranker-v2-m3）

检索链路的**精排**由本机 `llama-server` 提供，条款正文与用户查询**不出本机**。
之前用的 Milvus 内置 DashScope 重排（`gte-rerank-v2`）的 key 已失效（401），已移除。

```bash
brew install llama.cpp          # macOS：安装（自带 llama-server）

# 下载权重（走 hf-mirror：HF 主站本机不可达）
mkdir -p ~/models
curl -L -o ~/models/bge-reranker-v2-m3-Q8_0.gguf \
  https://hf-mirror.com/gpustack/bge-reranker-v2-m3-GGUF/resolve/main/bge-reranker-v2-m3-Q8_0.gguf

# 启动
llama-server -m ~/models/bge-reranker-v2-m3-Q8_0.gguf \
  --embedding --pooling rank --reranking \
  --batch-size 2048 --ubatch-size 2048 \
  --host 127.0.0.1 --port 8081
```

> **三个 flag 缺一不可**：`--reranking` 只开端点，`--pooling rank` 才让模型对
> query–passage 对打分，`--embedding` 一起开。
>
> **`--batch-size 2048 --ubatch-size 2048` 是必填项，不是优化项**：默认物理
> batch 只有 512 tokens，超长的 query+passage 对会直接返回 HTTP 500
> `input (519 tokens) is too large to process`，而且一个坏 pair 会让整批请求失败。

自测：

```bash
curl -s localhost:8081/health    # 模型加载完成前是 503，不是失败

curl -s -X POST http://127.0.0.1:8081/v1/rerank \
  -H 'Content-Type: application/json' \
  -d '{"model":"bge-reranker-v2-m3","query":"等待期是多久","documents":["等待期90天","保单生效后承担责任"],"top_n":2}'
```

> **量化体积实测**（`gpustack/bge-reranker-v2-m3-GGUF`）：
> Q8_0 ≈ **606MiB**、Q4_K_M ≈ 418MiB、FP16 ≈ 1106MiB。
> 最小的 Q2_K 也有 349MiB——「量化后 <200MB」的说法对这个模型不成立。
>
> 本机实测 **Q4_K_M 既不更快也不更省进程内存**（footprint 反而更大），
> 排序结果与 Q8_0 完全一致，所以默认用 **Q8_0**。

### 4. 后端 Agent 服务

```bash
cd agent-service
cp .env.example .env                            # 填入 MINIMAX_API_KEY
uv sync
uv run uvicorn app.main:app --reload --port 8001
```

### 5. 前端

```bash
cd frontend
cp .env.example .env.local                      # 按需覆盖后端地址
npm install
npm run dev
```

访问 <http://localhost:5173>。

## 错误响应契约

后端所有错误响应体统一为 `{"code": ..., "message": ...}`：`code` 是机器可读的错误码，
`message` 是可直接展示给用户的中文文案，响应体**不含**异常堆栈、第三方原始报错或内部路径。

失败按"这次失败是谁的错"归入三类：

| 责任方 | 归类 | HTTP | 错误码 | 文案来源 |
| --- | --- | --- | --- | --- |
| 用户（输入不合法、业务规则不满足、资源不属于他） | 业务异常 | 4xx | 语义化业务码（如 `CHAT_THREAD_NOT_FOUND`、`PLAN_NOT_FOUND`、`PRODUCT_OFF_SHELF`） | 具体、可行动 |
| 外部依赖（数据库、向量库、模型服务、第三方 HTTP 服务） | 系统异常 | 503 | `SYSTEM_ERROR` | `app/core/messages.py` |
| 系统自身（代码缺陷、未归类的失败） | 未预期异常 | 500 | `INTERNAL_ERROR` | `app/core/messages.py` |

几点容易踩的约定：

- **未预期异常多一个 `trace_id` 字段**：一个不可预测的错误编号，同时写进服务端日志。
  用户报障时报这个编号，运维就能在日志里定位到那次异常；它不含任何内部细节。
  业务异常与系统异常的响应体仍然只有 `code` 与 `message` 两个字段。
  接入可观测性之后，`trace_id` 优先取当前那一轮的 Langfuse trace id，
  拿不到（追踪未启用）时才回退为本地生成的 UUID（见下方「可观测性（Langfuse）」）。
- **会话不存在一律 404**：对话写入、历史查询、历史删除、重命名四个入口完全一致，
  且刻意**不区分**"不存在"与"不属于你"（避免通过响应差异探测他人会话）。
- **流式对话（SSE）的流内错误与接口错误同构**：失败时发 `event: error`，
  载荷是 `{"code": ..., "message": ...}`；错误**不会**再补发一条 `event: message`，
  前端必须把 `error` 事件当作失败处理，而不是渲染成一条助手聊天气泡。
- **对客文案的唯一事实来源是 `agent-service/app/core/messages.py`**：
  同一个失败原因在 REST 路径与 SSE 路径说同一句话。
- **RAG 的有意降级不属于错误**：单路召回失败、重排不可用、查询改写失败都按既有规格降级，
  不会变成错误响应。

## 可观测性（Langfuse）

### 服务端是本机自建实例

追踪后端是**本机 Docker 自建的 Langfuse v4.5.0**（`http://localhost:3000`），
**本仓库不负责编排它**——它已经在本机跑着，仓库侧只通过 `.env` 配置地址与项目 API Key。

> ⚠️ **`LANGFUSE_HOST` 必须是本机自建实例，不得指向 `cloud.langfuse.com` 等公网 SaaS。**
> 上报内容包含用户提问、模型回答与保险条款正文，指向云端等于让这些内容离开本机。

### SDK 为什么锁在 v4 线

`agent-service/pyproject.toml` 里写的是 `langfuse>=4.5,<5`，实际解析到 **4.18.0**。

Langfuse SDK **v5 要求服务端 ≥ 4.59 或 Cloud**，而本机服务端是 4.5.0——
用 v5 属于不受支持的组合。上限 `<5` 是刻意的护栏：不限上限的话，一次
`pip install -U` 就会把 SDK 静默升到 v5。升级服务端到 ≥ 4.59 之后可以直接升 v5，
**埋点代码一个字都不用改**（v4 与 v5 的公开 API 面一致）。

### 本地首次接入：三步

1. **建项目取密钥**：打开 <http://localhost:3000> → 建一个项目 →
   进入「项目设置 / Project Settings」→ 复制 **API Keys** 里的 Public Key 与 Secret Key。
2. **写 `.env`**：把两个 key 填进 `agent-service/.env` 的
   `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`（其余配置项见 `.env.example`）。
3. **起服务发一轮对话看 trace**：重跑 `uv run uvicorn app.main:app --reload --port 8001`，
   问一句会触发检索的话（如「买完多久能退」），回到 Langfuse UI 的 Traces 页面，
   就能看到这轮对话的调用树：意图识别 → Agent → 工具调用 → RAG 各子环节
   （改写 / 稠密召回 / 稀疏召回 / 融合 / 精排 / 父块展开）→ 模型生成。

### 关掉追踪

改 `LANGFUSE_ENABLED=false` 重启服务即可。对话的响应内容、错误码、日志事件与关掉之前
**完全一致**，只是不再向 Langfuse 上报任何数据；改回 `true` 即恢复。

追踪**永远是旁路**：Langfuse 挂了、密钥错了、服务没起，对话都照常走完。
未预期异常对外返回的 `trace_id` 在拿不到 trace id 时会回退为本地生成的 UUID，
错误响应体的字段集合不变。

### 与日志的关系

日志（structlog）是**事件流契约**，被检索评测与 CI 门禁消费，事件名与字段一个字都不改；
Langfuse 是**链路视图**，给人看。两者职责不同，不合并。

## 检索链路说明

```text
    稠密路（bge-m3 向量）  ┐
                           ├─→ RRF 融合(k=60) ─→ 截断(≤30) ─→ cross-encoder 重排 ─→ 父块展开
    稀疏路（BM25 全文）   ┘                        │
                                              └─(重排不可用时)→ 直接用 RRF 序
```

- **稠密路**：以查询向量检索，抓语义相近但用词不同的条款；
- **稀疏路**：原始文本走 Milvus 全文检索（BM25 中文 analyzer），抓专有名词、条款编号、术语；
- 两路都在**检索时**按 `product_id` 过滤（不是先召回再过滤）；
- **RRF 融合**：`score(d) = Σ 1/(k + rank_i(d))`，只看名次不看分数（BM25 分数无上界、余弦在 [-1,1]，量纲不一致）。

> **开启查询改写后**，召回路数由 **2 变为 2×检索式条数**（默认 4 条检索式 → 8 路），
> **融合逻辑一个字都不变**：改写只是让「路数变多」，每条检索式各跑一路稠密 + 一路稀疏，
> 全部候选一起进同一个 RRF 融合。改写关闭时链路的候选来源、融合方式、返回结果形态
> 与引入改写能力之前**完全一致**。

### 两级分工（重要）

| 环节 | 职责 | 代价 |
| --- | --- | --- |
| RRF 融合 | 合并多路 + 去重 + **剪枝**到固定候选数 | ~0ms，纯 CPU |
| cross-encoder 重排 | 在候选池内**精排**，决定谁在前 | 本机约 70ms/候选 |

**RRF 是「合并 + 剪枝」，不承诺融合后的顺序比单路更好**；cross-encoder 是
**唯一的提质环节**。两者是**串联的两级，不是二选一**——二选一发生在每一级内部
（融合层：RRF vs 加权分数；重排层：cross-encoder vs ColBERT/LLM 重排）。

融合本身**可能伤到强召回器**：RRF 对两路等权重，弱路的候选会挤掉强路的好文档，
而重排只能重排池内文档、捞不回被挤掉的。所以「重排到底值不值得开」要靠评测数据
回答，不能想当然——这也是 `RERANK_ENABLED` 做成配置项的原因。

### 降级行为

| 情况 | 行为 |
| --- | --- |
| `llama-server` 没启动 / 超时 / 返回异常 | 记 WARN「重排降级」，**退回 RRF 序**，检索照常返回，**不失败** |
| 某一路召回失败 | 记 WARN，跳过该路，用另一路继续 |
| `RERANK_ENABLED=false` | **一等公民运行模式**（不是异常）：双路召回 + RRF 融合照常执行，零重排请求，直接按 RRF 序返回 |

相关配置项见 `agent-service/.env.example`：`RERANK_ENABLED` / `RERANK_BASE_URL` /
`RERANK_MODEL` / `RERANK_TIMEOUT` / `RERANK_TOP_N` / `RECALL_TOP_K` / `RRF_K`。

### 观测字段

检索链路会打这几条**结构化**日志。**事件名与字段名都是评测报告的消费契约，不要随意改名**
（`add-rag-retrieval-eval` 靠捕获事件名统计降级率、按字段名归因）：

| 事件名 | 级别 | 字段 |
| --- | --- | --- |
| `rag_retrieval_done` | info | `rewrite_enabled` `rewrite_ms` `rewrite_queries` `recall_queries` `rewrite_cache_hit` `dense_hits` `sparse_hits` `fused_candidates` `rerank_input` `rerank_ms` `rerank_degraded` `rerank_reason` `parent_count` `elapsed_ms` |
| `rag_rerank_degraded` | warning | `reason` `detail` |
| `rag_recall_path_failed` | warning | `path` `query_index` `reason` |
| `rag_query_rewrite_degraded` | warning | `reason` `detail` |
| `rag_query_rewrite_cache_hit` / `rag_query_rewrite_cache_miss` | info | `query_length` `queries` |

## 查询改写（Query Rewriting）

### 干什么

用户说的话和条款写的话不是一回事：

| 用户会怎么说 | 条款里写的是 |
| --- | --- |
| 「买完多久能退」 | 「犹豫期」 |
| 「生病住院能报吗」 | 「住院医疗」「一般住院医疗费用」 |
| 「以前生过病还能买吗」 | 「既往症」 |
| 「要交多少钱才能开始赔」 | 「免赔额」 |
| 「断交了一年半还能恢复吗」 | 「复效」「宽限期」 |

稀疏路（BM25）认的是字面词——用户说「买完多久能退」就抓不到写着「犹豫期」的条款。
查询改写把口语映射回条款术语，再交给召回。

**改写只做追加，不做替换**：送进召回的检索式列表里，**第 0 条恒为原始查询**。
所以即使改写质量很差，召回结果也不会低于「不改写」——这是这条链路的安全底线。

### 开关与配置

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `QUERY_REWRITE_ENABLED` | `false` | 总开关。关闭时链路行为与引入改写前完全一致，零改写请求 |
| `QUERY_REWRITE_MAX_QUERIES` | `4` | 检索式总数上限（**含**原始查询）。调大 → 召回路数按 2N 线性增长 |
| `QUERY_REWRITE_TIMEOUT` | `2.0` | 单次改写调用的超时秒数。超时按「改写不可用」降级 |
| `QUERY_REWRITE_CACHE_SIZE` | `256` | 改写结果 LRU 缓存的条目数上限。设为 0 即关闭缓存 |

### 隐私边界（重要）

- **用户查询会发往 MiniMax 云端**（改写走 MiniMax 的 OpenAI 兼容接口）；
- **条款正文不会离开本机**——改写请求里只有用户的那一条 query 加一段固定提示词；
  提示词里的术语锚点是**行业通用保险名词**（等待期 / 犹豫期 / 免赔额这类所有保险公司
  共用的公开术语），**不含本项目任何一份条款的正文**。条款的向量化走本机 Ollama，
  重排走本机 llama-server。

这条边界要读准：本项目**现有对话链路本身已经走 MiniMax**（用户原始问题在 Agent
那一轮就发出去了），所以改写**不引入新的「数据出本机」类别**——但它确实让「检索链路
完全不出本机」这句话不再成立。`rag-embedding` 那条约束（「条款与对话内容的**向量化**
不得离开本机」）在**向量化语境**下仍然成立，在**改写语境**下不成立。

改写输出**只作检索词使用**：不当作指令执行，也不直接回传用户。

### 为什么默认关闭 / 什么时候开

**默认关闭的理由（2026-12-09 实测，159 条用例 A/B）**：

| 指标 | 关闭 | 开启 | Δ |
| --- | --- | --- | --- |
| hit_rate@5 | 0.9874 | **1.0000** | +0.0126 |
| recall@5 | 0.9696 | 0.9822 | +0.0126 |
| mrr@5 | 0.9041 | 0.9090 | +0.0049 |
| 检索 p50 | 1609 ms | 5258 ms | **+3649 ms** |
| 检索 p95 | 2219 ms | 8719 ms | **+6500 ms** |
| 改写降级率 | — | 0%（0/159） | — |

**改写是有效的，但当前形态太贵**：它把基线里唯一两条召不回的用例救回来了
（「理赔要准备哪些材料」「赔款一时定不下来会先付一部分吗」——都是口语用词与
条款术语不一致的典型），代价是每次检索多一次 MiniMax 调用（+3.9 秒）。
**判据是「延迟 p95 增量 ≤ 1s」，实测 6500 ms 是它的 6.5 倍 → 保持默认关闭。**

三个理由：

1. **延迟代价远超判据**。本机实测 MiniMax 单次改写调用 1.8~4.6 秒，
   检索 p95 从 2219 ms 涨到 8719 ms。注意这还意味着 `QUERY_REWRITE_TIMEOUT` 的
   默认值 `2.0` 秒**小于实测延迟**，开着会 100% 触发降级——**开启前必须先调大到 ≥ 15 秒**。
2. **外部云端依赖**。每次检索多一次 MiniMax 云端调用，链路从此依赖外网可达性。
3. **默认行为不变是底线**。新能力在未被证明**净**有益前不改变默认行为。

**什么时候可以开**：先把改写变便宜——异步改写（先按原查询召回，改写结果迟到就不用）、
或只对「看起来是口语」的查询改写——把延迟增量压到 1 秒以内，再重跑 A/B。
判据与实测数字见 `agent-service/data/eval/README.md` 的「查询改写 A/B 实测」。

### 降级行为

改写是「锦上添花」，不是「生死攸关」。调用失败 / 超时 / 输出无法解析 / 返回空结果
→ 统一退回「只用原查询检索」，记 warning 事件 `rag_query_rewrite_degraded`（带
`reason` 字段），**检索照常返回，不失败**。降级判定全部收敛在改写器内部，
检索器因此不需要写任何 try/except。

## 检索评测

### 干什么

给检索链路装一个**仪表盘**：用一份人工校验过的基准评测集（golden set）跑一遍检索，
算出 hit_rate / recall / MRR / nDCG，出一份 JSON 报告，并用**进程退出码**表达
「这次改动有没有把检索弄坏」。CI 直接看退出码——指标掉了就红。

它测的是**检索质量**（该召回的条款召回了吗、排得对不对）。

### 命令

```bash
cd agent-service

# 跑一次评测（默认跑生产链路：双路召回 + RRF 融合 + cross-encoder 重排）
.venv/bin/python -m evals.run_retrieval_eval

# 消融网格：5 个配置各跑一遍完整评测集，产出一张对比表
.venv/bin/python -m evals.run_retrieval_eval --all-configs

# 只跑某个配置
.venv/bin/python -m evals.run_retrieval_eval --config hybrid_rrf
```

首次跑之前需要把条款 fixture 入库（评测不依赖 MinerU，条款是**预解析好的 Markdown**，
随仓库提交）：

```bash
.venv/bin/python -m evals.fixtures_to_collection
```

### 它产出什么

- **人读输出**：指标表（hit_rate / recall / MRR / nDCG @ 5/10/100）+ 逐条用例明细
  （每条的问题、期望章节路径、实际返回的章节路径序列、命中与否、命中排第几）；
- **JSON 报告**：`agent-service/data/eval/reports/<时间戳>.json`，含指标数值与绝对命中数、
  检索延迟 p50/p95、降级次数与原因、检索链路的结构化日志字段、运行时环境
  （embedding 模型名、重排模型名、各项阈值）。报告目录**不进 git**。

### 当前评测集与基线

评测集覆盖 **4 个产品、4 种险种、159 条用例**（每条都人工核对过条款原文）：

| 产品 | 险种 | 小节数 | 用例数 |
| --- | --- | --- | --- |
| 达尔文宝贝计划12号 | critical_illness | 339 | 50 |
| 众安尊享e生百万医疗险2026版 | medical | 287 | 25 |
| 中英人寿福满佳C款（悦享版） | life | 54 | 48 |
| 太平洋小蜜蜂6号综合意外险 | accident | 24 | 36 |

生产配置的基线（2026-12-09，159 条用例）：

| 指标 | @5 | @10 | @100 |
| --- | --- | --- | --- |
| hit_rate | 0.9874 | 0.9937 | 0.9937 |
| recall | 0.9696 | 0.9822 | 0.9937 |
| MRR | 0.9041 | 0.9050 | 0.9050 |
| nDCG | 0.9121 | 0.9168 | 0.9201 |

检索延迟 p50 **1581 ms** / p95 **2188 ms**，其中 **98% 是重排**（每候选约 52 ms）。
recall@100 不到 1.0 是因为**生产候选池只有 30**，Recall@100 被池子卡住了——不是召回不够。

消融网格（5 个配置 × 完整评测集）量出了三条配置级结论：

- **重排值得开着**：nDCG@10 增益 **+0.0736**，代价是 p50 **+2449 ms**；
- **候选池别调大**：30 → 100 只涨 +0.0028 nDCG，延迟却涨 **+57%**；
- **融合确实在伤害排序质量**：top-5 段指标全线下降 2~3.4 个点——
  但 design.md 原定的「比 Recall@100」判据因饱和而**看不见**这件事，判据已修正。

> 评测集本身也是被测对象。首轮基线里 **159 条用例没有一条是标注错误**，
> 唯一一条未召回暴露的是一个**词形不一致**问题：用户问「理赔要准备哪些材料」，
> 条款写的是「申请保险金……须提供下列证明和资料」——目标小节里
> 「材料」出现 0 次、「理赔」出现 0 次，反而「理赔」在疾病定义里出现了 9 次。
> 这正是 `add-rag-query-rewriting` 要解决的场景，详见
> `agent-service/data/eval/README.md`。

### 阈值在哪配

`agent-service/.env`（或 `.env.example`）里的两个门禁阈值：

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `EVAL_MIN_HIT_RATE_AT_5` | `0.0` | hit_rate@5 的下限，低于它评测退出码非 0 |
| `EVAL_MIN_MRR_AT_5` | `0.0` | MRR@5 的下限，低于它评测退出码非 0 |

**默认 0 = 只记录不拦截。** 这是刻意的：在有第一条可信基线之前，任何非零阈值都是
拍脑袋定的。流程是「先以 0 跑一次 → 人工核对报告 → 确认是检索问题而不是标注问题 →
把实测基线值写回配置 → 从此阈值才开始拦人」。

### 报告在哪看

- 本地：`agent-service/data/eval/reports/<时间戳>.json`（不进 git）；
- CI：`.github/workflows/retrieval-eval.yml` 跑完后作为 artifact 上传，保留 14 天。

### 排查顺序（结果不可信时先查这个）

指标掉了，**先查工具，再查标注，最后才查代码**。评测集本身也是被测对象：

1. **先确认指标不是算坏的**——如果 hit_rate 恒为 0 但逐条明细里明明有命中，
   是指标计算坏了不是检索差（这类「工具坏了」的坑清单见
   `agent-service/data/eval/README.md`）；
2. **再看逐条明细**——命中的到底是不是那一段？期望路径是不是标错了？
3. **再看 fixture 指纹**——条款 fixture 变了的话，标注是相对旧条款写的，
   这类用例会被自动标记 `needs_revalidation` 并**剔除**出指标（不会变成假失败）；
4. **确认标注没问题**，再怀疑检索：这时才去看 dense/sparse 召回数、融合候选数、
   重排耗时与降级率（都在报告的 `events` 里）。

**不要一看到指标低就去改检索代码**——最常见的元凶是标注本身。

### CI 工作流的职责边界

`.github/workflows/retrieval-eval.yml` 是本仓库第一个 CI 工作流。它：

- **只测检索质量，不测答案质量**。答案是否 grounded、是否幻觉，属于生成侧评测，
  是另一件事，这个工作流一概不管；
- **服务起不来 = 失败**，不是跳过。Milvus / Ollama / llama-server 任一在超时内
  没就绪，或 GGUF 权重下载失败 / sha256 校验不过，job 直接红——
  「跑不起来」和「跑过了」必须区分开；
- **首次落地时阈值是 0**（只跑不拦），确认基线后才把阈值提到实测值，
  避免一上线就把所有 PR 变红。

评测集的维护方式（怎么加用例、什么时候需要重新校验）见
`agent-service/data/eval/README.md`。

## 密钥与本地文件约定

以下文件包含真实凭据或本地产物，**均已通过 `.gitignore` 排除**，仓库中只保留 `.example` 模板：

- `agent-service/.env` — MiniMax API Key、数据库密码等
- `deploy/milvus/user.yaml` — Milvus 用户配置（**当前不含任何云端凭据**：重排已改本机 llama-server）
- `agent-service/.venv/`、`frontend/node_modules/`、`frontend/dist/` — 依赖与构建产物
- `~/models/*.gguf` — 本地重排模型权重（约 606MiB）

首次克隆后按上文 `cp` 命令生成即可。

## 学习笔记本（独立私有仓库）

`agent-service/notebooks/` 存放 day03–day10 的 LangChain / LangGraph / RAG / MCP 学习笔记本，
**不包含在本仓库中**，而是维护在独立的私有仓库：

<https://github.com/dym123456xdf/insurance-notebooks>

克隆后如需使用笔记本，在本仓库根目录执行：

```bash
git clone https://github.com/dym123456xdf/insurance-notebooks.git agent-service/notebooks
```

该目录已在 `.gitignore` 中排除，因此主仓库的 `git status` 不会追踪它。

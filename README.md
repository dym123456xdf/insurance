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

默认关闭有三个理由：

1. **改写给检索链路加了一个外部云端依赖 + 约 4~6 秒延迟**（本机实测 MiniMax 单次
   改写调用 2.4~6.8 秒）。这是可用性维度的真实退化——注意这意味着
   `QUERY_REWRITE_TIMEOUT` 的默认值 `2.0` 秒**小于实测延迟**，开着的话会 100%
   触发降级。开启前必须先把这个超时调大。
2. **收益必须靠评测证明**。`add-rag-retrieval-eval` 的评测集与基线尚未就绪，
   现在打开等于「在没有仪表盘的情况下上路」。
3. **默认行为不变是底线**。新能力在未被证明有益前不改变默认行为。

**开启条件**：用 `add-rag-retrieval-eval` 跑 A/B（开关开/关各一次，比 hit_rate@5 /
MRR@5 / 延迟 p95）→ 收益显著且延迟增量可接受（p95 增量 ≤ 1s）→ 才把默认值改成
`true`，并把实测数字写进 `agent-service/data/eval/README.md`。

### 降级行为

改写是「锦上添花」，不是「生死攸关」。调用失败 / 超时 / 输出无法解析 / 返回空结果
→ 统一退回「只用原查询检索」，记 warning 事件 `rag_query_rewrite_degraded`（带
`reason` 字段），**检索照常返回，不失败**。降级判定全部收敛在改写器内部，
检索器因此不需要写任何 try/except。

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

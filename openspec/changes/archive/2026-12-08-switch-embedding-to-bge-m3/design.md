# Design

## Context

见 `proposal.md` - Why（动机）。这里只记录影响实现方案的现状事实：

**现有链路**：`RAGSettings.embedding_model` / `embedding_dimensions`（`app/core/config.py`）→ `app/infra/llm.py::build_embedding_model()` 构造 `OllamaEmbeddings` → `app/rag/__init__.py` 用它建 `Milvus` collection（`insurance_collection`，dense + BM25 sparse 双向量字段，`auto_id=True`）。RAG 模块是延迟 import 的（`app/lifecycle.py` 只在启动期引 `close_rag`），所以「启动期」= `app.rag` 被 import 的那一刻。

**本机环境事实（本次已实测）**：
- 原先 Ollama 是**半安装**状态：`/usr/local/bin/ollama` 是指向 `/Applications/Ollama.app/...` 的断链软链，App 已不存在，11434 无服务，docker 里也没有 ollama 容器。本次已 `brew install ollama`（0.40.21）并 `brew services start ollama`，服务已在 11434 响应。
- MacBook Pro M4 / 16GB 统一内存；`bge-m3` F16 权重 1.2GB，本机跑得动。
- Milvus（docker，v3.0.0）当前 `list_collections()` 为**空**，没有任何 collection，因此换模型没有数据迁移成本。

**技术约束（已查证本仓库 venv 内的实际版本）**：
- `langchain-milvus==0.4.0` 的 `Milvus` 构造参数里有 `collection_description`，最终透传给 `pymilvus` 的 `MilvusClient.create_collection(description=...)`；`pymilvus==3.0.4` 的 `MilvusClient.describe_collection()` 返回体含 `description` 字段。**即：可以零 schema 变更地往 collection 上写指纹并读回来。**
- 现有测试（`tests/`）明确只测纯函数、不连 Milvus 与 Ollama（见 `tests/test_error_responses.py` 顶部注释）。因此新增的校验逻辑 MUST 做成**不依赖外部服务的纯函数**，否则无法按现有测试风格覆盖。

## Goals / Non-Goals

**Goals:**
- 换 embedding 模型后，「忘了重建向量库」这件事在系统层面不可能静默发生。
- 维度配置错误在启动期暴露，而不是等到检索结果变差才发现。
- 本地环境可复现：从零到能跑通的命令写在文档里。

**Non-Goals:**
- 不引入远程 embedding API（条款与对话内容不出本机）。
- 不做多 embedding 模型并存 / 路由 / 量化对比实验。
- 不改检索策略本身（BM25 + dense 的混合方式、parent-child 切分与召回逻辑）。
- 不做 collection 的自动 drop —— 自动删除已有向量是不可逆动作，交给人工显式执行。
- 不新增产品条款的入库入口（当前 `RAGPipeline.ingest()` 本来就没有对外触发方式，属另一个话题）。

## Decisions

### D1：用 Ollama 官方 tag `bge-m3`（F16，1.2GB）

- **理由**：中文语义检索表现强于当前的 `qwen3-embedding:0.6b`；官方 library tag（`ollama pull bge-m3`，三个 tag 同 digest），不是社区镜像；**1024 维与现值一致**，Milvus collection 的向量字段维度不用改；8192 token 上下文（当前 chunk 只有 500 字，不会截断）；MIT 协议。
- **备选与否决理由**：
  - `qllama/bge-m3:q8_0`（635MB）：省 600MB 内存对 16GB 的机器没意义，且是社区 tag、量化后检索质量略降 → 否决。
  - `bge-large-zh-v1.5`：纯中文更专一，但只有社区 tag、上下文仅 512 token、且是 bge v1.5 老一代 → 否决。
  - `bge-small-en-v1.5`：384 维 + 纯英文，中文保险条款不适用 → 否决。
  - 保留 `qwen3-embedding:0.6b`：不换就不满足本次动机 → 否决。

### D2：维度固定为模型原生维度，用「模型原生维度注册表」校验

bge-m3 的 1024 维是固定 dense pooler 的输出，**不具备 Matryoshka 截断能力**（能截的是 `qwen3-embedding` / `mxbai-embed-large` / `nomic-embed-text` 这类 MRL 训练过的模型）。配成 512 得到的不是「小一号的合法向量」，而是错的向量。

- **方案**：新增一张「模型 → 原生维度」注册表，**只登记项目实际在用的模型**（`bge-m3: 1024`）。注册表不是模型大全——登记一条就等于承诺「这个模型的原生维度我确认过」，把没用过的模型硬编进来反而是给自己埋坑。
  - 模型**在表内**且配置维度 ≠ 原生维度 → **启动失败**，错误信息必须写出该模型的原生维度。
  - 模型**不在表内**（用户自定义模型、或将来换用的模型）→ 只打 WARN，按配置维度透传，不阻塞启动。将来换模型时往表里补一条即可获得硬校验。
- **备选与否决理由**：
  - 全部硬校验 → 会把自定义模型用户挡在门外，配置项失去存在意义。
  - 全部不校验 → 回到「配错了没人知道」，本次要防的第一个坑就白防了。
  - 直接删掉 `embedding_dimensions` 配置项 → 换模型时又要加回来，属于过度设计。

### D3：用 collection description 记录 embedding 指纹，启动期比对

**这是本次变更最核心的防护**。维度相同 ≠ 向量兼容：`qwen3-embedding:0.6b` 和 `bge-m3` 都是 1024 维，换过去之后 Milvus 不会报任何错，但旧向量与新查询落在完全不同的语义空间里，检索结果全是噪声——**这是静默失真，必须在系统层面堵死**。

- **方案**：建 collection 时写 `collection_description = "embedding_model=bge-m3;dimensions=1024"`；启动期 `client.describe_collection(collection_name)` 读回并与当前配置比对，不一致 → 抛错，提示 drop 该 collection 后重建。
- **旧 collection 没有 description 的情况**：视为「指纹未知」→ WARN + 提示重建，**不 fail fast**。理由：老库直接起不来属于事故性阻断，而这里只是「无法确认兼容」，交给人判断即可。
- **备选与否决理由**：
  - 在 collection schema 里加一个 `embedding_model` 标量字段：每条向量都多存一份冗余字符串，还要改写入逻辑 → 否决。
  - 在 Postgres 另建一张 `vector_store_meta` 表：多一处状态、跨库事务、还得做迁移 → 否决。
  - 只比对维度：正是本场景的失效点（1024 == 1024）→ 否决。
  - 只在文档里写「记得重建」：靠人记 = 没有约束 → 否决。

### D4：校验逻辑落在纯函数里，判定与 IO 分离

新增一个独立的小模块承载：① 查注册表校验维度；② 生成指纹串；③ 解析指纹串比对。全部是纯函数（输入字符串 → 输出结论或抛异常），IO（读注册表、读 description、请求 Ollama）留在调用方。这样既符合现有「测试不连外部服务」的约定，也让「配错维度」这类分支可以被单测覆盖。

### D5：collection 重建由人工显式执行，不做自动 drop

自动 drop 会在启动路径上引入不可逆的数据删除（用户可能只是改了 env 试一下）。方案是：系统负责**检测到不一致就报错并给出明确的下一步指令**，实际的 drop 由人在 Attu 或一个显式脚本里做。

### D6：查询侧不需要加前缀，检索代码不用改

`bge-*-en-v1.5` 时代需要在 query 前加 `Represent this sentence for searching relevant passages:`；BGE-M3 官方指引不需要这种前缀，且本项目的 retriever 走 `similarity_search`（无 query prompt 通道），因此检索侧零改动。

## Risks / Trade-offs

- **[同一维度换模型 → 检索结果静默变垃圾]** → 由 D3 的 collection 指纹在启动期拦截；旧 collection 无指纹时 WARN 提示重建。
- **[配了错误维度 → 向量长度和 collection 不匹配]** → 由 D2 的注册表校验 fail fast；表外模型只 WARN，属于已知取舍（表外模型没有可信的原生维度信息，硬编一张表反而更危险）。
- **[Ollama 常驻内存]** → bge-m3 F16 约 1.2GB，与 docker 里已在跑的 milvus/minio/postgres 叠加后 16GB 机器仍有余量；Ollama 默认空闲 5 分钟卸载模型，不会长期占着。
- **[检索质量的实际提升需要重新入库才能观察到]** → 本次 collection 为空，重建后直接是干净状态；未来换模型必须走「重建 + 重新入库」两步，任务清单里会写清。
- **[Ollama 从未装过 → 换机/换人复现成本]** → 把 `brew install ollama` / `brew services start ollama` / `ollama pull bge-m3` 写进 README 与 `.env.example` 注释。

## Migration Plan

1. **装环境**：`brew install ollama` → `brew services start ollama` → `ollama pull bge-m3`（验证：`curl -s localhost:11434/api/embed -d '{"model":"bge-m3","input":"测试"}'`，返回的 `embeddings[0]` 长度应为 1024）。
2. **改配置**：`.env` 里 `EMBEDDING_MODEL=bge-m3`、`EMBEDDING_DIMENSIONS=1024`。
3. **重建 collection**：drop 旧 collection（当前为空，直接跳过）→ 启动服务自动用新模型建新 collection。
4. **重新入库**：对每个产品条款重新执行 `RAGPipeline.ingest(product)`（当前无对外入口，见 Non-Goals）。
5. **回滚**：把 `EMBEDDING_MODEL` 改回 `qwen3-embedding:0.6b` **并再次重建 collection**。⚠️ 只改 env 不重建 = 旧向量与新模型混用 = 静默失真，这是本变更要防的坑，回滚同样要防。

## Open Questions

- 产品条款重新入库目前没有对外入口（`RAGPipeline.ingest()` 无调用方），是否需要在本变更之外补一个 CLI/API 入口？—— 不影响本变更的模型与契约设计，另开变更处理。

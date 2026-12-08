# Proposal

## Why

RAG 的召回质量直接决定保险顾问 Agent 的回答是否靠谱，而召回质量的上限由 embedding 模型决定。当前用的是 `qwen3-embedding:0.6b`（Qwen 系列的 Matryoshka 蒸馏小模型，中文语义检索表现一般），本项目要检索的却是**中文保险条款**这类术语密集、长句嵌套的文本。

改用 BAAI 的 `bge-m3`：1024 维（与现值一致，Milvus collection 维度不用动）、8192 token 上下文、覆盖 100+ 语言（含中文）、MIT 协议，是目前本地部署的中文 embedding 事实标准。本机 MacBook Pro M4 / 16GB 内存跑它毫无压力（FP16 权重仅 1.2GB），无需任何外部 API。

## What Changes

- **BREAKING**：RAG embedding 模型默认值由 `qwen3-embedding:0.6b` 改为 `bge-m3`。
- `RAGSettings.embedding_dimensions` 语义收紧：bge-m3 的 1024 维是**原生维度且不支持 Matryoshka 截断**，维度配置 MUST 等于模型原生维度，MUST NOT 配成更小的值去"省空间"（截断后的向量与检索效果都是错的）。
- embedding 模型构造处（`app/infra/llm.py`）在启动期打印实际使用的模型名与维度，避免"改了 .env 但不知道生效没"的黑箱。
- 本地环境补齐：安装 Ollama 并拉取 `bge-m3`（`ollama pull bge-m3`，1.2GB），本地 `/api/embed` 实际返回 1024 维向量。
- **BREAKING**：向量语义空间不可跨模型复用。已有 Milvus collection 中的向量由旧模型产生，换模型后 MUST drop collection 并重新入库，否则检索结果静默失真（维度相同 → 不报错，但召回全是噪声）。

## Capabilities

### New Capabilities
- `rag-embedding`: 定义 RAG 向量化链路的能力契约——embedding 模型选型与可配置项、维度与模型原生维度的绑定关系、模型切换后向量库必须重建的约束，以及本地部署前提。

### Modified Capabilities
（无。现有 spec 中没有覆盖 RAG 向量化的能力，本变更首次建立该契约。）

## Impact

- **代码**：
  - `agent-service/app/core/config.py` —— `RAGSettings.embedding_model` / `embedding_dimensions` 的默认值与注释语义。
  - `agent-service/app/infra/llm.py` —— `build_embedding_model()` 补启动期日志（模型名 + 维度）。
  - `agent-service/.env.example` —— `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` 样例值与说明。
- **基础设施**：本机 Ollama 安装 + `bge-m3` 模型拉取；Milvus `insurance_collection` 需要 drop 后重建、重新入库（当前 collection 为空，实际无数据迁移成本）。
- **依赖**：不引入新的 Python 依赖，仍走现有的 `langchain-ollama`。
- **运行时**：向量维度保持 1024，Milvus collection schema 不变；切换后需要重新执行产品条款入库流程才能有可检索数据。

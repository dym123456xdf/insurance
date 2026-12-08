# Tasks

## 1. 本地 embedding 环境准备

- [x] 1.1 安装 Ollama 并以 Homebrew 服务方式常驻：`brew install ollama` + `brew services start ollama`，验证 `curl -s localhost:11434/api/version` 返回版本号（本机实测已通过，0.40.21，11434 已响应）
- [x] 1.2 拉取 `bge-m3` 模型：`ollama pull bge-m3`，验证 `ollama list` 中出现 `bge-m3:latest`（1.2GB，本机实测已通过）
- [x] 1.3 实测向量维度与归一化：`curl -s localhost:11434/api/embed -d '{"model":"bge-m3","input":"保险条款中的等待期定义"}'`，验证返回的 `embeddings[0]` 长度为 1024 且 L2 范数为 1（本机实测已通过：dim=1024，norm=1.0）

## 2. embedding 模型配置与校验核心（纯函数）

- [x] 2.1 新增 `agent-service/app/core/embedding.py`（放在 core 层：infra 与 rag 都要用，且不依赖任何第三方库），定义「模型 → 原生维度」注册表，**只登记项目实际在用的模型**（`bge-m3: 1024`）。验证：`.venv/bin/python -c "from app.core.embedding import NATIVE_DIMENSIONS; print(NATIVE_DIMENSIONS['bge-m3'])"` 输出 `1024` ✅ 已通过
- [x] 2.2 在同模块实现纯函数 `resolve_embedding_config(model, dimensions)`：模型在注册表内且维度 ≠ 原生维度时抛出带「原生维度」字样的异常；模型不在注册表内时返回「需要 WARN 但不阻塞」的结论。验证：单测覆盖「bge-m3 + 512 抛异常且消息含 1024」「bge-m3 + 1024 通过」「自定义模型名不抛异常」✅ 已通过（见 2.4）
- [x] 2.3 在同模块实现指纹的生成与解析：`build_embedding_fingerprint(model, dimensions)` 产出 `embedding_model=<model>;dimensions=<n>`；`parse_embedding_fingerprint(desc)` 解析出模型名与维度，无法解析时返回「未知」。验证：单测覆盖「生成后能原样解析回」「描述串为空/非法时返回未知而非抛异常」✅ 已通过（见 2.4）
- [x] 2.4 新增 `agent-service/tests/test_embedding_config.py`，按现有测试风格（纯函数、不连外部服务、不用 pytest 专有 fixture）覆盖 2.2 与 2.3 的全部分支。验证：`.venv/bin/python -m tests.run_tests_stdlib test_embedding_config` 输出 `13 passed, 0 failed` ✅ 已通过（本机 `.venv` 装不上 pytest，用仓库自带的 stdlib runner；pytest 风格同样兼容）

## 3. 配置默认值与文档注释

- [x] 3.1 修改 `agent-service/app/core/config.py` 的 `RAGSettings`：`embedding_model` 默认值由 `qwen3-embedding:0.6b` 改为 `bge-m3`；`embedding_dimensions` 默认值保持 `1024`；更新注释，写明「维度必须等于模型原生维度，bge-m3 不支持截断」以及「换模型必须重建 Milvus collection」。验证：`.venv/bin/python -c "from app.core.config import settings; print(settings.rag.embedding_model, settings.rag.embedding_dimensions)"` 输出 `bge-m3 1024` ✅ 已通过
- [x] 3.2 修改 `agent-service/.env.example`：`EMBEDDING_MODEL=bge-m3`、`EMBEDDING_DIMENSIONS=1024`，并在注释里补上本地环境准备命令（`brew install ollama` / `brew services start ollama` / `ollama pull bge-m3`）与「换模型必须重建 collection」的警告。验证：`grep -n "EMBEDDING" .env.example` 显示新值与提示 ✅ 已通过

## 4. 接入 RAG 初始化链路

- [x] 4.1 修改 `agent-service/app/infra/llm.py` 的 `build_embedding_model()`：构造前调用 `resolve_embedding_config()` 做维度校验（表内模型维度不符即失败）；构造成功后在日志中记录实际模型名与向量维度（满足 spec 的「启动期记录实际生效的模型与维度」）。验证：`.venv/bin/python -c "from app.infra.llm import build_embedding_model; build_embedding_model()"` 无异常且日志出现模型名与 `1024` ✅ 已通过（实测输出：`embedding 模型初始化完成：模型=bge-m3，向量维度=1024`，真实向量化返回 1024 维）
- [x] 4.2 修改 `agent-service/app/rag/__init__.py`：创建 `Milvus` 时通过 `collection_description=build_embedding_fingerprint(...)` 把 embedding 指纹写进 collection 描述。验证：`.venv/bin/python -c "from app.rag import vector_store; print(vector_store.collection_description)"` 打印出含 `bge-m3` 与 `1024` 的指纹串 ✅ 已通过（实测：`embedding_model=bge-m3;dimensions=1024`，且真实 Milvus 上 `describe_collection` 读回同一字符串）
- [x] 4.3 在同文件加启动期一致性检查：collection 已存在时用 `client.describe_collection()` 读回描述并与当前指纹比对——不一致则抛错并提示 drop 该 collection 后重建；描述缺失（旧 collection）时打 WARN 提示重建但不阻断启动。验证：临时把 `EMBEDDING_MODEL` 改成 `qwen3-embedding:0.6b` 启动，报错信息包含「重建/drop collection」指引；改回 `bge-m3` 后正常启动 ✅ 已通过（`EMBEDDING_MODEL=qwen3-embedding:0.6b .venv/bin/python -c "import app.rag"` 退出码 1，错误信息含「请 drop 该 collection 后重建并重新入库」；默认配置退出码 0，日志「collection 的 embedding 指纹与当前配置一致（bge-m3 / 1024 维）」）
- [x] 4.4 确认 BM25 混合检索与 parent-child 召回逻辑不需要改动（bge-m3 无需 query 前缀），`app/rag/retriever.py` 与 `app/rag/pipeline.py` 保持不变。验证：`git diff --stat` 显示这两个文件未被修改 ✅ 已通过（`git status` 只有 `.env.example`、`config.py`、`infra/llm.py`、`rag/__init__.py` 被修改）

## 5. 向量库重建与端到端验证

- [x] 5.1 重建 collection：确认当前 Milvus 无遗留 collection（`utility.list_collections()`），若有则先 drop；然后启动服务让它用新模型与新指纹自动重建。验证：`describe_collection('insurance_collection')` 返回的 description 含 `embedding_model=bge-m3;dimensions=1024` ✅ 已通过（建库走 langchain-milvus 自身的 `add_documents` 路径，schema 的 description 会落到 collection 的 description；collection 建好后为空，指纹正确）
- [x] 5.2 端到端验证检索链路可用：在 collection 里临时写入探针条款，确认检索能返回语义正确的结果（等待期条款排在首位），且不抛向量维度/指纹相关错误；验证完删除探针数据。验证：检索返回非空结果且排序符合语义 ✅ 已通过（`similarity_search("等待期是多久")` 命中 2 条，"等待期"条款排第一；探针数据已删除，collection 计数归 0）。⚠️ 备注：走 `ParentChunkRetriever` 的完整链路还需要父块入库（PostgreSQL）与 DashScope rerank 凭据 —— rerank 当前返回 `401 InvalidApiKey`（`deploy/milvus/user.yaml` 里的 DashScope key 已失效，与本次改动无关）
- [x] 5.3 验证「换模型必重建」的拦截生效：把 `EMBEDDING_MODEL` 临时改成 `qwen3-embedding:0.6b`（同维度 1024），启动必须失败并提示重建——证明不是只靠维度校验。验证：错误信息出现且进程非 0 退出 ✅ 已通过（退出码 1，错误信息指出「collection 中记录的 embedding 模型是 bge-m3，与当前配置的 qwen3-embedding:0.6b 不一致」）

## 6. 项目文档

- [x] 6.1 在项目根 `README.md` 增加「本地 embedding 模型（Ollama）」小节：写明 `brew install ollama` / `brew services start ollama` / `ollama pull bge-m3` 三步、默认模型 `bge-m3` 与 1024 维、以及「换 embedding 模型必须 drop 并重建 `insurance_collection`」的醒目提示。验证：README 中能搜到 `bge-m3` 与「重建」✅ 已通过
- [x] 6.2 跑一遍现有测试全量，确保没有回归。验证：`.venv/bin/python -m tests.run_tests_stdlib` 输出 `161 passed, 0 failed` ✅ 已通过（148 条原有用例 + 13 条新增）

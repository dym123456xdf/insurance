"""RAG 检索评测的**纯函数**层。

本包只放「输入 → 数字」的纯函数（指标计算、评测集加载与校验），
不放「跑一次评测」的工具脚本——那部分在 `agent-service/evals/` 下。

**依赖约束（重要）**：本包内的模块 MUST NOT 依赖 Milvus / httpx / structlog，
MUST NOT 触发向量库客户端的创建。原因是仓库的测试约定是「测试不连外部服务」，
而 `app/rag/__init__.py`（本包的父包）会在**首次访问** `vector_store` /
`embeddings` / `rag_pipeline` / `retriever` 时创建 Milvus 客户端并做 embedding
指纹校验——一旦评测模块 import 到那些名字，单测就会被拖进外部依赖
（连不上 Milvus 就直接失败，而不是断言失败）。

因此本包内的模块：
- 只 import 标准库；
- 需要类型时用 `TYPE_CHECKING` 或鸭子类型（读 `.section_path` 属性），
  绝不 `from app.rag import vector_store`。
"""

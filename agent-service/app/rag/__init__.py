"""RAG 检索能力的装配层。

**懒加载（PEP 562）**：Milvus 客户端、embedding 模型、Pipeline 都是重依赖，
但它们**只在真正要用检索时**才创建。这么做的直接原因：`app/rag/fusion.py`
与 `app/rag/reranker.py` 是纯函数模块，必须能被单测直接 import 而**不连任何
外部服务**——而 `import app.rag.fusion` 会先执行本文件的 `__init__.py`，
如果这里在模块级建 Milvus 客户端，"导入"就变成了"连 Milvus"，
本仓库"测试不连外部服务"的约定当场破掉。

因此分工是：

- 模块级只放常量与函数（`init_rag` / `close_rag` / `_bootstrap`）；
- 重依赖的创建收在 `_bootstrap()` 里，由模块级 `__getattr__` 在第一次访问
  `embeddings` / `vector_store` / `rag_pipeline` / `retriever` 时触发；
- `init_rag()` 供应用启动期**显式**调用——启动时的 embedding 指纹校验
  照常在启动时发生，不会被推迟到第一次用户提问。

重依赖仍然要建，只是**建得更晚**：应用启动时建一次（校验指纹），
之后复用同一个实例。
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.core.embedding import (
    build_embedding_fingerprint,
    check_embedding_fingerprint,
)
from app.core.exceptions import EmbeddingConfigException
from app.core.logging import get_logger

logger = get_logger(__name__)

COLLECTION_NAME = "insurance_collection"

# 这些名字是懒加载的：第一次被访问时才创建重依赖
_LAZY_EXPORTS = frozenset({"embeddings", "vector_store", "rag_pipeline", "retriever"})

_bootstrapped = False


def _check_collection_embedding(vector_store: Any) -> None:
    """确认 collection 里的向量与当前 embedding 模型兼容。

    **为什么必须查**：维度相同 ≠ 向量兼容。换了 embedding 模型却没重建 collection，
    Milvus 不会报任何错（旧向量的维度对得上），但两者的向量落在完全不同的语义空间，
    检索结果全是噪声——这是一类静默失真，只能在这里拦下来。

    - 模型/维度不一致 → 启动失败，并提示 drop collection 后重建；
    - collection 还没建（首次入库前）→ 正常，等它用当前模型创建；
    - 老 collection 没写指纹 → 无法确认兼容，只 WARN 提醒重建，不阻断启动。
    """
    client = vector_store.client
    collection_name = vector_store.collection_name

    if not client.has_collection(collection_name):
        logger.info(f"collection {collection_name} 尚未创建，将使用当前 embedding 模型创建")
        return

    description = client.describe_collection(collection_name).get("description")
    check = check_embedding_fingerprint(
        settings.rag.embedding_model,
        settings.rag.embedding_dimensions,
        description,
    )

    if check.status == "unknown":
        logger.warning(check.message)
        return

    if not check.is_match:
        raise EmbeddingConfigException(check.message)

    logger.info(check.message)


def _bootstrap() -> None:
    """创建重依赖：embedding 模型 → Milvus 客户端 → Pipeline → Retriever。"""
    global _bootstrapped
    if _bootstrapped:
        return

    # 先置位再创建：防止创建过程中发生的重入（import app.rag.retriever 会再次
    # 触发 __getattr__）导致无限递归。失败时回滚，允许下次重试。
    _bootstrapped = True
    try:
        from langchain_milvus import Milvus, BM25BuiltInFunction

        from app.infra.llm import build_embedding_model
        from app.rag.pipeline import RAGPipeline
        from app.rag.retriever import ParentChunkRetriever

        # 1.初始化向量模型
        embeddings = build_embedding_model()

        # 2、初始化 VectorStore，会自动创建Collection
        # collection_description 里写的是 embedding 指纹（模型名 + 维度），
        # 用来在下次启动时确认这个 collection 里的向量是由哪个模型产生的。
        vector_store = Milvus(
            embedding_function=embeddings,
            collection_name=COLLECTION_NAME,
            collection_description=build_embedding_fingerprint(
                settings.rag.embedding_model,
                settings.rag.embedding_dimensions,
            ),
            builtin_function=BM25BuiltInFunction(analyzer_params={"type": "chinese"}),
            vector_field=["dense", "sparse"],
            connection_args={"uri": settings.rag.milvus_url},
            auto_id=True,
        )

        # 3.校验 collection 与当前 embedding 模型是否兼容
        _check_collection_embedding(vector_store)

        # 4.创建Pipeline
        rag_pipeline = RAGPipeline(vector_store)

        # 5.创建Retriever
        retriever = ParentChunkRetriever(vector_store)
    except BaseException:
        _bootstrapped = False
        raise

    # 6.挂到包命名空间上。注意 `retriever` 这个名字会遮住同名子模块
    # `app.rag.retriever`——这与本文件改造前的行为一致（`from app.rag import retriever`
    # 拿到的始终是 Retriever 实例，不是模块）。
    globals().update(
        embeddings=embeddings,
        vector_store=vector_store,
        rag_pipeline=rag_pipeline,
        retriever=retriever,
    )


def init_rag() -> None:
    """显式初始化重依赖。

    应用启动期调用：让 Milvus 客户端与 embedding 指纹校验在**启动时**发生，
    而不是等到第一次用户提问才发生——指纹不匹配是启动就该拦住的问题。
    """
    _bootstrap()


def close_rag() -> None:
    """关闭 RAG 相关资源（Pipeline、Milvus 客户端）。"""
    if not _bootstrapped:
        return

    pipeline = globals().get("rag_pipeline")
    if pipeline is not None:
        pipeline.close()

    vector_store = globals().get("vector_store")
    if vector_store is not None:
        vector_store.client.close()


def __getattr__(name: str) -> Any:
    """PEP 562：懒加载 `embeddings` / `vector_store` / `rag_pipeline` / `retriever`。"""
    if name in _LAZY_EXPORTS:
        _bootstrap()
        if name in globals():
            return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["COLLECTION_NAME", "init_rag", "close_rag"]

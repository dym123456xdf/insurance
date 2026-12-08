from langchain_milvus import Milvus, BM25BuiltInFunction

from app.core.config import settings
from app.core.embedding import (
    EmbeddingConfigError,
    build_embedding_fingerprint,
    check_embedding_fingerprint,
)
from app.core.logging import get_logger
from app.infra.llm import build_embedding_model
from app.rag.pipeline import RAGPipeline
from app.rag.retriever import ParentChunkRetriever

logger = get_logger(__name__)

COLLECTION_NAME = "insurance_collection"


def _check_collection_embedding(vector_store: Milvus) -> None:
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
        raise EmbeddingConfigError(check.message)

    logger.info(check.message)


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


# 6.关闭资源
def close_rag():
    rag_pipeline.close()
    vector_store.client.close()


__all__ = ['pipeline', 'retriever', 'close_rag']

"""RAG 检索：查询改写 → 多路召回 → RRF 融合 → cross-encoder 重排 → 父块展开。

链路（见 openspec 变更 `add-hybrid-retrieval-rrf-rerank` 的 design.md，
以及 `add-rag-query-rewriting` 的 design.md）：

```text
    查询改写（默认关闭）→ 检索式列表 [原查询, 改写式1, 改写式2, ...]
                                              │
    稠密路（bge-m3 向量）× N ┐                     │
    稀疏路（BM25 全文）   × N ┴─→ RRF 融合(k=60) ─→ 截断(≤RERANK_TOP_N) ─→ cross-encoder 重排 ─→ 父块展开
                                                        │
                                                   └─(重排不可用时)→ 直接用 RRF 序
```

**两级分工**（D8）：RRF 只负责「合并 + 去重 + 剪枝」，**不承诺**顺序质量；
cross-encoder 是**唯一的提质环节**。两级串联，不是二选一。

**查询改写只是让「路数变多」**：有 N 条检索式就召回 2N 路，融合逻辑一个字都不用改。
改写关闭 / 降级时检索式列表就是 `[原查询]`，链路行为与引入改写能力之前**完全一致**。

**可用性优先**：精排是"锦上添花"，不是"生死攸关"。重排服务没起来 / 超时 /
返回异常 → 降级为 RRF 序，检索照常返回；某一路召回失败 → 跳过该路，用其余路
继续；改写服务挂掉 → 退回只用原查询。**任何一环出问题都不允许让整个检索失败**。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Sequence

from langchain_milvus import Milvus

from app.core.config import settings
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.infra.langfuse import observe
from app.observability.rag import (
    parent_expansion_input,
    parent_expansion_output,
    recall_input,
    recall_output,
    rerank_input,
    rerank_output,
)
from app.rag import fusion
from app.rag.exceptions import RerankUnavailableException
from app.rag.reranker import LlamaCppReranker, Reranker
from app.rag.repository import ParentChunkRepository
from app.rag.rewriter import QueryRewriter, get_query_rewriter, is_rewrite_enabled

logger = get_logger(__name__)

DENSE_FIELD = "dense"
SPARSE_FIELD = "sparse"

# 重排降级事件名。**单一来源**：事件名是评测报告的消费契约
# （add-rag-retrieval-eval 的 D6 靠捕获它统计降级率），写成常量是为了
# 「改名时不会漏改其中一处」——同一个字面量在代码里只出现这一次。
EVENT_RERANK_DEGRADED = "rag_rerank_degraded"

# 召回时取回的字段。`pk`（主键）由 Milvus 直接放在结果对象的 id 上，不需要额外声明。
OUTPUT_FIELDS = ["text", "parent_id", "product_id"]


class ParentChunkRetriever:
    """按查询检索子块，返回排好序的父块。"""

    def __init__(
        self,
        vector_store: Milvus,
        reranker: Reranker | None = None,
        rewriter: QueryRewriter | None = None,
    ) -> None:
        self._vector_store = vector_store
        # 注入的 reranker（测试用）。不注入时**每次重排按当前配置创建**——
        # 配置在调用时才读，跟 rerank_enabled 保持一致，否则改配置不生效。
        self._reranker = reranker
        # 注入的改写器（测试用）。不注入时按当前配置解析：关闭 → 空实现，
        # 开启 → 全局单例（缓存必须跨调用存活）。
        self._rewriter = rewriter

    def _get_reranker(self) -> Reranker:
        if self._reranker is not None:
            return self._reranker
        return LlamaCppReranker(
            base_url=settings.rag.rerank_base_url,
            model=settings.rag.rerank_model,
            timeout=settings.rag.rerank_timeout,
        )

    def _get_rewriter(self) -> QueryRewriter:
        """取改写器。

        降级判定**全部在改写器内部**（见 `app/rag/rewriter.py`），所以这里拿到
        的列表一定是「至少含原查询的合法列表」——本方法不需要写任何 try/except。
        """
        if self._rewriter is not None:
            return self._rewriter
        return get_query_rewriter()

    async def retrieve(self, query: str, k: int, product_id: int) -> list[Any]:
        """检索并返回最多 `k` 个父块。

        Args:
            query: 用户原始查询
            k: 返回的父块数量上限
            product_id: 限定产品范围（**在检索时过滤**，不是先召回再过滤）
        """
        started = time.perf_counter()

        # 1.查询改写（关闭 / 降级时都是 [原查询]，链路行为与引入改写前一致）
        #
        # 观测点挂在**改写器自己的 `rewrite()`** 上（`app/rag/rewriter.py`）：
        # 「降级」与「缓存命中」两个标记在**那一次调用内部**算出，不靠改写器
        # 实例上的跨请求诊断字段（改写器是全局单例，并发请求会互相覆盖）。
        rewrite_started = time.perf_counter()
        rewriter = self._get_rewriter()
        queries = await rewriter.rewrite(query)
        rewrite_ms = round((time.perf_counter() - rewrite_started) * 1000)

        # 2.多路召回（N 条检索式 → 2N 路并行）
        dense_lists, sparse_lists = await self._recall(queries, product_id)

        # 3.RRF 融合 + 截断到重排候选上限
        #    改写式与原查询在融合中**地位相同**：不引入任何按来源分支的权重。
        #    观测点挂在**既有的** `fusion.rrf_fuse` 上（见 `app/rag/fusion.py`）。
        fused = fusion.rrf_fuse(
            [*dense_lists, *sparse_lists],
            k=settings.rag.rrf_k,
            top_n=settings.rag.rerank_top_n,
        )

        # 4.重排（不可用时降级为 RRF 序）
        ordered, rerank_meta = await self._rerank(query, fused)

        # 5.展开成父块
        parent_chunks = await self._expand_parents(ordered, k)

        # 日志事件名与字段名是评测报告的消费契约（见 tasks 7.6），
        # **不要随意改名**——评测按事件名捕获、按字段名归因
        logger.info(
            "rag_retrieval_done",
            rewrite_enabled=is_rewrite_enabled(),
            rewrite_ms=rewrite_ms,
            rewrite_queries=len(queries),
            recall_queries=len(queries),
            rewrite_cache_hit=getattr(rewriter, "last_cache_hit", None),
            dense_hits=sum(len(items) for items in dense_lists),
            sparse_hits=sum(len(items) for items in sparse_lists),
            fused_candidates=len(fused),
            rerank_input=rerank_meta["input"],
            rerank_ms=rerank_meta["ms"],
            rerank_degraded=rerank_meta["degraded"],
            rerank_reason=rerank_meta["reason"],
            parent_count=len(parent_chunks),
            elapsed_ms=round((time.perf_counter() - started) * 1000),
        )
        return parent_chunks

    async def _recall(
        self,
        queries: list[str],
        product_id: int,
    ) -> tuple[list[list[fusion.Chunk]], list[list[fusion.Chunk]]]:
        """按检索式展开成 2N 路并行召回；任一路失败只记录日志，不影响其余路。

        每条检索式各跑一路稠密（向量）与一路稀疏（BM25）。**各路都保持
        `product_id` 过滤**——改写产生的检索式不许绕过产品范围约束。
        """
        tasks: list[Any] = []
        for query in queries:
            tasks.append(asyncio.to_thread(self._search_dense, query, product_id))
            tasks.append(asyncio.to_thread(self._search_sparse, query, product_id))

        results = await asyncio.gather(*tasks, return_exceptions=True)

        dense_lists: list[list[fusion.Chunk]] = []
        sparse_lists: list[list[fusion.Chunk]] = []
        for index, result in enumerate(results):
            path_name = DENSE_FIELD if index % 2 == 0 else SPARSE_FIELD
            if isinstance(result, BaseException):
                # 取消信号要往外抛，不能被当成"这条路失败了"吞掉
                if isinstance(result, asyncio.CancelledError):
                    raise result
                logger.warning(
                    "rag_recall_path_failed",
                    path=path_name,
                    query_index=index // 2,
                    reason=str(result),
                )
                continue
            if path_name == DENSE_FIELD:
                dense_lists.append(result)
            else:
                sparse_lists.append(result)

        return dense_lists, sparse_lists

    @observe(
        name="rag:recall_dense",
        input_extractor=recall_input,
        output_extractor=recall_output,
    )
    def _search_dense(self, query: str, product_id: int) -> list[fusion.Chunk]:
        """稠密语义路：以查询向量检索。

        观测点记录**产品过滤条件**与**召回条数**——这两个字段回答了
        "这次为什么没召回到条款"最常见的两个原因（范围不对 / 根本没召回）。

        观测点开在**这个同步方法**上：真正的检索是阻塞调用（Milvus gRPC），
        经 `asyncio.to_thread` 跑在线程里，而 `to_thread` 会 `copy_context()`
        传播 contextvars——线程里的观测点照样挂在调用点的当前观测点之下，
        父子关系正确。不需要为了埋点再包一层 async。
        """
        vector = self._vector_store.embeddings.embed_query(query)
        hits = self._vector_store.client.search(
            collection_name=self._vector_store.collection_name,
            data=[vector],
            anns_field=DENSE_FIELD,
            filter=f"product_id == {product_id}",
            limit=settings.rag.recall_top_k,
            output_fields=OUTPUT_FIELDS,
        )
        return self._to_chunks(hits)

    @observe(
        name="rag:recall_sparse",
        input_extractor=recall_input,
        output_extractor=recall_output,
    )
    def _search_sparse(self, query: str, product_id: int) -> list[fusion.Chunk]:
        """稀疏关键词路：原始文本走 Milvus 全文检索（BM25 中文 analyzer）。

        BM25 路的价值在专有名词、条款编号、术语——这些恰好是稠密向量容易漏掉的。

        观测点与稠密路同一套字段口径（挂在**既有的**这个同步方法上）。
        """
        hits = self._vector_store.client.search(
            collection_name=self._vector_store.collection_name,
            data=[query],
            anns_field=SPARSE_FIELD,
            filter=f"product_id == {product_id}",
            limit=settings.rag.recall_top_k,
            output_fields=OUTPUT_FIELDS,
        )
        return self._to_chunks(hits)

    @staticmethod
    def _to_chunks(hits: Sequence[Sequence[dict]]) -> list[fusion.Chunk]:
        """把 Milvus 检索结果转成融合用的统一候选结构。

        跨路去重用**主键**，不用正文——正文可能重复。

        注意主键的字段名取决于 collection 的 schema：本项目的主键字段就叫
        `pk`（Milvus 默认叫 `id`）。两种都认，认错会让所有候选塌成同一个
        id 去重成一个——这种错误不报错，只是候选池莫名其妙只剩一条。
        """
        chunks: list[fusion.Chunk] = []
        index = 0
        for group in hits:
            for hit in group:
                entity = hit.get("entity") or {}
                chunks.append(
                    fusion.Chunk(
                        id=ParentChunkRetriever._hit_id(hit, entity, index),
                        payload={
                            "text": entity.get("text", ""),
                            "parent_id": entity.get("parent_id"),
                            "product_id": entity.get("product_id"),
                        },
                    )
                )
                index += 1
        return chunks

    @staticmethod
    def _hit_id(hit: dict, entity: dict, index: int) -> str:
        """取检索结果的主键值。

        `id` 是 Milvus 的默认主键名，`pk` 是本项目 collection 的主键名，
        两者都可能出现。实在取不到时按位置兜底——**宁可各候选独立，也不要
        全部塌成同一个 id**：塌成同一个不会报错，只会让候选池莫名其妙只剩
        一条，重排完全失效。
        """
        for key in ("id", "pk"):
            value = hit.get(key)
            if value is not None:
                return str(value)
        for key in ("id", "pk"):
            value = entity.get(key)
            if value is not None:
                return str(value)
        return f"__no_pk__{index}"

    @observe(
        name="rag:rerank",
        input_extractor=rerank_input,
        output_extractor=rerank_output,
    )
    async def _rerank(
        self,
        query: str,
        candidates: list[fusion.Chunk],
    ) -> tuple[list[fusion.Chunk], dict[str, Any]]:
        """用 cross-encoder 精排；不可用时降级为 RRF 序。

        **降级事实与降级原因落在返回值的 `meta` 里**——观测点从返回值里读
        （见 `app/observability/rag.py` 的 `rerank_output`），这是"这次为什么
        没提质"在链路视图里的唯一答案来源。
        """
        meta: dict[str, Any] = {
            "input": len(candidates),
            "ms": 0,
            "degraded": False,
            "reason": None,
        }

        # 关闭重排：一等公民运行模式，不是降级——不记 degraded、不记原因
        if not settings.rag.rerank_enabled:
            return candidates, meta

        if not candidates:
            return candidates, meta

        documents = [str(chunk.payload.get("text", "")) for chunk in candidates]

        started = time.perf_counter()
        try:
            scored = await self._get_reranker().rerank(query, documents, len(candidates))
        except RerankUnavailableException as exc:
            meta["degraded"] = True
            meta["reason"] = str(exc)
            meta["ms"] = round((time.perf_counter() - started) * 1000)
            # 事件名 `EVENT_RERANK_DEGRADED` 是评测变更（add-rag-retrieval-eval 的 D6）
            # 的前置契约：评测靠捕获这个事件统计降级率，不允许改。
            logger.warning(
                EVENT_RERANK_DEGRADED,
                reason=str(exc),
                detail="退回 RRF 排序",
            )
            return candidates, meta

        meta["ms"] = round((time.perf_counter() - started) * 1000)

        if not scored:
            meta["degraded"] = True
            meta["reason"] = "重排服务返回空结果"
            logger.warning(
                EVENT_RERANK_DEGRADED,
                reason=meta["reason"],
                detail="退回 RRF 排序",
            )
            return candidates, meta

        # 按分数重排。服务端没返回的候选按原 RRF 序补到后面——一个候选都不丢。
        returned = {index for index, _ in scored}
        by_index = {index: chunk for index, chunk in enumerate(candidates)}
        ordered = [by_index[index] for index, _ in scored if index in by_index]
        ordered.extend(
            chunk for index, chunk in enumerate(candidates) if index not in returned
        )
        return ordered, meta

    @observe(
        name="rag:parent_expansion",
        input_extractor=parent_expansion_input,
        output_extractor=parent_expansion_output,
    )
    async def _expand_parents(
        self,
        candidates: list[fusion.Chunk],
        k: int,
    ) -> list[Any]:
        """子块 → 父块：按子块顺序取 `parent_id`、去重保序、查库、按序返回。

        - 查不到的 `parent_id` 跳过，不抛错；
        - 返回数量不超过 `k`。
        """
        parent_ids = list(
            dict.fromkeys(
                chunk.payload.get("parent_id")
                for chunk in candidates
                if chunk.payload.get("parent_id")
            )
        )
        if not parent_ids:
            return []

        async with AsyncSessionFactory() as session:
            repo = ParentChunkRepository(session)
            parents = await repo.query_by_ids(parent_ids)

        parent_by_id = {str(parent.id): parent for parent in parents}

        parent_chunks: list[Any] = []
        for parent_id in parent_ids:
            parent = parent_by_id.get(parent_id)
            if parent is None:
                continue
            parent_chunks.append(parent)
            if len(parent_chunks) >= k:
                break
        return parent_chunks

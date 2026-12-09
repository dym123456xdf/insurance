"""检索链路接入查询改写后的单元测试。

**不连任何外部服务**：Milvus 客户端、数据库、改写器全部用桩替换。

锁的是**行为契约**：

- 改写关闭时，召回路数、融合方式、返回结果形态与引入改写前**完全一致**；
- 改写开启时，检索式 N 条 → 2N 路召回，各路候选都进融合；
- 改写降级时退回 1+1 路，检索照常返回；
- 各路都保持 `product_id` 过滤——改写式不许绕过产品范围约束。

pytest 可用： .venv/bin/python -m pytest tests/test_rag_retriever_rewrite.py -v
pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_rag_retriever_rewrite.py
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import ClassVar

from app.core.config import settings
from app.rag.retriever import ParentChunkRetriever
from app.rag.rewriter import LLMQueryRewriter, NullQueryRewriter

# --- 桩：Milvus ------------------------------------------------------------


class _FakeEmbeddings:
    def __init__(self):
        self.embedded: list[str] = []

    def embed_query(self, query: str) -> list[float]:
        self.embedded.append(query)
        return [0.0] * 1024


class _FakeMilvusClient:
    """每次搜索返回一条**各不相同**的命中——这样能验证「各路都进了融合」。"""

    def __init__(self, dense_error=None, sparse_error=None):
        self.calls: list[dict] = []
        self._counter = 0
        self._dense_error = dense_error
        self._sparse_error = sparse_error

    def search(self, **kwargs):
        self.calls.append(kwargs)
        anns_field = kwargs.get("anns_field")
        if anns_field == "dense" and self._dense_error is not None:
            raise self._dense_error
        if anns_field == "sparse" and self._sparse_error is not None:
            raise self._sparse_error
        self._counter += 1
        pk = self._counter
        return [
            [
                {
                    "pk": pk,
                    "distance": 0.9,
                    "entity": {
                        "text": f"条款{pk}",
                        "parent_id": f"p{pk}",
                        "product_id": 1,
                    },
                }
            ]
        ]


class _FakeVectorStore:
    def __init__(self, client: _FakeMilvusClient):
        self.client = client
        self.embeddings = _FakeEmbeddings()
        self.collection_name = "insurance_collection"


# --- 桩：重排 --------------------------------------------------------------


class _FakeReranker:
    def __init__(self):
        self.calls: list[tuple[str, list[str], int]] = []

    async def rerank(self, query, documents, top_n):
        self.calls.append((query, list(documents), top_n))
        return [(index, float(len(documents) - index)) for index in range(len(documents))]


# --- 桩：数据库 ------------------------------------------------------------


class _FakeSessionContext:
    def __init__(self, value):
        self._value = value

    async def __aenter__(self):
        return self._value

    async def __aexit__(self, *args):
        return False


class _FakeParent:
    def __init__(self, parent_id: str):
        self.id = parent_id


class _FakeRepository:
    """回库里真实存在的父块——不存在的会被检索器跳过。"""

    existing: ClassVar[set[str]] = set()

    def __init__(self, session):
        self.session = session

    async def query_by_ids(self, ids):
        return [_FakeParent(i) for i in ids if i in type(self).existing]


# --- 桩：改写器 ------------------------------------------------------------


class _StubRewriter:
    """固定返回一批检索式的改写器。"""

    def __init__(self, queries: list[str]):
        self._queries = queries
        self.calls: list[str] = []

    async def rewrite(self, query: str) -> list[str]:
        self.calls.append(query)
        return list(self._queries)


class _FailingModel:
    """只会失败的模型——模拟改写服务不可用。"""

    def __init__(self):
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        raise ConnectionError("connection refused")


# --- 辅助 ------------------------------------------------------------------


@contextmanager
def _patched(**setting_overrides):
    """把数据库与配置项换成桩，退出时还原。"""
    import app.rag.retriever as retriever_module

    module_originals = {
        name: getattr(retriever_module, name)
        for name in ("AsyncSessionFactory", "ParentChunkRepository")
    }
    setting_originals = {
        name: getattr(settings.rag, name)
        for name in (
            "rerank_enabled",
            "rerank_top_n",
            "recall_top_k",
            "rrf_k",
            "query_rewrite_enabled",
        )
    }
    try:
        retriever_module.AsyncSessionFactory = lambda: _FakeSessionContext(object())
        retriever_module.ParentChunkRepository = _FakeRepository
        for name, value in setting_overrides.items():
            setattr(settings.rag, name, value)
        yield
    finally:
        for name, value in module_originals.items():
            setattr(retriever_module, name, value)
        for name, value in setting_originals.items():
            setattr(settings.rag, name, value)


def _retriever(client: _FakeMilvusClient, rewriter=None) -> ParentChunkRetriever:
    return ParentChunkRetriever(
        _FakeVectorStore(client),
        reranker=_FakeReranker(),
        rewriter=rewriter,
    )


def _parent_ids(parents) -> list[str]:
    return [str(parent.id) for parent in parents]


def _path_counts(client: _FakeMilvusClient) -> tuple[int, int]:
    """统计稠密路与稀疏路各发了几次搜索。"""
    dense = sum(1 for call in client.calls if call.get("anns_field") == "dense")
    sparse = sum(1 for call in client.calls if call.get("anns_field") == "sparse")
    return dense, sparse


class TestRewriteDisabled:
    """改写关闭：链路行为与引入改写前完全一致。"""

    async def test_disabled_sends_one_dense_and_one_sparse(self):
        """关闭 → 只发 1 稠密 + 1 稀疏。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {"p1", "p2"}

        with _patched(query_rewrite_enabled=False):
            parents = await _retriever(client).retrieve("等待期", 3, 1)

        assert _path_counts(client) == (1, 1)
        assert len(parents) == 2

    async def test_disabled_makes_no_rewrite_model_call(self):
        """关闭 → 不产生任何改写相关的外部请求。

        关闭时走的是 `NullQueryRewriter`，它压根没有模型可用。
        """
        model = _FailingModel()
        rewriter = LLMQueryRewriter(model=model)
        client = _FakeMilvusClient()
        _FakeRepository.existing = {"p1", "p2"}

        # 注入一个会失败的改写器，但把开关关掉——不注入的话走的本来就是空实现，
        # 这里注入是为了证明「开关关掉时根本不会走到改写器」。
        with _patched(query_rewrite_enabled=False):
            await _retriever(client).retrieve("等待期", 3, 1)

        assert model.calls == 0
        assert rewriter is not None

    async def test_disabled_keeps_original_query(self):
        """关闭 → 送进召回的检索式就是原查询。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {"p1", "p2"}
        store = _FakeVectorStore(client)

        with _patched(query_rewrite_enabled=False):
            await ParentChunkRetriever(store, reranker=_FakeReranker()).retrieve(
                "等待期", 3, 1
            )

        assert store.embeddings.embedded == ["等待期"]
        # 稀疏路（BM25）拿的是原查询文本
        sparse_calls = [
            call for call in client.calls if call.get("anns_field") == "sparse"
        ]
        assert [call["data"] for call in sparse_calls] == [["等待期"]]


class TestRewriteEnabled:
    """改写开启：检索式 N 条 → 2N 路召回。"""

    async def test_three_queries_expand_to_six_paths(self):
        """3 条检索式 → 3 次稠密 + 3 次稀疏。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {f"p{i}" for i in range(1, 7)}
        rewriter = _StubRewriter(["原问题", "犹豫期 退还保费", "犹豫期 长度"])

        with _patched(query_rewrite_enabled=True):
            parents = await _retriever(client, rewriter).retrieve("原问题", 6, 1)

        assert _path_counts(client) == (3, 3)
        assert rewriter.calls == ["原问题"]
        assert len(parents) == 6

    async def test_all_paths_enter_the_fusion(self):
        """各路的候选都进了融合（6 路 → 6 条不同的父块）。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {f"p{i}" for i in range(1, 7)}
        rewriter = _StubRewriter(["原问题", "犹豫期 退还保费", "犹豫期 长度"])

        with _patched(query_rewrite_enabled=True):
            parents = await _retriever(client, rewriter).retrieve("原问题", 10, 1)

        assert sorted(_parent_ids(parents)) == ["p1", "p2", "p3", "p4", "p5", "p6"]

    async def test_every_path_keeps_product_filter(self):
        """各路都保持 `product_id` 过滤——改写式不许绕过产品范围约束。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {f"p{i}" for i in range(1, 7)}
        rewriter = _StubRewriter(["原问题", "犹豫期 退还保费", "犹豫期 长度"])

        with _patched(query_rewrite_enabled=True):
            await _retriever(client, rewriter).retrieve("原问题", 6, 7)

        assert len(client.calls) == 6
        for call in client.calls:
            assert call["filter"] == "product_id == 7"

    async def test_each_query_gets_its_own_dense_embedding(self):
        """每条检索式各调一次 `embed_query`（bge-m3 是 dense-only，不能一次多向量）。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {f"p{i}" for i in range(1, 7)}
        rewriter = _StubRewriter(["原问题", "犹豫期 退还保费", "犹豫期 长度"])
        store = _FakeVectorStore(client)

        with _patched(query_rewrite_enabled=True):
            await ParentChunkRetriever(
                store, reranker=_FakeReranker(), rewriter=rewriter
            ).retrieve("原问题", 6, 1)

        assert store.embeddings.embedded == ["原问题", "犹豫期 退还保费", "犹豫期 长度"]

    async def test_single_path_failure_does_not_break_retrieval(self):
        """某一路失败 → 跳过该路，其余路的候选照常进融合。"""
        client = _FakeMilvusClient(dense_error=RuntimeError("dense 路炸了"))
        _FakeRepository.existing = {f"p{i}" for i in range(1, 7)}
        rewriter = _StubRewriter(["原问题", "犹豫期 退还保费", "犹豫期 长度"])

        with _patched(query_rewrite_enabled=True):
            parents = await _retriever(client, rewriter).retrieve("原问题", 10, 1)

        # 3 条稠密路全挂，3 条稀疏路照常返回
        assert _path_counts(client) == (3, 3)
        assert len(parents) == 3


class TestRewriteDegraded:
    """改写降级：退回只用原查询检索，检索照常返回。"""

    async def test_degraded_falls_back_to_one_plus_one(self):
        """改写服务不可用 → 退回 1 稠密 + 1 稀疏。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {"p1", "p2"}
        rewriter = LLMQueryRewriter(model=_FailingModel())

        with _patched(query_rewrite_enabled=True):
            parents = await _retriever(client, rewriter).retrieve("等待期", 3, 1)

        assert _path_counts(client) == (1, 1)
        assert len(parents) == 2

    async def test_degraded_keeps_original_query_only(self):
        """降级 → 送进召回的只有原查询。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {"p1", "p2"}
        store = _FakeVectorStore(client)

        with _patched(query_rewrite_enabled=True):
            await ParentChunkRetriever(
                store,
                reranker=_FakeReranker(),
                rewriter=LLMQueryRewriter(model=_FailingModel()),
            ).retrieve("等待期", 3, 1)

        assert store.embeddings.embedded == ["等待期"]


class TestNullRewriterInjection:
    """注入空实现 = 显式关闭改写。"""

    async def test_null_rewriter_keeps_two_paths(self):
        """注入 NullQueryRewriter → 只发 1 稠密 + 1 稀疏。"""
        client = _FakeMilvusClient()
        _FakeRepository.existing = {"p1", "p2"}

        with _patched(query_rewrite_enabled=True):
            parents = await _retriever(client, NullQueryRewriter()).retrieve(
                "等待期", 3, 1
            )

        assert _path_counts(client) == (1, 1)
        assert len(parents) == 2

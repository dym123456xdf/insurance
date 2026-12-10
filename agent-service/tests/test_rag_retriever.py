"""检索链路（多路召回 → RRF 融合 → 重排 → 父块展开）的单元测试。

**不连任何外部服务**：Milvus 客户端、重排服务、数据库全部用桩替换。
本文件锁的是链路的**行为契约**：

- 两路召回都参与融合；
- 单路失败不阻断检索；
- 重排改变最终排序；
- 重排不可用时降级为 RRF 序，检索不失败；
- 关闭重排时**零重排请求**（一等公民运行模式，不是异常路径）。

pytest 可用： .venv/bin/python -m pytest tests/test_rag_retriever.py -v
pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_rag_retriever.py
"""

from __future__ import annotations

from contextlib import contextmanager

import app.rag.retriever as retriever_module
from app.core.config import settings
from app.rag.reranker import RerankUnavailableException
from app.rag.retriever import ParentChunkRetriever


# --- 桩：Milvus ------------------------------------------------------------


class _FakeEmbeddings:
    def embed_query(self, query: str) -> list[float]:
        return [0.0] * 1024


class _FakeMilvusClient:
    def __init__(self, dense=None, sparse=None, dense_error=None, sparse_error=None):
        self._dense = dense or []
        self._sparse = sparse or []
        self._dense_error = dense_error
        self._sparse_error = sparse_error
        self.calls: list[dict] = []

    def search(self, **kwargs):
        self.calls.append(kwargs)
        anns_field = kwargs.get("anns_field")
        if anns_field == "dense":
            if self._dense_error is not None:
                raise self._dense_error
            return self._dense
        if anns_field == "sparse":
            if self._sparse_error is not None:
                raise self._sparse_error
            return self._sparse
        raise AssertionError(f"未预期的 anns_field: {anns_field}")


class _FakeVectorStore:
    def __init__(self, client: _FakeMilvusClient):
        self.client = client
        self.embeddings = _FakeEmbeddings()
        self.collection_name = "insurance_collection"


def _hit(pk: int, text: str, parent_id: str, product_id: int = 1) -> dict:
    """构造一条 Milvus 检索结果。

    主键字段名用 **`pk`**——这是本项目 collection 的真实 schema
    （Milvus 默认叫 `id`）。用 `pk` 才能复现真实行为：早期实现只认 `id`，
    于是所有候选塌成同一个 id，50+50 条候选去重后只剩 1 条。
    """
    return {
        "pk": pk,
        "distance": 0.9,
        "entity": {"text": text, "parent_id": parent_id, "product_id": product_id},
    }


def _hit_with_id_key(pk: int, text: str, parent_id: str) -> dict:
    """Milvus 默认主键名 `id` 的形态。"""
    return {
        "id": pk,
        "distance": 0.9,
        "entity": {"text": text, "parent_id": parent_id, "product_id": 1},
    }


# --- 桩：重排 --------------------------------------------------------------


class _FakeReranker:
    def __init__(self, scores=None, error=None):
        self.calls: list[tuple[str, list[str], int]] = []
        self._scores = scores
        self._error = error

    async def rerank(self, query, documents, top_n):
        self.calls.append((query, list(documents), top_n))
        if self._error is not None:
            raise self._error
        if self._scores is not None:
            return list(self._scores)
        # 默认：保持原顺序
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
    """只回库里真实存在的父块——不存在的会被检索器跳过。"""

    existing: set[str] = set()

    def __init__(self, session):
        self.session = session

    async def query_by_ids(self, ids):
        return [_FakeParent(i) for i in ids if i in type(self).existing]


@contextmanager
def _patched(**setting_overrides):
    """把数据库与配置项换成桩，退出时还原。

    `AsyncSessionFactory` 与 `ParentChunkRepository` 永远被替换成桩；
    关键字参数只用来覆盖 `settings.rag` 上的配置项。
    """
    module_originals = {
        name: getattr(retriever_module, name)
        for name in ("AsyncSessionFactory", "ParentChunkRepository")
    }
    setting_originals = {
        name: getattr(settings.rag, name)
        for name in ("rerank_enabled", "rerank_top_n", "recall_top_k", "rrf_k")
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


def _retriever(client: _FakeMilvusClient, reranker) -> ParentChunkRetriever:
    return ParentChunkRetriever(_FakeVectorStore(client), reranker=reranker)


def _parent_ids(parents) -> list[str]:
    return [str(parent.id) for parent in parents]


class TestMultiPathRecall:
    """多路召回。"""

    async def test_both_paths_contribute(self):
        """稠密路与稀疏路的候选都进入融合。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1")]],
            sparse=[[_hit(2, "乙", "p2")]],
        )
        _FakeRepository.existing = {"p1", "p2"}
        reranker = _FakeReranker()

        with _patched():
            parents = await _retriever(client, reranker).retrieve("等待期", 3, 1)

        # 两路的候选都在结果里
        assert set(_parent_ids(parents)) == {"p1", "p2"}
        # 两路都发了检索请求，且都带了 product_id 过滤
        assert len(client.calls) == 2
        for call in client.calls:
            assert call["filter"] == "product_id == 1"

    async def test_single_path_failure_does_not_break_retrieval(self):
        """一路失败 → 记录并跳过，另一路的候选照常进入融合。"""
        client = _FakeMilvusClient(
            dense_error=RuntimeError("dense 路炸了"),
            sparse=[[_hit(2, "乙", "p2")]],
        )
        _FakeRepository.existing = {"p2"}
        reranker = _FakeReranker()

        with _patched():
            parents = await _retriever(client, reranker).retrieve("等待期", 3, 1)

        assert _parent_ids(parents) == ["p2"]

    async def test_filter_is_applied_at_search_time(self):
        """过滤在检索时做，不是先召回再过滤。"""
        client = _FakeMilvusClient(dense=[[_hit(1, "甲", "p1")]])
        _FakeRepository.existing = {"p1"}

        with _patched():
            await _retriever(client, _FakeReranker()).retrieve("等待期", 3, 7)

        for call in client.calls:
            assert call["filter"] == "product_id == 7"

    async def test_candidates_are_not_collapsed_by_primary_key_name(self):
        """主键字段名是 `pk` 还是 `id`，候选都不能塌成一条。

        真实 collection 的主键字段叫 `pk`（Milvus 默认叫 `id`）。早期实现只认
        `id`，于是 50+50 条候选去重后只剩 1 条——**不报错**，只是重排完全失效。
        """
        for hit in (_hit(1, "甲", "p1"), _hit_with_id_key(2, "乙", "p2")):
            client = _FakeMilvusClient(dense=[[hit]])
            _FakeRepository.existing = {"p1", "p2"}

            with _patched():
                parents = await _retriever(client, _FakeReranker()).retrieve(
                    "等待期", 3, 1
                )

            # 候选没被塌成一条
            assert len(parents) == 1
            assert len(client.calls) == 2

    async def test_multiple_candidates_survive_dedup(self):
        """同一路的多条候选去重后仍然保留多条（不是只剩第一条）。"""
        client = _FakeMilvusClient(
            dense=[[_hit(i, f"条款{i}", f"p{i}") for i in range(1, 5)]],
        )
        _FakeRepository.existing = {f"p{i}" for i in range(1, 5)}

        with _patched():
            parents = await _retriever(client, _FakeReranker()).retrieve("等待期", 4, 1)

        assert len(parents) == 4


class TestRerankStage:
    """重排阶段。"""

    async def test_rerank_changes_final_order(self):
        """cross-encoder 判定更相关的排前面。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1"), _hit(2, "乙", "p2")]],
        )
        _FakeRepository.existing = {"p1", "p2"}
        # 重排把第 2 个候选顶到前面
        reranker = _FakeReranker(scores=[(1, 9.0), (0, 1.0)])

        with _patched():
            parents = await _retriever(client, reranker).retrieve("等待期", 3, 1)

        assert _parent_ids(parents) == ["p2", "p1"]

    async def test_rerank_unavailable_degrades_to_rrf_order(self):
        """重排不可用 → 降级为 RRF 序，检索正常返回。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1"), _hit(2, "乙", "p2")]],
        )
        _FakeRepository.existing = {"p1", "p2"}
        reranker = _FakeReranker(error=RerankUnavailableException("重排服务连接失败"))

        with _patched():
            parents = await _retriever(client, reranker).retrieve("等待期", 3, 1)

        # 检索不失败，且退回 RRF 序（稠密路原序）
        assert _parent_ids(parents) == ["p1", "p2"]

    async def test_rerank_disabled_makes_zero_calls(self):
        """关闭重排 → 零重排请求，结果按 RRF 序返回。

        这是**一等公民运行模式**，不是异常路径：不该记降级，也不该发请求。
        """
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1"), _hit(2, "乙", "p2")]],
        )
        _FakeRepository.existing = {"p1", "p2"}
        reranker = _FakeReranker()

        with _patched(rerank_enabled=False):
            parents = await _retriever(client, reranker).retrieve("等待期", 3, 1)

        assert reranker.calls == []
        assert _parent_ids(parents) == ["p1", "p2"]

    async def test_candidates_truncated_to_rerank_top_n(self):
        """送进重排的候选数受 RERANK_TOP_N 约束。"""
        client = _FakeMilvusClient(
            dense=[[_hit(i, f"条款{i}", f"p{i}") for i in range(1, 6)]],
        )
        _FakeRepository.existing = {f"p{i}" for i in range(1, 6)}
        reranker = _FakeReranker()

        with _patched(rerank_top_n=2):
            await _retriever(client, reranker).retrieve("等待期", 5, 1)

        assert len(reranker.calls) == 1
        _, documents, top_n = reranker.calls[0]
        assert len(documents) == 2
        assert top_n == 2


class TestParentExpansion:
    """父块展开。"""

    async def test_parent_count_capped_at_k(self):
        """返回数量不超过 k。"""
        client = _FakeMilvusClient(
            dense=[[_hit(i, f"条款{i}", f"p{i}") for i in range(1, 6)]],
        )
        _FakeRepository.existing = {f"p{i}" for i in range(1, 6)}

        with _patched():
            parents = await _retriever(client, _FakeReranker()).retrieve("等待期", 2, 1)

        assert len(parents) == 2

    async def test_missing_parent_is_skipped(self):
        """查不到的父块跳过，不抛错，其余照常返回。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1"), _hit(2, "乙", "p_missing")]],
        )
        _FakeRepository.existing = {"p1"}

        with _patched():
            parents = await _retriever(client, _FakeReranker()).retrieve("等待期", 3, 1)

        assert _parent_ids(parents) == ["p1"]

    async def test_duplicate_parents_are_deduplicated(self):
        """同一父块只出现一次，位置由其最佳子块决定。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1"), _hit(2, "乙", "p1"), _hit(3, "丙", "p2")]],
        )
        _FakeRepository.existing = {"p1", "p2"}

        with _patched():
            parents = await _retriever(client, _FakeReranker()).retrieve("等待期", 3, 1)

        assert _parent_ids(parents) == ["p1", "p2"]

"""RRF 融合纯函数的单元测试。

**不连任何外部服务**：`app.rag.fusion` 是纯函数模块，导入它不会建 Milvus 客户端
（`app/rag/__init__.py` 里的重依赖是懒加载的）。

pytest 可用： .venv/bin/python -m pytest tests/test_rag_fusion.py -v
pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_rag_fusion.py
"""

from app.rag.fusion import Chunk, rrf_fuse


def _chunk(chunk_id: str, payload=None) -> Chunk:
    return Chunk(id=chunk_id, payload=payload)


def _ids(chunks: list[Chunk]) -> list[str]:
    return [chunk.id for chunk in chunks]


class TestRrfFusion:
    """融合规则本身。"""

    def test_two_paths_beat_single_path_at_same_rank(self):
        """两路都命中 vs 只命中一路：名次相同时，多路的排前面。"""
        dense = [_chunk("A"), _chunk("B")]
        sparse = [_chunk("A"), _chunk("C")]

        fused = rrf_fuse([dense, sparse])

        # A 命中两路（1/61 + 1/61），B、C 各命中一路（1/61）
        assert _ids(fused) == ["A", "B", "C"]

    def test_scores_are_summed_across_paths(self):
        """跨路去重后分数是各路贡献之和。"""
        dense = [_chunk("A"), _chunk("B")]
        sparse = [_chunk("A")]

        fused = rrf_fuse([dense, sparse], k=60)

        assert len(fused) == 2
        assert abs(fused[0].score - (1 / 61 + 1 / 61)) < 1e-9
        assert abs(fused[1].score - (1 / 62)) < 1e-9

    def test_original_scores_do_not_affect_result(self):
        """原始分数量纲完全不同也不影响融合——只看名次。"""
        dense = [_chunk("A", {"score": 12.7}), _chunk("B", {"score": 0.83})]
        sparse = [_chunk("A", {"score": 0.01}), _chunk("C", {"score": 99.0})]

        fused = rrf_fuse([dense, sparse], k=60)

        assert _ids(fused) == ["A", "B", "C"]
        # A 的分数只由名次决定，与 payload 里那个 12.7 / 0.01 无关
        assert abs(fused[0].score - (1 / 61 + 1 / 61)) < 1e-9

    def test_k_is_configurable(self):
        """k 可配置：同样的输入，不同 k 给出不同分数。"""
        dense = [_chunk("A"), _chunk("B")]
        sparse = [_chunk("A")]

        small_k = rrf_fuse([dense, sparse], k=1)
        big_k = rrf_fuse([dense, sparse], k=100)

        # A 命中两路（第 1 名 + 第 1 名）
        assert abs(small_k[0].score - (1 / 2 + 1 / 2)) < 1e-9
        assert abs(big_k[0].score - (1 / 101 + 1 / 101)) < 1e-9

    def test_top_n_truncates(self):
        """top_n 生效，超出则截断。"""
        dense = [_chunk("A"), _chunk("B"), _chunk("C")]

        fused = rrf_fuse([dense], k=60, top_n=2)

        assert _ids(fused) == ["A", "B"]

    def test_top_n_none_keeps_everything(self):
        """top_n 为 None 表示不截断。"""
        dense = [_chunk("A"), _chunk("B"), _chunk("C")]

        fused = rrf_fuse([dense], k=60, top_n=None)

        assert _ids(fused) == ["A", "B", "C"]

    def test_empty_candidate_list(self):
        """单路为空 → 返回空列表，不报错。"""
        fused = rrf_fuse([[]], k=60)

        assert fused == []

    def test_all_lists_empty(self):
        """所有路都为空 → 返回空列表。"""
        fused = rrf_fuse([[], [], []], k=60)

        assert fused == []

    def test_no_lists_at_all(self):
        """连路都没有 → 返回空列表。"""
        fused = rrf_fuse([], k=60)

        assert fused == []

    def test_single_list_keeps_rank_order(self):
        """只有一路时退化为按名次倒序（RRF 对单路是恒等变换）。"""
        dense = [_chunk("A"), _chunk("B"), _chunk("C")]

        fused = rrf_fuse([dense], k=60)

        assert _ids(fused) == ["A", "B", "C"]
        assert abs(fused[0].score - 1 / 61) < 1e-9
        assert abs(fused[2].score - 1 / 63) < 1e-9

    def test_invalid_k_raises(self):
        """k 必须 >= 1，否则直接报错而不是悄悄算错。"""
        try:
            rrf_fuse([[_chunk("A")]], k=0)
        except ValueError:
            pass
        else:
            raise AssertionError("期望抛出 ValueError")


class TestRrfBoundarySemantics:
    """锁定两条容易被误当成不变量的边界语义（对应 spec 的两个 scenario）。"""

    def test_multi_path_advantage_is_not_unconditional(self):
        """「命中多路」不保证分数更高：k=1 时单路 top1 赢双路末位。

        构造：A 只在稀疏路命中且排第 1 → 1/(1+1) = 0.5；
              B 在两路都命中但都排第 4 → 2/(1+4) = 0.4 < 0.5。
        这条用例防止后来者把「命中多路 ⇒ 分数更高」当成不变量来依赖。
        """
        dense = [_chunk("X"), _chunk("Y"), _chunk("Z"), _chunk("B")]
        sparse = [_chunk("A"), _chunk("V"), _chunk("U"), _chunk("B")]

        fused = rrf_fuse([dense, sparse], k=1)

        scores = {chunk.id: chunk.score for chunk in fused}
        assert abs(scores["A"] - 0.5) < 1e-9
        assert abs(scores["B"] - 0.4) < 1e-9
        # A 只命中一路但名次更靠前 → 排在 B 前面
        assert _ids(fused).index("A") < _ids(fused).index("B")

    def test_ties_are_broken_by_first_seen_order(self):
        """平分时按首次出现顺序，保证结果可复现。

        构造真正的平局：A 在稠密路第 1、稀疏路第 2；B 在稠密路第 2、稀疏路第 1
        —— 两者的贡献之和完全相同，只有首次出现顺序能决定先后。
        """
        dense = [_chunk("A"), _chunk("B")]
        sparse = [_chunk("B"), _chunk("A")]

        fused = rrf_fuse([dense, sparse], k=60)

        assert _ids(fused) == ["A", "B"]
        assert abs(fused[0].score - fused[1].score) < 1e-9

    def test_fused_result_respects_candidate_cap(self):
        """融合结果受候选上限约束：截断后保留分数靠前的候选。"""
        dense = [_chunk("A"), _chunk("B"), _chunk("C")]
        sparse = [_chunk("A"), _chunk("D")]

        fused = rrf_fuse([dense, sparse], k=60, top_n=2)

        # A 命中两路排第一；其后 B 与 D 同为单路 1/62，B 先出现所以在 D 之前
        assert _ids(fused) == ["A", "B"]

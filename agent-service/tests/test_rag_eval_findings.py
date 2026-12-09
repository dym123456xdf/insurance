"""消融结论的**契约测试**（纯 assert、不连外部服务）。

**为什么要有这个测试**：`_grid_findings` 产出结构化结论、`_render_conclusions`
把它渲染成人读的文本。这两个函数靠**键名**通信——一旦一个改了键名而另一个没跟上，
`--all-configs` 就会在最后一步崩掉（而且崩在写报告之前，**连报告都丢了**）。

真踩过这个坑：把 Q1 的结论从「比 Recall@100」改成「同时比 top-5 段指标」后，
`_grid_findings` 的输出键从 `hybrid_rrf_recall_at_100` 变成了 `hybrid_rrf`，
而 `_render_conclusions` 还在读旧键 → `KeyError` → 整轮评测白跑。

所以这里锁住的是**两个函数之间的契约**，不只是单个函数的正确性。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evals.run_retrieval_eval import (  # noqa: E402
    _grid_findings,
    _render_conclusions,
    check_gate,
)


def _report(name, metrics, p50_ms, stratified=None):
    """造一份最小可用的配置报告。"""
    return {
        "config": {"name": name, "pool_size": 100},
        "metrics": metrics,
        "latency_ms": {"p50": p50_ms, "p95": p50_ms * 1.2},
        "events": {"rerank_degraded_count": 0, "rerank_degraded_rate": 0.0},
        "stratified": stratified or {},
        "cases": [],
    }


def _m(hit5, recall5, mrr5, ndcg10, recall100):
    return {
        "hit_rate@5": hit5,
        "recall@5": recall5,
        "mrr@5": mrr5,
        "ndcg@10": ndcg10,
        "recall@100": recall100,
    }


def _reports():
    """一份能区分出「融合伤害排序」与「重排有增益」的合成数据。"""
    return [
        _report("production", _m(0.98, 0.96, 0.90, 0.912, 0.99), 1580),
        _report("dense_only", _m(0.96, 0.94, 0.85, 0.87, 1.0), 37),
        _report("sparse_only", _m(0.79, 0.76, 0.65, 0.70, 0.91), 5),
        _report("hybrid_rrf", _m(0.94, 0.92, 0.81, 0.85, 1.0), 31),
        _report("dense_rerank", _m(0.98, 0.97, 0.905, 0.919, 1.0), 2494),
        _report("hybrid_rerank", _m(0.98, 0.97, 0.905, 0.920, 1.0), 2480),
    ]


class TestFindingsContract:

    def test_findings_and_render_agree(self):
        """`_render_conclusions(_grid_findings(reports))` 不得抛异常。

        这是那个 KeyError 崩溃的回归用例。
        """
        findings = _grid_findings(_reports())
        text = _render_conclusions(findings)
        assert isinstance(text, str)
        assert "结论：" in text

    def test_render_contains_every_conclusion_key(self):
        findings = _grid_findings(_reports())
        text = _render_conclusions(findings)
        # 四个结论块都要出现在渲染结果里
        assert "1." in text
        assert "2." in text
        assert "2b." in text
        assert "2c." in text
        assert "3." in text

    def test_render_handles_empty_findings(self):
        """没有结论时也不能崩（配置没跑全的情况）。"""
        assert "结论：" in _render_conclusions({})

    def test_render_handles_partial_findings(self):
        """只有部分结论时也不能崩。"""
        findings = _grid_findings(_reports())
        partial = {"q1_fusion_hurts_recall": findings["q1_fusion_hurts_recall"]}
        assert "1." in _render_conclusions(partial)


class TestQ1Fusion:

    def test_detects_ordering_harm_even_when_recall_saturates(self):
        """Recall@100 两边都打满时，仍要能发现 top-5 段被拖累。

        这是 design.md D11 原判据的缺陷：只比 Recall@100 会漏掉真实存在的伤害。
        """
        findings = _grid_findings(_reports())
        q1 = findings["q1_fusion_hurts_recall"]
        assert q1["recall_hurts"] is False      # Recall@100 饱和，看不出伤害
        assert q1["order_hurts"] is True        # 但 top-5 段全线变差
        assert q1["hurts"] is True
        assert "降权" in q1["conclusion"]

    def test_delta_is_reported(self):
        findings = _grid_findings(_reports())
        deltas = findings["q1_fusion_hurts_recall"]["delta_hybrid_minus_dense"]
        assert deltas["mrr@5"] < 0
        assert deltas["hit_rate@5"] < 0
        assert "delta_hybrid_minus_dense" in findings["q1_fusion_hurts_recall"]


class TestQ2Rerank:

    def test_rerank_gain_and_latency_reported(self):
        findings = _grid_findings(_reports())
        q2 = findings["q2_rerank_worth_it"]
        assert q2["ndcg_at_10_gain"] > 0
        assert q2["p50_latency_delta_ms"] > 0

    def test_fusion_over_rerank_is_zero_gain(self):
        """dense_rerank 与 hybrid_rerank 几乎无差 → 融合在重排之上没贡献。"""
        findings = _grid_findings(_reports())
        q2b = findings["q2b_fusion_over_rerank"]
        assert abs(q2b["ndcg_at_10_gain"]) < 0.01

    def test_pool_size_conclusion(self):
        """池子从 30 调到 100：质量几乎不变、延迟明显上升。"""
        findings = _grid_findings(_reports())
        q2c = findings["q2c_pool_size"]
        assert q2c["ndcg_at_10_gain"] < 0.01
        assert q2c["p50_latency_delta_ms"] > 0


class TestGate:

    def test_passes_when_above_threshold(self):
        gate = check_gate({"hit_rate@5": 0.99, "mrr@5": 0.91}, {"hit_rate@5": 0.95, "mrr@5": 0.88})
        assert gate["passed"] is True

    def test_fails_and_reports_gap_when_below(self):
        gate = check_gate({"hit_rate@5": 0.80, "mrr@5": 0.91}, {"hit_rate@5": 0.95, "mrr@5": 0.88})
        assert gate["passed"] is False
        failed = [c for c in gate["checks"] if not c["passed"]]
        assert len(failed) == 1
        assert failed[0]["metric"] == "hit_rate@5"
        assert abs(failed[0]["gap"] - 0.15) < 1e-9

    def test_zero_threshold_passes_zero_metric(self):
        """阈值 0 = 只记录不拦截：指标为 0 也不算不达标。"""
        gate = check_gate({"hit_rate@5": 0.0}, {"hit_rate@5": 0.0})
        assert gate["passed"] is True

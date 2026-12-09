"""检索评测运行器：跑 golden set → 算指标 → 出报告 → 用退出码表达达标与否。

**它测什么**：只测**检索质量**（召回了没有、排得对不对），不测答案质量。
答案是否 grounded、是否幻觉，是生成侧的事，本运行器不碰。

**怎么用**：

    .venv/bin/python -m evals.run_retrieval_eval                  # 跑默认配置（生产链路）
    .venv/bin/python -m evals.run_retrieval_eval --all-configs    # 跑消融网格（5 个配置）
    .venv/bin/python -m evals.run_retrieval_eval --skip-ingest    # collection 里已有数据时

**退出码**：所有门禁指标达到阈值 → 0；任一不达标 → 非 0，并打印
「指标名 / 实际值 / 阈值 / 差距」。CI 直接看退出码，不需要解析输出。

**对被测链路的态度**：评测以**只读**方式调用检索链路，不改生产代码、不加
「仅评测可见」的分支。消融网格需要切换召回路径与重排开关，做法是
**在运行期间临时改配置、跑完立刻还原**（见 `_config_override`），
而不是给生产代码加开关。生产检索器 `ParentChunkRetriever` 本身**一行没改**。

**降级统计**：用 `structlog.testing.capture_logs()` 捕获检索链路的结构化日志，
按事件名 `rag_rerank_degraded` 统计降级次数与原因分布——非侵入式，
不需要给生产代码加计数器（见 design.md D6）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from structlog.testing import capture_logs  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.logging import configure_logging, get_logger  # noqa: E402
from app.rag.eval.golden_set import (  # noqa: E402
    GoldenCase,
    load_fixture_index,
    load_golden_set,
    select_evaluable_cases,
)
from app.rag.eval.metrics import aggregate, evaluate_case  # noqa: E402
from app.rag.retriever import ParentChunkRetriever  # noqa: E402

logger = get_logger(__name__)

DEFAULT_GOLDEN_SET = APP_ROOT / "data" / "eval" / "golden_set.jsonl"
DEFAULT_FIXTURES_DIR = APP_ROOT / "data" / "eval" / "fixtures"
DEFAULT_REPORT_DIR = APP_ROOT / "data" / "eval" / "reports"

# 评测用的 k 集合：5（用户只看前几条）、10（常规）、100（召回天花板）
DEFAULT_KS = (5, 10, 100)

# 消融网格统一的候选池大小。
#
# 为什么是 100 而不是生产的 30：① Recall@100 必须真的有 100 条可召回，
# 池子只有 30 时 Recall@100 恒等于 Recall@30，这个指标就废了；
# ② 5 个配置必须用**同一个**池子，否则「重排增益」里混着「池子大小差异」，
# 比出来的数没意义。
ABLATION_POOL_SIZE = 100

EVENT_RERANK_DEGRADED = "rag_rerank_degraded"
EVENT_RETRIEVAL_DONE = "rag_retrieval_done"
# 查询改写的降级事件：改写超时/失败时记 warning。
# A/B（QUERY_REWRITE_ENABLED 开/关）必须能看到它——
# 否则「开关打开但 100% 降级」和「开关打开且真的改写了」在指标上长得一模一样。
EVENT_QUERY_REWRITE_DEGRADED = "rag_query_rewrite_degraded"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EvalConfig:
    """一个评测配置：走哪几路召回、是否融合、是否重排。

    「融合」在这里等价于「两路都跑」——RRF 融合单路时就是恒等变换，
    所以「不融合」= 只跑一路。
    """

    name: str
    dense: bool
    sparse: bool
    rerank: bool
    pool_size: int
    recall_top_k: int
    description: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "dense": self.dense,
            "sparse": self.sparse,
            "rerank": self.rerank,
            "pool_size": self.pool_size,
            "recall_top_k": self.recall_top_k,
            "description": self.description,
            # 候选池比 100 小时，Recall@100 实际被池子卡住（等于 Recall@pool_size），
            # 读报告的人必须知道这一点，否则会把「池子浅」误读成「召回差」
            "recall_at_100_capped": self.pool_size < 100,
        }


def _ablation_configs(pool_size: int, recall_top_k: int) -> dict[str, EvalConfig]:
    """消融网格的 5 个配置（design.md D11 的必测矩阵）。

    每个配置独立跑完整 golden set，产出一行指标。
    """
    return {
        "dense_only": EvalConfig(
            name="dense_only",
            dense=True,
            sparse=False,
            rerank=False,
            pool_size=pool_size,
            recall_top_k=recall_top_k,
            description="只跑稠密向量路，不融合、不重排（最强单路基线）",
        ),
        "sparse_only": EvalConfig(
            name="sparse_only",
            dense=False,
            sparse=True,
            rerank=False,
            pool_size=pool_size,
            recall_top_k=recall_top_k,
            description="只跑 BM25 稀疏路，不融合、不重排（专名/条款号基线）",
        ),
        "hybrid_rrf": EvalConfig(
            name="hybrid_rrf",
            dense=True,
            sparse=True,
            rerank=False,
            pool_size=pool_size,
            recall_top_k=recall_top_k,
            description="双路召回 + RRF 融合，不重排（检验融合是否伤害召回）",
        ),
        "dense_rerank": EvalConfig(
            name="dense_rerank",
            dense=True,
            sparse=False,
            rerank=True,
            pool_size=pool_size,
            recall_top_k=recall_top_k,
            description="稠密路 + cross-encoder 重排，不融合",
        ),
        "hybrid_rerank": EvalConfig(
            name="hybrid_rerank",
            dense=True,
            sparse=True,
            rerank=True,
            pool_size=pool_size,
            recall_top_k=recall_top_k,
            description="完整链路：双路召回 + RRF 融合 + 重排（生产形态）",
        ),
    }


# ---------------------------------------------------------------------------
# 被测检索器的配置化子类
# ---------------------------------------------------------------------------


class _ConfigurableRetriever(ParentChunkRetriever):
    """按配置裁剪召回路径的检索器（**只在评测脚本里用**）。

    生产检索器 `ParentChunkRetriever` **一行没改**——消融需要「只跑稠密路」
    「只跑稀疏路」这种组合，如果不给评测一点自由度，就得给生产代码加
    「仅评测可见的分支」，那正是 spec 明令禁止的。

    启用路径的行为与生产完全一致（直接调 `super()`），所以默认配置
    （dense + sparse + rerank）测出来的就是线上那条链路。
    """

    def __init__(self, vector_store, *, use_dense: bool, use_sparse: bool) -> None:
        super().__init__(vector_store)
        self._use_dense = use_dense
        self._use_sparse = use_sparse

    def _search_dense(self, query: str, product_id: int):
        if not self._use_dense:
            return []
        return super()._search_dense(query, product_id)

    def _search_sparse(self, query: str, product_id: int):
        if not self._use_sparse:
            return []
        return super()._search_sparse(query, product_id)


@contextmanager
def _config_override(config: EvalConfig):
    """临时改检索链路的运行配置，退出时**原样还原**。

    改的是 `settings.rag` 里的候选池大小与重排开关——不改任何代码、
    不加任何「评测模式」分支。跑完必须还原：评测前后的配置与运行状态
    必须与评测前一致（spec 的硬要求）。
    """
    rag = settings.rag
    original = {
        "rerank_enabled": rag.rerank_enabled,
        "recall_top_k": rag.recall_top_k,
        "rerank_top_n": rag.rerank_top_n,
    }
    rag.rerank_enabled = config.rerank
    rag.recall_top_k = config.recall_top_k
    rag.rerank_top_n = config.pool_size
    try:
        yield
    finally:
        rag.rerank_enabled = original["rerank_enabled"]
        rag.recall_top_k = original["recall_top_k"]
        rag.rerank_top_n = original["rerank_top_n"]


# ---------------------------------------------------------------------------
# 单条用例的执行
# ---------------------------------------------------------------------------


@dataclass
class CaseResult:
    """一条用例的评测结果。"""

    case: GoldenCase
    returned_paths: list[list[str]]
    latency_ms: float
    metrics: dict[str, float]
    first_hit_rank: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.case.id,
            "product_id": self.case.product_id,
            "query": self.case.query,
            "query_type": self.case.query_type,
            "source": self.case.source,
            "expected_section_paths": [
                list(path) for path in self.case.expected_section_paths
            ],
            "returned_section_paths": [list(path) for path in self.returned_paths],
            "hit": self.first_hit_rank is not None,
            "hit_at_5": self.metrics.get("hit_rate@5", 0.0) > 0,
            "first_hit_rank": self.first_hit_rank,
            "latency_ms": round(self.latency_ms, 1),
            "metrics": self.metrics,
        }


def _first_hit_rank(
    returned_paths: Sequence[Sequence[str]],
    expected_paths: Sequence[Sequence[str]],
) -> int | None:
    """第一条命中结果的排名（1 开始）；没有则 None。"""
    wanted = {tuple(path) for path in expected_paths}
    for rank, path in enumerate(returned_paths, start=1):
        if tuple(path) in wanted:
            return rank
    return None


async def _run_case(
    retriever: ParentChunkRetriever,
    case: GoldenCase,
    ks: Iterable[int],
    retrieve_k: int = 100,
) -> CaseResult:
    """跑一条用例：检索 → 算指标。"""
    started = time.perf_counter()
    parents = await retriever.retrieve(
        case.query, k=max(retrieve_k, max(ks)), product_id=case.product_id
    )
    latency_ms = (time.perf_counter() - started) * 1000

    returned_paths = [list(getattr(parent, "section_path", []) or []) for parent in parents]
    # 传**返回项本身**给指标函数（它按 `section_path` 属性读），
    # 不要传压平后的路径列表——那会让指标函数读不到路径，全盘算成未命中。
    metrics = evaluate_case(parents, case.expected_section_paths, ks=ks)

    return CaseResult(
        case=case,
        returned_paths=returned_paths,
        latency_ms=latency_ms,
        metrics=metrics,
        first_hit_rank=_first_hit_rank(returned_paths, case.expected_section_paths),
    )


# ---------------------------------------------------------------------------
# 统计
# ---------------------------------------------------------------------------


def _percentile(values: Sequence[float], q: float) -> float:
    """百分位（线性插值）。样本少时 `statistics.quantiles` 会报错，自己算更稳。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return float(ordered[lower] * (1 - weight) + ordered[upper] * weight)


def _summarize_events(events: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """把捕获到的检索链路日志汇总成报告字段。

    **降级次数的口径**：按事件名 `rag_rerank_degraded`（warning 级别）统计——
    这是 design.md D6 冻结的契约。降级率 = 降级次数 / 检索调用次数。
    **降级率不为 0 的配置不能用于横向比较**（排序质量已经不是那条链路的真实表现）。
    """

    degraded_events = [
        event
        for event in events
        if event.get("event") == EVENT_RERANK_DEGRADED
        and event.get("log_level") == "warning"
    ]
    reasons: dict[str, int] = {}
    for event in degraded_events:
        reason = str(event.get("reason") or "未知原因")
        reasons[reason] = reasons.get(reason, 0) + 1

    done_events = [event for event in events if event.get("event") == EVENT_RETRIEVAL_DONE]

    rewrite_degraded = [
        event for event in events if event.get("event") == EVENT_QUERY_REWRITE_DEGRADED
    ]
    rewrite_reasons: dict[str, int] = {}
    for event in rewrite_degraded:
        reason = str(event.get("reason") or "未知原因")
        rewrite_reasons[reason] = rewrite_reasons.get(reason, 0) + 1

    def _mean(key: str) -> float:
        values = [
            float(event[key])
            for event in done_events
            if isinstance(event.get(key), (int, float))
        ]
        return round(sum(values) / len(values), 2) if values else 0.0

    calls = len(done_events)
    degraded_rate = round(len(degraded_events) / calls, 4) if calls else 0.0

    return {
        "retrieval_calls": calls,
        "dense_hits_mean": _mean("dense_hits"),
        "sparse_hits_mean": _mean("sparse_hits"),
        "fused_candidates_mean": _mean("fused_candidates"),
        "rerank_input_mean": _mean("rerank_input"),
        "rerank_ms_mean": _mean("rerank_ms"),
        "parent_count_mean": _mean("parent_count"),
        "elapsed_ms_mean": _mean("elapsed_ms"),
        "rerank_degraded_count": len(degraded_events),
        "rerank_degraded_rate": degraded_rate,
        "rerank_degraded_reasons": reasons,
        # 查询改写侧：改写耗时、改写出的检索式条数、降级次数与原因。
        # 降级率的分母是**检索调用数**——一次检索最多降级一次。
        "rewrite_ms_mean": _mean("rewrite_ms"),
        "rewrite_queries_mean": _mean("rewrite_queries"),
        "query_rewrite_degraded_count": len(rewrite_degraded),
        "query_rewrite_degraded_rate": (
            round(len(rewrite_degraded) / calls, 4) if calls else 0.0
        ),
        "query_rewrite_degraded_reasons": rewrite_reasons,
    }


def _absolute_counts(results: Sequence[CaseResult], ks: Iterable[int]) -> dict[str, Any]:
    """指标的绝对数字（不只给比率）。

    小规模评测集（几十条）下比率波动大，绝对命中数更能说明问题。
    """
    absolute: dict[str, Any] = {}
    for k in ks:
        for name in ("hit_rate", "recall", "mrr", "ndcg"):
            key = f"{name}@{k}"
            values = [result.metrics.get(key, 0.0) for result in results]
            absolute[key] = {
                "sum": round(sum(values), 4),
                "total": len(values),
                "hits": sum(1 for value in values if value > 0),
            }
    return absolute


def _stratified(
    results: Sequence[CaseResult],
    ks: Iterable[int],
) -> dict[str, Any]:
    """按 query 类型分层统计。

    保险条款里「第 X 条」「某专名」类查询是 BM25 稀疏路的强项、
    cross-encoder 的弱项；用总体均值下结论会**高估重排的收益**。
    """
    buckets: dict[str, list[CaseResult]] = {}
    for result in results:
        buckets.setdefault(result.case.query_type, []).append(result)

    stratified: dict[str, Any] = {}
    for query_type, group in buckets.items():
        stratified[query_type] = {
            "count": len(group),
            "metrics": aggregate([result.metrics for result in group]),
        }
    return stratified


# ---------------------------------------------------------------------------
# 一次完整运行
# ---------------------------------------------------------------------------


async def run_config(
    config: EvalConfig,
    cases: Sequence[GoldenCase],
    ks: Iterable[int] = DEFAULT_KS,
    retrieve_k: int = 100,
) -> dict[str, Any]:
    """跑一个配置下的完整评测，返回报告片段。"""
    from app.rag import init_rag, vector_store

    init_rag()

    retriever = _ConfigurableRetriever(
        vector_store,
        use_dense=config.dense,
        use_sparse=config.sparse,
    )

    results: list[CaseResult] = []
    with _config_override(config):
        with capture_logs() as captured:
            for case in cases:
                result = await _run_case(retriever, case, ks, retrieve_k=retrieve_k)
                results.append(result)
            events = list(captured)

    metrics = aggregate([result.metrics for result in results])
    latencies = [result.latency_ms for result in results]

    return {
        "config": config.to_dict(),
        "metrics": {key: round(value, 4) for key, value in metrics.items()},
        "absolute": _absolute_counts(results, ks),
        "latency_ms": {
            "p50": round(_percentile(latencies, 0.5), 1),
            "p95": round(_percentile(latencies, 0.95), 1),
            "mean": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
            "min": round(min(latencies), 1) if latencies else 0.0,
            "max": round(max(latencies), 1) if latencies else 0.0,
            "definition": (
                "单次 ParentChunkRetriever.retrieve() 调用到返回的墙钟耗时；"
                "包含查询改写、查询向量 embedding、双路召回、RRF 融合与 cross-encoder 重排；"
                "不含评测前的准备时间（模型初始化、fixture 入库、评测集加载）"
            ),
        },
        "events": _summarize_events(events),
        "stratified": _stratified(results, ks),
        "cases": [result.to_dict() for result in results],
    }


# ---------------------------------------------------------------------------
# 门禁
# ---------------------------------------------------------------------------


def check_gate(
    metrics: dict[str, float],
    thresholds: dict[str, float],
) -> dict[str, Any]:
    """拿实测值跟阈值比。

    `thresholds` 的键是指标名（`hit_rate@5` / `mrr@5`），值是下限。
    实际值 >= 阈值即达标；差距 = 阈值 - 实际值（不达标时为正数）。
    """
    checks: list[dict[str, Any]] = []
    for metric_name, threshold in thresholds.items():
        actual = float(metrics.get(metric_name, 0.0))
        passed = actual >= threshold
        checks.append(
            {
                "metric": metric_name,
                "actual": round(actual, 4),
                "threshold": threshold,
                "gap": round(threshold - actual, 4),
                "passed": passed,
            }
        )
    return {
        "passed": all(check["passed"] for check in checks),
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# 人读输出
# ---------------------------------------------------------------------------


def _render_metrics_table(report: dict[str, Any], ks: Sequence[int]) -> str:
    lines = []
    lines.append(f"配置：{report['config']['name']} —— {report['config']['description']}")
    lines.append("")
    header = f"{'指标':<14}" + "".join(f"{'@' + str(k):>12}" for k in ks)
    lines.append(header)
    lines.append("-" * len(header))
    for name in ("hit_rate", "recall", "mrr", "ndcg"):
        row = f"{name:<14}"
        for k in ks:
            value = report["metrics"].get(f"{name}@{k}", 0.0)
            row += f"{value:>12.4f}"
        lines.append(row)
    return "\n".join(lines)


def _render_case_details(report: dict[str, Any]) -> str:
    lines = []
    lines.append("")
    lines.append("逐条明细：")
    for case in report["cases"]:
        if case["hit_at_5"]:
            status = "✅ 命中（前 5 条内）"
        elif case["hit"]:
            status = "🟡 命中，但排在第 5 条之后"
        else:
            status = "❌ 未命中"
        rank = (
            f"（第一条命中在第 {case['first_hit_rank']} 位）"
            if case["first_hit_rank"]
            else ""
        )
        lines.append("")
        lines.append(f"  [{case['id']}] {case['query']}  {status}{rank}")
        lines.append(f"      产品 {case['product_id']}｜类型 {case['query_type']}｜"
                     f"耗时 {case['latency_ms']}ms")
        for path in case["expected_section_paths"]:
            lines.append(f"      期望：{' > '.join(path)}")
        if not case["returned_section_paths"]:
            lines.append("      实际：（无返回）")
        for index, path in enumerate(case["returned_section_paths"][:5], start=1):
            lines.append(f"      实际 {index}：{' > '.join(path)}")
        if len(case["returned_section_paths"]) > 5:
            lines.append(f"      …（共 {len(case['returned_section_paths'])} 条）")
    return "\n".join(lines)


def _render_gate(gate: dict[str, Any], config_name: str = "production") -> str:
    lines = ["", f"门禁检查（配置：{config_name}）："]
    for check in gate["checks"]:
        status = "✅ 达标" if check["passed"] else "❌ 不达标"
        line = (
            f"  {status} {check['metric']}：实际 {check['actual']:.4f}"
            f"｜阈值 {check['threshold']:.4f}"
        )
        if not check["passed"]:
            line += f"｜差 {check['gap']:.4f}"
        lines.append(line)
    lines.append("")
    lines.append("结论：全部达标 ✅" if gate["passed"] else "结论：存在不达标项 ❌")
    if config_name != "production":
        # 单跑一个消融配置时，门禁是拿**消融配置**的指标去比**生产阈值**——
        # 退出码必然非 0（消融配置本来就比生产链路弱），这不是生产链路变坏了。
        # 不说清楚的话，下一个人看到红字会以为线上检索挂了。
        lines.append("")
        lines.append(
            f"⚠️ 注意：这次跑的是消融配置 `{config_name}`，不是生产链路。"
            "退出码非 0 反映的是「消融配置低于生产阈值」，**不代表生产检索变差**——"
            "生产链路的健康状况要看默认跑法（不带 --config）的结果。"
        )
    return "\n".join(lines)


def _render_grid(reports: list[dict[str, Any]]) -> str:
    """消融网格的对比表：5 个配置各一行。"""
    lines = []
    lines.append("")
    lines.append("消融网格（每个配置独立跑完整评测集）：")
    # 只列 5 个消融配置——production 那条用的是生产候选池，
    # 放进网格里比较会混淆「配置差异」与「候选池大小差异」
    reports = [r for r in reports if r["config"]["name"] in ABLATION_ORDER]
    header = (
        f"{'配置':<16}{'hit@5':>9}{'recall@5':>10}{'mrr@5':>9}"
        f"{'ndcg@10':>10}{'recall@100':>12}{'p50(ms)':>10}{'降级率':>9}"
    )
    lines.append(header)
    lines.append("-" * len(header))
    for report in reports:
        metrics = report["metrics"]
        events = report["events"]
        lines.append(
            f"{report['config']['name']:<16}"
            f"{metrics.get('hit_rate@5', 0):>9.4f}"
            f"{metrics.get('recall@5', 0):>10.4f}"
            f"{metrics.get('mrr@5', 0):>9.4f}"
            f"{metrics.get('ndcg@10', 0):>10.4f}"
            f"{metrics.get('recall@100', 0):>12.4f}"
            f"{report['latency_ms']['p50']:>10.1f}"
            f"{events.get('rerank_degraded_rate', 0):>9.2%}"
        )
    return "\n".join(lines)


def _grid_findings(reports: list[dict[str, Any]]) -> dict[str, Any]:
    """回答消融网格的三个必答问题，返回**结构化**结论（写进 JSON 报告）。"""
    by_name = {report["config"]["name"]: report for report in reports}
    findings: dict[str, Any] = {}

    # 问题 1：融合是否伤害召回？
    #
    # **不能只看 Recall@100**：候选池开到 100 时它经常两边都打满 1.0（饱和），
    # 于是「融合伤害了排序质量」这件事在 Recall@100 上**完全看不出来**。
    # 所以除了设计指定的 Recall@100，还要比 top-5 段的指标——
    # 融合挤掉的是**排在前面**的好文档，那正是 hit@5 / mrr@5 / ndcg@10 能看见的。
    dense = by_name.get("dense_only")
    hybrid = by_name.get("hybrid_rrf")
    if dense and hybrid:
        dense_metrics = dense["metrics"]
        hybrid_metrics = hybrid["metrics"]
        compared = ("hit_rate@5", "recall@5", "mrr@5", "ndcg@10", "recall@100")
        deltas = {
            name: round(
                float(hybrid_metrics.get(name, 0.0)) - float(dense_metrics.get(name, 0.0)),
                4,
            )
            for name in compared
        }
        recall_hurts = deltas["recall@100"] < 0
        # 排序层面是否被拖累：top-5 段的指标整体变差
        order_hurts = sum(1 for name in ("hit_rate@5", "recall@5", "mrr@5", "ndcg@10")
                          if deltas[name] < 0) >= 3
        hurts = recall_hurts or order_hurts
        if recall_hurts and order_hurts:
            conclusion = "融合在伤害召回与排序，建议调大 RECALL_TOP_K 或对弱路降权"
        elif order_hurts:
            # 只有排序被拖累时，**调大 RECALL_TOP_K 没用**——Recall@100 已经饱和，
            # 缺的不是召回深度而是「别让弱路挤掉强路的好文档」，那只能靠降权。
            conclusion = "融合在伤害排序质量，建议对弱路降权（调大 RECALL_TOP_K 无效：Recall@100 已饱和）"
        elif recall_hurts:
            conclusion = "融合在伤害召回，建议调大 RECALL_TOP_K 或对弱路降权"
        else:
            conclusion = "融合没有伤害召回与排序，保持现状"
        findings["q1_fusion_hurts_recall"] = {
            "question": "融合是否伤害召回？（比 hybrid_rrf 与 dense_only）",
            "dense_only": {name: round(float(dense_metrics.get(name, 0.0)), 4) for name in compared},
            "hybrid_rrf": {name: round(float(hybrid_metrics.get(name, 0.0)), 4) for name in compared},
            "delta_hybrid_minus_dense": deltas,
            "recall_hurts": recall_hurts,
            "order_hurts": order_hurts,
            "hurts": hurts,
            "conclusion": conclusion,
            "note": (
                "Recall@100 在候选池 100 下两边都打满，饱和后看不见伤害；"
                "伤害体现在 top-5 段的排序指标上"
                if recall_hurts is False and order_hurts
                else ""
            ),
        }

    # 问题 2：重排增益值不值延迟？
    base = by_name.get("hybrid_rrf")
    reranked = by_name.get("hybrid_rerank")
    dense_rerank = by_name.get("dense_rerank")
    production = by_name.get("production")
    if base and reranked:
        gain = reranked["metrics"].get("ndcg@10", 0.0) - base["metrics"].get("ndcg@10", 0.0)
        latency_delta = reranked["latency_ms"]["p50"] - base["latency_ms"]["p50"]
        not_worth = gain < 0.02 and latency_delta >= 2000
        findings["q2_rerank_worth_it"] = {
            "question": "重排增益值不值延迟？（比 hybrid_rerank 相对 hybrid_rrf 的 nDCG@10 增益与延迟增量）",
            "ndcg_at_10_gain": round(gain, 4),
            "p50_latency_delta_ms": round(latency_delta, 1),
            "worth_it": not not_worth,
            "conclusion": (
                "建议把 RERANK_ENABLED 调成 false（配置级调整，不改代码）"
                if not_worth
                else "重排的增益与延迟取舍见上表，保持当前配置"
            ),
        }

        # 附带两问：**融合在重排之上还有没有价值**、**候选池要不要调大**。
        # 这两个都是配置级的建议，不用改代码。
        if dense_rerank:
            fusion_gain = (
                reranked["metrics"].get("ndcg@10", 0.0)
                - dense_rerank["metrics"].get("ndcg@10", 0.0)
            )
            findings["q2b_fusion_over_rerank"] = {
                "question": "开着重排时，稀疏路 + RRF 融合还带来额外收益吗？",
                "hybrid_rerank_ndcg_at_10": round(reranked["metrics"].get("ndcg@10", 0.0), 4),
                "dense_rerank_ndcg_at_10": round(dense_rerank["metrics"].get("ndcg@10", 0.0), 4),
                "ndcg_at_10_gain": round(fusion_gain, 4),
                "p50_latency_delta_ms": round(
                    reranked["latency_ms"]["p50"] - dense_rerank["latency_ms"]["p50"], 1
                ),
                "conclusion": (
                    "开着重排时融合几乎不带来额外质量收益"
                    if abs(fusion_gain) < 0.01
                    else "开着重排时融合仍带来额外质量收益"
                ),
            }
        if production:
            pool_gain = (
                reranked["metrics"].get("ndcg@10", 0.0)
                - production["metrics"].get("ndcg@10", 0.0)
            )
            findings["q2c_pool_size"] = {
                "question": "候选池从生产的 30 开到 100 值得吗？",
                "production_pool_30_ndcg_at_10": round(
                    production["metrics"].get("ndcg@10", 0.0), 4
                ),
                "pool_100_ndcg_at_10": round(reranked["metrics"].get("ndcg@10", 0.0), 4),
                "ndcg_at_10_gain": round(pool_gain, 4),
                "p50_latency_delta_ms": round(
                    reranked["latency_ms"]["p50"] - production["latency_ms"]["p50"], 1
                ),
                "conclusion": (
                    "候选池调大几乎不涨质量却显著涨延迟，维持生产的 "
                    f"{production['config']['pool_size']} 即可"
                    if pool_gain < 0.01
                    else "候选池调大能带来质量收益"
                ),
            }

    # 问题 3：分层表现（不用总体均值下结论）
    findings["q3_stratified"] = {
        "question": "精确引用型 query 的分层表现（精确引用型 vs 语义改写型）",
        "by_config": {
            report["config"]["name"]: report.get("stratified") or {}
            for report in reports
        },
        "note": "分层看，不要用总体均值下结论",
    }
    return findings


def _render_conclusions(findings: dict[str, Any]) -> str:
    """把结构化结论渲染成人读的文本。"""
    lines = ["", "结论："]

    q1 = findings.get("q1_fusion_hurts_recall")
    if q1:
        deltas = q1.get("delta_hybrid_minus_dense", {})
        detail = "，".join(
            f"{name.replace('_rate', '').replace('@', '@')} {value:+.4f}"
            for name, value in deltas.items()
        )
        lines.append(f"  1. {q1['conclusion']}")
        lines.append(f"     hybrid_rrf − dense_only：{detail}")
        if q1.get("note"):
            lines.append(f"     ⚠️ {q1['note']}")

    q2 = findings.get("q2_rerank_worth_it")
    if q2:
        lines.append(
            f"  2. {q2['conclusion']}：nDCG@10 增益 {q2['ndcg_at_10_gain']:+.4f}，"
            f"p50 延迟变化 {q2['p50_latency_delta_ms']:+.0f}ms。"
        )

    q2b = findings.get("q2b_fusion_over_rerank")
    if q2b:
        lines.append(
            f"  2b. {q2b['conclusion']}：nDCG@10 增益 {q2b['ndcg_at_10_gain']:+.4f}"
            f"（{q2b['dense_rerank_ndcg_at_10']:.4f} → "
            f"{q2b['hybrid_rerank_ndcg_at_10']:.4f}）。"
        )

    q2c = findings.get("q2c_pool_size")
    if q2c:
        lines.append(
            f"  2c. {q2c['conclusion']}：nDCG@10 增益 {q2c['ndcg_at_10_gain']:+.4f}"
            f"，p50 延迟变化 {q2c['p50_latency_delta_ms']:+.0f}ms。"
        )

    q3 = findings.get("q3_stratified")
    if q3:
        lines.append("  3. 分层表现（精确引用型 vs 语义改写型）：")
        for name, stratified in q3["by_config"].items():
            if not stratified:
                continue
            parts = []
            for query_type, bucket in sorted(stratified.items()):
                parts.append(
                    f"{query_type}（n={bucket['count']}）"
                    f" hit@5={bucket['metrics'].get('hit_rate@5', 0):.4f}"
                    f" ndcg@10={bucket['metrics'].get('ndcg@10', 0):.4f}"
                )
            lines.append(f"     - {name}：{'；'.join(parts)}")
        lines.append(f"     （{q3['note']}）")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def _environment() -> dict[str, Any]:
    rag = settings.rag
    return {
        "embedding_model": rag.embedding_model,
        "embedding_dimensions": rag.embedding_dimensions,
        "rerank_model": rag.rerank_model,
        "rerank_enabled": rag.rerank_enabled,
        "rerank_base_url": rag.rerank_base_url,
        "query_rewrite_enabled": rag.query_rewrite_enabled,
        "rrf_k": rag.rrf_k,
        "recall_top_k": rag.recall_top_k,
        "rerank_top_n": rag.rerank_top_n,
        "thresholds": {
            "EVAL_MIN_HIT_RATE_AT_5": settings.rag.eval_min_hit_rate_at_5,
            "EVAL_MIN_MRR_AT_5": settings.rag.eval_min_mrr_at_5,
        },
    }


async def _load_cases(
    golden_set_path: Path,
    fixtures_dir: Path,
) -> tuple[list[GoldenCase], dict[str, Any]]:
    """加载评测集，返回「参与计算的用例」与「跳过情况」。"""
    from sqlalchemy import select

    from app.infra.database import AsyncSessionFactory
    from app.modules.product.models import Product

    async with AsyncSessionFactory() as session:
        result = await session.scalars(select(Product.id))
        valid_product_ids = {int(product_id) for product_id in result.all()}

    all_cases = load_golden_set(
        golden_set_path,
        valid_product_ids=valid_product_ids,
        fixtures_dir=fixtures_dir,
    )
    evaluable = select_evaluable_cases(all_cases)

    # 有用例但**没有 fixture** 的产品：它的条款从来没进过 collection，
    # 检索必然返回空 → 这些用例会**永远**算未命中，把指标无声地拉低。
    # 不报错（评测集本身合法），但必须说出来。
    fixture_index = load_fixture_index(fixtures_dir)
    missing_fixture_products = sorted(
        {
            case.product_id
            for case in evaluable
            if case.product_id not in fixture_index
        }
    )

    skipped = {
        "total_cases": len(all_cases),
        "evaluable_cases": len(evaluable),
        "skipped_unverified": sum(1 for case in all_cases if not case.verified),
        "skipped_needs_revalidation": sum(
            1 for case in all_cases if case.verified and case.needs_revalidation
        ),
        "products_without_fixture": missing_fixture_products,
    }
    skipped["skipped_cases"] = [
        {
            "id": case.id,
            "reason": case.revalidation_reason
            or ("未人工校验" if not case.verified else "需要重新校验"),
        }
        for case in all_cases
        if not case.is_evaluable
    ]
    return evaluable, skipped


async def _ingest(fixtures_dir: Path, product_ids: list[int] | None = None) -> None:
    """把 fixture 入库（复用 `evals/fixtures_to_collection.py` 的逻辑）。"""
    from evals.fixtures_to_collection import ingest_fixtures

    await ingest_fixtures(product_ids=product_ids, fixtures_dir=fixtures_dir)


async def _run(
    args: argparse.Namespace,
) -> tuple[dict[str, Any], int]:
    configure_logging("INFO")

    cases, skipped = await _load_cases(args.golden_set, args.fixtures_dir)
    print(f"评测集：{args.golden_set}")
    print(
        f"用例总数 {skipped['total_cases']} 条，参与计算 {skipped['evaluable_cases']} 条"
        f"（跳过：未校验 {skipped['skipped_unverified']} 条、"
        f"需重新校验 {skipped['skipped_needs_revalidation']} 条）"
    )
    for entry in skipped["skipped_cases"]:
        print(f"  - 跳过 {entry['id']}：{entry['reason']}")
    for product_id in skipped.get("products_without_fixture", []):
        print(
            f"  ⚠️ 产品 {product_id} 有用例但**没有 fixture**："
            f"它的条款没进过 collection，这些用例会永远算未命中"
        )
    if not cases:
        print("没有可参与计算的用例——评测无从谈起。先建评测集（data/eval/README.md）。")
        return {}, 2

    if not args.skip_ingest:
        print("正在把条款 fixture 入库……")
        await _ingest(args.fixtures_dir)

    ks = tuple(args.ks)

    # 生产配置：永远跑一次，门禁只看它。
    # 为什么单独跑：消融网格用**更大的候选池**（为了 Recall@100 可测），
    # 那个配置的延迟与排序都不是线上那条链路的，拿它当门禁等于门禁了一个
    # 不存在的配置。门禁必须对应**真正在跑的那条链路**。
    production_config = EvalConfig(
        name="production",
        dense=True,
        sparse=True,
        rerank=settings.rag.rerank_enabled,
        pool_size=settings.rag.rerank_top_n,
        recall_top_k=settings.rag.recall_top_k,
        description="当前生产链路（双路召回 + RRF 融合 + 按 RERANK_ENABLED 决定是否重排）",
    )

    if args.all_configs:
        # 消融网格：5 个配置用**同一个**池子（否则比出来的数混着池子大小差异），
        # 且池子开到 100 让 Recall@100 真的可测。
        configs = _ablation_configs(
            pool_size=args.grid_pool_size,
            recall_top_k=args.grid_recall_top_k,
        )
        selected = [production_config] + [configs[name] for name in ABLATION_ORDER]
    else:
        # 单配置跑：用**生产配置**的候选池大小与召回数，
        # 这样基线报告的延迟能和线上、和 add-hybrid-retrieval-rrf-rerank
        # design.md 里记录的本机基线直接对照。
        configs = _ablation_configs(
            pool_size=settings.rag.rerank_top_n,
            recall_top_k=settings.rag.recall_top_k,
        )
        selected = [production_config] if args.config is None else [configs[args.config]]

    reports: list[dict[str, Any]] = []
    for config in selected:
        print(f"\n正在跑配置 {config.name}（{config.description}）……")
        started = time.perf_counter()
        report = await run_config(config, cases, ks=ks, retrieve_k=args.retrieve_k)
        report["wall_seconds"] = round(time.perf_counter() - started, 1)
        reports.append(report)

    thresholds = {
        "hit_rate@5": settings.rag.eval_min_hit_rate_at_5,
        "mrr@5": settings.rag.eval_min_mrr_at_5,
    }

    payload: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "golden_set": {
            "path": str(args.golden_set),
            "products": sorted({case.product_id for case in cases}),
            "query_types": {
                query_type: sum(1 for case in cases if case.query_type == query_type)
                for query_type in sorted({case.query_type for case in cases})
            },
            **skipped,
        },
        "environment": _environment(),
        "reports": reports,
    }

    if args.all_configs:
        findings = _grid_findings(reports)
        # 渲染**必须**容错：渲染层崩了最多让报告少两段文字，
        # 不能连同跑了一整轮的原始数据一起丢。所以这里包一层 try/except，
        # 渲染失败就把错误记进报告，而不是把整个评测带崩。
        try:
            comparison_table = _render_grid(reports)
        except Exception as exc:  # noqa: BLE001 - 渲染失败不能丢数据
            comparison_table = f"（对比表渲染失败：{type(exc).__name__}: {exc}）"
        try:
            conclusions_text = _render_conclusions(findings)
        except Exception as exc:  # noqa: BLE001
            conclusions_text = f"（结论渲染失败：{type(exc).__name__}: {exc}）"
        payload["grid"] = {
            "pool_size": args.grid_pool_size,
            "recall_top_k": args.grid_recall_top_k,
            "findings": findings,
            "comparison_table": comparison_table,
            "conclusions_text": conclusions_text,
        }

    # 门禁只看**生产配置**那一条（网格里的配置池子更大，不是线上那条链路）
    primary = next(
        (r for r in reports if r["config"]["name"] == "production"),
        reports[0],
    )
    payload["gate"] = check_gate(primary["metrics"], thresholds)

    # ---- JSON 报告：**先落盘，再渲染人读输出** ----
    #
    # 顺序很重要：渲染层的任何一个 bug 都不该把跑了一整轮的评测数据弄丢。
    # 真踩过——结论渲染读了一个已改名的键 → KeyError → 崩在写报告之前，
    # 25 分钟的评测全白跑（报告也没了）。报告先落盘，崩了至少还剩数据。
    report_path = None
    if not args.no_report:
        args.report_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        report_path = args.report_dir / f"{timestamp}.json"
        report_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ---- 人读输出 ----
    print()
    print(_render_metrics_table(primary, ks))
    print(_render_case_details(primary))
    events = primary["events"]
    print()
    print(
        f"降级：重排降级 {events['rerank_degraded_count']} 次"
        f"（降级率 {events['rerank_degraded_rate']:.2%}）"
    )
    for reason, count in (events.get("rerank_degraded_reasons") or {}).items():
        print(f"  - {reason}：{count} 次")
    print(
        f"检索链路均值：dense_hits={events['dense_hits_mean']}，"
        f"sparse_hits={events['sparse_hits_mean']}，"
        f"fused_candidates={events['fused_candidates_mean']}，"
        f"rerank_input={events['rerank_input_mean']}，"
        f"rerank_ms={events['rerank_ms_mean']}，"
        f"parent_count={events['parent_count_mean']}"
    )
    if payload["environment"].get("query_rewrite_enabled"):
        print(
            f"查询改写：改写耗时均值 {events['rewrite_ms_mean']}ms，"
            f"平均改写出 {events['rewrite_queries_mean']} 条检索式，"
            f"改写降级 {events['query_rewrite_degraded_count']} 次"
            f"（降级率 {events['query_rewrite_degraded_rate']:.2%}）"
        )
        for reason, count in (events.get("query_rewrite_degraded_reasons") or {}).items():
            print(f"  - {reason}：{count} 次")

    if args.all_configs:
        # 直接打印报告里已经渲染好的文本（渲染失败时那两段是错误说明，不是崩）
        print(payload["grid"]["comparison_table"])
        print(payload["grid"]["conclusions_text"])

    print(_render_gate(payload["gate"], primary["config"]["name"]))

    if report_path is not None:
        print(f"\nJSON 报告：{report_path}")

    exit_code = 0 if payload["gate"]["passed"] else 1
    return payload, exit_code


ABLATION_ORDER = (
    "dense_only",
    "sparse_only",
    "hybrid_rrf",
    "dense_rerank",
    "hybrid_rerank",
)


def main(argv: list[str] | None = None) -> int:
    # stdout 默认是块缓冲的：重定向到文件时，中途的进度行要等缓冲刷满才出现，
    # 于是「正在跑配置 X」这类进度在跑完之前一个字都看不到（评测要跑 20 分钟）。
    # 改成行缓冲，每 print 一行就落地。
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    parser = argparse.ArgumentParser(description="跑 RAG 检索评测")
    parser.add_argument(
        "--golden-set", type=Path, default=DEFAULT_GOLDEN_SET, help="评测集路径"
    )
    parser.add_argument(
        "--fixtures-dir", type=Path, default=DEFAULT_FIXTURES_DIR, help="条款 fixture 目录"
    )
    parser.add_argument(
        "--config",
        choices=list(ABLATION_ORDER),
        default=None,
        help="要跑的配置；不传就跑当前生产链路（双路召回 + RRF 融合 + 按 RERANK_ENABLED 决定是否重排）",
    )
    parser.add_argument(
        "--all-configs",
        action="store_true",
        help="跑消融网格：5 个配置各跑一遍完整评测集",
    )
    parser.add_argument(
        "--ks",
        type=int,
        nargs="+",
        default=list(DEFAULT_KS),
        help="指标要算的 k 列表（默认 5 10 100）",
    )
    parser.add_argument(
        "--retrieve-k", type=int, default=100, help="每次检索返回多少条父块（默认 100）"
    )
    parser.add_argument(
        "--grid-pool-size",
        type=int,
        default=ABLATION_POOL_SIZE,
        help=f"消融网格的候选池大小（默认 {ABLATION_POOL_SIZE}）",
    )
    parser.add_argument(
        "--grid-recall-top-k",
        type=int,
        default=ABLATION_POOL_SIZE,
        help=f"消融网格的单路召回数（默认 {ABLATION_POOL_SIZE}）",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="跳过 fixture 入库（collection 里已有数据时用）",
    )
    parser.add_argument(
        "--report-dir", type=Path, default=DEFAULT_REPORT_DIR, help="JSON 报告输出目录"
    )
    parser.add_argument("--no-report", action="store_true", help="不写 JSON 报告")
    args = parser.parse_args(argv)

    _, exit_code = asyncio.run(_run(args))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

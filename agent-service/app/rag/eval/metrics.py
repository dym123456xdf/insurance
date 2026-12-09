"""检索质量指标——**纯函数**，不连任何外部服务。

指标口径（与 openspec 变更 `add-rag-retrieval-eval` 的 spec 一致）：

- **hit_rate@k**：前 k 条里至少命中一条期望路径 → 该问题记 1，否则记 0；整体是占比。
- **recall@k**：命中的**期望路径个数** / 期望路径总数。
- **MRR@k**：第一条命中结果的倒序排名（第一条记 1，第二条记 1/2，…）；无命中记 0。
- **nDCG@k**：折扣累积增益 / 理想排序下的折扣累积增益。

**命中判定**：`section_path` 数组**逐元素相等**才算命中。
不用模糊匹配、不用子串包含——模糊匹配会让指标虚高，门禁就失去意义了。

**为什么本模块不依赖 Milvus / httpx / structlog**：

`app/rag/__init__.py` 在**首次访问** `vector_store` / `embeddings` /
`rag_pipeline` / `retriever` 时会创建 Milvus 客户端并做 embedding 指纹校验
（维度相同 ≠ 向量兼容，混用旧向量是**静默失真**，只能在那里拦）。
评测模块一旦 import 到这些名字，「导入」就变成「连 Milvus」，
仓库「测试不连外部服务」的约定当场破掉——连不上 Milvus 会变成导入期崩溃，
而不是断言失败，问题定位也会跑偏。

所以本模块只依赖标准库，用鸭子类型读结果项的 `section_path`，
绝不 `from app.rag import ...`。

**纯度保证**：同样的输入多次调用返回完全相同的数值，过程中不发起任何外部请求。
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Sequence

__all__ = [
    "DEFAULT_KS",
    "hit_rate_at_k",
    "recall_at_k",
    "mrr_at_k",
    "ndcg_at_k",
    "evaluate_case",
    "aggregate",
]

# 报告里默认关心的三个 k：5（用户只看前几条）、10（常规）、100（召回天花板）
DEFAULT_KS: tuple[int, ...] = (5, 10, 100)


# ---------------------------------------------------------------------------
# 输入归一化
# ---------------------------------------------------------------------------


def _normalize_expected(expected: Any) -> list[tuple[str, ...]]:
    """把期望路径归一成「路径元组列表」。

    约定（见 tasks 1.1）：`expected` 是 `list[list[str]]`——外层表示
    「可接受的多个期望路径」，内层是一个路径的章节标题序列。

    为了不让调用方因为只写一条路径就把 `["第一章", "1.1"]`（扁平）传进来
    而得到错误的空结果，这里额外接受「扁平字符串列表」并视作**单条**路径。
    这不是模糊匹配——它只是把「一条路径的两种写法」归一。
    """
    if expected is None:
        return []
    if isinstance(expected, (str, bytes)):
        return [(str(expected),)]
    items = list(expected)
    if not items:
        return []
    if all(isinstance(item, str) for item in items):
        return [(item,) for item in items]
    return [tuple(str(part) for part in item) for item in items]


def _section_path_of(item: Any) -> tuple[str, ...]:
    """取返回项的章节路径。

    兼容三种形态：ORM 对象（`ParentChunk.section_path`）、字典
    （`{"section_path": [...]}`）、以及**路径本身**（`list[str]` /
    `tuple[str]`）——最后一种是「调用方已经把结果压成路径列表」的常见用法。

    读不到就当空路径——空路径不会命中任何期望路径，是确定性的「未命中」，
    不会抛异常。

    ⚠️ 这里曾经埋过一个**全盘失真**的坑：只认对象与字典时，调用方传路径列表
    会让**每一条**结果都被读成空路径 → 所有指标恒为 0 → 评测「看起来跑通了」
    但数字全是假的。所以三种形态必须都认。
    """
    if isinstance(item, dict):
        raw = item.get("section_path")
    elif isinstance(item, (list, tuple)):
        raw = item
    else:
        raw = getattr(item, "section_path", None)
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,)
    return tuple(str(part) for part in raw)


def _top_k(results: Sequence[Any], k: int) -> list[Any]:
    """取前 k 条。k <= 0 → 空；k 大于结果长度 → 全部。"""
    if k <= 0:
        return []
    return list(results[:k])


def _matched_expected_paths(
    results: Sequence[Any],
    expected_paths: Sequence[tuple[str, ...]],
    k: int,
) -> list[tuple[str, ...]]:
    """返回「在前 k 条里被命中的期望路径」，每条期望路径最多出现一次。

    「只计一次」的口径：同一条期望路径在结果里出现多次（不同子块指向同一父块
    是常态）只算一次命中。
    """
    if not expected_paths:
        return []
    wanted = set(expected_paths)
    matched: list[tuple[str, ...]] = []
    for item in _top_k(results, k):
        path = _section_path_of(item)
        if path in wanted and path not in matched:
            matched.append(path)
    return matched


# ---------------------------------------------------------------------------
# 四个指标
# ---------------------------------------------------------------------------


def hit_rate_at_k(results: Sequence[Any], expected: Any, k: int) -> float:
    """命中判定：前 k 条里有没有至少一条命中期望路径。

    单个问题记 1.0（命中）或 0.0（未命中）；整体 hit_rate 是这些值的平均，
    等价于「命中问题数 / 总问题数」。
    """
    expected_paths = _normalize_expected(expected)
    if not expected_paths:
        return 0.0
    return 1.0 if _matched_expected_paths(results, expected_paths, k) else 0.0


def recall_at_k(results: Sequence[Any], expected: Any, k: int) -> float:
    """召回比例：命中的期望路径个数 / 期望路径总数。

    例：期望 2 条路径、命中 1 条 → 0.5。
    """
    expected_paths = _normalize_expected(expected)
    if not expected_paths:
        return 0.0
    matched = _matched_expected_paths(results, expected_paths, k)
    return len(matched) / len(expected_paths)


def mrr_at_k(results: Sequence[Any], expected: Any, k: int) -> float:
    """倒序排名的倒数：第一条命中结果排第 1 位记 1，第 2 位记 1/2，以此类推。

    无命中记 0，且**不排除在平均值之外**（0 是有效观测值，不是缺失值）。
    """
    expected_paths = _normalize_expected(expected)
    if not expected_paths:
        return 0.0
    wanted = set(expected_paths)
    for rank, item in enumerate(_top_k(results, k), start=1):
        if _section_path_of(item) in wanted:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(results: Sequence[Any], expected: Any, k: int) -> float:
    """归一化折扣累积增益。

    相关性是二值的：命中的结果贡献 1，未命中贡献 0。
    折扣用 `1 / log2(排名 + 1)`（排名从 1 开始），理想排序的增益是
    「期望路径数与 k 的较小值」条命中的折扣和。
    """
    expected_paths = _normalize_expected(expected)
    if not expected_paths:
        return 0.0

    wanted = set(expected_paths)
    dcg = 0.0
    counted: set[tuple[str, ...]] = set()
    for rank, item in enumerate(_top_k(results, k), start=1):
        path = _section_path_of(item)
        if path in wanted and path not in counted:
            counted.add(path)
            dcg += 1.0 / math.log2(rank + 1)

    ideal_hits = min(len(expected_paths), max(k, 0))
    if ideal_hits <= 0:
        return 0.0
    idcg = sum(1.0 / math.log2(rank + 1) for rank in range(1, ideal_hits + 1))
    if idcg <= 0:
        return 0.0
    return dcg / idcg


# ---------------------------------------------------------------------------
# 组合与聚合
# ---------------------------------------------------------------------------


def evaluate_case(
    results: Sequence[Any],
    expected: Any,
    ks: Iterable[int] = DEFAULT_KS,
) -> dict[str, float]:
    """算一条用例在各个 k 上的全部指标。

    Returns:
        `{"hit_rate@5": 1.0, "recall@5": 0.5, "mrr@5": 1.0, "ndcg@5": 0.63, ...}`
    """
    metrics: dict[str, float] = {}
    for k in ks:
        metrics[f"hit_rate@{k}"] = hit_rate_at_k(results, expected, k)
        metrics[f"recall@{k}"] = recall_at_k(results, expected, k)
        metrics[f"mrr@{k}"] = mrr_at_k(results, expected, k)
        metrics[f"ndcg@{k}"] = ndcg_at_k(results, expected, k)
    return metrics


def aggregate(case_metrics: Sequence[dict[str, float]]) -> dict[str, float]:
    """把逐条用例的指标聚合成整体指标（同名指标求平均）。

    空输入返回空字典（评测集为空时不该抛异常）。
    """
    if not case_metrics:
        return {}
    keys = list(case_metrics[0].keys())
    totals = {key: 0.0 for key in keys}
    for metrics in case_metrics:
        for key in keys:
            totals[key] += metrics.get(key, 0.0)
    count = len(case_metrics)
    return {key: value / count for key, value in totals.items()}

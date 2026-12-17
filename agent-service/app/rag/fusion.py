"""RRF（Reciprocal Rank Fusion）排名融合。

**纯函数**：不连 Milvus、不连模型、不连网络，因此可以直接单测。

**唯一的例外是追踪观测点**：`rrf_fuse` 上挂了 `@observe`（融合是检索链路上
的一环，链路视图里必须能看到它）。追踪关闭时装饰器是**真正的空操作**——
不进 SDK、不开观测点、不发请求，函数的返回值与调用形态一个字都不变。

公式：`score(d) = Σ 1 / (k + rank_i(d))`，`rank` 从 1 开始。

**只看名次不看分数**：BM25 分数无上界、余弦分数在 [-1,1]，量纲不一致且会随语料
漂移，直接加权相加会被某一路支配。RRF 只用名次，天然免疫这个问题。

**定位（见 design.md 的 D8）**：RRF 只负责「合并多路候选 + 去重 + 剪枝」，
**不承诺**融合后的顺序比单路更好——顺序质量由 cross-encoder 重排负责。
把 RRF 当成"质量提升手段"是没有依据的：消融实验里出现过融合后的 Recall@100
反而**低于**最强单路的情况（RRF 对各路等权重，弱路会挤掉强路的好文档，
而重排只能重排池内文档，捞不回被挤掉的）。

**边界语义**：「命中多路」并不保证分数更高——`k` 被配成小值时，单路的第 1 名
（`1/(k+1)`）可以高于双路的末位（`2/(k+rank)`）。这条语义在
`tests/test_rag_fusion.py` 里有专门的回归用例锁定。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from app.infra.langfuse import observe
from app.observability.rag import rrf_input, rrf_output

# 业界惯例（Elasticsearch / 主流 RAG 框架默认值）
DEFAULT_RRF_K = 60


@dataclass
class Chunk:
    """一路召回里的一个候选。

    - `id`：跨路去重的稳定标识（用 Milvus 主键，不要用文本内容——文本可能重复）
    - `payload`：原文与元数据，融合过程原样透传
    - `score`：RRF 融合分数，由 `rrf_fuse` 回填
    """

    id: str
    payload: Any = None
    score: float | None = None


@observe(
    name="rag:rrf_fusion",
    input_extractor=rrf_input,
    output_extractor=rrf_output,
)
def rrf_fuse(
    candidate_lists: Sequence[Sequence[Chunk]],
    k: int = DEFAULT_RRF_K,
    top_n: int | None = None,
) -> list[Chunk]:
    """把多路召回结果按 RRF 合并成一条有序候选列表。

    Args:
        candidate_lists: 每一路的有序候选列表（**顺序即名次**，第 1 个元素名次为 1）
        k: 平滑常数，越大各路越"平权"，越小越放大头部的名次差异
        top_n: 最多返回多少个候选；`None` 表示不截断

    Returns:
        按 RRF 分数降序排列的候选列表。分数相同时按**首次出现顺序**稳定排序，
        保证同样的输入永远得到同样的输出（可复现，便于评测比对）。
    """
    if k < 1:
        raise ValueError(f"RRF 的 k 必须 >= 1，收到 {k}")

    # 按 id 归并：分数累加、payload 取首次出现的那份
    scores: dict[str, float] = {}
    first_seen: dict[str, int] = {}
    chunks: dict[str, Chunk] = {}

    for candidates in candidate_lists:
        for rank, chunk in enumerate(candidates, start=1):
            chunk_id = chunk.id
            if chunk_id not in chunks:
                chunks[chunk_id] = chunk
                first_seen[chunk_id] = len(first_seen)
                scores[chunk_id] = 0.0
            scores[chunk_id] += 1.0 / (k + rank)

    ordered = sorted(
        chunks.values(),
        key=lambda chunk: (-scores[chunk.id], first_seen[chunk.id]),
    )

    fused = [
        Chunk(id=chunk.id, payload=chunk.payload, score=scores[chunk.id])
        for chunk in ordered
    ]

    if top_n is not None:
        fused = fused[: max(0, top_n)]

    return fused

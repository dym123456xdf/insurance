"""基准评测集（golden set）的数据契约：加载与校验。

**为什么评测集要有硬契约**：评测集一旦不可信，所有指标都不可信——而指标不可信时
最容易被做的错误动作是「改检索代码直到指标变好」。所以加载器宁可**报错**，
也不静默跳过坏数据。

本模块同样是纯函数层：只读文件、只做校验与 sha256 比对，
不连 Milvus / 数据库 / 模型服务。

**用例字段**（见 design.md D1）：

| 字段 | 说明 |
| --- | --- |
| `id` | 稳定唯一标识，如 `med-006-01` |
| `product_id` | 引用 `products` 表的 id |
| `query` | 用户视角的自然语言问题（口语化，不是条款原句） |
| `expected_section_paths` | 期望命中的章节路径数组，`list[list[str]]`（外层 = 多个可接受路径） |
| `source` | `llm-generated` / `human-written` |
| `verified` | 是否已人工校验；`false` 的条目不计入指标 |

**文件格式**：JSONL，一行一条用例。以 `#` 开头的行与空行被当作注释跳过
（方便在文件顶部写表头说明）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterable, Sequence

__all__ = [
    "GoldenCase",
    "GoldenSetError",
    "load_golden_set",
    "select_evaluable_cases",
    "compute_sha256",
    "load_fixture_index",
    "DEFAULT_FIXTURE_INDEX_NAME",
]

DEFAULT_FIXTURE_INDEX_NAME = "index.json"

# 必填字段：缺任何一个都要报错，不允许静默跳过
_REQUIRED_FIELDS = ("id", "product_id", "query", "expected_section_paths")


class GoldenSetError(Exception):
    """评测集不合法。

    错误信息里必须包含「哪一条用例」与「缺哪个字段」，
    否则使用者只能靠猜——这是评测集唯一的人工接口，报错信息就是 UI。
    """


@dataclass(frozen=True)
class GoldenCase:
    """一条评测用例。"""

    id: str
    product_id: int
    query: str
    expected_section_paths: list[list[str]]
    source: str = "human-written"
    verified: bool = True
    # 条款 fixture 指纹失配 → 该用例的标注不再可信，需要重新校验
    needs_revalidation: bool = False
    revalidation_reason: str | None = None
    # query 类型分层统计用（精确引用型 / 语义改写型）；缺省按语义改写型处理
    query_type: str = "semantic"
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_evaluable(self) -> bool:
        """这条用例能不能计入指标。

        两个否定条件：**未人工校验**（LLM 生成的候选没校验过）、
        **条款 fixture 变了**（标注是相对旧条款写的）。
        """
        return self.verified and not self.needs_revalidation

    def to_dict(self) -> dict[str, Any]:
        """写回 JSONL 用的字典（字段顺序固定，便于 git diff 逐行审阅）。"""
        data: dict[str, Any] = {
            "id": self.id,
            "product_id": self.product_id,
            "query": self.query,
            "expected_section_paths": [list(path) for path in self.expected_section_paths],
            "source": self.source,
            "verified": self.verified,
            "query_type": self.query_type,
        }
        if self.needs_revalidation:
            data["needs_revalidation"] = True
        if self.revalidation_reason:
            data["revalidation_reason"] = self.revalidation_reason
        data.update(self.extra)
        return data


def compute_sha256(path: Path | str) -> str:
    """算文件的 sha256（十六进制小写）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def load_fixture_index(fixtures_dir: Path | str) -> dict[int, dict[str, Any]]:
    """读 `fixtures/index.json`，返回 `{product_id: {sha256, file, ...}}`。

    文件不存在时返回空字典——「还没登记任何 fixture」是合法状态
    （评测集骨架刚建好时就是空的）。
    """
    index_path = Path(fixtures_dir) / DEFAULT_FIXTURE_INDEX_NAME
    if not index_path.exists():
        return {}

    try:
        raw = json.loads(index_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GoldenSetError(f"fixture 索引文件解析失败：{index_path}：{exc}") from exc

    entries = raw.get("fixtures", raw) if isinstance(raw, dict) else {}
    if not isinstance(entries, dict):
        raise GoldenSetError(f"fixture 索引文件格式错误：{index_path}")

    indexed: dict[int, dict[str, Any]] = {}
    for key, entry in entries.items():
        if not isinstance(entry, dict):
            raise GoldenSetError(f"fixture 索引条目格式错误：{index_path} 的 {key}")
        product_id = int(entry.get("product_id", key))
        indexed[product_id] = entry
    return indexed


def _validate_paths(case_id: str, paths: Any) -> list[list[str]]:
    """校验 `expected_section_paths`。"""
    if not isinstance(paths, list) or not paths:
        raise GoldenSetError(
            f"用例 {case_id} 的 expected_section_paths 必须是非空列表，实际是 {paths!r}"
        )
    normalized: list[list[str]] = []
    for index, path in enumerate(paths):
        if not isinstance(path, list) or not path:
            raise GoldenSetError(
                f"用例 {case_id} 的 expected_section_paths[{index}] 必须是非空字符串列表，"
                f"实际是 {path!r}"
            )
        if not all(isinstance(part, str) and part.strip() for part in path):
            raise GoldenSetError(
                f"用例 {case_id} 的 expected_section_paths[{index}] 含空串或非字符串元素：{path!r}"
            )
        normalized.append(list(path))
    return normalized


def _parse_case(raw: dict[str, Any], line_no: int) -> GoldenCase:
    """把一行 JSON 变成 `GoldenCase`，顺带做必填字段校验。"""
    case_id = raw.get("id")
    label = f"第 {line_no} 行" + (f"（id={case_id!r}）" if case_id else "")

    missing = [field_name for field_name in _REQUIRED_FIELDS if not raw.get(field_name)]
    if missing:
        raise GoldenSetError(f"{label} 缺少必填字段：{', '.join(missing)}")

    paths = _validate_paths(str(case_id), raw["expected_section_paths"])

    known = {
        "id",
        "product_id",
        "query",
        "expected_section_paths",
        "source",
        "verified",
        "query_type",
        "needs_revalidation",
        "revalidation_reason",
    }
    extra = {key: value for key, value in raw.items() if key not in known}

    return GoldenCase(
        id=str(case_id),
        product_id=int(raw["product_id"]),
        query=str(raw["query"]),
        expected_section_paths=paths,
        source=str(raw.get("source") or "human-written"),
        verified=bool(raw.get("verified", True)),
        query_type=str(raw.get("query_type") or "semantic"),
        extra=extra,
    )


def _check_fixture_fingerprints(
    cases: Sequence[GoldenCase],
    fixtures_dir: Path,
) -> list[GoldenCase]:
    """比对 fixture 的实际 sha256 与索引登记值。

    不一致 → 该产品的用例标记 `needs_revalidation`（不计入指标）。

    为什么用 sha256 而不是 git 版本号：条款 fixture 是数据文件，可能被重写；
    sha256 明确回答「这份条款文本相对标注时有没有变过」。git 版本号答不了
    （改了再改回来版本号变了，内容其实一样——那种情况 sha256 反而正确）。
    """
    index = load_fixture_index(fixtures_dir)
    if not index:
        return list(cases)

    actual: dict[int, str | None] = {}
    for product_id, entry in index.items():
        file_name = entry.get("file") or f"{product_id}.md"
        fixture_path = fixtures_dir / file_name
        expected_sha = entry.get("sha256")
        if not fixture_path.exists():
            actual[product_id] = None
            continue
        actual[product_id] = compute_sha256(fixture_path)

    marked: list[GoldenCase] = []
    for case in cases:
        entry = index.get(case.product_id)
        if entry is None:
            marked.append(case)
            continue
        expected_sha = entry.get("sha256")
        actual_sha = actual.get(case.product_id)
        if actual_sha is None:
            marked.append(
                replace(
                    case,
                    needs_revalidation=True,
                    revalidation_reason="fixture 文件缺失",
                )
            )
            continue
        if expected_sha and actual_sha != expected_sha:
            marked.append(
                replace(
                    case,
                    needs_revalidation=True,
                    revalidation_reason=(
                        f"fixture 指纹失配：登记 {expected_sha[:12]}…，实际 {actual_sha[:12]}…"
                    ),
                )
            )
            continue
        marked.append(case)
    return marked


def load_golden_set(
    path: Path | str,
    valid_product_ids: Iterable[int] | None = None,
    fixtures_dir: Path | str | None = None,
) -> list[GoldenCase]:
    """加载并校验评测集。

    Args:
        path: JSONL 文件路径
        valid_product_ids: 合法 `product_id` 集合。给了就校验——引用不存在的产品
            直接报错并指出该 id，不跳过该条继续评测。
        fixtures_dir: 条款 fixture 目录（含 `index.json`）。给了就做指纹比对，
            失配的产品用例被标记 `needs_revalidation`。

    Returns:
        全部用例（含未校验的）。**是否计入指标由调用方用 `select_evaluable_cases`
        决定**——加载器不替调用方做过滤决定，但也不会把未校验的用例藏起来。

    Raises:
        GoldenSetError: 文件不存在、JSON 非法、字段缺失、`id` 重复、
            `product_id` 不合法。
    """
    golden_path = Path(path)
    if not golden_path.exists():
        raise GoldenSetError(f"评测集文件不存在：{golden_path}")

    valid_ids = set(valid_product_ids) if valid_product_ids is not None else None

    cases: list[GoldenCase] = []
    seen_ids: dict[str, int] = {}

    for line_no, line in enumerate(
        golden_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            raw = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise GoldenSetError(f"评测集第 {line_no} 行不是合法 JSON：{exc}") from exc
        if not isinstance(raw, dict):
            raise GoldenSetError(f"评测集第 {line_no} 行不是 JSON 对象：{stripped!r}")

        case = _parse_case(raw, line_no)

        if case.id in seen_ids:
            raise GoldenSetError(
                f"评测集 id 重复：{case.id!r}（第 {seen_ids[case.id]} 行与第 {line_no} 行）"
            )
        seen_ids[case.id] = line_no

        if valid_ids is not None and case.product_id not in valid_ids:
            raise GoldenSetError(
                f"用例 {case.id} 引用了不存在的产品 product_id={case.product_id}，"
                f"合法值：{sorted(valid_ids)}"
            )

        cases.append(case)

    if fixtures_dir is not None:
        cases = _check_fixture_fingerprints(cases, Path(fixtures_dir))

    return cases


def select_evaluable_cases(cases: Iterable[GoldenCase]) -> list[GoldenCase]:
    """挑出参与指标计算的用例。

    剔除两类：**未人工校验**的（LLM 候选没校验过）与 **needs_revalidation** 的
    （条款 fixture 变了，标注相对旧条款写的）。

    这两类 MUST NOT 与已校验条目混在一起算平均——混在一起算出来的数字
    既不能当基线也不能当门禁。
    """
    return [case for case in cases if case.is_evaluable]

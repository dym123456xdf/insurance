"""评测集数据契约的单元测试（纯 assert、不连外部服务）。"""

import json
import tempfile
from pathlib import Path

from app.rag.eval.exceptions import GoldenSetException
from app.rag.eval.golden_set import (
    compute_sha256,
    load_golden_set,
    select_evaluable_cases,
)


def _write_jsonl(directory: Path, rows: list[dict], name: str = "golden_set.jsonl") -> Path:
    path = directory / name
    lines = []
    for row in rows:
        lines.append(json.dumps(row, ensure_ascii=False))
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return path


def _valid_row(case_id: str = "med-001-01", product_id: int = 1) -> dict:
    return {
        "id": case_id,
        "product_id": product_id,
        "query": "住院能报吗",
        "expected_section_paths": [["第六章 保险责任", "6.1 住院医疗"]],
        "source": "human-written",
        "verified": True,
    }


class TestLoadValid:

    def test_load_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [_valid_row()])
            cases = load_golden_set(path)
        assert len(cases) == 1
        assert cases[0].id == "med-001-01"
        assert cases[0].product_id == 1
        assert cases[0].query == "住院能报吗"
        assert cases[0].expected_section_paths == [["第六章 保险责任", "6.1 住院医疗"]]
        assert cases[0].source == "human-written"
        assert cases[0].verified is True

    def test_multiple_acceptable_paths_kept(self):
        row = _valid_row()
        row["expected_section_paths"] = [["A"], ["B", "B1"]]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            cases = load_golden_set(path)
        assert cases[0].expected_section_paths == [["A"], ["B", "B1"]]

    def test_empty_file_returns_empty_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden_set.jsonl"
            path.write_text("", encoding="utf-8")
            assert load_golden_set(path) == []

    def test_comment_and_blank_lines_are_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden_set.jsonl"
            path.write_text(
                "# 表头说明：一条用例一行\n\n" + json.dumps(_valid_row(), ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            cases = load_golden_set(path)
        assert len(cases) == 1

    def test_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                load_golden_set(Path(tmp) / "nope.jsonl")
            except GoldenSetException as exc:
                assert "不存在" in str(exc)
            else:
                raise AssertionError("文件不存在时应当报错")

    def test_invalid_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden_set.jsonl"
            path.write_text("{不是 json}\n", encoding="utf-8")
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "JSON" in str(exc)
            else:
                raise AssertionError("非法 JSON 应当报错")


class TestFieldValidation:

    def test_missing_id_raises(self):
        row = _valid_row()
        del row["id"]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "id" in str(exc)
            else:
                raise AssertionError("缺 id 应当报错")

    def test_missing_product_id_raises(self):
        row = _valid_row()
        del row["product_id"]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "product_id" in str(exc)
            else:
                raise AssertionError("缺 product_id 应当报错")

    def test_missing_query_raises(self):
        row = _valid_row()
        del row["query"]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "query" in str(exc)
            else:
                raise AssertionError("缺 query 应当报错")

    def test_empty_expected_section_paths_raises(self):
        row = _valid_row()
        row["expected_section_paths"] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "expected_section_paths" in str(exc)
            else:
                raise AssertionError("空期望路径应当报错")

    def test_expected_path_must_be_non_empty_list(self):
        row = _valid_row()
        row["expected_section_paths"] = [[]]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "expected_section_paths" in str(exc)
            else:
                raise AssertionError("空路径应当报错")

    def test_duplicate_id_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [_valid_row("dup-01"), _valid_row("dup-01")])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "dup-01" in str(exc)
            else:
                raise AssertionError("重复 id 应当报错")

    def test_error_message_names_the_case(self):
        row = _valid_row("med-007-03")
        del row["query"]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [row])
            try:
                load_golden_set(path)
            except GoldenSetException as exc:
                assert "med-007-03" in str(exc)
            else:
                raise AssertionError("缺字段应当报错")


class TestProductIdValidation:

    def test_unknown_product_id_raises_and_names_the_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [_valid_row("bad-01", product_id=99)])
            try:
                load_golden_set(path, valid_product_ids={1, 2, 3})
            except GoldenSetException as exc:
                assert "99" in str(exc)
            else:
                raise AssertionError("非法 product_id 应当报错")

    def test_known_product_id_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [_valid_row("ok-01", product_id=3)])
            cases = load_golden_set(path, valid_product_ids={1, 2, 3})
        assert len(cases) == 1

    def test_no_validation_when_set_is_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), [_valid_row("ok-01", product_id=99)])
            assert len(load_golden_set(path)) == 1


class TestUnverifiedCases:

    def test_unverified_cases_are_loaded_but_excluded(self):
        rows = [
            _valid_row("ok-01"),
            {**_valid_row("llm-01"), "verified": False, "source": "llm-generated"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), rows)
            cases = load_golden_set(path)
        # 加载器不藏起来——未校验的条目照样能看到
        assert len(cases) == 2
        unverified = [case for case in cases if not case.verified]
        assert len(unverified) == 1
        assert unverified[0].id == "llm-01"
        # 但它不参与指标
        evaluable = select_evaluable_cases(cases)
        assert [case.id for case in evaluable] == ["ok-01"]

    def test_select_evaluable_keeps_verified_only(self):
        rows = [
            _valid_row("ok-01"),
            {**_valid_row("llm-01"), "verified": False},
            {**_valid_row("llm-02"), "verified": False},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_jsonl(Path(tmp), rows)
            cases = load_golden_set(path)
        assert len(select_evaluable_cases(cases)) == 1


class TestFixtureFingerprint:

    def _make_fixtures(self, root: Path, content: str, sha256: str) -> Path:
        fixtures_dir = root / "fixtures"
        fixtures_dir.mkdir(parents=True, exist_ok=True)
        (fixtures_dir / "1.md").write_text(content, encoding="utf-8")
        (fixtures_dir / "index.json").write_text(
            json.dumps(
                {
                    "fixtures": {
                        "1": {
                            "product_id": 1,
                            "file": "1.md",
                            "sha256": sha256,
                        }
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return fixtures_dir

    def test_matching_fingerprint_is_not_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = "# 第一章\n正文\n"
            sha = compute_sha256(_write_temp(root, content))
            fixtures_dir = self._make_fixtures(root, content, sha)
            path = _write_jsonl(root, [_valid_row()])
            cases = load_golden_set(path, fixtures_dir=fixtures_dir)
        assert cases[0].needs_revalidation is False
        assert cases[0].is_evaluable is True

    def test_changed_fixture_marks_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = "# 第一章\n正文\n"
            sha = compute_sha256(_write_temp(root, original))
            fixtures_dir = self._make_fixtures(root, original, sha)
            # 改一个字符 → 指纹失配
            (fixtures_dir / "1.md").write_text("# 第一章\n正文。\n", encoding="utf-8")
            path = _write_jsonl(root, [_valid_row()])
            cases = load_golden_set(path, fixtures_dir=fixtures_dir)
        assert cases[0].needs_revalidation is True
        assert "指纹失配" in (cases[0].revalidation_reason or "")
        assert cases[0].is_evaluable is False
        assert select_evaluable_cases(cases) == []

    def test_missing_fixture_file_marks_case(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixtures_dir = self._make_fixtures(root, "# 第一章\n", "0" * 64)
            (fixtures_dir / "1.md").unlink()
            path = _write_jsonl(root, [_valid_row()])
            cases = load_golden_set(path, fixtures_dir=fixtures_dir)
        assert cases[0].needs_revalidation is True
        assert cases[0].is_evaluable is False


def _write_temp(root: Path, content: str) -> Path:
    path = root / "tmp_content.md"
    path.write_text(content, encoding="utf-8")
    return path

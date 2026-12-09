"""指标纯函数的单元测试（纯 assert、不连外部服务）。

按仓库约定写成 pytest 风格（`TestXxx` 类 + `test_xxx` 方法），
`.venv/bin/python -m tests.run_tests_stdlib test_rag_eval_metrics` 可直接跑。
"""

import math
from types import SimpleNamespace

from app.rag.eval.metrics import (
    aggregate,
    evaluate_case,
    hit_rate_at_k,
    mrr_at_k,
    ndcg_at_k,
    recall_at_k,
)


def _result(section_path):
    """造一个「返回项」。ORM 对象形态。"""
    return SimpleNamespace(section_path=list(section_path))


class TestHitRate:

    def test_hit_when_expected_path_present(self):
        results = [_result(["第一章", "1.1"]), _result(["第二章"])]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 1.0

    def test_miss_when_no_expected_path(self):
        results = [_result(["第二章"]), _result(["第三章"])]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 0.0

    def test_k_truncation_excludes_results_beyond_k(self):
        # 期望路径出现在第 5 位
        results = [
            _result(["A"]),
            _result(["B"]),
            _result(["C"]),
            _result(["D"]),
            _result(["第一章", "1.1"]),
        ]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 3) == 0.0
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 1.0

    def test_accepts_multiple_acceptable_paths(self):
        results = [_result(["备选路径"])]
        assert hit_rate_at_k(results, [["主路径"], ["备选路径"]], 5) == 1.0


class TestRecall:

    def test_partial_hit_gives_fraction(self):
        results = [_result(["第一章", "1.1"])]
        # 期望 2 条、命中 1 条 → 0.5
        assert recall_at_k(results, [["第一章", "1.1"], ["第二章", "2.1"]], 5) == 0.5

    def test_full_hit_gives_one(self):
        results = [_result(["第一章", "1.1"]), _result(["第二章", "2.1"])]
        assert recall_at_k(results, [["第一章", "1.1"], ["第二章", "2.1"]], 5) == 1.0

    def test_duplicate_result_counts_once(self):
        results = [_result(["第一章", "1.1"]), _result(["第一章", "1.1"])]
        # 同一期望路径出现多次只计一次 → 1/2
        assert recall_at_k(results, [["第一章", "1.1"], ["第二章", "2.1"]], 5) == 0.5

    def test_k_truncation(self):
        results = [_result(["A"]), _result(["第一章", "1.1"])]
        assert recall_at_k(results, [["第一章", "1.1"], ["第二章", "2.1"]], 1) == 0.0
        assert recall_at_k(results, [["第一章", "1.1"], ["第二章", "2.1"]], 2) == 0.5


class TestMrr:

    def test_first_hit_at_rank_one(self):
        results = [_result(["第一章", "1.1"]), _result(["B"])]
        assert mrr_at_k(results, [["第一章", "1.1"]], 5) == 1.0

    def test_first_hit_at_rank_two(self):
        results = [_result(["B"]), _result(["第一章", "1.1"])]
        assert mrr_at_k(results, [["第一章", "1.1"]], 5) == 0.5

    def test_first_hit_at_rank_three(self):
        results = [_result(["B"]), _result(["C"]), _result(["第一章", "1.1"])]
        assert mrr_at_k(results, [["第一章", "1.1"]], 5) == 1.0 / 3.0

    def test_no_hit_is_zero(self):
        results = [_result(["B"]), _result(["C"])]
        assert mrr_at_k(results, [["第一章", "1.1"]], 5) == 0.0

    def test_no_hit_is_zero_but_not_excluded(self):
        # 无命中记 0，而不是缺失值——聚合时它必须参与平均
        case_metrics = [
            evaluate_case([_result(["第一章", "1.1"])], [["第一章", "1.1"]], ks=[5]),
            evaluate_case([_result(["B"])], [["第一章", "1.1"]], ks=[5]),
        ]
        assert aggregate(case_metrics)["mrr@5"] == 0.5

    def test_k_truncation(self):
        results = [_result(["B"]), _result(["C"]), _result(["第一章", "1.1"])]
        assert mrr_at_k(results, [["第一章", "1.1"]], 2) == 0.0
        assert mrr_at_k(results, [["第一章", "1.1"]], 3) == 1.0 / 3.0


class TestNdcg:

    def test_perfect_order_is_one(self):
        results = [_result(["A"]), _result(["B"])]
        assert math.isclose(ndcg_at_k(results, [["A"], ["B"]], 2), 1.0)

    def test_swapped_order_discounts_second(self):
        results = [_result(["B"]), _result(["A"])]
        # DCG = 1/log2(2) + 1/log2(3)，IDCG 同值 → 1.0
        assert math.isclose(ndcg_at_k(results, [["A"], ["B"]], 2), 1.0)

    def test_partial_match_discounts(self):
        results = [_result(["C"]), _result(["A"])]
        dcg = 1.0 / math.log2(3)
        idcg = 1.0 / math.log2(2) + 1.0 / math.log2(3)
        assert math.isclose(ndcg_at_k(results, [["A"], ["B"]], 2), dcg / idcg)

    def test_no_hit_is_zero(self):
        results = [_result(["C"]), _result(["D"])]
        assert ndcg_at_k(results, [["A"], ["B"]], 2) == 0.0

    def test_duplicate_result_counts_once(self):
        results = [_result(["A"]), _result(["A"]), _result(["B"])]
        # A 只算第一处（rank1），B 在 rank3
        dcg = 1.0 / math.log2(2) + 1.0 / math.log2(4)
        idcg = 1.0 / math.log2(2) + 1.0 / math.log2(3)
        assert math.isclose(ndcg_at_k(results, [["A"], ["B"]], 3), dcg / idcg)


class TestStrictPathEquality:

    def test_prefix_is_not_a_hit(self):
        results = [_result(["第一章"])]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 0.0

    def test_superset_is_not_a_hit(self):
        results = [_result(["第一章", "1.1", "1.1.1"])]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 0.0

    def test_extra_element_is_not_a_hit(self):
        results = [_result(["第一章", "1.1", "备注"])]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 0.0

    def test_order_matters(self):
        results = [_result(["1.1", "第一章"])]
        assert hit_rate_at_k(results, [["第一章", "1.1"]], 5) == 0.0


class TestBoundaries:

    def test_empty_results(self):
        assert hit_rate_at_k([], [["A"]], 5) == 0.0
        assert recall_at_k([], [["A"]], 5) == 0.0
        assert mrr_at_k([], [["A"]], 5) == 0.0
        assert ndcg_at_k([], [["A"]], 5) == 0.0

    def test_empty_expected(self):
        results = [_result(["A"])]
        assert hit_rate_at_k(results, [], 5) == 0.0
        assert recall_at_k(results, [], 5) == 0.0
        assert mrr_at_k(results, [], 5) == 0.0
        assert ndcg_at_k(results, [], 5) == 0.0

    def test_k_larger_than_results_length(self):
        results = [_result(["A"])]
        assert hit_rate_at_k(results, [["A"]], 100) == 1.0
        assert mrr_at_k(results, [["A"]], 100) == 1.0

    def test_k_zero_or_negative(self):
        results = [_result(["A"])]
        assert hit_rate_at_k(results, [["A"]], 0) == 0.0
        assert hit_rate_at_k(results, [["A"]], -1) == 0.0
        assert recall_at_k(results, [["A"]], 0) == 0.0
        assert mrr_at_k(results, [["A"]], 0) == 0.0
        assert ndcg_at_k(results, [["A"]], 0) == 0.0

    def test_dict_shaped_results_are_supported(self):
        results = [{"section_path": ["A"]}, {"section_path": ["B"]}]
        assert hit_rate_at_k(results, [["A"]], 5) == 1.0

    def test_plain_path_lists_are_supported(self):
        """结果项**直接就是路径**（list[str]）时也要能读出来。

        回归用例：曾经只认对象与字典，调用方传路径列表 → 每条结果被读成空路径
        → 所有指标恒为 0 → 评测「跑通了」但数字全是假的。
        """
        results = [["A", "A1"], ["B"]]
        assert hit_rate_at_k(results, [["A", "A1"]], 5) == 1.0
        assert recall_at_k(results, [["A", "A1"], ["B"]], 5) == 1.0
        assert mrr_at_k(results, [["A", "A1"]], 5) == 1.0
        assert math.isclose(ndcg_at_k(results, [["A", "A1"]], 5), 1.0)
        # 顺序不同也不能算命中
        assert hit_rate_at_k(results, [["A1", "A"]], 5) == 0.0

    def test_result_without_section_path_is_not_a_hit(self):
        results = [SimpleNamespace(content="正文")]
        assert hit_rate_at_k(results, [[""]], 5) == 0.0
        assert hit_rate_at_k(results, [["A"]], 5) == 0.0


class TestDeterminism:

    def test_repeated_calls_return_same_numbers(self):
        results = [_result(["A"]), _result(["B"]), _result(["C"])]
        expected = [["A"], ["C"]]
        first = evaluate_case(results, expected, ks=[1, 5, 10])
        for _ in range(5):
            assert evaluate_case(results, expected, ks=[1, 5, 10]) == first

    def test_aggregate_of_empty_is_empty(self):
        assert aggregate([]) == {}

    def test_evaluate_case_covers_all_four_metrics(self):
        metrics = evaluate_case([_result(["A"])], [["A"]], ks=[5])
        assert set(metrics) == {"hit_rate@5", "recall@5", "mrr@5", "ndcg@5"}
        assert metrics["hit_rate@5"] == 1.0
        assert metrics["recall@5"] == 1.0
        assert metrics["mrr@5"] == 1.0
        assert math.isclose(metrics["ndcg@5"], 1.0)

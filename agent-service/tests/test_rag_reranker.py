"""本地 cross-encoder 重排客户端的单元测试。

**不发真请求**：用 `httpx.MockTransport` 把网络层整个换掉，只验证
请求体、响应解析与失败路径。契约参照 llama-server 的 `/v1/rerank`
（Jina 兼容格式）。

pytest 可用： .venv/bin/python -m pytest tests/test_rag_reranker.py -v
pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_rag_reranker.py
"""

import json

import httpx

from app.rag.exceptions import RerankUnavailableException
from app.rag.reranker import LlamaCppReranker


def _reranker(handler, **kwargs) -> LlamaCppReranker:
    """构造一个走 MockTransport 的重排客户端。"""
    return LlamaCppReranker(
        base_url="http://rerank.test",
        model="bge-reranker-v2-m3",
        timeout=1.0,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


class TestRerankRequest:
    """请求体格式。"""

    async def test_request_body_matches_llama_server_contract(self):
        """请求体是 {model, query, documents, top_n}，URL 是 /v1/rerank。"""
        captured: dict = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["method"] = request.method
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={"results": [{"index": 0, "relevance_score": 1.0}]},
            )

        reranker = _reranker(handler)
        result = await reranker.rerank("等待期", ["条款甲", "条款乙"], 2)

        assert captured["method"] == "POST"
        assert captured["url"] == "http://rerank.test/v1/rerank"
        assert captured["body"] == {
            "model": "bge-reranker-v2-m3",
            "query": "等待期",
            "documents": ["条款甲", "条款乙"],
            "top_n": 2,
        }
        assert result == [(0, 1.0)]

    async def test_empty_documents_short_circuits(self):
        """没有候选时直接返回，不发请求。"""
        called = False

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal called
            called = True
            return httpx.Response(200, json={"results": []})

        reranker = _reranker(handler)
        result = await reranker.rerank("等待期", [], 0)

        assert result == []
        assert called is False


class TestRerankResponseParsing:
    """响应解析。"""

    async def test_parses_relevance_score(self):
        """正常解析 results[].index 与 relevance_score。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 1, "relevance_score": 3.52},
                        {"index": 0, "relevance_score": -6.10},
                    ]
                },
            )

        reranker = _reranker(handler)
        result = await reranker.rerank("等待期", ["甲", "乙"], 2)

        # 按分数降序返回（服务端本来就降序，这里再排一次防止实现变化）
        assert result == [(1, 3.52), (0, -6.10)]

    async def test_accepts_score_field_alias(self):
        """兼容 `score` 字段名。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"results": [{"index": 0, "score": 2.5}]},
            )

        reranker = _reranker(handler)
        result = await reranker.rerank("等待期", ["甲"], 1)

        assert result == [(0, 2.5)]

    async def test_top_n_truncates_result(self):
        """返回条数不超过 top_n。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"index": 0, "relevance_score": 3.0},
                        {"index": 1, "relevance_score": 2.0},
                        {"index": 2, "relevance_score": 1.0},
                    ]
                },
            )

        reranker = _reranker(handler)
        result = await reranker.rerank("等待期", ["甲", "乙", "丙"], 2)

        assert result == [(0, 3.0), (1, 2.0)]


class TestRerankUnavailable:
    """失败路径统一抛 RerankUnavailableException（上层据此降级）。"""

    async def test_connection_error_raises(self):
        """连接失败。"""
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("connection refused")

        reranker = _reranker(handler)
        try:
            await reranker.rerank("等待期", ["甲"], 1)
        except RerankUnavailableException as exc:
            assert "连接失败" in str(exc)
        else:
            raise AssertionError("期望抛出 RerankUnavailableException")

    async def test_timeout_raises(self):
        """超时。"""
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("too slow")

        reranker = _reranker(handler)
        try:
            await reranker.rerank("等待期", ["甲"], 1)
        except RerankUnavailableException as exc:
            assert "超时" in str(exc)
        else:
            raise AssertionError("期望抛出 RerankUnavailableException")

    async def test_non_2xx_raises(self):
        """非 2xx（例如模型还在加载时返回 503）。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="Loading model")

        reranker = _reranker(handler)
        try:
            await reranker.rerank("等待期", ["甲"], 1)
        except RerankUnavailableException as exc:
            assert "503" in str(exc)
        else:
            raise AssertionError("期望抛出 RerankUnavailableException")

    async def test_invalid_json_raises(self):
        """响应体不是合法 JSON。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=b"not json at all")

        reranker = _reranker(handler)
        try:
            await reranker.rerank("等待期", ["甲"], 1)
        except RerankUnavailableException as exc:
            assert "无法解析" in str(exc)
        else:
            raise AssertionError("期望抛出 RerankUnavailableException")

    async def test_missing_results_key_raises(self):
        """响应体缺 `results` 字段。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"model": "bge-reranker-v2-m3"})

        reranker = _reranker(handler)
        try:
            await reranker.rerank("等待期", ["甲"], 1)
        except RerankUnavailableException:
            pass
        else:
            raise AssertionError("期望抛出 RerankUnavailableException")

    async def test_missing_score_field_raises(self):
        """结果项既没有 relevance_score 也没有 score。"""
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"results": [{"index": 0}]})

        reranker = _reranker(handler)
        try:
            await reranker.rerank("等待期", ["甲"], 1)
        except RerankUnavailableException:
            pass
        else:
            raise AssertionError("期望抛出 RerankUnavailableException")

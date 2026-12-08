"""本地 cross-encoder 重排客户端。

通过 HTTP 调用本机 `llama-server` 的 `/v1/rerank`（Jina 兼容格式）。
**条款正文与用户查询不出本机**——这是 `rag-embedding` 里既有的本地化约束。

请求：

```json
{"model": "bge-reranker-v2-m3", "query": "...", "documents": ["...", "..."], "top_n": 30}
```

响应：

```json
{"results": [{"index": 0, "relevance_score": 3.52}, ...]}
```

**降级语义（design.md D5）**：连接失败 / 超时 / 非 2xx / 响应无法解析，统一抛
`RerankUnavailableError`，由上层降级为 RRF 序返回。精排是"锦上添花"，
不是"生死攸关"——`llama-server` 可能没启动、可能在加载模型、可能端口被占，
让这些情况导致整个工具调用失败是把一个可选优化变成了硬依赖。
"""

from __future__ import annotations

from typing import Protocol, Sequence

import httpx

from app.core.logging import get_logger

logger = get_logger(__name__)

DEFAULT_RERANK_MODEL = "bge-reranker-v2-m3"
DEFAULT_RERANK_BASE_URL = "http://127.0.0.1:8081"
# 本机实测：30 条候选 ≈ 2.09s（CPU，无 Metal 加速），20 条 ≈ 1.38s。
# 超时必须留够余量——配成 2.0s 会让默认配置 100% 触发降级，重排形同虚设。
DEFAULT_RERANK_TIMEOUT = 10.0


class RerankUnavailableError(Exception):
    """重排服务不可用。

    触发条件：连接失败 / 超时 / 非 2xx / 响应体无法解析。
    异常信息里带具体原因，方便日志归因。
    """


class Reranker(Protocol):
    """重排能力的接口约定。

    架构上重排是可插拔的：将来要接别的模型或云端 API，只需再加一个实现，
    调用方（`ParentChunkRetriever`）不用改。
    """

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> list[tuple[int, float]]:
        """对候选文档打分排序。

        Returns:
            `[(候选下标, 相关性分数), ...]`，按分数降序。
        """
        ...


class LlamaCppReranker:
    """调用本机 `llama-server` 的 `/v1/rerank` 端点。"""

    def __init__(
        self,
        base_url: str = DEFAULT_RERANK_BASE_URL,
        model: str = DEFAULT_RERANK_MODEL,
        timeout: float = DEFAULT_RERANK_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._timeout = timeout
        # transport 只在测试里注入（httpx.MockTransport），生产环境为 None
        self._transport = transport

    @property
    def model(self) -> str:
        return self._model

    async def rerank(
        self,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> list[tuple[int, float]]:
        if not documents:
            return []

        payload = {
            "model": self._model,
            "query": query,
            "documents": list(documents),
            "top_n": top_n,
        }
        url = f"{self._base_url}/v1/rerank"

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout,
                transport=self._transport,
            ) as client:
                response = await client.post(url, json=payload)
        except httpx.TimeoutException as exc:
            raise RerankUnavailableError(
                f"重排请求超时（{self._timeout}s）：{exc}"
            ) from exc
        except httpx.HTTPError as exc:
            raise RerankUnavailableError(
                f"重排服务连接失败（{url}）：{exc}"
            ) from exc

        if response.status_code != 200:
            raise RerankUnavailableError(
                f"重排服务返回 HTTP {response.status_code}：{response.text[:200]}"
            )

        try:
            body = response.json()
            results = body["results"]
            scored = [
                (int(item["index"]), float(self._extract_score(item)))
                for item in results
            ]
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            raise RerankUnavailableError(
                f"重排响应无法解析：{exc}"
            ) from exc

        # 按分数降序（服务端本来就返回降序，这里再排一次防止实现变化）
        scored.sort(key=lambda pair: -pair[1])
        return scored[:top_n]

    @staticmethod
    def _extract_score(item: dict) -> float:
        """取相关性分数，兼容 `relevance_score` 与 `score` 两种字段名。"""
        if "relevance_score" in item:
            return item["relevance_score"]
        if "score" in item:
            return item["score"]
        raise KeyError("relevance_score")

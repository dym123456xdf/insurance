"""依赖故障的归类与对外表达：同一故障在不同入口必须表现一致。

核心断言（对应规格 `error-handling`）：
- 依赖类故障在**产生失败的位置**被识别为系统异常，不依赖上层兜底临时识别；
- 接口路径与 Agent 工具路径对同一个数据库故障给出同一个错误码 `SYSTEM_ERROR`；
- 代码缺陷（MUST NOT）与 RAG 的有意降级信号 MUST NOT 被算成依赖故障。

不连真的数据库：把会话工厂换成"一执行就抛数据库异常"的假实现。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_dependency_failure.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_dependency_failure.py
"""

import asyncio

import httpx
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient as Client
from pymilvus.exceptions import MilvusException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools import query_candidate_products
from app.common.exception_handlers import register_exception_handlers
from app.core.exceptions import SystemException
from app.infra import database
from app.infra.exceptions import INFRASTRUCTURE_EXCEPTIONS
from app.rag.reranker import RerankUnavailableException


class BrokenSession:
    """一执行就抛数据库异常的假会话。"""

    async def execute(self, *args, **kwargs):
        raise SQLAlchemyError("connection refused")

    async def scalars(self, *args, **kwargs):
        raise SQLAlchemyError("connection refused")

    async def commit(self):
        raise SQLAlchemyError("connection refused")

    async def rollback(self):
        return None

    async def close(self):
        return None


class BrokenSessionFactory:
    """假的会话工厂：每次开会话都拿到一个"坏的"会话。"""

    def __call__(self):
        return self

    async def __aenter__(self):
        return BrokenSession()

    async def __aexit__(self, *exc_info):
        return False


def build_client() -> Client:
    """一个挂了数据库依赖的最小应用。"""
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/products")
    async def products(session: AsyncSession = Depends(database.get_session)):
        await session.execute("SELECT 1")
        return {"ok": True}

    # raise_server_exceptions=False：让兜底 handler 的 500 响应原样返回
    return Client(app, raise_server_exceptions=False)


def call_with_broken_database(func):
    """在"数据库不可用"的前提下执行 func，最后恢复会话工厂。"""
    original = database.AsyncSessionFactory
    database.AsyncSessionFactory = BrokenSessionFactory()
    try:
        return func()
    finally:
        database.AsyncSessionFactory = original


def capture_system_exception(func) -> SystemException:
    """跑一次协程，断言它抛出 SystemException 并把异常返回。"""
    try:
        asyncio.run(func())
    except SystemException as e:
        return e
    raise AssertionError("期望抛出 SystemException，但没有")


class TestInfrastructureErrorList:
    """依赖故障清单的内容。"""

    def test_database_errors_are_covered(self):
        assert SQLAlchemyError in INFRASTRUCTURE_EXCEPTIONS

    def test_milvus_errors_are_covered(self):
        """向量库故障也是依赖故障。"""
        assert MilvusException in INFRASTRUCTURE_EXCEPTIONS

    def test_third_party_http_errors_are_covered(self):
        """第三方 HTTP 服务故障也是依赖故障（超时是它的子类）。"""
        assert httpx.HTTPError in INFRASTRUCTURE_EXCEPTIONS
        assert issubclass(httpx.TimeoutException, httpx.HTTPError)

    def test_generic_exception_is_excluded(self):
        """刻意不含 Exception 本身：代码缺陷不是依赖故障。"""
        assert Exception not in INFRASTRUCTURE_EXCEPTIONS

    def test_rerank_degradation_signal_is_excluded(self):
        """刻意不含 RerankUnavailableException：它是 RAG 的有意降级信号，不是故障。"""
        assert RerankUnavailableException not in INFRASTRUCTURE_EXCEPTIONS

    def test_no_entry_is_the_bare_exception_base(self):
        """清单里不允许出现笼统的通用异常基类。"""
        for entry in INFRASTRUCTURE_EXCEPTIONS:
            assert entry is not Exception
            assert entry is not BaseException


class TestRestPathDependencyFailure:
    """接口路径：依赖故障 → 503 + SYSTEM_ERROR。"""

    def test_database_failure_returns_503_system_error(self):
        response = call_with_broken_database(lambda: build_client().get("/products"))

        assert response.status_code == 503
        body = response.json()
        assert body["code"] == "SYSTEM_ERROR"
        assert body["message"] == "服务暂时不可用，请稍后重试"

    def test_database_failure_does_not_leak_raw_error(self):
        response = call_with_broken_database(lambda: build_client().get("/products"))

        text = response.text
        assert "connection refused" not in text
        assert "SQLAlchemyError" not in text
        assert "Traceback" not in text

    def test_business_body_stays_two_fields(self):
        """依赖故障的响应体不带 trace_id（只有未预期异常才带）。"""
        response = call_with_broken_database(lambda: build_client().get("/products"))

        assert set(response.json().keys()) == {"code", "message"}


class TestAgentToolPathDependencyFailure:
    """Agent 工具路径：同一个数据库故障也必须归类为系统异常。"""

    def _call_tool(self):
        return capture_system_exception(
            lambda: query_candidate_products.coroutine(
                categories=["medical"],
                premium_budget=None,
                limit_per_category=5,
            )
        )

    def test_tool_raises_system_exception(self):
        """工具内部收敛为 SystemException，而不是让原始 SQLAlchemyError 逃逸。"""
        error = call_with_broken_database(self._call_tool)

        assert error.code == "SYSTEM_ERROR"
        assert error.status_code == 503
        # 真实原因留在 cause 里（只进日志），不进对外文案
        assert isinstance(error.cause, SQLAlchemyError)

    def test_tool_error_code_matches_rest_path(self):
        """两条路径的错误码一致 —— 监控才能聚合到同一个码。"""
        def run():
            rest = build_client().get("/products").json()
            tool = self._call_tool()
            return rest, tool

        rest, tool = call_with_broken_database(run)

        assert rest["code"] == tool.code == "SYSTEM_ERROR"

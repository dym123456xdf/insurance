"""对外错误响应体的**结构**契约：三类异常各自的字段集合。

为什么单独一个文件：`tests/test_error_responses.py` 测的是"文案怎么翻译"，
这里测的是"响应体长什么样"——字段集合是前后端之间的硬契约，多一个少一个字段
前端就会解析失配。

不连数据库、不连模型、不连 Milvus：只注册异常处理器，不挂业务路由。

（`TestClient` 导入时改名成 `Client`：标准库运行器会把名字以 `Test` 开头的类
当成测试类去实例化，而 TestClient 没有 app 参数就构造不出来。）

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_error_response_shapes.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_error_response_shapes.py
"""

from fastapi import FastAPI
from fastapi.testclient import TestClient as Client

from app.common.error_responses import (
    HTTP_ERROR_CODE,
    INTERNAL_ERROR_CODE,
    build_error_body,
)
from app.common.exception_handlers import register_exception_handlers
from app.core.exceptions import BusinessException, SystemException


def build_client() -> Client:
    """一个只注册了异常处理器的最小应用。"""
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/business")
    async def business():
        raise BusinessException("产品 12 已下架，请改选在售产品", code="PRODUCT_OFF_SHELF")

    @app.get("/system")
    async def system():
        raise SystemException(cause=RuntimeError("db down"))

    @app.get("/unexpected")
    async def unexpected():
        raise RuntimeError("boom: /app/secret/path.py")

    # raise_server_exceptions=False：让兜底 handler 的 500 响应原样返回，
    # 而不是把异常重新抛给测试。
    return Client(app, raise_server_exceptions=False)


class TestBusinessErrorBody:
    """业务异常：响应体严格只有 code 与 message。"""

    def test_body_has_exactly_two_keys(self):
        client = build_client()

        body = client.get("/business").json()

        assert set(body.keys()) == {"code", "message"}

    def test_code_is_the_semantic_business_code(self):
        client = build_client()

        body = client.get("/business").json()

        assert body["code"] == "PRODUCT_OFF_SHELF"

    def test_message_is_the_actionable_text(self):
        client = build_client()

        body = client.get("/business").json()

        assert body["message"] == "产品 12 已下架，请改选在售产品"

    def test_status_code_is_4xx(self):
        client = build_client()

        response = client.get("/business")

        assert 400 <= response.status_code < 500

    def test_no_trace_id(self):
        """业务异常不带错误编号 —— 响应体逐字节不变。"""
        client = build_client()

        body = client.get("/business").json()

        assert "trace_id" not in body


class TestSystemErrorBody:
    """系统异常：响应体严格只有 code 与 message。"""

    def test_body_has_exactly_two_keys(self):
        client = build_client()

        body = client.get("/system").json()

        assert set(body.keys()) == {"code", "message"}

    def test_code_is_system_error(self):
        client = build_client()

        body = client.get("/system").json()

        assert body["code"] == "SYSTEM_ERROR"

    def test_status_code_is_503(self):
        client = build_client()

        assert client.get("/system").status_code == 503

    def test_cause_is_not_leaked(self):
        """原始异常（含内部路径）不得进入响应体。"""
        client = build_client()

        body = client.get("/system").json()

        assert "db down" not in body["message"]
        assert "/app/" not in body["message"]

    def test_no_trace_id(self):
        """系统异常不带错误编号 —— 响应体逐字节不变。"""
        client = build_client()

        body = client.get("/system").json()

        assert "trace_id" not in body


class TestUnexpectedErrorBody:
    """未预期异常：在 code 与 message 之外附加一个错误编号。"""

    def test_body_has_exactly_three_keys(self):
        client = build_client()

        body = client.get("/unexpected").json()

        assert set(body.keys()) == {"code", "message", "trace_id"}

    def test_code_is_internal_error(self):
        client = build_client()

        body = client.get("/unexpected").json()

        assert body["code"] == INTERNAL_ERROR_CODE

    def test_status_code_is_500(self):
        client = build_client()

        assert client.get("/unexpected").status_code == 500

    def test_trace_id_is_present_and_unpredictable(self):
        """错误编号必须存在，且两次请求给出不同的编号。"""
        client = build_client()

        first = client.get("/unexpected").json()["trace_id"]
        second = client.get("/unexpected").json()["trace_id"]

        assert first and second
        assert first != second, "错误编号必须每次都不同，否则无法定位具体那次异常"

    def test_trace_id_contains_no_internal_details(self):
        """错误编号本身不得泄露堆栈、路径或其它实现细节。"""
        client = build_client()

        trace_id = client.get("/unexpected").json()["trace_id"]

        assert "boom" not in trace_id
        assert "/app/" not in trace_id
        assert "Traceback" not in trace_id
        assert trace_id.isascii() is True
        assert len(trace_id) == 32, "UUID hex 长度固定，便于日志检索"

    def test_stack_trace_never_reaches_the_client(self):
        """堆栈绝不能上屏。"""
        client = build_client()

        response = client.get("/unexpected")

        assert "Traceback" not in response.text
        assert "RuntimeError" not in response.text

    def test_trace_id_is_searchable_in_server_logs(self):
        """用户报障时报出的编号，必须能在服务端日志里检索到。"""
        import structlog.testing

        client = build_client()
        with structlog.testing.capture_logs() as captured:
            client.get("/unexpected")

        trace_ids = [
            entry.get("trace_id")
            for entry in captured
            if entry.get("trace_id")
        ]
        assert trace_ids, "未预期的异常必须把错误编号写进日志"
        assert all(isinstance(value, str) and value for value in trace_ids)


class TestBuildErrorBodyContract:
    """纯函数层面的契约（不依赖 HTTP）。"""

    def test_trace_id_is_omitted_when_not_given(self):
        body = build_error_body(INTERNAL_ERROR_CODE, "服务器内部错误，请稍后重试")
        assert set(body.keys()) == {"code", "message"}

    def test_trace_id_is_added_when_given(self):
        body = build_error_body(
            INTERNAL_ERROR_CODE, "服务器内部错误，请稍后重试", trace_id="abc123"
        )
        assert body["trace_id"] == "abc123"

    def test_http_error_body_stays_two_fields(self):
        body = build_error_body(HTTP_ERROR_CODE, "请求的接口不存在")
        assert set(body.keys()) == {"code", "message"}

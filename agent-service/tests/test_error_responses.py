"""对外错误契约的单元测试。

这些用例只测纯函数，不需要起服务、不连数据库、不连 Milvus——
这正是把错误翻译逻辑从 `main.py` 的闭包里抽出来的意义。
"""

from app.common.error_contract import (
    HTTP_ERROR_CODE,
    INTERNAL_ERROR_CODE,
    VALIDATION_ERROR_CODE,
    build_error_body,
    resolve_http_message,
)
from app.core.messages import HTTP_ERROR_FALLBACK_MESSAGE


class TestResolveHttpMessage:
    """HTTP 异常 → 用户可读中文文案。"""

    def test_business_detail_is_used_as_is(self):
        """业务代码主动写的 detail —— 原样透出。"""
        assert resolve_http_message(404, "会话已被删除") == "会话已被删除"

    def test_404_falls_back_to_chinese_message(self):
        """404 且 detail 为空 → 中文文案。"""
        assert resolve_http_message(404, "") == "请求的接口不存在"

    def test_404_starlette_default_phrase_is_not_leaked(self):
        """Starlette 自动填的英文短语不能透到中文界面。"""
        assert resolve_http_message(404, "Not Found") == "请求的接口不存在"

    def test_405_starlette_default_phrase_is_not_leaked(self):
        assert resolve_http_message(405, "Method Not Allowed") == "请求方法不被允许"

    def test_401(self):
        assert resolve_http_message(401, "") == "未登录或登录已过期"

    def test_403(self):
        assert resolve_http_message(403, None) == "没有访问权限"

    def test_unmapped_status_code_uses_fallback(self):
        """未收录的状态码 → 统一兜底文案。"""
        assert resolve_http_message(418, "") == HTTP_ERROR_FALLBACK_MESSAGE

    def test_english_phrase_never_leaks(self):
        """任何情况下都不该返回英文原文。"""
        for status_code in (400, 401, 403, 404, 405, 418, 500):
            message = resolve_http_message(status_code, "")
            assert message.isascii() is False, f"{status_code} 漏出了英文文案：{message}"

    def test_non_string_detail_is_ignored(self):
        """detail 不是字符串（比如 dict）时，走状态码映射而不是直接返回。"""
        assert resolve_http_message(404, {"detail": "x"}) == "请求的接口不存在"


class TestBuildErrorBody:
    """统一错误响应体结构。"""

    def test_body_has_exactly_two_keys(self):
        body = build_error_body(HTTP_ERROR_CODE, "请求的接口不存在")
        assert body == {"code": HTTP_ERROR_CODE, "message": "请求的接口不存在"}
        assert set(body.keys()) == {"code", "message"}

    def test_body_does_not_leak_internal_details(self):
        """响应体只有契约里的两个字段，不含 detail / 堆栈等内部信息。"""
        body = build_error_body(INTERNAL_ERROR_CODE, "服务器内部错误，请稍后重试")
        assert "detail" not in body
        assert "traceback" not in body
        assert "exception" not in body

    def test_error_codes_are_stable(self):
        """错误码是对外契约，不能随手改。"""
        assert HTTP_ERROR_CODE == "HTTP_ERROR"
        assert VALIDATION_ERROR_CODE == "VALIDATION_ERROR"
        assert INTERNAL_ERROR_CODE == "INTERNAL_ERROR"

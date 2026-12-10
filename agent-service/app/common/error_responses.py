"""对外错误响应契约：错误码常量、状态码中文文案映射、响应体构造。

**为什么放在 common 层（core 之上、modules 之下）：**
错误响应体是【跨业务模块复用的对外契约】，与既有的 `common/schemas.py`
（BaseSchema / PageResult）同族。core 层只定义"有哪些异常、什么语义"
（`core/exceptions.py`），不应该知道 HTTP 响应体长什么样、文案怎么翻译——
那是接口层的职责。

**为什么是纯函数（不 import FastAPI / Starlette）：**
异常处理器做的只是"把数据翻译成响应体"，翻译规则本身不该被框架绑死。
纯函数可以直接单测：不需要起服务、不需要连数据库、不需要 Milvus。

**依赖方向：**
本模块只从 `app/core/messages.py`（对客文案的唯一事实来源）单向依赖 core，
core 不反向依赖 common —— 分层方向保持一致。
"""

from http.client import responses as HTTP_STATUS_PHRASES
from typing import Any

from app.core.messages import INTERNAL_ERROR_MESSAGE

# 对客文案统一放在 app/core/messages.py（唯一事实来源）。
# 这里再导入一次并对外导出，是为了保持既有导入路径
# `from app.common.error_responses import INTERNAL_ERROR_MESSAGE` 继续可用。
__all__ = [
    "HTTP_ERROR_CODE",
    "HTTP_ERROR_FALLBACK_MESSAGE",
    "HTTP_STATUS_MESSAGES",
    "INTERNAL_ERROR_CODE",
    "INTERNAL_ERROR_MESSAGE",
    "VALIDATION_ERROR_CODE",
    "VALIDATION_ERROR_MESSAGE",
    "build_error_body",
    "resolve_http_message",
]

# 统一契约里的错误码
HTTP_ERROR_CODE = "HTTP_ERROR"
VALIDATION_ERROR_CODE = "VALIDATION_ERROR"
INTERNAL_ERROR_CODE = "INTERNAL_ERROR"

# HTTP 状态码 -> 可直接展示给用户的中文文案
# 只收录前端真正会遇到的几类，其余走兜底文案
HTTP_STATUS_MESSAGES: dict[int, str] = {
    401: "未登录或登录已过期",
    403: "没有访问权限",
    404: "请求的接口不存在",
    405: "请求方法不被允许",
}

# 未命中状态码映射时的统一兜底文案（不透出英文原文）
HTTP_ERROR_FALLBACK_MESSAGE = "请求失败，请稍后重试"

# 参数校验失败的统一文案（字段级英文详情只进服务端日志）
VALIDATION_ERROR_MESSAGE = "请求参数不合法"


def resolve_http_message(status_code: int, detail: Any) -> str:
    """把 HTTP 异常翻译成可直接展示给用户的中文文案。

    取文案的优先级：
    1. 业务代码主动写的 detail —— 那是"已经想好怎么给用户看"的话，直接用；
    2. 状态码映射表 —— 框架自己抛的那几类（404 / 405 / 401 / 403）；
    3. 统一兜底文案。

    注意：Starlette 在 detail 为空时会自动填上英文短语（"Not Found" / "Method Not Allowed"），
    那不是业务代码写的文案，要识别出来，否则英文原文就透到中文界面上了。

    参数
    - status_code: HTTP 状态码
    - detail: 异常自带的 detail（可能是 str，也可能是任意对象）
    """
    default_phrase = HTTP_STATUS_PHRASES.get(status_code, "")
    if isinstance(detail, str) and detail.strip() and detail != default_phrase:
        return detail
    return HTTP_STATUS_MESSAGES.get(status_code, HTTP_ERROR_FALLBACK_MESSAGE)


def build_error_body(code: str, message: str, *, trace_id: str | None = None) -> dict[str, str]:
    """构造统一错误响应体：{"code": ..., "message": ...}。

    业务异常和系统异常是并列的两种异常，但对前端的契约要一致：
    响应体只暴露对外文案（message），内部细节一律不进响应体。

    trace_id 是**可选**的第三个字段，只在未预期异常（500，代码 bug）时出现：
    用户报障时能把错误编号念给客服，运维据此在日志里检索到那次异常。
    业务异常（4xx）与系统异常（503）是可预期的，排查靠告警即可，
    所以它们的响应体**逐字节不变**——不传 trace_id 就不会有这个键。

    trace_id MUST NOT 含有堆栈、路径、SQL 或第三方原始报错：它是一个
    不可预测的编号（UUID），本身不含任何实现细节。
    """
    body = {
        "code": code,      # 错误码，机器可读
        "message": message,  # 错误消息，用户可读
    }
    if trace_id is not None:
        body["trace_id"] = trace_id
    return body

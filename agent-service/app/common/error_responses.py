"""对外错误响应契约：错误码常量、状态码中文文案映射、响应体构造。

**为什么放在 common 层（core 之上、modules 之下）：**
错误响应体是【跨业务模块复用的对外契约】，与既有的 `common/schemas.py`
（BaseSchema / PageResult）同族。core 层只定义"有哪些异常、什么语义"
（`core/exceptions.py`），不应该知道 HTTP 响应体长什么样、文案怎么翻译——
那是接口层的职责。

**为什么是纯函数（不 import FastAPI / Starlette）：**
异常处理器做的只是"把数据翻译成响应体"，翻译规则本身不该被框架绑死。
纯函数可以直接单测：不需要起服务、不需要连数据库、不需要 Milvus。
"""

from http.client import responses as HTTP_STATUS_PHRASES
from typing import Any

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

# 未预期异常的统一文案
INTERNAL_ERROR_MESSAGE = "服务器内部错误，请稍后重试"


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


def build_error_body(code: str, message: str) -> dict[str, str]:
    """构造统一错误响应体：{"code": ..., "message": ...}。

    业务异常和系统异常是并列的两种异常，但对前端的契约要一致：
    响应体只暴露对外文案（message），内部细节一律不进响应体。
    """
    return {
        "code": code,      # 错误码，机器可读
        "message": message,  # 错误消息，用户可读
    }

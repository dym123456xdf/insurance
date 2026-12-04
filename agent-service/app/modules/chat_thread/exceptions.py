from app.core.exceptions import BusinessException

class ChatThreadNotFoundException(BusinessException):
    """当前会话不存在 或者 不属于当前用户"""

    # HTTP 状态码
    status_code: int = 400
    # 业务错误码，前端可据此做特殊处理
    code: str = "CHAT_THREAD_NOT_FOUND"
    # 提示信息
    message: str = "当前会话不存在 或者 不属于当前用户"
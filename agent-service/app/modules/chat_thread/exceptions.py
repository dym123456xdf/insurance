from app.core.exceptions import BusinessException

class ChatThreadNotFoundException(BusinessException):
    """当前会话不存在 或者 不属于当前用户

    **为什么状态码是 404 而不是 400：**
    语义是"这个资源对当前用户不可见" —— 与 `InsurancePlanNotFoundException` 完全同构。
    400 的语义是"请求格式没问题但内容不行"，而资源寻址失败的标准语义是 404。
    既然刻意**不区分**"不存在"与"不属于你"（避免通过响应差异探测他人会话是否存在），
    状态码也应当统一到"资源不存在"，不能一边模糊一边又用 400 暗示"你的参数写错了"。

    **为什么文案保持模糊：**
    刻意不区分两种情况，避免通过响应差异探测他人会话是否存在。
    """

    # HTTP 状态码：会话对这个用户不可见，统一按"资源不存在"处理
    status_code: int = 404
    # 业务错误码，前端可据此做特殊处理
    code: str = "CHAT_THREAD_NOT_FOUND"
    # 提示信息
    message: str = "当前会话不存在 或者 不属于当前用户"
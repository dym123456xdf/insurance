from app.core.exceptions import BusinessException


class InsurancePlanNotFoundException(BusinessException):
    """保险方案不存在，或者不属于当前用户。

    刻意**不区分**"不存在"与"不属于你"：归属校验写在查询条件里，
    查不到就是查不到，避免通过响应差异探测他人方案是否存在。
    """

    # HTTP 状态码：方案对这个用户不可见，统一按"资源不存在"处理
    status_code: int = 404
    # 业务错误码，前端可据此做特殊处理
    code: str = "PLAN_NOT_FOUND"
    # 提示信息
    message: str = "保险方案不存在 或 不属于当前用户"

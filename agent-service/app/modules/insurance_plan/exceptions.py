"""保险方案模块的业务错误码与具名异常。

**错误码是对外契约，不得随手更改。**
错误码会被前端消费（用来做差异化引导）、也会被监控按码聚合。
改一个码，等于让所有按旧码做的分支静默失配 —— 用户看到的是"没有引导"，
监控看到的是"这个原因的错误突然归零"。真要改，必须同时改前端与看板。

**为什么错误码定义在模块里而不是 core 里：**
通用错误码（SYSTEM_ERROR / INTERNAL_ERROR / HTTP_ERROR / VALIDATION_ERROR）
跨模块共用，放 `app/core/exceptions.py`；模块自己的错误码跟着模块走，
与该模块的异常类同族，最不容易漂移。
"""

from app.core.exceptions import BusinessException

# 通用业务错误码（同类原因共用一个码）
PLAN_NOT_FOUND_CODE = "PLAN_NOT_FOUND"

# 方案校验失败的具体错误码——每种业务原因一个，互不相同
PRODUCT_NOT_FOUND_CODE = "PRODUCT_NOT_FOUND"                    # 产品不存在
PRODUCT_OFF_SHELF_CODE = "PRODUCT_OFF_SHELF"                  # 产品已下架
DUPLICATE_PRODUCT_IN_PLAN_CODE = "DUPLICATE_PRODUCT_IN_PLAN"  # 方案内产品重复
BUDGET_BELOW_MIN_PREMIUM_CODE = "BUDGET_BELOW_MIN_PREMIUM"    # 分配预算低于最低保费
BUDGET_ABOVE_MAX_PREMIUM_CODE = "BUDGET_ABOVE_MAX_PREMIUM"    # 分配预算高于最高保费
MIN_PREMIUM_MISSING_CODE = "MIN_PREMIUM_MISSING"              # 最低保费数据缺失
PLAN_BUDGET_EXCEEDED_CODE = "PLAN_BUDGET_EXCEEDED"            # 方案总额超预算
RECOMMENDATION_REASON_MISSING_CODE = "RECOMMENDATION_REASON_MISSING"  # 推荐理由缺失


class InsurancePlanNotFoundException(BusinessException):
    """保险方案不存在，或者不属于当前用户。

    刻意**不区分**"不存在"与"不属于你"：归属校验写在查询条件里，
    查不到就是查不到，避免通过响应差异探测他人方案是否存在。
    """

    # HTTP 状态码：方案对这个用户不可见，统一按"资源不存在"处理
    status_code: int = 404
    # 业务错误码，前端可据此做特殊处理
    code: str = PLAN_NOT_FOUND_CODE
    # 提示信息
    message: str = "保险方案不存在 或 不属于当前用户"

class ApplicationError(Exception):
    """应用业务异常基类"""

    status_code: int = 500                # 默认http状态码
    code: str = "APPLICATION_ERROR"       # 默认错误码
    message: str = "服务器内部错误"         # 默认错误消息

    def __init__(self, message: str | None = None) -> None:
        """允许抛出时临时覆盖提示文案，不传则沿用类上的默认值。

        对应 Java 的 `new BizException("xx")`：把 message 交给父类，
        这样 str(exc) 和日志里打印出来的内容才是有意义的那句话。
        """
        super().__init__(message or self.message)
        self.message = message or self.message


class ModelCallError(ApplicationError):
    """模型调用失败。

    和"业务异常"要分清楚：业务异常是用户操作不对（参数错、资源不存在），
    而模型调用失败是**外部服务出问题**——鉴权失败、限流、超时、返回格式不合法。

    这两种情况对前端的意义完全不同：
    - 业务异常 → 前端提示用户改输入；
    - 模型调用失败 → 前端提示"服务暂时不可用"，让用户重试。

    所以状态码用 502（Bad Gateway，对应"我上游挂了"），
    错误码固定为 MODEL_CALL_FAILED，前端可以据此做统一兜底。
    """

    status_code: int = 502                # http状态码：上游模型服务异常
    code: str = "MODEL_CALL_FAILED"       # 错误码
    message: str = "模型调用失败，请稍后重试"  # 默认错误消息

    def __init__(
        self,
        message: str | None = None,
        *,
        cause: Exception | None = None,
    ) -> None:
        """cause 传入原始异常，方便日志/监控里看到真实的失败原因。

        注意：Python 里还应该同时用 `raise ModelCallError(...) from e`，
        保留 `__cause__` 异常链，print(traceback) 时能看到根因堆栈。
        """
        super().__init__(message or self.message)
        self.cause = cause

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

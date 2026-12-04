class BusinessException(Exception):
    """业务异常：业务规则不满足（参数不对、资源不存在、状态不允许）。

    责任在**用户** → 4xx，前端提示用户改输入。

    和 SystemException 是**并列**关系，不是父子关系：
    一个是"你做错了"，一个是"我这边坏了"，处置方式完全不同。
    """

    status_code: int = 500                # 默认http状态码
    code: str = "BUSINESS_EXCEPTION"      # 默认错误码
    message: str = "服务器内部错误"         # 默认错误消息（对外可见）

    def __init__(self, message: str | None = None) -> None:
        """允许抛出时临时覆盖提示文案，不传则沿用类上的默认值。

        对应 Java 的 `new BizException("xx")`：把 message 交给父类，
        这样 str(exc) 和日志里打印出来的内容才是有意义的那句话。

        注意：message 是**对外文案**，会原样出现在错误响应体里，
        所以不要往里塞内部细节（堆栈、密钥、第三方服务的原始报错）。
        """
        super().__init__(message or self.message)
        self.message = message or self.message


class SystemException(Exception):
    """系统异常：我依赖的某个组件出问题了。

    典型场景——本质上是同一件事：**不是用户的错，是我这边的依赖坏了**：
    - 上游模型服务挂了（鉴权失败、限流、超时、返回格式不合法）；
    - 数据库宕机、连接池耗尽、慢查询超时；
    - Redis / MQ 等中间件不可用；
    - 第三方 SDK 抛了未预期的异常。

    责任不在**用户** → 5xx，前端提示"服务暂时不可用，请稍后重试"。
    和 BusinessException 是**并列**关系，不是父子关系：
    业务异常是"你做错了，要改输入"，系统异常是"我这边坏了，稍后重试"。

    命名上和 Java 的 `BizException` / `SysException` 是一路：
    都以 Exception 结尾，一眼能看出是异常类而不是普通对象。
    """

    status_code: int = 503                # http状态码：服务暂时不可用
    code: str = "SYSTEM_ERROR"            # 默认错误码
    message: str = "服务暂时不可用，请稍后重试"  # 对外文案（固定，不可覆盖）

    def __init__(
        self,
        *,
        cause: Exception | None = None,
    ) -> None:
        """对外文案固定，内部原因走 cause，两者职责不同。

        - cause：原始异常，只进日志/监控。抛出时用 `raise SystemException(cause=e) from e`，
          既保留 `cause` 字段，也保留 `__cause__` 异常链，print(traceback) 能看到根因堆栈。
        - 不提供自定义 message 的入参：message 会原样出现在响应体里发给浏览器，
          一旦允许覆盖，早晚有人会把第三方服务的原始报错（可能含密钥）拼进去。
          需要区分"哪个环节挂的"，写日志，不要写 message。
        """
        super().__init__(self.message)
        self.cause = cause

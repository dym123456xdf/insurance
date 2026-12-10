from app.core.messages import BUSINESS_FALLBACK_MESSAGE, SYSTEM_ERROR_MESSAGE


class BusinessException(Exception):
    """业务异常：业务规则不满足（参数不对、资源不存在、状态不允许）。

    责任在**用户** → 4xx，前端提示用户改输入。

    和 SystemException 是**并列**关系，不是父子关系：
    一个是"你做错了"，一个是"我这边坏了"，处置方式完全不同。

    **为什么默认值必须与本类语义一致：**
    默认值是"没人写清楚时的兜底"。业务异常的兜底语义是"你这边需要改一下"，
    所以状态码默认 **4xx**、文案默认**面向用户**的"请求无法处理，请检查后重试"。

    若默认值写成 500 + "服务器内部错误"，一个纯粹的用户输入问题就会被对外
    表达成服务器故障 —— 监控会把用户输入错误计入服务端故障率，重试策略还会
    把用户的坏请求再打一遍，用户看到的提示也完全指错方向。

    **所以：默认值与类语义冲突时，改默认值，不要改调用点去迁就默认值。**
    """

    status_code: int = 400                # 默认http状态码：4xx，责任在用户
    code: str = "BUSINESS_EXCEPTION"      # 默认错误码（具体业务码用 code= 覆盖）
    message: str = BUSINESS_FALLBACK_MESSAGE  # 默认错误消息（对外可见）

    def __init__(self, message: str | None = None, *, code: str | None = None) -> None:
        """允许抛出时临时覆盖提示文案与错误码，不传则沿用类上的默认值。

        对应 Java 的 `new BizException("xx")`：把 message 交给父类，
        这样 str(exc) 和日志里打印出来的内容才是有意义的那句话。

        - message 是**对外文案**，会原样出现在错误响应体里，
          所以不要往里塞内部细节（堆栈、密钥、第三方服务的原始报错）。
        - code 是**机器可读**的错误码，属于对外契约："一条消息配一个语义码"
          是业务错误的常态，只靠异常子类会逼出一堆几乎一模一样的类。
          不传时沿用类属性（子类覆盖依然生效），传了则实例级覆盖。
        """
        super().__init__(message or self.message)
        self.message = message or self.message
        if code is not None:
            self.code = code


class SystemException(Exception):
    """系统异常：我依赖的某个组件出问题了。

    典型场景——本质上是同一件事：**不是用户的错，是我这边的依赖坏了**：
    - 上游模型服务挂了（鉴权失败、限流、超时、返回格式不合法）；
    - 数据库宕机、连接池耗尽、慢查询超时；
    - 向量库（Milvus）不可用；
    - 第三方 HTTP 服务（重排服务等）连接失败或超时；
    - Redis / MQ 等中间件不可用。

    责任不在**用户** → 5xx，前端提示"服务暂时不可用，请稍后重试"。
    和 BusinessException 是**并列**关系，不是父子关系：
    业务异常是"你做错了，要改输入"，系统异常是"我这边坏了，稍后重试"。

    命名上和 Java 的 `BizException` / `SysException` 是一路：
    都以 Exception 结尾，一眼能看出是异常类而不是普通对象。
    """

    status_code: int = 503                # http状态码：服务暂时不可用
    code: str = "SYSTEM_ERROR"            # 默认错误码
    # 对外文案（固定，不可覆盖）—— 取自对客文案的唯一事实来源，
    # 保证 REST 路径与 SSE 流内路径说同一句话。
    message: str = SYSTEM_ERROR_MESSAGE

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


class EmbeddingConfigException(ValueError):
    """embedding 配置非法（模型与维度对不上）。

    用 `ValueError` 而不是项目里的 `BusinessException` / `SystemException`：
    前者是「用户请求参数不对」，后者是「对外返回 5xx 的系统故障」，
    而这里是**启动期的配置错误**——进程压根不该起来，谁也看不到它的 HTTP 响应体。
    """

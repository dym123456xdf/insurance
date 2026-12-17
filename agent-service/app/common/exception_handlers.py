"""全局异常处理器：把各类异常统一翻译成对外错误契约。

**为什么放在 common 层（core 之上、modules 之下）：**
这是全局横切的 **web 公共机制**——所有业务模块抛出的异常都从这里出去。
对应 Java 里的 `common/web/GlobalExceptionHandler`（Spring 全局
`@RestControllerAdvice` 的经典落点）：不在业务模块里各写一套，
也不在 core 里（core 是最底层，不该知道 FastAPI 的注册方式）。

**职责边界：**
- 这里只做"翻译 + 记日志"：决定响应体长什么样、状态码是多少；
- 对外错误契约（错误码、响应体字段集合、翻译规则）放在 `app.common.error_contract`
  （纯函数，可单测）—— 本文件只负责**把异常接到那份契约上**；
- 对客文案放在 `app.core.messages`（唯一事实来源）；
- 异常类本身定义在 `app.core.exceptions`（及各层 `exceptions.py`，最底层）。
"""

import uuid

import structlog.contextvars
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.common.error_contract import (
    HTTP_ERROR_CODE,
    INTERNAL_ERROR_CODE,
    VALIDATION_ERROR_CODE,
    build_error_body,
    resolve_http_message,
)
from app.core.exceptions import BusinessException, SystemException
from app.core.messages import INTERNAL_ERROR_MESSAGE, VALIDATION_ERROR_MESSAGE
from app.core.logging import get_logger
from app.infra.langfuse import current_trace_id

logger = get_logger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """把所有异常处理器注册到 app 上。

    由组装根（`app.main.create_app`）调用一次。
    """

    # 统一业务异常出口：把 BusinessException 翻译成规范的错误响应
    @app.exception_handler(BusinessException)
    async def handle_business_exception(
        request: Request, exc: BusinessException
    ) -> JSONResponse:
        logger.error(
            "处理业务异常",
            path=request.url.path,
            code=exc.code,
            message=exc.message,
        )
        return JSONResponse(
            status_code=exc.status_code,  # http状态码
            content=build_error_body(exc.code, exc.message),
        )

    # 系统异常（上游模型挂了、数据库宕机、第三方库炸了……）：
    # 和 BusinessException 是并列关系（不是业务规则问题，是我这边的依赖坏了），
    # 但同样要走统一出口，否则漏出去就是 500 + 完整 traceback。
    # 对外只给固定文案（exc.message），内部原因（exc.cause）只进日志。
    @app.exception_handler(SystemException)
    async def handle_system_error(
        request: Request, exc: SystemException
    ) -> JSONResponse:
        logger.error(
            "处理系统异常",
            path=request.url.path,
            code=exc.code,
            message=exc.message,
            cause=str(exc.cause) if exc.cause else None,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_body(exc.code, exc.message),
        )

    # 兜底：任何没被上面两类接住的异常（代码 bug、第三方库炸了……），
    # 都统一收敛成规范错误响应，不再把 traceback 发到浏览器。
    # 真实原因（含完整堆栈）写进服务端日志，客户端只拿到干净的结构化错误。
    #
    # **为什么只有这一类异常带 trace_id：**
    # 503 与 4xx 是可预期的（依赖挂了 / 用户输入不对），排查靠告警即可；
    # 只有"代码 bug"才需要用户手里的线索。业务异常与系统异常的响应体
    # 因此逐字节不变（不带 trace_id）。
    @app.exception_handler(Exception)
    async def handle_unexpected_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        # 错误编号：**优先取当前 Langfuse 追踪记录的 id**——用户报障时报出这个
        # 编号，客服/运维能直接在 Langfuse UI 里检索到那一次请求的完整链路。
        # 取不到（追踪未启用、后端故障、本轮未产生追踪记录）时回退为本地生成的
        # 关联 id：**回退时响应体的字段集合与追踪可用时完全一致**，
        # MUST NOT 缺省 trace_id、MUST NOT 为空。
        #
        # 无论哪种来源，编号都不含堆栈、路径、SQL、第三方原始报错。
        trace_id = current_trace_id() or uuid.uuid4().hex
        # 绑定到日志上下文：该次请求之后产生的每一条日志都带上同一个编号。
        # 用 token 复位，避免 keep-alive 连接上的下一个请求继承到这个编号。
        tokens = structlog.contextvars.bind_contextvars(trace_id=trace_id)
        try:
            logger.exception("未预期的异常", path=request.url.path, trace_id=trace_id)
            return JSONResponse(
                status_code=500,
                content=build_error_body(
                    INTERNAL_ERROR_CODE, INTERNAL_ERROR_MESSAGE, trace_id=trace_id
                ),
            )
        finally:
            structlog.contextvars.reset_contextvars(**tokens)

    # HTTP 异常（404 路由不存在、405 方法不允许、401 未授权……）：
    # FastAPI 默认返回 {"detail": "Not Found"} 这种结构，和上面的统一契约对不上，
    # 前端就得在两种形态之间来回兼容。这里翻译成 {"code", "message"}，
    # HTTP 状态码保持原样（前端按 401 判断登录态的逻辑不受影响）。
    @app.exception_handler(HTTPException)
    async def handle_http_exception(
        request: Request, exc: HTTPException
    ) -> JSONResponse:
        message = resolve_http_message(exc.status_code, exc.detail)
        logger.warning(
            "处理HTTP异常",
            path=request.url.path,
            status_code=exc.status_code,
            message=message,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_body(HTTP_ERROR_CODE, message),
            # 405 的 Allow 头之类的附加信息要原样带回去
            headers=exc.headers,
        )

    # 请求参数校验失败（422）：
    # FastAPI 默认返回字段级英文错误列表（"Input should be a valid integer"……），
    # 对终端用户没有意义，还会把内部结构暴露出去。
    # 改为统一中文文案，字段级详情只写进服务端日志，排查问题照样能查。
    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        logger.warning(
            "请求参数校验失败",
            path=request.url.path,
            method=request.method,
            errors=exc.errors(),
        )
        return JSONResponse(
            status_code=422,
            content=build_error_body(VALIDATION_ERROR_CODE, VALIDATION_ERROR_MESSAGE),
        )

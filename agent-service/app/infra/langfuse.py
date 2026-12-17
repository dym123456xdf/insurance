"""Langfuse SDK 封装：进程内唯一的追踪客户端 + `@observe` 观测点装饰器。

**为什么放在 infra 层（而不是 core）：**
本项目 infra 的定义是「封装某个第三方库，一个库一个文件」（见
`app/infra/llm.py` 的模块 docstring）。Langfuse SDK 完全同质。
而 core 的定义是「最底层的能力，所有层都要用」——只有 `agents` / `rag` /
`modules` / `common` 用得上追踪，放 core 会把 core 变成杂物袋。

**全进程只允许存在一个 `Langfuse(...)` 实例**（SDK 的硬约束，不是风格偏好）：
`langfuse.langchain.CallbackHandler.__init__` 内部走 SDK 的 `get_client()`，
而 `get_client()` 在进程内存在 ≥2 个客户端实例时，会返回一个
`tracing_enabled=False` 的**假客户端**（SDK 为防跨项目串号而做的保护）。
后果是 CallbackHandler 的埋点被整体**静默丢弃**——现象只是「工具和 LLM
调用没出现在 trace 里」，排查起来极其困难。
所以客户端由本模块的模块级单例持有，**任何其他位置 MUST NOT 再 `Langfuse(...)`**。

**观测点用装饰器 + 提取器（AOP），业务代码里不出现任何观测调用**：
```python
@observe(
    name="intent_router",
    input_extractor=intent_router_input,
    output_extractor=intent_router_output,
)
def route(self, query, context): ...
```
装饰器把「开观测点 → 跑函数 → 收观测点（含出错标记）」三件事收在函数定义上，
调用点不再被 `with observe_span(...) as span:` 打断——业务代码里只剩下业务代码。

**采集什么由提取器决定，不由业务代码决定**：
入参摘要与出参摘要分别在 `input_extractor` / `output_extractor` 里算
（它们住在 `app/observability/`），业务函数只负责算自己的结果。于是：
- 业务代码里**没有一行**观测调用——观测是横切关注点，不是业务逻辑。
  本模块也**不导出**任何「手动写观测点」的入口：唯一的写入通道是装饰器
  内部的 `_record_input` / `_record_output`，业务代码在结构上就拿不到；
- 采集策略集中在一处：加一个监控指标只动提取器，不动算法；
- 追踪关闭时提取器**根本不执行**（连参数绑定都不做），业务函数逐字不变。

**为什么不让业务代码直接 `from langfuse import observe`**：
SDK 的装饰器在**调用时**通过全局注册表解析客户端，而 `get_client()` 在注册表为空时
会**按环境变量新建一个客户端**（`Langfuse()`）。本项目的 `.env` 会被 `pymilvus`
在 import 时 `load_dotenv()` 灌进 `os.environ`——那意味着「追踪未启用」时，
SDK 可能拿环境变量里的 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_HOST` 造一个客户端，
**也许是指向 `cloud.langfuse.com` 的**，把用户提问与条款正文发到公网，
直接违反「追踪数据不得离开本机」这条硬约束。
统一收口到本模块的 `observe` 之后，「关闭时是真正的空操作」这条 requirement
才可验证：关闭时**根本不进 SDK 的装饰器**，不建客户端、不开观测点、不发请求。

**追踪永远是旁路**：客户端构造失败、埋点自身抛异常、上报失败，
三者都不允许影响业务。Langfuse 是本项目唯一一个可以整体缺席、而业务
完全不受影响的外部依赖——密钥写错、服务没起、忘了升级服务端，
这些都必须是「少一层链路」而不是「服务不可用」。
"""

from __future__ import annotations

import inspect
from contextlib import contextmanager, nullcontext
from functools import wraps
from typing import Any, Callable, Iterator, Mapping, TypeVar, cast

from langfuse import Langfuse
from langfuse import observe as _sdk_observe

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

# --- 模块级单例状态 -------------------------------------------------------
#
# 只有一个客户端、只有一个 CallbackHandler。见模块 docstring 的「全进程只允许
# 存在一个实例」——这是 SDK 的硬约束，改成"每次 new 一个"会让所有 LangChain
# 侧的埋点被静默丢弃。

_client: Langfuse | None = None
_callback_handler: Any | None = None
_initialized: bool = False


# --- 客户端生命周期 --------------------------------------------------------


def init_langfuse() -> Langfuse | None:
    """构造进程内唯一的 Langfuse 客户端（幂等）。

    启动期调用（见 `app/lifecycle.py`）。

    **构造失败 MUST NOT 抛异常**：记一条 warning，把追踪标记为「未启用」，
    应用照常启动。追踪配置问题绝不能让服务起不来。
    """
    global _client, _callback_handler, _initialized

    if _initialized:
        return _client
    _initialized = True

    observability = settings.observability

    # 1.开关关闭：这是**用户主动关掉**，不是故障 → info 即可。
    #    客户端根本不构造，所以不会建立任何连接、不会发任何请求。
    if not observability.enabled:
        logger.info("可观测性已关闭（LANGFUSE_ENABLED=false），不启用追踪")
        return None

    # 2.凭据缺失：这是**配置不完整**，属于故障 → warning。
    #    "默认开启"不等于"默认发请求"——没配 key 就是不生效。
    if not observability.public_key or not observability.secret_key:
        logger.warning(
            "Langfuse 凭据缺失，追踪未启用",
            public_key_present=bool(observability.public_key),
            secret_key_present=bool(observability.secret_key),
            detail="在 Langfuse UI 的项目设置里取 key，填入 .env 的 LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY",
        )
        return None

    # 3.构造客户端。SDK 构造失败（非法参数、SDK 内部异常……）→ 降级为未启用。
    #
    # **地址用 `base_url=` 传（不是 `host=`）**：SDK 的取值优先级是
    # `base_url` 参数 → 环境变量 `LANGFUSE_BASE_URL` → `host` 参数 → 环境变量
    # `LANGFUSE_HOST` → 默认的公网地址。传 `host=` 的话，环境变量
    # `LANGFUSE_BASE_URL` 会插到前面把我们的配置顶掉——而本项目不认那个名字
    # （配置项只有 `LANGFUSE_HOST`），追踪地址就变成了「配置说一套、实际另一套」。
    # 传 `base_url=` 则**本项目的配置是唯一事实来源**。
    try:
        _client = Langfuse(
            public_key=observability.public_key,
            secret_key=observability.secret_key,
            base_url=observability.host,
            environment=observability.environment,
            release=observability.release or None,
            sample_rate=observability.sample_rate,
        )
    except Exception as exc:  # noqa: BLE001 - 构造失败绝不影响应用启动
        _client = None
        logger.warning("Langfuse 客户端构造失败，追踪未启用", reason=str(exc))
        return None

    logger.info(
        "Langfuse 追踪已启用",
        host=observability.host,
        environment=observability.environment,
        release=observability.release or None,
        sample_rate=observability.sample_rate,
    )
    return _client


def get_client() -> Langfuse | None:
    """返回进程唯一的 Langfuse 客户端；追踪未启用时返回 `None`。

    **这里绝不构造第二个客户端**——见模块 docstring 的「全进程只允许存在一个
    实例」。SDK 的 `get_client()` 在进程内存在 ≥2 个实例时会返回禁用追踪的
    假客户端，导致 CallbackHandler 的埋点被静默丢弃。
    """
    if not settings.observability.enabled:
        return None
    if not _initialized:
        init_langfuse()
    return _client


def is_tracing_enabled() -> bool:
    """追踪当前是否可用（开关 + 客户端可用性的合并判定）。"""
    if not settings.observability.enabled:
        return False
    return get_client() is not None


def get_callback_handler() -> Any | None:
    """返回可复用的 LangChain `CallbackHandler`；追踪未启用时返回 `None`。

    **为什么必须复用同一个实例**：CallbackHandler 构造时内部会调 SDK 的
    `get_client()`（派生一个共享同一 exporter 的客户端），每次新建都是一次
    无谓的构造。更重要的是——**它绝不能在我们自己的客户端之前构造**，
    否则 SDK 会在"进程内 0 个实例"的情况下自己 new 一个无凭据的客户端，
    我们的真客户端就成了第 2 个实例，埋点随之被静默丢弃。

    因此这里先拿 `get_client()`（拿不到就直接返回 None），再构造 handler。
    """
    global _callback_handler

    client = get_client()
    if client is None:
        return None

    if _callback_handler is None:
        try:
            from langfuse.langchain import CallbackHandler

            _callback_handler = CallbackHandler()
        except Exception as exc:  # noqa: BLE001 - 埋点不可用绝不影响业务
            logger.warning("Langfuse CallbackHandler 构造失败，LangChain 侧埋点不可用", reason=str(exc))
            return None
    return _callback_handler


# --- 观测点装饰器（AOP）----------------------------------------------------
#
# 三个角色，各司其职：
#
# | 角色 | 谁 | 干什么 |
# | --- | --- | --- |
# | 装饰器 | `app/infra/langfuse.py` 的 `observe` | 何时采集、怎么上报 |
# | 提取器 | `app/observability/` 下的 `*_input` / `*_output` | **采集什么** |
# | 业务函数 | `app/rag/` `app/agents/` `app/modules/` | 只算自己的结果 |
#
# 业务函数里**不出现任何观测调用**——观测是横切关注点，不是业务逻辑。

# 入参提取器：入参 → 上报的摘要
InputExtractor = Callable[[Mapping[str, Any]], Any]
# 出参提取器：(返回值, 入参) → 上报的摘要
OutputExtractor = Callable[[Any, Mapping[str, Any]], Any]
# trace 级字段提取器：入参 → trace 级上下文字段
TraceAttributesExtractor = Callable[[Mapping[str, Any]], Mapping[str, Any]]


def _client_public_key(client: Langfuse) -> str | None:
    """取客户端的 public key——它就是 SDK 全局注册表里的键。

    拿不到就返回 `None`（退化成「不指定客户端」的解析方式）。
    """
    resources = getattr(client, "_resources", None)
    key = getattr(resources, "public_key", None)
    return key if isinstance(key, str) and key else None


def observe(
    name: str | None = None,
    *,
    as_type: str = "span",
    input_extractor: InputExtractor | None = None,
    output_extractor: OutputExtractor | None = None,
    trace_attributes: TraceAttributesExtractor | None = None,
) -> Callable[[F], F]:
    """给函数加一个观测点（装饰器）。

    ```python
    @observe(
        name="intent_router",
        input_extractor=intent_router_input,
        output_extractor=intent_router_output,
    )
    def route(self, query: str, context: str) -> RouteResult | str: ...
    ```

    底层是 **SDK 自带的 `langfuse.observe`**——观测点的开启、父子层级、
    出错标记、结束时机都由 SDK 负责，本模块只做四件事：

    1. **开关守卫**：追踪未启用时**不进 SDK 的装饰器**，函数原样返回——
       零开销、不建客户端、不开观测点、不发请求，**提取器也不执行**
       （连参数绑定都不做）；
    2. **钉住客户端**：把我们的 public key 传给 SDK（`langfuse_public_key`），
       让它按 key 精确取到**我们那一个**客户端。SDK 默认按「进程里有几个
       客户端」来解析——一旦出现第二个实例，它会返回一个**禁用追踪的假客户端**，
       所有埋点被静默丢弃。钉住 key 就绕开了这个歧义。
    3. **入参/出参不自动捕获**（`capture_input=False` / `capture_output=False`）：
       自动捕获会把 ORM 对象与**完整的条款正文**拖进上报内容，越过
       「上报边界」这条线。要上报什么，由提取器说了算。
    4. **采集插在函数体内部**：观测点是 SDK 在**函数被调用那一刻**开启的，
       采集必须发生在它之后——早一步写进去的是**父**观测点。

    支持同步函数、协程函数与**异步生成器**（SSE 流式对话的根观测点就是它）。
    """

    def decorator(func: F) -> F:
        instrumented = _instrument(
            func,
            input_extractor=input_extractor,
            output_extractor=output_extractor,
            trace_attributes=trace_attributes,
        )
        sdk_func = _sdk_observe(
            name=name,
            as_type=as_type,
            capture_input=False,
            capture_output=False,
        )(instrumented)

        if inspect.iscoroutinefunction(instrumented):

            @wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                client = get_client()
                if client is None:
                    return await func(*args, **kwargs)
                return await _call_with_client(sdk_func, client, args, kwargs)

            return cast(F, async_wrapper)

        if inspect.isasyncgenfunction(instrumented):

            @wraps(func)
            async def async_gen_wrapper(*args: Any, **kwargs: Any) -> Any:
                client = get_client()
                if client is None:
                    async for item in func(*args, **kwargs):
                        yield item
                    return
                async for item in _call_with_client(sdk_func, client, args, kwargs):
                    yield item

            return cast(F, async_gen_wrapper)

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            client = get_client()
            if client is None:
                return func(*args, **kwargs)
            return _call_with_client(sdk_func, client, args, kwargs)

        return cast(F, wrapper)

    return decorator


def _instrument(
    func: Callable[..., Any],
    *,
    input_extractor: InputExtractor | None,
    output_extractor: OutputExtractor | None,
    trace_attributes: TraceAttributesExtractor | None,
) -> Callable[..., Any]:
    """把「采集」插进**函数体内部**（AOP 的 around 切面）。

    为什么必须插在函数体内部，而不是装饰器外层：观测点由 SDK 在**函数被调用
    那一刻**开启。采集必须发生在观测点开启之后——早一步写进去的是**父**
    观测点（甚至没有观测点），晚一步观测点已经结束。

    三种函数形态各一套包装：同步函数、协程、异步生成器。异步生成器没有
    返回值 → 没有出参可采集。
    """
    signature = inspect.signature(func)

    def bind(args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
        """绑定实参 → 形参名（默认值也补上）。

        提取器按**形参名**取数据（`params["query"]`），因此调用方传位置参数
        还是关键字参数都一样。
        """
        bound = signature.bind(*args, **kwargs)
        bound.apply_defaults()
        return dict(bound.arguments)

    if inspect.isasyncgenfunction(func):

        @wraps(func)
        async def async_gen_wrapper(*args: Any, **kwargs: Any) -> Any:
            params = bind(args, kwargs)
            _record_input(input_extractor, params)
            with _trace_scope(trace_attributes, params):
                async for item in func(*args, **kwargs):
                    yield item

        return async_gen_wrapper

    if inspect.iscoroutinefunction(func):

        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            params = bind(args, kwargs)
            _record_input(input_extractor, params)
            with _trace_scope(trace_attributes, params):
                result = await func(*args, **kwargs)
            _record_output(output_extractor, result, params)
            return result

        return async_wrapper

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        params = bind(args, kwargs)
        _record_input(input_extractor, params)
        with _trace_scope(trace_attributes, params):
            result = func(*args, **kwargs)
        _record_output(output_extractor, result, params)
        return result

    return wrapper


def _record_input(extractor: InputExtractor | None, params: Mapping[str, Any]) -> None:
    """采集入参摘要并写进当前观测点。

    写入走 SDK 的 `client.update_current_span(...)`：它更新的是 **OTel 上下文里
    当前的那个观测点**——也就是最内层被装饰函数的那一个。

    **只吞采集与写入自身的异常**：提取器算错了、上报写不进去，都绝不能连累业务。
    """
    if extractor is None:
        return
    try:
        summary = extractor(params)
    except Exception as exc:  # noqa: BLE001 - 采集异常绝不影响业务
        logger.warning("观测点入参采集失败（已忽略）", reason=str(exc))
        return
    if summary is None:
        return
    client = get_client()
    if client is None:
        return
    try:
        client.update_current_span(input=summary)
    except Exception as exc:  # noqa: BLE001 - 埋点异常绝不影响业务
        logger.warning("观测点入参写入失败（已忽略）", reason=str(exc))


def _record_output(
    extractor: OutputExtractor | None,
    result: Any,
    params: Mapping[str, Any],
) -> None:
    """采集出参摘要并写进当前观测点。

    **只吞采集与写入自身的异常**：提取器算错了、上报写不进去，都绝不能连累业务。
    """
    if extractor is None:
        return
    try:
        summary = extractor(result, params)
    except Exception as exc:  # noqa: BLE001 - 采集异常绝不影响业务
        logger.warning("观测点出参采集失败（已忽略）", reason=str(exc))
        return
    if summary is None:
        return
    client = get_client()
    if client is None:
        return
    try:
        client.update_current_span(output=summary)
    except Exception as exc:  # noqa: BLE001 - 埋点异常绝不影响业务
        logger.warning("观测点出参写入失败（已忽略）", reason=str(exc))


@contextmanager
def _trace_scope(
    trace_attributes: TraceAttributesExtractor | None,
    params: Mapping[str, Any],
) -> Iterator[None]:
    """把 trace 级上下文字段套在函数执行外面。

    trace 级字段（用户 / 会话 / 环境 / 标签）必须**在根观测点之内**设置——
    它们只影响此后创建的观测点，已存在的不回溯更新。所以这个作用域包住
    整个函数体：函数体里创建的子观测点才拿得到。
    """
    if trace_attributes is None:
        yield
        return

    try:
        attributes = trace_attributes(params)
    except Exception as exc:  # noqa: BLE001 - 采集异常绝不影响业务
        logger.warning("trace 级字段采集失败（已忽略）", reason=str(exc))
        yield
        return

    if not attributes:
        yield
        return

    with propagate_trace_attributes(**attributes):
        yield


def _call_with_client(
    sdk_func: Callable[..., Any],
    client: Langfuse,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Any:
    """调用 SDK 装饰过的函数，并把客户端**钉到我们这一个**。

    SDK 的装饰器支持 `langfuse_public_key` 这个特殊参数：它会按 key 从全局
    注册表里精确取客户端，取不到就退化成禁用追踪的假客户端（安全，不会把
    数据发到别处）。
    """
    public_key = _client_public_key(client)
    if public_key:
        kwargs.setdefault("langfuse_public_key", public_key)
    return sdk_func(*args, **kwargs)


def propagate_trace_attributes(
    *,
    user_id: str | None = None,
    session_id: str | None = None,
    environment: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
) -> Any:
    """设置 trace 级上下文字段，返回可用的上下文管理器。

    转发给 SDK 的 `propagate_attributes`：它会**同时**设置当前观测点的属性
    **并传播给此后创建的所有子观测点**。所以必须在根观测点**之内**立即调用
    ——已存在的观测点不会被回溯更新。

    SDK v4 线**没有** `update_current_trace()`（只有 v3 有），
    `propagate_attributes` 是 v4 线的正确等价物。

    追踪未启用时返回**空上下文**——连一次 OTel 上下文的挂载都不做。
    """
    if get_client() is None:
        return nullcontext()

    from langfuse import propagate_attributes

    return propagate_attributes(
        user_id=user_id,
        session_id=session_id,
        environment=environment,
        tags=tags,
        metadata=metadata,
    )


# --- 其它辅助 --------------------------------------------------------------


def truncate_clause_content(text: str | None) -> str:
    """把条款正文截断到上报上限（`LANGFUSE_CLAUSE_CONTENT_MAX_CHARS`，默认 2000）。

    **截断只发生在上报路径**：交给模型的条款正文永远保持完整原文。
    在检索侧就地截断 `chunk.content` 会让模型看到半条条款——检索质量无声
    下降，而且**不报任何错**。这是本变更最容易踩的坑。

    上限配成 ≤ 0 表示"不上报条款正文"（返回空串）。
    """
    if not text:
        return ""
    limit = settings.observability.clause_content_max_chars
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit]


def current_trace_id() -> str | None:
    """当前 trace 的 id；取不到（未启用追踪 / 当前没有活跃观测点）返回 `None`。

    取不到时调用方**必须回退**为本地生成的关联 id——错误响应体的字段集合
    不能因为追踪不可用而改变。
    """
    client = get_client()
    if client is None:
        return None
    try:
        return client.get_current_trace_id()
    except Exception:  # noqa: BLE001 - 取不到就当没有，绝不影响业务
        return None


def shutdown_langfuse() -> None:
    """flush + shutdown。重复调用**安全（幂等）**。

    挂在 lifespan 的 `AsyncExitStack` 上：关闭时先把队列里的 span 送出去，
    再关掉后台线程。
    """
    global _client, _callback_handler, _initialized

    client = _client
    _client = None
    _callback_handler = None
    _initialized = False

    if client is None:
        return

    try:
        client.flush()
    except Exception as exc:  # noqa: BLE001 - 关闭期异常绝不影响退出
        logger.warning("Langfuse flush 失败（已忽略）", reason=str(exc))
    try:
        client.shutdown()
    except Exception as exc:  # noqa: BLE001 - 关闭期异常绝不影响退出
        logger.warning("Langfuse shutdown 失败（已忽略）", reason=str(exc))


def reset_langfuse_state(client: Langfuse | None = None) -> None:
    """重置模块级状态（清空客户端与 handler）。

    **仅供测试使用**——测试要在同一进程里反复切换"开/关追踪"与"有/无凭据"，
    必须能回到干净的初始状态。传入 `client` 可以直接注入客户端。

    生产代码不应调用。
    """
    global _client, _callback_handler, _initialized

    _client = client
    _callback_handler = None
    _initialized = client is not None


__all__ = [
    "current_trace_id",
    "get_callback_handler",
    "get_client",
    "init_langfuse",
    "is_tracing_enabled",
    "observe",
    "propagate_trace_attributes",
    "reset_langfuse_state",
    "shutdown_langfuse",
    "truncate_clause_content",
]

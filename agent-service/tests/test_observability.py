"""可观测性（Langfuse）的单元测试。

**本文件不连真实 Langfuse 服务**：用的是**真实的 SDK 客户端**，只把它的
「导出器」换成本地记录器（`_RecordingExporter`）——导出的 span 落在内存里，
不发任何网络请求。

这样测的是 **SDK 的真实行为**（观测点的开启/结束时机、父子层级、出错标记、
trace 级字段的传播），而不是我们自己写的替身逻辑。替身客户端（`_FakeClient`）
只用在「客户端生命周期」那几行（数 flush / shutdown 的次数），那里不涉及观测点。

本文件锁的契约：

- 配置项的默认值与覆盖；
- 凭据缺失 / 开关关闭 → 追踪不启用，且**不抛异常**；
- **全进程只有一个客户端**（SDK 的硬约束：出现第二个实例会静默丢弃所有埋点）；
- 埋点自身的异常**绝不连带吞掉业务异常**；
- 条款正文的截断**只发生在上报路径**，交给模型的原文一字不改；
- 错误编号优先取追踪记录 id，取不到时回退且**字段集合不变**；
- 追踪开关关闭时，对话行为、错误响应形态、日志事件名契约**一字不变**。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_observability.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_observability.py
"""

from __future__ import annotations

import contextlib
import json
from typing import Any

import langfuse
from fastapi import FastAPI
from fastapi.testclient import TestClient as Client
from langfuse import Langfuse
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

import app.agents.intent_router as intent_router_module
import app.agents.tools as tools_module
import app.infra.langfuse as lf
import app.modules.chat.service as chat_service_module
import app.rag as rag_package
import app.rag.rewriter as rewriter_module
import app.rag.retriever as retriever_module
from app.agents.schemas import RouteResult
from app.common.exception_handlers import register_exception_handlers
from app.core.config import ObservabilitySettings, settings
from app.core.exceptions import BusinessException, SystemException
from app.modules.chat.schema import ChatRequest
from app.modules.chat.service import ChatService

# --- 记录器与测试客户端 ---------------------------------------------------


class _RecordingExporter(SpanExporter):
    """把导出的 span 记下来的导出器（不发任何网络请求）。"""

    def __init__(self) -> None:
        self.spans: list[ReadableSpan] = []

    def export(self, spans) -> SpanExportResult:
        self.spans.extend(spans)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True

    def clear(self) -> None:
        self.spans.clear()

    def span_named(self, name: str) -> ReadableSpan | None:
        for span in self.spans:
            if span.name == name:
                return span
        return None

    def spans_named(self, name: str) -> list[ReadableSpan]:
        """同名观测点的全部记录（一条链路上可能有多次同名调用）。"""
        return [span for span in self.spans if span.name == name]


EXPORTER = _RecordingExporter()

# 进程内**唯一**的 Langfuse 客户端。
#
# **必须是唯一的**：SDK 的 `get_client()` 在进程内存在 ≥2 个客户端实例时，会
# 返回一个禁用追踪的假客户端，所有埋点被静默丢弃。真实客户端的导出器换成本地
# 记录器 → 不发任何网络请求，但走的仍是 SDK 的完整链路。
TEST_CLIENT = Langfuse(
    public_key="pk-lf-test",
    secret_key="sk-lf-test",
    base_url="http://localhost:1",
    environment="local",
    span_exporter=EXPORTER,
)


class _FakeClient:
    """替身 Langfuse 客户端——只用于「客户端生命周期」那几行。"""

    def __init__(self, trace_id: str | None = None, fail_on_start: bool = False):
        self.spans: list[Any] = []
        self.trace_id = trace_id
        self.flushed = 0
        self.shutdowns = 0
        self._fail_on_start = fail_on_start

    def start_as_current_observation(self, **kwargs):
        if self._fail_on_start:
            raise RuntimeError("SDK 开观测点时炸了")
        return None

    def get_current_trace_id(self) -> str | None:
        return self.trace_id

    def flush(self) -> None:
        self.flushed += 1

    def shutdown(self) -> None:
        self.shutdowns += 1


class _FakeCallbackHandler:
    """替身 `langfuse.langchain.CallbackHandler`。"""

    instances: list[Any] = []

    def __init__(self, *args, **kwargs):
        self.created = True
        _FakeCallbackHandler.instances.append(self)


# --- 观测点字段读取 --------------------------------------------------------


def _decode(raw: Any) -> Any:
    """SDK 的属性序列化：字符串原样存，其余 JSON 存。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw
    return raw


def _input_of(span: ReadableSpan) -> Any:
    return _decode((span.attributes or {}).get("langfuse.observation.input"))


def _output_of(span: ReadableSpan) -> Any:
    return _decode((span.attributes or {}).get("langfuse.observation.output"))


def _type_of(span: ReadableSpan) -> str | None:
    return (span.attributes or {}).get("langfuse.observation.type")


def _level_of(span: ReadableSpan) -> str | None:
    return (span.attributes or {}).get("langfuse.observation.level")


def _trace_id_of(span: ReadableSpan) -> str:
    return format(span.context.trace_id, "032x")


# --- 测试脚手架 ------------------------------------------------------------


_DEFAULT_CLIENT = object()


@contextlib.contextmanager
def _observability(
    *,
    enabled: bool = True,
    public_key: str = "",
    secret_key: str = "",
    client: Any = _DEFAULT_CLIENT,
    **overrides,
):
    """临时切换可观测性配置并注入客户端；退出时全部还原。

    每个用例都必须通过它来切换状态——测试之间共享同一个进程，
    不还原会让后面的用例看到前面用例留下的开关状态。

    `client` 省略时注入测试客户端；**显式传 `client=None`** 表示「没有客户端」
    （用来验证凭据缺失 / 构造失败的降级路径）。

    退出时会 **flush 一次**：SDK 的批量导出在后台线程里跑，不 flush 就断言
    会读到空的记录。
    """
    original = {
        name: getattr(settings.observability, name)
        for name in (
            "enabled",
            "public_key",
            "secret_key",
            "host",
            "environment",
            "release",
            "sample_rate",
            "clause_content_max_chars",
        )
    }
    resolved = (
        (TEST_CLIENT if enabled else None)
        if client is _DEFAULT_CLIENT
        else client
    )
    try:
        settings.observability.enabled = enabled
        settings.observability.public_key = public_key
        settings.observability.secret_key = secret_key
        for name, value in overrides.items():
            setattr(settings.observability, name, value)
        lf.reset_langfuse_state(resolved)
        EXPORTER.clear()
        yield resolved
    finally:
        try:
            TEST_CLIENT.flush()
        except Exception:  # noqa: BLE001 - flush 失败不该让用例失败
            pass
        for name, value in original.items():
            setattr(settings.observability, name, value)
        lf.reset_langfuse_state()


@contextlib.contextmanager
def _recorded_propagation():
    """把 `propagate_attributes` 换成记录用的替身，返回记录字典。

    `propagate_trace_attributes` 在函数体内 `from langfuse import propagate_attributes`，
    因此替换 `langfuse` 模块上的属性即可截获它——不需要改生产代码。
    """
    recorded: dict[str, Any] = {}
    original = langfuse.propagate_attributes

    class _Recorder:
        def __enter__(self):
            return None

        def __exit__(self, *args):
            return False

    def fake_propagate(**kwargs):
        recorded.update(kwargs)
        return _Recorder()

    langfuse.propagate_attributes = fake_propagate
    try:
        yield recorded
    finally:
        langfuse.propagate_attributes = original


@contextlib.contextmanager
def _patched_callback_handler(module, handler):
    """把某个模块里的 `get_callback_handler` 换成返回指定 handler 的替身。

    `from app.infra.langfuse import get_callback_handler` 是**按名字**导入的，
    所以要替换的是使用方模块里的那个名字。
    """
    original = module.get_callback_handler
    module.get_callback_handler = lambda: handler
    try:
        yield
    finally:
        module.get_callback_handler = original


class _FakeStream:
    """`astream_events` 的替身返回物。"""

    def __init__(self, events=None):
        self._events = list(events or [])

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)


class _FakeAgent:
    """替身 Agent：只记录 `astream_events` 的调用参数。"""

    def __init__(self, events=None, error: BaseException | None = None):
        self.calls: list[dict] = []
        self._events = events or []
        self._error = error

    async def astream_events(self, input, config, context=None, version=None):
        self.calls.append(
            {"input": input, "config": config, "context": context, "version": version}
        )
        if self._error is not None:
            raise self._error
        return _FakeStream(self._events)


class _FakeRouteModel:
    """替身意图识别模型。"""

    def __init__(self, result=None, error: BaseException | None = None):
        self.calls: list[dict] = []
        self._result = result
        self._error = error

    def invoke(self, messages, config=None):
        self.calls.append({"messages": messages, "config": config})
        if self._error is not None:
            raise self._error
        return self._result


class _FakeRewriteModel:
    """替身改写模型。"""

    def __init__(self, content: str = '["犹豫期 退还保费"]', error: BaseException | None = None):
        self.calls: list[dict] = []
        self._content = content
        self._error = error

    async def ainvoke(self, messages, config=None):
        self.calls.append({"messages": messages, "config": config})
        if self._error is not None:
            raise self._error
        return type("Resp", (), {"content": self._content})()


class _FakeParentChunk:
    """替身父块（ORM 对象）。"""

    def __init__(self, parent_id: str, content: str, section_path: str = "第一章 总则"):
        self.id = parent_id
        self.content = content
        self.section_path = section_path


class _FakeRetriever:
    """替身 `app.rag.retriever` 实例（包级懒加载的那个名字）。"""

    def __init__(self, chunks):
        self._chunks = chunks
        self.calls: list[dict] = []

    async def retrieve(self, query, k, product_id):
        self.calls.append({"query": query, "k": k, "product_id": product_id})
        return list(self._chunks)


@contextlib.contextmanager
def _patched_rag_retriever(fake):
    """把 `app.rag` 包上的 `retriever` 名字换成替身。

    `app/agents/tools.py` 里的 `from app.rag import retriever` 取的是包属性
    （懒加载出来的那个实例），替换包属性即可，不必真的连 Milvus。
    """
    sentinel = object()
    original = rag_package.__dict__.get("retriever", sentinel)
    rag_package.retriever = fake
    try:
        yield
    finally:
        if original is sentinel:
            rag_package.__dict__.pop("retriever", None)
        else:
            rag_package.retriever = original


@contextlib.contextmanager
def _patched_retriever_deps(parents_by_id: dict[str, Any]):
    """把检索器的数据库依赖换成桩。"""

    class _FakeSessionContext:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return False

    class _FakeRepository:
        def __init__(self, session):
            self.session = session

        async def query_by_ids(self, ids):
            return [parents_by_id[i] for i in ids if i in parents_by_id]

    originals = {
        "AsyncSessionFactory": retriever_module.AsyncSessionFactory,
        "ParentChunkRepository": retriever_module.ParentChunkRepository,
    }
    try:
        retriever_module.AsyncSessionFactory = lambda: _FakeSessionContext()
        retriever_module.ParentChunkRepository = _FakeRepository
        yield
    finally:
        for name, value in originals.items():
            setattr(retriever_module, name, value)


class _FakeMilvusClient:
    def __init__(self, dense=None, sparse=None):
        self._dense = dense or []
        self._sparse = sparse or []

    def search(self, **kwargs):
        if kwargs.get("anns_field") == "dense":
            return self._dense
        return self._sparse


class _FakeEmbeddings:
    def embed_query(self, query: str) -> list[float]:
        return [0.0] * 1024


class _FakeVectorStore:
    def __init__(self, client):
        self.client = client
        self.embeddings = _FakeEmbeddings()
        self.collection_name = "insurance_collection"


class _FakeReranker:
    """总是失败的精排器——用来触发降级路径。"""

    def __init__(self, error=None):
        self.calls: list[dict] = []
        self._error = error

    async def rerank(self, query, documents, top_n):
        self.calls.append({"query": query, "documents": documents, "top_n": top_n})
        if self._error is not None:
            raise self._error
        return [(index, 1.0) for index in range(len(documents))]


def _hit(pk: int, text: str, parent_id: str, product_id: int = 1) -> dict:
    return {
        "pk": pk,
        "distance": 0.9,
        "entity": {"text": text, "parent_id": parent_id, "product_id": product_id},
    }


def _error_body(event) -> dict:
    """把流内错误事件的载荷解析成 dict。"""
    return json.loads(event.data)


# --- 1.2 配置项 ------------------------------------------------------------


class TestObservabilitySettings:
    """配置项的默认值与覆盖。"""

    def test_defaults(self):
        """默认值就是设计文档里写死的那一组。

        断言的是**字段声明的默认值**，不是某个实例的取值：实例的取值会被
        本机 `.env` 与进程环境变量覆盖——`pymilvus` 在 import 时会
        `load_dotenv()`，把整个 `.env` 灌进 `os.environ`，于是
        `LANGFUSE_PUBLIC_KEY` 之类的进程环境变量会盖掉声明的默认值。
        测试不该依赖本机配置，所以这里断言声明值。
        """
        defaults = {
            name: field.default
            for name, field in ObservabilitySettings.model_fields.items()
        }

        assert defaults["enabled"] is True
        assert defaults["host"] == "http://localhost:3000"
        assert defaults["environment"] == "local"
        assert defaults["sample_rate"] == 1.0
        assert defaults["clause_content_max_chars"] == 2000
        assert defaults["public_key"] == ""
        assert defaults["secret_key"] == ""

    def test_overrides(self):
        """每一项都可以被覆盖（构造参数优先于环境变量）。"""
        config = ObservabilitySettings(
            _env_file=None,
            enabled=False,
            public_key="pk-lf-public",
            secret_key="sk-lf-secret",
            host="http://127.0.0.1:3100",
            environment="staging",
            release="v0.2.0",
            sample_rate=0.5,
            clause_content_max_chars=100,
        )

        assert config.enabled is False
        assert config.public_key == "pk-lf-public"
        assert config.secret_key == "sk-lf-secret"
        assert config.host == "http://127.0.0.1:3100"
        assert config.environment == "staging"
        assert config.release == "v0.2.0"
        assert config.sample_rate == 0.5
        assert config.clause_content_max_chars == 100

    def test_grouped_into_settings(self):
        """配置组挂在 Settings.observability 上。"""
        assert isinstance(settings.observability, ObservabilitySettings)


# --- 2.1 ~ 2.4 SDK 封装层 --------------------------------------------------


class TestClientLifecycle:
    """客户端单例、开关判定与启停。"""

    def test_missing_credentials_disable_tracing(self):
        """凭据缺失 → 追踪未启用，且不抛异常。"""
        with _observability(enabled=True, public_key="", secret_key="", client=None):
            assert lf.is_tracing_enabled() is False
            assert lf.get_client() is None

    def test_missing_secret_key_alone_disables_tracing(self):
        """只有 public key 也不算数——两个 key 缺一不可。"""
        with _observability(
            enabled=True, public_key="pk-lf-public", secret_key="", client=None
        ):
            assert lf.is_tracing_enabled() is False
            assert lf.get_client() is None

    def test_switch_off_returns_no_client(self):
        """开关关闭 → 没有客户端。"""
        with _observability(enabled=False, public_key="pk", secret_key="sk"):
            assert lf.is_tracing_enabled() is False
            assert lf.get_client() is None

    def test_client_construction_failure_does_not_raise(self):
        """客户端构造失败 MUST NOT 抛异常（MUST NOT 阻塞应用启动）。"""
        original = lf.Langfuse

        def exploding(**kwargs):
            raise RuntimeError("SDK 构造失败")

        lf.Langfuse = exploding
        try:
            with _observability(
                enabled=True, public_key="pk", secret_key="sk", client=None
            ):
                assert lf.init_langfuse() is None
                assert lf.is_tracing_enabled() is False
                assert lf.get_client() is None
        finally:
            lf.Langfuse = original

    def test_get_client_returns_same_object_twice(self):
        """连续两次取客户端必须是**同一个对象**。

        这是 SDK 的硬约束：进程内出现第二个客户端实例时，
        SDK 的 `get_client()` 会返回禁用追踪的假客户端，埋点被静默丢弃。
        """
        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            first = lf.get_client()
            second = lf.get_client()

            assert first is not None
            assert first is second

    def test_callback_handler_is_reused(self):
        """CallbackHandler 必须是同一个实例（复用，不重复构造）。"""
        import langfuse.langchain as langfuse_langchain

        original = langfuse_langchain.CallbackHandler
        _FakeCallbackHandler.instances.clear()
        langfuse_langchain.CallbackHandler = _FakeCallbackHandler
        try:
            with _observability(enabled=True, public_key="pk", secret_key="sk"):
                first = lf.get_callback_handler()
                second = lf.get_callback_handler()

                assert first is not None
                assert first is second
                assert len(_FakeCallbackHandler.instances) == 1
        finally:
            langfuse_langchain.CallbackHandler = original

    def test_callback_handler_is_none_when_disabled(self):
        """追踪未启用时没有 handler——调用方据此不传 callbacks。"""
        with _observability(enabled=False, public_key="pk", secret_key="sk"):
            assert lf.get_callback_handler() is None

    def test_shutdown_without_client_does_not_raise(self):
        """未启用时关闭追踪不抛异常。"""
        with _observability(enabled=False):
            lf.shutdown_langfuse()

    def test_shutdown_is_idempotent(self):
        """重复关闭安全（幂等）。"""
        fake = _FakeClient()
        with _observability(enabled=True, public_key="pk", secret_key="sk", client=fake):
            lf.shutdown_langfuse()
            lf.shutdown_langfuse()

        assert fake.flushed == 1
        assert fake.shutdowns == 1


# --- 2.2 观测点装饰器与截断 ------------------------------------------------


class TestObserveDecorator:
    """观测点装饰器的语义与条款正文截断。"""

    def test_observation_records_name_and_output(self):
        """观测点记录名字、类型与提取器算出的入参/出参。"""

        @lf.observe(
            name="tool:demo",
            as_type="tool",
            input_extractor=lambda params: {"a": params["a"]},
            output_extractor=lambda result, params: {"b": 2},
        )
        def demo(a):
            return "ok"

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            assert demo(1) == "ok"

        span = EXPORTER.span_named("tool:demo")
        assert span is not None
        assert _type_of(span) == "tool"
        assert _input_of(span) == {"a": 1}
        assert _output_of(span) == {"b": 2}

    def test_instrumentation_failure_does_not_swallow_business_error(self):
        """埋点自身的异常 MUST NOT 连带吞掉业务异常。"""

        @lf.observe(name="tool:demo", as_type="tool")
        def demo():
            raise ValueError("业务异常")

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            raised = False
            try:
                demo()
            except ValueError as exc:
                raised = True
                assert str(exc) == "业务异常"

        assert raised is True

    def test_business_error_marks_observation_as_error(self):
        """业务异常会把观测点标记为 ERROR——但异常本身照常向上抛。"""

        @lf.observe(name="tool:demo", as_type="tool")
        def demo():
            raise ValueError("业务异常")

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            try:
                demo()
            except ValueError:
                pass

        span = EXPORTER.span_named("tool:demo")
        assert span is not None
        assert _level_of(span) == "ERROR"

    def test_nested_observations_are_separate_nodes(self):
        """嵌套的被观测函数各自产出观测点，且挂在同一个父节点下。"""

        @lf.observe(
            name="outer",
            output_extractor=lambda result, params: {"outer": True},
        )
        def outer():
            inner()

        @lf.observe(
            name="inner",
            output_extractor=lambda result, params: {"inner": True},
        )
        def inner():
            return None

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            outer()

        outer_span = EXPORTER.span_named("outer")
        inner_span = EXPORTER.span_named("inner")
        assert outer_span is not None and inner_span is not None
        # 外层的出参在 inner 结束之后才写入，仍然落在外层自己的观测点上
        assert _output_of(outer_span) == {"outer": True}
        assert _output_of(inner_span) == {"inner": True}
        # 父子关系：内层是外层的后代
        assert inner_span.parent is not None
        assert inner_span.parent.span_id == outer_span.context.span_id

    def test_observation_is_noop_when_tracing_disabled(self):
        """开关关闭 → 观测点是空操作，且不产生任何观测点。"""

        @lf.observe(
            name="tool:demo",
            as_type="tool",
            output_extractor=lambda result, params: {"b": 2},
        )
        def demo():
            return "ok"

        with _observability(enabled=False):
            assert demo() == "ok"

        assert EXPORTER.span_named("tool:demo") is None

    def test_truncate_respects_limit(self):
        """截断后的长度不超过上限。"""
        with _observability(clause_content_max_chars=100):
            truncated = lf.truncate_clause_content("x" * 5000)

        assert len(truncated) == 100

    def test_truncate_leaves_original_intact(self):
        """截断**不就地修改**原字符串。"""
        original = "x" * 5000
        with _observability(clause_content_max_chars=100):
            truncated = lf.truncate_clause_content(original)

        assert len(original) == 5000
        assert truncated is not original

    def test_truncate_keeps_short_text_unchanged(self):
        """未超限的正文原样返回。"""
        with _observability(clause_content_max_chars=100):
            assert lf.truncate_clause_content("短条款") == "短条款"

    def test_current_trace_id_is_none_without_client(self):
        """没有客户端时取不到 trace id（调用方必须回退）。"""
        with _observability(enabled=False):
            assert lf.current_trace_id() is None


# --- 3.1 / 3.2 对话链路 ----------------------------------------------------


class TestChatTrace:
    """根观测点与 LangChain 侧自动埋点的接入。"""

    def _request(self, thread_id: str = "991aec9b-91db-45bc-8a0d-91ed6243a278") -> ChatRequest:
        return ChatRequest(thread_id=thread_id, message="买完多久能退")

    async def _drain(self, service: ChatService, user_id: int = 7):
        return [event async for event in service.chat_stream(user_id, service.chat_request)]

    async def test_root_span_covers_the_whole_stream(self):
        """根观测点覆盖「建流 + 迭代取事件」整段。"""
        agent = _FakeAgent()
        request = self._request()
        service = ChatService(None, agent, request)

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            await self._drain(service)

        root = EXPORTER.span_named("chat")
        assert root is not None
        assert _type_of(root) == "span"
        assert _input_of(root) == "买完多久能退"

    async def test_session_id_is_normalized_uuid(self):
        """session_id 取**归一后**的 UUID，而不是客户端原始入参。"""
        agent = _FakeAgent()
        request = self._request(thread_id="991AEC9B-91DB-45BC-8A0D-91ED6243A278")
        service = ChatService(None, agent, request)

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _recorded_propagation() as captured:
                await self._drain(service)

        assert captured["session_id"] == "991aec9b-91db-45bc-8a0d-91ed6243a278"
        assert captured["session_id"] != request.thread_id

    async def test_user_id_and_environment_are_propagated(self):
        """用户标识与环境标识随 trace 级字段传播。"""
        agent = _FakeAgent()
        request = self._request()
        service = ChatService(None, agent, request)

        with _observability(
            enabled=True,
            public_key="pk",
            secret_key="sk",
            environment="staging",
        ):
            with _recorded_propagation() as captured:
                await self._drain(service)

        assert captured["user_id"] == "7"
        assert captured["environment"] == "staging"
        assert captured["tags"] == ["chat"]

    async def test_config_has_no_callbacks_when_tracing_disabled(self):
        """追踪未启用时不传 callbacks（调用形态与引入追踪之前一致）。"""
        agent = _FakeAgent()
        request = self._request()
        service = ChatService(None, agent, request)

        with _observability(enabled=False):
            await self._drain(service)

        assert agent.calls, "Agent 必须被调用"
        assert "callbacks" not in agent.calls[0]["config"]

    async def test_config_carries_callback_handler_when_enabled(self):
        """追踪启用时把 handler 挂到 astream_events 的 config 上。"""
        agent = _FakeAgent()
        request = self._request()
        service = ChatService(None, agent, request)
        sentinel = object()

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_callback_handler(chat_service_module, sentinel):
                await self._drain(service)

        callbacks = agent.calls[0]["config"]["callbacks"]
        assert callbacks == [sentinel]


# --- 3.3 意图识别 ----------------------------------------------------------


class TestIntentRouterTrace:
    """意图识别节点的两条路径都要留痕。"""

    def _router(self, model: _FakeRouteModel):
        router = intent_router_module.IntentRouter()
        router.route_model = model
        return router

    def test_chitchat_path_produces_observation(self):
        """寒暄规则命中（没调用模型）同样产出观测点。"""
        router = self._router(_FakeRouteModel())

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            result = router.route("你好", "")

        assert isinstance(result, str)
        span = EXPORTER.span_named("intent_router")
        assert span is not None
        assert _output_of(span)["path"] == "social_rule"

    def test_model_call_carries_callback(self):
        """意图识别的模型调用**显式**携带 callback。"""
        model = _FakeRouteModel(RouteResult(intent="claim", reason="在问理赔"))
        router = self._router(model)
        sentinel = object()

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_callback_handler(intent_router_module, sentinel):
                router.route("理赔要准备哪些材料", "")

        assert model.calls[0]["config"] == {"callbacks": [sentinel]}

    def test_model_path_records_intent(self):
        """模型路径的观测点记录识别结果。"""
        model = _FakeRouteModel(RouteResult(intent="claim", reason="在问理赔"))
        router = self._router(model)

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            router.route("理赔要准备哪些材料", "")

        span = EXPORTER.span_named("intent_router")
        assert span is not None
        assert _output_of(span)["path"] == "model"
        assert _output_of(span)["intent"] == "claim"


# --- 3.4 查询改写 ----------------------------------------------------------


class TestQueryRewriterTrace:
    """改写调用的 callback 与降级标记。"""

    async def test_rewrite_call_carries_callback(self):
        """改写模型调用显式携带 callback。"""
        model = _FakeRewriteModel()
        rewriter = rewriter_module.LLMQueryRewriter(model=model)
        sentinel = object()

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_callback_handler(rewriter_module, sentinel):
                await rewriter.rewrite("买完多久能退")

        assert model.calls[0]["config"] == {"callbacks": [sentinel]}

    async def test_rewrite_call_has_no_config_when_tracing_disabled(self):
        """追踪未启用时调用形态与引入追踪之前一致（连 config 都不传）。"""
        model = _FakeRewriteModel()
        rewriter = rewriter_module.LLMQueryRewriter(model=model)

        with _observability(enabled=False):
            await rewriter.rewrite("买完多久能退")

        assert model.calls[0]["config"] is None

    async def test_degraded_path_is_marked(self):
        """降级路径必须把「已降级 + 原因」暴露出来。"""
        model = _FakeRewriteModel(error=RuntimeError("模型挂了"))
        rewriter = rewriter_module.LLMQueryRewriter(model=model)

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            queries = await rewriter.rewrite("买完多久能退")

        assert queries == ["买完多久能退"]
        assert rewriter.last_degraded_reason is not None
        # 观测点上也带着降级事实与原因——标记是在**这一次调用内部**写下的，
        # 不是回头去读改写器实例上的诊断字段（那是个跨请求的共享状态）。
        span = EXPORTER.span_named("rag:query_rewrite")
        assert span is not None
        output = _output_of(span)
        assert output["degraded"] is True
        assert output["degraded_reason"]

    async def test_cache_hit_is_exposed(self):
        """缓存命中状态可查（供观测点标记）。"""
        model = _FakeRewriteModel()
        rewriter = rewriter_module.LLMQueryRewriter(model=model)

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            await rewriter.rewrite("买完多久能退")
            await rewriter.rewrite("买完多久能退")

        assert rewriter.last_cache_hit is True
        # 两次调用各留一个观测点：第一次未命中、第二次命中
        spans = EXPORTER.spans_named("rag:query_rewrite")
        assert len(spans) == 2
        assert _output_of(spans[0])["cache_hit"] is False
        assert _output_of(spans[1])["cache_hit"] is True

    async def test_rewrite_observation_lives_on_the_rewriter(self):
        """观测点挂在**改写器自己的 `rewrite()`** 上。

        检索器里**不允许**再有一个只为埋点存在的改写包装方法——那会让后来
        读代码的人分不清它是业务的一部分还是为了埋点才存在的。
        """
        assert not hasattr(retriever_module.ParentChunkRetriever, "_rewrite")

        model = _FakeRewriteModel()
        rewriter = rewriter_module.LLMQueryRewriter(model=model)

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            await rewriter.rewrite("买完多久能退")

        span = EXPORTER.span_named("rag:query_rewrite")
        assert span is not None
        assert _input_of(span) == {"query": "买完多久能退"}


# --- 4.1 工具埋点 ----------------------------------------------------------


class TestToolObservability:
    """工具观测点的出参边界。"""

    async def test_tool_output_has_no_stack_or_internal_path(self):
        """工具出参不含异常堆栈与内部路径。"""
        chunk = _FakeParentChunk("p1", "第一条款正文")
        fake_retriever = _FakeRetriever([chunk])

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_rag_retriever(fake_retriever):
                result = await tools_module.retrieve_insurance_clause.ainvoke(
                    {"query": "等待期", "k": 1, "product_id": 1}
                )

        span = EXPORTER.span_named("tool:retrieve_insurance_clause")
        assert span is not None
        assert _type_of(span) == "tool"
        output = _output_of(span)
        serialized = json.dumps(output, ensure_ascii=False)
        assert "Traceback" not in serialized
        assert "/app/" not in serialized
        assert 'File "' not in serialized
        # 出参只带工具自己的字段边界
        assert set(output.keys()) == {"chunks", "count"}
        # 返回给模型的内容保持完整
        assert "第一条款正文" in result[0]

    async def test_candidate_products_output_uses_existing_contract(self):
        """候选产品工具的出参沿用既有字段契约（不含 ORM 内部字段）。"""
        product = type(
            "P",
            (),
            {
                "id": 1,
                "name": "安心保",
                "category": "medical",
                "insurer": "某公司",
                "description": None,
                "min_premium": None,
                "max_premium": None,
                "target_group": None,
                "highlights": None,
            },
        )()

        class _FakeService:
            def __init__(self, session):
                self.session = session

            async def list_candidates(self, categories, premium_budget, limit_per_category):
                return [product]

        class _FakeSessionContext:
            async def __aenter__(self):
                return object()

            async def __aexit__(self, *args):
                return False

        original_scope = tools_module.async_session_scope
        original_service = tools_module.ProductService
        tools_module.async_session_scope = lambda: _FakeSessionContext()
        tools_module.ProductService = _FakeService
        try:
            with _observability(enabled=True, public_key="pk", secret_key="sk"):
                await tools_module.query_candidate_products.ainvoke(
                    {"categories": ["medical"]}
                )
        finally:
            tools_module.async_session_scope = original_scope
            tools_module.ProductService = original_service

        span = EXPORTER.span_named("tool:query_candidate_products")
        assert span is not None
        candidate = _output_of(span)["candidates"][0]
        assert set(candidate.keys()) == {
            "id",
            "name",
            "category",
            "insurer",
            "description",
            "min_premium",
            "max_premium",
            "target_group",
            "highlights",
        }


# --- 4.2 / 4.3 检索链路埋点 ------------------------------------------------


class TestRetrieverObservability:
    """检索各子环节的观测点与条款正文的上报视图。"""

    def _retriever(self, client, reranker=None):
        return retriever_module.ParentChunkRetriever(
            _FakeVectorStore(client), reranker=reranker
        )

    async def test_recall_span_records_filter_and_hit_count(self):
        """召回观测点记录产品过滤条件与召回条数。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1")]], sparse=[[_hit(2, "乙", "p2")]]
        )

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_retriever_deps({}):
                await self._retriever(client, _FakeReranker()).retrieve("等待期", 3, 1)

        dense = EXPORTER.span_named("rag:recall_dense")
        sparse = EXPORTER.span_named("rag:recall_sparse")
        assert dense is not None and sparse is not None
        assert _output_of(dense)["product_id"] == 1
        assert _output_of(dense)["hits"] == 1
        assert _output_of(sparse)["hits"] == 1

    async def test_all_sub_stages_produce_observations(self):
        """检索链路的每个子环节都有观测点。"""
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1")]], sparse=[[_hit(2, "乙", "p2")]]
        )

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_retriever_deps({"p1": _FakeParentChunk("p1", "甲正文")}):
                await self._retriever(client, _FakeReranker()).retrieve("等待期", 3, 1)

        for name in (
            "rag:query_rewrite",
            "rag:recall_dense",
            "rag:recall_sparse",
            "rag:rrf_fusion",
            "rag:rerank",
            "rag:parent_expansion",
        ):
            assert EXPORTER.span_named(name) is not None, f"缺少观测点：{name}"

    async def test_rewrite_observation_appears_on_the_retrieval_chain(self):
        """检索链路上仍然有 `rag:query_rewrite` 观测点。

        观测点由**改写器自己**开（不再是检索器里那个只为埋点存在的包装方法），
        但它在链路视图里的位置不能变。
        """
        client = _FakeMilvusClient(dense=[[_hit(1, "甲", "p1")]], sparse=[[]])
        rewriter = rewriter_module.LLMQueryRewriter(model=_FakeRewriteModel())
        retriever = retriever_module.ParentChunkRetriever(
            _FakeVectorStore(client), reranker=_FakeReranker(), rewriter=rewriter
        )

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_retriever_deps({"p1": _FakeParentChunk("p1", "甲正文")}):
                await retriever.retrieve("等待期", 3, 1)

        span = EXPORTER.span_named("rag:query_rewrite")
        assert span is not None
        output = _output_of(span)
        assert output["query_count"] == 2  # 原查询 + 1 条改写式
        assert output["degraded"] is False
        assert output["cache_hit"] is False

    async def test_rerank_degradation_is_recorded(self):
        """精排降级时观测点记录降级事实与原因。"""
        from app.rag.exceptions import RerankUnavailableException

        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1")]], sparse=[[_hit(2, "乙", "p2")]]
        )
        reranker = _FakeReranker(
            error=RerankUnavailableException("重排服务超时")
        )

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            with _patched_retriever_deps({"p1": _FakeParentChunk("p1", "甲正文")}):
                await self._retriever(client, reranker).retrieve("等待期", 3, 1)

        span = EXPORTER.span_named("rag:rerank")
        assert span is not None
        assert _output_of(span)["degraded"] is True
        assert "重排服务超时" in _output_of(span)["reason"]

    async def test_retrieve_returns_full_content_while_observation_is_truncated(self):
        """**防静默降质**：返回给模型的正文一字不改，上报视图才截断。"""
        long_text = "条" * 5000
        client = _FakeMilvusClient(
            dense=[[_hit(1, "甲", "p1")]], sparse=[[]]
        )
        parent = _FakeParentChunk("p1", long_text)

        with _observability(
            enabled=True,
            public_key="pk",
            secret_key="sk",
            clause_content_max_chars=100,
        ):
            with _patched_retriever_deps({"p1": parent}):
                parents = await self._retriever(client, _FakeReranker()).retrieve("等待期", 3, 1)

        # 返回给模型的正文长度不变
        assert len(parents[0].content) == 5000
        # 观测点里的正文不超过上限
        span = EXPORTER.span_named("rag:parent_expansion")
        assert span is not None
        assert len(_output_of(span)["chunks"][0]["content"]) == 100


# --- 5.1 / 5.2 错误编号打通 ------------------------------------------------


class TestTraceIdWiring:
    """对外错误编号与追踪记录打通。"""

    def _client(self):
        app = FastAPI()
        register_exception_handlers(app)

        @app.get("/unexpected")
        async def unexpected():
            raise RuntimeError("boom: /app/secret/path.py")

        return Client(app, raise_server_exceptions=False)

    def test_trace_id_present_without_tracing(self):
        """无追踪记录时 trace_id 仍存在且非空。"""
        with _observability(enabled=False):
            body = self._client().get("/unexpected").json()

        assert set(body.keys()) == {"code", "message", "trace_id"}
        assert body["trace_id"]

    def test_trace_id_falls_back_without_active_observation(self):
        """REST 路径上没有活跃观测点 → 回退为本地关联 id（字段集合不变）。"""
        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            body = self._client().get("/unexpected").json()

        assert set(body.keys()) == {"code", "message", "trace_id"}
        assert body["trace_id"]

    def test_trace_id_contains_no_internal_details(self):
        """错误编号不含堆栈、路径或第三方原始报错。"""
        with _observability(enabled=False):
            trace_id = self._client().get("/unexpected").json()["trace_id"]

        assert "boom" not in trace_id
        assert "/app/" not in trace_id
        assert "Traceback" not in trace_id


class TestStreamErrorEvents:
    """流内错误事件：未预期异常带 trace_id，已分类故障不带。"""

    def _service(self, error: BaseException) -> ChatService:
        request = ChatRequest(
            thread_id="991aec9b-91db-45bc-8a0d-91ed6243a278", message="买完多久能退"
        )
        return ChatService(None, _FakeAgent(error=error), request)

    async def _events(self, service: ChatService):
        return [event async for event in service.chat_stream(7, service.chat_request)]

    async def test_unexpected_error_event_carries_trace_id(self):
        """未分类异常的错误事件带 trace_id——且就是本轮追踪记录的 id。"""
        service = self._service(RuntimeError("boom"))
        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            events = await self._events(service)

        errors = [e for e in events if e.event == "error"]
        assert len(errors) == 1
        payload = _error_body(errors[0])
        assert payload["code"] == "INTERNAL_ERROR"

        root = EXPORTER.span_named("chat")
        assert root is not None
        assert payload["trace_id"] == _trace_id_of(root)

    async def test_unexpected_error_event_falls_back_to_local_id(self):
        """无追踪记录时回退为本地关联 id，且字段集合不变。"""
        service = self._service(RuntimeError("boom"))
        with _observability(enabled=False):
            events = await self._events(service)

        payload = _error_body([e for e in events if e.event == "error"][0])
        assert set(payload.keys()) == {"code", "message", "trace_id"}
        assert payload["trace_id"]

    async def test_business_error_event_has_only_two_fields(self):
        """业务异常的错误事件只有 code 与 message。"""
        service = self._service(BusinessException("产品已下架", code="PRODUCT_OFF_SHELF"))
        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            events = await self._events(service)

        payload = _error_body([e for e in events if e.event == "error"][0])
        assert set(payload.keys()) == {"code", "message"}
        assert payload["code"] == "PRODUCT_OFF_SHELF"

    async def test_system_error_event_has_only_two_fields(self):
        """系统异常的错误事件只有 code 与 message。"""
        service = self._service(SystemException(cause=RuntimeError("db down")))
        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            events = await self._events(service)

        payload = _error_body([e for e in events if e.event == "error"][0])
        assert set(payload.keys()) == {"code", "message"}
        assert payload["code"] == "SYSTEM_ERROR"


# --- 6.2 关闭时的行为不变 --------------------------------------------------


class TestTracingDisabledBehaviour:
    """开关关闭时，链路行为、错误响应形态与日志事件名契约一字不变。"""

    def test_observe_is_noop_and_sends_no_request(self):
        """开关关闭时观测点是空操作，不产生任何观测点。"""

        @lf.observe(
            name="tool:demo",
            as_type="tool",
            output_extractor=lambda result, params: {"b": 2},
        )
        def demo():
            return "ok"

        with _observability(enabled=False):
            assert demo() == "ok"

        assert EXPORTER.span_named("tool:demo") is None

    def test_error_body_fields_unchanged_when_disabled(self):
        """开关关闭时错误响应体的字段集合不变。"""
        app = FastAPI()
        register_exception_handlers(app)

        @app.get("/unexpected")
        async def unexpected():
            raise RuntimeError("boom")

        with _observability(enabled=False):
            body = Client(app, raise_server_exceptions=False).get("/unexpected").json()

        assert set(body.keys()) == {"code", "message", "trace_id"}

    def test_existing_log_event_names_are_unchanged(self):
        """既有日志事件名契约**一个字都没改**（评测与 CI 门禁依赖它们）。"""
        assert retriever_module.EVENT_RERANK_DEGRADED == "rag_rerank_degraded"
        assert rewriter_module.EVENT_DEGRADED == "rag_query_rewrite_degraded"
        assert rewriter_module.EVENT_CACHE_HIT == "rag_query_rewrite_cache_hit"
        assert rewriter_module.EVENT_CACHE_MISS == "rag_query_rewrite_cache_miss"


# --- 8.x 采集策略与业务代码的分离（AOP）----------------------------------


class TestExtractorIsolation:
    """提取器是横切逻辑：失败不连累业务，关闭时根本不执行。"""

    def test_extractor_failure_does_not_break_business(self):
        """入参提取器抛异常 → 业务照常返回结果。"""
        calls: list[dict] = []

        def exploding_input(params):
            calls.append(params)
            raise RuntimeError("采集炸了")

        @lf.observe(name="tool:exploding", input_extractor=exploding_input)
        def demo(a):
            return a * 2

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            assert demo(21) == 42

        assert calls, "提取器应当被调用过（它确实炸了，但业务没受影响）"

    def test_output_extractor_failure_does_not_break_business(self):
        """出参提取器抛异常 → 业务照常返回结果。"""

        def exploding_output(result, params):
            raise RuntimeError("采集炸了")

        @lf.observe(name="tool:exploding", output_extractor=exploding_output)
        def demo(a):
            return a + 1

        with _observability(enabled=True, public_key="pk", secret_key="sk"):
            assert demo(1) == 2

    def test_extractors_do_not_run_when_tracing_disabled(self):
        """追踪关闭时提取器**根本不执行**——连参数绑定都不做。

        这是「关闭时零开销」的关键：采集逻辑不是「先算好再丢掉」，
        而是从头到尾没跑过。
        """
        calls: list[dict] = []

        def counting_input(params):
            calls.append(params)
            return {"a": 1}

        def counting_output(result, params):
            calls.append(params)
            return {"b": 2}

        @lf.observe(
            name="tool:counting",
            input_extractor=counting_input,
            output_extractor=counting_output,
        )
        def demo(a):
            return a

        with _observability(enabled=False):
            assert demo(1) == 1

        assert calls == [], "追踪关闭时提取器一次都不该执行"

    def test_business_modules_never_write_observations(self):
        """业务代码里**一行**写观测点的调用都没有，封装层也不导出这样的入口。

        观测是横切关注面：业务函数只声明观测点（装饰器），采集什么由
        `app/observability/` 下的提取器决定。业务代码里再写一次
        `update_current_span(...)` 之类的手动埋点，横切逻辑就又漏回业务层了。
        """
        import ast
        import pathlib

        # 封装层不提供「手动写观测点」的入口——业务代码在结构上就拿不到
        assert not hasattr(lf, "update_observation")
        assert "update_observation" not in lf.__all__

        forbidden = {"update_observation", "update_current_span", "propagate_trace_attributes"}

        root = pathlib.Path(__file__).resolve().parents[1]
        business_files = (
            "app/rag/retriever.py",
            "app/rag/rewriter.py",
            "app/rag/fusion.py",
            "app/agents/tools.py",
            "app/agents/intent_router.py",
            "app/modules/chat/service.py",
        )

        offenders: list[str] = []
        for relative in business_files:
            tree = ast.parse((root / relative).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                target = node.func
                if isinstance(target, ast.Name) and target.id in forbidden:
                    offenders.append(f"{relative}:{node.lineno}")
                if isinstance(target, ast.Attribute) and target.attr in forbidden:
                    offenders.append(f"{relative}:{node.lineno}")

        assert offenders == [], f"业务代码里出现了观测调用：{offenders}"


# --- 7.6 最小侵入（D14）----------------------------------------------------


def _observed_functions() -> dict[str, list[str]]:
    """扫描业务文件，列出挂了 `@observe` 的函数。

    用 **AST** 扫而不是 grep——grep 会被 docstring 里的示例代码骗到
    （`app/infra/langfuse.py` 的模块 docstring 里就有一段 `@observe` 示例）。
    """
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    files = (
        "app/modules/chat/service.py",
        "app/agents/intent_router.py",
        "app/agents/tools.py",
        "app/rag/rewriter.py",
        "app/rag/retriever.py",
        "app/rag/fusion.py",
    )

    def has_observe(node: Any) -> bool:
        for decorator in node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator
            if isinstance(target, ast.Name) and target.id == "observe":
                return True
        return False

    result: dict[str, list[str]] = {}
    for relative in files:
        tree = ast.parse((root / relative).read_text(encoding="utf-8"))
        parents = {
            child: parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        names: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not has_observe(node):
                continue
            parent = parents.get(node)
            if isinstance(parent, ast.ClassDef):
                names.append(f"{parent.name}.{node.name}")
            else:
                names.append(node.name)
        result[relative] = sorted(names)
    return result


class TestObservationPlacement:
    """观测点 MUST 挂在**业务链路本来就会调用**的既有函数上（D14）。

    这张表就是 design.md 的「落位表」。多出一个观测点，就意味着有人为了
    埋点新写了一个业务函数——那是最容易在半年后变成「没人敢删」的死代码。
    """

    EXPECTED = {
        "app/modules/chat/service.py": ["ChatService.chat_stream"],
        "app/agents/intent_router.py": ["IntentRouter.route"],
        "app/agents/tools.py": [
            "query_candidate_products",
            "retrieve_insurance_clause",
            "save_insurance_plan",
        ],
        "app/rag/rewriter.py": [
            "LLMQueryRewriter.rewrite",
            "NullQueryRewriter.rewrite",
        ],
        "app/rag/retriever.py": [
            "ParentChunkRetriever._expand_parents",
            "ParentChunkRetriever._rerank",
            "ParentChunkRetriever._search_dense",
            "ParentChunkRetriever._search_sparse",
        ],
        "app/rag/fusion.py": ["rrf_fuse"],
    }

    def test_observed_functions_match_the_design_table(self):
        """逐个列出 @observe 所在的函数——与落位表逐字一致。"""
        assert _observed_functions() == self.EXPECTED

    def test_no_wrapper_methods_exist_only_for_tracing(self):
        """检索器里不再有「只为埋点而存在」的包装方法。"""
        for name in ("_rewrite", "_fuse", "_recall_dense", "_recall_sparse"):
            assert not hasattr(retriever_module.ParentChunkRetriever, name), (
                f"ParentChunkRetriever.{name} 是只为埋点存在的包装方法，"
                "观测点应该挂在既有函数上"
            )

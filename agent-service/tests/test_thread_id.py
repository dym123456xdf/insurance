"""会话 ID（thread_id）类型契约的单元测试。

会话记忆层（LangGraph / Checkpointer）的 `thread_id` 契约是**字符串**——
它是 checkpoint 表 `thread_id` 列（TEXT）的主键。把 `uuid.UUID` 对象传进去，
SQL 层会变成 `text = uuid` 直接 500，序列化时还会刷
`PydanticSerializationUnexpectedValue` 告警。

覆盖四件事：
1. `normalize_thread_id` / `thread_config` 的等价类与异常路径；
2. 对话入口交给会话记忆层的 `thread_id` 运行时类型必须是 `str`；
3. 历史查询 / 历史删除与对话写入用的是**同一个**规范键；
4. 跑一轮对话不产生 `PydanticSerializationUnexpectedValue` 序列化告警。

运行方式：
    pytest 可用： .venv/bin/python -m pytest tests/test_thread_id.py -v
    pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib test_thread_id
"""

import asyncio
import warnings
from uuid import UUID

from pydantic import BaseModel

from app.common.thread_id import normalize_thread_id, thread_config
from app.modules.chat.schema import ChatRequest
from app.modules.chat.service import ChatService
from app.modules.chat_thread.exceptions import ChatThreadNotFoundException
from app.modules.chat_thread.models import ChatThread
from app.modules.chat_thread.service import ChatThreadService

# 同一个 UUID 的四种书写变体：规范形式 / 全大写 / 带花括号 / 带 urn 前缀
CANONICAL = "991aec9b-91db-45bc-8a0d-91ed6243a278"
UPPERCASE = "991AEC9B-91DB-45BC-8A0D-91ED6243A278"
BRACED = "{991aec9b-91db-45bc-8a0d-91ed6243a278}"
URN = "urn:uuid:991aec9b-91db-45bc-8a0d-91ed6243a278"


class _ThreadIdCarrier(BaseModel):
    """模拟下游"把 thread_id 放进一个声明为 str 的 pydantic 模型"这件事。

    这正是 `PydanticSerializationUnexpectedValue` 的产生现场：
    模型声明 `thread_id: str`，实际拿到 `UUID` 对象，序列化时告警
    （`Expected 'str' - ... [field_name='thread_id', input_type=UUID]`）。

    用 `model_construct` 绕过校验，模拟上游"信任输入、事后才序列化"的链路——
    否则 pydantic 会在构造时就直接抛 ValidationError，轮不到序列化告警。
    """

    thread_id: str


def _serialize_thread_id(thread_id) -> None:
    """模拟下游序列化会话 ID（会触发告警的那一步）。"""
    _ThreadIdCarrier.model_construct(thread_id=thread_id).model_dump()


# --------------------------------------------------------------------------
# 假实现
# --------------------------------------------------------------------------


class _FakeCheckpointer:
    """假 Checkpointer：记录被调用的键。"""

    def __init__(self):
        self.deleted_thread_ids: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted_thread_ids.append(thread_id)


class _FakeStateSnapshot:
    """假状态快照（`aget_state` 的返回值）。"""

    def __init__(self, values: dict):
        self.values = values


class _FakeHistoryAgent:
    """假 Agent（会话历史入口用）：记录 config、提供 checkpointer。"""

    def __init__(self, checkpointer: _FakeCheckpointer, values: dict | None = None):
        self.checkpointer = checkpointer
        self._values = values or {}
        self.state_configs: list[dict] = []

    async def aget_state(self, config: dict) -> _FakeStateSnapshot:
        self.state_configs.append(config)
        return _FakeStateSnapshot(self._values)


class _RecordingAgent:
    """假 Agent（对话入口用）：记录收到的 config，并模拟下游序列化。"""

    def __init__(self):
        self.configs: list[dict] = []
        self.checkpointer = _FakeCheckpointer()

    async def astream_events(self, payload, config, context=None, version=None):
        self.configs.append(config)
        # 下游把 thread_id 塞进声明 str 的模型里序列化——类型不对就会在这里告警
        _serialize_thread_id(config["configurable"]["thread_id"])
        return _empty_stream()


async def _empty_stream():
    """空的异步事件流。"""
    if False:  # pragma: no cover - 只是让函数成为异步生成器
        yield None


class _FakeRepository:
    """假仓储：记录查询用的 ID，不碰数据库。"""

    def __init__(self, chat_thread: ChatThread | None):
        self.chat_thread = chat_thread
        self.queried_ids: list[UUID] = []
        self.deleted: list[ChatThread] = []

    async def required_owner(self, user_id: int, id: UUID):
        self.queried_ids.append(id)
        return self.chat_thread

    async def delete(self, chat_thread: ChatThread) -> None:
        self.deleted.append(chat_thread)


class _FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeSession:
    """假 Session：只提供 `begin()` 这个异步上下文管理器。"""

    def begin(self):
        return _FakeTransaction()


def _build_chat_service(agent: _RecordingAgent) -> tuple[ChatService, _FakeRepository]:
    """造一个 ChatService，仓储换成假实现。"""
    service = ChatService(session=None, agent=agent)
    repository = _FakeRepository(chat_thread=ChatThread(user_id=1, title="测试会话"))
    service.repository = repository
    return service, repository


def _build_thread_service(
    agent: _FakeHistoryAgent,
) -> tuple[ChatThreadService, _FakeRepository]:
    """造一个 ChatThreadService，仓储换成假实现。"""
    service = ChatThreadService(session=_FakeSession(), agent=agent)
    repository = _FakeRepository(chat_thread=ChatThread(user_id=1, title="测试会话"))
    service.repository = repository
    return service, repository


def _drain(stream) -> None:
    """把 chat_stream 的异步生成器跑完（同步入口）。"""

    async def _run():
        async for _event in stream:
            pass

    asyncio.run(_run())


# --------------------------------------------------------------------------
# 1.3：归一函数的等价类与异常路径
# --------------------------------------------------------------------------


class TestNormalizeThreadId:
    """会话 ID 归一：书写变体 → 同一个规范字符串。"""

    def test_lowercase_standard_form_is_unchanged(self):
        """规范小写形式原样返回。"""
        assert normalize_thread_id(CANONICAL) == CANONICAL

    def test_uppercase_is_normalized_to_lowercase(self):
        """大写形式归一为小写。"""
        assert normalize_thread_id(UPPERCASE) == CANONICAL

    def test_braced_form_is_normalized_to_lowercase(self):
        """带 `{}` 的形式归一为小写。"""
        assert normalize_thread_id(BRACED) == CANONICAL

    def test_hyphenated_standard_form_is_unchanged(self):
        """带连字符的标准形式原样返回。"""
        assert normalize_thread_id(CANONICAL) == "991aec9b-91db-45bc-8a0d-91ed6243a278"

    def test_urn_prefixed_form_is_normalized(self):
        """带 `urn:uuid:` 前缀的形式归一为小写。"""
        assert normalize_thread_id(URN) == CANONICAL

    def test_uuid_object_is_accepted(self):
        """UUID 对象入参 → 规范字符串。"""
        assert normalize_thread_id(UUID(CANONICAL)) == CANONICAL

    def test_invalid_string_raises_value_error(self):
        """非法字符串抛 ValueError（由调用方决定怎么处理）。"""
        try:
            normalize_thread_id("not-a-uuid")
        except ValueError:
            pass
        else:
            raise AssertionError("非法会话 ID 应当抛 ValueError")

    def test_all_variants_produce_identical_string(self):
        """同一个 UUID 的各种写法归一后完全相同。"""
        variants = [CANONICAL, UPPERCASE, BRACED, URN, UUID(CANONICAL)]
        normalized = {normalize_thread_id(v) for v in variants}
        assert len(normalized) == 1
        assert normalized.pop() == CANONICAL


class TestThreadConfig:
    """会话记忆配置：`thread_id` 永远是字符串。"""

    def test_thread_id_in_config_is_str(self):
        """配置里的 thread_id 运行时类型是 str（不是 UUID）。"""
        config = thread_config(UUID(UPPERCASE))
        thread_id = config["configurable"]["thread_id"]
        assert type(thread_id) is str
        assert not isinstance(thread_id, UUID)
        assert thread_id == CANONICAL

    def test_config_accepts_string_input(self):
        """字符串入参也能构造配置。"""
        config = thread_config(UPPERCASE)
        assert config == {"configurable": {"thread_id": CANONICAL}}

    def test_invalid_input_raises_value_error(self):
        """非法 ID 不会静默变成一个"看起来能用"的键。"""
        try:
            thread_config("not-a-uuid")
        except ValueError:
            pass
        else:
            raise AssertionError("非法会话 ID 应当抛 ValueError")


# --------------------------------------------------------------------------
# 2.2：对话入口交给会话记忆层的 thread_id 必须是 str
# --------------------------------------------------------------------------


class TestChatServiceThreadId:
    """对话入口（SSE 流式对话）的会话 ID 类型契约。"""

    def test_agent_receives_str_thread_id(self):
        """假 Agent 收到的 config 里，thread_id 是 str 且等于 str(thread_id)。"""
        agent = _RecordingAgent()
        service, _repository = _build_chat_service(agent)

        thread_id = UUID(CANONICAL)
        request = ChatRequest(thread_id=thread_id, message="你好")
        _drain(service.chat_stream(user_id=1, request=request))

        assert len(agent.configs) == 1
        received = agent.configs[0]["configurable"]["thread_id"]
        assert type(received) is str
        assert not isinstance(received, UUID)
        assert received == str(thread_id)


# --------------------------------------------------------------------------
# 3.1 / 3.2 / 3.3 / 3.5：历史入口与对话写入用同一个键
# --------------------------------------------------------------------------


class TestChatThreadServiceCanonicalKey:
    """历史查询 / 历史删除 / 对话写入必须落在同一个会话记录上。"""

    def test_history_and_delete_use_same_canonical_key(self):
        """大写形式的 ID：查询与删除传给 Checkpointer 的键完全相同，且是规范小写。"""
        agent = _FakeHistoryAgent(checkpointer=_FakeCheckpointer())
        service, _repository = _build_thread_service(agent)

        asyncio.run(service.get_chat_history(user_id=1, thread_id=UPPERCASE))
        asyncio.run(service.remove(user_id=1, id=UPPERCASE))

        history_key = agent.state_configs[0]["configurable"]["thread_id"]
        delete_key = agent.checkpointer.deleted_thread_ids[0]

        assert history_key == CANONICAL
        assert delete_key == CANONICAL
        assert history_key == delete_key
        assert type(history_key) is str
        assert type(delete_key) is str

    def test_history_config_uses_thread_config_shape(self):
        """历史查询用的是 thread_config 构造出来的配置。"""
        agent = _FakeHistoryAgent(checkpointer=_FakeCheckpointer())
        service, _repository = _build_thread_service(agent)

        asyncio.run(service.get_chat_history(user_id=1, thread_id=BRACED))

        config = agent.state_configs[0]
        assert set(config) == {"configurable"}
        assert set(config["configurable"]) == {"thread_id"}

    def test_history_response_thread_id_contract_unchanged(self):
        """HTTP 响应体契约不变：`thread_id` 仍是 UUID。"""
        agent = _FakeHistoryAgent(checkpointer=_FakeCheckpointer())
        service, _repository = _build_thread_service(agent)

        response = asyncio.run(service.get_chat_history(user_id=1, thread_id=CANONICAL))

        assert response.thread_id == UUID(CANONICAL)
        assert isinstance(response.thread_id, UUID)

    def test_invalid_thread_id_raises_chat_thread_not_found(self):
        """非法 ID 按"会话不存在"处理（业务异常），不是 ValueError、更不是 500。"""
        agent = _FakeHistoryAgent(checkpointer=_FakeCheckpointer())
        service, _repository = _build_thread_service(agent)

        try:
            asyncio.run(service.get_chat_history(user_id=1, thread_id="not-a-uuid"))
        except ChatThreadNotFoundException:
            pass
        except ValueError as e:
            raise AssertionError(f"非法 ID 不应退化成 ValueError：{e}")
        else:
            raise AssertionError("非法 ID 应当抛 ChatThreadNotFoundException")

    def test_delete_uses_thread_id_str_not_raw_url_string(self):
        """删除走的是规范 ID，不是 URL 里的原始字符串。"""
        agent = _FakeHistoryAgent(checkpointer=_FakeCheckpointer())
        service, _repository = _build_thread_service(agent)

        asyncio.run(service.remove(user_id=1, id=UPPERCASE))

        assert agent.checkpointer.deleted_thread_ids == [CANONICAL]


# --------------------------------------------------------------------------
# 4.1：无序列化告警回归
# --------------------------------------------------------------------------


class TestNoSerializationWarning:
    """会话 ID 类型不符不得产生序列化告警。"""

    def test_chat_stream_produces_no_serialization_warning(self):
        """跑一轮对话，捕获到的告警里不得出现序列化告警。"""
        agent = _RecordingAgent()
        service, _repository = _build_chat_service(agent)

        request = ChatRequest(thread_id=UUID(CANONICAL), message="你好")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _drain(service.chat_stream(user_id=1, request=request))

        for record in caught:
            message = str(record.message)
            assert "PydanticSerializationUnexpectedValue" not in message, message
            assert "field_name='thread_id'" not in message, message

    def test_uuid_thread_id_would_trigger_serialization_warning(self):
        """反向对照：UUID 对象确实会触发那条告警。

        证明上一条断言不是"空跑"——如果有人把 config 里的 thread_id 改回
        UUID 对象，这条用例会立刻红。
        """
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            _serialize_thread_id(UUID(CANONICAL))

        messages = [str(record.message) for record in caught]
        assert any("PydanticSerializationUnexpectedValue" in m for m in messages)
        assert any("field_name='thread_id'" in m for m in messages)

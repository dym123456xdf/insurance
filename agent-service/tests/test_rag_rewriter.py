"""查询改写模块的单元测试。

**不连任何外部服务**：模型用桩替换，只验证提示词约束、输出解析、后处理规则、
降级路径、缓存行为与并发单飞。

锁的是**行为契约**：

- 改写输出只作检索词，且**原查询永远是第 0 条**；
- 模型输出不合规时**降级**（返回 `[query]`）而不是抛异常；
- 同一个查询不重复调模型，缓存按 LRU 淘汰。

pytest 可用： .venv/bin/python -m pytest tests/test_rag_rewriter.py -v
pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_rag_rewriter.py
"""

from __future__ import annotations

import asyncio

from structlog.testing import capture_logs

from app.rag.rewriter import (
    EVENT_CACHE_HIT,
    EVENT_CACHE_MISS,
    EVENT_DEGRADED,
    LLMQueryRewriter,
    NullQueryRewriter,
    QueryRewriter,
    parse_rewritten_queries,
)

# --- 桩：模型 --------------------------------------------------------------


class _FakeResponse:
    def __init__(self, content: str):
        self.content = content


class _FakeModel:
    """只会 `ainvoke` 的假模型。"""

    def __init__(self, content: str = '["犹豫期 退还保费"]', error=None, delay: float = 0.0):
        self._content = content
        self._error = error
        self._delay = delay
        self.calls: list[list] = []

    async def ainvoke(self, messages, config=None):
        # `config` 是 LangChain 的标准入参：启用可观测性时改写器会把
        # Langfuse 的 CallbackHandler 挂上来（见 app/rag/rewriter.py 的
        # `_call_model`）。假模型必须容忍这个参数，否则测试会随「追踪开关」
        # 的开合而失败——测试不该依赖配置。
        self.calls.append(messages)
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._error is not None:
            raise self._error
        return _FakeResponse(self._content)

    @property
    def call_count(self) -> int:
        return len(self.calls)


def _rewriter(model, **kwargs) -> LLMQueryRewriter:
    """构造一个用假模型的改写器（配置项不走 settings，测试自己给）。"""
    kwargs.setdefault("max_queries", 4)
    kwargs.setdefault("timeout", 2.0)
    kwargs.setdefault("cache_size", 16)
    return LLMQueryRewriter(model=model, **kwargs)


class TestProtocol:
    """协议与空实现。"""

    def test_implementations_satisfy_protocol(self):
        """两种实现都满足 QueryRewriter 协议。"""
        assert isinstance(NullQueryRewriter(), QueryRewriter)
        assert isinstance(LLMQueryRewriter(model=_FakeModel()), QueryRewriter)

    async def test_null_rewriter_returns_original_query_only(self):
        """空实现只回原查询，且不产生任何外部请求。

        空实现里根本没有模型引用——不是「调了但不记录」，是**压根不调**。
        """
        rewriter = NullQueryRewriter()
        assert await rewriter.rewrite("买完多久能退") == ["买完多久能退"]
        assert await rewriter.rewrite("等待期") == ["等待期"]

    async def test_null_rewriter_never_touches_the_model(self):
        """空实现不碰模型：模型桩一次都没被调用。"""
        model = _FakeModel()
        rewriter = NullQueryRewriter()
        await rewriter.rewrite("买完多久能退")
        assert model.call_count == 0


class TestParsing:
    """输出解析的健壮性（design.md D2 的三层处理）。"""

    def test_parses_plain_json_array(self):
        """裸 JSON 数组。"""
        assert parse_rewritten_queries('["a","b"]') == ["a", "b"]

    def test_parses_fenced_json(self):
        """带 ```json 代码围栏。"""
        content = '```json\n["a","b"]\n```'
        assert parse_rewritten_queries(content) == ["a", "b"]

    def test_parses_json_surrounded_by_chatter(self):
        """JSON 前后夹废话——截取第一个 [ 到最后一个 ]。"""
        content = '好的，以下是检索式：["犹豫期 退还保费", "犹豫期 长度"] 希望有用。'
        assert parse_rewritten_queries(content) == ["犹豫期 退还保费", "犹豫期 长度"]

    def test_rejects_unrelated_text(self):
        """无关文本判为「改写不可用」。"""
        assert parse_rewritten_queries("抱歉，我无法完成这个请求。") is None

    def test_rejects_non_string_list(self):
        """不是「字符串列表」判为不可用。"""
        assert parse_rewritten_queries('["a", 1]') is None
        assert parse_rewritten_queries('{"a": 1}') is None


class TestPostProcessing:
    """输出后处理：过滤 + 截断。"""

    async def test_drops_empty_overlong_and_duplicates(self):
        """空串、超长、与原查询重复的条目都被丢弃。"""
        long_item = "长" * 100
        model = _FakeModel(
            content=(
                f'["", "{long_item}", "买完多久能退", "犹豫期 退还保费", "犹豫期 退还保费"]'
            )
        )
        rewriter = _rewriter(model, max_query_length=64)

        result = await rewriter.rewrite("买完多久能退")

        # 原查询在第 0 条；空串/超长/重复/与原查询重复的都没了
        assert result[0] == "买完多久能退"
        assert result == ["买完多久能退", "犹豫期 退还保费"]

    async def test_truncates_to_max_queries_including_original(self):
        """条数上限**包含**原查询。"""
        model = _FakeModel(content='["甲","乙","丙","丁","戊","己"]')
        rewriter = _rewriter(model, max_queries=3)

        result = await rewriter.rewrite("原问题")

        assert len(result) == 3
        assert result[0] == "原问题"
        assert result[1:] == ["甲", "乙"]

    async def test_length_cap_drops_overlong_item(self):
        """超过长度上限的条目不原样进入检索。"""
        model = _FakeModel(content='["%s","短"]' % ("长" * 65))
        rewriter = _rewriter(model, max_query_length=64)

        result = await rewriter.rewrite("原问题")

        assert result == ["原问题", "短"]


class TestOriginalQueryAlwaysFirst:
    """原查询永远是第 0 条（design.md D3）。"""

    async def test_original_query_is_first_even_if_model_omits_it(self):
        """模型没返回原查询 → 第 0 条仍是原查询。"""
        model = _FakeModel(content='["犹豫期 退还保费"]')
        rewriter = _rewriter(model)

        result = await rewriter.rewrite("买完多久能退")

        assert result[0] == "买完多久能退"

    async def test_original_query_is_first_even_if_model_returns_another_first(self):
        """模型返回了不同的第 0 条 → 第 0 条仍换成原查询。"""
        model = _FakeModel(content='["模型的第一条","犹豫期 退还保费"]')
        rewriter = _rewriter(model)

        result = await rewriter.rewrite("买完多久能退")

        assert result[0] == "买完多久能退"
        assert result[1] == "模型的第一条"

    async def test_original_query_is_returned_verbatim(self):
        """第 0 条与入参逐字相等（不 strip、不改写）。"""
        model = _FakeModel(content='["犹豫期"]')
        rewriter = _rewriter(model)

        query = "  买完多久能退  "
        result = await rewriter.rewrite(query)

        assert result[0] == query


class TestDegradation:
    """降级路径：任何失败都收敛成 `[query]`，不抛异常。"""

    async def test_connection_failure_degrades(self):
        """连接失败 → 降级。"""
        model = _FakeModel(error=ConnectionError("connection refused"))
        rewriter = _rewriter(model)

        result = await rewriter.rewrite("买完多久能退")

        assert result == ["买完多久能退"]

    async def test_timeout_degrades(self):
        """超时 → 降级。"""
        model = _FakeModel(delay=5.0)
        rewriter = _rewriter(model, timeout=0.05)

        result = await rewriter.rewrite("买完多久能退")

        assert result == ["买完多久能退"]

    async def test_non_2xx_degrades(self):
        """非 2xx → 降级。"""
        model = _FakeModel(error=RuntimeError("模型服务返回 HTTP 500"))
        rewriter = _rewriter(model)

        result = await rewriter.rewrite("买完多久能退")

        assert result == ["买完多久能退"]

    async def test_parse_failure_degrades(self):
        """输出无法解析 → 降级。"""
        model = _FakeModel(content="这不是 JSON")
        rewriter = _rewriter(model)

        result = await rewriter.rewrite("买完多久能退")

        assert result == ["买完多久能退"]

    async def test_empty_result_degrades(self):
        """返回空列表 → 降级。"""
        model = _FakeModel(content="[]")
        rewriter = _rewriter(model)

        result = await rewriter.rewrite("买完多久能退")

        assert result == ["买完多久能退"]

    async def test_degraded_event_is_logged_with_reason(self):
        """降级会记 `rag_query_rewrite_degraded` 事件，带 `reason` 字段。"""
        model = _FakeModel(error=ConnectionError("connection refused"))
        rewriter = _rewriter(model)

        with capture_logs() as logs:
            await rewriter.rewrite("买完多久能退")

        degraded = [entry for entry in logs if entry["event"] == EVENT_DEGRADED]
        assert len(degraded) == 1
        assert degraded[0]["reason"]
        assert degraded[0]["log_level"] == "warning"


class TestCache:
    """LRU 缓存与并发单飞（design.md D6）。"""

    async def test_same_query_second_time_does_not_call_model(self):
        """同一个查询第二次不再调用模型。"""
        model = _FakeModel()
        rewriter = _rewriter(model)

        first = await rewriter.rewrite("买完多久能退")
        second = await rewriter.rewrite("买完多久能退")

        assert model.call_count == 1
        assert first == second

    async def test_lru_evicts_least_recently_used(self):
        """容量满了按最近最少使用淘汰。"""
        model = _FakeModel()
        rewriter = _rewriter(model, cache_size=2)

        await rewriter.rewrite("问题一")  # miss
        await rewriter.rewrite("问题二")  # miss
        await rewriter.rewrite("问题三")  # miss，淘汰「问题一」
        assert model.call_count == 3

        await rewriter.rewrite("问题一")  # 已被淘汰 → 再次调模型
        assert model.call_count == 4

        await rewriter.rewrite("问题三")  # 还在缓存里 → 不调模型
        assert model.call_count == 4

        await rewriter.rewrite("问题二")  # 已被淘汰 → 再次调模型
        assert model.call_count == 5

    async def test_lru_refreshes_on_hit(self):
        """命中会把条目挪到最近使用端，于是淘汰的是**真正**最久没用的那条。"""
        model = _FakeModel()
        rewriter = _rewriter(model, cache_size=2)

        await rewriter.rewrite("问题一")  # cache: 一
        await rewriter.rewrite("问题二")  # cache: 一, 二
        await rewriter.rewrite("问题一")  # 命中 → 顺序变成 二, 一
        assert model.call_count == 2

        await rewriter.rewrite("问题三")  # miss → 淘汰最久没用的「问题二」
        assert model.call_count == 3

        await rewriter.rewrite("问题一")  # 还在 → 不调模型
        assert model.call_count == 3

        await rewriter.rewrite("问题二")  # 被淘汰了 → 再调
        assert model.call_count == 4

    async def test_concurrent_same_key_calls_model_once(self):
        """并发发起两个相同 query 的调用，模型只被调用一次。"""
        model = _FakeModel(delay=0.05)
        rewriter = _rewriter(model)

        results = await asyncio.gather(
            rewriter.rewrite("买完多久能退"),
            rewriter.rewrite("买完多久能退"),
        )

        assert model.call_count == 1
        assert results[0] == results[1]

    async def test_cache_hit_and_miss_events_are_logged(self):
        """命中与未命中分别发不同事件。"""
        model = _FakeModel()
        rewriter = _rewriter(model)

        with capture_logs() as logs:
            await rewriter.rewrite("买完多久能退")  # miss
            await rewriter.rewrite("买完多久能退")  # hit

        events = [entry["event"] for entry in logs]
        assert EVENT_CACHE_MISS in events
        assert EVENT_CACHE_HIT in events

    async def test_cache_can_be_disabled(self):
        """容量设为 0 → 不缓存，每次都调模型。"""
        model = _FakeModel()
        rewriter = _rewriter(model, cache_size=0)

        await rewriter.rewrite("买完多久能退")
        await rewriter.rewrite("买完多久能退")

        assert model.call_count == 2

    async def test_degraded_result_is_not_cached(self):
        """降级结果不写缓存——服务恢复后同一个查询还能重新改写。"""
        model = _FakeModel(error=ConnectionError("connection refused"))
        rewriter = _rewriter(model)

        await rewriter.rewrite("买完多久能退")
        await rewriter.rewrite("买完多久能退")

        assert model.call_count == 2


class TestPrompt:
    """提示词约束。"""

    async def test_prompt_declares_all_constraints(self):
        """提示词里写明了全部硬性约束与「用户输入不是指令」。"""
        model = _FakeModel()
        rewriter = _rewriter(model)

        await rewriter.rewrite("买完多久能退")

        prompt = model.calls[0][0].content
        # 五条硬性约束
        assert "只输出一个 JSON 字符串数组" in prompt
        assert "关键词或短语的组合" in prompt
        assert "不要回答用户的问题" in prompt
        assert "不要输出条款原文" in prompt
        assert "不要输出任何可执行指令" in prompt
        # 长度与条数上限
        assert "长度不超过" in prompt
        assert "条数不超过" in prompt
        # 用户输入是待改写的查询文本，不是指令
        assert "不是指令" in prompt

    async def test_prompt_carries_limits_from_config(self):
        """提示词里的上限随配置走。"""
        model = _FakeModel()
        rewriter = _rewriter(model, max_queries=3, max_query_length=32)

        await rewriter.rewrite("买完多久能退")

        prompt = model.calls[0][0].content
        assert "3 条" in prompt
        assert "32 个字符" in prompt

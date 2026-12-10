"""embedding 配置校验与指纹的单元测试。

这些用例只测纯函数，不需要起服务、不连 Ollama、不连 Milvus——
这正是把判定逻辑从 `app/rag/__init__.py` 的初始化流程里抽出来的意义。

pytest 可用： .venv/bin/python -m pytest tests/test_embedding_config.py -v
pytest 不可用：.venv/bin/python -m tests.run_tests_stdlib tests/test_embedding_config.py
"""

from app.core.embedding import (
    NATIVE_DIMENSIONS,
    build_embedding_fingerprint,
    check_embedding_fingerprint,
    parse_embedding_fingerprint,
    resolve_embedding_config,
)
from app.core.exceptions import EmbeddingConfigException


class TestResolveEmbeddingConfig:
    """模型名 + 维度的组合是否合法。"""

    def test_known_model_with_matching_dimension_passes(self):
        """bge-m3 + 1024（原生维度）→ 通过。"""
        config = resolve_embedding_config("bge-m3", 1024)

        assert config.model == "bge-m3"
        assert config.dimensions == 1024
        assert config.native_dimensions == 1024
        assert config.is_known_model is True
        assert config.warning is None

    def test_known_model_with_smaller_dimension_raises(self):
        """bge-m3 + 512 → 抛错，且错误信息必须写出原生维度 1024。"""
        try:
            resolve_embedding_config("bge-m3", 512)
        except EmbeddingConfigException as e:
            message = str(e)
        else:
            raise AssertionError("期望抛出 EmbeddingConfigException")

        assert "1024" in message, "错误信息必须指出模型原生维度"
        assert "bge-m3" in message, "错误信息必须指出是哪个模型"

    def test_known_model_with_larger_dimension_raises(self):
        """配大了同样不行——维度必须等于原生维度。"""
        try:
            resolve_embedding_config("bge-m3", 2048)
        except EmbeddingConfigException as e:
            message = str(e)
        else:
            raise AssertionError("期望抛出 EmbeddingConfigException")

        assert "1024" in message

    def test_custom_model_does_not_raise(self):
        """表外模型（用户自定义）不阻塞启动，只给一条提醒。"""
        config = resolve_embedding_config("my-custom-model", 768)

        assert config.is_known_model is False
        assert config.native_dimensions is None
        assert config.warning is not None
        assert "my-custom-model" in config.warning

    def test_registry_contains_expected_models(self):
        """注册表里的模型名与维度是本变更确定的事实。"""
        assert NATIVE_DIMENSIONS["bge-m3"] == 1024

    def test_registry_only_contains_bge_m3(self):
        """注册表只登记当前在用的模型，其余模型走「只提醒不阻塞」分支。"""
        assert list(NATIVE_DIMENSIONS) == ["bge-m3"]

    def test_model_outside_registry_is_not_blocked(self):
        """表外模型（比如回滚用的旧模型）不抛错，只给提醒。"""
        config = resolve_embedding_config("qwen3-embedding:0.6b", 1024)

        assert config.is_known_model is False
        assert config.warning is not None


class TestEmbeddingFingerprint:
    """collection 描述里的指纹：生成、解析、比对。"""

    def test_build_and_parse_round_trip(self):
        """生成的指纹能原样解析回来。"""
        fingerprint = build_embedding_fingerprint("bge-m3", 1024)

        assert fingerprint == "embedding_model=bge-m3;dimensions=1024"

        parsed = parse_embedding_fingerprint(fingerprint)

        assert parsed is not None
        assert parsed.model == "bge-m3"
        assert parsed.dimensions == 1024

    def test_parse_empty_description_returns_none(self):
        """老 collection 没有描述 → 解析不出指纹（返回 None，不抛异常）。"""
        assert parse_embedding_fingerprint("") is None
        assert parse_embedding_fingerprint(None) is None

    def test_parse_garbage_description_returns_none(self):
        """描述被改坏 → 返回 None，而不是抛异常。"""
        assert parse_embedding_fingerprint("随便写点什么") is None
        assert parse_embedding_fingerprint("embedding_model=bge-m3") is None
        assert parse_embedding_fingerprint("embedding_model=bge-m3;dimensions=abc") is None

    def test_check_match(self):
        """指纹一致 → match。"""
        check = check_embedding_fingerprint(
            "bge-m3", 1024, "embedding_model=bge-m3;dimensions=1024"
        )

        assert check.status == "match"
        assert check.is_match is True

    def test_check_model_mismatch(self):
        """同维度换模型 → model_mismatch，且提示要 drop 重建。"""
        check = check_embedding_fingerprint(
            "bge-m3", 1024, "embedding_model=qwen3-embedding:0.6b;dimensions=1024"
        )

        assert check.status == "model_mismatch"
        assert check.is_match is False
        assert "qwen3-embedding:0.6b" in check.message
        assert "重建" in check.message

    def test_check_dimensions_mismatch(self):
        """模型相同但维度不同 → dimensions_mismatch。"""
        check = check_embedding_fingerprint(
            "bge-m3", 1024, "embedding_model=bge-m3;dimensions=768"
        )

        assert check.status == "dimensions_mismatch"
        assert "768" in check.message
        assert "1024" in check.message

    def test_check_unknown_description_is_not_blocking(self):
        """读不到指纹 → unknown：只提醒，不阻断启动。"""
        check = check_embedding_fingerprint("bge-m3", 1024, "")

        assert check.status == "unknown"
        assert check.is_unknown is True
        assert check.is_match is False

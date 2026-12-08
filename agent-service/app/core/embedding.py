"""Embedding 模型配置校验与向量库指纹。

**为什么单独一个模块**：两处都要用，且都只需要纯函数——
- `app/infra/llm.py` 构造 embedding 客户端前，校验「配置维度 == 模型原生维度」；
- `app/rag/__init__.py` 建 Milvus collection 时，把 embedding 指纹写进 collection 描述。

放在 core 层是因为 infra 与 rag 都要依赖它，而它不依赖任何第三方库。

**为什么指纹这么重要**：维度相同 ≠ 向量兼容。
`qwen3-embedding:0.6b` 与 `bge-m3` 都是 1024 维，换模型后旧向量继续留在 collection 里，
Milvus 不会报任何错（维度对得上），但两者的向量落在完全不同的语义空间，
检索结果全是噪声——这是一类**静默失真**，只能靠显式的指纹比对堵住。
"""

from __future__ import annotations

from dataclasses import dataclass

# 已知的 embedding 模型 → 原生输出维度。
#
# 只有「原生维度已知」的模型才做硬校验：维度配错时，配置里写一个更小的值并不等于
# 「拿到一个小一号的合法向量」——除非模型是 Matryoshka 训练过的，否则截断出来的
# 向量是错的。bge-m3 就是固定 dense pooler，1024 维不可截断。
#
# 表外模型走「只提醒不阻塞」分支；将来换模型时，往这里补一条即可。
NATIVE_DIMENSIONS: dict[str, int] = {
    "bge-m3": 1024,
}

# collection 描述里的指纹格式：embedding_model=<模型名>;dimensions=<维度>
FINGERPRINT_MODEL_KEY = "embedding_model"
FINGERPRINT_DIMENSIONS_KEY = "dimensions"


class EmbeddingConfigError(ValueError):
    """embedding 配置非法（模型与维度对不上）。

    用 `ValueError` 而不是项目里的 `BusinessException` / `SystemException`：
    前者是「用户请求参数不对」，后者是「对外返回 5xx 的系统故障」，
    而这里是**启动期的配置错误**——进程压根不该起来，谁也看不到它的 HTTP 响应体。
    """


@dataclass(frozen=True)
class EmbeddingConfig:
    """一次 embedding 配置的解析结果。"""

    model: str
    dimensions: int
    # None 表示模型不在注册表里，不知道它的原生维度
    native_dimensions: int | None = None

    @property
    def is_known_model(self) -> bool:
        """模型是否在已知注册表中（决定能不能做硬校验）。"""
        return self.native_dimensions is not None

    @property
    def warning(self) -> str | None:
        """表外模型给一条提醒；表内模型返回 None（要么通过校验，要么已经抛异常了）。"""
        if self.native_dimensions is not None:
            return None
        return (
            f"embedding 模型 {self.model} 不在已知模型注册表中，无法校验原生维度，"
            f"已按配置的 {self.dimensions} 维使用；"
            f"若该模型不支持维度截断，请确认 EMBEDDING_DIMENSIONS 与模型实际输出维度一致"
        )


def resolve_embedding_config(model: str, dimensions: int) -> EmbeddingConfig:
    """校验 embedding 模型与维度的组合，返回解析结果。

    模型在注册表内且维度 ≠ 原生维度 → 抛 `EmbeddingConfigError`（错误信息里必须写出
    该模型的原生维度，否则用户无从下手）。
    模型不在注册表内（用户自定义模型）→ 不阻塞，只在 `warning` 里提醒。

    纯函数：不读配置、不连 Ollama，方便直接单测。
    """
    native = NATIVE_DIMENSIONS.get(model)
    if native is not None and native != dimensions:
        raise EmbeddingConfigError(
            f"embedding 模型 {model} 的原生维度是 {native}，"
            f"与配置的 {dimensions} 不一致。"
            f"该模型不支持维度截断，请把维度配置改为 {native}"
        )
    return EmbeddingConfig(model=model, dimensions=dimensions, native_dimensions=native)


def build_embedding_fingerprint(model: str, dimensions: int) -> str:
    """生成写进 Milvus collection 描述的指纹串。"""
    return f"{FINGERPRINT_MODEL_KEY}={model};{FINGERPRINT_DIMENSIONS_KEY}={dimensions}"


@dataclass(frozen=True)
class EmbeddingFingerprint:
    """从 collection 描述里解析出来的 embedding 指纹。"""

    model: str
    dimensions: int


def parse_embedding_fingerprint(description: str | None) -> EmbeddingFingerprint | None:
    """解析 collection 描述里的指纹。

    解析不出来（描述为空、老 collection 没写过指纹、格式被改坏）返回 None，
    不抛异常——「读不到指纹」是正常状态，不是错误，由调用方决定怎么处理。
    """
    if not description:
        return None

    fields: dict[str, str] = {}
    for part in description.split(";"):
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        fields[key.strip()] = value.strip()

    model = fields.get(FINGERPRINT_MODEL_KEY)
    raw_dimensions = fields.get(FINGERPRINT_DIMENSIONS_KEY)
    if not model or raw_dimensions is None:
        return None

    try:
        dimensions = int(raw_dimensions)
    except ValueError:
        return None

    return EmbeddingFingerprint(model=model, dimensions=dimensions)


@dataclass(frozen=True)
class FingerprintCheck:
    """当前配置与 collection 已记录指纹的比对结果。"""

    # match | model_mismatch | dimensions_mismatch | unknown
    status: str
    message: str

    @property
    def is_match(self) -> bool:
        return self.status == "match"

    @property
    def is_unknown(self) -> bool:
        return self.status == "unknown"


def check_embedding_fingerprint(
    current_model: str,
    current_dimensions: int,
    collection_description: str | None,
) -> FingerprintCheck:
    """比对「当前配置的 embedding 指纹」与「collection 里记录的指纹」。

    - 一致 → match，正常启动；
    - 模型不同 → model_mismatch，**必须** drop collection 重建（同维度换模型，旧向量全是噪声）；
    - 模型相同但维度不同 → dimensions_mismatch，维度不匹配，collection 需要重建；
    - 读不到指纹（老 collection）→ unknown，只提醒不阻断。
    """
    parsed = parse_embedding_fingerprint(collection_description)
    if parsed is None:
        return FingerprintCheck(
            status="unknown",
            message=(
                f"collection 中没有记录 embedding 指纹，无法确认它与当前模型 "
                f"({current_model}) 是否兼容；若此前换过 embedding 模型，"
                f"请 drop 该 collection 后重建并重新入库"
            ),
        )

    if parsed.model != current_model:
        return FingerprintCheck(
            status="model_mismatch",
            message=(
                f"collection 中记录的 embedding 模型是 {parsed.model}，"
                f"与当前配置的 {current_model} 不一致。"
                f"两者产生的向量不在同一语义空间（旧向量不可用），"
                f"请 drop 该 collection 后重建并重新入库"
            ),
        )

    if parsed.dimensions != current_dimensions:
        return FingerprintCheck(
            status="dimensions_mismatch",
            message=(
                f"collection 中记录的向量维度是 {parsed.dimensions}，"
                f"与当前配置的 {current_dimensions} 不匹配（维度不匹配），"
                f"请 drop 该 collection 后重建"
            ),
        )

    return FingerprintCheck(
        status="match",
        message=f"collection 的 embedding 指纹与当前配置一致（{current_model} / {current_dimensions} 维）",
    )

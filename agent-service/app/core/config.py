from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from pydantic import Field, computed_field, field_validator
from pydantic.networks import PostgresDsn
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# 以当前文件为基准，找向上2级的父目录，也就是项目的根目录
APP_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = APP_ROOT / ".env"


class EnvSettings(BaseSettings):
    """公共settings，配置.env文件位置"""

    model_config = SettingsConfigDict(
        env_file=(ENV_FILE,),
        env_file_encoding="utf-8",
        extra="ignore",  # settings中未定义的字段被忽略
        populate_by_name=True,  # 允许用字段名（name=xxx）初始化，alias 只用于读环境变量
        case_sensitive=False,  # 环境变量名不区分大小写
    )


class AppSettings(EnvSettings):
    """应用相关设置"""

    name: str = Field(alias="APP_NAME", default="insurance-agent")
    host: str = Field(alias="APP_HOST", default="127.0.0.1")
    port: int = Field(alias="APP_PORT", default=8001)

    # 跨域白名单：允许哪些前端地址可以调用本服务
    #
    # NoDecode：pydantic-settings 默认把 list 这类复杂类型的环境变量值按 **JSON** 解析，
    # 也就是说 CORS_ORIGINS="http://a,http://b" 会直接抛 SettingsError。
    # 加了 NoDecode 之后，值会原样以字符串交给下面的 validator，由我们自己按逗号切分。
    cors_origins: Annotated[list[str], NoDecode] = Field(
        alias="CORS_ORIGINS",
        default=["http://localhost:5173", "http://127.0.0.1:5173"],
        description="允许跨域访问的前端地址列表，多个用英文逗号分隔",
    )

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_cors_origins(cls, value: object) -> object:
        """把逗号分隔的字符串切成地址列表。

        形如 CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
        → ["http://localhost:5173", "http://127.0.0.1:5173"]

        空字符串视为"不配白名单"，返回空列表（而不是保留一串空字符串）。
        """
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value


class DatabaseSettings(EnvSettings):
    """数据库相关设置"""

    host: str = Field(alias="DB_HOST", default="localhost")
    port: int = Field(alias="DB_PORT", default=5432)
    name: str = Field(alias="DB_NAME", default="insurance")
    user: str = Field(alias="DB_USER", default="insurance")
    password: str = Field(alias="DB_PASSWORD", default="insurance123")
    # --- 以下 4 个是 SQLAlchemy 异步连接池（QueuePool）的参数 ---
    #
    # echo：是否把执行的 SQL、参数、耗时打印到日志里
    #   等价于 SQLAlchemy 的 create_async_engine(..., echo=True)。
    #   调试时打开，可以直接看到"这次请求到底跑了什么 SQL、耗时多少"，
    #   排查慢查询非常直观；但生产环境一定要关掉，否则：
    #     1) 日志量爆炸，慢 SQL 的日志会把磁盘/采集链路打满；
    #     2) SQL 文本里可能带手机号、身份证等用户敏感信息，属于信息泄露。
    echo: bool = Field(alias="DB_ECHO", default=False)

    # pool_size：连接池的"常驻连接数"（基本盘）
    #   池子启动时先建 5 条长连接一直留着，后续请求优先从池里拿。
    #   类比 Java HikariCP 的 minimumIdle / maximumPoolSize 基数。
    #   注意这是"每个进程各自一份"的池，不是全服务共享：
    #   uvicorn 起了 4 个 worker，Postgres 那边实际就是 4 * 5 = 20 条连接。
    #   设太小（1~2）会在并发上来时频繁建连/断连，反而更慢；
    #   设太大则白白占着 Postgres 的 max_connections 不放。
    pool_size: int = Field(alias="DB_POOL_SIZE", default=5)

    # max_overflow：连接池的"弹性扩容"上限（缓冲）
    #   池里 5 条连接全被占满了（有人正在跑长事务），
    #   允许临时再多开最多 10 条连接顶上去，等这些请求结束后，
    #   多出来的连接会被主动关闭，池子回落到 pool_size 的常驻数量。
    #   类比 HikariCP 的 maximumPoolSize = pool_size + max_overflow。
    #   所以单进程能同时持有数据库连接的上限 = 5 + 10 = 15 条，
    #   反推 Postgres 侧 max_connections 要留足余量，否则会报
    #   "sorry, too many clients already"。
    max_overflow: int = Field(alias="DB_MAX_OVERFLOW", default=10)

    # pool_recycle：单条连接的最大存活时间（秒），到期主动丢弃重建
    #   默认 1800 秒 = 30 分钟。
    #   为什么要 recycle：数据库、NAT 网关、云厂商负载均衡这些中间层，
    #   经常会把空闲很久的连接悄悄掐掉（防火墙 idle timeout、
    #   Postgres 的 idle_session_timeout 等），此时客户端池子里握着的
    #   是一条"已经死了但本地不知道"的连接，等真正要用它发 SQL 时才报错，
    #   表现为偶发的 500（这种问题最难排查，因为报错时机和断连时机对不上）。
    #   提前按 30 分钟轮换连接，可以基本规避这类"空闲超时断连"。
    #   经验值：设为比中间层的空闲超时略小即可，别设太小（如 60 秒），
    #   否则连接频繁重建，把数据库连接开销白白放大。
    pool_recycle: int = Field(alias="DB_POOL_RECYCLE", default=1800)

    def _build_dsn(self, driver: str) -> str:
        """按指定驱动前缀拼接 Postgres DSN。

        公共部分统一在这里处理，两个连接串只有驱动前缀不同：
        1. 必须带库名（path），否则 DB_USER 与 DB_NAME 不同时会连到错误的库；
        2. 用户名/密码必须做 percent-encoding，否则密码里出现 @ : / & 等字符时
           URL 会被解析错（PostgresDsn.build 对 ':' '/' 直接抛 ValidationError）；
        3. 用 pydantic 做一次校验，保证拼出来的串一定是合法 DSN。
        """
        raw = (
            f"{driver}://"
            f"{quote(self.user, safe='')}:{quote(self.password, safe='')}"
            f"@{self.host}:{self.port}/{quote(self.name, safe='')}"
        )
        return PostgresDsn(raw).encoded_string()

    @computed_field
    @property
    def url(self) -> str:
        """SQLAlchemy asyncpg 连接串。"""
        return self._build_dsn("postgresql+asyncpg")

    @computed_field
    @property
    def checkpoint_url(self) -> str:
        """psycopg 连接串，供 Checkpointer 专用连接池使用。

        与 `url` 的区别只有驱动前缀：SQLAlchemy 用 `postgresql+asyncpg://`，
        psycopg 只认 `postgresql://`，两者不能混用，所以这里单独拼一份，
        不去改动 `url` 本身。
        """
        return self._build_dsn("postgresql")


class LLMSettings(EnvSettings):
    """模型相关配置（MiniMax）

    MiniMax 提供 OpenAI 兼容接口，所以这里只需要三个东西：
    - api_key：API 密钥
    - base_url：接口地址（国内站 / 海外站二选一）
    - chat_model：模型名
    """

    api_key: str = Field(alias="MINIMAX_API_KEY", default="")
    # 国内站：https://api.minimax.chat/v1
    # 海外站：https://api.minimaxi.com/v1
    base_url: str = Field(alias="MINIMAX_BASE_URL", default="https://api.minimax.chat/v1")
    chat_model: str = Field(alias="CHAT_MODEL", default="MiniMax-M3.1-Flash")


class RAGSettings(EnvSettings):
    """检索增强（RAG）相关配置"""

    # Milvus 向量库地址
    milvus_url: str = Field(alias="MILVUS_URL", default="http://localhost:19530")
    # MinerU 文档解析服务的 token
    mineru_token: str = Field(alias="MINERU_TOKEN", default="")
    # embedding 模型（本地 Ollama 部署）
    #
    # 维度必须等于模型的**原生维度**：bge-m3 的 1024 维是固定 dense pooler 的输出，
    # 不支持 Matryoshka 截断，配成更小的值拿到的是错的向量（见 app/core/embedding.py）。
    #
    # 注意：换 embedding 模型后**必须重建 Milvus collection**（drop + 重新入库）。
    # 维度相同 ≠ 向量兼容：旧模型产生的向量与新模型不在同一语义空间，
    # 混用不会报错，只会让检索结果静默变成噪声。
    embedding_model: str = Field(alias="EMBEDDING_MODEL", default="bge-m3")
    embedding_dimensions: int = Field(alias="EMBEDDING_DIMENSIONS", default=1024)

    # --- 检索链路：多路召回 → RRF 融合 → cross-encoder 重排 ---
    #
    # 各级分工（见 openspec 变更 add-hybrid-retrieval-rrf-rerank 的 design.md D8）：
    #   多路召回  决定候选池里**有什么** —— 质量天花板
    #   RRF 融合  合并多路 + 去重 + 剪枝，**不承诺**顺序质量
    #   重排      在候选池内精排，是**唯一的提质环节**

    # 重排开关。关掉后检索链路仍然完整（双路召回 + RRF 融合照常执行），
    # 只是直接用 RRF 序返回——这是**一等公民运行模式**，不是异常路径。
    # 评测证明重排增益不值 +2s 延迟时，改这里即可，不需要改代码。
    rerank_enabled: bool = Field(alias="RERANK_ENABLED", default=True)

    # 本机 llama-server 的地址。**必须是本机**：条款正文与用户查询不许出本机。
    rerank_base_url: str = Field(
        alias="RERANK_BASE_URL",
        default="http://127.0.0.1:8081",
    )

    # 重排模型名（对应 llama-server 加载的 GGUF 权重）。
    rerank_model: str = Field(
        alias="RERANK_MODEL",
        default="bge-reranker-v2-m3",
    )

    # 重排请求超时（秒）。
    # 本机实测：30 条候选 ≈ 2.09s（CPU，无 Metal 加速），20 条 ≈ 1.38s。
    # 所以**不能配成 2s**——默认候选数 30 条时那会让重排 100% 触发降级，
    # 重排形同虚设。10s 留足了余量。
    rerank_timeout: float = Field(alias="RERANK_TIMEOUT", default=10.0)

    # 送进重排的候选数上限。
    # 调大 → 排序质量可能更好，但延迟线性增长（本机约 70ms/候选）。
    # 调小 → 更快，但池子太浅会封死重排的收益上限（正确条款没进池就没救）。
    # 响应敏感场景调到 15~20（1.0~1.4s）。
    rerank_top_n: int = Field(alias="RERANK_TOP_N", default=30)

    # 单路召回量（每一路各自的上限）。
    # 调大 → 候选池更深、漏检更少，但 RRF 融合的输入变大。
    # 太小 → 好条款可能根本没进候选池，重排再强也救不回来。
    recall_top_k: int = Field(alias="RECALL_TOP_K", default=50)

    # RRF 平滑常数。
    # 调大 → 各路越"平权"（弱路更容易混进来）；调小 → 头部的名次差异被放大。
    # 60 是业界默认值。评测发现融合反而伤害召回时，调小它能削弱弱路的影响。
    rrf_k: int = Field(alias="RRF_K", default=60)

    # --- 查询改写（query rewriting）---
    #
    # 干什么：把用户的口语提问（如「买完多久能退」）改写成条款术语检索式
    # （如「犹豫期 退还保费」），让 BM25 与向量召回能抓到对应条款。
    # 改写是**追加**不是替换——原查询永远保留在检索式列表的第 0 条，
    # 所以改写质量差也不会让召回变差。

    # 改写总开关。**默认关闭**。
    # 打开后每次检索会多一次 MiniMax 云端调用（+约 0.5~1s 延迟、+一次调用成本），
    # 而收益（hit_rate/MRR 提升）必须靠评测数据证明——见 add-rag-retrieval-eval。
    # 评测证明有净收益且延迟可接受后才把它改成 true。
    # 调大调小都不适用：它只有开/关两态，关掉时链路行为与引入改写前完全一致。
    #
    # **为什么默认仍然是 false（2026-12-09 实测，tasks 6.3 的判定）**：
    # A/B 跑完了——开关打开后 hit_rate@5 从 0.9874 涨到 **1.0000**（基线里唯一两条
    # 召不回的用例「理赔要准备哪些材料」「先予支付一部分」都被救回来了），
    # **但检索 p95 从 2219ms 涨到 8719ms（+6500ms）**——
    # 判据是「延迟增量 ≤ 1s」，实测是它的 6.5 倍，**判据不满足 → 保持 false**。
    # 详细数字见 `agent-service/data/eval/README.md` 的「查询改写 A/B 实测」。
    # 要打开的话，先把 `query_rewrite_timeout` 调到 ≥ 15 秒，否则 100% 降级。
    query_rewrite_enabled: bool = Field(alias="QUERY_REWRITE_ENABLED", default=False)

    # 单次检索产出的检索式条数上限（**包含原始查询**，默认 4 = 原查询 + 3 条改写式）。
    # 调大 → 覆盖更多种说法，但召回路数按 2N 线性增长（4 → 8 路），延迟与 Milvus
    # 搜索次数同步上涨；调小 → 只保留最像样的几条改写式，召回变窄。
    # 想控制延迟先调小它（2 = 只加 1 条改写式）。
    query_rewrite_max_queries: int = Field(alias="QUERY_REWRITE_MAX_QUERIES", default=4)

    # 单次改写调用的超时秒数。超时按「改写不可用」降级处理（只用原查询检索）。
    # 调大 → 给慢响应更多机会，但慢的用户要等更久；调小 → 更早放弃、直接降级，
    # 代价是丢掉改写收益。默认 2.0 秒：改写只是一层锦上添花，不值得让检索等它。
    query_rewrite_timeout: float = Field(alias="QUERY_REWRITE_TIMEOUT", default=2.0)

    # 改写结果缓存的条目数上限（query → 检索式列表）。
    # 调大 → 重复问题更容易命中缓存（省一次云端调用）；调小 → 更容易穿透到模型。
    # 设为 0 即关闭缓存。默认 256 条对普通问答量足够。
    query_rewrite_cache_size: int = Field(alias="QUERY_REWRITE_CACHE_SIZE", default=256)

    # --- 检索评测门禁阈值 ---
    #
    # 这两个是**门禁阈值**：评测运行器跑完后，拿实测值跟它们比，
    # 不达标就以非 0 退出码结束（CI 里就是 job 失败）。
    #
    # **默认 0 = 只记录不拦截。** 这不是省事，是必须承认的先后顺序：
    # 在有第一条基线数字之前，任何非零阈值都是拍脑袋定的——
    # 第一次跑就红的话，红的原因既可能是检索差、也可能是标注错、
    # 也可能是 fixture 与标注对不上，三者无法区分。
    # 所以流程是：先以 0 跑一次 → 人工核对报告 → 确认无误后把实测基线值
    # 写回这里 → 从此以后阈值才是真正的门禁。
    #
    # 调高会让更多提交变红：阈值定得比实测基线高，正常的检索抖动也会挂 CI。

    # hit_rate@5 的下限（命中问题数占比）。0.0 = 只记录不拦截。
    #
    # 实测基线 0.9874（2026-12-09，159 条用例 / 4 个产品）→ 阈值取 0.95，
    # 留 3.7 个点的余量：正常抖动不会挂，真退化（管线坏了、服务降级）会掉到 0.9 以下。
    eval_min_hit_rate_at_5: float = Field(alias="EVAL_MIN_HIT_RATE_AT_5", default=0.95)

    # MRR@5 的下限（第一条命中结果倒序排名的平均值）。0.0 = 只记录不拦截。
    #
    # 实测基线 0.9041（同上）→ 阈值取 0.88，留 2.4 个点的余量（约 4 条用例的位次波动）。
    #
    # **真正有门禁作用的是这一项**：hit_rate@5 在召回这一项上接近饱和
    # （159 条里只漏 1 条），而 MRR 衡量的是**排序质量**，还有空间。
    # 阈值定在 0.88 而不是贴着基线的 0.90：实测「关掉重排」会把 MRR@5 打到 0.815，
    # 0.88 能抓住这种真退化，同时容忍个位数量例的位次抖动。
    eval_min_mrr_at_5: float = Field(alias="EVAL_MIN_MRR_AT_5", default=0.88)


class LoggingSettings(EnvSettings):
    """日志相关设置"""

    level: str = Field(alias="LOGGING_LEVEL", default="INFO")  # 可选值：DEBUG、INFO、WARNING、ERROR、CRITICAL


class ObservabilitySettings(EnvSettings):
    """可观测性（Langfuse）相关配置。

    **追踪端点必须是本机自建实例**：上报内容包含用户提问、模型回答与保险条款正文，
    指向 `cloud.langfuse.com` 等公网 SaaS 等于让这些内容离开本机——那是
    「条款正文与用户对话内容不得离开本机」这条既有约束的破口。
    本机自建的 Langfuse（v4.5.0，Docker）满足这条约束。
    """

    # 追踪总开关。**默认 true**：可观测性不改变业务行为，它的价值恰恰在
    # 「出事的时候它得在」。默认关闭等于默认在最需要的时候没有链路。
    # 但凭据缺失会自动降级为「未启用」，所以不配就是「不生效」。
    enabled: bool = Field(alias="LANGFUSE_ENABLED", default=True)

    # 项目 API Key：public key（可上报）与 secret key（可写入），
    # 在 Langfuse UI 的项目设置页生成。两个 key 任一缺失 → 追踪不启用。
    public_key: str = Field(alias="LANGFUSE_PUBLIC_KEY", default="")
    secret_key: str = Field(alias="LANGFUSE_SECRET_KEY", default="")

    # 追踪后端地址。**必须是本机自建实例**，不得指向公网 SaaS。
    host: str = Field(alias="LANGFUSE_HOST", default="http://localhost:3000")

    # 环境标识（local / staging / prod……）与版本标识（release）。
    # 两者都可配置，用于在 Langfuse UI 里按环境/版本切分与筛选 trace。
    environment: str = Field(alias="LANGFUSE_ENVIRONMENT", default="local")
    release: str = Field(alias="LANGFUSE_RELEASE", default="")

    # 采样率（0.0~1.0）。默认全采样——只有全采样才能观察到长尾的那一次慢请求。
    # 采样是给存储成本用的旋钮，不是默认行为。
    sample_rate: float = Field(alias="LANGFUSE_SAMPLE_RATE", default=1.0)

    # 单条条款正文上报到追踪存储的字符数上限。超出部分截去。
    #
    # **只作用于上报路径**：交给模型的条款正文永远保持完整原文，
    # 截断只影响「写进追踪存储多少」。
    clause_content_max_chars: int = Field(
        alias="LANGFUSE_CLAUSE_CONTENT_MAX_CHARS",
        default=2000,
    )


class Settings(EnvSettings):
    """应用总配置，按分组聚合"""

    app: AppSettings = Field(default_factory=AppSettings)
    db: DatabaseSettings = Field(default_factory=DatabaseSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    rag: RAGSettings = Field(default_factory=RAGSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)


# 项目启动直接初始化
settings = Settings()

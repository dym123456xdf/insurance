"""模型客户端适配层：把第三方模型 SDK 封装成项目内部统一的构造入口。

**为什么放在 infra 层（而不是 core）：**
本项目 infra 的定义是「封装某个第三方库，一个库一个文件」——
`infra/database.py` 封装 SQLAlchemy + asyncpg，`infra/checkpointer.py` 封装
psycopg 连接池 + langgraph-checkpoint-postgres，本文件封装 langchain_openai
（外加 MiniMax 的 OpenAI 兼容协议），三者完全同质。

而 core 的定义是「最底层的能力，所有层都要用」——config / logging / exceptions
符合，模型客户端不符合：它只被 `agents` 与 `rag` 使用，infra / modules / common
都不碰模型客户端。放在 core 会让 core 变成杂物袋，也会让「core 里放什么」
的判据从"所有层都要用"退化成"看起来像底层"。

项目自己的 `infra/exceptions.py` 已经确立了同一条先例：
"core 层不该反向依赖这些具体库，放到 core 会破坏分层"。
"""

from langchain_openai import ChatOpenAI

from app.core.config import settings


def build_chat_model(*, model: str | None = None, **kwargs) -> ChatOpenAI:
    """构造 MiniMax 聊天模型。

    MiniMax 兼容 OpenAI 的协议（`/chat/completions`、function calling、
    `response_format` 都能用），所以不需要单独的 langchain-minimax 包，
    直接用 `ChatOpenAI` + `base_url` 伪装成 OpenAI 即可。

    参数
    - model: 指定模型名，不传则用 `.env` 里的 `CHAT_MODEL`
    - kwargs: 透传给 `ChatOpenAI`，例如 `max_tokens`、`temperature`
    """
    return ChatOpenAI(
        model=model or settings.llm.chat_model,
        api_key=settings.llm.api_key,
        base_url=settings.llm.base_url,
        **kwargs,
    )


def build_embedding_model():
    """构造 embedding 模型（本地 Ollama 部署的 bge-m3）。

    与 `build_chat_model` 是同一类事情——"把模型客户端造出来"，
    所以收在同一个文件里，避免同一个职责散在两处。

    构造前先校验「配置维度 == 模型原生维度」：bge-m3 的 1024 维不支持截断，
    配成 512 拿到的不是"小一号的合法向量"，而是错的向量——这类错误必须在启动期
    暴露，不能等到检索效果变差才发现。

    注意：`OllamaEmbeddings` 的 import 放在函数体内。`agents` 侧只需要聊天模型，
    不应该为了它连带把 ollama 依赖拉进来（与 `app.main` 的"重依赖延迟到启动期"
    是同一个思路）。
    """
    from langchain_ollama import OllamaEmbeddings

    from app.core.embedding import resolve_embedding_config
    from app.core.logging import get_logger

    config = resolve_embedding_config(
        settings.rag.embedding_model,
        settings.rag.embedding_dimensions,
    )
    if config.warning:
        # 表外模型：没有可信的原生维度可比对，只提醒不阻塞
        get_logger(__name__).warning(config.warning)

    embeddings = OllamaEmbeddings(
        model=config.model,
        dimensions=config.dimensions,
    )
    get_logger(__name__).info(
        f"embedding 模型初始化完成：模型={config.model}，向量维度={config.dimensions}"
    )
    return embeddings

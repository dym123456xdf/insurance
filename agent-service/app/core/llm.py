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

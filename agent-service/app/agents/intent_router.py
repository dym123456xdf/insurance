import re
from typing import Literal

from langchain_core.messages import SystemMessage, HumanMessage

from app.core.exceptions import SystemException
from app.infra.langfuse import get_callback_handler, observe
from app.infra.llm import build_chat_model
from app.core.logging import get_logger
from app.observability.agents import intent_router_input, intent_router_output
from .schemas import RouteResult
logger = get_logger(__name__)


SYSTEM_PROMPT = """
你是保险商城智能客服的意图识别节点，请判断用户消息应该交给哪个工作流。

intent只能从以下选项中选择：
- recommendation_plan：保险产品咨询、产品条款、保险推荐、方案管理和投保咨询
- claim：报案、理赔责任、理赔材料、理赔流程和理赔进度
- human_handoff：投诉、高风险问题或用户明确要求人工服务
- chitchat：与保险业务无关的普通聊天
- fallback：无法判断用户意图
""".strip()

class IntentRouter:

    def __init__(self):
        # 初始化模型
        model = build_chat_model()
        # 给模型绑定结构化输出，让模型按照要求输出路由结果
        # 注意：MiniMax 不支持 OpenAI 的 json_schema 响应格式，
        # 必须用 function_calling（工具调用）的方式拿结构化结果
        self.route_model = model.with_structured_output(
            RouteResult, method="function_calling"
        ).with_config({
            "tags": ["nostream"]
        })

    @observe(
        name="intent_router",
        input_extractor=intent_router_input,
        output_extractor=intent_router_output,
    )
    def route(
        self,
        query: str, # 用户本轮的提问
        context: str    # 历史对话的上下文（上一轮的工作流名字、上一轮AI回复的消息）
    ) -> RouteResult | str:
        """识别用户意图。

        返回 RouteResult 表示识别出的业务意图；
        返回 str 表示命中寒暄规则，直接把固定回复文案带回去。
        模型调用失败时抛 SystemException，不在这里兜底成"识别失败"。
        """
        # 观测点覆盖**两条路径**（寒暄规则命中 / 模型识别）：
        # 寒暄路径虽然没有调用模型，但它同样是"意图识别"这个环节的一部分，
        # MUST NOT 因为"没调用模型"就在链路上完全不留痕迹。
        # 采集策略在 `app/observability/agents.py`——业务代码里不写观测调用。

        # 1.寒暄识别（基于规则，正则表达式匹配）
        # 纯本地逻辑，不依赖模型，不会失败；放在 try 外面，
        # 万一它出错，那是代码 bug，应该直接暴露而不是伪装成模型故障
        intent = match_social_intent(query)
        if intent:
            # 识别出是寒暄中的一种，返回寒暄固定回复
            return response_by_social_intent(intent)

        # 2.基于模型识别意图
        #
        # **callback 必须显式传**：route_node 是 LangGraph 调用的**普通
        # Python 函数**（不是 Runnable），LangChain 的 callback 不会自动
        # 流进它内部调用的 invoke —— 依赖自动传播是最容易漏掉的一处。
        callback_handler = get_callback_handler()
        invoke_config = (
            {"callbacks": [callback_handler]} if callback_handler is not None else None
        )
        try:
            result: RouteResult = self.route_model.invoke(
                [
                    SystemMessage(content=SYSTEM_PROMPT),
                    HumanMessage(content=f"用户问题:{query}\n 历史上下文：{context}\n")
                ],
                config=invoke_config,
            )
        except Exception as e:
            # 模型调用失败（鉴权失败/限流/超时/返回格式不合法），
            # 统一收敛成 SystemException：它是"系统故障"，不是"用户意图不明"，
            # 两者对前端的提示完全不同，不能混为一谈
            logger.exception("意图识别模型调用失败")
            # 真实原因放 cause（只进日志），不放 message（会随响应体发给前端）
            raise SystemException(cause=e) from e

        logger.info("意图识别完成", intent=result.intent, reason=result.reason)
        return result


# 基于规则的识别是否为寒暄

# 寒暄类型枚举
SocialIntent = Literal["greeting", "thanks", "goodbye"]
# 寒暄的匹配规则
SOCIAL_PATTERNS = {
    "greeting": (
        r"(你|您)?好(呀|啊|哦)?",
        r"嗨",
        r"哈喽",
        r"hello",
        r"hi",
        r"在吗",
    ),
    "thanks": (
        r"谢谢(你|您)?",
        r"多谢(你|您)?",
        r"感谢(你|您)?",
        r"辛苦了",
    ),
    "goodbye": (
        r"再见",
        r"拜拜",
        r"先这样",
        r"没事了",
    ),
}
# 寒暄的固定回复
SOCIAL_RESPONSES = {
    "greeting": "您好，我是您的保险顾问，可以帮您咨询产品、推荐方案或办理理赔。",
    "thanks": "不客气，后续有保险问题可以随时问我。",
    "goodbye": "好的，后续需要帮助时随时联系我。",
}

def normalize_message(message: str) -> str:
    """格式化消息，去掉无效字符"""

    return re.sub(r"[\s，。！？、,.!?~～]", "", message).lower()


def match_social_intent(message: str) -> SocialIntent | None:
    """基于规则匹配的路由"""

    normalized = normalize_message(message)
    for intent, patterns in SOCIAL_PATTERNS.items():
        if any(re.fullmatch(pattern, normalized) for pattern in patterns):
            return intent
    return None

def response_by_social_intent(intent: SocialIntent):
    """根据规则识别出的意图返回固定回复"""

    return SOCIAL_RESPONSES.get(intent)



# 创建好对象，方便对方使用
router = IntentRouter()
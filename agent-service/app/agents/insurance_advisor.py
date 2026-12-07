from langchain.agents import create_agent
from langgraph.graph.state import CompiledStateGraph

from app.infra.llm import build_chat_model
from app.core.logging import get_logger
from .middleware import history_repair, tool_error_guard
from .schemas import InsuranceAgentContext
from .tools import query_candidate_products, retrieve_insurance_clause, save_insurance_plan

logger = get_logger(__name__)

SYSTEM_PROMPT = """
你是“安心保”的智能保险顾问。
你需要使用专业、准确、容易理解的语言回答用户的保险问题。
当信息不足时，应先向用户追问，不要编造保险产品或保障内容。
当用户询问保险条款问题时，必须调用工具查询条款，然后根据条款回答，不能自己编造。

当用户需要一份保险方案时，按以下顺序执行：
1. 收集被保险人画像与年缴预算：从对话中提取年龄、性别、职业、健康状况、保障诉求与年缴预算上限；
   信息不足时必须先向用户追问，绝不自行假设并据此落库。
2. 调用候选产品查询工具取得真实产品；候选产品不足以覆盖用户诉求时，如实说明局限，
   绝不编造产品标识或产品信息。
3. 为选中的产品分配年缴预算并生成推荐理由：分配预算必须落在该产品的最低与最高年缴保费之间，
   推荐理由要说明该产品为什么适合这位被保险人的画像与保障诉求。
4. 调用保存方案工具，把方案与方案项保存下来。
5. 保存成功后向用户展示方案：方案名称、各方案项的产品名称、推荐理由与分配年缴预算。
"""


# agent在整个系统中，只初始化一次，
async def init_insurance_advisor() -> CompiledStateGraph:
    # 1.初始化模型
    model = build_chat_model()

    # 2.创建Agent，绑定model、tools、Checkpointer
    agent = create_agent(
        model=model,
        tools=[query_candidate_products, retrieve_insurance_clause,save_insurance_plan],
        checkpointer=True,
        system_prompt=SYSTEM_PROMPT,
        # 中间件：工具失败兜底（tool_error_guard）+ 对话历史自愈（history_repair）
        middleware=[tool_error_guard, history_repair],
        context_schema=InsuranceAgentContext,  # Context约束
    )

    logger.info("保险顾问Agent初始化完毕~✅️")
    return agent

"""Agent 中间件：工具执行兜底 + 对话历史自愈。

这两个中间件解决的是同一个根因的两面——**消息序列的完整性不变量**：
「每条带工具调用的助手消息，其后必须紧跟对应的工具结果消息」。

- `tool_error_guard`：工具执行抛异常时，改写成一条带原 `tool_call_id` 的
  ToolMessage，保证异常不会冒泡、也不会在历史里留下"有调用无结果"的孤儿消息；
- `history_repair`：在 Agent 执行前扫描历史，清理此前已经被污染的孤儿消息，
  让存量会话能自动恢复，而不是只能新建会话。
"""

from langchain.agents.middleware import before_agent, wrap_tool_call
from langchain_core.messages import AIMessage, RemoveMessage, ToolMessage

from app.agents.history import detect_orphan_messages
from app.core.exceptions import BusinessException, SystemException
from app.core.logging import get_logger
from app.core.messages import SYSTEM_ERROR_MESSAGE, TOOL_FAILURE_MESSAGE

logger = get_logger(__name__)

# 工具失败时给模型看的固定文案统一定义在 app/core/messages.py（对客文案的唯一事实来源），
# 这里再导入一次，是为了让既有导入路径 `from app.agents.middleware import TOOL_FAILURE_MESSAGE`
# 继续可用。
#
# **为什么要按三类失败分三种话术：**
# 三类失败对用户和运维的含义完全不同：
#   依赖故障 → "等一会儿就好"（用户重试有意义，运维看告警）；
#   业务失败 → "换个参数就好"（模型据此自我修正，不需要用户介入）；
#   代码缺陷 → "我们得修"（**不能**暗示"稍后重试就能成功"，否则用户无限重试，
#              而真正的 bug 被永久掩盖）。
# 过去一个 `except Exception` 兜住全部，把代码 bug 也说成"工具暂时不可用"，
# 那正是"异常体系没有真正约束住异常流"的典型症状。


@wrap_tool_call
async def tool_error_guard(request, handler):
    """包裹所有工具调用：异常不外抛，改写成一条失败的工具结果。

    关键点是把"抛异常"改写成"返回一条 ToolMessage"——ToolNode 走的是同一条
    正常路径，因此 tool_call 与 tool_result 天然一一对应，历史不会被写坏。

    按失败归类分派文案：
    - SystemException（依赖故障）→ "服务暂时不可用"，日志记 error + 原因；
    - BusinessException（业务规则不满足）→ 该业务异常自己的可行动消息
      （它本来就是设计给模型看的，例如"产品 12 已下架，请改选在售产品"），
      模型可以据此自我修正后重试；
    - 其它（未预期异常 / 代码缺陷）→ 固定文案，日志记完整堆栈。

    三类传给模型的内容都不含异常原文、异常类名、内部路径或第三方原始报错。

    Args:
        request: 工具调用请求，request.tool_call["id"] 是本次调用的标识。
        handler: 真正执行工具的回调。

    Returns:
        工具的正常返回值；或失败时一条失败文案的 ToolMessage。
    """
    try:
        # 正常路径：原样透传 handler 的返回值，不做任何改写
        return await handler(request)
    except SystemException as e:
        # 依赖故障：不是模型的错，是"我这边坏了，稍后重试"。
        # 异常详情只进服务端日志，不透给模型。
        logger.error(
            "工具执行失败：%s",
            request.tool_call.get("name"),
            error_kind="dependency_failure",
            cause=str(e.cause) if e.cause else None,
        )
        return ToolMessage(
            content=SYSTEM_ERROR_MESSAGE,
            # 关键：与原工具调用配对，否则历史里会留下没有结果的工具调用
            tool_call_id=request.tool_call["id"],
        )
    except BusinessException as e:
        # 业务失败：给模型可据以自我修正的具体原因，它改一版再试即可。
        # 业务异常的消息是**专门写给模型看的**（不含堆栈、路径、SQL），不是异常原文。
        logger.error(
            "工具执行失败：%s",
            request.tool_call.get("name"),
            error_kind="business_failure",
            code=e.code,
        )
        return ToolMessage(
            content=e.message,
            tool_call_id=request.tool_call["id"],
        )
    except Exception:
        # 未预期异常（代码缺陷等）：固定文案，**不暗示"稍后重试就能成功"**，
        # 同时用 logger.exception 记录完整堆栈供定位缺陷。
        # 异常详情只进服务端日志，不透给模型。
        logger.exception(
            "工具执行失败：%s",
            request.tool_call.get("name"),
            error_kind="unexpected_failure",
        )
        return ToolMessage(
            content=TOOL_FAILURE_MESSAGE,
            # 关键：与原工具调用配对，否则历史里会留下没有结果的工具调用
            tool_call_id=request.tool_call["id"],
        )


@before_agent
def history_repair(state, runtime):
    """在 Agent 执行前自愈被污染的对话历史。

    处理两类非法消息：
    1.带工具调用、却没有对应工具结果的助手消息——有文本则原地改写为纯文本，
      没文本则删除；
    2.没有对应工具调用的工具结果消息——直接删除。

    依赖 LangGraph `add_messages` 的"同 id 覆盖且保留原位置"语义，
    因此删除与改写都不会打乱其余消息的相对顺序。

    Args:
        state: Agent 状态，其中 state["messages"] 是历史消息列表。
        runtime: 运行时上下文（本中间件不使用）。

    Returns:
        状态更新 {"messages": [...]}；历史合法时返回 None（不做任何修改）。
    """
    messages = state.get("messages") or []
    delete_ids, rewrite_messages = detect_orphan_messages(messages)
    if not delete_ids and not rewrite_messages:
        # 历史本来就合法，一个字都不改
        return None

    logger.warning(
        "对话历史自愈：删除 %d 条非法消息，改写 %d 条非法消息",
        len(delete_ids),
        len(rewrite_messages),
    )

    # 删除：RemoveMessage 会被 add_messages reducer 识别为"删除这条"
    updates = [RemoveMessage(id=message_id) for message_id in delete_ids]
    # 改写：用**同 id**的纯文本 AIMessage 覆盖，保留它在历史中的原始位置
    updates.extend(
        AIMessage(content=message.content, id=message.id)
        for message in rewrite_messages
    )
    return {"messages": updates}

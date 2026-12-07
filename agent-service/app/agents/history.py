"""对话历史的合法性检测（纯函数，便于单测）。

模型网关要求：每条带工具调用的助手消息，其后必须**紧跟**对应的工具结果消息。
工具一旦抛异常、异常又冒泡到 Agent 之外，就会在 checkpoint 里留下"有调用、无结果"
的孤儿助手消息；下一轮请求带着这种历史发给模型，会被直接拒绝：

    400 invalid params, tool call result does not follow tool call (2013)

本模块负责识别这类非法消息，由 `middleware.history_repair` 在 Agent 执行前修掉。
"""

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage


def detect_orphan_messages(
    messages: list[BaseMessage],
) -> tuple[list[str], list[AIMessage]]:
    """识别历史中的非法消息。

    判定规则：
    1.一条带 tool_calls 的 AIMessage，其后**紧邻**的工具结果消息集合必须覆盖
      它全部的 tool_call id，否则该 AIMessage 是孤儿——
      - 若它还有非空文本内容 → 进入"待改写"列表（保留文本，只摘掉无效的工具调用）；
      - 否则 → 它的 id 进入"待删除"列表；
    2.一条 ToolMessage，若其 tool_call_id 在其之前的历史中找不到对应的 tool_call，
      则它的 id 进入"待删除"列表。

    注意规则 2 里的"对应的 tool_call"必须来自一条**仍然保留**的助手消息：
    一条孤儿助手消息被改写后就不再携带 tool_calls，
    原本挂在它下面的工具结果也会随之变成孤儿，同样需要删掉。

    Args:
        messages: 历史消息列表，按时间顺序。

    Returns:
        (待删除的消息 id 列表, 待原地改写的助手消息列表)
    """
    delete_ids: list[str] = []
    rewrite_messages: list[AIMessage] = []

    # 1.先判定孤儿助手消息（带工具调用、但结果没配齐）
    #    orphan_ai_ids 记录所有"被删除或被改写"的助手消息 id，
    #    它们后续都不再提供任何 tool_call 配对。
    orphan_ai_ids: set[str] = set()
    for index, message in enumerate(messages):
        if not isinstance(message, AIMessage) or not message.tool_calls:
            continue

        # 其后紧邻的工具结果消息（连续出现的 ToolMessage）
        covered: set[str] = set()
        cursor = index + 1
        while cursor < len(messages) and isinstance(messages[cursor], ToolMessage):
            covered.add(messages[cursor].tool_call_id)
            cursor += 1

        expected = {tool_call["id"] for tool_call in message.tool_calls}
        if expected.issubset(covered):
            # 工具调用与工具结果一一配对，这条消息是合法的
            continue

        orphan_ai_ids.add(message.id)
        if message.text and message.text.strip():
            # 有可展示文本 → 原地改写为纯文本消息，保留内容
            rewrite_messages.append(message)
        else:
            # 没文本 → 整条删除
            delete_ids.append(message.id)

    # 2.再判定孤儿工具结果消息（没有对应的工具调用）
    for index, message in enumerate(messages):
        if not isinstance(message, ToolMessage):
            continue
        if message.id in delete_ids:
            continue

        matched = False
        for previous in messages[:index]:
            if not isinstance(previous, AIMessage):
                continue
            # 被删除或被改写的助手消息不再携带 tool_calls，不能作为配对来源
            if previous.id in orphan_ai_ids:
                continue
            if any(
                tool_call["id"] == message.tool_call_id
                for tool_call in (previous.tool_calls or [])
            ):
                matched = True
                break

        if not matched:
            delete_ids.append(message.id)

    return delete_ids, rewrite_messages

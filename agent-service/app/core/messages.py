"""对客文案的**唯一事实来源**。

**为什么放在 core 层（最底层）：**
core 是所有层的地基（common / modules / agents 都建立在它之上），文案常量放在这里，
所有层都能引用而不产生反向依赖。反过来若放在 `common/error_responses.py`，
`core/exceptions.py` 里的 `SystemException.message` 就要反向依赖 common，破坏分层。

**为什么要集中：**
同一个"服务故障"过去分散在五处各写一句（`core/exceptions.py`、`common/error_responses.py`、
`modules/chat/service.py`、`agents/orchestrator.py`、`agents/middleware.py`），结果同一个故障
在 REST 路径与 SSE 路径说两套话，`orchestrator.py` 与 `chat/service.py` 还逐字重复了同一句。
集中之后，"同一失败原因 → 同一句文案"从"靠自觉"变成"只有一个地方能改"。

**约束（改动前务必先读）：**
- 这些常量是**对外**文案，会原样出现在错误响应体里 ——
  绝不能塞堆栈、内部路径、SQL、连接串、密钥或第三方服务的原始报错；
- 一句文案只描述**一类失败**，不要写成万能兜底 ——
  用户自己的错绝不能被描述成"服务器内部错误"。
"""

# 系统异常（依赖挂了：数据库、向量库、模型服务、第三方 HTTP 服务……）的固定文案。
# 对应 `SystemException.message`；REST 路径与 SSE 流内路径用的是同一句，
# 同一个依赖故障在任何入口都说同一句话。
SYSTEM_ERROR_MESSAGE = "服务暂时不可用，请稍后重试"

# 未预期异常（代码 bug，未被归类的失败）的固定文案，对应 500 响应。
# 用户报障时还能拿到响应体里的 `trace_id` 错误编号，两样合起来才够定位。
INTERNAL_ERROR_MESSAGE = "服务器内部错误，请稍后重试"

# 业务异常（用户输入不满足业务规则）没写具体消息时的兜底文案。
# 语气必须是"你这边需要改一下"——写成"服务器内部错误"就是把用户的错
# 说成系统的错，监控也会把用户输入问题计入服务端故障率。
BUSINESS_FALLBACK_MESSAGE = "请求无法处理，请检查后重试"

# 流式对话里"助手整体不可用"的友好话术。
# 用途：对话场景的提示与日志说明（例如意图识别失败时说明本轮会以错误事件收尾）。
# 注意：**流内错误事件 `message` 字段取的是归类结果对应的固定文案**
# （系统异常 → SYSTEM_ERROR_MESSAGE），不是本常量 —— 那是错误事件的对外契约。
CHAT_SERVICE_ERROR_MESSAGE = "智能助手暂时开小差了，请稍后再试~"

# 工具执行失败（未被归类的代码缺陷）时给模型看的固定文案。
# 三类失败分三种话术：
#   依赖故障 → SYSTEM_ERROR_MESSAGE（"等一会儿就好"）；
#   业务失败 → 该业务异常自己的可行动消息（"换个参数就好"）；
#   未归类   → 本常量（不暗示"稍后重试就能成功"，那是在掩盖代码 bug）。
TOOL_FAILURE_MESSAGE = "工具暂时不可用，请稍后再试"

# conversation-session Specification

## Purpose

定义安心保后端「会话（thread）」的身份契约：会话 ID 的规范形式、进入 LangGraph / Checkpointer 之前的类型要求、同一会话在"对话写入 / 历史查询 / 历史删除"三处必须使用的同一个键，以及由此产生的"不得刷序列化告警"的外部约束。

## Requirements

### Requirement: 会话 ID 的规范形式

会话 ID MUST 有且只有一种规范形式：**小写、带连字符的 UUID 字符串**（形如 `991aec9b-91db-45bc-8a0d-91ed6243a278`）。同一会话 ID 的任何书写变体（大写字母、带 `{}`、带连字符的完整形式、带 `urn:uuid:` 前缀）MUST 被归一为同一个规范字符串。

会话 ID MUST NOT 以 `UUID` 对象、任何其它非字符串类型进入会话记忆层。系统 MUST NOT 依赖会话记忆组件内部的隐式类型转换来兜底。

非法格式的会话 ID MUST 被当作"会话不存在"处理——按业务异常返回，MUST NOT 触发服务端 500。

#### Scenario: 同一 ID 的不同书写变体归一为同一个键

- **WHEN** 分别用 `991aec9b-91db-45bc-8a0d-91ed6243a278`、`991AEC9B-91DB-45BC-8A0D-91ED6243A278`、`{991aec9b-91db-45bc-8a0d-91ed6243a278}` 三个写法请求同一个会话
- **THEN** 三者命中同一个会话，读取到的历史消息完全一致

#### Scenario: 会话 ID 以字符串形式进入会话记忆层

- **WHEN** 一次对话把会话 ID 交给会话记忆组件
- **THEN** 交给会话记忆组件的会话 ID 是字符串类型，MUST NOT 是 UUID 对象或其它非字符串类型

#### Scenario: 非法格式的会话 ID 按不存在处理

- **WHEN** 请求携带一个不是合法 UUID 的会话 ID
- **THEN** 系统按"会话不存在"返回业务异常响应，MUST NOT 返回 500，也 MUST NOT 触发数据库层的类型错误

### Requirement: 同一会话在各入口使用同一个会话记忆键

会话的"对话写入"、"历史消息查询"、"历史消息删除"三处操作 MUST 使用**同一个**规范化的会话 ID 作为会话记忆层的键。三处 MUST NOT 各自使用不同的书写形式（尤其是 MUST NOT 一处用 UUID 对象、另一处用原始 URL 字符串）。

会话记忆的持久化 MUST 以规范字符串为键；同一会话在任意入口下的读写 MUST 落在同一份记录上，MUST NOT 出现"写进去了但查不到"或"删不掉"的分裂。

#### Scenario: 对话写入后能查到同一份历史

- **WHEN** 用户在一个会话里完成一轮对话，随后查询该会话的历史消息
- **THEN** 查询到的是刚才这轮对话写入的记录，MUST NOT 为空

#### Scenario: 历史删除能删掉对话写入的记录

- **WHEN** 用户在一个会话里完成一轮对话，随后删除该会话的历史消息
- **THEN** 该会话的历史消息被彻底删除，MUST NOT 残留

#### Scenario: 同一会话的读写落在同一份记录上

- **WHEN** 对同一个会话分别用不同书写形式的 ID 执行"对话写入"与"历史查询"
- **THEN** 两处命中的是同一份会话记录，MUST NOT 因书写形式不同而分裂成两份

### Requirement: 会话 ID 类型不符不得产生序列化告警

会话 ID 的类型契约被违反时（例如把 UUID 对象交给期望字符串的字段），系统 MUST NOT 产生 `PydanticSerializationUnexpectedValue` 之类的序列化告警，此类告警 MUST NOT 出现在服务端运行日志中。

序列化告警意味着"传给下游的类型与下游的声明不一致"，它会把一个潜在的 500（类型不匹配在 SQL 层炸掉）伪装成一条无害的日志——系统 MUST 让这类问题在开发期就以断言/异常的形式暴露，而不是降级成日志噪音。

#### Scenario: 一轮对话不产生序列化告警

- **WHEN** 发起一轮完整的流式对话（含意图识别与工作流执行）
- **THEN** 服务端运行日志中 MUST NOT 出现 `field_name='thread_id'` 的 `PydanticSerializationUnexpectedValue` 告警

#### Scenario: 历史查询与历史删除不产生序列化告警

- **WHEN** 查询一个会话的历史消息并删除该会话的历史消息
- **THEN** 服务端运行日志中 MUST NOT 出现 `field_name='thread_id'` 的 `PydanticSerializationUnexpectedValue` 告警

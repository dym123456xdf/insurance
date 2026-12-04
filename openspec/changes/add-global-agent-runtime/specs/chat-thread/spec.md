# Spec Delta

## Purpose

定义安心保后端会话管理接口的对外契约：会话的归属校验规则、五个会话接口对 Agent 的依赖边界与各自在 Agent 未就绪时的行为，以及历史消息的返回结构。

## ADDED Requirements

### Requirement: 会话归属校验
系统 SHALL 只允许用户访问属于自己的会话。会话不存在或不属于当前用户时 MUST 返回业务错误 `CHAT_THREAD_NOT_FOUND`（HTTP 400），且 MUST NOT 在响应中透露该会话是否存在。

#### Scenario: 访问他人会话
- **WHEN** 用户 A 请求属于用户 B 的会话（删除、重命名或查询历史）
- **THEN** 返回 HTTP 400，业务错误码为 `CHAT_THREAD_NOT_FOUND`

#### Scenario: 访问自己的会话
- **WHEN** 用户 A 请求属于自己的会话
- **THEN** 返回该会话的数据，HTTP 200

### Requirement: 不依赖 Agent 的会话接口始终可用
创建会话、查询会话列表、重命名会话 SHALL 仅依赖业务数据库。Agent 未就绪时这三个接口 MUST 仍然正常返回（HTTP 200），MUST NOT 返回 500。

#### Scenario: Agent 未就绪时查询会话列表
- **WHEN** Agent 未就绪，用户查询自己的会话列表
- **THEN** 返回 HTTP 200 与该用户的会话列表，按最近更新时间倒序排列

#### Scenario: Agent 未就绪时创建会话
- **WHEN** Agent 未就绪，用户创建会话
- **THEN** 返回 HTTP 200 与新建的会话

#### Scenario: Agent 未就绪时重命名会话
- **WHEN** Agent 未就绪，用户重命名自己的会话
- **THEN** 返回 HTTP 200 与更新后的会话

### Requirement: 依赖 Agent 的会话接口
删除会话 MUST 同时删除该会话在会话状态存储中的历史快照，避免残留的消息状态。查询历史消息 MUST 返回该会话中用户与助手之间的往来消息，MUST NOT 返回工具消息与系统消息。这两个接口 SHALL 在 Agent 未就绪时返回 HTTP 503 与业务错误码 `AGENT_NOT_READY`。

#### Scenario: 删除会话同时清理历史状态
- **WHEN** 用户删除自己的会话，且 Agent 就绪
- **THEN** 会话记录被删除，该会话在会话状态存储中的消息快照同时被删除

#### Scenario: 查询历史消息
- **WHEN** 用户查询自己的会话历史，且 Agent 就绪
- **THEN** 返回 HTTP 200，消息按产生顺序排列，角色区分 `user` 与 `assistant`，工具消息与系统消息不出现在结果中

#### Scenario: 会话尚无消息
- **WHEN** 用户查询一个尚无任何消息的会话历史
- **THEN** 返回 HTTP 200 与空的消息列表

#### Scenario: Agent 未就绪时调用依赖 Agent 的接口
- **WHEN** Agent 未就绪，用户删除会话或查询历史消息
- **THEN** 返回 HTTP 503，业务错误码为 `AGENT_NOT_READY`

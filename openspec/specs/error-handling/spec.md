# error-handling Specification

## Purpose

定义安心保后端对外错误响应的统一契约（响应体结构、错误码、HTTP 状态码语义），依赖类故障到系统异常的映射规则，以及前端从错误响应中提取并展示给用户的错误文案的行为。

## Requirements

### Requirement: 错误响应体结构统一
系统 SHALL 对所有对外错误响应返回统一结构 `{"code": string, "message": string}`，其中 `code` 为机器可读的错误码、`message` 为可直接展示给用户的中文文案。错误响应体 MUST NOT 包含异常堆栈、第三方服务原始报错或任何内部实现细节。

#### Scenario: 业务异常
- **WHEN** 请求触发业务规则校验失败（如访问不存在的会话）
- **THEN** 响应体为 `{"code": "CHAT_THREAD_NOT_FOUND", "message": "当前会话不存在 或者 不属于当前用户"}`

#### Scenario: 系统异常
- **WHEN** 请求因依赖组件故障而失败
- **THEN** 响应体为 `{"code": "SYSTEM_ERROR", "message": "服务暂时不可用，请稍后重试"}`

#### Scenario: 未预期的异常
- **WHEN** 请求触发未被归类的异常
- **THEN** 响应体为 `{"code": "INTERNAL_ERROR", "message": "服务器内部错误，请稍后重试"}`，且响应体中不出现异常堆栈

### Requirement: 请求参数校验失败与 HTTP 异常也遵循统一结构
系统 SHALL 将请求参数校验失败与 HTTP 异常（路由不存在、方法不允许等）也转换为统一错误响应结构，HTTP 状态码 MUST 保持其原本语义。请求参数校验失败的字段级错误详情 MUST 仅记录在服务端日志中，不得返回给客户端。

#### Scenario: 请求参数不合法
- **WHEN** 请求缺少必填参数或参数类型不合法
- **THEN** 响应状态码为 422，响应体为 `{"code": "VALIDATION_ERROR", "message": "请求参数不合法"}`

#### Scenario: 路由不存在
- **WHEN** 请求访问不存在的接口路径
- **THEN** 响应状态码为 404，响应体为 `{"code": "HTTP_ERROR", "message": "..."}`，`message` 为可读的中文文案而非英文原文

#### Scenario: 请求方法不被允许
- **WHEN** 请求以不被支持的方法访问已存在的路径
- **THEN** 响应状态码为 405，响应体遵循统一错误响应结构

#### Scenario: 未授权访问
- **WHEN** 请求因缺少有效身份而失败
- **THEN** 响应状态码仍为 401，响应体遵循统一错误响应结构

### Requirement: 依赖类故障映射为系统异常
系统 SHALL 将基础设施类失败统一映射为系统异常，对外返回 HTTP 503 与错误码 `SYSTEM_ERROR`，MUST NOT 以 500 暴露。此类失败包括但不限于：数据库连接失败、查询失败、提交失败、连接池耗尽超时、底层网络连接失败、会话历史存储（checkpointer）访问失败。

#### Scenario: 数据库查询失败
- **WHEN** 会话查询在数据库层抛出异常
- **THEN** 响应状态码为 503，错误码为 `SYSTEM_ERROR`，响应体不包含数据库原始报错

#### Scenario: 数据库连接池耗尽
- **WHEN** 请求获取数据库连接时等待超时
- **THEN** 响应状态码为 503，错误码为 `SYSTEM_ERROR`

#### Scenario: 会话历史存储访问失败
- **WHEN** 删除会话时访问历史消息存储失败
- **THEN** 响应状态码为 503，错误码为 `SYSTEM_ERROR`

### Requirement: 前端统一提取并展示错误文案
前端 SHALL 通过单一入口从错误响应中提取展示给用户的文案，并 MUST NOT 将数组或对象直接转换为文案。提取入口 MUST 兼容统一错误响应结构、字段级校验错误结构、通用 HTTP 错误结构以及非 JSON 响应体；无法提取出文案时 SHALL 回退到调用方给定的默认文案。不同接口的文案提取行为 MUST 保持一致。

#### Scenario: 后端返回统一错误结构
- **WHEN** 后端返回 `{"code": "CHAT_THREAD_NOT_FOUND", "message": "当前会话不存在 或者 不属于当前用户"}`
- **THEN** 页面展示"当前会话不存在 或者 不属于当前用户"

#### Scenario: 后端返回字段级校验错误
- **WHEN** 后端返回字段级校验错误结构（错误详情为对象数组）
- **THEN** 页面展示可读的错误文案，且不出现 `[object Object]`、`undefined` 等非文案内容

#### Scenario: 响应体不是 JSON
- **WHEN** 服务端或网关返回非 JSON 的错误响应体
- **THEN** 页面展示调用方给定的默认文案

#### Scenario: 不同接口的错误处理一致
- **WHEN** 列表接口、增删改接口与流式对话接口分别遇到错误
- **THEN** 三者使用同一套文案提取逻辑，页面上的错误提示形式一致

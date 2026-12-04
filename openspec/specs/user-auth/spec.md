# user-auth Specification

## Purpose

定义安心保前端的登录交互契约：登录弹窗展示的预填凭据、登录后建立的用户会话身份（用户名、昵称、邮箱），以及这些身份信息在页面上的展示与本地会话缓存的失效规则。

## Requirements

### Requirement: 登录弹窗预填演示凭据
系统 SHALL 在登录弹窗打开时预填演示账号的用户名 `止小惜` 与密码 `123456`，且这两个输入框 SHALL 为只读，用户无法在弹窗内修改。

#### Scenario: 打开登录弹窗
- **WHEN** 用户打开登录弹窗
- **THEN** 用户名输入框显示 `止小惜`，密码输入框显示 `123456`

#### Scenario: 用户尝试修改凭据
- **WHEN** 用户在用户名或密码输入框中尝试输入内容
- **THEN** 输入框不接受输入，值保持为预填的 `止小惜` 与 `123456`

### Requirement: 登录建立默认会话身份
系统 SHALL 在登录成功后建立本地会话，其用户身份 MUST 为：用户名 `止小惜`、昵称 `止小惜`、邮箱 `zhixiaoxi@dym.com`、用户 ID `1`。昵称不得为空。

#### Scenario: 提交登录表单
- **WHEN** 用户点击「登录」按钮提交表单
- **THEN** 系统建立会话，其 `username` 为 `止小惜`、`displayName` 为 `止小惜`、`email` 为 `zhixiaoxi@dym.com`

#### Scenario: 表单校验失败
- **WHEN** 用户名或密码为空、或密码少于 6 位
- **THEN** 系统不建立会话，并在对应输入框下方展示校验提示

### Requirement: 页面展示登录后昵称
系统 SHALL 在登录后的页面头部展示当前会话的昵称，当昵称为空时 MUST 回退展示用户名。展示内容 MUST 反映会话中的昵称，而非硬编码文本。

#### Scenario: 登录后查看页面头部
- **WHEN** 用户登录成功并进入首页、智能顾问页或保单页
- **THEN** 头部展示的名称为 `止小惜`

#### Scenario: 昵称为空时回退
- **WHEN** 会话中的 `displayName` 为空或缺失
- **THEN** 头部展示会话中的 `username`

### Requirement: 本地会话版本化与旧会话失效
系统 SHALL 使用带版本号的本地存储键保存会话，键名 MUST 为 `insurance-mall-auth-v3`。系统 MUST NOT 读取旧版本键 `insurance-mall-auth-v2` 中的会话数据。

#### Scenario: 浏览器中残留旧版本会话
- **WHEN** 用户浏览器中存在由 `insurance-mall-auth-v2` 保存的旧会话
- **THEN** 系统不读取该会话，按未登录状态处理，用户需重新登录

#### Scenario: 登录后刷新页面
- **WHEN** 用户登录成功后刷新页面
- **THEN** 系统从 `insurance-mall-auth-v3` 读回会话并保持登录状态

#### Scenario: 退出登录
- **WHEN** 用户点击「退出」
- **THEN** 系统清除 `insurance-mall-auth-v3` 中的会话数据并回到未登录状态

# Design

## Context

当前登录是完全本地的前端模拟：`AuthModal` 提交后直接返回 `auth.ts` 中写死的 `DEFAULT_SESSION`，`App.tsx` 把它写入 localStorage，三个页面头部读取 `session.user.displayName` 展示。没有后端登录接口，也没有用户表。

关键现状（见 `frontend/src/auth.ts` 与 `frontend/src/AuthModal.tsx`）：

- 演示用户名 `heima` 同时出现在两处：`DEFAULT_SESSION.user.username` 与登录表单的 `initialValues.username`。两处独立维护，改动时容易只改一处、造成"表单显示的用户名"与"登录后的用户名"不一致。
- 会话写入 localStorage，键名 `insurance-mall-auth-v2`（含版本号）。已登录用户的浏览器里存着旧昵称 `黑马-虎哥` 的会话；只改 `DEFAULT_SESSION` 不会影响这些已缓存的会话，页面刷新后仍显示旧昵称。

改动范围见 `specs/user-auth/spec.md`，动机见 `proposal.md`。

## Goals / Non-Goals

**Goals:**

- 登录表单预填值与登录后建立的用户名由同一个来源提供，杜绝两处字面量漂移。
- 浏览器中已缓存的旧会话（旧昵称）自动失效，用户重新登录后看到 `止小惜`。
- 保持"纯前端模拟登录"这一现状不变，不引入任何接口调用或依赖。

**Non-Goals:**

- 不引入真实鉴权（后端登录接口、密码校验、token）。
- 不改动 `agent-service` 与数据库。
- 不改造会话存储机制本身（仍是 localStorage 明文 JSON）。

## Decisions

### 决策 1：用共享常量消除用户名两处定义

在 `auth.ts` 中导出一份默认凭据常量（如 `DEFAULT_CREDENTIALS = { username: '止小惜', password: '123456' }`），`AuthModal` 的 `initialValues` 引用它，`DEFAULT_SESSION.user.username` 也取同一个值。

- 理由：本次需求同时改"表单预填用户名"和"登录后用户名"，而这两者当前是两份独立字面量。抽成常量后只改一处即可保证一致，也顺带消除以后改名的漂移风险。
- 备选方案：直接改两处字面量。改动量更小，但保留了"改一处漏一处"的隐患，且本项目后续还要演示别的账号，不划算。
- 备选方案：把凭据放到环境变量或配置文件。演示项目无多环境凭据需求，反而增加读取链路复杂度，放弃。

### 决策 2：存储键升版（v2 → v3）让旧会话失效

把 `STORAGE_KEY` 从 `insurance-mall-auth-v2` 改为 `insurance-mall-auth-v3`。

- 理由：键名带版本号是现有设计已经采用的失效手法。升版后 `readSession()` 自然读不到旧数据，`clearSession()` 也只会清理新键，无额外分支代码。
- 备选方案：在 `readSession()` 里读 v2 并做一次数据迁移（把旧昵称改写为新昵称）。需要额外的迁移分支与兼容代码，而演示项目没有需要保全的真实用户数据，成本不划算。
- 备选方案：读 v2 后沿用旧昵称，仅在重新登录时刷新。旧昵称会继续残留在页面上，不满足需求。
- 注意：采用升版方案后，旧键 `insurance-mall-auth-v2` 的数据会成为浏览器里的残留垃圾。体积极小且不再被读取，本次不额外清理；如需清理可在 `readSession()` 读不到新键时顺手删除旧键，但这属于可选清理，不纳入本次范围。

### 决策 3：昵称改为 `止小惜`，邮箱一并改为 `zhixiaoxi@dym.com`

需求明确要求用户名与登录后展示名都改为 `止小惜`，邮箱随后被更正为 `zhixiaoxi@dym.com`，与新用户名对应。

- 备选方案：邮箱保持 `heima@example.com` 不变。已被需求方更正，放弃。

## Risks / Trade-offs

- [浏览器中已登录的用户会被强制登出，需要重新登录一次] → 这是让旧昵称失效的必要代价；重新登录后即为新身份，属于预期体验。
- [共享常量被 `auth.ts` 与组件同时引用，若后续把凭据改为运行时来源（如接口下发），需要同步调整两处调用方] → 本次不做接口化；真要改造时 `DEFAULT_CREDENTIALS` 是唯一改动点，收敛了影响面。
- [邮箱是一次性硬编码值，若将来接入真实用户体系需要与账号系统对齐] → 本次为演示态模拟登录，无接口依赖，不影响实现。

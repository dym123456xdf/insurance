# Proposal

## Why

当前登录弹窗预填的用户名是演示账号 `heima`，登录后顶部展示的昵称是 `黑马-虎哥`。现在需要把演示身份统一改为 `止小惜`（密码保持 `123456`），使页面上出现的用户名与登录后展示的名字一致，并让浏览器中已缓存的旧会话失效，避免旧昵称残留在页面上。

## What Changes

- 登录弹窗（`AuthModal`）预填用户名由 `heima` 改为 `止小惜`，密码仍为 `123456`。
- 默认会话（`DEFAULT_SESSION`）中的 `username` 改为 `止小惜`，`displayName` 由 `黑马-虎哥` 改为 `止小惜`。
- 邮箱字段由 `heima@example.com` 改为 `zhixiaoxi@dym.com`。
- 会话本地存储键 `insurance-mall-auth-v2` 升版为 `insurance-mall-auth-v3`，使浏览器中已缓存的旧会话（旧昵称）自动失效，用户重新登录后显示新名字。

## Capabilities

### New Capabilities
<!-- Capabilities being introduced. Use kebab-case for path segments you introduce
     (e.g., user-auth or identity/user-auth) that follow the project's existing
     spec organization. Each creates specs/<capability-path>/spec.md. -->
- `user-auth`: 登录弹窗的预填凭据、登录后会话身份（用户名 / 昵称）以及会话持久化与失效规则。

### Modified Capabilities
<!-- Existing capabilities whose REQUIREMENTS are changing (not just implementation).
     Only list here if spec-level behavior changes. Each needs a delta spec file.
     Use the exact existing path under openspec/specs/. Leave empty if no requirement
     changes. A change with no capabilities at all (pure refactor, tooling, docs)
     must set `skip_specs: true` in its .openspec.yaml - openspec validate rejects
     a zero-delta change without that marker. Do not invent a requirement just to
     satisfy validation. -->
（无：项目当前尚未建立任何 spec，本次为首个能力规格。）

## Impact

- 代码：
  - `frontend/src/auth.ts` —— `DEFAULT_SESSION` 的 `username` / `displayName`，以及 `STORAGE_KEY` 升版。
  - `frontend/src/AuthModal.tsx` —— 表单 `initialValues.username`。
- 受影响的展示位（只读消费 `session.user.displayName`，无需改动）：`frontend/src/HomePage.tsx`、`frontend/src/AdvisorPage.tsx`、`frontend/src/ApplicationPage.tsx`。
- 不涉及后端 `agent-service`：当前登录为前端本地模拟（`submit()` 直接返回 `DEFAULT_SESSION`），无接口、无数据库改动。
- 顺带修复前端 lint 工具链：仓库缺少 `eslint.config.js` 且未安装 `typescript-eslint`，导致 `npm run lint` 无法执行（该缺口在本次变更前已存在）。新增 `frontend/eslint.config.js` 并补充 `typescript-eslint`、`globals` 两个 devDependency。此项属于工程基建，不改变登录行为，不单独产出 spec。
- 兼容性：本地存储键升版后，历史会话失效，用户需重新登录一次。

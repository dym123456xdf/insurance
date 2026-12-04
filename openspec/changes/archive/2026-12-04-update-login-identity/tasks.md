# Tasks

## 1. 默认凭据与会话身份

- [x] 1.1 在 `frontend/src/auth.ts` 中导出默认凭据常量（用户名 `止小惜`、密码 `123456`），并把 `DEFAULT_SESSION.user.username` 改为 `止小惜`、`displayName` 改为 `止小惜`、`email` 改为 `zhixiaoxi@dym.com`。验证：阅读 `auth.ts` 确认三处字面值正确，且 `displayName` 非空。
- [x] 1.2 把 `frontend/src/AuthModal.tsx` 中表单的 `initialValues` 改为引用第 1.1 步导出的默认凭据常量，删除硬编码的 `heima`。验证：在 `frontend/src` 下 grep `heima` 与 `黑马`，均不再出现；两个输入框仍为 `readOnly`。

## 2. 本地会话升版

- [x] 2.1 把 `frontend/src/auth.ts` 中的 `STORAGE_KEY` 由 `insurance-mall-auth-v2` 改为 `insurance-mall-auth-v3`，并确认 `readSession` / `saveSession` / `clearSession` 三处均使用该常量。验证：grep 确认 `insurance-mall-auth-v2` 不再作为存储键出现。

## 3. 验证与回归

- [x] 3.1 在 `frontend` 目录执行 `npm run build`（含 `tsc -b` 类型检查），确认类型检查与打包均无报错。验证：命令退出码为 0，产物正常生成。
- [x] 3.2 启动 `npm run dev` 走通登录全流程：登录弹窗预填显示 `止小惜` 与 `123456` 且不可编辑，点击「登录」后首页、智能顾问页、保单页头部均展示 `止小惜`，点击「退出」后回到未登录状态。验证：已用 Playwright 对真实页面逐项断言，16 项检查全部通过。
- [x] 3.3 验证旧会话失效：先在浏览器 localStorage 写入 `insurance-mall-auth-v2` 的旧会话数据，刷新页面后应回到未登录状态（不显示旧昵称 `黑马-虎哥`）；重新登录后 localStorage 中写入的是 `insurance-mall-auth-v3`。验证：已用 Playwright 断言旧键不被读取、页面不出现旧昵称、重新登录后写入 v3。
- [x] 3.4 修复 `npm run lint` 无法执行的问题：仓库缺少 `eslint.config.js`，且未安装 `typescript-eslint`（ESLint 9 flat config 解析 TS/TSX 需要该 parser），该缺口在本变更之前就存在。已确认纳入本次变更：新增 `frontend/eslint.config.js`（Vite React-TS 官方模板的 flat config）并执行 `npm i -D typescript-eslint globals`。验证：`npm run lint` 对全仓库零报错退出。

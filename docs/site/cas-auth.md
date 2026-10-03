# CAS 登录（#t76）

CAS 3.0 用 service ticket 登录。每个租户一条 HTTPS CAS 服务器配置。回调只绑定用户名相同的已有本地用户，不自动开户。

## 行为

- `server_url` 必须是 HTTPS，不能带用户信息、查询串或片段。
- `/login` 与 `/p3/serviceValidate` 都带相同的 `service`。票据只接受 `ST-` 开头的短票据。
- serviceValidate 响应若含 DOCTYPE / ENTITY，或没有 `authenticationSuccess`，一律失败。
- `next` 只接受站内相对路径，`//` 会被改回 `/assets`。
- 失败重定向只带「无法登录」，不带回 CAS 票据。
- 已开启 TOTP、短信或邮件 MFA 时，交换票据后仍进入对应二次验证。

## 接口

- `GET/PUT /api/v1/auth/cas/settings`：管理员配置，需要 `admin`。
- `GET /api/v1/auth/cas/login-options`
- `GET /api/v1/auth/cas/start`
- `GET /api/v1/auth/cas/callback`
- `POST /api/v1/auth/cas/exchange`

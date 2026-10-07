# JanusGate 管理员手册

本手册记录当前管理后台和运维侧可依赖的能力边界。更细的 API 字段以 `docs/api-contract.md` 和 OpenAPI 为准。

配套截图证据见 `admin-screenshots.md`，用于确认管理员手册中的 License / Edition、审计报表、会话回放、Tenancy、账号轮换和 SSH CA 说明都能对应到真实控制台状态与回归测试。

## 登录与权限

- 所有受保护 API 默认使用 Bearer access token。
- 管理接口要求当前用户具备对应权限或 `admin`。
- 普通用户不能审批自己的 JIT 申请，也不能读取他人的申请、grant、会话或审计详情。

### 认证源

- OIDC 和通用 OAuth2 配置只允许 `admin` 访问；Client Secret 只以密文保存，设置接口和页面不回显明文。
- OAuth2 使用 authorization-code + PKCE；授权状态和登录 ticket 通过 Redis 一次性消费，回调只按当前租户的既有用户邮箱绑定，不自动创建用户。
- LDAP 登录仅在显式启用 LDAPS 配置后作为本地密码认证失败时的 fallback，服务账号搜索和用户 bind 均有超时，且不自动 provisioning。
- OAuth2/OIDC 登录完成后复用现有 TOTP challenge；未完成配置或回调校验失败时 fail-closed 返回登录错误。

## 资产、账号与会话

- 资产页面用于查看平台、资产和 JIT 申请入口。
- 账号托管页面只展示 Vault `secret_id` 引用，不展示凭据明文。
- 会话页面展示当前用户可见会话，并支持读取指定录制 ID 的命令时间线。
- 会话录制命令摘要会脱敏 token、password、secret、credential 等赋值文本。

## 通知渠道

设置页提供「通知渠道」「系统消息订阅」「站内信」三块。渠道管理需要 `webhooks:read` / `webhooks:write` 或 admin；订阅需要 `notifications:read` / `notifications:write` 或 admin；站内信只返回当前登录用户自己的消息。

- IM（钉钉 / 飞书 / Lark / 企微 / Slack）只允许官方 host；机器人凭据从 URL 剥离后加密保存，响应与页面不回显。
- 邮件 / 短信只走 HTTPS 网关 Bearer，不直连 SMTP。
- 通知规则不能绑定站内信渠道；站内信通过系统消息订阅并必须指定接收人。
- 投递失败进入 #t47 已有的重试 / dead-letter；错误不泄露 payload、token 或下游响应体。

配套 API 与错误码见 `docs/api-contract.md` 与 [通知渠道](notification-channels.md)。

## License / Edition

`GET /api/v1/admin/license-summary` 只允许 `admin` 读取当前 configured/effective edition、license status、启用能力和禁用能力。若已通过 `POST /api/v1/admin/license-config` 写入持久化配置，摘要优先读取 DB 中的激活配置；否则回退环境变量。

前端 Settings 页已提供最小 License lifecycle 表单，可选择 `community` / `enterprise`，以及 `hmac` / `ed25519` / `external-http` verifier，并提交 license key、signing secret 或公钥到 `POST /api/v1/admin/license-config`。`external-http` 模式只通过页面提交 opaque license key；HTTPS validation endpoint 和 service token 仍从环境读取，不通过页面提交或写入 DB。提交后页面只刷新脱敏 `LicenseSummary`，不会展示请求中的 license key、signing secret、公钥或原始 payload。

External license service evidence 固定在 `docs/site/fixtures/license-operations-evidence.json`。该 manifest 只要求记录 external validation endpoint owner、SLA / support window、timeout budget、fail-closed drill、key custody owner、rotation cadence 和 revocation process；不得记录 license key、signing secret、validation token、私钥或原始授权 payload。

每次成功写入 license 配置都会追加 `admin.license_config.updated` 审计事件，记录 configured/effective edition、license status、verifier、license key / signing material / public key 是否已配置以及启用 feature 列表。审计 metadata 不保存 license key、signing secret、公钥或原始 payload。

版本验签支持两种本地可审计模式和一种外部授权服务模式：

- `JANUSGATE_LICENSE_VERIFIER=hmac`：使用 `JANUSGATE_LICENSE_SIGNING_SECRET` 校验 HMAC-SHA256 license。
- `JANUSGATE_LICENSE_VERIFIER=ed25519`：使用 `JANUSGATE_LICENSE_PUBLIC_KEY` 校验离线 Ed25519 license，适合不在部署环境保存签名私钥的交付模式。
- `JANUSGATE_LICENSE_VERIFIER=external-http`：使用 `JANUSGATE_LICENSE_VALIDATION_URL` 调用外部 HTTPS 授权服务，只发送 opaque license key；`JANUSGATE_LICENSE_VALIDATION_TOKEN` 必须通过环境密钥注入，服务不可用或响应无效时 fail-closed 回退 community。

安全边界：

- 响应不返回 license key。
- 响应不返回 signing secret。
- 响应不返回 license public key。
- 响应不返回外部 validation token。
- 响应不返回原始 license payload。
- `JANUSGATE_EDITION=enterprise` 但 license 缺失、过期或签名无效时，effective edition fail-closed 回退到 `community`。
- `POST /api/v1/admin/license-config` 只返回脱敏 `LicenseSummary`，不回显请求中的 license key、signing secret、公钥或原始 payload。
- `admin.license_config.updated` 审计事件只记录脱敏布尔/状态摘要，不写入商业授权密钥材料。

## 审计与报表

- 审计日志页展示当前租户事件列表和报表摘要。
- 审计页「报表中心」可运行 `audit-summary` / `soc2-access` 模板，结果不含 metadata / message / resource_id / session_id。
- SOC2 合规报表导出只返回事件 ID、hash chain 边界、签名和 WORM 归档元数据，不返回原始 metadata、message、resource_id 或 session_id 明细。
- 正式 #t54 云签章配置 `COMPLIANCE_REPORT_SIGNER_PROVIDER=aws-kms`（AWS KMS MAC）。`external-hmac` / `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 仅开发边界，**不算**云 KMS 签章。篡改报表摘要后 `verify` 必须失败。
- 设置页提供用户偏好、资源标签、白名单系统配置和泄露密码库（只展示 SHA-256）。
- 本地密码历史：自助改密与管理员重置本地影子时拒绝复用当前或近 5 条；错误文案「不能使用最近用过的密码」；响应不回显 hash。

## 运维门禁

- 本地快速检查优先运行 `git diff --check`。
- 后端改动运行 `ruff check .`、`mypy app` 和 `pytest -q`。
- 前端改动运行 `npm run lint`、`npm run typecheck`、`npm test -- --run` 和 `npm run build`。
- 部署/Helm 改动运行 `docker compose config`、`helm lint deploy/helm/janusgate` 和相关 Phase 5 smoke 脚本。

## 截图证据

- Settings - License / Edition：确认 configured/effective edition、license status 和 feature 列表可见，且不泄露 license key。
- Settings - License lifecycle：确认保存 License 配置后只展示脱敏摘要，不回显 license key、signing secret 或公钥。
- Audits - SOC2 report export：确认报表摘要、下载动作和签名摘要可见，且不展示原始审计 metadata。
- Sessions - recording command timeline：确认录制命令时间线和脱敏输出可见，且不展示原始 secret。
- Tenancy - organization inventory：确认 Organization、Team、Project 和租户边界可见，且不出现跨租户或真实客户域名。
- Accounts - credential rotation custody：确认 Vault secret 引用、轮换记录和调度动作可见，且不出现凭据明文。
- SSH CA - trust bundle and certificates：确认 SSH CA、公钥 trust bundle 和 issued certificate 可见，且不出现 CA 私钥或 Vault 私钥引用。


## 登录申请与资产登录复核

控制台「审批流」可配置类型「登录申请」「资产登录复核」（同类型最多一启用，只绑用户）。登录 ACL / 资产登录 ACL 动作可选「复核」。登录页命中复核显示「登录待复核」并可「申请登录」；资产连接拦截显示「资产登录待复核」并可「申请资产登录复核」。通过后需在 8 小时内自行重新登录/重新连接（不代登代连）。

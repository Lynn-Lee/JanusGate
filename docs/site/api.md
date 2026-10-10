# JanusGate API 文档

API 文档由稳定契约和自动导出的 OpenAPI 共同组成：

- 稳定契约：`docs/api-contract.md`
- OpenAPI 生成：`scripts/export-openapi-json.sh`
- 默认输出：`docs/site/openapi.json`
- 静态发布包：`scripts/build-docs-site.sh dist/docs-site`

## 生成 OpenAPI

```bash
scripts/export-openapi-json.sh docs/site/openapi.json
```

脚本会从 FastAPI `app.main` 导出 schema，并设置一次性测试 `SECRET_KEY`，避免开发机必须预先写入真实密钥。

## 生成静态发布包

```bash
scripts/build-docs-site.sh dist/docs-site
```

该 smoke 会重新导出 OpenAPI，把 `docs/site/*.md` 复制到发布目录，并写入 `manifest.json`，供后续静态站点生成器或 artifact 发布流程消费。

## 主要 API 分组

- Auth：`/api/v1/auth/login`、refresh、MFA、当前用户和 API key。
- Auth sources：`/api/v1/auth/oidc/*`、`/api/v1/auth/oauth2/*`、`/api/v1/auth/radius/*`、`/api/v1/auth/cas/*`、`/api/v1/auth/saml/*` 与 `/api/v1/auth/passkeys/*`。OIDC 与 OAuth2 使用 PKCE/state 和一次性登录 ticket，只绑定已有用户。RADIUS、CAS、SAML2 与通行密钥同样不自动开户。Client Secret、RADIUS 共享密钥和断言原文不在响应中返回。设置接口校验失败只返回白名单错误文本或异常类名；start 和回调失败仍是「无法登录」。双因素、改密，以及工作流、RBAC、治理、资产协议、RADIUS、通行密钥、SSH 证书和命令检索的 `detail` / `message` 同样只留白名单或类名。安全密钥审计 metadata 的 `reason` 使用同一规则。邮件与短信验证码只存 HMAC 摘要。
- Assets：`/api/v1/assets/`、平台列表和受控连接测试。`PUT /api/v1/assets/{asset_id}/favorite` 与 `DELETE /api/v1/assets/{asset_id}/favorite` 幂等收藏或取消；`GET /api/v1/assets/?favorite=true` 只返回当前用户仍有 connect 授权的收藏，每一项带 `is_favorite`。无授权和跨租户返回 404「资产不存在」。收藏不创建 AssetPermission。
- Zones：`/api/v1/zones/` 与 `gateway-candidates`。详见[网域与网关](zones.md)。
- Sessions：`/api/v1/sessions/`、connection token、`POST /api/v1/sessions/graphical-token`、图形 WebSocket、会话创建与关闭。详见[图形通道](connectors-graphical.md)。
- Workflow/JIT：`/api/v1/workflows/requests`、审批、拒绝、撤销和 active grants。
- Accounts：`/api/v1/accounts/`、账号轮换、网关账号校验、封存备份与 `POST /api/v1/accounts/{account_id}/backups/{backup_id}/restore`。恢复只返回新的 `secret_id`。详见[账号自动化](account-automation.md)。
- Tenancy：`/api/v1/tenancy/organizations`、teams、projects。
- SSH CA：`/api/v1/ssh-certificate-authorities/`、trust bundle 和 `/api/v1/ssh-certificates/`。
- Audit：`/api/v1/audits/events`、`/operate-logs`、`/activity-logs`、`/password-changes`、`/job-logs`、`/login-sessions`、`/reports/summary`、`/reports/compliance`。资产增删改、账号增改和发起轮换写 `operate`；自助改密与 `credential.rotate` 写 `password_change`；playbook / adhoc 终态写 `job`；登录成功/失败、登出和强制下线写 `activity`。活动日志按 `sequence_number` 降序分页；登录会话按签发时间倒序分页。其它分类列表和合规报表仍升序。`POST /api/v1/auth/logout` 吊销当前登录会话。`POST /api/v1/audits/login-sessions/{sid}/revoke` 仅 admin。摘要和 metadata 不含口令或密钥。详见[审计类型](audit-types.md)。
- Automation：`/api/v1/automation/jobs/asset-scans`、credential rotations、playbooks 和 job runs。
- Account automation：`/api/v1/automation/jobs/account-verifies`、`account-pushes`、`account-checks`、`account-change-secrets`、`account-removes`、`account-gathers`；队列只携带账号/资产 ID，远端失败 fail-closed。
- Admin：`/api/v1/admin/license-summary` 与 admin-only `POST /api/v1/admin/license-config`。
- Governance：`/api/v1/governance/labels/`、`/settings`、`/preferences`、`/leak-passwords`、`/reports`；详见[平台治理](platform-governance.md)。本地密码历史见同页「本地密码历史」。
- RBAC：`/api/v1/rbac/` 角色、绑定、对象权限与 `GET /api/v1/rbac/effective`。详见[RBAC 角色与权限](rbac.md)。
- ACL：命令过滤、数据脱敏，以及登录、资产登录、连接方式 overlay。判定进入 PolicyDecisionService。SSH/K8s/PTY/DB 在执行前调用。详见[命令过滤 ACL](acl-command-filter.md)。
- Asset tree / AssetPermission：`/api/v1/asset-nodes/`、`/api/v1/asset-nodes/{node_id}/assets`、`/api/v1/asset-nodes/{node_id}/permissions`、`/api/v1/asset-permissions/by-asset/{asset_id}` 和 `/api/v1/asset-permissions/{permission_id}`；详见[资产树与 AssetPermission](asset-tree-authorization.md)。
- Notification channels：`/api/v1/webhook-endpoints/`、`/api/v1/notification-rules/`、`/api/v1/notification-subscriptions/`、`/api/v1/notification-events/`、`/api/v1/notification-deliveries/` 与 `/api/v1/in-app-messages/`；详见[通知渠道](notification-channels.md)。
- Session sharing / endpoint routing：`/api/v1/session-sharing/*`、`/api/v1/endpoints/` 与 `/api/v1/endpoint-rules/`；分享控制面和端点规则均按租户隔离，连接材料不出现在响应。
- Command search：默认数据库全文检索，也可通过 `COMMAND_SEARCH_BACKEND=elasticsearch` 接入 HTTPS Elasticsearch/OpenSearch 搜索后端；租户 filter 和 fail-closed 语义固定。

## 错误响应

常见错误统一返回 `ErrorResponse`：

```json
{
  "code": "UNAUTHORIZED",
  "message": "用户名或密码错误",
  "detail": "用户名或密码错误",
  "request_id": ""
}
```

前端和外部集成应优先读取 `code` 做稳定分支，不要解析本地化 `message`。

业务接口的 `message` 与 `detail`，以及安全密钥审计 metadata 的 `reason`，只包含白名单错误码、固定提示或异常类名。异常原文只进脱敏日志。脱敏覆盖口令赋值、PEM、Bearer/JWT、SAML 断言、URL 中的 `user:secret@host`，以及 DBAPI `[parameters: ...]`。未捕获的 `ValueError` 仍返回 `VALIDATION_ERROR`。登录限流的 401/429/503 正文不变。

口令登录、登录申请、二次验证、安全密钥断言和通行密钥登录超限时返回 `429`。正文 `code` 为 `LOGIN_RATE_LIMITED`，并带 `Retry-After: 60`。机器可读定义在 `docs/site/openapi.json` 对应路由的 `responses`。

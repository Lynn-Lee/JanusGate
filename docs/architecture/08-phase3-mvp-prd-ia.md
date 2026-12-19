# 控制台信息架构

Phase 3 当时把控制台收成 6 个页面，用来证明登录、资产、JIT、会话、撤销和审计这条链路。那 6 页已经存在。当前 `frontend/src/App.tsx` 的路由比当时更多。

## 当前路由

| 路径 | 页面 |
|---|---|
| `/login` | 登录。本地口令、TOTP、邮件验证码、短信验证码、OIDC、OAuth2、LDAP、RADIUS、CAS、SAML2、通行密钥 |
| `/assets` | 资产、协议和所属网域 |
| `/accounts` | 账号、轮换、网关校验、备份和恢复 |
| `/sessions` | 会话、命令时间线、图形录像下载、会话共享 |
| `/workflow` | JIT 申请审批，以及资产授权和命令复核的多级步骤 |
| `/tenancy` | 组织、团队、项目 |
| `/ssh-ca` | SSH CA、trust bundle、临时证书 |
| `/audits` | 审计、分类日志、报表和 SOC2 导出 |
| `/jobs` | 作业中心 |
| `/settings` | 设置。含网域、ACL、审批流、通知渠道、认证源、RBAC、标签（Phase 3 历史口径；License 商业授权已随 E-6b 下线，见 `docs/site/license-compliance.md`） |

开发服务把 `/api` 和 `/health` 代理到后端。会话页读 `GET /api/v1/sessions/`。创建会话前先换短期 connection token。图形会话走 `POST /api/v1/sessions/graphical-token`。

## 当时的主链路

登录、资产列表、JIT 申请、审批、创建会话、撤销、查看审计，这条链路仍由 `backend/tests/test_phase3_api_smoke.py` 覆盖。后来加上的账号、网域、作业、图形通道和认证源不在那条 Phase 3 smoke 里，它们有各自的测试。

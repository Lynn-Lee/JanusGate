# JanusGate 最终评估基线（v1.0）

> 基线：`dev` `e4c0276d0`（2026-10-10）。来源：四方独立评估（本会话、GLM-5.4、Qwen4-Max、专家团）交叉核对与代码复核。
> 本文件是后续开发、审核、测试的唯一评估基线。

## 1. 结论摘要

| 口径 | 结论 |
|---|---|
| 代码侧完成度 | 约 75–85% |
| 可交付 / 现场验收完成度 | 约 25–35% |
| 与 JumpServer 功能等价 | 0 个域等价，19 个域部分实现 |
| 安全漏洞 P0 | 0 条（未做动态渗透） |
| 交付级 P0 阻断 | 4 条：部署无迁移、无首管理员引导、无前端部署产物、通知投递 worker 未接线 |
| 基线门禁 | ruff/bandit/前端通过；本地 mypy 2.4.0 报 19 errors/10 files；覆盖率 82%；`uv.lock` 失效；远端 CI run `38071624585` 在 HEAD `e4c0276d0` 为 success（当时工具链版本下） |

## 2. 项目性质

- 代码层面是完全重写：`0c2e833d2`（2026-06-29）删除 JumpServer 全部旧代码（-295,364 行），此后 601 个提交重写，当前树无 `apps/` 与 Django 引用。
- 仓库保留 JumpServer 完整 git 历史，`LICENSE` 沿用 GPLv3，README 写 License「待定」；商业化前需法务定案。

## 3. 交付级 P0

| 编号 | 问题 | 证据 |
|---|---|---|
| D-01 | 镜像不含 `alembic/`，Compose/Helm 无迁移步骤，`/health` 不查 DB | `backend/Dockerfile`、`docker-compose.yml`、`deploy/helm/janusgate/` |
| D-02 | 无创建首个管理员/用户途径 | `backend/app/services/auth.py` `create_user` 无调用方 |
| D-03 | 前端无部署产物 | 无 `frontend/Dockerfile` / nginx，Compose/Helm 无前端服务 |
| D-04 | 通知投递 `NotificationDeliveryWorker.run_due_once` 无调用方 | `backend/app/services/notification_delivery_worker.py` |

## 4. 安全与可靠性 P1

| 编号 | 问题 | 证据 |
|---|---|---|
| S-01 | refresh token 走 query、不轮换/无重用检测；前端未接 refresh；access 过期后 logout 401 致 sid 未吊销 | `backend/app/api/auth.py:517-580`、`docs/site/openapi.json`、`frontend/src/auth/AuthContext.tsx`、`frontend/src/api/client.ts` |
| S-02 | JWT 权限快照 30 分钟，RBAC 变更不即时生效 | `backend/app/core/deps.py:104`、`backend/app/api/auth.py:962-992` |
| S-03 | 命令过滤字符串黑名单可绕过且默认放行 | `backend/app/policy/decision.py:213-329` |
| S-04 | 审计链无密钥 SHA-256、首条并发无重试、锁内外部投递、审计事件接口可注入 | `backend/app/api/audits/service.py:515-608`、`backend/app/api/audits/routes.py:60` |
| S-05 | 加密密钥与 `SECRET_KEY` 同源、无版本轮换、`decrypt_field` 失败静默返回密文 | `backend/app/core/security.py:112-136` |
| S-06 | 连接器 enrollment token/mTLS/attestation 未接入 API 强制 | `backend/app/connectors/registry.py`、`backend/app/api/connectors.py`、`backend/app/connectors/sdk.py` |
| S-07 | SIEM 为桩；WORM 默认内存；生产默认 local-hmac/memory store 未禁止；Helm 未暴露 `COMPLIANCE_REPORT_*` | `backend/app/api/audits/service.py:488`、`backend/app/core/config.py`、`deploy/helm/janusgate/values.yaml` |
| S-08 | 令牌存 localStorage，后端无 CSP/安全响应头 | `frontend/src/auth/AuthContext.tsx:67`、`backend/app/main.py` |
| S-09 | `test-connection?asset_id=` 未租户过滤；`GET /users/` 仅凭默认 `assets:read` 列全租户且不分页；`secret_records` 无 `tenant_id` | `backend/app/api/assets.py:191`、`backend/app/api/auth.py:720`、`backend/app/models/vault.py` |
| S-10 | 2FA 挑战票据先消费后验码 | `backend/app/api/auth.py:482-510` |
| S-11 | API Key 可创建但 `verify_api_key` 无调用方 | `backend/app/services/auth.py:199` |
| S-12 | backlog：passkey sign_count、TDS 越界/ORDER、CAS forbid_dtd、登录限流非原子/零限额/并发 bcrypt、TOTP 可重放、安全密钥会话残留、`account.check` PEL、worker 锁与审计键清理、worker `/metrics` | roadmap §4 与对应文件 |
| S-13 | bcrypt 阻塞事件循环；单机 Redis 未设 `socket_timeout`；SFTP 整文件入内存 | `backend/app/core/security.py:25`、`backend/app/core/redis.py:40`、`backend/app/connectors/ssh_sftp.py` |

## 5. 质量与工程 P2

- Q-01：`mypy app` 本地 19 errors；dev 依赖未锁；`uv.lock` 过期；venv 缺 pglast。
- Q-02：测试重度依赖 FakeDB/FakeRedis/sqlite；CI 无真实 PG/Redis；迁移只在 sqlite 验证。
- Q-03：无 E2E；覆盖率 82% 仅超阈值 2pp；低覆盖模块（notification_fanout 37.5%、session_sharing 40.3%、rbac 44.1% 等）。
- Q-04：巨型文件与分层失衡（`workflows/service.py` 1703 行等）。
- Q-05：前端大页面、无权限菜单收敛、过时 Phase 3 MVP 标识。
- Q-06：无 `/health/ready`、Compose 绑 0.0.0.0、无备份演练、无 OTel/Loki、worker 无 `/metrics`。
- Q-07：大表无保留/分区、JSON 列无约束、迁移不分批。
- Q-08：开发态 `echo=True` 打 SQL、前端 DEV fixture 旁路。
- Q-09：死依赖（celery/azure-identity/openai/jinja2/structlog/argon2-cffi）与死配置（`RATE_LIMIT_GLOBAL_PER_MINUTE`、`PASSWORD_EXPIRE_DAYS`）。
- Q-10：文档漂移（任务书 §1 统计、§4.13、`00-final-evaluation.md`、SIEM 桩未标明、License 矛盾）。
- Q-11：全部现场验收未完成（RDP/Windows、S3/MinIO、AWS CMK、Vault HTTPS、K8s 多副本/压测、Alertmanager、升级回滚、真实 IdP/LDAPS/FIDO2 等）。

## 6. 任务计划文件

具体开发、审核与测试任务计划及执行状态见 `docs/qa/remediation-task-plan.md`。

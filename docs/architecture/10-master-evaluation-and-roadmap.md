# JanusGate 研发任务书

> 本文按 `dev` `40385ae9d` 上的代码重写，是后续任务状态的权威记录。
> JumpServer 的历史问题清单在 `00-final-evaluation.md`，不在这里重复。
> 每完成一个功能切片，同一变更里要更新 `docs/site/` 和本文。规则见 `AGENTS.md`。
>
> 产品边界：JanusGate 覆盖 JumpServer 的核心 PAM 能力，不覆盖 Applet、RemoteApp、VirtualApp、xpack 和人脸核验。
> #t78a 审计写入钩子对齐 `dev` `cd5039b6d`。
> #t78b 活动日志与登录会话对齐 `dev` `4b06215cf`。活动日志与登录会话分页补在 rebase 后的 `dev` `e770f7043` 上。
> LDAP `auth_type` 规范化与 `ldap.login_denied` 对齐 `dev` `dc81f72ab`。
> 登录限流实现基线是 `dev` `2abc0be2d`，本变更 rebase 到 `dev` `ca7d0fc81`。用户名失败默认 5 次/分钟，IP 全部尝试默认 30 次/分钟。现场 Redis 与可信代理未验收。
> 管理端用户列表对齐 `dev` `f735b66e4`。只读，清除安全密钥走已有接口。当前二次验证由 `mfa_method.py` 按密码登录链计算；登录路径里的选择分支未改。
> 作业与轮换 `error_code` 改为精确白名单，基线 `dev` `9f8689bd7`。不再用 `^[A-Z][A-Z0-9_]{0,119}$` 或 `isupper()`。
> Automation worker 部署清单对齐 `dev` `7c405ca53`。`worker.enabled` 默认 false。不要在生产把它设为 true，直到现场验收通过。PR2 已作为 #65 合入。宽限后仍 pending 才 `os._exit(1)`。容器宽限 60 秒必须大于 45 秒加 1 秒关闭余量。worker 进程没有 `/metrics`。现场未验收。
> 纳入目标的 19 个功能域都有可运行实现，没有一个达到等价。安全重构的 P0 是 19/20。
> 资产收藏对齐 `dev` `c7be62bd3`（原基线 `0301e0566`，经 `07cc2ab07` rebase 到已合入 #77 的 tip）。迁移 `t80f1a2b3c4d5` 接在 `t76w1a2b3c4d5` 后，唯一 head 改为 `t80f1a2b3c4d5`。见第 4 节第 40 条。第 39 条仍是落库异常原文收口。

## 1. 代码规模

2026-10-07 统计，排除 `__pycache__`。测试数是 `pytest --collect-only` 收集到的条数。

| 指标 | 数值 |
|------|------|
| `backend/app` Python | 197 个文件，38,695 行 |
| `backend/tests` Python | 123 个文件，32,392 行 |
| `frontend/src` | 37 个文件，9,422 行 |
| 测试用例 | 821 collected |

控制台路由：`/login`、`/assets`、`/accounts`、`/sessions`、`/workflow`、`/tenancy`、`/ssh-ca`、`/audits`、`/jobs`、`/settings`。

## 2. 阶段状态

| 阶段 | 状态 | 代码里已经有的 | 还没有的 |
|------|------|----------------|----------|
| Phase 0–3 | 完成 | 评估、FastAPI 基座、JIT、6 页 MVP 与 Go 记录 | — |
| Phase 4 | 代码已落地 | 多租户、账号轮换（失败 `error_code` 只记白名单枚举或异常类名）、SSH CA、连接器心跳、命令录制、WebHook（`last_error` 只留稳定码或异常类名，对齐 `dev` `07cc2ab07`）、审批 DSL、审计汇总、Vault envelope（含 AWS KMS adapter）、Prometheus、JSON 作业队列 | 真实 AWS CMK / 非 dev Vault 现场联调 |
| Phase 5 | 脚本和契约已落地 | Redis token 存储、读副本、HPA/`values-ha` 多副本路径、合规导出（含 AWS KMS MAC 签章路径）、压测脚本+证据 `field_acceptance`、SBOM/Cosign/Trivy、Prometheus→Alertmanager wiring、发布检查+upgrade/rollback 演练脚本、License、文档站 | 真实集群多副本/kill-pod、真实压测证据包、Alertmanager 现场通知演练、准生产发布/破坏性迁移演练；合规云签章现场 CMK |
| Phase 6 | 基础切片已合入；#t70 本刀代码就绪；#t76-B 安全密钥代码已合入；#t78a 审计写入钩子代码已合入；#t78b 活动日志与可吊销登录会话代码已合入；automation worker 消费循环与部署清单部分实现；图形 `failure_reason`、SIEM `siem_delivery_error` 与资产连通性 `error` 已收口（对齐 `dev` `07cc2ab07`）；资产收藏已合入 | #t60–#t79 见第 3 节。对外 HTTP `detail`/`message` 与安全密钥审计 `reason` 不再回显异常原文（第 4 节第 38 条）。落库异常原文见第 4 节第 39 条。资产收藏见第 3.4 节、第 4 节第 40 条与第 5 节 | #t70 现场 Windows/MinIO 环境约束（见 `13`）；#t76-B 真实 FIDO2 硬件未验收；生产 automation worker 部分实现（消费循环、在途续约、续约失败停作业、作业级超时、定时 tick、单例锁、DELCONSUMER、默认关闭的 Compose/Helm 已在代码中；去重键清理未做。宽限后仍 pending 才 `os._exit(1)`，Compose `unless-stopped`、Kubernetes `restartPolicy: Always` 重启，重启后等 360 秒最小空闲才取回。容器宽限 60 秒。worker 没有 `/metrics`。不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。现场未验收，见第 4 节）；#t78b 登录限流代码已合入（实现基线 `dev` `2abc0be2d`，本变更 rebase 到 `dev` `ca7d0fc81`，登录申请与口令登录共用检查点，见第 4 节第 34 条，现场 Redis 与可信代理未验收）；旧 refresh 拉黑，以及登录限流、活动日志、登录会话以外的代理真实 IP 未做；安全密钥作废后的登录会话残留见第 4 节第 30 条；以及第 4 节其余缺口 |

## 3. 任务状态

状态只有三种：完成、代码已合入但目标环境未验收、未做。

### 3.1 Phase 3

| 任务 | 状态 | 代码 |
|------|------|------|
| #t35–#t41 | 完成 | MVP 页面、API 契约、smoke、安全收口、Compose/Helm 门禁、`docs/qa/phase3-go-no-go.md` |

Phase 3 当时的闭环是登录、资产、JIT、会话、撤销、审计。后来的页面不在那次 Go 的范围内。

### 3.2 Phase 4

| 任务 | 状态 | 代码 | 未做 |
|------|------|------|------|
| #t42 多租户 | 完成 | `Organization` / `Team` / `Project`，`scoped_select()`，`/tenancy` | 组织切换 |
| #t43 账号与轮换 | 完成 | 基线 `dev` `9f8689bd7`。`Account`、`CredentialRotation`，`/accounts` 只显示 `secret_id`。失败时 `credential_rotations.error_code` 与同一次 `credential.rotate` / `account.change_secret` 的 `automation_job_runs.error_code` 只存白名单中的精确错误码，否则只存异常类名（截断到 120）。不用正则，也不用 `isupper()`。全大写口令和带前缀的伪造码不落库。历史行清理示例在 `docs/site/admin.md` 与 `docs/site/runbooks.md`，无迁移 | — |
| #t44 SSH CA | 完成 | CA、trust bundle、短期证书签发与撤销，`/ssh-ca` | — |
| #t45 连接器 | 完成 | 心跳、mTLS 指纹、attestation、公钥轮换、SDK | — |
| #t46 会话录制 | 完成 | 命令事件、时间线、检索；输出摘要脱敏 | 真实目标上的图形录像内容 |
| #t47 通知基础 | 完成 | WebHook、规则、投递、重试和死信。渠道扩展在 #t75。`last_error` 只留 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED` 或异常类名（对齐 `dev` `07cc2ab07`） | — |
| #t48 审批策略 | 完成 | 模板、版本、灰度、回滚，以及第 3.4 节列出的 DSL | — |
| #t49 审计报表 | 完成 | `GET /api/v1/audits/reports/summary`，审计页汇总卡 | 告警和 Dashboard |
| #t50 Vault | 代码已合入，现场未验收 | envelope、本地 KMS（仅开发）、**AWS KMS CMK** `Encrypt`/`Decrypt` adapter、Vault KV v2 HTTPS、外部 KMS gateway、break-glass | 真实 AWS CMK 现场 wrap/unwrap + 否定用例；非 dev Vault HTTPS |
| #t51 指标 | 完成 | `GET /metrics`，标签只有 method、路由模板和状态码 | OpenTelemetry、Loki |
| #t52 作业队列 | 完成 | JSON-only Redis Streams。白名单见 #t73 和 #t77。拒绝敏感字段，不用 pickle | — |

### 3.3 Phase 5

| 任务 | 状态 | 代码 | 未做 |
|------|------|------|------|
| #t53 高可用 | 代码已合入，现场未验收 | `SESSION_CONNECTION_TOKEN_STORE=redis`，Sentinel/Cluster，读副本；HPA 与 `replicaCount>1` 均要求 Redis token；一等公民 HA overlay `deploy/helm/janusgate/values-ha.yaml`（`replicaCount: 2`）；`phase5-ha-config-smoke` / `phase5-k8s-multi-replica-smoke`（含 kill-one-pod `/health`）；默认 `values.yaml` 仍 `replicaCount: 1` | **现场 blocker**：无可用 kube context / 真实集群时无法做多副本主链路与 kill-pod token 连续性验收（Studio 仅配置锁） |
| #t54 合规报表 | 代码已合入，现场未验收 | SOC2 JSON 导出、本地/external HMAC（**不算**云签章）、**AWS KMS GenerateMac/VerifyMac**、内存或 HTTPS WORM（含真实 TLS 往返测试） | 真实 AWS HMAC CMK 现场签章/篡改验签；外部 WORM 目标环境 HTTPS |
| #t55 容量 | 代码已合入，现场未验收 | 真实压测脚本 `scripts/phase5-core-api-load-test.sh`；证据模板+`field_acceptance`；fill helper `scripts/phase5-load-test-fill-evidence.sh`；证据校验 `scripts/phase5-load-test-evidence-smoke.sh`；`scripts/phase5-capacity-model-smoke.sh` | **现场 blocker**：无 `JANUSGATE_LOAD_TEST_BASE_URL`/bearer 时无法产出真实证据包（Studio 仅合约锁；模板数字≠现场验收） |
| #t56 供应链与告警规则 | 代码已合入，现场未验收 | Trivy、SPDX SBOM、Cosign；Prometheus 规则 `phase5-runtime-alerts.yaml`；Prometheus→Alertmanager wiring（`phase5-prometheus.yaml` + `phase5-alertmanager.yaml`）；`runtime-alert-evidence.json` 含脱敏 controlled-fire 记录契约；`phase5-runtime-monitoring-smoke` | **现场 blocker**：目标 Prometheus/Alertmanager 上的真实 firable→通知送达演练未执行 |
| #t57 发布检查 | 代码已合入，现场未验收 | 版本号一致性、`scripts/phase5-release-readiness-smoke.sh`；演练脚本 `scripts/phase5-release-upgrade-rollback-drill.sh`（upgrade→health→破坏性迁移检查点→rollback→health）；`docs/site/fixtures/release-drill-evidence.json`；`scripts/check-migrations.sh` downgrade | **现场 blocker**：无 kube context / 未设 `JANUSGATE_RELEASE_DRILL_LIVE=1` 时无法做准生产升级与破坏性迁移回滚演练（Studio 仅配置锁） |
| #t58 License | 完成 | community 默认；enterprise 验签失败则回退。HMAC、Ed25519、external-http。响应不回显密钥 | — |
| #t59 文档站 | 完成 | `scripts/export-openapi-json.sh` 导出 OpenAPI。`scripts/build-docs-site.sh` 做静态站点发布。`scripts/phase5-docs-browser-screenshots-smoke.sh` 校验截图。live PNG 在 `docs/site/assets/screenshots/live-screenshots/`。证据文件是 `docs/site/fixtures/operation-runbook-evidence.json`、`docs/site/fixtures/license-operations-evidence.json`、`docs/site/fixtures/runtime-alert-evidence.json`、`docs/site/fixtures/release-drill-evidence.json` | — |

### 3.4 Phase 6

| 任务 | 状态 | 代码 | 未做 |
|------|------|------|------|
| #t60 迁移基线 | 完成 | Alembic 与 `scripts/check-migrations.sh`。一致性检查走 sqlite | 真 PostgreSQL 上的 `alembic check` 会因 REGCONFIG 失败 |
| #t61 审计落库 | 完成 | `AuditEventModel`，每租户 hash chain。`AuditService` 自己管理会话。`siem_delivery_error` 只留 `SIEM_DELIVERY_FAILED` 或异常类名（对齐 `dev` `07cc2ab07`）；清洗该列不改 hash | — |
| #t62 会话落库 | 完成 | HTTP 使用 `SqlAlchemySessionStore` | — |
| #t63 RBAC | 完成 | 角色、绑定、对象权限、四个内置角色、`GET /api/v1/rbac/effective`、用户组目录 CRUD/成员 | `admin` 仍是通配符（本切片未扩展 admin 绕过组资产门） |
| #t64 资产树 | 完成 | 节点、`AssetPermission`、祖先继承、用户组主体授权与成员解析 | — |
| #t65 ACL | 完成 | 命令过滤、脱敏、登录/资产登录/连接方式 overlay。SSH、K8s、PTY、SQL 在执行前判定 | 全局密码最小长度默认仍是 8。人脸核验不做 |
| #t66 资产类型 | 完成 | 8 类资产，20 条协议（19 种对标协议加 `gpt` 占位） | GPT 不实现 AI 代理 |
| #t67 网域 | 完成 | 网关必须是已批准主机密钥的 SSH 主机。无网关则「无法连接」 | — |
| #t68 K8s TokenRequest | 完成 | 短期令牌，失败不回退长期 token | — |
| #t69 SSH/SFTP | 完成 | `asyncssh`。现代算法、内存私钥、无 TOFU。文件传输写入审计 | — |
| #t70 图形 | 本刀代码已就绪；现场 Windows/MinIO 为 blocker | 一次性 ticket、guacd 代理、RDP NLA/TLS 强制、断线 finalize/abort、控制台内 Guacamole 重放、本地/S3 录像、MinIO smoke（含认证失败 fail-closed）。租约和录像 `failure_reason` 只留白名单码或异常类名（对齐 `dev` `07cc2ab07`）。详见 `11`、`12`、`13` | **现场 blocker（环境约束）**：真/云 Windows（**禁 Win Docker**；Mac/Cursor 云端机无法起 Windows 容器）；可写 OSS 或自有 Compose/K8s 跑 MinIO smoke（**云端机无 Docker/root，不可在云端内起 MinIO 当正式证据**）。代码门可合入；现场证据挂起 |
| #t71 数据库 | 完成（含 Oracle 瘦刀） | PostgreSQL Simple Query + SCRAM-SHA-256；MySQL/MariaDB `COM_QUERY` + `caching_sha2_password`（及 native）；**SQL Server TDS SQL Batch**（Login7）；**Oracle TNS/Net 查询子集**。有 CA 则强制 TLS | 列级 AST 脱敏、MD5/GSSAPI/SSPI/其它 Auth 插件；真 Oracle TTC 现场证据 |
| #t72 K8s exec | 代码已合入，现场未验收 | WebSocket exec + 交互 PTY（默认）+ attach；namespace/TLS/容器建连前强制；弹层「方式」 | 真集群现场交互证据；浏览器完整 xterm 桥接若需另刀 |
| #t73 账号作业 | 完成 | verify、push、check、change_secret、remove、gather、verify_gateway、backup、restore。失败 `error_code` 走同一精确白名单：枚举或异常类名 | 更广风险类型。恢复失败已记 `restore_failed` |
| #t74 工单 | 完成 | `asset_grant`、`command_review`、`login_request`、`asset_login_review`。每流 1–3 级；登录 allow 8h 可多次登；资产登录 allow 一次建连或 8h | 人脸、ITSM、审批绑组 |
| #t75 通知渠道 | 完成 | 钉钉、飞书、Lark、企微、Slack、短信网关、邮件网关、站内信 | 消息模板和投递报表 |
| #t76 认证 | 代码已合入，现场未验收 | 对齐 `dev` `cc10d9535`。OIDC、LDAP、OAuth2、RADIUS、CAS、SAML2、通行密钥、邮件验证码、短信验证码，以及 FIDO2 安全密钥第二因子（ES256；有密钥时只走密钥，删光或管理员清除后回落）。登记成功后用 `users.sessions_revoked_at` 按会话 id 作废其它登录会话和 refresh（含同一秒的其它会话），保留当前会话；不改 `password_changed_at`。Redis 不可用或连接失败时当前会话也要重新登录，访问校验返回 401。保留记录不少于 refresh 的 7 天寿命。管理员清除不撤销。LDAP 首登自动开户（`LDAP_AUTO_PROVISION`，默认关；零权限、冲突拒绝、审计 `user.provisioned`；假 LDAP 测试），其余认证源只绑定已有用户。没有安全密钥时 TOTP 优先于短信，短信优先于邮件。本刀在 `dev` `dc81f72ab` 上叠加：开关关闭时按 `lower(trim(auth_type))` 绑定（大小写与首尾半角空格），`ambiguous_match` / `no_local_ldap_user` 写 `ldap.login_denied`（只记 username 与 tenant_id），对外仍是与口令错误逐字节一致的 401。开户路径与开关关闭路径使用同一组首尾空白。迁移 `t76n1a2b3c4d5` 执行 `UPDATE users SET auth_type = lower(trim(auth_type))`，downgrade 为 no-op。本刀对齐 `dev` `0c1f1ad77`：`auth_type` 的 SQL 与 Python 使用同一组首尾空白（空格、制表符、回车、换行），迁移 `t76w1a2b3c4d5` 接在 `t76n1a2b3c4d5` 后，downgrade 为 no-op，唯一 head 改为 `t76w1a2b3c4d5`。删除安全密钥对用户行 `SELECT ... FOR UPDATE`。SAML/OIDC/OAuth2/CAS 设置与回调，以及会话 `failure_reason`，只返回或保存白名单错误码或异常类名。管理端用户列表对齐 `dev` `f735b66e4`：`GET /api/v1/admin/users/` 与系统设置「用户」（只读；可清除他人安全密钥）。`mfa_method` 与 `mfa_method_after_security_key_clear` 由 `effective_mfa_method` / `mfa_method_after_security_key_clear` 计算，并与密码登录 `POST /api/v1/auth/login` 的选择锁在同一组测试里。登录路径尚未改为调用这两个函数。本刀对齐 `dev` `0301e0566`：2FA 与改密的 400、未捕获 `ValueError`、工作流/RBAC/治理/资产协议/RADIUS/通行密钥/SSH 证书/命令检索的 `detail`，以及安全密钥审计 `reason`，只留白名单或类名。OIDC discovery、token 和邮箱固定句进入同一白名单。脱敏日志覆盖 URL userinfo。没有新迁移，唯一 head 仍是 `t76w1a2b3c4d5` | 真实 LDAPS 目录现场验收、真实 FIDO2 硬件、真实 IdP 联调。PKCS#11 / 证书型 UKey 不做。人脸不做。资产网关会话没有按用户撤销（见第 4 节）。RADIUS 不按 `auth_type` 收窄。作业 error 字段和 job 审计已复核，见第 4 节第 39 条。用户列表不提供新建、编辑、停用、改 `auth_type`、重置密码。OIDC/OAuth2 仍不会回落到短信或邮件（第 4 节第 37 条） |
| #t77 作业中心 | 完成 | Playbook、变量、临时命令、周期 tick、runas。队列不带凭据。playbook / adhoc 的 `error_code` 走同一精确白名单 | 真实目标机批量执行验收 |
| #t78 审计与会话 | 代码已合入，现场未验收；worker 消费与部署清单为部分实现 | 对齐 `dev` `cd5039b6d` 的 #t78a：资产增删改、账号增改、发起轮换写入 `operate`（写入时保存 `resource_name`）；自助改密与 `credential.rotate` 成功/失败（`run_due_rotations` 和 `CredentialRotateWorkerHandler`）写入 `password_change`（保存账号名和资产名）；`ansible.playbook` / `job.adhoc` 终态各一条 `job`。三个标签按设计列展示，新到旧。审计失败不回滚业务。分类视图、会话共享、观察 WebSocket、端点路由、命令检索仍在。对齐 `dev` `dc81f72ab` 的 worker PR1：`python -m app.worker` 消费 Redis Streams，终态 job 审计按 `automation_job_audit_keys` 的 `(message_id, status)` 去重。对齐 `dev` `4b06215cf` 的 #t78b：8 个登录签发点经 `issue_login_tokens` 登记 Redis 登录会话并写 `auth.login.succeeded`；`/login` 401 与三种 `/login/2fa` 验证码失败写 `auth.login.failed`（不记密码、不区分用户不存在与密码错）；`POST /auth/logout` 与 admin `POST /audits/login-sessions/{sid}/revoke` 写 `jwt:revoked-sid`，access 与 refresh 一并失效；Redis 不可用时拒绝。刷新成功时沿用同一个 `sid`，把 `login-session` 键和租户索引的 TTL 顺延到新 refresh 的寿命；键已经不在，或不带 `sid` 的旧 refresh 第一次刷新，按用户和租户补登记。补登记或续期写失败时本次刷新不签发。活动日志与登录会话按 Design 定稿展示。活动日志按 `sequence_number` 降序、`limit`/`offset` 分页，第一页是最新记录；登录会话按签发时间倒序、同样分页。操作日志、文件传输、改密、作业和合规报表仍按 `sequence_number` 升序。改密日志自助改密的账号列显示「登录密码」。本刀对齐 `dev` `0c1f1ad77`：自助改密成功审计的 metadata 增加 `account_username`（登录用户名），控制台仍显示「登录密码」，不读这个字段。「在线会话」改名为「在线 PAM 会话」，接口未改。部署清单：Dockerfile target `worker`、Compose profile `worker`、Helm `worker.enabled` 默认 false、副本固定 1、宽限期 60 秒、Phase 3 worker smoke。runtime 阶段在升级 pip 的同一条 RUN 里删除 `pip/_vendor/bom.cdx.json`，worker 阶段再删除 pip | 集成应用日志。真实环境录像验收。**非阻塞、部分实现**：定时 `tick_due_jobs` / `run_due_rotations`、Redis 单例锁和 `XGROUP DELCONSUMER` 已在 `python -m app.worker` 里；`automation_job_audit_keys` 清理仍未做。宽限后仍 pending 才 `os._exit(1)`。容器宽限 60 秒必须大于 45 秒加 1 秒关闭余量。worker 没有 `/metrics`。不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。现场未验收。API 进程不启动 worker。登录限流已在代码落地（实现基线 `dev` `2abc0be2d`，rebase 到 `dev` `ca7d0fc81`，见第 4 节第 34 条）。#t78b 仍未做：refresh 轮换拉黑旧 refresh；登录限流、活动日志和登录会话以外的路径不读 `X-Forwarded-For`（见第 4 节第 27 条）。安全密钥作废后仍留在登录会话列表里，见第 4 节第 30 条。现场 Redis 与代理环境未验收 |
| #t79 平台治理 | 完成 | 资产标签、四项租户设置、用户偏好、泄露密码 SHA-256、报表目录、本地密码历史（近 5 条 bcrypt） | 其他资源标签、自定义 SQL |

资产收藏已合入，对齐 `dev` `c7be62bd3`（原实现对齐 `dev` `0301e0566`，经 `07cc2ab07` rebase 到已合入 #77 的 `c7be62bd3`）。表 `asset_favorites`（迁移 `t80f1a2b3c4d5`，接在 `t76w1a2b3c4d5` 后，唯一 head 改为 `t80f1a2b3c4d5`；用户与资产唯一；资产删除级联）。`PUT` / `DELETE /api/v1/assets/{id}/favorite` 幂等。列表 `favorite=true`，每一项带 `is_favorite`。只能收藏当前仍有 connect 授权的资产；授权收回后查询时过滤，不后台清理。跨租户 404。收藏不创建 AssetPermission，也不能打开会话。控制台只在 `/assets`「连接」视图放星标和「只看收藏」（`?favorite=1`）。不做排序、分组、备注、其它对象的收藏和最近使用。见第 4 节第 40 条。第 39 条仍是落库异常原文收口。

审批 DSL 的条件是：`context_equals`、`context_in`、`context_number_gt`、`context_number_gte`、`context_number_lt`、`context_number_lte`、`context_number_between`、`context_number_not_between`、`context_not_equals`、`context_not_in`、`context_exists`、`context_contains`、`context_not_contains`、`context_starts_with`、`context_ends_with`、`context_matches_regex`、`context_ip_in_cidr`、`context_time_between`、`context_time_not_between`，以及 `all` / `any`。

作业白名单是：`asset.scan`、`credential.rotate`、`ansible.playbook`、`account.verify`、`account.push`、`account.check`、`account.change_secret`、`account.remove`、`account.gather`、`account.verify_gateway`、`account.backup`、`job.adhoc`。

## 4. 还没做的工作

这些是代码或验收里仍然空着的部分，按这个顺序继续：

1. #t70 **本刀已就绪**（代码门可合入）：后端 RDP NLA/TLS、控制台内 Guacamole 重放、MinIO smoke 与 fail-closed。**现场 blocker**：真/云 Windows 验收（**不能**用 Win Docker；Mac 与 Cursor 云端机均无法起 Windows 容器）；MinIO/OSS 需可写存储或自有 Compose/K8s（Cursor 云端机无 Docker/root，不能在云端机内起 MinIO 当正式证据）。详见 `13`。
2. #t50/#t54 真实 AWS CMK 现场证据（wrap/unwrap + 否定用例；GenerateMac 签章与篡改验签）、非 dev Vault HTTPS；`EXTERNAL_HMAC_SECRET` 不算 #t54 云签章。
3. #t53/#t55/#t56/#t57 真实 Kubernetes 多副本 + kill-pod token 主链路、真实压测证据包、Alertmanager 现场 firable 通知演练、准生产 helm upgrade + 破坏性迁移回滚演练（Studio 配置锁与脱敏证据契约已合入；无集群/无压测 URL/无目标 AM 时保持「代码已合入，现场未验收」）。
4. ~~登录申请和资产登录复核工单~~（已完成：`login_request` / `asset_login_review` TicketFlow；LoginAcl/LoginAssetAcl `review`；8h allow；登录页申请与资产连接拦截申请。嵌套/LDAP/审批绑组/LoginACL 绑组/人脸/ITSM 不做）
5. ~~K8s 交互式 PTY 与 attach~~（代码已合入：`k8s_interactive` PTY/attach + 弹层「方式」；真集群现场证据不足时保持未验收）。
6. ~~数据库 SCRAM、`caching_sha2_password`、SQL Server、Oracle~~（代码已合入：PG SCRAM-SHA-256 + MySQL `caching_sha2_password` + SQL Server TDS SQL Batch + Oracle TNS/Net 查询子集；假 server 证据）。§4 第 6 项 DB 深化代码侧收口。
7. ~~LDAP 自动开户~~（代码已合入，现场未验收：`LDAP_AUTO_PROVISION` 默认关，假 LDAP 测试；blocker 为真实 LDAPS 目录）。FIDO2 安全密钥第二因子代码已合入，真实硬件未验收；PKCS#11 / 证书型 UKey 不做。真实 IdP 联调仍缺。#t76 待办里的来源标签与隐藏重置密码已随用户列表落地（对齐 `dev` `f735b66e4`）：系统设置「用户」展示归一后的来源标签，状态、安全密钥数量，以及按密码登录链算出的当前二次验证和清除后回落方式；可清除他人安全密钥；任何行都没有重置密码入口。仍不做新建、编辑、停用、改 `auth_type`、重置密码和用户详情。API 已在 `/auth/me`、`/users/` 返回 `auth_type`。
8. OpenTelemetry 与 Loki。
9. 集成应用日志、自定义 SQL 报表、更多资源类型的标签。
10. `backend/uv.lock` 自 9/2 起未同步（含 defusedxml、boto3、signxml、lxml 等未锁包；`uv lock --check` 不通过）。CI 以 `pip install -e ".[dev]"` 安装、不读该文件，待专刀刷新。细化：defusedxml 在 lock 里只作为 `py-serializable` 的传递依赖出现，不是直接依赖；`Dockerfile` 用 `pip install .`，同样不读 lock。
11. SQL Server TDS 解析待办（`backend/app/connectors/sqlserver_proxy.py`）：
    - 支持 ORDER 令牌（0xA9）：当前未处理，服务器返回 ORDER 令牌（含 `ORDER BY` 的查询）时显式报 `SQLSERVER_PROTOCOL_INVALID`。
    - 令牌截断改为显式报错：`_parse_tabular_response` 中 LOGINACK / ENVCHANGE / DONE 令牌被截断时目前静默停止解析。
    - `_parse_error_token`（ERROR/INFO 令牌）边界检查差 2 字节：写的是 `idx + 4 > end`，应为 `idx + 6 > end`（number 4 + state 1 + class 1）；见 HEAD `eefe3fffb` 第 371 行（刀2 工作区为第 373 行）。规范合法的 ERROR/INFO 令牌体至少 14 字节，当前对结果无影响；仅畸形的 4–5 字节令牌体可能越过令牌边界读取。
12. CAS（`backend/app/services/cas_auth.py`）解析应改为 defusedxml `fromstring(text, forbid_dtd=True)`：当前只禁实体/外部引用，不带实体的 DOCTYPE 仅靠解析前的字符串预检拦住。
13. `docs/site/openapi.json` 已按 `scripts/export-openapi-json.sh` 在本切片重导出（对齐 `dev` `3fc4abe56`），补上 `/api/v1/auth/security-keys/*` 以及用户组、登录申请、资产登录复核和图形回放等此前缺失的路径。CI 仍不比对该文件。
14. LDAP 开户时本地用户名应取目录条目的 uid（或其它属性），而不是把用户输入做 NFKC 归一后写入。只有登录属性区分大小写、或过滤器写成 `(|(uid=)(mail=))` 这类 OR、目录返回的条目 uid 与输入不同时才会受影响；当前刀不做。
15. `auth_type`（`local` / `ldap` 等）目前没有 API 或控制台修改入口，只能直接改数据库（SQL 示例见 `docs/site/admin.md` LDAP 升级说明）。管理端用户列表只展示归一后的值，归一复用登录侧 `normalize_auth_type`（空格、制表符、回车、换行）。不换行空格保留，因此 `ldap` 加不换行空格在列表和登录里都不是 `ldap`。编辑部分未做。
16. `backend/app/services/passkey_auth.py` 约 128–129 行：`sign_count == 0` 无条件接受，并会把已保存的非 0 计数写回 0。这是既有行为。建议在已保存计数非 0 时拒绝 0。
17. ~~并发删除最后一把安全密钥时对用户行加锁~~（本刀已收口，对齐 `dev` `0c1f1ad77`）。`delete_security_key` 用 `SELECT ... FOR UPDATE` 锁住用户行，直到本次删除提交后再让下一把删除去数剩余密钥。避免两把同时删除后 `security_key_mfa_enabled` 仍为 true、密钥为 0。没有新的错误码。审计序号冲突若仍出现，不在这把锁的范围内。
18. `sign_count` 列是 INTEGER，存不下大于 2^31-1 的 uint32。真实硬件几乎不会碰到。
19. 资产网关会话没有按用户撤销的入口。登记安全密钥只作废该用户的登录会话和 refresh，不会关闭 `sessions` 表里的资产网关会话。会话共享 WebSocket（`session_sharing.py` 的 `/joins/{join_id}/ws`）凭分享 token 接入，图形会话 WebSocket（`sessions/routes.py` 的 `/graphical/{lease_id}/ws`）凭租约 ticket 接入，两者都不检查登录截止线 `sessions_revoked_at`。
20. **非阻塞、部分实现**（消费循环对齐 `dev` `dc81f72ab`，部署清单对齐 `dev` `7c405ca53`，本切片变基到 `2abc0be2d`，不新增迁移，唯一 head 仍是 `t76n1a2b3c4d5`）：生产 AutomationWorker 的消费循环已在代码和测试中落地，不能标成完成或等价。已有 `python -m app.worker`：每次入队 `XGROUP CREATE ... $ MKSTREAM`（不按进程缓存，`BUSYGROUP` 忽略，不用 `0`；建组前已在流里的消息由 runbook SQL 收口）、按主机名加 pid 的 consumer、在途消息每不超过 15 秒 `XCLAIM ... 0 <id> JUSTID` 续约、`XAUTOCLAIM` 最小空闲默认 360 秒、Redis 连接错误按 1 秒起、30 秒封顶退避且继续 touch 存活心跳、就绪文件只在组就绪时更新并在退避时删除、超过 5 次或轮换主键冲突时先落库再进死信再 ack、`SIGTERM` 后不再拉新消息并在 45 秒内取消在途作业（ansible 子进程直接 `SIGKILL`，没有额外 terminate 超时）、写路径限制在 `/tmp`（默认路径带 `nosec B108`，因为容器里 `/tmp` 是唯一可写的 emptyDir）、本地 Vault 拒绝轮换（`LOCAL_VAULT_ROTATION_REFUSED`）、`automation_job_audit_keys`（迁移 `t20w1a2b3c4d5`，接在 `t76bs1a2b3c4d5` 之后）按 message_id 与 status 去重终态 job 审计。审计失败只记异常类名。部署清单已接上：Dockerfile target `worker`（`ansible-core==2.21.5` 与 `openssh-client`；runtime 阶段在升级 pip 的同一条 RUN 里删除 `pip/_vendor/bom.cdx.json`，worker 阶段再删除 pip）、Compose profile `worker`、Helm `worker.enabled` 默认 false、副本固定 1、没有 Service、与 API 相同的 securityContext 和 `/tmp` emptyDir。Helm `terminationGracePeriodSeconds` 与 Compose `stop_grace_period` 都是 60 秒，必须大于 45 秒加 1 秒关闭余量。存活探针 60 秒，就绪探针 45 秒。Phase 3 smoke 会构建 worker 镜像并在在途作业上发 SIGTERM。不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。worker 进程没有 `/metrics`。Compose `restart: unless-stopped`，Kubernetes `restartPolicy: Always`。重启后等 360 秒最小空闲才取回同一条消息。本切片已经在续约失败（`XCLAIM JUSTID` 为空，或距上次成功达到 240 秒；240 秒窗口加循环片长 15 秒加停机宽限 45 秒等于 300 秒，严格小于 360 秒最小空闲；退避睡眠也按剩余窗口封顶）时取消在途作业、不 ack，指标 `janusgate_automation_claim_renewal_cancellations_total`。每种作业有可配置硬超时，默认 300 秒；超时本身以及超时加停机宽限都必须严格小于最小空闲（300 + 45 = 345 < 360，350 + 45 会在启动时拒绝）。过了截止时间且 handler 已返回就落白名单码并 ack，计入 `janusgate_automation_job_timeouts_total`，handler 吞掉取消后返回也不算成功。宽限后仍 pending 则不 ack，改为进程退出。消费循环里持有 Redis `SET NX PX` 单例锁（键 `janusgate:automation:scheduler-lock`，TTL 30 秒）时调用 `tick_due_jobs` 和 `run_due_rotations`；锁丢了就停止调度。启动后对没有 pending 且空闲超过 1 小时的其它 consumer 做 `XGROUP DELCONSUMER`。`account.push` 的 SFTP 与 `run_command` 有 30 秒操作超时。worker 数据库连接单独设置 `statement_timeout` / `lock_timeout`，API 引擎不加。作业中心消息找不到已提交的 `job_executions` 时 ack 并计 `janusgate_automation_missing_run_refusals_total`，不执行。`verifying` 在入队 503 时改回原状态。死信流长度 gauge 是 `janusgate_automation_dead_letter_stream_length`。未做：`automation_job_audit_keys` 按时间清理（见第 22 条）。SIGTERM、续约失败和作业超时在宽限后任务仍 pending 时走同一条进程退出路径：先记日志并计入 `janusgate_automation_abandoned_handler_exits_total`，再尽力 `aclose`，然后以非 0 退出，不把任务交回 `asyncio.run`，由编排器重启。handler 在宽限内结束时，SIGTERM 让进程以 0 退出，续约失败和作业超时则让循环继续。宽限后仍 pending 才 `os._exit(1)`，日志是 `abandoned automation handler still running after shutdown grace; exiting process`。实测表只覆盖合作式取消。Helm `terminationGracePeriodSeconds` 与 Compose `stop_grace_period` 都是 60 秒，必须大于 45 秒加 1 秒关闭余量。现场未验收。`app.main` 的 lifespan 和 API 镜像 `CMD` 仍然只跑 `uvicorn app.main:app`。API 进程里的资产和账号操作日志会写。不要把 worker 日志写成生产已落账。启用顺序是先 `alembic upgrade head`（升到 head，其中包含 `t20w1a2b3c4d5`），再按 runbook 收口旧的 `queued` 行，然后才启用 worker。只升到 `t20w1a2b3c4d5` 会漏掉后面的 `t76n1a2b3c4d5`。

21. **安全 backlog**（SSO 与会话 `failure_reason` 对齐 `dev` `0c1f1ad77`；对外 HTTP `detail`/`message` 与安全密钥审计 `reason` 见第 38 条，对齐 `dev` `0301e0566`。图形通道和落库原文见第 39 条，不改 `persisted_error_code.py`）。SSO 设置、start 和回调不再把 `str(exc)` 放进响应；会话 `failure_reason`、连接失败 HTTP `detail`，以及 `session.failed` / `session.connector_release_failed` 的 `reason_code` 只留白名单码或异常类名。原文只进脱敏日志。登录回调本身多用稳定码（`OIDC_LOGIN_FAIL`、`SAML_LOGIN_FAIL`、`CAS_LOGIN_FAIL`、`OAUTH2_LOGIN_FAIL`）。

    对外鉴权设置接口（本刀已收口）：

    - `backend/app/api/oidc.py` 设置、start、callback：响应只留白名单或类名；start/callback 仍跳转「无法登录」
    - `backend/app/api/oauth2.py` 同上
    - `backend/app/api/saml.py` 设置（SSO URL、IdP 证书）、start、`/acs`：同上
    - `backend/app/api/cas.py` 设置、start、callback：同上

    会话 `failure_reason`（本刀已收口响应、落库和上述两条审计；图形通道见第 39 条）：

    - `backend/app/api/sessions/service.py`：JIT 失败和建连失败写入 `session.failure_reason` 并随 `session.failed` 发布；`_release_connector` 的 `reason_code` 同样收口
    - `backend/app/api/sessions/routes.py`：连接拒绝的最终 `detail`、建连 `ValueError`、关闭会话的 `detail` 收口。分流仍读原始异常，固定文案「资产不存在」「无法连接」不变
    - `backend/app/graphical/lease.py` `fail()` 与 `recording.py` `abort`：`failure_reason` 只留白名单码或异常类名。第 39 条已收口

    对外响应和安全密钥审计（第 38 条已收口）：

    - `backend/app/api/auth.py`：2FA 与改密的 400 `detail` 只留白名单句子或类名。改密成功审计的 `account_username` 仍在
    - `backend/app/core/exceptions.py`：未捕获的 `ValueError` 仍是 400，`code` 保持 `VALIDATION_ERROR`，`message` 与 `detail` 用白名单或类名
    - `backend/app/api/sessions/routes.py`：响应已由会话白名单收口。`str(exc)` 只用于和固定拒绝原因做等值比较，不放进响应
    - `backend/app/api/workflows/routes.py`、`ssh_certificates.py`、`passkeys.py`、`radius.py`、`rbac.py`、`governance.py`、`assets.py`、`session_recordings.py`：400/403/404/503 `detail` 收口。命令观察不再用 `logger.exception`
    - `backend/app/api/security_keys.py`：审计 metadata `reason` 收口。接口正文仍是固定句
    - SSH / K8s 连接器：会放进 `SshChannelError` / `SshSessionError` / `K8sChannelError` detail 的 `str(exc)` 改为类名。固定提示语不变。落库仍用 `.code`

    - `backend/app/services/notification_delivery_worker.py`：`last_error` 只留稳定码或类名。第 39 条已收口
    - `backend/app/api/audits/service.py`：`siem_delivery_error` 只留稳定码或类名。第 39 条已收口
    - `backend/app/services/asset.py`：连通性 `error` 没有独立列，API 只返回白名单句或类名。第 39 条已收口

    `account.check` 的历史 `error_code` 不在错误码清洗 SQL 的 `job_type` 条件里（见 `docs/site/runbooks.md`「错误码历史值」）。那些行即使含有清洗范围外的旧值，现有 `NOT IN` 语句也不会改到它们。

22. **backlog**：`automation_job_audit_keys` 只有占位插入，以及审计没写成功时的单行删除。没有按 `created_at` 的保留窗口，行会随终态作业累积。清理不放在 worker 启动时，避免启动扫表。删除失败计入 `janusgate_automation_audit_key_release_failures_total`，不把异常文本写入日志。策略留到后续。
23. `auth_type=ldap` 的用户如果有 RADIUS 账号，仍能走 RADIUS 登录（`backend/app/api/auth.py` `_authenticate_radius_user` 不看 `auth_type`）。这是既有行为，需要另外的 RADIUS 凭据才能利用；等 RADIUS 策略整体重看时再定。
24. `LDAP_AUTO_PROVISION` 关闭时按 email 匹配本地用户区分大小写（`User.email == email`）。这是既有行为，会 fail-closed：目录 `mail` 与本地 email 大小写不同时，合法用户按邮箱匹配不到、登录失败。
25. 登录审计没有限流或合并机制：`ldap.login_denied` 每次 bind 成功但本地绑定被拒都写一条（`user.provision_denied` 同样），同一账号反复尝试会逐条进入审计链与 SIEM。需要时另起一刀统一设计登录审计的限流/合并。
26. ~~统一 auth_type 的空白字符集~~（本刀已收口，对齐 `dev` `0c1f1ad77`）。SQL 与 Python 都只去掉首尾空格、制表符、回车和换行再小写。不换行空格和垂直制表符两边都保留。迁移 `t76w1a2b3c4d5` 接在 `t76n1a2b3c4d5` 后面，幂等；downgrade 是 no-op，因为原始空白无法还原，清理后的小写值在旧的 `trim()` 下仍然有效。唯一 head 改为 `t76w1a2b3c4d5`。
27. #t78b 登录会话留下的事：登录限流已落地（第 34 条），同一用户名达到失败限额后不再逐条写 `auth.login.failed`；refresh 轮换不拉黑旧 refresh（踢人和登出靠 `sid` 吊销）；`TRUSTED_PROXY_CIDRS` 为空时，登录限流、活动日志和登录会话仍用 `request.client.host`，不读 `X-Forwarded-For`。配置了受信网段后，只有这三处从受信代理取地址。会话连接和会话共享仍不读转发头。没有 `sid` 的访问令牌在第一次 refresh 之前不在列表里，登出也不能按会话吊销；第一次 refresh 会补登记，之后可以踢。Redis 数据丢失或 TTL 到期后列表与吊销键一起消失，历史只留在活动日志；对方再次刷新会补登记，吊销标记不会自己回来。OIDC/OAuth2/CAS/SAML 回调即签发，用户不来换票也会占一条会话，靠 TTL 回收。
28. 活动日志和登录会话列表的分页已完成。`GET /api/v1/audits/activity-logs` 按 `sequence_number` 降序，`limit`/`offset` 分页（默认 50，最大 200），第一页是最新记录，前端不再倒序。`GET /api/v1/audits/login-sessions` 按签发时间倒序，同样分页。操作日志、文件传输、改密、作业和合规报表仍升序。
29. 每次 `/login` 返回 401 都写 `auth.login.failed` 的问题已随登录限流处理：同一用户名达到失败限额后不再逐条写。见第 34 条。
30. **backlog**：安全密钥「作废其它会话」不删 `login-session:*`。列表里会残留已经失效的会话，要等 TTL 到期才消失。
31. **backlog**：`AutomationDueScheduler.run_due` 超过调度锁 TTL（默认 30 秒）时中途不续锁。锁过期后另一个副本可以拿到锁，再跑一轮到期作业。
32. **backlog**：`XGROUP DELCONSUMER` 在检查 pending、idle 和执行删除之间有一个 RTT 的窗口。检查通过之后、删除之前，这个 consumer 仍可能被分到新的 pending。
33. **backlog**：`account.check` 遇到账号不存在时（`backend/app/services/account_check.py`，约 42–53 行）先把 run 写成 `failed`、错误码 `ACCOUNT_NOT_FOUND` 并提交，再抛 `ValueError`。这条异常不 ack，消息留在 PEL，会被反复取回，大约 30 分钟后才进死信。建议：已经写成终态的确定性失败直接 ack；只有可重试的异常留在 PEL。本切片不改这段代码。
34. 登录限流代码已合入，现场 Redis 与可信代理未验收（实现基线 `dev` `2abc0be2d`，rebase 到 `dev` `ca7d0fc81`）。`RATE_LIMIT_LOGIN_PER_MINUTE` 默认 5，按用户名只计失败（NFKC、去首尾空白、大小写折叠，用户不存在也计数，成功不加）。`RATE_LIMIT_LOGIN_IP_PER_MINUTE` 默认 30，按 IP 计全部尝试。固定 60 秒窗口，计数在 Redis，多副本共享，键带窗口后缀和 TTL。检查在口令、验证码、断言和 SSO 换票之前；超限时密码正确也拒绝，且不查用户。`POST /api/v1/auth/login-requests` 与 `POST /api/v1/auth/login` 共用口令检查点：校验前按用户名和 IP 限流，401 计入用户名失败，超限响应与 `/login` 逐字节一致，并且不校验口令、不做 LDAP bind、不做 RADIUS。JSON 入口返回 429，`Retry-After` 固定 60，正文 `code` 为 `LOGIN_RATE_LIMITED`，`message` 与 `detail` 都是「尝试过于频繁，请稍后再试」。无论用户是否存在、密码对错或哪个维度超限，状态码、正文和 `Retry-After` 一致。这些 JSON 入口的 OpenAPI `responses` 写了 429、`LOGIN_RATE_LIMITED` 和 `Retry-After`。SSO 回调超限或 Redis 不可用时跳回登录页，错误仍是「无法登录」。每个限流键每个窗口只写一条 `auth.login.rate_limited`，其余被拒请求只计 `janusgate_login_rate_limited_total`。Redis 不可用时 JSON 登录（含登录申请）返回 503「暂时无法登录」，SSO 按登录失败跳转，不返回 500。`TRUSTED_PROXY_CIDRS` 默认空；空时与原来一样用连接对端。生产环境在反向代理后必须配置，否则 IP 限额会误伤。不做锁号、验证码、全局 API 限流，也不补登记会话的登录方式。没有新迁移，唯一 head 仍是 `t76n1a2b3c4d5`。身份认证域仍是部分实现。非阻塞项见第 35 条。

35. **backlog**（登录限流，本切片不改代码）：(1) 用户名、IP 和审计合并键的 `INCR` 与 `EXPIRE` 是两条独立命令，`EXPIRE` 失败会留下没有 TTL 的键，建议改成一条 Lua； (2) `RATE_LIMIT_LOGIN_PER_MINUTE` 或 `RATE_LIMIT_LOGIN_IP_PER_MINUTE` 设为 0 或负数时，启动不拒绝； (3) 用户名失败计数在口令校验之后才 `INCR`，同一用户名并发时，通过校验的次数最多可以到 IP 限额那么多次 bcrypt。

36. 作业 `error_code` 与 `record_job_terminal` 已复核，见第 39 条。不改 `persisted_error_code.py` 的名单。第 21 条里的对外响应和安全密钥审计已由第 38 条收口。RADIUS 按 `auth_type` 收窄不做。脱敏日志辅助函数在 `backend/app/services/safe_exception.py`。本刀新增的稳定码在 `auth_public_error.py` 与 `session_public_error.py`，不在作业白名单里。
37. **backlog**：`fix/exc-text-security` 已合入。把 `auth.py`、`cas.py`、`saml.py`、`passkeys.py`、`oidc.py`、`oauth2.py` 里写死的 MFA 选择分支改成调用 `effective_mfa_method` 与 `mfa_method_after_security_key_clear`。还要单独定一下 OIDC/OAuth2 是否应该支持短信和邮件。在那之前，管理端用户列表的「当前方式」以密码登录链为准（安全密钥 > TOTP > 短信 > 邮件）。OIDC/OAuth2 登录只会走到安全密钥和 TOTP，不会回落到短信或邮件。
38. ~~对外 HTTP `detail`/`message` 与安全密钥审计 `reason` 不再回显异常原文~~（本刀已收口，对齐 `dev` `0301e0566`，没有新迁移，唯一 head 仍是 `t76w1a2b3c4d5`）。2FA、改密、未捕获 `ValueError`、工作流、RBAC、治理、资产协议、RADIUS、通行密钥、SSH 证书、命令检索，以及 SSH/K8s 通道 detail，只返回白名单句子或异常类名。作业中心创建、变量和入队原来就作为 HTTP `detail` 返回的稳定码（`RUNAS_ACCOUNT_NOT_FOUND`、`AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET`、`ANSIBLE_PLAYBOOK_NOT_ALLOWED`、`ADHOC_*`、`JOB_*`、`UNSUPPORTED_AUTOMATION_JOB_TYPE`）显式列入 `JOB_CENTER_PUBLIC_ERROR_CODES`，正文保持原码；不改 `persisted_error_code.py`。原文只经 `log_redacted_exception` 进服务端日志。脱敏新增 URL userinfo（`https://user:secret@host`）。OIDC 的「OIDC discovery 响应无效」「OIDC discovery 缺少 authorization_endpoint」「OIDC discovery 缺少 token_endpoint」「OIDC 端点必须是 HTTPS」「token 响应无效」「缺少邮箱」进入 `AUTH_PUBLIC_ERROR_CODES`。控制台固定提示和登录限流 401/429/503 正文不变。等值比较保留：`BACKUP_NOT_FOUND`、`PASSKEY_KEY_UNSUPPORTED`、`VAULT_SECRET_RESPONSE_INVALID`、账号推送的 deny 码，以及 `BUSYGROUP`。身份认证域仍是部分实现。

39. 落库异常原文已收口（对齐 `dev` `07cc2ab07`，不改 `persisted_error_code.py`，不加迁移，唯一 head 仍是 `t76w1a2b3c4d5`）。`notification_deliveries.last_error` 只留 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED` 或异常类名。`audit_events.siem_delivery_error` 只留 `SIEM_DELIVERY_FAILED` 或异常类名；hash 排除 `siem_delivery_*`。资产连通性 `error` 没有独立数据列，`POST /api/v1/assets/test-connection` 只返回白名单句 `SSRF protection: private/internal IP blocked` 或异常类名。图形租约和录像 `failure_reason` 只留图形码、会话码、JIT 四态、作业白名单或异常类名，其它改成 `GRAPHICAL_GATEWAY_FAILED`。作业 `automation_job_runs.error_code`、`credential_rotations.error_code`、playbook/adhoc 作业审计 metadata 和 `record_job_terminal` 复核后仍走 `persisted_error_code`，名单未改，不新增 `error_code` 清洗。原文只进 `log_redacted_exception`。历史值清洗写在 `docs/site/admin.md` 与 `docs/site/runbooks.md`，不是迁移。后端 CI 不启动 Postgres，`backend/tests/test_cleanup_sql_parse.py` 用 pglast（libpg_query）解析这些清洗 SQL。功能域仍是部分实现。

40. ~~资产收藏~~（本刀已合入，对齐 `dev` `c7be62bd3`；原实现对齐 `dev` `0301e0566`，经 `07cc2ab07` rebase 到已合入 #77 的 `c7be62bd3`。迁移 `t80f1a2b3c4d5` 接在 `t76w1a2b3c4d5` 后，唯一 head 改为 `t80f1a2b3c4d5`）。表 `asset_favorites`，用户与资产唯一，资产删除级联。`PUT` / `DELETE /api/v1/assets/{id}/favorite` 幂等。列表 `favorite=true`，每一项带 `is_favorite`。只能收藏当前仍有 connect 授权的资产；授权收回后查询时过滤，不后台清理。跨租户 404。收藏不创建 AssetPermission，也不能打开会话。控制台只在 `/assets`「连接」视图放星标和「只看收藏」（`?favorite=1`）。不做排序、分组、备注、其它对象的收藏和最近使用。第 39 条的落库收口保持不变。

明确不做：Applet、RemoteApp、VirtualApp、xpack、人脸核验、GPT 的 AI 代理。

## 5. 功能等价

0 个功能域等价，19 个部分实现，0 个未开始。

| 域 | 已有 | 缺口 |
|----|------|------|
| 身份认证 | 口令、TOTP、邮件/短信验证码、通行密钥、FIDO2 安全密钥第二因子、OIDC、LDAP（含首登自动开户，默认关；`auth_type` 按大小写以及首尾空格、制表符、回车、换行归一，拒绝写 `ldap.login_denied`）、OAuth2、RADIUS、CAS、SAML2。8 个登录签发点登记 Redis 登录会话；`POST /auth/logout` 与管理员强制下线按 `sid` 吊销 access 和 refresh。登录限流：用户名失败默认 5 次/分钟，IP 全部尝试默认 30 次/分钟；登录申请与口令登录共用检查点（基线 `dev` `2abc0be2d`，现场 Redis 与可信代理未验收）。`TRUSTED_PROXY_CIDRS` 只作用于登录限流、活动日志和登录会话。`effective_mfa_method` 与密码登录选择一致，登录路径尚未改为调用它。2FA、改密和其它对外 HTTP `detail`/`message`，以及安全密钥审计 `reason`，只返回白名单句子或异常类名（第 4 节第 38 条，对齐 `dev` `0301e0566`） | 真实 FIDO2 硬件验收、真实 IdP；LDAP 自动开户真实目录现场验收；旧 refresh 拉黑；登录限流、活动日志和登录会话以外的路径仍不读代理真实 IP（第 4 节第 27 条）；登录限流的 `INCR`/`EXPIRE`、零或负限额、并发 bcrypt 见第 4 节第 35 条；登录路径改调公共 MFA 函数，以及 OIDC/OAuth2 是否支持短信和邮件，见第 4 节第 37 条 |
| 用户与用户组 | 用户和偏好；用户组目录 CRUD/成员；鉴权边界从成员表解析 `group_ids`（忽略 JWT 伪造）；本地密码历史近 5 条。管理端用户列表（`GET /api/v1/admin/users/`，仅 admin，本租户，按用户名分页，可搜用户名、显示名、邮箱）与系统设置「用户」：展示来源（与登录同一组首尾空白，不换行空格保留）、状态、安全密钥数量、当前二次验证和清除后回落方式；可清除他人安全密钥。对齐 `dev` `f735b66e4` | 嵌套/LDAP 同步。列表不提供新建、编辑、停用、改 `auth_type`、重置密码或用户详情（第 4 节第 7、15 条）。当前二次验证以密码登录链为准；OIDC/OAuth2 不会回落到短信或邮件（第 4 节第 37 条） |
| RBAC | 角色、绑定、对象权限、菜单 | `admin` 通配符仍在 |
| 组织 | 组织/团队/项目和租户过滤 | 组织切换 |
| 资产 | 八类资产、协议、网域、标签、资产树、收藏（连接视图星标与「只看收藏」；`asset_favorites` / `t80f1a2b3c4d5`，接在 `t76w1a2b3c4d5` 后，唯一 head 改为 `t80f1a2b3c4d5`；授权收回后查询过滤，不后台清理；收藏不授予访问权；对齐 `dev` `c7be62bd3`，见第 4 节第 40 条）。连通性 `error` 只返回白名单句或异常类名，没有独立数据列（对齐 `dev` `07cc2ab07`，第 4 节第 39 条） | — |
| 资产授权 | 节点继承和 AssetPermission；用户组主体；停用/移出立刻失效 | — |
| ACL | 命令、脱敏、三类 overlay（含登录/资产登录 review）、命令复核 | 默认最小密码长度 8 |
| 账号 | 八类作业、网关校验、备份和恢复；轮换与账号作业失败 `error_code` 只落白名单枚举或异常类名；AWS KMS CMK adapter 已合入 | 更广风险类型、真实 AWS CMK 现场证据 |
| 会话 | SSH、K8s、数据库（PG SCRAM + MySQL caching_sha2 + SQL Server TDS + Oracle TNS 子集）、图形租约（`failure_reason` 只留白名单码或异常类名，对齐 `dev` `07cc2ab07`）、控制台内重放、共享、端点路由 | 真/云 Windows RDP 现场验收（禁 Win Docker；代码已就绪）；真 SQL Server / 真 Oracle 现场证据另补 |
| 录制 | 命令时间线、本地图形录像（`failure_reason` 只留白名单码或异常类名，对齐 `dev` `07cc2ab07`）、控制台内 Guacamole 重放、S3/MinIO 适配器与 smoke、ES/OpenSearch | 真目标录像；可写 OSS 或自有环境 MinIO smoke（非云端机内起 MinIO） |
| 连接器 | 注册、心跳、SSH/SFTP、K8s exec/PTY/attach、数据库代理（SCRAM + caching_sha2 + SQL Server + Oracle）、guacd | 真集群 PTY 现场证据；协议目录种子 ≠ 已接线通道（DB2/MongoDB 等未接线；UI 灰显「尚未支持」） |
| 工单 | JIT、资产授权多级、命令复核、登录申请、资产登录复核 | 人脸、ITSM |
| 审计 | hash chain（`siem_delivery_error` 只留稳定码或异常类名，清洗不改 hash，对齐 `dev` `07cc2ab07`）、分类日志、资产/账号操作写入、自助改密与自动轮换、playbook/adhoc 作业终态、文件传输、在线 PAM 会话；登录成功/失败、登出、强制下线写入活动日志；登录会话列表与 admin 强制下线（对齐 `dev` `4b06215cf` 的 #t78b）；活动日志按 `sequence_number` 降序分页，登录会话按签发时间倒序分页（基线 `dev` `e770f7043`）；worker 消费循环、在途续约、续约失败停作业、定时 tick、单例锁与 job 审计去重，以及默认关闭的 worker 镜像 / Compose / Helm（部分实现，消费循环对齐 `dev` `dc81f72ab`，部署清单对齐 `dev` `7c405ca53`，宽限期 60 秒；宽限后仍 pending 才 `os._exit(1)`，worker 没有 `/metrics`） | 集成应用日志；`automation_job_audit_keys` 清理未做；不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。部署清单对齐 `dev` `7c405ca53`。现场未验收（非阻塞，见第 4 节第 20 条）。登录限流审计已按窗口合并（第 4 节第 34 条，现场未验收）。旧 refresh 拉黑和登录以外的转发头仍见第 27 条。安全密钥作废其它会话后，登录会话要等 TTL 才从列表消失（第 30 条）。Redis 丢失后吊销键仍会消失，列表要等下次刷新才补登记（非阻塞，见第 4 节第 20、27 条） |
| 通知 | WebHook、IM、短信、邮件、站内信。`last_error` 只留稳定码或异常类名（对齐 `dev` `07cc2ab07`） | 模板和投递报表 |
| 作业中心 | Playbook、临时命令、周期、runas；失败 `error_code` 走白名单。创建、变量和入队的 HTTP `detail` 保持稳定码（第 4 节第 38 条）。DBAPI 参数和 URL userinfo 只留类名（对齐 `dev` `07cc2ab07`） | 真实目标机验收 |
| 标签 | 资产标签 | 其他资源类型 |
| 报表 | 汇总、SOC2（AWS KMS MAC 签章路径）、报表目录 | 自定义 SQL；真实 HMAC CMK 现场签章证据 |
| 系统配置 | 环境变量、License、四项租户设置 | 更广配置项 |
| K8s | exec、交互 PTY、attach、TokenRequest、namespace、TLS | 真集群现场证据 |

P0 已关闭 19 项。P0#13 只是架构上没有 SuperConnectionToken，对象级授权还没有单独的收口证明，所以仍算部分关闭。

## 6. 门禁

每个功能切片要同时满足：

1. 领域测试和至少一条回归。后端覆盖率不低于 80%，安全路径不低于 90%。
2. 新函数有类型注解，`mypy` 无错误。
3. 公开函数有中文 docstring，写明失败时会发生什么。
4. 不用 `except: pass` 和裸 `except`。
5. `docs/site/` 有对应条目，并且能进 `scripts/build-docs-site.sh` 的发布包。
6. 模型变更带 Alembic revision，`scripts/check-migrations.sh` 通过。
7. 同一变更更新本文的任务行、第 4 节和第 5 节。没做目标环境验收的，写成「代码已合入，现场未验收」。缺口还在时，功能域保持部分实现。

CI 包含 ruff、mypy、pytest、bandit、pip-audit、Trivy，以及 Phase 5 的发布、高可用、文档和证据脚本。

## 7. 相关文档

| 文档 | 内容 |
|------|------|
| `docs/site/index.md` | 安装、管理员和各功能说明 |
| `docs/api-contract.md` | 联调约定。完整路径以 `docs/site/openapi.json` 为准 |
| `docs/architecture/02-policy-decision-service.md` | 策略决策 |
| `docs/architecture/03-connector-api-v2.md` | 连接器 |
| `docs/architecture/04-credential-vault.md` | Vault |
| `docs/architecture/06-phase2-workflow-jit-prd-architecture.md` | JIT 和已落地的多级工单 |
| `docs/architecture/08-phase3-mvp-prd-ia.md` | 当前控制台路由 |
| `docs/architecture/11-phase6-t70-rdp-vnc-technical-design.md` | 图形通道实现 |
| `docs/architecture/12-phase6-t70-graphical-lease-implementation-plan.md` | 图形租约 |
| `docs/architecture/13-phase6-t70-integration.md` | 图形通道验收缺口 |
| `docs/architecture/00-final-evaluation.md` | JumpServer 问题清单，以及这些问题在当前代码里的结果 |

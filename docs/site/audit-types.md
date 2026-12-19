# 审计类型补全（#t78）

Phase 6 #t78 把 JumpServer 的分类审计接到 JanusGate 已有的 **#t61 append-only hash chain + WORM** 上。分类日志**不另建可绕过账本的表**：`OperateLog` / `ActivityLog` / `FTPLog` / `PasswordChangeLog` / `JobLog` 都是 `audit_events.category` 过滤视图。

会话共享已经落地：`session_shares` 只保存短期 token 摘要，`session_join_records` 记录同租户指定用户的 join/leave，并写入 hash chain。观察流是 `WebSocket /api/v1/session-sharing/joins/{join_id}/ws`，用 Redis 时可由 `scripts/phase6-session-observation-redis-smoke.sh` 验证 pub/sub。端点路由按协议、资产、网域和优先级选择 active Connector。命令检索默认走数据库，也可以用 HTTPS Elasticsearch/OpenSearch。图形录像的本地存储和 S3 兼容适配器已在代码里；真实 Windows 目标上的录像内容和 MinIO 镜像环境还没有验收。

## 类型与 API

| JumpServer | JanusGate category | 写入 | 列表 |
| --- | --- | --- | --- |
| OperateLog | `operate` | 见下方「已落账」（服务端钩子写入；B-6 已移除通用写接口） | `GET /api/v1/audits/operate-logs` |
| ActivityLog | `activity`（列表同时包含 `auth` / `session`） | 登录成功/失败、登出、强制下线、refresh 重用等自动写入（服务端钩子） | `GET /api/v1/audits/activity-logs` |
| FTPLog | `file_transfer` | 连接器 `POST /api/v1/connectors/{connector_id}/file-transfers` | `GET /api/v1/audits/file-transfers` |
| PasswordChangeLog | `password_change` | 登录自助改密；`credential.rotate` 成功和失败 | `GET /api/v1/audits/password-changes` |
| JobLog | `job` | `ansible.playbook` 与 `job.adhoc` 的 `completed` / `failed` 各一条 | `GET /api/v1/audits/job-logs` |
| UserSession | 在线 PAM 会话 | 读 `sessions` 未关闭状态 | `GET /api/v1/audits/online-sessions` |
| 登录会话 | Redis `login-session:{sid}` | 8 个登录签发点登记；不建表 | `GET /api/v1/audits/login-sessions` |

通用列表 `GET /api/v1/audits/events` 增加可选 `category` 过滤。所有分类写入仍走 `AuditService.create_event`：租户序号、`previous_event_hash`、`event_hash`（C-3 起新事件为带密钥 HMAC-SHA256，见下方「审计链加固」）、SIEM 与合规报表/WORM 不变。

**通用审计写接口已移除（B-6，S-04 收口）**：`POST /api/v1/audits/events`、`POST /api/v1/audits/operate-logs`、`POST /api/v1/audits/activity-logs` 不再存在（405/404），不接受任何等价替代通用写入口。审计事件只能由服务端内部钩子/内部服务写入（`AuditService.create_event`、`record_typed_event`、`record_file_transfer`、`record_password_change`、`record_job_log` 等）。连接器 `POST /api/v1/connectors/{connector_id}/file-transfers` 保持可用：只接受受约束的 `FileTransferIngest` 字段，metadata 全部由服务端构造。`audit:write` 权限不再对应任意审计事件写入，仍用于报表目录创建（`POST /api/v1/governance/reports`）等既有语义。

**SIEM 投递当前是桩**：`backend/app/api/audits/service.py` 的 `SiemDeliveryClient` 只表达投递边界，不做任何真实 HTTP/syslog/Kafka 外呼，默认未配置时**当前事件不会离开本系统**。未配置真实投递时事件 `siem_delivery_status` 为 `not_configured`（未投递/未配置），`siem_delivery_error` 为 null、不写重试时间、投递尝试为 0。C-3 起投递经 **outbox 异步解耦**：`create_event` 在写事务内只落库事件（注入已配置客户端时为 `pending`，尝试 0），**不在锁内/写事务内做任何外部调用**；独立 worker 循环（`app/worker/audit_siem.py`，`AUDIT_SIEM_DELIVERY_ENABLED` 默认 true）持 Redis 单例锁异步领取投递，成功才 `delivered`、失败才 `failed`（落稳定错误码并写重试时间），超过 `AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS`（默认 3）进 `dead_letter` 不再自动重试。原 `force_siem_failure` 测试钩子已移除（B-6），审计 metadata 不再影响投递行为；测试模拟投递失败通过注入/替换投递客户端实现。真实远端 SIEM 端点尚未实现与验收（S-07 剩余项，后续独立任务，不在 C-5 范围；C-5 已落地生产配置护栏与 outbox 事务外投递边界，见 [runbooks](runbooks.md)「合规报表生产护栏（C-5）」）。`siem_delivery_error` 列与[历史值清洗 SQL](runbooks.md)只约束落库错误值，不代表已有真实投递。控制台「SIEM failed」聚合卡只统计 `failed`；`not_configured` 时显示 0，不代表投递健康。

## 审计链加固（C-3）

基线 S-04 剩余项收口：无密钥 SHA-256 → 带密钥 HMAC、首条并发重试、链头锚定、锁外 outbox 投递。

- **密钥化 HMAC**：新事件 `event_hash` 用 `AUDIT_CHAIN_HMAC_SECRET`（独立于 `SECRET_KEY`）做 HMAC-SHA256。生产环境该密钥必须显式设置且 ≥32 字符、不同于 `SECRET_KEY`，缺省/弱值启动即失败；开发/测试留空时用代码内公开的确定性常量，**不静默降级为无密钥 SHA-256**。
- **存量兼容**：`audit_events.hash_algorithm` 列（迁移 `c3v1a2b3c4d5`）标识算法——存量行为 `sha256`（legacy 无密钥），新事件为 `hmac-sha256`。校验按该列分派重算，legacy 链不被误判篡改；算法标识不参与哈希载荷，两种算法的规范化载荷一致。`siem_delivery_*` 与投递重试字段继续排除在哈希之外（B-6 语义不变），投递状态/重试变化不破坏链。
- **链头锚定**：`audit_chain_anchors` 表按租户记录检查点（序号、事件哈希、锚定哈希），锚定哈希自身成链（HMAC）。默认每条事件同事务锚定（`AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS=1`，首条必锚定）。事后整段删尾/回滚/重写/替换链头会被校验发现。锚定与事件同库，防部分篡改与误操作；整库沦陷仍需外部 WORM 归档（合规报表路径）兜底。**同库沦陷降级向量（审核探针证实）**：攻击者可删除全部 `audit_chain_anchors`，把每行 `hash_algorithm` 改为 `sha256` 并用无密钥 SHA-256 重算整链，库内 `verify_tenant_chain` 会返回通过——无密钥降级重写无法靠库内校验发现，必须依赖外部 WORM/离线锚定兜底。纯 legacy 链（C-3 前写入、无锚定）校验不报 `AUDIT_CHAIN_ANCHOR_MISSING`。
- **只读校验入口**：`python -m app.cli verify-audit-chain --tenant-id <id>`（或服务端 `app.api.audits.chain_verification.verify_tenant_chain`）。检查序号从 1 连续、`previous_event_hash` 衔接、每行按算法重算匹配、锚定成链且与事件一致。输出/报告只含计数、稳定问题码（`AUDIT_CHAIN_SEQUENCE_GAP`、`AUDIT_CHAIN_PREVIOUS_HASH_MISMATCH`、`AUDIT_CHAIN_EVENT_HASH_MISMATCH`、`AUDIT_CHAIN_ANCHOR_*`、`AUDIT_CHAIN_TAIL_TRUNCATED` 等）、序号与事件/锚定 ID，不含消息正文、metadata 或密钥。一致退出码 0，异常退出码 1。
- **首条并发重试**：租户无记录时行锁无行可锁，并发首写撞 `UNIQUE(tenant_id, sequence_number)` 后重读链尾限次重试（10 次、递增退避），成功得到正确序号与 `previous_event_hash`；耗尽抛稳定码 `AUDIT_CHAIN_APPEND_CONFLICT`，不重复写入、不破坏链；其它完整性错误原样抛出不吞掉。
- **outbox 异步投递**：见上方 SIEM 段。投递是 at-least-once：claim 短事务先提交尝试次数与可见性窗口，投递后、更新提交前退出时事件保持 `pending`/`failed`，可见性窗口到期后重投（接收方按事件 id 去重）；`siem_delivery_attempts` 在 claim 提交时即落库，系统性崩溃也会推进次数，预算耗尽的行在下一轮 claim 直接进 `dead_letter`，不再无限重投。单轮异常只记异常类名不终止循环；SIGTERM 随消费循环取消。未配置（内置桩）时 worker 空操作，`not_configured` 事件永不被领取。**事务边界（C-5，审核 P2-1 已修复）**：worker 按「短事务 claim+commit → 事务外投递 → 短事务更新」三段处理——claim 用 `FOR UPDATE SKIP LOCKED` 领取到期行、递增尝试次数并写可见性窗口，提交后立即释放行锁；外部投递期间不持有数据库行/表锁，同租户新事件追加（`latest_for_update`）不会被慢外呼阻塞；更新短事务只写 `siem_delivery_*` 列不改链字段。真实远端 SIEM 客户端接入是后续独立任务，接入时复用本事务边界。
- **保留与容量（E-2a）**：`audit_events`/`audit_chain_anchors` **不自动删除**——worker 的三表保留清理循环（`connector_enrollment_tokens`/`graphical_session_leases`/`automation_job_runs`）不碰这两张表，删行会破坏 hash chain 连续性与锚定校验。审计保留 = 外部归档/WORM（合规报表导出路径），不是库内删除；确需删除历史行须先 `verify-audit-chain`、完整备份并走变更工单，删除后链校验必然报断裂，需外部 WORM 副本兜底。`audit_events` 声明式分区与 JSON 列 DB 级约束列后续独立迁移项（存量未盘点、需改主键/唯一约束含分区键、sqlite/PG 方言与新迁移成本）。表清单、默认窗口、核对 SQL、容量/索引/归档指引见 [runbooks](runbooks.md)「数据保留与容量（E-2a）」。

## 文件传输

#t69 SFTP 通道继续产出 `FileTransferEvent`（路径、方向、字节数、sha256、成功/失败）。#t78 接线：

- HTTP：`HttpFileTransferEventSink` → `POST /api/v1/connectors/{id}/file-transfers`
- 进程内生产调度器：`AuditServiceFileTransferSink`（按会话绑定身份，直接写账本）

跨租户或非 active 连接器返回 `CONNECTOR_NOT_FOUND`（404，避免探测）。失败传输同样落账。响应不含文件正文、token、凭据。

## 已落账的动作

写入都走 `record_typed_event` / `record_password_change` / `record_job_log`，进入现有 hash chain。业务 `commit` 成功之后才写。审计写入失败只记错误日志，并把 `janusgate_audit_write_failures_total` 加一，不把已成功的业务变成 500。业务 `commit` 失败则不写审计。

| 动作 | category | 挂点 | 摘要 / metadata |
| --- | --- | --- | --- |
| `asset.create` / `asset.update` / `asset.delete` | `operate` | `POST/PATCH/DELETE /api/v1/assets/` | 写入时保存 `resource_name`（资产名），删除后仍可显示。更新只记 `changed_fields` 字段名 |
| `account.create` / `account.update` | `operate` | `POST/PATCH /api/v1/accounts/` | `resource_name` 是账号名。创建另记协议、资产 id。更新只记改过的字段名，不记值 |
| `account.rotation.schedule` | `operate` | `POST /api/v1/accounts/{id}/rotations` | `resource_name`、轮换 id、协议。这是发起轮换，不是轮换结果 |
| `password.change` | `password_change` | `POST /api/v1/auth/password/change` | 自助改密。不记旧密码或新密码。metadata 另存登录用户名 `account_username`。控制台账号列仍显示「登录密码」，不读这个字段 |
| `auth.login.succeeded` | `activity` | `issue_login_tokens`（口令、TOTP、短信、邮件、安全密钥、通行密钥、OIDC、OAuth2、CAS、SAML） | `method`、`sid`、`ip`、`user_agent`。审计失败不影响登录 |
| `auth.login.failed` | `activity` | `POST /api/v1/auth/login` 返回 401；`/login/2fa` 的 TOTP、短信、邮件验证码错误 | 尝试的用户名截断 120 字。不记密码或验证码，也不写能区分「用户不存在」和「密码错误」的原因。无效 2FA 票据和安全密钥要求不记这条。同一用户名在一个窗口内达到失败限额后，后续请求不再写这条 |
| `auth.login.rate_limited` | `activity` | 登录限流拒绝 | 每个限流键每个 60 秒窗口只写一条。`dimension` 为 `username` 或 `ip`，另有 `method`、截断后的 `attempted_username`、`ip`、`rejected_count`、`status=rate_limited`。不查用户，操作人匿名，租户为 `default`。同一窗口里其余被拒请求只计 `janusgate_login_rate_limited_total` |
| `auth.logout` | `activity` | `POST /api/v1/auth/logout` | 当前 `sid`。没有 `sid` 的旧令牌返回 204，不写吊销键 |
| `auth.session.revoked` | `activity` | `POST /api/v1/audits/login-sessions/{sid}/revoke` | 操作人和被踢的 `sid`、用户名。仅 admin |
| `auth.refresh.reused` | `activity` | `POST /api/v1/auth/token/refresh` 重用已轮换/已拉黑的旧 refresh | `sid`、`ip`、`status=failed`。不记令牌原文。触发时该 `sid` 的 access 与 refresh 令牌族一并吊销；不带 `sid` 的旧 refresh 重用时 `sid` 为空。审计失败不影响 401 拒绝 |
| `credential.rotate` | `password_change` | `CredentialRotationWorker.run_due_rotations` 与 `CredentialRotateWorkerHandler.__call__` | 成功和失败都记。metadata 为 `rotation_id`、`protocol`、`status`、`account_username`、`asset_name`。不记失败原因原文。操作人用 `requested_by`，空白则记 `system` |
| `job.completed` / `job.failed` | `job` | `AnsiblePlaybookWorkerHandler._record_run`、`AnsibleAdhocWorkerHandler._record_run` | `job_type` 为 `ansible.playbook` 或 `job.adhoc`。metadata 含 playbook 名、check mode、目标数、错误码。`running` 不写。`sync_job_execution` 不写，避免一次终态双写 |

控制台仍是 `/audits` 里的「操作日志 / 改密日志 / 作业日志」三个已有标签，按时间新到旧排列，空态都是「还没有记录」。三个标签只在页内做小映射，对不上的值回退显示原始 `event_type`。没有过滤、导出或详情抽屉，也没有新页面或新导航。

- 操作日志：时间、操作人、动作（创建 / 更新 / 删除 / 发起轮换）、资源（`资产 · 名称` 或 `账号 · 名称`）、摘要（更新为「修改了：字段名」，其它为「—」）。
- 改密日志：时间、操作人（无发起人时显示「系统」）、账号（轮换为 `账号名 @ 资产名`；自助改密为「登录密码」）、方式（自助改密 / 轮换）、结果（成功 / 失败，不显示错误原文）。
- 活动日志：时间、用户、事件、方式、IP、结果。`GET /api/v1/audits/activity-logs` 按 `sequence_number` 降序、`limit`/`offset` 分页（默认 50，最大 200），第一页是最新记录，控制台不再把这一页倒过来。操作日志、改密日志和作业日志仍由接口按升序返回，控制台只倒序当前页。登录成功、失败和被限流的事件都显示「登录」。结果列区分成功、失败和「被限流」。失败和被限流的用户名后加灰字「（尝试）」，不做链接；SSO 被限流没有用户名时用户列是「—」。登出显示「登出」。强制下线显示「被强制下线（操作人：用户名）」。不显示失败原因，也不显示 UA。没有方式时显示「—」。
- 作业日志：时间、发起人、作业类型（`Playbook：名称`，检查模式追加「（检查模式）」；临时命令显示「临时命令」）、目标数、结果。

## 未接的动作

这些不在本切片里，文档不把它们写成待办：

- 管理员重置密码
- RBAC、ACL、用户组以及其它资源的操作日志
- 过滤、导出、保留期
- `account.check`、`account.verify` 以及其它作业的 job 日志

## 生产 worker 装配

对齐 `dev` `dc81f72ab` 的消费循环仍是部分实现；部署清单对齐 `dev` `7c405ca53`。代码里有独立入口 `python -m app.worker`：创建 Redis 消费组、`XAUTOCLAIM` 取回、超过 5 次或轮换主键冲突时进死信、`SIGTERM` 后在 `AUTOMATION_SHUTDOWN_GRACE_SECONDS`（45 秒）内取消，并按 `(message_id, status)` 挡住重复的 job 审计。本地 Vault 拒绝轮换。持有 Redis 单例锁 `janusgate:automation:scheduler-lock`（`SET NX PX`）时，这个进程会调用 `tick_due_jobs` / `run_due_rotations`。同一进程还并行运行通知投递定时循环（`app/worker/notifications.py`，`NOTIFICATION_DELIVERY_ENABLED` 默认 true、只在 worker 进程生效，独立单例锁），见安装手册「通知投递循环」；以及 SIEM 投递 outbox 循环（`app/worker/audit_siem.py`，`AUDIT_SIEM_DELIVERY_ENABLED` 默认 true，独立单例锁 `janusgate:audit-siem-delivery:scheduler-lock`，C-3）。镜像 target `worker`、Compose profile `worker` 和 Helm `worker.enabled`（默认 false）已接上。容器宽限期是 60 秒。worker 进程的 `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8），显式配置端口后在 `WORKER_METRICS_HOST`（默认 127.0.0.1）提供 `GET/HEAD /metrics`；同进程还运行 `automation_job_audit_keys` 保留窗口清理循环（C-8，`AUTOMATION_JOB_AUDIT_KEY_*`，不在启动时扫表）以及三表数据保留清理循环（E-2a，`app/worker/retention_cleanup.py`，`RETENTION_CLEANUP_*` 与每表 `*_RETENTION_SECONDS`，`0`=禁用该表，不在启动时扫表，多副本幂等无单例锁）；`audit_events`/`audit_chain_anchors` 不自动删除，见 [runbooks](runbooks.md)「数据保留与容量（E-2a）」。现场抓取未验收。

不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。还没有做、也不要写成生产已落账的部分：

- `automation_job_audit_keys` 按时间清理仍未做
- 续约失败先取消且不 ack。handler 在 45 秒内结束时循环继续。宽限后仍 pending 才 `os._exit(1)`，日志是 `abandoned automation handler still running after shutdown grace; exiting process`。Compose 是 `restart: unless-stopped`，Kubernetes 是 `restartPolicy: Always`。重启后要等 360 秒最小空闲才取回同一条消息。容器宽限 60 秒必须大于 45 秒加 1 秒关闭余量。现场未验收
- `app.main` 的 lifespan 仍然只在退出时释放数据库引擎，不启动 `AutomationWorker`
- API 镜像的 `CMD` 仍是 `uvicorn app.main:app`。`worker` 阶段才是 `python -m app.worker`，而且默认 Compose 和 Helm 都不启动它

资产和账号的操作日志由 API 进程写入，部署 API 后就会落账。playbook、adhoc 的作业日志，以及轮换的改密日志，只在 worker 进程调用对应 handler 时落账。现场还没有验收这个进程。

## 安全边界

- metadata 继续走 `redact_metadata`（password / token / secret / credential 等）
- 改密日志不记录旧/新密码或 Vault `secret_id`
- 作业日志丢弃 `stdout` / `stderr` / `inventory` / `output`
- 在线 PAM 会话不返回 `connection_url`、`connection_token_id`
- 登录会话列表不含令牌。登录限流、活动日志和登录会话共用同一个取 IP 函数。`TRUSTED_PROXY_CIDRS` 为空时是连接对端地址，不读 `X-Forwarded-For`；经反向代理且名单为空时，这是代理地址，IP 限额会误伤，生产必须配置。名单非空且对端落在受信网段内时，从 `X-Forwarded-For` 自右向左取第一个非受信地址。会话连接和会话共享仍只用连接对端
- 审计写入仅服务端钩子（B-6）：通用 POST 写入口已移除，`audit:write` 不构成任意审计事件写入权限
- 读接口要 `audit:read`（或 `admin`）；强制下线只要 `admin`，`audit:write` 不够。跨租户或不存在返回 404。连接器入库要 `connectors:write`（或 `admin`）
- Redis 不可用时，登录返回 503「暂时无法登录」，列表和强制下线返回 503「暂时无法访问登录会话」，访问校验和 refresh 返回 401。登出时若吊销写入失败返回 503「暂时无法登出」；若访问校验已经因 Redis 不可用拒绝，则先返回 401
- 会话记录和 `jwt:revoked-sid` 的 TTL 等于 refresh 寿命（默认 7 天）。刷新沿用原 `sid`，并把会话键和租户索引的 TTL 顺延到新 refresh 的寿命，不另记一行。会话键已经不在时按用户和租户补登记；没有 `sid` 的旧 refresh 第一次刷新也补登记。Redis 写失败时这次刷新不签发。Redis 重启后列表清空，已踢下线的标记也一并丢失，历史只留在活动日志；对方再次刷新后会重新出现在列表里，可以再踢一次
- OIDC、OAuth2、CAS、SAML 在回调时就签发会话。用户不来换票时，这条会话仍占着列表，直到 TTL 到期
- 没有 `sid` 的访问令牌在第一次刷新之前不会出现在列表里，`POST /auth/logout` 也不能按会话吊销
- 查询强制当前用户 `tenant_id`，不接受前端传入 tenant

## 控制台

`/audits` 的标签页：全部事件、操作日志、活动日志、文件传输、改密日志、作业日志、登录会话、在线 PAM 会话。详情抽屉仍只展示脱敏 metadata。

登录会话按签发时间倒序，`limit`/`offset` 分页（默认 50，最大 200）。控制台按这个顺序翻页，不再在页内重排。页头固定一行灰字：「仅列出本次上线后签发的登录会话；会话缓存重启后列表会清空，历史登录记录请看活动日志。」空态是「没有在线的登录会话」。管理员看到自己的当前会话时有灰色标签「当前会话」。操作列只对 admin 显示，按钮是「强制下线」。确认正文是「下线后该会话立即失效，对方需要重新登录。」踢自己当前会话时改为「这是你当前的会话，下线后你将被登出。」确认后回到登录页。成功提示「已下线」；404 刷新列表并提示「该会话已不在线」；其它错误提示「下线失败」。

`/sessions` 提供创建会话共享和加入观察入口；分享 Token 只在创建响应中展示，不回显连接地址或凭据。
实时观察事件可用 `scripts/phase6-session-observation-redis-smoke.sh` 在真实 Redis pub/sub 上验证；
该 smoke 不代表真实多副本业务环境已经部署验收。

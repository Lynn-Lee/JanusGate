# Phase 3 API 契约与错误码规范

> 面向 #t36 前端控制台、#t38 E2E smoke 和 #t41 QA 门禁。本文件记录当前后端稳定契约，后续新增 API 默认沿用。

更新时间：2026-12-24

Wave 5 Batch 1 的租户选择、审计理由请求头、资产分页与 WS 认证见[接口文档](site/api.md)。

管理员重置密码时必须提供 UTF-8 百分号编码的 `reason` 请求头。PATCH 账号时包含任一凭据字段、`status` 或 `use_token_request`，或 PATCH 用户时包含 `is_active`，同样必须提供该头，即使值未变化。纯资料更新可省略。缺失必填理由、解码后仅含空白或去除首尾空白后超过 500 字符均返回 422。成功变更时，提供的理由写入 `metadata.reason` 并参与审计验链。
范围：已实现 API 的联调契约。机器可读的完整路径和请求体以 `docs/site/openapi.json` 为准。本文后面的章节按功能补充错误码和安全约束。

## 基础约定

- API 前缀：业务接口统一在 `/api/v1/*` 下暴露；健康检查保留 `/health`。
- 认证：默认使用 Bearer access token；未认证或 token 失效返回 `401`。
- 租户/权限：接口必须通过 `current_user` / `require_permission` 或业务层 actor-aware 查询控制租户与资源边界。Phase 4 起 `current_user` 会返回 `tenant_id`，以及可选的 `organization_id`、`team_id`、`project_id`；新增 DB 查询优先使用 `app.tenancy.scope.scoped_select()` 注入租户过滤。
- Connector 信任：连接器注册、心跳、key rotation 和 connection token 签发必须 fail-closed。Phase 4 #t45 起 registry 会维护 `last_heartbeat_at` 租约，过期连接器不得签发 connection token；enrollment token 可绑定 mTLS 证书指纹，签发 token 时 presented fingerprint 必须与注册记录一致；enrollment token 也可绑定 attestation nonce/digest，注册请求必须携带匹配声明；active connector 可轮换 public key fingerprint，并记录 previous/current fingerprint 与轮换时间。C-6 起 enrollment token 持久化（只存摘要、一次性原子消费），受信任连接器只能凭 token 经 `POST /api/v1/connectors/enroll` 注册，管理端免 token 直建路径已移除；后端 `ConnectorSdkClient` 封装持久化 Connector 管理 API，SDK 异常不得泄露 bearer token 或 enrollment token。
- 时间字段：响应中业务时间优先使用 ISO 8601 字符串或 OpenAPI `date-time` schema，不返回本地化展示文案。
- 分页/列表：现阶段列表响应优先返回 `items + total`；资产等历史接口仍保持数组响应，前端需按 OpenAPI 读取。

## 统一错误响应

所有由 FastAPI `HTTPException`、业务 `AppError`、`ValueError` 与请求体验证触发的错误，统一返回 `ErrorResponse`：

```json
{
  "code": "WORKFLOW_REQUEST_NOT_FOUND",
  "message": "WORKFLOW_REQUEST_NOT_FOUND",
  "detail": "WORKFLOW_REQUEST_NOT_FOUND",
  "request_id": ""
}
```

字段说明：

| 字段 | 含义 |
| --- | --- |
| `code` | 前端和 QA 可稳定断言的错误码。若 `detail` 是大写业务码（如 `SELF_APPROVAL_NOT_ALLOWED`），直接提升为 `code`；否则按 HTTP 状态映射。 |
| `message` | 可展示或可记录的错误摘要。中文业务错误会原样保留。 |
| `detail` | 兼容 FastAPI 旧契约的详情字段；已有前端可继续读取。422 校验错误为字段错误数组。 |
| `request_id` | 请求追踪 ID；当前未接入网关时为空字符串，若上游传 `X-Request-ID` 会回显。 |

默认状态码映射：

| HTTP | 默认 `code` |
| --- | --- |
| 400 | `BAD_REQUEST` |
| 401 | `UNAUTHORIZED` |
| 403 | `FORBIDDEN` |
| 404 | `NOT_FOUND` |
| 422 | `VALIDATION_ERROR` |

## OpenAPI 约定

- `/openapi.json` 必须包含 `components.schemas.ErrorResponse`。
- 常见 `400/401/403/404/422` 响应在 OpenAPI 中统一引用 `ErrorResponse`，便于前端 client 生成或手写类型。
- 新增路由必须声明 `response_model`；若返回列表，优先使用 `{items,total}` 包装，避免前端无法区分页码和全集合。

## Phase 3 核心 API 分组

- Auth：`/api/v1/auth/*`，登录、2FA、refresh、当前用户、密码/API key。
- Assets：`/api/v1/assets/*`，资产、平台、受控连接测试，以及当前用户的资产收藏。
- Wave 2A 新增管理端资产、平台更新与删除、本地用户写入及连接账号摘要接口。请求字段、权限和冲突码见[管理与连接接口](site/api.md)。`/api/v1/auth/me` 补充 tenant_id，用于隔离本地访问记录。
- Accounts：`/api/v1/accounts/*`，Phase 4 资产账号托管与 Vault secret 引用。
- Sessions：`/api/v1/sessions/*`，会话创建/关闭，JIT grant 绑定。
- Workflow/JIT：`/api/v1/workflows/*`，申请、提交、审批、拒绝、撤销、active grant。
- Approval Policies：`/api/v1/workflows/approval-policies`，Phase 4 JIT 策略模板 / 审批策略基础管理与当前租户策略模拟。
- Audit/SIEM：`/api/v1/audits/events`、`/api/v1/audits/reports/summary` 与 `/api/v1/audits/reports/compliance`，审计事件检索、当前租户报表汇总和合规报表导出基础；B-6 起通用审计写接口（`POST /events`、`/operate-logs`、`/activity-logs`）已移除，审计事件仅由服务端内部钩子写入，`audit:write` 不再对应任意审计事件写入（仍用于报表目录创建等既有语义）；C-3 起审计链密钥化 HMAC（`AuditEvent.hash_algorithm` 标识 `hmac-sha256` 新链 / `sha256` 存量 legacy 链）、链头锚定（`audit_chain_anchors`，迁移 `c3v1a2b3c4d5`）、首条并发限次重试与 outbox 异步投递（创建只落库 `pending`/`not_configured`，锁内无外呼；worker 投递成功 `delivered`、失败 `failed`、超限 `dead_letter`），只读链校验入口 `python -m app.cli verify-audit-chain`；真实远端 SIEM 端点尚未实现与验收，默认未配置时事件为 `not_configured`（见 `docs/site/audit-types.md`）；合规报表响应包含 append-only WORM 归档元数据，不包含原始审计 metadata/message/resource/session 明细。
- Tenancy：`/api/v1/tenancy/*`，Phase 4 组织/团队/项目管理与租户隔离 API。
- Session Recordings：`/api/v1/sessions/{session_id}/recordings` 与 `/api/v1/session-recordings/*`，Phase 4 会话录制元数据、命令事件上报与命令检索。
- Webhook Endpoints：`/api/v1/webhook-endpoints/*`，Phase 4 WebHook / 通知中心 endpoint 管理基础；Phase 6 #t75 扩展 `channel_type`（webhook / 钉钉 / 飞书 / Lark / 企微 / Slack / SMS / 邮件 / 站内信），IM 凭据从 URL 剥离后加密落库。
- Notification Rules：`/api/v1/notification-rules/*`，Phase 4 WebHook / 通知规则管理基础；规则禁止绑定 inbox 渠道。
- Notification Subscriptions：`/api/v1/notification-subscriptions/*` 与 `POST /api/v1/notification-events/`，Phase 6 #t75 系统消息订阅与按规则/订阅扇出。
- Notification Templates（E-5a）：`/api/v1/notification-templates/*` 与 `preview`，租户级消息模板 CRUD/启停与白名单变量渲染，见「E-5a 通知消息模板与投递报表 API」。
- Notification Deliveries：`/api/v1/notification-rules/{rule_id}/deliveries` 与 `/api/v1/notification-deliveries/*`（含 E-5a `report` 统计报表），Phase 4 WebHook 可靠投递队列基础；`NotificationDeliveryWorker` 负责到期投递、失败重试和 dead-letter 状态推进；#t75 `ChannelNotificationSender` 按渠道分发 IM / HTTPS 网关 / 站内信，错误不泄露 payload 或下游响应体。
- In-App Messages：`/api/v1/in-app-messages/`，Phase 6 #t75 当前用户站内信列表。
- Governance：`/api/v1/governance/*`，Phase 6 #t79 平台治理：资源标签、动态系统配置、用户偏好、泄露密码库与报表目录；动态配置拒绝未知键与密钥类字段，泄露密码库只存 SHA-256，报表运行不返回审计明细。本地密码历史近 5 条 bcrypt（改密复用拒绝文案「不能使用最近用过的密码」），API 永不回显 `password_hash`。
- Admin：`/api/v1/admin/users/` 管理员用户目录（`users:manage`）。原 Phase 5 #t58 `license-summary`/`license-config` 商业授权端点已随 E-6b 下线（404），见「Phase 5 Edition / License Boundary（#t58，已下线）」。

## 资产收藏

收藏只标记当前用户已经可以 connect 的资产，不授予访问权。

- `PUT /api/v1/assets/{asset_id}/favorite`：幂等收藏。需要 `assets:read`。已收藏时不新增行，响应 `200` `{"is_favorite": true}`。
- `DELETE /api/v1/assets/{asset_id}/favorite`：幂等取消。未收藏时同样 `200` `{"is_favorite": false}`，只删除当前租户、当前用户的行。
- `GET /api/v1/assets/?favorite=true`：在使用面可见资产上再按当前用户收藏收窄。每一项包含 `is_favorite`。省略该参数或传 `false` 时返回全部可连接资产，并带上是否已收藏。

无 AssetPermission、资产不存在或跨租户一律 `404`，`message` 与 `detail` 为「资产不存在」。缺少 `assets:read` 仍是 `403`。授权收回后收藏行保留，但列表和详情都不再返回该资产，会话创建仍是 `404`。删除资产时 `asset_favorites.asset_id` 级联删除。

## Phase 5 Edition / License Boundary（#t58，已下线）

按产品负责人书面决策（2026-12-18，E-6b），项目直接开源（Apache-2.0），不走商业版/双许可，#t58 Edition/License 商业授权契约整体下线：

- `GET /api/v1/admin/license-summary` 与 `POST /api/v1/admin/license-config` 已移除，访问返回 404；`LicenseSummary`/`LicenseConfigRequest` schema 不再出现在 `docs/site/openapi.json`。
- `JANUSGATE_EDITION` 与全部 `JANUSGATE_LICENSE_*` 配置项、`license:manage` 权限、`admin.license_config.updated` 审计事件与 `license_configurations` 表（迁移 `e6b1a2b3c4d5` 删除）一并移除。
- 所有功能统一按开源版提供，不再有 community/enterprise feature flag；前端 License / Edition 摘要与激活表单已删除。

许可口径与未完成法务事项见 `docs/site/license-compliance.md`。

## Phase 4 Automation Worker Queue（#t52）

Approval policy DSL 当前支持 `context_equals`、`context_in`、`context_number_gt`、`context_number_gte`、`context_number_lt`、`context_number_lte`、`context_number_between`、`context_number_not_between`、`context_not_equals`、`context_not_in`、`context_exists`、`context_contains`、`context_not_contains`、`context_starts_with`、`context_ends_with`、`context_matches_regex`、`context_ip_in_cidr`、`context_time_between`、`context_time_not_between` 以及 `all` / `any` 递归组合表达式。数值比较和数值区间会拒绝 bool、非数字、NaN/Infinity、缺失字段或非法区间；任何未知 DSL key、非法结构或条件不匹配都 fail-closed 为 `NO_MATCHING_POLICY`，响应不回显 DSL 条件。

当前切片定义后端 worker 队列写入、单轮消费循环、最小调度 API、`asset.scan` worker handler、`credential.rotate` worker handler 与 `ansible.playbook` worker handler 契约。`AutomationJobQueue` 使用 Redis Streams 风格 `xadd` 写入 `janusgate:automation:jobs`，字段均为字符串，payload 以 `payload_json` 保存，并显式标记 `payload_format=json`。`AutomationWorker` 通过 Redis Streams consumer group 读取消息，按 `job_type` 分发到显式注册的 handler，并仅在 handler 成功后 ack。`AssetScanWorkerHandler` 消费 `asset.scan` 消息时会按当前租户和 active 状态确认资产存在，并只把资产 ID、租户、名称、地址、端口和平台 ID 传给扫描执行器，不传递 legacy credential 字段。`CredentialRotateWorkerHandler` 消费 `credential.rotate` 消息时会按当前租户和 active account 边界确认账号存在，创建 `CredentialRotation` 记录并调用显式改密执行器；队列 payload 只携带 account id 与可选 reason，不携带 secret 引用之外的凭据材料。`AnsiblePlaybookWorkerHandler` 消费 `ansible.playbook` 消息时会按当前租户和 active asset 边界确认全部目标资产存在，并只把 playbook 名称、check mode、请求人和不含 legacy credential 的目标摘要传给显式 runner 契约。`LocalAnsiblePlaybookRunner` 会把 playbook 名称收敛到配置的 playbook root 内相对 `.yml/.yaml` 文件，渲染不含凭据的临时 JSON inventory，在临时 runtime 目录执行 `ansible-playbook`，仅传递去敏后的基础环境变量，并通过 `ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS` 限制执行时间；超时时会返回 `ANSIBLE_PLAYBOOK_TIMED_OUT` 并回收本地子进程。后端可通过 `ANSIBLE_PLAYBOOK_ROOT`、`ANSIBLE_RUNTIME_ROOT`、`ANSIBLE_PLAYBOOK_EXECUTABLE`、`ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS`、`ANSIBLE_PLAYBOOK_MEMORY_LIMIT_MB` 和 `ANSIBLE_PLAYBOOK_CPU_LIMIT_SECONDS` 装配该 runner；CPU/内存限制在支持 POSIX `setrlimit` 的本地执行环境中应用于子进程。`AutomationJobRun` 会持久化 `ansible.playbook` 的 running/completed/failed 状态、Redis message id、请求人、playbook 名称、check mode、目标数量和脱敏错误码，不保存 inventory、stdout、stderr 或 secret payload；`GET /api/v1/automation/jobs/runs` 可按当前租户只读查询这些执行状态元数据。

## Wave 3 作业、设置与个人安全

本轮新增路由、权限和冲突处理见[API 文档](site/api.md)。控制台写入需要 JWT 登录会话。

- `GET /api/v1/job-center/executions/{execution_id}` 按租户及 `automation:read` 返回执行记录和可空的 `stdout`、`stderr`、`started_at`、`finished_at`、`exit_code`。输出仅在执行详情中提供，列表和终态审计不含输出。
- 作业、Playbook、变量集、端点、路由规则、通知渠道与订阅均支持 PATCH 和 DELETE。作业删除保留执行历史，删除被引用的配置会返回 409。通知渠道 PATCH 省略字段保留原值，显式 null 返回 422。停用后 pending 和 failed 消息转为 dead_letter，重新启用不补发。
- `POST /api/v1/webhook-endpoints/{channel_id}/test` 要求登录会话和 `webhooks:write`。202 返回 `delivery_id`，送达状态以投递报表为准。停用返回 409。同一租户同一渠道 30 秒内重复测试返回 429 `CHANNEL_TEST_RATE_LIMITED` 和 `Retry-After: 30`。
- `GET /api/v1/auth/sessions` 只列出当前账号的登录会话。使用 `POST /api/v1/auth/sessions/{sid}/revoke` 下线本人会话。当前租户的密码最短长度由 `GET /api/v1/auth/password/policy` 返回。

## Phase 5 Database Read Routing（#t53）

可配置只读副本通过 `DATABASE_READ_REPLICA_URL` 装配；未配置时 read session factory 复用 writer engine，不改变本地开发和单副本部署行为。资产列表、资产详情、平台列表、账号列表、账号轮换列表、会话列表、会话录制命令时间线、命令检索、Tenancy Organization/Team/Project 列表、WebHook endpoint 列表、通知规则列表、通知投递列表、Connector 列表、SSH CA 列表、SSH CA trust bundle、SSH certificate 列表、Automation job run 列表、approval policy 列表、认证态用户详情 `/api/v1/auth/me`、Workflow request 列表/详情以及 active JIT grant 列表 GET 路由已通过 read database dependency 或 read session service factory 读取。审计事件已持久化（#t61）：`AuditService` 自管读写会话，写入走 writer engine、读取走 read session factory（配置 `DATABASE_READ_REPLICA_URL` 时走只读副本），故 `GET /api/v1/audits/events`、`GET /api/v1/audits/reports/summary` 与 `GET /api/v1/audits/reports/compliance` 不挂请求级 `get_read_db` 依赖，而是通过审计服务内部的 read session factory 读取 `audit_events` 表；`tests/test_database_routing.py` 已把这些 audit 路由登记为「自管会话、无请求级 DB 依赖」，并覆盖所有 GET 路由必须被归类。图形录像播放相关 GET（#t70）同样经 `GraphicalRecordingCoordinator` 自管 session factory 读取，不挂请求级 `get_db`/`get_read_db`：`GET /api/v1/session-recordings/{recording_id}/graphical-manifest`、`graphical-content`、`graphical-playback`、`GET /api/v1/session-recordings/graphical-replayable`、`GET /api/v1/sessions/{session_id}/graphical-recording`；`tests/test_database_routing.py` 将其登记为「图形录像自管会话」库存。会话生命周期状态也已持久化（#t62）：`SessionGatewayService` 经自管会话的 `SqlAlchemySessionStore` 落库到 `sessions` 表，会话跨副本共享、重启不丢；参与写流程的读（关闭前 `get`、按 JIT grant 撤销前列举）走主库以避免只读副本延迟漏掉刚变更的会话，仅面向用户的会话列表走只读副本；会话 create/close 路由仍经 `get_session_gateway_service` 装配 writer session（供 Workflow store 与 grant 消费共用请求事务），列表经 `get_read_session_gateway_service`。登录、2FA、refresh token、MFA/密码/API key 变更、Session connection token 签发、Session 创建和关闭，以及 Workflow request 创建、提交、审批、拒绝、撤销继续使用 writer session，以保证 token 消费、状态机变更、grant 生成、审计和 session revoke 相关路径强一致。

支持的 `job_type` 白名单：

- `asset.scan`
- `credential.rotate`
- `ansible.playbook`
- `account.check`
- `account.change_secret`

### POST `/api/v1/automation/jobs/asset-scans`

用途：按当前认证用户租户调度一个资产扫描后台任务，写入 `asset.scan` 队列消息。

鉴权：需要登录态；`automation:write` 或 `admin` 权限可访问。后端使用当前用户 `tenant_id` 和 `id` 写入队列，不接受前端传入 tenant 或 requested_by。

请求体：

```json
{
  "asset_id": 42,
  "scan_profile": "ssh-baseline"
}
```

响应 `202`：

```json
{
  "job_id": "1700000000000-0",
  "job_type": "asset.scan",
  "status": "queued"
}
```

安全语义：

- API payload 只包含 asset id 与 scan profile，不接受密码、token、secret、私钥或连接串。
- `AutomationJobQueue` 继续执行敏感字段名拒绝和 JSON-only 序列化约束。
- `asset.scan` worker handler 已按租户和 active asset 边界接入显式扫描执行器协议；具体网络探测实现仍需作为后续执行器切片单独验收。

### POST `/api/v1/automation/jobs/credential-rotations`

用途：按当前认证用户租户和账号可见范围调度一个凭据轮换后台任务，写入 `credential.rotate` 队列消息。

鉴权：需要登录态；`automation:write` 或 `admin` 权限可访问。后端使用当前用户 `tenant_id`、项目范围和 `id` 写入队列，不接受前端传入 tenant 或 requested_by。

请求体：

```json
{
  "account_id": 1,
  "reason": "quarterly rotation"
}
```

响应 `202`：

```json
{
  "job_id": "1700000000000-0",
  "job_type": "credential.rotate",
  "status": "queued"
}
```

安全语义：

- API 入队前必须通过当前 actor scope 确认 account 可见；跨租户或跨项目账号返回 `ACCOUNT_NOT_FOUND`。
- 队列 payload 只包含 account id 和可选 reason，不携带 secret_id、凭据明文、token、私钥或连接串。
- `credential.rotate` worker handler 会按当前租户确认 active account，创建轮换记录并调用显式改密执行器；执行成功后更新账号 `secret_id` 和轮换记录，执行失败时标记 rotation `failed` 并保留原账号 secret。

### POST `/api/v1/automation/jobs/account-checks`

用途：调度 `account.check` 配置健康检查。worker 只检查当前租户 active account/asset、用户名、协议
和 secret 引用完整性，不解包 Vault、不建立远端连接；失败写入 `AccountRisk(check_failed)` 和
脱敏 `AutomationJobRun`。

请求体：`{"account_id": 1}`。队列 payload 只包含 `account_id`，跨租户/不可见账号返回
`ACCOUNT_NOT_FOUND`，缺少 secret 引用返回 `ACCOUNT_SECRET_REFERENCE_MISSING`。

`account.change_secret` 以同一 JSON-only payload 语义复用 `CredentialRotateWorkerHandler`；
它只携带 account ID 与可选 reason，改密执行器通过显式 rotator 使用 Vault/连接器边界，不经过 shell。

### POST `/api/v1/automation/jobs/account-gathers`

用途：调度 `account.gather` 远端账号发现。仅允许当前租户 active asset；队列 payload 只包含
`asset_id`。worker 使用当前资产已批准的 active SSH bootstrap account，远端成功后按用户名去重，
创建 `status=discovered` 且 `secret_id` 为空的本地记录；不采集远端密码、私钥或 token。未批准主机
密钥、bootstrap 缺失或远端执行器失败时 fail-closed，不创建新账号并记录 `AccountRisk(gather_failed)`。

### POST `/api/v1/automation/jobs/account-removes`

用途：调度 `account.remove` 远端账号移除。仅允许当前租户 active SSH 账号；队列 payload 只包含
`account_id`。worker 在解包 Vault 前校验已批准主机密钥，远端移除成功后才把本地账号标记为
`removed`；未批准主机密钥、非 SSH 账号或未装配远端执行器均 fail-closed，并记录
`AccountRisk(remove_failed)`，不删除本地记录、不在响应或队列中暴露凭据。

### POST `/api/v1/automation/jobs/playbooks`

用途：按当前认证用户租户调度一个 Ansible playbook 后台任务，写入 `ansible.playbook` 队列消息。

鉴权：需要登录态；`automation:write` 或 `admin` 权限可访问。后端使用当前用户 `tenant_id` 和 `id` 写入队列，不接受前端传入 tenant 或 requested_by。

请求体：

```json
{
  "playbook_name": "linux-baseline.yml",
  "target_asset_ids": [42, 43],
  "check_mode": true
}
```

响应 `202`：

```json
{
  "job_id": "1700000000000-0",
  "job_type": "ansible.playbook",
  "status": "queued"
}
```

安全语义：

- API payload 只包含 playbook 名称、目标资产 ID 列表和 check mode；额外字段 fail-closed 为请求校验错误。
- 队列 payload 不携带 extra vars、password、token、secret、私钥或连接串。
- `ansible.playbook` worker handler 已按租户确认 active 目标资产，并只向显式 runner 契约传递无凭据目标摘要；本地 `ansible-playbook` adapter 已覆盖 playbook root 路径收敛、临时 inventory 渲染、check mode 传递、不继承 secret/token 环境变量的 runtime 目录基础沙箱，以及执行超时和超时子进程回收。

### GET `/api/v1/automation/jobs/runs`

用途：按当前认证用户租户查询后台执行状态元数据，供控制台或运维侧查看 `ansible.playbook` job run 的 running/completed/failed 状态。

鉴权：需要登录态；`automation:read` 或 `admin` 权限可访问。后端只读取当前用户 `tenant_id` 下的 run，不接受前端传入 tenant。

响应 `200`：

```json
{
  "items": [
    {
      "message_id": "1700000000000-0",
      "job_type": "ansible.playbook",
      "status": "completed",
      "requested_by": "user-1",
      "playbook_name": "linux-baseline.yml",
      "check_mode": true,
      "target_count": 2,
      "error_code": null
    }
  ],
  "total": 1
}
```

安全语义：

- 响应只返回 job run 状态元数据，不返回 queue payload、inventory、stdout、stderr、secret 引用、凭据明文或下游执行输出。
- 租户隔离以当前认证用户为准，跨租户 run 不参与列表或 total。

安全语义：

- 队列消息只允许 JSON 序列化 payload，不使用 pickle 或任意 Python 对象派发。
- 未知 `job_type` fail-closed 为 `UNSUPPORTED_AUTOMATION_JOB_TYPE`。
- 未配置 handler 时 fail-closed 为 `AUTOMATION_JOB_HANDLER_NOT_CONFIGURED`，不得 ack 消息。
- 非 JSON payload format fail-closed 为 `UNSUPPORTED_AUTOMATION_JOB_PAYLOAD_FORMAT`，不得 ack 消息。
- payload 键名包含 password/token/secret/private key/connection string 等敏感字段时 fail-closed 为 `AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET`。
- `secret_id` 这类 Vault 引用可由后续执行器显式传递，但队列契约不得承载凭据明文。

## Phase 4 Audit Report API（#t49）

### GET `/api/v1/audits/reports/summary`

用途：返回当前租户审计事件的报表中心基础汇总，用于 SIEM/告警/合规报表后续页面和导出能力。

鉴权：需要登录态；`audit:read` 权限可访问。接口只读取当前用户 `tenant_id` 的审计事件，不接受前端传入 tenant。

前端：`/audits` 审计日志页读取该接口展示报表总事件、高危事件和 SIEM failed 聚合卡片；页面不展示该接口之外的原始 metadata、message、resource_id、session_id 明细。

响应 `200`：

```json
{
  "tenant_id": "tenant-a",
  "total": 2,
  "high_or_critical_total": 2,
  "by_severity": {
    "high": 1,
    "critical": 1
  },
  "by_category": {
    "session": 1,
    "connector": 1
  },
  "by_siem_delivery_status": {
    "not_configured": 2
  }
}
```

安全语义：

- 响应只返回聚合计数，不返回 audit metadata、message、resource_id、session_id 或任何可能含 token/secret/password 的明细字段。
- 租户隔离以当前认证用户为准，跨租户事件不会参与统计。
- `high_or_critical_total` 用于告警中心后续切片的高危事件入口，不等同于已实现告警投递。
- `by_siem_delivery_status` 按 `siem_delivery_status` 聚合：默认未配置真实投递时事件为 `not_configured`（不写错误与重试时间）。C-3 起投递经 outbox 异步解耦：注入已配置客户端时创建落库 `pending`，worker 投递成功才计入 `delivered`、失败计入 `failed`（稳定码 + 重试时间）、超过最大尝试次数计入 `dead_letter`（不再自动重试）。`not_configured` 不代表投递健康。

## Phase 5 Audit Compliance Report API（#t54）

### GET `/api/v1/audits/reports/compliance`

用途：导出当前租户指定合规模板的审计完整性证明基础，用于 SOC2/ISO 类访问审计材料的后续文件导出与签章能力。

鉴权：需要登录态；`audit:read` 权限可访问。接口只读取当前用户 `tenant_id` 的审计事件，不接受前端传入 tenant。

查询参数：

```text
template=soc2-access
```

响应 `200`：

```json
{
  "schema_version": "janusgate.audit-compliance.v1",
  "export_format": "json",
  "content_type": "application/vnd.janusgate.audit-compliance+json;version=1",
  "download_filename": "janusgate-soc2-access-tenant-a-20260705T154000Z.json",
  "tenant_id": "tenant-a",
  "template": "soc2-access",
  "total": 2,
  "event_ids": ["audit-1", "audit-2"],
  "hash_chain_start": "sha256...",
  "hash_chain_end": "sha256...",
  "period_start": "2026-07-05T15:30:00Z",
  "period_end": "2026-07-05T15:35:00Z",
  "generated_at": "2026-07-05T15:40:00Z",
  "report_signature": "hmac-sha256...",
  "report_signature_algorithm": "hmac-sha256",
  "report_signature_key_id": "local-secret-key"
}
```

安全语义：

- 响应只返回事件 ID、hash chain 起止、报告期间、模板、正式 JSON 导出格式元数据、报表签名、签名算法和签名 key id。
- 响应不返回 audit metadata、message、resource_id、session_id、SIEM 下游错误或任何可能含 token/secret/password 的明细字段。
- 租户隔离以当前认证用户为准，跨租户事件不会进入 `event_ids`、hash chain 起止或 total。
- 前端 `/audits` 使用该接口生成 SOC2 合规报表 JSON 下载文件，并使用 `download_filename` 与 `content_type` 作为下载文件名和 Blob media type；页面只展示事件数量与报表签名摘要，不展示原始审计明细。

## Phase 4 Approval Policy API（#t48）

### POST `/api/v1/workflows/approval-policies`

用途：在当前租户内创建一条 JIT approval policy template，用于审批策略 DSL、版本管理和策略模拟接入。

鉴权：需要登录态；`admin` 或 `workflow:admin` 权限可访问。后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "resource_selector": {
    "asset_id": "asset-1",
    "protocol": "ssh"
  },
  "action_selector": "session.connect",
  "approver_subject_ids": ["manager-1"],
  "approver_mode": "named_user",
  "require_mfa_for_requester": true,
  "require_mfa_for_approver": true,
  "max_grant_ttl_seconds": 900,
  "allow_self_approval": false,
  "risk_level": "high",
  "rollout_percentage": 100,
  "dsl_conditions": {
    "context_equals": {
      "protocol": "ssh"
    },
    "context_in": {
      "account_tier": ["production", "break-glass"]
    },
    "context_number_gte": {
      "risk_score": 80
    },
    "context_number_lte": {
      "session_duration_minutes": 60
    },
    "context_number_between": {
      "risk_score": {"min": 70, "max": 90}
    },
    "context_number_not_between": {
      "risk_score": {"min": 0, "max": 69}
    },
    "context_not_equals": {
      "maintenance_window": "true"
    },
    "context_not_in": {
      "account_tier": ["sandbox", "break-glass"]
    },
    "context_exists": ["ticket_id", "risk_score"],
    "context_contains": {
      "ticket_id": "CHG-"
    },
    "context_not_contains": {
      "ticket_id": "BREAKGLASS"
    },
    "context_starts_with": {
      "ticket_id": "CHG-"
    },
    "context_ends_with": {
      "ticket_id": "-EMERGENCY"
    },
    "context_matches_regex": {
      "ticket_id": "^CHG-[0-9]{3}$"
    },
    "context_ip_in_cidr": {
      "source_ip": ["203.0.113.0/24", "2001:db8:42::/48"]
    },
    "context_time_between": {
      "request_time": {"start": "09:00", "end": "17:30"}
    },
    "context_time_not_between": {
      "request_time": {"start": "09:00", "end": "17:30"}
    },
    "any": [
      {
        "all": [
          {"context_equals": {"protocol": "ssh"}},
          {"context_in": {"risk_level": ["high", "critical"]}}
        ]
      },
      {"context_equals": {"break_glass": "true"}}
    ]
  }
}
```

响应 `201`：

```json
{
  "id": "ap_...",
  "tenant_id": "tenant-a",
  "resource_selector": {
    "asset_id": "asset-1",
    "protocol": "ssh"
  },
  "action_selector": "session.connect",
  "approver_subject_ids": ["manager-1"],
  "approver_mode": "named_user",
  "require_mfa_for_requester": true,
  "require_mfa_for_approver": true,
  "max_grant_ttl_seconds": 900,
  "allow_self_approval": false,
  "risk_level": "high",
  "rollout_percentage": 100,
  "created_at": "2026-07-04T06:40:00Z",
  "updated_at": "2026-07-04T06:40:00Z"
}
```

安全语义：

- 策略模板只能写入当前租户；跨租户读取不会返回该策略。
- `PolicyDecisionService` 可接收已加载的 approval policy template；匹配当前租户、action selector、resource selector 且落入 deterministic rollout bucket 的请求会要求 JIT approval，并在 `APPROVAL_REQUIRED` obligations 中返回 approval policy、审批人、MFA、TTL 和风险级别元数据。
- `rollout_percentage` 默认为 `100`，取值范围 `0-100`；`0` 表示当前 active policy 不命中任何 subject/resource，`100` 表示全部命中，`1-99` 使用策略 ID、租户、subject ID 和 resource ID 做稳定哈希分桶。灰度排除时响应保持 deny-by-default 的 `NO_MATCHING_POLICY`，不会返回 secret 或跨租户信息。
- `dsl_conditions.context_equals` 支持按请求 `context` 中的键值做精确匹配；`dsl_conditions.context_in` 支持按请求 `context` 中的键值做枚举匹配，枚举值必须是数组；`dsl_conditions.context_number_gte` / `context_number_lte` 支持按请求 `context` 中的数值做大于等于 / 小于等于阈值匹配；`context_number_between` 支持 `{min,max}` 闭区间匹配；`context_number_not_between` 支持 `{min,max}` 闭区间排除匹配。数值可为 JSON number 或可解析数字字符串，缺失、布尔值、非数字、NaN、Infinity、非法区间或 min 大于 max 均 fail-closed 为不命中；`dsl_conditions.context_not_equals` 支持按请求 `context` 中的键值做排除匹配，值相等时该策略不命中；`dsl_conditions.context_not_in` 支持按请求 `context` 中的键值做枚举排除匹配，枚举值必须是数组，命中枚举值时该策略不命中；`dsl_conditions.context_exists` 支持要求请求 `context` 携带指定字段，字段列表必须是非空字符串数组，缺失或值为 `null` 时不命中；`dsl_conditions.context_contains` / `context_not_contains` / `context_starts_with` / `context_ends_with` 支持要求请求 `context` 中指定字段为字符串且包含、不包含、前缀匹配或后缀匹配非空字符串片段，缺失、非字符串或空片段均不命中；`dsl_conditions.context_matches_regex` 支持要求请求 `context` 中指定字段为字符串且完整匹配非空 Python 正则表达式，缺失、非字符串、空 pattern 或非法 pattern 均不命中；`dsl_conditions.context_ip_in_cidr` 支持要求请求 `context` 中指定字段为 IPv4/IPv6 字符串且落入非空 CIDR 字符串数组任一网段，缺失、非法 IP、非法 CIDR、空数组或非字符串项均不命中；`dsl_conditions.context_time_between` 支持要求请求 `context` 中指定字段为 `HH:MM` / `HH:MM:SS` 或 ISO 8601 时间戳，且落入 `{start,end}` 定义的时间窗口，窗口边界同样使用时间字符串；`dsl_conditions.context_time_not_between` 使用相同时间格式和窗口语义，但要求请求时间落在窗口外；缺失、非法时间、非法窗口或非对象均不命中。`dsl_conditions.all` 和 `dsl_conditions.any` 支持非空数组形式的递归组合表达式，同一对象内多个条件按 AND 语义同时满足。不匹配、DSL JSON 损坏、`context_in` / `context_not_in` 非数组、数值阈值或区间非对象、`context_exists` 非数组或空数组、`context_contains` / `context_not_contains` / `context_starts_with` / `context_ends_with` / `context_matches_regex` / `context_ip_in_cidr` / `context_time_between` / `context_time_not_between` 非对象、`all` / `any` 非数组或空数组、`context_not_equals` 非对象或出现未支持操作符时 fail-closed 为 `NO_MATCHING_POLICY`。
- Phase 4 #t48 版本管理基础中，响应会返回 `policy_family_id`、`version` 与 `is_active`；新建策略默认为同 family 的 v1 active 版本。
- 响应不返回 DSL 条件、凭据、连接 token、审批下游密钥或外部通知 secret。

### GET `/api/v1/workflows/approval-policies`

用途：返回当前租户可见的 approval policy template 列表。

鉴权：需要登录态；`admin` 或 `workflow:admin` 权限可访问。响应按 repository 当前顺序返回 `{items,total}`。

版本语义：只返回当前租户 active/latest approval policy version；历史版本不会参与默认列表或策略模拟。

### POST `/api/v1/workflows/approval-policies/{policy_id}/versions`

用途：基于当前租户内已有 approval policy 创建同一 policy family 的新版本，用于后续灰度、回滚和 DSL 执行前的版本化基础。

鉴权：需要登录态；`admin` 或 `workflow:admin` 权限可访问。`policy_id` 必须属于当前租户，否则返回 `404` / `APPROVAL_POLICY_NOT_FOUND`。

请求体与 `POST /api/v1/workflows/approval-policies` 相同，包含可选 `rollout_percentage`。创建成功后，新版本 `version` 按 family 递增并成为 `is_active=true`，同 family 旧 active 版本会被停用；默认列表和模拟只使用最新 active 版本。

安全语义：

- 新版本创建只在当前租户 policy family 内生效；不能借此探测或覆盖跨租户策略。
- 响应仍只返回 selector、审批人、MFA、TTL、风险级别和版本元数据，不返回 DSL、凭据、连接 token、Webhook secret 或任何下游密钥。
- 版本可携带新的 `dsl_conditions.context_equals` / `context_in` / `context_number_gte` / `context_number_lte` / `context_number_between` / `context_number_not_between` / `context_not_equals` / `context_not_in` / `context_exists` / `context_contains` / `context_not_contains` / `context_starts_with` / `context_ends_with` / `context_matches_regex` / `context_ip_in_cidr` / `context_time_between` / `context_time_not_between` 条件，也可携带 `all` / `any` 组合表达式；响应仍不回显 DSL 条件。

### POST `/api/v1/workflows/approval-policies/{policy_id}/rollback`

用途：把当前租户内同一 approval policy family 显式回滚到指定版本。`policy_id` 可以是当前 active 版本或历史 inactive 版本。

鉴权：需要登录态；`admin` 或 `workflow:admin` 权限可访问。`policy_id` 必须属于当前租户，否则返回 `404` / `APPROVAL_POLICY_NOT_FOUND`。

响应 `200`：返回被激活的 approval policy version。回滚成功后，同租户同 family 只有该版本 `is_active=true`，默认列表和模拟只读取回滚后的 active 版本。

安全语义：

- 回滚只在当前租户 policy family 内生效；不能借此探测或覆盖跨租户策略。
- 响应仍只返回 selector、审批人、MFA、TTL、风险级别和版本元数据，不返回 DSL、凭据、连接 token、Webhook secret 或任何下游密钥。
- 回滚会恢复目标版本保存的 `dsl_conditions.context_equals` / `context_in` / `context_number_gte` / `context_number_lte` / `context_number_between` / `context_number_not_between` / `context_not_equals` / `context_not_in` / `context_exists` / `context_contains` / `context_not_contains` / `context_starts_with` / `context_ends_with` / `context_matches_regex` / `context_ip_in_cidr` / `context_time_between` / `context_time_not_between` 条件以及 `all` / `any` 组合表达式；响应仍不回显 DSL 条件。

### POST `/api/v1/workflows/approval-policies/simulate`

用途：在当前租户内使用已保存的 approval policy templates 运行一次策略模拟，返回与 `PolicyDecisionService` 一致的 `decision`、`reason_code`、`explain_trace`、`obligations` 和 `ttl_seconds`，用于后续策略 DSL、版本管理和灰度发布前的预检。

鉴权：需要登录态；`admin` 或 `workflow:admin` 权限可访问。后端只读取当前用户 `tenant_id` 下的策略模板，并把模拟请求的 subject/resource 租户锁定到当前租户，不接受前端传入 tenant 作为策略选择依据。

请求体：

```json
{
  "subject": {
    "id": "user-2",
    "type": "user",
    "tenant_id": "tenant-a"
  },
  "action": "session.connect",
  "resource": {
    "id": "asset-1",
    "type": "asset",
    "tenant_id": "tenant-a"
  },
  "context": {
    "protocol": "ssh",
    "account_id": "account-1"
  },
  "connector_trusted": true,
  "mfa_verified": false
}
```

响应 `200`：

```json
{
  "decision": "deny",
  "reason_code": "APPROVAL_REQUIRED",
  "explain_trace": [
    "subject=user:user-2",
    "action=session.connect",
    "resource=asset:asset-1",
    "approval_policy:ap_...:matched",
    "approval_required_but_missing"
  ],
  "obligations": {
    "workflow_required": true,
    "approval_policy_id": "ap_...",
    "approver_subject_ids": ["manager-1"],
    "risk_level": "high"
  },
  "ttl_seconds": 0,
  "audit_event_id": "audit_..."
}
```

安全语义：

- 模拟结果只基于当前租户策略；跨租户策略不会被读取或命中。
- 响应只返回决策解释和 obligations，不返回凭据、连接 token、Webhook secret 或任何下游密钥。
- 策略模拟使用当前代码里的全部 DSL 条件：`context_equals`、`context_in`、`context_number_gt`、`context_number_gte`、`context_number_lt`、`context_number_lte`、`context_number_between`、`context_number_not_between`、`context_not_equals`、`context_not_in`、`context_exists`、`context_contains`、`context_not_contains`、`context_starts_with`、`context_ends_with`、`context_matches_regex`、`context_ip_in_cidr`、`context_time_between`、`context_time_not_between`，以及 `all` / `any` 和 rollout 分桶。

## Phase 4 Webhook Endpoint API（#t47）

### POST `/api/v1/notification-rules/{rule_id}/deliveries`

用途：将当前租户 active 通知规则匹配的事件写入可靠投递队列，供后续 worker 重试和死信处理。

鉴权：需要登录态；`admin` 或 `notifications:write` 权限可访问。后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "event_type": "audit.event.created",
  "payload": {
    "audit_event_id": "evt-1"
  }
}
```

响应 `202`：

```json
{
  "id": 1,
  "tenant_id": "tenant-a",
  "notification_rule_id": 1,
  "webhook_endpoint_id": 1,
  "event_type": "audit.event.created",
  "status": "pending",
  "attempts": 0,
  "next_attempt_at": "2026-07-04T05:00:00Z",
  "last_error": null,
  "created_at": "2026-07-04T05:00:00Z",
  "updated_at": "2026-07-04T05:00:00Z"
}
```

安全语义：

- 只能写入当前租户 active rule 及其 active WebHook endpoint；缺失、跨租户或 disabled rule 返回 `404 NOTIFICATION_RULE_NOT_FOUND`。
- `event_type` 必须同时存在于 rule 和 endpoint 的 `event_types`，否则返回 `400 NOTIFICATION_EVENT_NOT_ALLOWED`。
- payload 入库前会脱敏 token/password/secret/credential 等敏感键或赋值片段；响应不返回 payload。
- `NotificationDeliveryWorker` 只读取 `pending` / 到期 `failed` 记录，成功后标记 `delivered`，失败后更新 `attempts`、`last_error` 与下一次重试时间，达到最大尝试次数后标记 `dead_letter`。
- `HttpWebhookNotificationSender` 使用 `POST` 向 endpoint URL 投递 `{event_type, delivery_id, payload}`，并附带 `X-JanusGate-Event-Type` 与 `X-JanusGate-Tenant-Id`。非 2xx 或网络错误会 fail-closed 抛出稳定错误，worker 随后进入重试/死信流程；错误信息不包含 payload、signing secret 或下游响应体。
- **#t75**：`ChannelNotificationSender` 按 `channel_type` 分发官方 IM 文本、HTTPS 网关 Bearer（SMS/邮件）与站内信；inbox 规则入队返回 `400 INBOX_CHANNEL_REQUIRES_SUBSCRIPTION`。
- **C-4**：渠道凭据密文（`webhook_endpoints.credential_encrypted`）无法解密时 fail-closed——不拼装投递 URL、不外呼，抛稳定码 `CHANNEL_CREDENTIAL_UNDECRYPTABLE`，worker 按既有重试/死信流程处置，`last_error` 只留该码（不含密文、明文或下游正文）。字段加密密钥环独立于 `SECRET_KEY`，密文格式 `v1:<key_id>:<base64url(nonce||ct)>`；过渡期仍可读无前缀 legacy 密文。

### GET `/api/v1/notification-deliveries/`

用途：返回当前租户可见的通知投递队列记录，按 ID 升序返回 `{items,total}`。E-5a 起另有 `GET /api/v1/notification-deliveries/report` 统计/筛选分页报表，本端点契约保持不变。

鉴权：需要登录态；`admin` 或 `notifications:read` 权限可访问。响应不返回 payload、signing secret、连接 token 或外部投递凭据。

### POST `/api/v1/notification-rules/`

用途：在当前租户内创建一条事件通知规则，将事件类型绑定到已配置的 active WebHook endpoint。

鉴权：需要登录态；`admin` 或 `notifications:write` 权限可访问。后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "name": "recording-closed-to-siem",
  "event_types": ["session.recording.closed"],
  "webhook_endpoint_id": 1
}
```

响应 `201`：

```json
{
  "id": 1,
  "tenant_id": "tenant-a",
  "name": "recording-closed-to-siem",
  "event_types": ["session.recording.closed"],
  "webhook_endpoint_id": 1,
  "webhook_endpoint_name": "security-siem",
  "status": "active",
  "created_at": "2026-07-04T04:30:00Z",
  "updated_at": "2026-07-04T04:30:00Z"
}
```

安全语义：

- 规则只能引用当前租户 active WebHook endpoint；跨租户、缺失或 disabled endpoint 返回 `404 WEBHOOK_ENDPOINT_NOT_FOUND`。
- 响应不返回 WebHook signing secret 明文、摘要、连接 token 或任何外部投递凭据。
- 当前切片只落规则管理基础，不执行外部通知投递。

### GET `/api/v1/notification-rules/`

用途：返回当前租户可见的通知规则列表。

鉴权：需要登录态；`admin` 或 `notifications:read` 权限可访问。响应按 rule ID 升序返回 `{items,total}`。

### POST `/api/v1/webhook-endpoints/`

用途：在当前租户内创建一个用于后续通知、SIEM 或工单集成的 HTTPS webhook endpoint。

鉴权：需要登录态；`admin` 或 `webhooks:write` 权限可访问。后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "name": "security-siem",
  "url": "https://siem.example.test/janusgate",
  "channel_type": "webhook",
  "event_types": ["session.recording.closed", "audit.event.created"],
  "signing_secret": "super-secret-webhook-key"
}
```

响应 `201`：

```json
{
  "id": 1,
  "tenant_id": "tenant-a",
  "name": "security-siem",
  "url": "https://siem.example.test/janusgate",
  "channel_type": "webhook",
  "event_types": ["session.recording.closed", "audit.event.created"],
  "status": "active",
  "signing_secret_configured": true,
  "credential_configured": false,
  "created_at": "2026-07-04T04:00:00Z",
  "updated_at": "2026-07-04T04:00:00Z"
}
```

安全语义：

- signing secret 只以 digest 形式持久化；响应不返回 signing secret 明文或摘要。
- IM 机器人凭据从 URL 剥离后 AES-256-GCM 落库；响应 URL 不含 token，只暴露 `credential_configured`。
- endpoint URL 必须使用 `https://`，明文 HTTP 或 userinfo 返回 `400 INVALID_WEBHOOK_URL`。
- 通用 WebHook 在保存目标和投递前检查 IP 和全部 DNS 结果。默认拒绝非公网地址，目标不合规返回 `400 CHANNEL_HOST_NOT_ALLOWED`，DNS 解析失败返回 `400 INVALID_WEBHOOK_URL`。内网开关与投递限制见[通知渠道](site/notification-channels.md)。
- IM 非官方 host 返回 `400 CHANNEL_HOST_NOT_ALLOWED`；IM/网关缺凭据返回 `400 CHANNEL_CREDENTIAL_REQUIRED`。
- 只允许创建当前租户 endpoint；跨租户读取不会返回该 endpoint。
- 站内信 `channel_type=inbox` 不外呼，公开 URL 为空。

### GET `/api/v1/webhook-endpoints/`

用途：返回当前租户可见的通知渠道列表，含 `channel_type` 与 `credential_configured`，不含凭据明文。

鉴权：需要登录态；`admin` 或 `webhooks:read` 权限可访问。响应按 endpoint ID 升序返回 `{items,total}`。

## Phase 6 LDAP 认证源 adapter（#t76）

当前提供 `LdapAuthenticator`：仅允许 `ldaps://`，使用服务账号搜索当前用户名，再用用户密码
执行二次 bind；LDAP filter 会 escape 用户输入，连接设置网络/操作超时，异常不回显 LDAP 响应或
用户密码。`POST /api/v1/auth/login` 与 `POST /api/v1/auth/login-requests` 在本地密码失败且
`LDAP_ENABLED=true` 时使用该 adapter。

首登自动开户由 `LDAP_AUTO_PROVISION` 控制（默认 `false`）：

- `false`：只绑定当前 `LDAP_TENANT_ID` 下 `auth_type=ldap` 且 active 的用户；用户名或
  **非空**邮箱任一匹配，空邮箱不参与。匹配到多行或本地无对应用户时 `401`（与口令错误一致，不 500）。
- `true`：bind 成功后，用户名先 NFKC 归一、去首尾空格、转小写，须匹配 `^[a-z0-9._@-]{1,30}$`，否则按
  `username_invalid` 拒绝；然后只按归一后的用户名（不按邮箱）找本租户 `auth_type=ldap` 的 active 用户；没有则创建
  （`auth_type=ldap`、`password_hash` 为空即无本地口令、非超管、开户不绑任何角色/用户组/资产授权）。
  同名非 LDAP 用户、已停用或他租户的同名 LDAP 用户、邮箱被本租户占用、用户名不合规时返回与口令错误相同的
  `401`「用户名或密码错误」，不修改既有用户，也不再回落 RADIUS。
- 之后照常执行 LoginACL（reject `403`「当前无法登录」/ review `LOGIN_REVIEW_REQUIRED`）和本人 MFA。
- 审计：`user.provisioned`（category `auth`，action `user.provision`，resource `user/<id>`，
  metadata `source`/`username`/`tenant_id`）；`user.provision_denied`（resource 为登录用户名，metadata
  `source`/`reason`/`tenant_id`）；开关 `false` 时 bind 成功但本地绑定被拒写 `ldap.login_denied`（category `auth`，
  action `ldap.login`，resource 为登录用户名，metadata 仅 `reason`（`ambiguous_match` / `no_local_ldap_user`）/
  `username`/`tenant_id`；bind 失败不写）。`ldap.login_denied` 只表示 LDAP 路径没有绑定到本地用户，登录随后仍可能经 RADIUS 成功，不含同邮箱歧义的情况（ambiguous 和开户冲突直接 401，不进 RADIUS），登录结果以会话或登录成功事件为准。不记录口令、DN、邮箱或目录属性原文。

LDAP 来源用户（`auth_type=ldap`）不能本地改密/重置：`POST /api/v1/auth/password/change` 返回 `400`
「LDAP 来源用户的密码由目录管理，不能在本地修改或重置」，不入密码历史；服务层 `reset_local_password`
（无对外路由）同样拒绝。与是否遗留本地 hash 无关。

用户来源字段：`GET /api/v1/auth/me` 与 `GET /api/v1/users/` 的每项均返回 `auth_type`（`local` / `ldap` 等，缺省 `local`）。

C-7 起 `GET /api/v1/auth/me` 新增 `menu_permissions`（字符串数组）：与 JWT 菜单快照同口径（B-3 版本一致用快照，不一致或缺声明实时重解析），API Key 路径同样返回；既有 `permissions` 字段不变。控制台据此过滤导航并守卫路由（映射见 `docs/site/auth-security.md`）。`RefreshTokenRequest.refresh_token` 改为可选（浏览器省略 body 走 cookie）；`TokenResponse` 仍返回 `refresh_token` 供非浏览器客户端使用。

用户目录（B-7）：`GET /api/v1/users/` 仅管理/配置权限可访问（`admin`、`acl:read`、`rbac:read`、`rbac:manage`、`workflow:admin`、`webhooks:read`、`webhooks:write`、`notifications:read`、`notifications:write`、`assets:write`），默认 `assets:read` 与空权限返回 404 `USERS_NOT_FOUND`。只列本租户活跃用户，不含密码哈希；`limit` 默认 50（1..200）、`offset` 默认 0（≥0），响应 `items`/`total`/`limit`/`offset`，按 `username asc, id asc` 稳定排序。`POST /api/v1/assets/test-connection?asset_id=` 只在调用者租户作用域内解析资产，跨租户/不存在/停用统一 404「资产不存在」且不发起探测；显式 `address` + allowlist 与 SSRF 语义不变。`secret_records` 带 `tenant_id`（迁移 `b7v1a2b3c4d5`），secret 创建/读取/解包/轮换/撤销强制同租户，跨租户按 `SECRET_NOT_FOUND` 处理。

仓库里没有真实 LDAP 目录的现场联调记录，测试使用假 LDAP 连接（`connection_factory` 注入）。

OAuth2 登录已经接入：租户级 `OAuth2Provider` 持久化配置，`GET/PUT /api/v1/auth/oauth2/settings`，以及 `start`、`callback`、`exchange`。授权码必须带 PKCE S256。authorization、token、userinfo 必须是 HTTPS。client secret 只进入 token 请求体，响应不回显。userinfo 只用 email 匹配已有用户。真实 IdP 的现场联调记录不在仓库里。

字段加密 fail-closed（C-4）：TOTP 种子、OIDC/OAuth2 Client Secret、RADIUS 共享密钥与通知渠道凭据的密文由独立密钥环（`FIELD_ENCRYPTION_KEYS`，不复用 `SECRET_KEY`）加密，格式 `v1:<key_id>:<base64url(nonce||ct)>`；过渡期仍可读无前缀 legacy 密文（`FIELD_ENCRYPTION_LEGACY_ENABLED`，默认 true）。解密失败不再把密文当明文返回，而是按各调用点既有失败口径拒绝：TOTP 报「TOTP 验证码错误」，RADIUS 回落 401「用户名或密码错误」且不发包，OIDC/OAuth2 `start`/`callback` 失败重定向（服务端稳定码 `OIDC_CLIENT_SECRET_UNDECRYPTABLE` / `OAUTH2_CLIENT_SECRET_UNDECRYPTABLE`），邮件/短信 MFA 报 `EMAIL_MFA_CHANNEL_UNAVAILABLE` / `SMS_MFA_CHANNEL_UNAVAILABLE`。HTTP 状态码与响应结构不变，OpenAPI 无新增字段；密文、明文与密钥材料不进响应、审计或日志。存量重加密入口 `python -m app.cli rotate-field-encryption [--dry-run] [--batch-size N]`，输出只含表名/列名、计数与稳定码。

## Phase 6 通知渠道扩展 API（#t75）

### POST `/api/v1/notification-subscriptions/`

用途：在当前租户创建系统消息订阅，将事件类型绑定到 active 通知渠道。inbox 渠道必须指定 `recipient_user_id`。

鉴权：需要登录态；`admin` 或 `notifications:write` 权限可访问。后端使用当前用户 `tenant_id` 写入。

请求体：

```json
{
  "name": "ops-inbox",
  "event_types": ["audit.event.created"],
  "webhook_endpoint_id": 1,
  "recipient_user_id": "1"
}
```

响应 `201` 返回订阅元数据，含 `channel_type` 与 `webhook_endpoint_name`，不回显凭据。inbox 缺接收人返回 `400 INBOX_RECIPIENT_REQUIRED`。

### GET `/api/v1/notification-subscriptions/`

用途：返回当前租户系统消息订阅列表。

鉴权：需要登录态；`admin` 或 `notifications:read` 权限可访问。

### POST `/api/v1/notification-events/`

用途：按当前租户 active 通知规则与系统消息订阅扇出事件，写入投递队列。payload 入库前脱敏；响应不回显 payload。

鉴权：需要登录态；`admin` 或 `notifications:write` 权限可访问。

请求体：

```json
{
  "event_type": "audit.event.created",
  "payload": {
    "audit_event_id": "evt-1"
  },
  "recipient_user_id": "1"
}
```

响应 `202`：

```json
{
  "event_type": "audit.event.created",
  "created": 1,
  "delivery_ids": [1]
}
```

安全语义：

- 规则扇出跳过 inbox 渠道；inbox 只走订阅且缺接收人时 fail-closed，错误码 `INBOX_RECIPIENT_REQUIRED`，不部分写入。
- 通知规则若绑定 inbox，创建时即返回 `400 INBOX_CHANNEL_REQUIRES_SUBSCRIPTION`。
- 跨租户订阅与投递记录不可见。

### GET `/api/v1/in-app-messages/`

用途：返回当前用户在当前租户的站内信 `{items,total}`。

鉴权：需要登录态；不要求 `notifications:*`。只返回 `recipient_user_id` 等于当前用户的记录，不返回其他用户或跨租户消息。

## E-5a 通知消息模板与投递报表 API

### POST `/api/v1/notification-templates/`

用途：在当前租户创建通知消息模板。名称租户内唯一；内容只允许白名单变量占位。

鉴权：需要登录态；`notifications:write`（legacy `admin` 在认证边界展开为显式集合）。后端使用当前用户 `tenant_id` 写入。

请求体：

```json
{
  "name": "ops-template",
  "description": "运维通知",
  "event_types": ["audit.event.created"],
  "channel_types": ["*"],
  "title_template": "[{{ event_type }}] {{ resource_name }}",
  "body_template": "事件 {{ event_type }}，资源 {{ resource_name }}（{{ resource_id }}）。",
  "status": "active"
}
```

校验与错误码：`event_types`/`channel_types` 非空列表（元素 ≤120/≤32），`title_template` ≤240、`body_template` ≤4000，越界/空值 422；渠道非 `*` 且非合法 `channel_type` 400 `NOTIFICATION_TEMPLATE_INVALID_CHANNEL_TYPE`；非白名单占位/表达式/模板引擎定界符/未闭合花括号 400 `NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER`；重名 409 `NOTIFICATION_TEMPLATE_NAME_CONFLICT`。白名单变量：`event_type`、`tenant_id`、`resource_name`、`resource_id`、`actor_username`；缺失变量渲染为空串，禁止密钥/凭据类字段，不执行任何表达式或代码。

### GET `/api/v1/notification-templates/` 与 GET `/api/v1/notification-templates/{template_id}`

用途：当前租户模板列表（按 id 升序 `{items,total}`）与详情。鉴权 `notifications:read`；跨租户/不存在统一 404 `NOTIFICATION_TEMPLATE_NOT_FOUND`。

### PATCH `/api/v1/notification-templates/{template_id}`

用途：部分更新（含 `status` 启停）。未提供字段保持原值；校验口径与创建一致。鉴权 `notifications:write`；跨租户 404。

### DELETE `/api/v1/notification-templates/{template_id}`

用途：删除模板，`204`。已入队投递不受影响（渲染结果已随 payload 落库）。鉴权 `notifications:write`；跨租户 404。

### POST `/api/v1/notification-templates/preview`

用途：不落库渲染预览。请求体 `{title_template, body_template, event_type, payload}`；payload 先脱敏再替换，输出截断到标题 240/正文 4000。鉴权 `notifications:read`；非法占位 400 `NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER`。

模板与投递路径：事件扇出与规则直接入队按目标渠道匹配 active 模板（事件类型与渠道都命中，`*` 通配，多个命中取 id 最小），渲染结果以 `notification_template` 保留键随已脱敏 payload 落库；IM 文本用渲染正文、站内信标题用渲染标题、WebHook/网关 payload 携带渲染结果。未命中或渲染失败保持既有 payload/渠道行为零回归。

### GET `/api/v1/notification-deliveries/report`

用途：当前租户投递统计与筛选分页报表。鉴权 `notifications:read`。

查询参数：`status`（pending/delivered/failed/dead_letter）、`channel_type`、`event_type`（≤120）、`rule_id`（≥1）、`created_from`/`created_to`（ISO 时间）、`limit`（默认 50，1..200）、`offset`（≥0）。非法枚举/越界 422；时间窗口颠倒 400 `NOTIFICATION_REPORT_INVALID_TIME_WINDOW`。

响应：`total`/`limit`/`offset`、`status_counts`（四态计数，不受 `status` 筛选影响）、`failed_count`/`dead_letter_count`、`attempts_distribution`（`0`/`1`/`2`/`3+`）、`recent_failures`（最近 5 条失败/死信，仅 id/事件/状态/尝试次数/稳定错误码/更新时间，不含 payload、凭据或收件人）、`items`（按 id 降序分页，字段与旧列表一致）。聚合走 SQL `GROUP BY`，`(tenant_id, created_at)` 复合索引支撑时间窗口（迁移 `e5a1a2b3c4d5`）。

兼容：`GET /api/v1/notification-deliveries/` 旧契约不变（按 id 升序返回租户全部 `{items,total}`）。

## E-5b 自定义 SQL 报表 API

租户级自定义只读 SQL 报表定义/运行。权限沿用 `audit:read`（列表/运行）与 `audit:write`（创建/修改/删除），受限角色不扩权；`scoped_select` 租户隔离，跨租户/不存在统一 404 `REPORT_NOT_FOUND`。内置模板与保存模板契约零回归。

### POST `/api/v1/governance/reports/sql`

用途：创建自定义只读 SQL 报表。鉴权 `audit:write`。请求体 `{name(1..100), description(≤300), sql(1..4000)}`。名称租户内唯一，重名 409 `SQL_REPORT_NAME_CONFLICT`；空名 400。创建期即经保守守卫校验，非法 SQL 400 `SQL_REPORT_INVALID`/`SQL_REPORT_FORBIDDEN`。响应 `ReportResponse`（`template_key=custom-sql`，附 `sql_text`/`created_by`/`created_at`，`builtin=false`）。

### PATCH `/api/v1/governance/reports/{report_id}`

用途：部分更新自定义 SQL 报表（`name`/`description`/`sql`）。鉴权 `audit:write`；改 SQL 复校验，口径与创建一致；重名 409。非 SQL 报表（内置模板保存行）400 `REPORT_NOT_SQL`；跨租户/不存在 404。

### DELETE `/api/v1/governance/reports/{report_id}`

用途：删除自定义 SQL 报表，`204`。鉴权 `audit:write`；非 SQL 报表 400 `REPORT_NOT_SQL`；跨租户/不存在 404。

### GET `/api/v1/governance/reports` 与 POST `/api/v1/governance/reports/run`

列表含内置模板（`builtin=true`）、保存模板与自定义 SQL 报表（`template_key=custom-sql`，附 `sql_text`）。运行以 `report_id` 定位；SQL 报表运行期复校验 stored SQL（防绕过写入），结果 `result={columns, rows, row_count, truncated}`，`template_key=custom-sql`。`template_key=custom-sql` 不能直接运行（400 `REPORT_TEMPLATE_UNKNOWN`）；旧内置模板运行行为不变。鉴权 `audit:read`/`audit:write`。

### 保守只读 SQL 子集（v1）

仅允许单条只读 `SELECT [DISTINCT] 列 FROM 单表 [别名] [WHERE ...] [GROUP BY ...] [HAVING ...] [ORDER BY ...] [LIMIT n [OFFSET m]]`。**拒绝裸 `*` 与 `别名.*`/`表.*`**（绕过列白名单返回敏感列），仅 `COUNT(*)` 允许；输出列别名不得与敏感列同名。禁止 WITH/CTE、JOIN、子查询、UNION/INTERSECT/EXCEPT、多语句/分号、注释、引号标识符、`SELECT INTO`、`FOR UPDATE/SHARE`、DML/DDL/COPY/CALL/DO/EXPLAIN、事务与会话 SET。函数仅白名单聚合 `COUNT/SUM/MIN/MAX/AVG`（`COUNT(*)` 允许），其余函数拒绝。字符串字面量内冒号经转义，不被当作绑定参数（唯一绑定参数 `:tenant_id`）。

白名单租户业务表与列（全部带 `tenant_id`）：`assets`/`accounts`/`sessions`/`audit_events`，逐表显式列白名单见 [平台治理](site/platform-governance.md)「自定义 SQL 报表（E-5b）」。禁止敏感列（凭据/密钥/口令哈希/TOTP/恢复码/payload/metadata 等）与 `pg_*`/`information_schema`/`sqlite_master` 系统目录及未列出表/列/标识符。

租户强制：WHERE 必须为顶层 AND 合取且含显式 `tenant_id = :tenant_id`（列左参数右，别名等价允许）；拒绝 OR 绕过/字面量覆盖/跨列比较/子查询，对 `tenant_id` 的非守卫谓词一律拒绝。参数经 DB API 绑定，禁止拼接租户值；解析后从 AST 重渲染规范化 SQL 再执行。

执行安全：SQL ≤4000 字符、列 ≤30、行 ≤1000（超出截断 `truncated=true`，`LIMIT` 须 1..1000）；PG 只读事务 `SET LOCAL transaction_read_only = on` + `statement_timeout = 5000`。错误稳定码：`SQL_REPORT_INVALID`（400）、`SQL_REPORT_FORBIDDEN`（400）、`SQL_REPORT_TIMEOUT`（504）、`SQL_REPORT_FAILED`（400），不回显 SQL 原文/DB 细节/业务数据。

迁移 `e5b1a2b3c4d5`（接在 `e5a1a2b3c4d5` 后）为 `report_definitions` 增可空 `sql_text` 列，不新增表/权限。v1 不支持多表 JOIN/复杂 CTE/UNION/子查询；无 DB 级 RLS；真实 PG 大表性能现场未验收。

## E-5c 资源标签多资源类型 API

在既有资产标签契约兼容基础上，把标签绑定扩展到租户内 `asset`/`account`/`session` 三类资源。权限沿用 `assets:read`（列表）与 `assets:write`（创建/修改/删除/绑定），不新增权限名、不改 `SYSTEM_ADMIN_PERMISSIONS`/受限角色；绑定不改变对资源本身的操作权限。全部经 `scoped_select` 校验当前租户与调用者作用域可见。

### 支持资源类型矩阵

| `resource_type` | 资源 | ID 类型 | 作用域 | 不存在/越界稳定码 |
|----|----|----|----|----|
| `asset` | 资产 | 整型 | 当前租户 | `404 ASSET_NOT_FOUND` |
| `account` | 账号 | 整型 | 当前租户 + 组织/团队/项目 | `404 ACCOUNT_NOT_FOUND` |
| `session` | 会话 | 字符串 | 当前租户 | `404 SESSION_NOT_FOUND` |

`resource_type` 固定白名单，未知类型 `400 LABEL_RESOURCE_TYPE_UNSUPPORTED`；非法 ID（asset/account 非数字、session 空/纯空白）`400 LABEL_RESOURCE_ID_INVALID`。跨租户、越界作用域与不存在统一同码 404，不泄露存在性。

### PUT `/api/v1/governance/labels/{label_id}/bindings/{resource_type}`

用途：按资源类型整体替换该标签在该类型上的绑定集合（幂等、去重、稳定排序）。鉴权 `assets:write`。请求体 `{resource_ids: [str]}`；空集合清空该类型绑定，不影响其它类型。asset/account 的 ID 规范化为十进制整数字符串，session 保留字符串（去首尾空白）。每个资源须当前租户且作用域可见，混合合法与越界 ID 整体 404 不落库部分绑定。响应 `LabelResponse`。标签跨租户/不存在 404 `LABEL_NOT_FOUND`。

### PUT `/api/v1/governance/labels/{label_id}/assets`（旧接口，契约不变）

请求体 `{asset_ids: [int]}`，仅替换资产绑定；跨租户资产 `404 ASSET_NOT_FOUND`。行为与含义保持不变，响应同样回填统一 `bindings`。

### LabelResponse 与列表

`LabelResponse` 保留 `id/name/color/asset_ids`（`asset_ids` 含义不变，仅资产整型 ID 升序），新增 `bindings: [{resource_type, resource_id}]` 统一列表，按 `(resource_type, resource_id)` 稳定排序，覆盖全部已绑定类型。`GET/POST /labels/`、`PATCH/DELETE /labels/{label_id}` 与两个绑定接口均返回该结构。删除标签级联清理全部类型绑定。

不新增迁移（`resource_label_bindings` 已支持任意 `resource_type`/`resource_id`），唯一 head 与版本数不变、不新增表/权限/运行时依赖。未做项：不是全资源类型（仅 asset/account/session）；不做标签批量导入导出；绑定不写审计事件。

## E-5d 组织切换 API

当前租户内组织切换，轻量归属模型（不新增成员表），不改既有资产授权与租户隔离语义。可访问集合 = 用户归属组织 ∪ 组织范围角色绑定（本人或启用用户组，角色存在于当前租户）对应的 active 组织；superuser 或内置 `system_admin` 系统范围有效绑定（含启用用户组）→ 当前租户全部 active 组织。跨租户永不可见，禁用/不存在组织不出现。有效激活组织解析顺序：`users.active_organization_id`（仍可访问且 active）→ 用户归属组织（可访问）→ null。组织范围绑定与对象权限仅匹配激活组织时生效；含组织/团队/项目列的数据模型按激活组织过滤；`scope:tenant-wide`（superuser/system_admin）租户级数据可见性不因切换收窄。

### GET `/api/v1/tenancy/organizations/accessible`

用途：当前用户可访问组织集合与有效激活组织。鉴权：任意已认证用户（JWT 或 API Key），不新增权限。读库 `get_read_db`。仅当前租户 `status=active` 且可访问组织，按 `(name, id)` 稳定排序。

响应 `200`：

```json
{
  "items": [
    { "id": "org-beta", "tenant_id": "default", "name": "Beta 组织", "status": "active" },
    { "id": "org-home", "tenant_id": "default", "name": "Home 组织", "status": "active" }
  ],
  "active_organization_id": "org-home",
  "total": 2
}
```

无可访问组织时 `items=[]`、`active_organization_id=null`、`total=0`。

### POST `/api/v1/tenancy/active-organization`

用途：切换当前激活组织。鉴权：仅 JWT 登录会话（`current_login_user`）；API Key 返回 `403`。写库 `get_db`。请求体 `{ "organization_id": "org-beta" }`（`organization_id` 1–64 字符）。

目标不存在/跨租户/不可访问/非 active 统一 `404`，`detail="ORGANIZATION_NOT_FOUND"`，不泄漏存在性（不用 403 区分跨租户）。成功且上下文实际变化时同一事务写 `users.active_organization_id` + 原子递增 `users.permissions_version`（复用 `bump_permissions_version`）后提交，并写审计事件 `tenancy.organization.switched`（资源类型 `organization`、资源 ID 为目标组织，metadata 仅 `from_organization_id`/`to_organization_id`，无权限/凭据等敏感内容）。同当前激活组织重复切换幂等 `200`，不重复递增/审计。

响应 `200`（`permissions`/`menu_permissions` 按新激活组织解析）：

```json
{
  "active_organization_id": "org-beta",
  "organization": { "id": "org-beta", "tenant_id": "default", "name": "Beta 组织", "status": "active" },
  "permissions": ["accounts:read", "assets:read"],
  "menu_permissions": ["accounts", "assets"]
}
```

### GET `/api/v1/auth/me` 扩展字段

`UserMeResponse` 新增 `active_organization_id: string | null`（当前有效激活组织）与 `organizations: [{id, name, status}]`（可访问组织列表，与 accessible 响应组织字段一致，稳定排序）。`permissions`/`menu_permissions` 按激活组织解析，不复用旧组织快照。

### JWT / refresh / API Key 语义

不信任 JWT 中的组织声明，每次认证从 DB 读取有效激活组织。切换递增 `perm_ver`，旧 JWT 下一次请求实时重解析新组织权限（不 401、不沿用旧快照）；refresh 重签新上下文。存在激活组织时认证边界总是按当前组织上下文重解析；JWT 另携带签发时组织快照标记 `org_ctx`（仅作一致性比较，非授权依据），缺声明（升级前旧令牌）或与 DB 有效激活组织不一致（含组织停用/绑定撤销回退 null）即强制重解析。伪造/携带 JWT 组织声明不被采纳，权限与数据仍按 DB。API Key 每次请求实时按当前激活组织解析，但不能调用切换接口（`current_login_user` 拒绝，403）。

迁移 `e5d1a2b3c4d5`（接在 `e5b1a2b3c4d5` 后，E-5d 当时为唯一 head、50 versions）为 `users` 增加可空 `active_organization_id`（`String(64)`），不新增表，存量无需回填。未做项：轻量模型不做任意组织成员邀请/退出/成员管理；不支持跨租户组织切换；无任何可访问组织的既有用户保持现状租户级行为不收紧；仅含组织/团队/项目列的数据模型按激活组织过滤（Asset 等无组织列模型保持租户级）。

## Phase 4 Session Recording API（#t46）

### POST `/api/v1/sessions/{session_id}/recordings`

用途：为当前租户下的一条会话创建录制元数据记录。

鉴权：需要登录态；`admin` 或 `session-recordings:write` 权限可访问。后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "asset_id": "asset-1",
  "account_id": "account-1",
  "protocol": "ssh",
  "storage_uri": "s3://janusgate-recordings/tenant-a/session-a.cast"
}
```

响应 `201`：

```json
{
  "id": 1,
  "tenant_id": "tenant-a",
  "session_id": "session-a",
  "subject_id": "user-1",
  "asset_id": "asset-1",
  "account_id": "account-1",
  "protocol": "ssh",
  "status": "recording",
  "storage_uri": "s3://janusgate-recordings/tenant-a/session-a.cast",
  "started_at": "2026-07-04T01:00:00Z",
  "ended_at": null
}
```

### POST `/api/v1/session-recordings/{recording_id}/commands`

用途：向当前租户可见的录制追加一条命令审计事件。

鉴权：需要登录态；`admin` 或 `session-recordings:write` 权限可访问。

请求体：

```json
{
  "sequence": 1,
  "command": "sudo systemctl restart nginx",
  "exit_code": 0,
  "output_excerpt": "token=raw-secret"
}
```

安全语义：

- 只允许追加当前租户可见录制；跨租户或不存在录制返回 `404 SESSION_RECORDING_NOT_FOUND`。
- `output_excerpt` 返回前会脱敏 `token=`、`password=`、`secret=`、`credential=` 赋值片段。
- 当前接口只保存命令事件和摘要；图形录像对象存储、实时流和回放 manifest 由 #t70 独立契约提供。

### POST `/api/v1/connectors/{connector_id}/session-recordings/{recording_id}/commands`

用途：连接器/边缘网关向当前租户可见的录制实时上报命令审计事件。

鉴权：需要登录态；`admin` 或 `connectors:write` 权限可访问。后端会同时校验 connector 和 recording 均属于当前用户租户。

请求体沿用 `SessionCommandEventCreate`：

```json
{
  "sequence": 2,
  "command": "whoami",
  "exit_code": 0,
  "output_excerpt": "password=raw-secret"
}
```

安全语义：

- connector 不存在或跨租户时返回 `404 CONNECTOR_NOT_FOUND`。
- connector 为 `inactive` / `revoked` 时返回 `403 CONNECTOR_NOT_ACTIVE`。
- recording 不存在、跨租户或已关闭时返回 `404 SESSION_RECORDING_NOT_FOUND`。
- 响应沿用命令事件脱敏规则，不返回 connector 私钥、连接 token、凭据或对象存储签名 URL。

### GET `/api/v1/session-recordings/{recording_id}/commands`

用途：返回当前租户可见录制的命令时间线，作为后续回放 UI 的只读数据源。

鉴权：需要登录态；`admin` 或 `session-recordings:read` 权限可访问。响应按 `sequence` 升序返回 `{items,total}`。

安全语义：

- 只允许读取当前租户可见录制；跨租户或不存在录制返回 `404 SESSION_RECORDING_NOT_FOUND`。
- 响应沿用命令事件脱敏后的 `output_excerpt`，不返回凭据、连接 token 或对象存储签名 URL。
- 前端 `/sessions` 使用该接口按 Recording ID 加载只读回放命令时间线；当前不要求后端提供按 session 自动发现 recording 的额外契约。

### POST `/api/v1/session-recordings/{recording_id}/close`

用途：关闭当前租户可见且仍处于 `recording` 状态的录制，写入 `ended_at` 并返回录制元数据。

鉴权：需要登录态；`admin` 或 `session-recordings:write` 权限可访问。

安全语义：

- 只允许关闭当前租户可见录制；跨租户、不存在或已关闭录制统一返回 `404 SESSION_RECORDING_NOT_FOUND`。
- 响应不包含命令输出、凭据、连接 token 或对象存储签名 URL。

### GET `/api/v1/session-recordings/commands?query=nginx`

用途：按关键词检索当前租户内的命令事件。

鉴权：需要登录态；`admin` 或 `session-recordings:read` 权限可访问。响应按命令发生时间倒序返回 `{items,total}`。

搜索语义：

- PostgreSQL 环境使用 `to_tsvector('simple', command || ' ' || output_excerpt) @@ plainto_tsquery('simple', query)`，并通过 `ix_session_command_events_search_vector` GIN 索引优化命令与输出摘要全文检索。
- 非 PostgreSQL 测试环境保留 `ILIKE` fallback，便于 SQLite 单元测试覆盖相同租户隔离与脱敏响应契约。
- 排序使用 `occurred_at DESC, id DESC`，并声明 `ix_session_command_events_tenant_occurred_id` 支撑同租户倒序读取。

命令检索后端可通过 `COMMAND_SEARCH_BACKEND=database|elasticsearch` 选择。默认 `database`
沿用上述 PostgreSQL/SQLite 路径；`elasticsearch` 使用 HTTPS + Bearer 调用兼容
Elasticsearch/OpenSearch 的 `_search` 接口，查询体强制加入当前租户 `tenant_id` filter，响应结构
或下游状态异常统一返回 `503 COMMAND_SEARCH_BACKEND_*`，不回显下游响应体。索引名称、HTTPS endpoint
和 Bearer token 通过配置注入，token 不进入 URL、审计或查询参数。

## Phase 4 Tenancy API（#t42）

### PolicyRule 组织/团队/项目绑定

策略决策请求的 `resource` 可携带 `organization_id`、`team_id`、`project_id`。`PolicyRule` 可通过 `organization_ids`、`team_ids`、`project_ids` 将规则绑定到对应资源维度；列表为空表示不限制该维度，列表包含 `*` 表示该维度通配。

安全语义：

- 规则声明了某一维度绑定时，资源必须携带对应 ID 且 ID 必须命中绑定列表。
- 资源维度缺失或不匹配时，该规则不匹配，最终按 deny-by-default 返回 `NO_MATCHING_POLICY`。
- 租户仍由 `tenant_id` 独立约束；组织/团队/项目维度不能放宽跨租户访问。

### GET `/api/v1/tenancy/organizations`

用途：返回当前登录用户可见的 Organization 列表。

鉴权：需要登录态；`admin` 或 `tenancy:read` 权限可访问。后端使用当前用户 `tenant_id` 和 `app.tenancy.scope.scoped_select()` 过滤，不接受前端传入 tenant。

响应 `200`：

```json
{
  "items": [
    {
      "id": "org-a",
      "tenant_id": "tenant-a",
      "name": "Tenant A Ops",
      "status": "active"
    }
  ],
  "total": 1
}
```

安全语义：

- 跨租户 Organization 不出现在响应中。
- 非 admin 用户若绑定了 `organization_id`，只返回该用户可见组织。
- 未授权用户返回 `403` 的统一错误响应。

### POST `/api/v1/tenancy/organizations`

用途：在当前用户租户内创建 Organization。

鉴权：需要登录态和 `admin` 权限；后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "id": "org-a",
  "name": "Tenant A Ops",
  "status": "active"
}
```

响应 `201`：

```json
{
  "id": "org-a",
  "tenant_id": "tenant-a",
  "name": "Tenant A Ops",
  "status": "active"
}
```

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `ORGANIZATION_ALREADY_EXISTS` | 当前租户内组织 ID 已存在 |
| 403 | `TENANT_SCOPE_VIOLATION` | 组织 ID 已被其他租户占用 |
| 403 | `缺少权限: admin` | 当前用户不能创建组织 |

### GET `/api/v1/tenancy/teams`

用途：返回当前登录用户可见的 Team 列表。

鉴权：需要登录态；`admin` 或 `tenancy:read` 权限可访问。后端使用当前用户 `tenant_id` 和 `app.tenancy.scope.scoped_select()` 过滤，不接受前端传入 tenant。

响应 `200`：

```json
{
  "items": [
    {
      "id": "team-a",
      "tenant_id": "tenant-a",
      "organization_id": "org-a",
      "name": "Ops"
    }
  ],
  "total": 1
}
```

安全语义：

- 跨租户 Team 不出现在响应中。
- 非 admin 用户若绑定了 `team_id`，只返回该用户可见团队。
- 未授权用户返回 `403` 的统一错误响应。

### POST `/api/v1/tenancy/teams`

用途：在当前用户租户内、指定 Organization 下创建 Team。

鉴权：需要登录态和 `admin` 权限；后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "id": "team-a",
  "organization_id": "org-a",
  "name": "Ops"
}
```

响应 `201`：

```json
{
  "id": "team-a",
  "tenant_id": "tenant-a",
  "organization_id": "org-a",
  "name": "Ops"
}
```

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `TEAM_ALREADY_EXISTS` | 当前租户内 Team ID 已存在 |
| 403 | `TENANT_SCOPE_VIOLATION` | Organization 或 Team ID 已被其他租户占用 |
| 403 | `缺少权限: admin` | 当前用户不能创建团队 |
| 404 | `ORGANIZATION_NOT_FOUND` | 指定组织不存在 |

### GET `/api/v1/tenancy/projects`

用途：返回当前登录用户可见的 Project 列表。

鉴权：需要登录态；`admin` 或 `tenancy:read` 权限可访问。后端使用当前用户 `tenant_id` 和 `app.tenancy.scope.scoped_select()` 过滤，不接受前端传入 tenant。

响应 `200`：

```json
{
  "items": [
    {
      "id": "project-a",
      "tenant_id": "tenant-a",
      "organization_id": "org-a",
      "team_id": "team-a",
      "name": "Production",
      "status": "active"
    }
  ],
  "total": 1
}
```

安全语义：

- 跨租户 Project 不出现在响应中。
- 非 admin 用户若绑定了 `project_id`，只返回该用户可见项目；若未绑定项目但绑定了 `team_id` 或 `organization_id`，按对应维度继续收敛。
- 未授权用户返回 `403` 的统一错误响应。

### POST `/api/v1/tenancy/projects`

用途：在当前用户租户内、指定 Organization 与可选 Team 下创建 Project。

鉴权：需要登录态和 `admin` 权限；后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "id": "project-a",
  "organization_id": "org-a",
  "team_id": "team-a",
  "name": "Production",
  "status": "active"
}
```

响应 `201`：

```json
{
  "id": "project-a",
  "tenant_id": "tenant-a",
  "organization_id": "org-a",
  "team_id": "team-a",
  "name": "Production",
  "status": "active"
}
```

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `PROJECT_ALREADY_EXISTS` | 当前租户内 Project ID 已存在 |
| 403 | `TENANT_SCOPE_VIOLATION` | Organization、Team 或 Project ID 被其他租户占用，或 Team 不属于指定 Organization |
| 403 | `缺少权限: admin` | 当前用户不能创建项目 |
| 404 | `ORGANIZATION_NOT_FOUND` | 指定组织不存在 |
| 404 | `TEAM_NOT_FOUND` | 指定团队不存在 |

## Phase 4 Account Custody API（#t43）

### GET `/api/v1/accounts/`

用途：返回当前登录用户可见的资产账号托管记录。

鉴权：需要登录态；`admin` 或 `accounts:read` 权限可访问。后端使用当前用户 `tenant_id` 与 `app.tenancy.scope.scoped_select()` 过滤；非 admin 用户若绑定了 `project_id`、`team_id` 或 `organization_id`，按最细维度收敛。

响应 `200`：

```json
{
  "items": [
    {
      "id": 1,
      "tenant_id": "tenant-a",
      "asset_id": 1,
      "username": "deploy",
      "protocol": "ssh",
      "secret_id": "sec_tenant_a_deploy",
      "organization_id": "org-a",
      "team_id": "team-a",
      "project_id": "project-a",
      "status": "active",
      "rotation_policy": "manual"
    }
  ],
  "total": 1
}
```

安全语义：

- 跨租户 Account 不出现在响应中。
- 响应只返回 Vault `secret_id` 引用，不返回密码、私钥或 token 明文。
- 未授权用户返回 `403` 的统一错误响应。

### GET `/api/v1/accounts/vault-capabilities`

与账号列表共用 `accounts:read` 权限。响应包含 `vault_provider`（`local` 或 `http`）及布尔值 `supports_inline_secret`，不包含密钥、地址或令牌。

### POST `/api/v1/accounts/`

用途：在当前用户租户内创建资产账号托管记录。

鉴权：需要登录态；`admin` 或 `accounts:write` 权限可访问。后端使用当前用户 `tenant_id` 写入，不接受前端传入 tenant。

请求体：

```json
{
  "asset_id": 1,
  "username": "deploy",
  "protocol": "ssh",
  "secret_id": "sec_tenant_a_deploy",
  "organization_id": "org-a",
  "team_id": "team-a",
  "project_id": "project-a",
  "status": "active",
  "rotation_policy": "manual"
}
```

响应 `201`：同 `GET /api/v1/accounts/` 的单条 item。

创建和 `PATCH /api/v1/accounts/{account_id}` 均支持 `credential_source`。`vault_ref` 只接受 `secret_id`。`inline` 接受 `credential_secret`，按 `credential_type` 作为密码（默认）或 SSH 私钥处理，也兼容原有 `password`、`private_key`。不同凭据字段互斥，只有私钥可以附带 `passphrase`。更新省略凭据时保留原引用。非法组合返回 422，Vault 写入失败返回 503。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 403 | `TENANT_SCOPE_VIOLATION` | Organization、Team 或 Project 不属于当前租户或层级不匹配 |
| 403 | `缺少权限: accounts:write` | 当前用户不能创建账号 |
| 404 | `ASSET_NOT_FOUND` | 指定资产不存在 |
| 404 | `ORGANIZATION_NOT_FOUND` | 指定组织不存在 |
| 404 | `TEAM_NOT_FOUND` | 指定团队不存在 |
| 404 | `PROJECT_NOT_FOUND` | 指定项目不存在 |

### GET `/api/v1/accounts/{account_id}/rotations`

用途：返回当前登录用户可见账号的凭据轮换调度记录。

鉴权：需要登录态；`admin` 或 `accounts:read` 权限可访问。后端先按 `Account` 的租户/项目可见范围确认账号存在，再返回该账号下的 rotation 记录。

响应 `200`：

```json
{
  "items": [
    {
      "id": 1,
      "tenant_id": "tenant-a",
      "account_id": 1,
      "status": "scheduled",
      "reason": "quarterly rotation",
      "requested_by": "user-1",
      "scheduled_at": "2026-07-04T10:00:00Z"
    }
  ],
  "total": 1
}
```

安全语义：

- 不返回 `secret_id`、密码、私钥或 token 明文。
- 不可见或跨租户账号统一返回 `404 ACCOUNT_NOT_FOUND`，避免泄露账号存在性。

### POST `/api/v1/accounts/{account_id}/rotations`

用途：为当前登录用户可见账号创建凭据轮换调度记录。

鉴权：需要登录态；`admin` 或 `accounts:rotate` 权限可访问。后端 `CredentialRotationWorker` 会处理到期且状态为 `scheduled` 的记录；worker 成功后将对应 `Account.secret_id` 更新为轮换器返回的新 secret 引用，并把 rotation 标记为 `completed`，同时在内部记录 `previous_secret_id` 与 `new_secret_id` 以支持 completed rotation 回滚；轮换器失败时标记为 `failed`、记录错误码且不改账号 secret。轮换响应仍不返回 secret 引用、密码、私钥或 token 明文。

请求体：

```json
{
  "reason": "quarterly rotation",
  "scheduled_at": "2026-07-04T10:00:00Z"
}
```

响应 `201`：同 `GET /api/v1/accounts/{account_id}/rotations` 的单条 item。

### POST `/api/v1/accounts/{account_id}/verify-gateway`

用途：为当前可见 SSH 账号入队 `account.verify_gateway`。资产必须已经是同租户网域网关，否则 `400`，`detail` 为「该账号不是网关账号」。

请求体为空。响应 `202`：`job_id`、`job_type=account.verify_gateway`、`status=queued`、`account_id`、`gateway_verify_status`。载荷只有 `account_id`。

### POST `/api/v1/accounts/{account_id}/backups`

用途：为当前可见且 `active` 的账号入队 `account.backup`。Worker 把 Vault 明文封存为 AES-256-GCM 密文。

响应 `202`：`job_id`、`job_type=account.backup`、`status=queued`、`account_id`。不返回密文或明文。

### GET `/api/v1/accounts/{account_id}/backups`

用途：列出该账号已封存备份的元数据。

响应 `200` 的 item 只有 `id`、`account_id`、`message_id`、`secret_id`、`created_at`。不返回 `nonce` 或 `ciphertext`。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 403 | `缺少权限: accounts:rotate` | 当前用户不能调度凭据轮换 |
| 404 | `ACCOUNT_NOT_FOUND` | 指定账号不存在或当前用户不可见 |

## Phase 4 SSH CA / Temporary Certificate Service（#t44）

当前 #t44 已落地后端模型、CA 管理 API、CA 禁用 API、连接器信任 bundle API、服务契约、临时证书签发/撤销 REST API、接入 API 路由的 Vault-backed OpenSSH signer，以及前端 `/ssh-ca` SSH CA / 临时证书入口。前端入口必须沿用本节安全语义。

核心模型：

- `SshCertificateAuthority`：按租户保存 CA 名称、公钥、`private_key_secret_id`、状态与默认有效期。私钥明文不得进入数据库或响应，只能通过 Vault secret 引用交给签名器。
- `Asset.trusted_ssh_ca_id`：资产信任的 SSH CA 引用；未绑定或不匹配时不得签发临时证书。
- `SshCertificate`：保存租户、CA、资产、账号、principal、公钥、serial、证书正文、有效期、签发人、状态与撤销信息。

服务语义：

- `SshCertificateService.issue_certificate(...)` 只允许同租户 active CA、active Asset、active SSH Account 组合签发。
- `VaultOpenSshCertificateSigner` 必须只通过 `private_key_secret_id` 从 SecretProvider unwrap CA 私钥，并生成 OpenSSH user certificate；API 路由默认使用该 signer。CA 私钥缺失、撤销或格式错误时 fail-closed 为 `SSH_CA_PRIVATE_KEY_UNAVAILABLE`。
- 资产必须显式信任请求中的 CA，否则 fail-closed 为 `ASSET_SSH_CA_NOT_TRUSTED`。
- 跨租户或不可见资产返回 `ASSET_NOT_FOUND`；跨租户或不可见账号返回 `ACCOUNT_NOT_FOUND`；inactive 或不存在的 CA 返回 `SSH_CA_NOT_FOUND`。
- 签发请求只向 signer 传 `private_key_secret_id`，不传或记录私钥明文。
- `SshCertificateService.revoke_certificate(...)` 只撤销同租户且状态为 `issued` 的证书；重复撤销、跨租户或不存在证书返回 `False`。

已暴露 API：

### GET `/api/v1/ssh-certificate-authorities/`

用途：返回当前登录用户租户内的 SSH CA 列表。

鉴权：需要登录态；`admin` 或 `ssh-certificate-authorities:read` 权限可访问。

响应只返回 CA 名称、公钥、状态和默认有效期，不返回 `private_key_secret_id` 或任何私钥材料。

### POST `/api/v1/ssh-certificate-authorities/`

用途：在当前用户租户内创建 SSH CA，私钥材料必须先存入 Vault/KMS，API 只接收 `private_key_secret_id` 引用。

鉴权：需要登录态；`admin` 或 `ssh-certificate-authorities:create` 权限可访问。

请求体：

```json
{
  "name": "tenant-a-ca",
  "public_key": "ssh-ed25519 AAAA...",
  "private_key_secret_id": "sec_tenant_a_ssh_ca",
  "validity_seconds": 900
}
```

响应 `201` 返回 CA 元数据；响应不包含 `private_key_secret_id` 或任何私钥明文。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `SSH_CA_ALREADY_EXISTS` | 当前租户内 CA 名称已存在 |
| 403 | `缺少权限: ssh-certificate-authorities:create` | 当前用户不能创建 CA |

### POST `/api/v1/ssh-certificate-authorities/{authority_id}/disable`

用途：禁用当前租户内仍处于 `active` 状态的 SSH CA，后续签发请求不得再使用该 CA。

鉴权：需要登录态；`admin` 或 `ssh-certificate-authorities:disable` 权限可访问。

响应 `200` 返回禁用后的 CA 元数据，`status` 为 `disabled`；响应不包含 `private_key_secret_id` 或任何私钥明文。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 403 | `缺少权限: ssh-certificate-authorities:disable` | 当前用户不能禁用 CA |
| 404 | `SSH_CA_NOT_FOUND` | CA 不存在、跨租户或已不处于 active 状态 |

### GET `/api/v1/ssh-certificate-authorities/trust-bundle`

用途：返回当前登录用户租户内 active 资产实际信任的 active SSH CA 公钥 bundle，供连接器/资产侧同步 trusted CA 公钥。

鉴权：需要登录态；`admin` 或 `ssh-certificate-authorities:read` 权限可访问。

响应 `200`：

```json
{
  "items": [
    {
      "ca_id": 1,
      "tenant_id": "tenant-a",
      "name": "tenant-a-ca",
      "public_key": "ssh-ed25519 AAAA...",
      "trusted_asset_ids": [1, 3]
    }
  ],
  "total": 1
}
```

安全语义：

- 只返回当前租户 active CA 与 active Asset 的交集。
- 未被任何 active 资产信任的 CA、disabled CA、跨租户 CA、inactive 资产引用的 CA 不返回。
- 响应不包含 `private_key_secret_id` 或任何私钥材料。

### GET `/api/v1/ssh-certificates/`

用途：返回当前登录用户租户内可见的临时 SSH 证书列表。

查询参数为 `limit`（默认 20，范围 1 至 200）、`offset`（默认 0）和可选 `status`（issued 或 revoked）。按 id 降序分页，total 为授权和状态筛选后的总数。

鉴权：需要登录态；`admin` 或 `ssh-certificates:read` 权限可访问。

响应只返回证书正文、公钥、serial、有效期和撤销状态等证书材料，不返回 CA 私钥明文或 CA 私钥 secret 引用。

### POST `/api/v1/ssh-certificates/`

用途：基于 active CA、active Asset 和 active SSH Account 签发短期临时证书。

鉴权：需要登录态；`admin` 或 `ssh-certificates:issue` 权限可访问。

请求体：

```json
{
  "ca_id": 1,
  "asset_id": 1,
  "account_id": 1,
  "principal": "deploy",
  "public_key": "ssh-ed25519 AAAA..."
}
```

响应 `201` 返回证书记录和 `certificate_body`；响应不包含 `private_key_secret_id` 或任何私钥明文。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `SSH_CA_PRIVATE_KEY_UNAVAILABLE` | CA 私钥 secret 缺失、撤销、解密失败或格式不可用 |
| 400 | `SSH_PUBLIC_KEY_INVALID` | 请求公钥不是可解析的 SSH 公钥 |
| 403 | `ASSET_SSH_CA_NOT_TRUSTED` | 资产未显式信任请求 CA |
| 403 | `缺少权限: ssh-certificates:issue` | 当前用户不能签发证书 |
| 404 | `SSH_CA_NOT_FOUND` | CA 不存在、inactive 或不属于当前租户 |
| 404 | `ASSET_NOT_FOUND` | 资产不存在、inactive 或不属于当前租户 |
| 404 | `ACCOUNT_NOT_FOUND` | 账号不存在、不是 SSH、inactive、资产不匹配或不在当前用户可见范围 |

### POST `/api/v1/ssh-certificates/{certificate_id}/revoke`

用途：撤销当前租户内仍处于 `issued` 状态的临时证书。

鉴权：需要登录态；`admin` 或 `ssh-certificates:revoke` 权限可访问。

请求体：

```json
{
  "reason": "access ended"
}
```

响应 `200` 返回撤销后的证书记录，`status` 为 `revoked`，并写入 `revoked_at` 与 `revoke_reason`。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 403 | `缺少权限: ssh-certificates:revoke` | 当前用户不能撤销证书 |
| 404 | `SSH_CERTIFICATE_NOT_FOUND` | 证书不存在、跨租户或已不处于 issued 状态 |

后续切片可继续增强：

- 前端临时证书签发交互与 CA 创建/禁用操作。
- 连接器生产级 trust bundle 同步与信任链轮换。

## Phase 4 Connector Trust Chain（#t45）

当前 #t45 已落地 Connector Registry 心跳租约、过期 fail-closed token 签发检查、mTLS 证书指纹绑定、enrollment-token 绑定的 attestation nonce/digest 注册校验、active connector public key rotation、租户隔离的持久化 Connector 管理 API。C-6 起 enrollment token 持久化到 `connector_enrollment_tokens`（迁移 `c6v1a2b3c4d5`，接在 `c3v1a2b3c4d5` 后；E-5a 起唯一 head 为 `e5a1a2b3c4d5`），受信任连接器只能凭一次性 token 经 `POST /api/v1/connectors/enroll` 注册（无需管理 JWT，租户来自 token），管理端经 `POST /api/v1/connectors/enrollment-tokens` 签发；旧 `POST /api/v1/connectors/` 免 token 直建路径已移除。SDK 覆盖 issue-enrollment-token/enroll/heartbeat/rotate-key。

安全语义：

- Connector enrollment token 只保存 SHA-256 digest（`token_digest` 唯一约束），不保存明文 token；明文仅在签发响应一次性返回（前缀 `jge_`）。注册经条件 UPDATE（`used_at IS NULL`）原子消费，同一 token 并发只放行一个，校验/写库失败回滚不消耗。
- Enrollment token 可绑定 `connector_name`/`environment`/`public_key_fingerprint`/`mtls_certificate_fingerprint`；注册请求必须携带相同值，否则返回 `ENROLLMENT_TOKEN_BINDING_MISMATCH`。token 未绑定 mTLS/attestation 时注册请求自报这些字段同样返回 `ENROLLMENT_TOKEN_BINDING_MISMATCH`。
- Enrollment token 可绑定 `attestation_nonce` 与 `attestation_digest`；注册请求缺失 attestation 时返回 `CONNECTOR_ATTESTATION_REQUIRED`，nonce/digest 不匹配时返回 `CONNECTOR_ATTESTATION_MISMATCH`。
- 注册成功后 Connector 记录保存绑定的 mTLS 证书指纹；未由 enrollment token 绑定的连接器不启用运行时 mTLS 指纹校验。
- 注册成功后 Connector 记录保存 attestation nonce/digest 引用；registry 不保存 attestation 原始文档、设备私钥或平台证明材料。
- active Connector 可轮换 `public_key_fingerprint`，registry 会保留 `previous_public_key_fingerprint` 与 `key_rotated_at`；inactive/revoked Connector 不允许轮换，缺失或非法 `sha256:` 指纹返回 `INVALID_CONNECTOR_FINGERPRINT`。
- 签发 connection token 前，若 Connector 记录存在 mTLS 证书指纹，调用方必须提供相同 presented certificate fingerprint；缺失或不匹配返回 `CONNECTOR_MTLS_CERTIFICATE_MISMATCH`。
- mTLS 指纹只作为证书绑定引用进入 registry 记录；不得记录证书私钥、client certificate 明文或 TLS session secret。
- 持久化管理 API 只返回 `mtls_bound` 与 `attestation_bound` 布尔值，不返回 enrollment token、attestation digest、私钥或长期凭据。
- Connector SDK 对签发/心跳/轮换注入 `Authorization: Bearer <token>`，对 enroll 注册路径**不发送**管理 bearer（以 enrollment token 为凭证）；不把 access token 或 enrollment token 写入 `ConnectorSdkError` 的消息、`code` 或 `detail`；API 失败时保留 HTTP status 与统一错误码供调用方处理。

### GET `/api/v1/connectors/`

用途：返回当前租户下的 Connector 运行态列表。

鉴权：需要登录态；`admin` 或 `connectors:read` 权限可访问。后端使用当前用户 `tenant_id` 过滤，不接受前端传入 tenant。

响应 `200`：

```json
{
  "items": [
    {
      "id": 1,
      "tenant_id": "tenant-a",
      "name": "koko-prod-1",
      "environment": "prod",
      "public_key_fingerprint": "sha256:connector-key",
      "previous_public_key_fingerprint": null,
      "capabilities": ["ssh", "database"],
      "status": "active",
      "mtls_bound": true,
      "attestation_bound": false,
      "registered_at": "2026-07-04T00:00:00Z",
      "last_heartbeat_at": null,
      "key_rotated_at": null
    }
  ],
  "total": 1
}
```

### POST `/api/v1/connectors/enrollment-tokens`

用途：管理端签发一次性连接器 enrollment token（C-6）。明文 token 仅本次响应返回一次，DB 只存 SHA-256 摘要。

鉴权：需要登录态；`admin` 或 `connectors:write` 权限可访问，按调用者租户隔离。

请求体（绑定字段均可选；`ttl_seconds` 默认 900，范围 60–86400）：

```json
{
  "ttl_seconds": 900,
  "connector_name": "koko-prod-1",
  "environment": "prod",
  "public_key_fingerprint": "sha256:connector-key",
  "mtls_certificate_fingerprint": "sha256:client-cert",
  "attestation_nonce": "nonce-1",
  "attestation_digest": "sha256:attest"
}
```

响应 `201`：

```json
{
  "id": 3,
  "enrollment_token": "jge_<一次性明文>",
  "expires_at": "2026-07-04T00:15:00Z",
  "created_at": "2026-07-04T00:00:00Z",
  "ttl_seconds": 900,
  "connector_name": "koko-prod-1",
  "environment": "prod",
  "public_key_bound": true,
  "mtls_bound": true,
  "attestation_bound": true
}
```

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `INVALID_CONNECTOR_FINGERPRINT` | 公钥指纹不是 `sha256:` 格式 |
| 400 | `INVALID_CONNECTOR_MTLS_FINGERPRINT` | mTLS 指纹不是 `sha256:` 格式 |
| 400 | `INVALID_CONNECTOR_ATTESTATION_BINDING` | attestation nonce/digest 未成对提供 |
| 403 | `缺少权限: connectors:write` | 当前用户不能签发 enrollment token |
| 422 | `VALIDATION_ERROR` | `ttl_seconds` 越界或字段长度非法 |

### POST `/api/v1/connectors/enroll`

用途：连接器凭一次性 enrollment token 注册受信任 Connector 记录（C-6）。旧 `POST /api/v1/connectors/` 免 token 直建路径已移除（405/404）。

鉴权：**不需要管理 JWT**，以 `enrollment_token` 为凭证；租户取自 token 记录而非请求体。

请求体：

```json
{
  "enrollment_token": "jge_<一次性明文>",
  "name": "koko-prod-1",
  "environment": "prod",
  "public_key_fingerprint": "sha256:connector-key",
  "mtls_certificate_fingerprint": "sha256:client-cert",
  "attestation_nonce": "nonce-1",
  "attestation_digest": "sha256:attest",
  "capabilities": ["ssh", "database"]
}
```

响应 `201`：同 `GET /api/v1/connectors/` 的单条 item（status 恒 `active`）。响应不返回 `mtls_certificate_fingerprint`、`attestation_nonce`、`attestation_digest`、enrollment token 或私钥材料。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 401 | `INVALID_ENROLLMENT_TOKEN` | token 不存在 |
| 401 | `ENROLLMENT_TOKEN_EXPIRED` | token 已过期 |
| 409 | `ENROLLMENT_TOKEN_ALREADY_USED` | token 已消费（含并发落败方） |
| 403 | `ENROLLMENT_TOKEN_BINDING_MISMATCH` | 绑定字段缺失/不匹配，或未绑定却自报绑定 |
| 400 | `CONNECTOR_ATTESTATION_REQUIRED` | token 绑定 attestation 但注册缺失 claims |
| 403 | `CONNECTOR_ATTESTATION_MISMATCH` | attestation nonce/digest 不匹配 |
| 400 | `INVALID_CONNECTOR_FINGERPRINT` | 公钥指纹不是 `sha256:` 格式 |
| 400 | `INVALID_CONNECTOR_MTLS_FINGERPRINT` | mTLS 指纹不是 `sha256:` 格式 |
| 409 | `CONNECTOR_ALREADY_EXISTS` | 同租户同名 Connector 已存在 |

### POST `/api/v1/connectors/{connector_id}/heartbeat`

用途：刷新当前租户内 active Connector 的 `last_heartbeat_at`。

鉴权：需要登录态；`admin` 或 `connectors:write` 权限可访问。

响应 `200`：同 `GET /api/v1/connectors/` 的单条 item。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 403 | `CONNECTOR_NOT_ACTIVE` | Connector 已 inactive/revoked，不允许通过 heartbeat 恢复 |
| 404 | `CONNECTOR_NOT_FOUND` | Connector 不存在或不属于当前租户 |

### POST `/api/v1/connectors/{connector_id}/rotate-key`

用途：轮换当前租户内 active Connector 的 public key fingerprint，并记录 `previous_public_key_fingerprint` 与 `key_rotated_at`。

鉴权：需要登录态；`admin` 或 `connectors:write` 权限可访问。

请求体：

```json
{
  "public_key_fingerprint": "sha256:new-key"
}
```

响应 `200`：同 `GET /api/v1/connectors/` 的单条 item。

错误码：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 400 | `INVALID_CONNECTOR_FINGERPRINT` | 新 public key fingerprint 不是 `sha256:` 格式 |
| 403 | `CONNECTOR_NOT_ACTIVE` | Connector 已 inactive/revoked，不允许轮换 |
| 404 | `CONNECTOR_NOT_FOUND` | Connector 不存在或不属于当前租户 |

## Session connection token（#t42）

前端创建会话前必须先向后端换取真实 `connection_token`，不得在前端伪造 token。

### GET `/api/v1/workflows/grants/active`

默认仅列出有效授权。可选 `include_recent_inactive=true` 追加本人最近 24 小时用尽或到期的授权。每项保留 `constraints`，顶层同时提供 `max_uses`、`used_count`、`remaining_uses`。不限次时剩余次数为 null。

### POST `/api/v1/sessions/connection-token`

用途：基于已批准且仍有效的 JIT grant 签发短期、一次性会话连接 token。该 token 随后用于 `POST /api/v1/sessions/` 的 `connection_token` 字段。

鉴权：需要登录态；后端使用当前用户 `id` 与 `tenant_id` 作为 token subject/tenant 绑定来源，不接受前端传入 subject/tenant。

请求体：

```json
{
  "jit_grant_id": "grant-1",
  "asset_id": "asset-1",
  "account_id": "root",
  "protocol": "ssh",
  "action": "session.connect"
}
```

响应 `201`：

```json
{
  "connection_token": "jgt_xxx",
  "expires_at": "2026-07-01T12:25:00+00:00",
  "jit_grant_id": "grant-1",
  "workflow_request_id": "wr-1",
  "asset_id": "asset-1",
  "account_id": "root",
  "protocol": "ssh",
  "action": "session.connect"
}
```

安全语义：

- token 最长 5 分钟，并且不会超过 JIT grant 的 `expires_at`。
- token 一次性消费；重复使用返回 `CONNECTION_TOKEN_NOT_FOUND`。
- token 绑定当前用户、租户、资产、账号、协议、动作、JIT grant 和 workflow request。
- JIT grant 必须是 `active`，且 subject/asset/account/protocol/action 全部匹配；过期、撤销、跨用户、跨资产或跨账号均 fail-closed。
- 后端只按 token 摘要索引内部存储；审计事件不记录明文 token。

错误码（当前通过 HTTP `detail` 返回）：

| HTTP | detail | 说明 |
| --- | --- | --- |
| 403 | `JIT_GRANT_NOT_FOUND` | grant 不存在或不属于当前租户 |
| 403 | `JIT_GRANT_NOT_ACTIVE:<status>` | grant 已 used/revoked/expired 等 |
| 403 | `JIT_GRANT_EXPIRED` | grant 已过期 |
| 403 | `JIT_GRANT_SUBJECT_MISMATCH` | 当前用户不是 grant subject |
| 403 | `JIT_GRANT_ASSET_MISMATCH` | 资产不匹配 |
| 403 | `JIT_GRANT_ACCOUNT_MISMATCH` | 账号不匹配 |
| 403 | `JIT_GRANT_PROTOCOL_MISMATCH` | 协议不匹配 |
| 403 | `JIT_GRANT_ACTION_MISMATCH` | 动作不匹配 |

### POST `/api/v1/sessions/graphical-token`（#t70 控制面）

用途：为 RDP/VNC 图形会话签发短期、一次性 graphical ticket。该接口只完成当前用户的 JIT grant 与 PolicyDecisionService 授权和租约创建；它不会返回目标密码，也不会宣称已经建立 RDP/VNC 连接。真实 WebSocket/gateway 接入由 #t70 后续切片提供。

鉴权：需要登录态；后端使用当前用户 `id`、`tenant_id` 和 `group_ids`，不接受前端传入 subject/tenant。

请求体：

```json
{
  "jit_grant_id": "grant-1",
  "asset_id": "asset-1",
  "account_id": "Administrator",
  "protocol": "rdp"
}
```

响应 `201`：

```json
{
  "lease_id": "glease_xxx",
  "graphical_ticket": "opaque-one-time-ticket",
  "expires_at": "2026-09-30T12:25:00+00:00",
  "workflow_request_id": "wr-1",
  "asset_id": "asset-1",
  "account_id": "Administrator",
  "protocol": "rdp"
}
```

安全语义：

- 只允许 `rdp` / `vnc`；其他协议返回 `GRAPHICAL_PROTOCOL_UNSUPPORTED`。
- JIT grant 必须与当前用户、租户、资产、账号和协议匹配，且 PolicyDecisionService 必须允许；授权失败不创建租约。
- ticket 明文只在签发响应中出现；数据库只保存 SHA-256 摘要，重复消费、跨租户或过期均 fail-closed。
- 响应和审计边界不包含 RDP/VNC 密码、Vault secret、Guacamole 原始参数或目标连接串。

### WebSocket `/api/v1/sessions/graphical/{lease_id}/ws`

用途：消费 `graphical-token` 返回的一次性 bearer ticket，把浏览器 Guacamole 流代理到内部 graphical gateway。WebSocket 连接不使用长期 JWT；ticket 本身绑定租户、用户、资产、账号和协议，且只允许消费一次。

握手语义：

1. 客户端在握手后 5 秒内先发 `{"type":"auth","ticket":"<ws_ticket>"}`，服务端按 `lease_id + ticket` 原子 claim；无效、过期或重复 ticket 立即关闭连接。
2. 浏览器发送的 `select` 协议必须与租约的 `rdp` / `vnc` 一致。
3. 服务端把浏览器的 `connect` 参数丢弃，使用 Asset/Account/Vault resolver 生成的参数向 guacd 建连；密码不回传浏览器。
4. guacd 返回 `ready` 后租约进入 `active`；断开、超时或错误进入 `closed` / `failed`。

已验证：fake WebSocket 与 fake guacd 的协议契约；固定 `guacamole/guacd:1.6.0` 的 `select → args` 握手；最小 RFB 服务上的 VNC `connect`；本地录像 finalize 与 manifest；S3Mock 上的对象存储适配器。尚未验收：真实 Windows RDP、浏览器里的图形重放、真实目标上产生的录像内容。

### GET `/api/v1/session-recordings/{recording_id}/graphical-manifest`

用途：返回同租户、已完成图形录像的脱敏播放 manifest。该接口不直接下载录像、不返回本地文件路径或对象存储长期凭据。

鉴权：需要登录态和 `session-recordings:read` 或 `admin` 权限。

响应 `200`：

```json
{
  "recording_id": 7,
  "tenant_id": "tenant-a",
  "status": "completed",
  "storage_uri": "local://tenant-a/graphical/7.guac",
  "byte_count": 1024,
  "content_sha256": "sha256-hex",
  "started_at": "2026-09-30T12:00:00+00:00",
  "ended_at": "2026-09-30T12:01:00+00:00"
}
```

pending/failed/跨租户录像返回 `404`；数据库记录与文件 manifest 的 hash/字节数不一致返回 `409 GRAPHICAL_RECORDING_INTEGRITY_ERROR`。

### GET `/api/v1/session-recordings/{recording_id}/graphical-content`

用途：下载已完成图形录像内容。后端先执行 manifest 租户/状态/hash/字节数校验，再以固定安全文件名 `recording-{recording_id}.guac` 返回 `application/octet-stream`；不返回本地绝对路径或长期对象存储凭据。

鉴权：需要登录态和 `session-recordings:read` 或 `admin` 权限。

pending/failed/跨租户录像返回 `404`；完整性不一致返回 `409 GRAPHICAL_RECORDING_INTEGRITY_ERROR`。

控制台 `/sessions` 已提供按 Recording ID 加载 manifest、展示 hash/字节数并下载 `.guac` 文件的入口；
这不是浏览器内 Guacamole 图形重放，后者仍待真实客户端链路验收。

## Phase 6 #t78 会话共享与监控联机控制面

本切片提供同租户、指定用户的短期会话分享邀请和 join/leave 账本。当前只建立安全控制面，
不把原会话的 `connection_url`、`connection_token_id`、目标密码或 connector 凭据复制给观察者；
实时观察流仍需后续 gateway adapter 接入。

### POST `/api/v1/session-sharing/sessions/{session_id}/shares`

会话所有者，或拥有 `sessions:share` / `admin` 权限的同租户用户，为 active 会话创建分享。
请求体：

```json
{"participant_user_id": 2, "expires_in_seconds": 300}
```

响应只在创建时返回一次 `share_token`；数据库只保存其 SHA-256 摘要。观察者必须是当前租户
active 用户，跨租户或未知用户返回 `404 SESSION_SHARE_PARTICIPANT_NOT_FOUND`。

### GET `/api/v1/session-sharing/sessions/{session_id}/shares`

返回分享元数据和状态，不返回 token digest 或原始 token。仅会话所有者、`sessions:share` 或
`admin` 可读取。

### POST `/api/v1/session-sharing/shares/{share_id}/join`

指定观察者使用 `{ "share_token": "..." }` 建立 join 记录。token、租户、参与者、过期时间和
active 会话必须同时匹配；单次兑换成功后响应包含独立的 `ws_ticket`、`join_id`、会话 ID、参与者 ID、状态和时间戳。离开后也不能重复兑换。

### POST `/api/v1/session-sharing/joins/{join_id}/leave`

观察者离开 join；重复调用保持幂等。分享者撤销接口为
`POST /api/v1/session-sharing/shares/{share_id}/revoke`，撤销时会结束仍 active 的 join。

分享创建、撤销、加入和离开均追加 `session` 类 hash-chain 审计事件。

### WebSocket `/api/v1/session-sharing/joins/{join_id}/ws`

观察者在握手后 5 秒内以首帧 `{"type":"auth","ticket":"<ws_ticket>"}` 建立只读观察流。服务端再次校验 join、分享状态、租户绑定、
过期时间和 session active 状态；成功后先发送 `session.observation.ready`，随后推送已脱敏的
`session.command` 事件。连接不接收 stdin，不返回 connector URL、connection token 或凭据。

观察 broker 默认使用进程内 memory；多副本部署可设置 `SESSION_OBSERVATION_BROKER=redis`，
通过 Redis pub/sub 使用 `SESSION_OBSERVATION_CHANNEL_PREFIX` 共享事件。broker 故障不会回滚已经
落库的命令审计事件，但观察 WebSocket 会关闭或发送 keepalive。

### #t78 连接端点与端点路由规则

- `GET/POST /api/v1/endpoints/` 管理当前租户的逻辑端点；创建时只允许绑定当前租户的 active Connector。
- `GET/POST /api/v1/endpoint-rules/` 管理按 `priority` 升序匹配的协议、资产 ID 和网域 ID 选择器。
- 签发 connection token 时，命中规则会把 token 绑定到规则端点的 Connector；命中但端点或 Connector 不可用返回 `ENDPOINT_ROUTE_UNAVAILABLE` 并 fail-closed。
- 没有命中任何规则时保留既有默认 Connector 兼容路径；规则和 Connector 查询始终强制当前租户。
- API 响应只包含端点/Connector 元数据，不包含 connector token、私钥或目标凭据。

### POST `/api/v1/sessions/`

前端必须把上一步响应中的 `connection_token` 原样传给会话创建接口，同时继续传同一个 `jit_grant_id`：

```json
{
  "asset_id": "asset-1",
  "account_id": "root",
  "protocol": "ssh",
  "jit_grant_id": "grant-1",
  "connection_token": "jgt_xxx"
}
```

后端再次验证 JIT 授权、策略和连接票据绑定。通道建立后，活动会话和授权扣次在同一数据库事务中提交。SSH 连接超时或失败返回 HTTP 502，`detail` 为 `SSH_CONNECT_TIMEOUT` 或 `SSH_CONNECT_FAILED`。失败不扣次，重试需要新票据。

## Phase 4 Connector Registry（#t45）

当前 #t45 已落地 Connector Registry 心跳租约基础能力。连接器注册成功后会记录 `registered_at` 与初始 `last_heartbeat_at`；连接器运行期间通过 registry `record_heartbeat(connector_id)` 刷新 `last_heartbeat_at` 并保持 active 状态。

安全语义：

- connection token 签发前必须同时校验 connector 存在、状态为 `active`、心跳租约未过期，并通过 PolicyDecisionService。
- 已撤销或 inactive connector 不得通过 heartbeat 恢复为 active。
- 心跳过期时 fail-closed，registry 抛出稳定业务码 `CONNECTOR_HEARTBEAT_EXPIRED`。
- 后续公开 REST/Connector API 时不得把 enrollment token 明文、私钥材料或长期凭据返回给连接器或控制台。

### GET `/api/v1/sessions/`

用途：返回当前登录用户、当前租户下的会话列表，供 Phase 3 会话页展示状态、关闭会话和跳转审计追踪。

鉴权：需要登录态；后端使用当前用户 `id` 与 `tenant_id` 过滤，不接受前端传 subject/tenant。

响应 `200`：

```json
{
  "items": [
    {
      "id": "session-1",
      "asset_id": "asset-1",
      "account_id": "root",
      "connector_id": "connector-1",
      "protocol": "ssh",
      "status": "active",
      "connection_url": "wss://connector.example/sessions/session-1",
      "workflow_request_id": "wr-1",
      "jit_grant_id": "grant-1",
      "created_at": "2026-07-01T12:25:00+00:00",
      "updated_at": "2026-07-01T12:25:00+00:00",
      "closed_at": null,
      "audit_event_ids": ["audit-1"]
    }
  ],
  "total": 1
}
```

安全语义：

- 只返回当前用户自己的会话；其他 subject 的会话不得出现在响应中。
- 只返回当前租户会话；跨租户数据 fail-closed 为空集合。
- 列表按 `created_at` 倒序，便于控制台优先展示最新会话。

## Phase 6 Asset tree / AssetPermission（#t64）

### 资产树与资产挂载

资产树 API 使用当前用户的 `tenant_id` 做边界，所有读取经过 `scoped_select()`。`GET /api/v1/asset-nodes/` 自动确保租户存在一个根节点；根节点只能作为容器，不能挂资产、授权或删除。非根节点保存祖先链，资产通过 `node_id` 挂载；`node_id=null` 表示未分组且不继承节点授权。

节点管理路径：`POST /api/v1/asset-nodes/`、`PATCH /api/v1/asset-nodes/{node_id}`、`POST /api/v1/asset-nodes/{node_id}/move`、`DELETE /api/v1/asset-nodes/{node_id}`。资产挂载路径为 `POST /api/v1/asset-nodes/{node_id}/assets` 和 `POST /api/v1/asset-nodes/ungroup`；对应的 `hang-impact`、`move-impact`、`ungroup-impact` GET 路径在变更前返回可能失去有效连接授权的主体。

### AssetPermission

节点或资产授权分别使用：

- `GET/POST /api/v1/asset-nodes/{node_id}/permissions`
- `GET/POST /api/v1/asset-permissions/by-asset/{asset_id}`
- `DELETE /api/v1/asset-permissions/{permission_id}`

创建请求字段：

```json
{
  "subject_id": "ops",
  "subject_type": "user_group",
  "action": "connect",
  "account_id": "root",
  "protocol": "ssh",
  "expires_at": "2026-09-30T00:00:00Z",
  "from_ticket": "ticket-64"
}
```

`subject_type` 支持 `user` / `user_group`；空字符串或 `*` 的账号、协议为通配选择器。会话 `connect` 判定沿资产节点祖先链继承授权，跳过根节点授权和过期授权。策略命中返回 `ASSET_PERMISSION_ALLOWED`，并在 `explain_trace` 和 `obligations.permission_id` 中记录授权来源；无命中返回 `ASSET_PERMISSION_DENIED`。admin 不绕过该判定，跨租户管理请求统一按 404 处理。

用户组成员 ID 由成员表在鉴权边界解析后放入策略请求上下文 `group_ids`（忽略 JWT 伪造声明；停用组不计入）。#t64 提供用户组授权主体和判定接口；用户组目录见 `/api/v1/user-groups/`。admin 不绕过 AssetPermission。

## Phase 6 RBAC（#t63）

### 角色与绑定

RBAC API 使用当前用户的 `tenant_id` 做边界，所有读取经过 `scoped_select()`。首次列出角色时自动种子四个内置角色（系统管理员 / 组织管理员 / 审计员 / 普通用户）；内置角色不可修改或删除。

角色管理路径：

- `GET/POST /api/v1/roles/`
- `GET/PATCH/DELETE /api/v1/roles/{role_id}`
- `GET/POST/DELETE /api/v1/role-bindings/`
- `POST /api/v1/roles/{role_id}/object-permissions`
- `GET /api/v1/rbac/effective`

创建自定义角色请求示例：

```json
{
  "name": "ops",
  "display_name": "运维",
  "scope_type": "system",
  "permissions": ["assets:read", "sessions:connect"],
  "menu_permissions": ["assets", "sessions"]
}
```

绑定请求示例：

```json
{
  "role_id": "role_xxx",
  "subject_type": "user_group",
  "subject_id": "ops-team",
  "scope_type": "organization",
  "organization_id": "org-1"
}
```

### 权限解析与登录

`RbacResolver.resolve()` 合并用户与用户组绑定的角色权限与对象级权限。登录与 refresh token 签发时将 `permissions`、`menu_permissions`、`role_ids` 与权限版本 `perm_ver` 写入 JWT。`is_superuser` 用户自动绑定 `system_admin` 内置角色，承接历史超级用户迁移路径；无绑定的普通用户回退到 `assets:read` + `sessions:connect`。B-3 权限即时性：影响权限的角色/绑定/对象权限/用户组变更在同一事务内递增受影响用户的 `users.permissions_version`；JWT 认证时 `perm_ver` 与用户行版本不一致（含缺失声明的旧令牌）则服务端实时重解析权限，授予/收回下一次请求即生效，不返回 401、不触发前端刷新；一致时沿用签发快照。不引入新 Redis 键，Redis 故障仍是既有黑名单检查的 fail-closed 401。

管理 API 需要 `rbac:read` 或 `rbac:manage` 等**显式权限名**。E-4b 起 `admin` 不再是任何守卫的通配符，仅作遗留角色/前端菜单兼容标记：`system_admin` 内置角色持显式完整权限集合（`app/rbac/permissions.py:SYSTEM_ADMIN_PERMISSIONS`，覆盖全部受保护路由与作用域判定）；存量含 `admin` 的角色（含既有租户 `system_admin` 旧行）在 resolver 边界、历史 JWT 快照在认证边界经 `expand_legacy_admin_permissions` 兼容展开为显式完整集合并保留标记，`is_superuser` 全量语义保持，受限角色（org_admin/auditor/user）权限集合不扩张。原仅 `admin` 可访问的路由改用专属显式权限（`governance:manage`/`users:manage`/`sessions:revoke`/`sessions:manage`/`security-keys:manage`/`auth-providers:manage`/`vault:break-glass`/`tenancy:write`；`license:manage` 已随 E-6b 商业授权下线移除）；`scoped_select` 用显式 `scope:tenant-wide` 跳过组织/团队/项目维度过滤。跨租户管理请求统一按 404 处理。RBAC 不绕过 #t64 资产连接授权判定。

## Phase 4 Observability Metrics（#t51）

### GET `/metrics`

用途：以 Prometheus 文本格式暴露后端 HTTP 请求指标，供 Prometheus 或兼容采集器抓取。

鉴权：当前 foundation 不接入业务登录态；生产暴露应由部署层、Ingress 或采集网络控制访问范围。

响应 `200`，`Content-Type: text/plain; version=0.0.4; charset=utf-8`：

```text
# HELP janusgate_http_requests_total Total HTTP requests handled by JanusGate.
# TYPE janusgate_http_requests_total counter
janusgate_http_requests_total{method="GET",path="/health",status_code="200"} 1
# HELP janusgate_http_request_duration_seconds HTTP request duration in seconds.
# TYPE janusgate_http_request_duration_seconds histogram
janusgate_http_request_duration_seconds_bucket{method="GET",path="/health",status_code="200",le="0.005"} 1
```

安全语义：

- 指标标签只包含 HTTP method、路由模板 path 和 status_code。
- 不记录请求体、响应体、Authorization header、token、secret、连接串或用户输入。
- `/metrics` 自身不会计入 HTTP 请求指标，避免采集周期污染业务请求统计。

## Phase 4 Vault KMS Adapter（#t50）

当前 #t50 已提供 envelope encryption provider 与本地 AES-GCM KMS adapter。`EnvelopeEncryptedSecretProvider` 每条 secret 生成独立 32 字节 DEK，secret ciphertext 使用 secret id 作为 AAD；DEK 只以 KMS-wrapped 形式随 record 保存，不保存凭据明文。

当前也提供 `VAULT_PROVIDER=http` 的 Vault KV v2 HTTPS adapter：通过 `VAULT_HTTP_ADDR`、
`VAULT_TOKEN`、`VAULT_KV_MOUNT` 和 `VAULT_KV_PATH_PREFIX` 读取连接器侧 secret。Vault token
只进 `X-Vault-Token` header，secret ID 不拼接 query，非 HTTPS、缺 token、非 2xx 或 KV 响应结构异常
均 fail-closed；明文只在 resolver 内存生命周期内存在，不写入 JanusGate 数据库。

真实本地依赖 smoke：`scripts/phase4-vault-http-smoke.sh` 固定 `hashicorp/vault:1.18.5`，
启动 dev-TLS Vault、写入 KV v2 测试值，再通过 CA 校验的真实 HTTPS 请求读取；该证据不等同于
生产 Vault 集群、云 KMS/HSM 或 break-glass 现场演练。

`KMS_PROVIDER=external-http` 可装配外部 KMS/HSM gateway：`KMS_HTTP_ADDR` 必须为 HTTPS，
`KMS_TOKEN` 只进入 Authorization header，`KMS_KEY_ID` 绑定数据密钥；gateway 需要提供
`POST /wrap` 与 `POST /unwrap` JSON contract。返回数据必须是 32 字节 data key 的 base64，
非 2xx、无效响应或长度不符均 fail-closed，不把下游响应体或 token 写入日志。
gateway 背后必须是真实云 CMK，禁止用本地 AES 伪装。

`KMS_PROVIDER=aws-kms` 是默认正式云路径（厂商 AWS）：薄 boto3 适配器，同账号 CMK envelope。

`BreakGlassAccessService` 提供连接器侧紧急访问 guard：actor 必须拥有 `admin` 或
`vault:break-glass`，审批必须当前有效且 constraints 包含 `break_glass=true` 与目标 secret，
理由必填，TTL 限制在 30–300 秒。签发结果是一次性 `bg_` opaque token，store 只保存摘要；
消费会校验 actor/租户、原子取出 token 并只在调用栈内返回明文，同时追加 issued/consumed 审计
metadata，不记录 token 或 secret 明文。
`BREAK_GLASS_TOKEN_STORE=redis` 时使用 Redis `GETDEL` 语义跨副本共享并保证单次消费；默认 `memory`
仅用于单进程开发/测试。

配置：

- `VAULT_LOCAL_KMS_MASTER_KEY`：可选，本地 KMS adapter 的 base64 编码 32 字节 master key。未配置时不会自动启用本地 adapter。

安全语义：

- `LocalKmsEnvelopeKeyProvider` 只接受 32 字节 master key；长度不匹配 fail-closed 为 `KMS_MASTER_KEY_MUST_BE_32_BYTES`。
- wrapped DEK 使用带版本前缀的 AES-GCM 格式保存，不等于 DEK 明文或 hex 表示。
- 错误 master key、损坏 wrapped key 或不支持格式均 fail-closed 为 `KMS_UNWRAP_DENIED`。
- `KMS_PROVIDER=aws-kms` 装配 `AwsKmsEnvelopeKeyProvider`：`KMS_KEY_ID` + `KMS_AWS_REGION`（可选 `KMS_AWS_ENDPOINT_URL` HTTPS）。用 AWS KMS CMK `Encrypt`/`Decrypt` 包装 32 字节 DEK；wrapped 格式前缀 `aws-kms-v1:`。不可达、拒绝或错 key 时 fail-closed 为 `KMS_WRAP_FAILED` / `KMS_UNWRAP_DENIED`，异常信息不含明文 DEK 或 AWS 响应体。本地 AES adapter **不满足** #t50 云要求。
- 真实 AWS CMK 现场联调与 Vault 非 dev 现场联调仍待目标环境证据；break-glass guard 已提供，但新增 API 仍不得返回 wrapped DEK、plaintext DEK 或凭据明文。

## Phase 5 Audit Compliance Report（#t54）

### GET `/api/v1/audits/reports/compliance`

用途：按当前登录用户租户导出指定模板的合规报表摘要，供控制台下载和审计留存。

响应包含当前租户事件 ID 列表、hash chain 起止、报告期间、`report_signature`、签名算法/key id、正式 JSON 导出格式元数据，以及本轮 append-only WORM 归档元数据：

- `schema_version`：当前为 `janusgate.audit-compliance.v1`，用于审计留存和后续兼容解析。
- `export_format`：当前为 `json`。
- `content_type`：当前为 `application/vnd.janusgate.audit-compliance+json;version=1`。
- `download_filename`：后端生成的安全文件名，格式为 `janusgate-<template>-<tenant>-<utc>.json`，只包含文件名安全字符。
- `report_signature_algorithm`：默认本地 `hmac-sha256`；`external-hmac` → `external-hmac-sha256`（**不算** #t54 云签章）；`aws-kms` → `aws-kms-hmac-sha256`（正式云路径，AWS KMS GenerateMac）。
- `report_signature_key_id`：默认 `local-secret-key`；external-hmac 用 `COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID`；aws-kms 用 `COMPLIANCE_REPORT_AWS_KMS_KEY_ID`（或回退 `KMS_KEY_ID`），不回显凭证。
- `worm_storage_status`：当前为 `recorded`，表示本次导出已写入配置的 WORM 归档记录。
- `worm_record_id`：本次归档记录 ID。
- `worm_sequence_number`：WORM 归档序号，默认内存归档单调递增；`external-http` 模式使用外部归档服务返回的序号。
- `worm_content_hash`：基于租户、模板、事件 ID 和 hash chain 等无敏感报表摘要计算的稳定 SHA-256。`download_filename` 含导出时刻的秒，不参与这个哈希，所以同一批事件连续导出两次哈希相同。

安全语义：

- 接口复用 `audit:read` 权限，并只读取当前用户 `tenant_id` 下的事件。
- 响应不返回原始 `metadata`、`message`、`resource_id`、`session_id`、凭据明文、token 或连接串。
- 当前 WORM 归档支持默认内存 append-only store，以及配置驱动的 `external-http` adapter foundation。外部模式要求 `COMPLIANCE_REPORT_WORM_ARCHIVE_URL` 为 HTTPS URL，并通过 `COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 注入 bearer token；缺少 URL、非 HTTPS URL、缺少 token、非 2xx 响应或响应缺少 `record_id` / `sequence_number` 时 fail-closed。
- 外部 WORM 请求 payload 只包含租户、模板、事件 ID、hash chain、报告期间、报表签名、签名算法/key id 和 `worm_content_hash`；不得发送原始 audit metadata、message、resource_id、session_id、token、secret 或连接串。
- 签章支持本地 HMAC、external HMAC（开发边界，**不满足** #t54 云要求）与 `aws-kms`（AWS KMS GenerateMac/VerifyMac）。aws-kms 缺少 key id/region 时 fail-closed；篡改报表摘要后 verify 必须失败。真实 CMK 现场证据仍待目标账号权限。
- `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 不得被表述为已满足 #t54 云 KMS 签章。

## 前端解析建议

1. 先读 `code` 做流程判断；业务码优先于 HTTP 状态。
2. 展示文案优先 `message`，必要时展开 `detail`。
3. 422 表单错误按 `detail[].loc` 映射字段。
4. 不要依赖未声明字段；新增字段必须先进入 OpenAPI 和本文件。
5. `/accounts` 控制台页只消费 `secret_id` 引用和 rotation 状态，不展示或缓存凭据明文；调度轮换时调用 `POST /api/v1/accounts/{account_id}/rotations`。

## 认证源、网域与文件传输

这些路由已在 `docs/site/openapi.json` 中。请求体和响应字段以该文件为准。这里只固定安全约束。

| 方法 | 路径 | 约束 |
|---|---|---|
| GET, PUT | `/api/v1/auth/oidc/settings` | 管理员配置。Issuer 必须 HTTPS。响应不回显 client secret |
| GET, POST | `/api/v1/auth/oidc/start`、`callback`、`exchange` | PKCE 与一次性 state。只绑定已有用户 |
| GET, PUT | `/api/v1/auth/oauth2/settings` | 同上，通用 OAuth2 |
| GET, POST | `/api/v1/auth/oauth2/start`、`callback`、`exchange` | PKCE。只按已有用户邮箱绑定 |
| GET, PUT | `/api/v1/auth/radius/settings` | 共享密钥 AES-256-GCM。响应不含密钥 |
| GET, PUT | `/api/v1/auth/cas/settings` | CAS 服务器必须 HTTPS |
| GET, POST | `/api/v1/auth/cas/start`、`callback`、`exchange` | 校验 service ticket。拒绝 DOCTYPE。只绑定已有用户名 |
| GET, PUT | `/api/v1/auth/saml/settings` | IdP 必须 HTTPS。证书用于验签，不接收私钥 |
| GET, POST | `/api/v1/auth/saml/start`、`acs`、`exchange` | 拒绝未签名断言和 DOCTYPE |
| POST | `/api/v1/auth/passkeys/register`、`register/options`、`login`、`login/options` | ES256。挑战码只用一次。`login` 与 `login/options` 在签发或消费挑战之前按 IP 限流 |
| GET | `/api/v1/auth/passkeys/` | 只列出当前用户的公钥记录 |
| GET | `/api/v1/auth/capabilities` | 公开的 passkey_enabled 开关 |
| DELETE | `/api/v1/auth/passkeys/{key_id}` | 仅限本人登录会话，成功返回 204 |
| GET | `/api/v1/auth/security-keys/` | 只返回 id、名称、登记时间。不含 credential id 或公钥 |
| POST | `/api/v1/auth/security-keys/step-up/options`、`step-up/send`、`step-up` | 登记或删除前再验证当前第二因子。未启用 MFA 时登记可直接拿到一次性 step-up |
| POST | `/api/v1/auth/security-keys/register/options`、`register` | ES256、cross-platform、residentKey 与 userVerification 均为 discouraged。重复密钥返回「这把安全密钥已登记」。登记成功后按会话 id 作废其它登录会话和 refresh（含同一秒的其它会话），保留当前会话。截止线是 `sessions_revoked_at`，不改 `password_changed_at`。当前会话的访问令牌、refresh，以及用该 refresh 换出的新访问令牌共用 `sid`。Redis 保留时间不少于 refresh 的 7 天寿命；连接失败时访问校验和 refresh 返回 401。审计 `security_key.sessions_revoked` 不含令牌 |
| POST | `/api/v1/auth/security-keys/{key_id}/delete` | 删除自己的一把。删光后回落 TOTP、短信、邮件 |
| POST | `/api/v1/auth/login`、`/login/2fa`、`/login-requests` | 限流检查在校验口令或验证码之前。`/login-requests` 与 `/login` 共用用户名和 IP 限额，401 计入用户名失败；超限时不校验口令、不做 LDAP bind、不做 RADIUS。口令 401 的响应体与「用户不存在」逐字节一致，仍是「用户名或密码错误」。三种验证码失败仍是「验证码错误」或「TOTP 验证码错误」。2FA 票据先验码、验码成功后才原子消费（B-5）：错误验证码不使票据失效，有效期内可重试；成功后 `SET NX` 消费 `mfa:challenge:consumed:{jti}`，同一票据重放/并发统一 401「2FA 凭证无效或已过期」，票据预检/消费 Redis 故障 fail-closed 不签发。超限为 429，见下方「登录限流」。成功签发时登记登录会话。`/login-requests` 不签发会话。Redis 不可用时 503「暂时无法登录」，不签发、不校验口令。失败审计不回传给客户端 |
| POST | `/api/v1/auth/logout` | 吊销当前 `sid` 的 access 和 refresh，204。允许已过期的 access token（B-2）：仍校验 JWT 签名、类型（access）与用户 active，只放宽 exp；Redis 会话记录还在时额外校验用户/租户归属，不匹配 401。伪造签名、无凭证、非 access 类型、已拉黑/已吊销会话、停用用户 401。没有 `sid` 的旧令牌也是 204，且令牌继续有效直到过期。Redis 写入失败时 503「暂时无法登出」；访问校验已经因 Redis 不可用拒绝时先 401 |
| POST | `/api/v1/auth/token/refresh` | 凭据来自 JSON body 的 `refresh_token`（非浏览器客户端，B-1）或 HttpOnly cookie `janusgate_refresh`（浏览器，C-7；SameSite=Strict、Path=/api/v1/auth、生产 Secure；body 可省略，cookie 路径要求 JSON Content-Type）。query 传参不是有效凭据，无 body 凭据也无 cookie 时 401，不签发。成功刷新重写 refresh cookie；任何 ≥400 响应统一清 cookie。沿用原 `sid` 轮换新的一对 access/refresh，旧 refresh 的 `jti` 经 `SET NX` 原子拉黑（`jwt:blacklist:{jti}`，TTL 与 refresh 寿命相同）立即失效。会话键还在时只顺延该键和租户索引的 TTL，不另记一行。键已经不在，或旧 refresh 没有 `sid`，按用户和租户补登记。Redis 不可用或续期/拉黑写入失败时 401「refresh_token 无效或已过期」，不签发。`sid` 已吊销时同样 401。已轮换/已拉黑的旧 refresh 重用：统一 401，吊销该 `sid` 的 access 与 refresh 令牌族（`jwt:revoked-sid`），写 `auth.refresh.reused` 活动审计（不含令牌原文）；并发重用由 `SET NX` 原子判定 |
| GET | `/api/v1/audits/activity-logs` | `audit:read` 或 `admin`。只列当前租户。按 `sequence_number` 降序，`limit`（默认 50，最大 200）和 `offset` 分页。操作日志、文件传输、改密、作业和合规报表仍升序 |
| GET | `/api/v1/audits/login-sessions` | `audit:read` 或 `admin`。只列当前租户、本次进程登记过的会话，按签发时间倒序，`limit`（默认 50，最大 200）和 `offset` 分页。`current` 标出调用者自己的 `sid`。Redis 不可用时 503「暂时无法访问登录会话」 |
| POST | `/api/v1/audits/login-sessions/{sid}/revoke` | 仅 `admin`。其它租户或不存在为 404，不写吊销键。同租户 204，access 与 refresh 立即失效。可以踢自己的当前会话 |
| POST | `/api/v1/auth/security-keys/login/options`、`login` | 只接受 `mfa_method=security_key` 的一次性 MFA 令牌。`/login` 在校验断言之前按待验证用户和 IP 限流；`/login/options` 不限流。失败统一「无法登录」。不能用 `/auth/login/2fa` 代替。成功时同样登记登录会话。Redis 不可用时 `/login` 为 503「暂时无法登录」 |
| GET | `/api/v1/admin/users/` | 需 `users:manage`。支持 auth_type 和 is_active 过滤。只列当前租户，跨租户不可见。`limit` 默认 50、最大 200，`offset` 默认 0。`q` 按用户名、显示名、邮箱模糊匹配（`ILIKE`，`%` 与 `_` 按字面量）。按用户名再按 id 排序。每项只有 `id`、`username`、`display_name`、`email`、归一后的 `auth_type`（去首尾空白、转小写，空为 `local`）、`is_active`、`security_key_count`、`mfa_method`、`mfa_method_after_security_key_clear`，以及列表的 `total` / `limit` / `offset`。`mfa_method` 与密码登录 `POST /api/v1/auth/login` 的选择一致：安全密钥 > TOTP > 短信 > 邮件；没有则为 `null`。清除安全密钥后的方式不再看安全密钥，按同一顺序取剩下的，没有则为 `null`。这两个值由 `app.services.mfa_method` 计算，不由前端重算。不返回口令哈希、公钥、TOTP 秘钥、手机号。不写审计。OIDC / OAuth2 登录只会走到安全密钥和 TOTP，不会回落到短信或邮件；列表不以那条链为准 |
| POST | `/api/v1/admin/users/{user_id}/security-keys/clear` | 管理员清除他人全部安全密钥。`confirm: true`。不能清除自己。不撤销会话或 refresh。响应只有清除数量和是否仍有其他 MFA。控制台入口是系统设置「用户」 |
| POST | `/api/v1/auth/email-mfa/enable`、`disable`、`challenge` | 验证码只存 HMAC 摘要。响应不回显验证码 |
| POST | `/api/v1/auth/sms-mfa/enable`、`disable`、`challenge` | 与邮件验证码隔离存储。优先级是 TOTP、短信、邮件 |
| GET, POST | `/api/v1/user-groups/` | 当前租户的用户组目录；`?enabled=true` 只列启用组 |
| GET, PATCH, DELETE | `/api/v1/user-groups/{group_id}` | 删除组时移除该组资产授权与角色绑定；成员账号保留 |
| POST | `/api/v1/user-groups/{group_id}/members` | 批量加入成员 |
| DELETE | `/api/v1/user-groups/{group_id}/members/{user_id}` | 移出成员 |
| GET, POST | `/api/v1/zones/` | 当前租户的网域 |
| GET | `/api/v1/zones/gateway-candidates/` | 只返回可做网关的主机类资产 |
| GET, PATCH, DELETE | `/api/v1/zones/{zone_id}` | 删除网域不清空资产本身，只去掉所属关系 |
| POST | `/api/v1/connectors/{connector_id}/file-transfers` | 写入 `session.file_transfer`。正文不含文件内容 |
| GET | `/api/v1/audits/file-transfers` | 按当前租户列出文件传输审计 |

登录限流（基线 `dev` `2abc0be2d`）：

- `RATE_LIMIT_LOGIN_PER_MINUTE` 默认 5。按用户名只计失败。用户名做 Unicode NFKC、去首尾空白、大小写折叠。用户不存在也计数。成功登录不加这一维。
- `RATE_LIMIT_LOGIN_IP_PER_MINUTE` 默认 30。按 IP 计每一次尝试。覆盖 `POST /api/v1/auth/login`（本地、LDAP、RADIUS）、`POST /api/v1/auth/login-requests`（与 `/login` 同一口令检查点）、`POST /api/v1/auth/login/2fa`（TOTP、短信、邮件）、`POST /api/v1/auth/security-keys/login`、`POST /api/v1/auth/passkeys/login/options`、`POST /api/v1/auth/passkeys/login`，以及 OIDC、OAuth2、CAS 回调和 SAML `/acs`。通行密钥和 SSO 只有 IP 维。安全密钥 `/login/options` 不限流。
- 检查在口令、验证码、断言和换票之前。超限时密码正确也拒绝，并且不查询用户。
- JSON 入口超限返回 429。`Retry-After` 固定为窗口长度 `60`，不是剩余秒数，也不随维度变化。正文 `code` 为 `LOGIN_RATE_LIMITED`，`message` 与 `detail` 都是「尝试过于频繁，请稍后再试」。无论用户是否存在、密码是否正确、哪一维超限，状态码、正文和 `Retry-After` 都一致。这些路由的 OpenAPI `responses` 写了 429、`LOGIN_RATE_LIMITED` 和 `Retry-After`。
- SSO 回调超限时不返回 429，跳回登录页，错误与其它 SSO 失败相同，为「无法登录」。
- 每个限流键每个窗口只写一条活动日志 `auth.login.rate_limited`。同一窗口里其余被拒请求只增加 `janusgate_login_rate_limited_total`，指标不带用户名或 IP 标签。
- Redis 不可用时拒绝登录，不返回 500。JSON 入口为 503，`detail` 为「暂时无法登录」。SSO 按登录失败跳转。


## 登录申请 / 资产登录复核（#t74 扩展）

- TicketFlow `flow_type`：`login_request` | `asset_login_review`（另有既有 `asset_grant` | `command_review`）。同类型最多一个启用；只绑用户；1–3 级。
- Login ACL / 资产登录 ACL 动作新增 `review`，可选 `reviewer_subject_ids`；连接方式 ACL 仍仅 `accept`/`reject`。判定只走 `PolicyDecisionService`。
- `POST /api/v1/auth/login-requests`：登录页凭账号密码开/复用 `login_request` 工单，**不签发会话**。校验前与 `POST /api/v1/auth/login` 共用口令限流；超限为同样的 429，Redis 不可用为 503「暂时无法登录」。命中 review 登录返回 `LOGIN_REVIEW_REQUIRED`（文案「登录待复核」）。
- 通过后签发 `login.allow`：默认 **8 小时**窗口内可多次登录（不因一次成功登录消费）；拒绝保持拦截；过期后再次命中可重开工单。
- `POST /api/v1/workflows/asset-login-reviews`：资产连接拦截后开/复用 `asset_login_review`。命中 review 建连返回 `ASSET_LOGIN_REVIEW_REQUIRED`（「资产登录待复核」）。
- 通过后签发 `asset_login.allow`：默认 8 小时，**一次成功建连即消费**，或 8h 先到失效。
- 无启用 flow：单步，审批人为 ACL `reviewer_subject_ids`；空则仅 admin。反自批。

## Wave 4 Batch 2B 多副本连接

[ADR 15](architecture/15-standalone-connection-gateway-ha-adr.md) 定义控制面和网关边界。共享模式下创建 SSH/K8s 会话返回 issued，网关凭一次性票据建连首次成功后原子激活并扣次。连接器失败通过 WS 1011 返回，授权未扣次。终端写者冲突返回 4409，重连必须换新票。会话详情和管理列表可返回 owner_instance_id、last_heartbeat_at 和 close_reason。实例与租约失效后回收时写入 gateway_instance_lost 和 session.zombie_reclaimed 审计事件。

## Wave 4 Batch 2A 交互终端与录像

审批策略的 `terminal_mode` 可选 `raw_pty`（默认）或 `line_buffered`。会话、WS 票据和真实终端 ready 帧报告最终模式。原始模式支持双向二进制、JSON input、resize、ping 和 close，命令摘要为旁路审计。按行模式校验命令后执行。单机预连接模式下 SSH 连接失败、超时和认证失败分别以 HTTP 502 和 `SSH_CONNECT_FAILED`、`SSH_CONNECT_TIMEOUT`、`SSH_AUTH_FAILED` 返回，均不消费授权。

`GET /api/v1/session-recordings/{recording_id}/cast` 使用原有租户和录像读权限，提供 asciicast v2 输出与尺寸帧。真实 PTY 录像核验失败返回 409，受控与历史录像保留命令重建。录制失败关闭会话。凭据类型限 `password` 与 `private_key`，替换类型时必须同时替换凭据。

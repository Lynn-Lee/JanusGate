# JanusGate API 文档

API 文档由稳定契约和自动导出的 OpenAPI 共同组成：

- 稳定契约：`docs/api-contract.md`
- OpenAPI 生成：`scripts/export-openapi-json.sh`
- 默认输出：`docs/site/openapi.json`
- 静态发布包：`scripts/build-docs-site.sh dist/docs-site`

## Wave 6 后端契约

以下路径均使用 `/api/v1` 前缀。跨租户与不存在的对象返回同样的结果。

### 资产诊断与控制台引导

- `POST /assets/{asset_id}/diagnose`（`assets:test`）固定返回 `network`、`dns`、`port`、`auth`、`permission` 五步，每步含 `status`（ok、warn、fail、skipped）、`duration_ms`、`detail`、`fix_hint`。停用资产与 `test-connection` 一致返回 404。为防范 SSRF，只要目标包含私网或回环地址，控制面就不发起 TCP 连接，`network` 和 `port` 均为 `skipped`。总体状态只取已执行步骤中最严重的结果。`auth` 只读账号校验记录，实际连通性需通过网关或连接器执行账号校验。DNS 3 秒、TCP 5 秒、整体 10 秒超时。
- `GET /console/onboarding/status`（`assets:read`）返回 `has_asset`、`has_account`、`has_permission_or_acl`、`has_session`、`steps`、`completed_count`、`total_steps`、`dismissed`。前四项按当前租户与可见范围计算。`PATCH` 同一路径提交 `{"dismissed": true}` 关闭引导，提交 `{"dismissed": false}` 重置引导。写入需要登录会话和 `assets:read` 权限，按租户和用户保存，返回与 GET 相同的状态结构。

### 批量操作

`POST /admin/assets/batch-delete`、`POST /admin/sessions/batch-close`、`POST /workflows/requests/batch-decision`。请求体为 `ids`（1 至 100）和非空 `reason`（会话最长 200，其余 500）；审批另需 `decision`（approve、reject），可选 `grant_ttl_seconds`。权限与单条接口相同。逐项独立执行，返回 `total`、`succeeded_count`、`failed_count`、`results[{id, ok, status, error}]`，重复 id 只处理一次。整批写一条 high 级审计，含理由与成功、失败 id。

### 租户实体修改

- `PATCH /tenancy/organizations/{organization_id}`、`/tenancy/teams/{team_id}`、`/tenancy/projects/{project_id}` 需要 `tenancy:write`。三者均可更新 `name`、`quotas`、`status`，仅组织可更新 `domain`。省略的字段保留原值。未知字段或无修改项返回 422，重名返回 409。
- `domain` 去除首尾空白后最长 255 个字符。各段以点分隔，每段 1 至 63 个英文字母、数字或连字符，首尾不能为连字符。`quotas` 整体替换，最多 20 项，键长 1 至 64 个字符且不含空白，值为非负整数，例如 `{"users":10,"assets":0}`。`domain` 和 `quotas` 均可传 `null` 清空，未配置时返回 `null`。
- `status` 取值为 `active`、`disabled`、`suspended`、`archived`。设置为非 `active` 时必须提供去除首尾空白后非空的 `audit_reason`，否则返回 422。成功时记录 high 级审计，含变更字段、原状态、新状态及理由。存量团队默认 `active`。团队和项目状态不参与授权判定，配额仅保存和返回。
- `GET /tenancy/check-slug?scope=organization|team|project&slug=`（`tenancy:write`，可附 `organization_id`、`team_id`）返回 `normalized_slug`、`available`、`reason`（INVALID、TAKEN）。slug 即实体 id，全局唯一。
- 创建组织、团队或项目时，控制台仅在预检明确返回 `available: false` 时因预检拒绝提交。预检通过后使用当前 ID 对应的 `normalized_slug`。预检出错、超过 5 秒或缺少有效结果时，控制台提交原始 ID，由创建接口校验。

### 审计筛选与回放元数据

- 操作、活动、文件传输、改密、作业五个日志列表统一支持 `q`、`actor`、`severity`、`result`、`start_time`、`end_time`。
- 命令事件增加 `risk_level`（low、medium、high）与 `blocked`。图形回放 `audit_marks` 增加 `label`、`kind`、`severity`、`summary`。数据库与 Elasticsearch 检索均按同租户录像的协议分析命令，数据库协议使用 SQL 规则。经 `/commands` 上报时被拒绝的命令不落库，只能在审计事件中查到。
- 回放时间轴列表只突出中危、高危和已拦截事件。普通和低危命令的风险等级仍可在进度条标记的弹窗中查看。

## Wave 4 临时授权

创建或发布新版本的 `/api/v1/workflows/approval-policies` 策略时，可设置 `approval_max_uses`。缺省或 null 允许在授权有效期内多次连接，正整数限定成功建连次数。例如为生产资产的 `resource_selector.asset_id` 和管理员账号的 `resource_selector.account_id` 配置 1。签发时取匹配策略中最小的有限次数，策略变更不改写已签发的授权。

`GET /api/v1/workflows/grants/active` 默认只返回有效且未用尽的授权。每项保留 `constraints`，并在顶层返回 `max_uses`、`used_count` 和 `remaining_uses`。上限为 null 或 0 时剩余次数为 null，有限次授权的剩余次数最低为 0。

传入 `include_recent_inactive=true` 后，列表还包含当前用户本人过去 24 小时内用尽（`used`）或到期（`expired`）的授权，不含已撤销授权。旧记录没有用尽时间时按签发时间判断。仅可使用 `active` 授权建连。

SSH、K8s 等在连接器建连后扣次，RDP 和 VNC 在网关返回 ready 时扣次。失败后可重新申请连接票据，票据本身仍为一次性。并发争用最后一次时，仅一个会话进入活动状态。`POST /api/v1/sessions/` 遇到 SSH 建连超时或失败返回 502 和 `SSH_CONNECT_TIMEOUT` 或 `SSH_CONNECT_FAILED`。

SSH 认证失败返回 502 和 `SSH_AUTH_FAILED`。图形通道 ready 后即使下游同步失败，仍保留已消费次数，租约与会话一同关闭。连接抽屉使用授权的 `expires_at` 和剩余次数，图形票据单独标注有效期。单次、最后一次或不足 15 分钟时有提示，过期或耗尽后可重新申请。

## 终端和录像

会话创建、详情、列表及 `POST /api/v1/sessions/{session_id}/ws-ticket` 返回 `terminal_mode`。真实终端 WS 的首个 `ready` 帧也包含该字段。策略可选 `raw_pty` 与 `line_buffered`，详见[拦截边界](connectors-ssh.md)。票据的 `expires_at` 仅用于握手。原始模式使用双向二进制帧，兼容 JSON input，控制帧为 resize、ping、close。观察者只读。

`GET /api/v1/session-recordings/{recording_id}/cast` 向本人及范围内有读取权限的审计员返回 `application/x-asciicast`。首行给出版本 2 和初始列、行，后续各行记录相对秒数、输出 `o` 或尺寸变化 `r` 与内容。封存事件 `session.recording.sealed` 包含 `content_sha256`、`commands_sha256` 和字节数。未完成或完整性检查失败返回 409。读取接口不解析客户端提供的存储地址。

## Wave 4 账号凭据

`GET /api/v1/accounts/vault-capabilities` 需要 `accounts:read`，返回 `vault_provider`（`local` 或 `http`）和 `supports_inline_secret`。两种提供方均支持直接录入。该接口只读取配置，不验证外部 Vault 的实际写权限。

`POST /api/v1/accounts/` 必须提供一项凭据。`PATCH /api/v1/accounts/{id}` 省略凭据时保留原引用。凭据类型仅支持 `password` 和 `private_key`，更改类型需同时提供新凭据或新引用。请只通过 HTTPS 提交凭据。

- `credential_source=inline` 时传入 `credential_secret`，通过 `credential_type=password`（默认）或 `private_key` 指明类型。也可单独使用原有的 `password` 或 `private_key` 字段。SSH 加密私钥可附带 `passphrase`。服务端在内存中解锁后将可用私钥写入 Vault。
- `credential_source=vault_ref` 时必须传入 `secret_id`，不能附带明文凭据或导入口令。
- 旧客户端可省略 `credential_source`。同时提交多种凭据、类型冲突或私钥无效时返回 422。

直接传入的引用保持原值。明文替换会生成新的引用，旧引用可能被共享，需按保留策略另行清理。外部 Vault KV v2 需要新建路径的写权限，写入失败返回 503。若外部写入后数据库提交失败，需核对未关联的 Vault 记录。响应只含引用和凭据类型等元数据。

## Wave 3 设置、作业与个人安全

以下路径均以 `/api/v1` 为前缀。新写接口要求登录会话，API Key 不能执行这些操作。跨租户或非本人资源返回 404。操作审计保留资源标识和动作，不记录凭据或命令输出。

| 请求 | 权限和行为 |
| --- | --- |
| GET `/job-center/executions/{execution_id}` | `automation:read`。详情包含可空的 stdout、stderr、started_at、finished_at 和 exit_code。列表不含输出。 |
| PATCH、DELETE `/job-center/jobs/{job_id}` | `automation:write`。PATCH 接受创建字段的子集。传入 `{"enabled":false}` 后不再调度或手动执行。删除归档定义，不取消已入队作业。 |
| PATCH、DELETE `/job-center/playbooks/{key}` 和 `/job-center/variables/{key}` | `automation:write`。更新会影响后续执行。被引用的条目不能删除，已引用变量集不能改名。 |
| PATCH、DELETE `/webhook-endpoints/{channel_id}` | `webhooks:write`。省略字段保留原值，显式 null 返回 422。通用 WebHook 默认只允许公网 HTTPS。停用会将 pending、failed 转为 dead_letter。规则、订阅或待投递消息仍在引用时禁止删除。 |
| POST `/webhook-endpoints/{channel_id}/test` | `webhooks:write`。测试只对选中渠道创建一条投递，202 返回 delivery_id。停用时返回 409。同一租户的同一渠道 30 秒内重复测试返回 429 `CHANNEL_TEST_RATE_LIMITED`，响应头 `Retry-After` 为 30 秒。 |
| PATCH、DELETE `/notification-subscriptions/{key}` | `notifications:write`。PATCH 接受 status，取值 active 或 disabled。 |
| PATCH、DELETE `/endpoints/{key}` 和 `/endpoint-rules/{key}` | `endpoints:write`。路由规则按租户验证端点、资产和网域，须先删除引用规则才能删除端点。 |
| GET `/auth/sessions`，POST `/auth/sessions/{sid}/revoke` | 仅本人登录会话，先按租户和用户过滤再分页。撤销同时使对应的访问和刷新令牌失效。 |
| GET `/auth/capabilities`，DELETE `/auth/passkeys/{key_id}` | 能力接口公开返回 passkey_enabled，删除仅限当前用户。 |
| GET `/auth/password/policy`，GET、PUT `/governance/preferences` | 密码策略返回当前租户的 min_length。偏好 items 按 key 更新，支持 locale、theme、density、timezone 和原有 page_size。 |
| GET `/ssh-certificates/?limit=20&offset=0&status=issued` | `ssh-certificates:read`。按可见账号和租户过滤，可选状态 issued 或 revoked。limit 为 1 至 200，默认 20。total 为过滤后分页前的记录数。 |

## Wave 5 Batch 1 接口变更

以下路径使用 `/api/v1` 前缀。

- 高危删除（取消收藏除外）、管理员重置密码、角色与绑定、连接授权、ACL、用户组、审批策略与审批流等写入请求必须携带 `reason` 请求头。按 UTF-8 百分号编码，例如 `reason: retire%20host`，解码去除首尾空白后要求 1 至 500 个字符。缺失必填值或校验失败返回 422。已有强终、轮换、吊销证书及工单撤销接口沿用请求体 `reason`，审批决定用 `decision_reason`。理由写入审计事件的 `metadata.reason` 并参与验链，勿填写口令或凭据。
- `PATCH /accounts/{account_id}` 提交 `credential_source`、`credential_secret`、`credential_type`、`secret_id`、`password`、`private_key`、`passphrase`、`status` 或 `use_token_request` 中任一字段，以及 `PATCH /admin/users/{user_id}` 提交 `is_active` 时，必须携带同一 `reason` 头。按字段是否出现判断，即使值未变化也要提供理由。仅更新资料时可省略，若提供则照常校验并记录。
- `GET /assets/` 在租户及有效直接、继承和用户组授权范围内过滤。显式传 `offset=0&limit=25` 获取 `items,total,limit,offset`，单页最多 200 条。省略 offset 沿用 skip 与数组响应。支持 q、protocol、node_id、subtree、ungrouped、label_id、favorite、active、trusted_ssh_ca_id、重复 ids 和 sort（id、name、address、created_at）及 order（asc、desc）。`GET /assets/node-counts` 返回可见资产按直属节点的数量，未分组键为 ungrouped。目录选择器 `GET /asset-nodes/ungrouped-assets` 支持 q、ids、offset、limit 和 exclude_node。
- `POST /auth/login`、`/auth/login-requests` 和 `/auth/passkeys/login/options` 的请求体支持 tenant_id。OIDC、SAML、OAuth2 和 CAS 的 `/auth/{provider}/login-options` 与 `/auth/{provider}/start` 通过查询参数 tenant_id 选择同一租户。省略时使用 default，认证失败不会改用其他租户。
- 口令登录失败时，按全局唯一用户名将审计事件写入用户所属租户，未知用户写入 `default`。请求中声明的租户仅作为 `metadata.claimed_tenant_id` 留存。登录页清理 SSO 回调参数时保留 `tenant_id`、`tenant` 和通过校验的跳转路径。

## Wave 2B 会话、回放与报表

以下路径均使用 `/api/v1` 前缀。新写入接口、票据签发、会话关闭、强制下线、审批决定与账号运维需要登录会话。API Key 不能执行这些操作。跨租户资源返回 404。组织受限时，按授权时的组织记录限制会话可见性，历史记录缺少组织快照时按所属用户的组织判断。

| 请求 | 权限与行为 |
| --- | --- |
| GET `/sessions/{session_id}` | 本人或 `audit:read`、`sessions:manage`。返回发起人、资产、来源 IP、授权及录像编号。仅本人可见连接地址和图形租约编号。 |
| GET `/admin/sessions/` | `audit:read` 或 `sessions:manage`。支持 status（online、history 或具体状态）、protocol、actor、subject_id、asset_id、q。分页用 limit/offset 或 page/page_size，每页 1 至 200 条，page 为 1 至 10,000。直接传入或按页码计算的 offset 均不得超过 1,000,000，超限返回 422。无连接地址。 |
| POST `/sessions/{session_id}/terminate` | `sessions:revoke` 或 `sessions:manage`。reason 去空白后 1 至 200 字。关闭会话与高危审计事件在同一事务提交。已关闭返回 409。 |
| POST `/sessions/{session_id}/ws-ticket` | 本人且有 `sessions:connect`。返回 session_id、ws_ticket、expires_at、mode 和 simulation。30 秒内单次有效，受临时授权有效期限制。 |
| POST `/sessions/graphical-token`、`/sessions/graphical/{lease_id}/ws-ticket` | 首次响应新增 session_id、ws_ticket，保留 lease_id 和 graphical_ticket。两个票据字段指向同一票据。换票仅适用于本人未过期、未使用的租约，并作废旧票。 |
| POST `/session-sharing/sessions/{session_id}/admin-observe` | `sessions:manage`。签发一次性只读票据并记审计，仅收取脱敏字符命令事件。图形旁观尚未接入。 |
| WS `/session-sharing/joins/{join_id}/ws` | 指定参与者通过 POST `/session-sharing/shares/{share_id}/join` 在请求体提交 share_token，一次性换取 join_id 和独立的 ws_ticket。连接首帧消费 ws_ticket。转发前和空闲时每秒从主库复核分享、有效期、加入记录与会话。撤销、过期、离开或普通关闭时以 4409 断开，管理员终止会话时以 4410 断开。 |
| GET `/session-recordings/commands?query=…` | `audit:read` 或 `session-recordings:read`。SQL 与 Elasticsearch 均最多返回 200 条匹配记录，total 表示匹配总数。 |
| GET `/sessions/{session_id}/recordings`、`/session-recordings/{recording_id}` | 会话或录像所有者及有对应管理或审计权限的用户可查看。返回脱敏元数据，不暴露存储地址。 |
| GET `/session-recordings/{recording_id}/cast` | 录像本人或具有 `session-recordings:read`、`sessions:manage`、`audit:read`。返回校验后的 asciicast v2 流，媒体类型为 `application/x-asciicast`。旧版和受控会话从同租户命令事件生成 `mode=commands` 的回放。服务端不会打开用户提交的文件路径。 |
| GET `/audits/events`、`/audits/events/export?format=csv` | `audit:read`。保留 event_type、category、severity，新增 session_id、actor（用户名或用户编号）、q、start_time、end_time、result 和 siem_delivery_status。建议传带时区的 ISO 时间，未指定时区按 UTC 处理。CSV 需登录，导出前记审计，公式前缀以单引号转义。 |
| GET `/audits/reports/trends?days=30` | `audit:read`。1 至 90 个 UTC 日，返回 daily、top_actors、top_assets，排名按高危及严重事件数计算。 |
| POST `/asset-permissions/batch` | `assets:write`。items 包含 1 至 200 个单条授权对象，每条增加 resource_type（asset 或 node）和 resource_id。仅支持 connect。同租户同主体、资源、账号、协议的批内重复项和现有有效授权计入 skipped，不更改已有期限。created 和 ids 仅统计新建项，整批重复提交返回 0 个新建项和空 ids。 |

终端、图形和分享旁观 WebSocket 均在握手前检查 Origin。浏览器来源须与请求 Host（含非默认端口）一致或列在 `CORS_ORIGINS` 中。未附带 Origin 的非浏览器客户端仍需通过原有票据或分享凭证校验。

所有 WebSocket 握手通过后，客户端必须在 5 秒内发送文本首帧 `{"type":"auth","ticket":"<ws_ticket>"}`，随后才能发送业务帧。URL 不携带票据。终端使用 `WS /sessions/{session_id}/terminal/ws`。支持 UTF-8 二进制输入和 JSON 帧。原始模式输出二进制帧，支持跨帧 UTF-8。受控模式使用 `{"type":"input","data":"…"}` 与 output 帧。resize 带整数 cols、rows，ping 带整数 ts，pong 原样返回 ts。close 关闭传输，关闭会话使用本人 close 接口。关闭码 4401 表示票据无效，4403 表示禁止访问，4409 表示已被占用或会话不可用，4410 表示管理员终止，4501 保留给单机预连接通道缺失。图形 WebSocket 使用 `/sessions/graphical/{lease_id}/ws` 的二进制 Guacamole 协议。两类通道均不接收查询字符串中的登录 JWT。

独立网关模式下，SSH/K8s 创建返回 `issued`。网关收到一次性票据并成功建连后才转为 `active` 并扣次。断开后可换新票重连同一有效会话，远端 shell 状态不会保留。兼容路径 `/sessions/{session_id}/terminal`，`/sessions/{session_id}/observe` 只接受观察票。会话详情和管理列表可见 `owner_instance_id`、`last_heartbeat_at` 和 `close_reason`。实例失联回收的原因为 `gateway_instance_lost`，对应审计事件为 `session.zombie_reclaimed`。

## Wave 2A 管理与连接接口

| 请求 | 权限与行为 |
| --- | --- |
| GET `/api/v1/admin/assets/`、`/api/v1/admin/assets/{asset_id}` | `assets:write`。按租户读取，无需个人 connect 授权。列表支持 q、zone_id、node_id、grouped、offset、limit（最大 200），返回 items、total、offset 和 limit。详情含 node_id、platform、connect_protocols、labels，证书仅返回 has_server_ca。 |
| GET `/api/v1/assets/{asset_id}/connectable-accounts` | `assets:read` 和资产连接授权。items 仅含匹配当前主体、资产、协议和策略的活跃账号摘要。连接时使用 account_id。 |
| POST `/api/v1/assets/platforms`、PATCH、DELETE `/api/v1/assets/platforms/{platform_id}` | 需 `assets:write` 和启用中的超级管理员身份，租户管理员单凭写权限会收到 403 SUPER_ADMIN_REQUIRED。可改 name、category、is_active 和 protocols（JSON 数组字符串）。重名返回 409 PLATFORM_EXISTS。任一租户有启用资产引用时，停用或改协议（含顺序）返回 409 PLATFORM_IN_USE。删除时有任何引用返回 400 PLATFORM_IN_USE。 |
| POST `/api/v1/admin/users/` | `users:manage`。本地用户字段为 username、password、display_name、email 和 is_active。用户名全局唯一，非空邮箱在租户内检查重复。 |
| PATCH、DELETE `/api/v1/admin/users/{user_id}` | `users:manage`。可改 display_name、email、is_active。禁止自停用、自删除或移除最后一个启用的超管。越租户返回 404。 |
| POST `/api/v1/admin/users/{user_id}/reset-password`、`/api/v1/admin/users/{user_id}/mfa/reset` | `users:manage`。两者均须提供 `reason` 请求头。重置本地口令传 new_password，重置 MFA 无需请求体。后者保留安全密钥，单独清除密钥需要 `security-keys:manage`。 |

上述五个用户写接口要求 JWT 登录会话，API Key 返回 403。重复邮箱返回 409 EMAIL_EXISTS。用户和平台写操作在提交后记录操作审计，`user.delete` 在 `resource_name` 中保留用户名，不记录口令和验证密钥。管理写入拒绝另记应用日志，仅含操作、状态码和错误码。使用停用平台创建或重新启用资产返回 400 PLATFORM_DISABLED。删除受外键保护的资产返回 409 ASSET_IN_USE。个人资产接口仍按有效连接授权过滤，管理端读取不产生连接授权。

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

- Auth：`/api/v1/auth/login`、refresh（`POST /api/v1/auth/token/refresh`，JSON body，见下节「令牌刷新与轮换」）、MFA（2FA 挑战票据先验码后消费，见下节「2FA 挑战票据：先验码后消费（B-5）」）、当前用户和 API key（创建 `POST /api/v1/auth/apikeys`、列表 `GET /api/v1/auth/apikeys`、吊销 `DELETE /api/v1/auth/apikeys/{key_id}`）。API Key 鉴权见下节。
- Auth sources：`/api/v1/auth/oidc/*`、`/api/v1/auth/oauth2/*`、`/api/v1/auth/radius/*`、`/api/v1/auth/cas/*`、`/api/v1/auth/saml/*` 与 `/api/v1/auth/passkeys/*`。OIDC 与 OAuth2 使用 PKCE/state 和一次性登录 ticket，只绑定已有用户。RADIUS、CAS、SAML2 与通行密钥同样不自动开户。Client Secret、RADIUS 共享密钥和断言原文不在响应中返回。设置接口校验失败只返回白名单错误文本或异常类名；start 和回调失败仍是「无法登录」。双因素、改密，以及工作流、RBAC、治理、资产协议、RADIUS、通行密钥、SSH 证书和命令检索的 `detail` / `message` 同样只留白名单或类名。安全密钥审计 metadata 的 `reason` 使用同一规则。邮件与短信验证码只存 HMAC 摘要。
- Assets：`/api/v1/assets/`、平台列表和受控连接测试。`POST /api/v1/assets/test-connection?asset_id=` 只在调用者租户作用域内解析资产（B-7，见下节「租户与接口权限修复（B-7）」）。`PUT /api/v1/assets/{asset_id}/favorite` 与 `DELETE /api/v1/assets/{asset_id}/favorite` 幂等收藏或取消；`GET /api/v1/assets/?favorite=true` 只返回当前用户仍有 connect 授权的收藏，每一项带 `is_favorite`。无授权和跨租户返回 404「资产不存在」。收藏不创建 AssetPermission。
- Users directory：`GET /api/v1/users/` 租户用户目录，仅管理/配置权限可访问并分页（B-7，见下节「租户与接口权限修复（B-7）」）。
- Zones：`/api/v1/zones/` 与 `gateway-candidates`。详见[网域与网关](zones.md)。
- Sessions：`/api/v1/sessions/`、connection token、`POST /api/v1/sessions/graphical-token`、图形 WebSocket、会话创建与关闭。详见[图形通道](connectors-graphical.md)。
- Connectors：`POST /api/v1/connectors/enrollment-tokens`（管理端签发一次性 enrollment token）、`POST /api/v1/connectors/enroll`（连接器凭 token 注册，无需管理 JWT）、`GET /api/v1/connectors/`、`POST /api/v1/connectors/{id}/heartbeat`、`POST /api/v1/connectors/{id}/rotate-key`。C-6 起免 token 直建路径已移除，详见下节「连接器信任模型（C-6）」与[连接器信任模型](connectors-trust.md)。
- Workflow/JIT：`/api/v1/workflows/requests`、审批、拒绝、撤销和 active grants。
- Accounts：`/api/v1/accounts/`、账号轮换、网关账号校验、封存备份与 `POST /api/v1/accounts/{account_id}/backups/{backup_id}/restore`。恢复只返回新的 `secret_id`。详见[账号自动化](account-automation.md)。
- Tenancy：`/api/v1/tenancy/organizations`、teams、projects。
- SSH CA：`/api/v1/ssh-certificate-authorities/`、trust bundle 和 `/api/v1/ssh-certificates/`。
- Audit：`/api/v1/audits/events`、`/operate-logs`、`/activity-logs`、`/password-changes`、`/job-logs`、`/login-sessions`、`/reports/summary`、`/reports/compliance`（均为只读列表/报表）。资产增删改、账号增改和发起轮换写 `operate`；自助改密与 `credential.rotate` 写 `password_change`；playbook / adhoc 终态写 `job`；登录成功/失败、登出、强制下线和 refresh 重用（`auth.refresh.reused`）写 `activity`。B-6 起通用审计写接口（`POST /events`、`POST /operate-logs`、`POST /activity-logs`）已移除，审计仅由服务端钩子写入，见下节「审计写入收口与 SIEM 投递状态（B-6）」。活动日志按 `sequence_number` 降序分页；登录会话按签发时间倒序分页。其它分类列表和合规报表仍升序。`POST /api/v1/auth/logout` 吊销当前登录会话（过期 access 也可登出，见下节「登出与会话吊销」）。`POST /api/v1/audits/login-sessions/{sid}/revoke` 仅 `sessions:revoke`（仅 system_admin 持有）。摘要和 metadata 不含口令或密钥。详见[审计类型](audit-types.md)。
- Automation：`/api/v1/automation/jobs/asset-scans`、credential rotations、playbooks 和 job runs。
- Account automation：`/api/v1/automation/jobs/account-verifies`、`account-pushes`、`account-checks`、`account-change-secrets`、`account-removes`、`account-gathers`；队列只携带账号/资产 ID，远端失败 fail-closed。
- Admin：`/api/v1/admin/users/` 管理员用户目录（`users:manage`，仅 system_admin 持有）。原 `license-summary`/`license-config` 商业授权端点已随 E-6b 下线（404），见[许可合规与待决策事项](license-compliance.md)。
- Governance：`/api/v1/governance/labels/`（含 E-5c 多资源类型绑定 `PUT /labels/{label_id}/bindings/{resource_type}`，支持 asset/account/session）、`/settings`、`/preferences`、`/leak-passwords`、`/reports`（含 E-5b 自定义 SQL 报表 `POST /reports/sql`、`PATCH/DELETE /reports/{report_id}`、`POST /reports/run`）；详见[平台治理](platform-governance.md)「资源标签」与「自定义 SQL 报表（E-5b）」。本地密码历史见同页「本地密码历史」。
- RBAC：`/api/v1/rbac/` 角色、绑定、对象权限与 `GET /api/v1/rbac/effective`。权限变更即时生效，见下节「权限即时生效（B-3）」。详见[RBAC 角色与权限](rbac.md)。
- ACL：命令过滤、数据脱敏，以及登录、资产登录、连接方式 overlay。判定进入 PolicyDecisionService。SSH/K8s/PTY/DB 在执行前调用。命令过滤（B-4）：输入规范化后逐段判定，高危命令无 ACL 命中默认拒绝（`COMMAND_HIGH_RISK_DEFAULT_DENY`），空/畸形/超长输入 fail-closed；显式 `accept` ACL 是白名单出口。它是纵深防御而非强安全边界。详见[命令过滤 ACL](acl-command-filter.md)。
- Asset tree / AssetPermission：`/api/v1/asset-nodes/`、`/api/v1/asset-nodes/{node_id}/assets`、`/api/v1/asset-nodes/{node_id}/permissions`、`/api/v1/asset-permissions/by-asset/{asset_id}` 和 `/api/v1/asset-permissions/{permission_id}`；详见[资产树与 AssetPermission](asset-tree-authorization.md)。
- Notification channels：`/api/v1/webhook-endpoints/`、`/api/v1/notification-rules/`、`/api/v1/notification-subscriptions/`、`/api/v1/notification-events/`、`/api/v1/notification-deliveries/` 与 `/api/v1/in-app-messages/`；详见[通知渠道](notification-channels.md)。
- Notification templates & delivery report（E-5a）：`/api/v1/notification-templates/`（CRUD/启停）、`/api/v1/notification-templates/preview`（白名单变量渲染预览）与 `/api/v1/notification-deliveries/report`（统计/筛选分页报表）；权限 `notifications:read` / `notifications:write`，旧投递列表契约不变，详见[通知渠道](notification-channels.md)。
- Session sharing / endpoint routing：`/api/v1/session-sharing/*`、`/api/v1/endpoints/` 与 `/api/v1/endpoint-rules/`；分享控制面和端点规则均按租户隔离，连接材料不出现在响应。
- Command search：默认数据库全文检索，也可通过 `COMMAND_SEARCH_BACKEND=elasticsearch` 接入 HTTPS Elasticsearch/OpenSearch 搜索后端；租户 filter 和 fail-closed 语义固定。

## 令牌刷新与轮换

`POST /api/v1/auth/token/refresh` 的凭据有两种来源（C-7，详见[认证安全](auth-security.md)）：

- **非浏览器 API 客户端**：JSON body 携带 refresh token（B-1 契约保持）：

```json
{ "refresh_token": "<refresh_token>" }
```

- **浏览器前端**：body 可省略（或 `{}`），凭据是登录/刷新时写入的 HttpOnly cookie `janusgate_refresh`（Path=/api/v1/auth，SameSite=Strict，生产 Secure）。请求需 `credentials: 'include'` 且 Content-Type 为 application/json（cookie 路径拒绝携带非 JSON Content-Type 的请求，拦截跨站表单/带 body 的 no-cors 伪造；无 body 的 no-cors POST 不带 Content-Type，跨站拦截依赖 SameSite=Strict）。

- **query 参数不再是有效凭据**：query 里的 `refresh_token` 永不参与认证；body 与 cookie 都没有凭据时返回 401，不签发任何令牌。旧集成必须改为 POST JSON body 或 cookie。
- **轮换**：每次成功刷新签发一对新的 access/refresh（沿用同一 `sid`，登录会话续期到新 refresh 的寿命），旧 refresh 的 `jti` 立即被原子拉黑（`jwt:blacklist:{jti}`，`SET NX`，TTL 与 refresh 寿命相同），旧 refresh 随即失效。客户端必须保存每次响应里的新 `refresh_token`，不能重复使用旧的。
- **重用检测**：已轮换/已拉黑的旧 refresh 再次使用返回统一 401「refresh_token 无效或已过期」（不泄露细节），并吊销该 `sid` 的整个令牌族——该会话已签发的所有 access 与 refresh 一并失效（沿用 `jwt:revoked-sid:{sid}` 机制），同时写 `auth.refresh.reused` 活动审计（不含令牌原文）。并发两次使用同一 refresh 时由 `SET NX` 原子判定，只有一个请求能成功，另一个按重用处理。
- **fail-closed**：Redis 读或写失败（黑名单检查、会话续期/补登记、原子拉黑）时本次刷新返回 401，不签发新令牌。
- 登出（`POST /api/v1/auth/logout`）与管理员强制下线（`POST /api/v1/audits/login-sessions/{sid}/revoke`）按 `sid` 吊销，覆盖轮换后新签发的 refresh。
- 口令变更与安全密钥登记的截止线语义不变：早于截止线的 refresh 一律 401。
- **前端已接入（B-2）**（C-7 改 cookie）：控制台请求返回 401 时自动以 HttpOnly cookie 调用本接口（`credentials: 'include'`、空 JSON body），成功后把新 access token 存入内存并重试原请求一次；refresh token 由后端重写 cookie，前端不读取也不保存。并发 401 共享同一次刷新（single-flight），避免良性并发刷新触发重用检测吊销整个令牌族。登录、2FA、SSO 换票、安全密钥/通行密钥登录、refresh 与 logout 自身的 401 不触发刷新。刷新失败时清理内存会话并回到登录页，不会递归刷新。页面加载时先尝试一次 cookie 刷新恢复会话（restoring 期间不跳登录页）。access token 只存内存，令牌不落 localStorage/sessionStorage（基线 S-08 已收口，评审见[认证安全](auth-security.md)）。
- **失败清 cookie**：refresh 任何 ≥400 响应（含 401/422/503）都由服务端统一清除 refresh cookie（Max-Age=0），避免残留可续期凭据。

## JWT 密钥环轮换

默认用 `SECRET_KEY` 签发不带 `kid` 的令牌。需要轮换时设置：

- `JWT_SIGNING_KEYS`：`kid:secret,kid2:secret2`，密钥至少 32 字符。
- `JWT_ACTIVE_KID`：签发使用的 kid，必须在密钥环内。
- `JWT_ACCEPT_LEGACY_TOKENS`：默认 true，仍接受无 `kid` 的旧令牌。

轮换步骤：先在所有副本的密钥环中加入新密钥，再切换 `JWT_ACTIVE_KID`，待旧 refresh token 全部过期（`REFRESH_TOKEN_EXPIRE_DAYS`）后移除旧密钥。移除后其签发的令牌立即失效。首次启用后，等同样时长再把 `JWT_ACCEPT_LEGACY_TOKENS` 设为 false，否则持有 `SECRET_KEY` 仍可签出有效令牌。这些变量需自行注入部署环境，现有 Compose 与 Helm 模板未透传。

## 会话状态监听

终端、原生 SSH、图形通道和会话分享在关闭、终止、撤销提交后经观察 broker 收到通知并立即复查（多副本用 Redis pub/sub）。丢失通知时由兜底轮询发现，间隔 `SESSION_STATUS_POLL_INTERVAL_SECONDS`（默认 20 秒，最大 60）。订阅不可用时退回 1 秒轮询。绕过应用直接改库的撤销最多延迟一个兜底间隔。

## 登出与会话吊销

`POST /api/v1/auth/logout` 吊销当前登录会话：该 `sid` 的 access 与 refresh 一并失效（沿用 `jwt:revoked-sid:{sid}`），覆盖轮换后新签发的 refresh。

- **过期 access 也能登出（B-2）**：接口仍校验 JWT 签名、算法、令牌类型（access）与用户 active 状态，只放宽过期（exp）检查。access 过期的已登录用户仍能吊销自己的 `sid`，不再因 401 留下未吊销的会话。口令变更与安全密钥登记的截止线不阻断登出：效果只是吊销调用方自己的会话。
- **不可伪造/越权**：`sid` 取自签名令牌；Redis 会话记录还在时额外校验记录里的用户与租户和令牌用户一致，不匹配返回 401。伪造签名、无凭证、非 access 类型（refresh/MFA 票据）、已拉黑或已吊销会话、停用用户都返回 401，不泄露细节。会话记录已随 TTL 消失时，签名本身证明 `sid` 属于该用户，登出补写吊销键。
- 没有 `sid` 的旧令牌无法按会话吊销，仍返回 204；API Key 无 `sid`，是安全空操作。Redis 读失败返回 401，吊销写失败返回 503「暂时无法登出」。
- **前端行为（B-2，C-7 改 cookie）**：登出携带内存中的 access（即使已过期）调用本接口；无论后端成功、失败还是网络异常，都清理内存会话并回到登录页。并发登出去重为一次后端请求。
- **清 cookie（C-7）**：logout 的所有响应（204/401/503）都清除 refresh cookie；Redis 吊销失败返回 503 时 cookie 同样被清，浏览器侧会话结束，需重新登录。
- 无破坏迁移：请求/响应契约不变（无 body，204/401/503），只放宽对过期 access 的接受；旧客户端不受影响。

## 2FA 挑战票据：先验码后消费（B-5）

`POST /api/v1/auth/login` 在需要二次验证时返回 `two_fa_token`（MFA 挑战票据，有效期 5 分钟）与 `mfa_method`；`POST /api/v1/auth/login/2fa` 用票据加验证码换取会话令牌。B-5 起票据生命周期为**先验证码，验码成功后才原子消费票据**：

- **错误验证码不消费票据**：验证码错误返回 400（TOTP 为「TOTP 验证码错误」，短信/邮件为「验证码错误」），票据在有效期内仍可重试，不再因一次输错被迫重新输入口令。重试仍受登录限流约束：验证码错误计入用户名失败桶（默认 5 次/分钟），每次尝试计入 IP 桶（默认 30 次/分钟），超限返回 429。
- **一次性原子消费**：验码成功后以 `SET mfa:challenge:consumed:{jti} 1 NX EX=300` 原子消费票据。同一票据加正确码并发提交时只有一个请求能签发令牌，其余在原子消费处被拒；已消费票据再次提交返回统一 401「2FA 凭证无效或已过期」。消费标记 TTL 覆盖票据剩余寿命。
- **各方法的验证码语义**：邮件/短信验证码本身是一次性的——验码成功即从 Redis 删除（只存 HMAC 摘要），同一验证码不能二次使用；错误验证码不删除已发验证码。TOTP 码按时间窗校验、本身不消费，票据的一次性由原子消费保证；同一 TOTP 码在时间窗内配**不同票据**（每次口令登录各签发一张）仍可各自使用，TOTP 全局防重放属后续 backlog（基线 S-12），不在 B-5 范围。
- **拒绝不泄露细节**：过期、伪造签名、非 MFA 类型、缺 `jti`、已消费的票据统一 401；用户不存在/停用返回 401「用户不存在或已被禁用」；已登记安全密钥的用户或 `mfa_method=security_key` 的票据走本接口一律 401「无法登录」（安全密钥断言走 `/auth/security-keys/login`，其本来就是先验断言后消费票据）。票据 `sub` 决定校验哪个用户的验证码，拿他人票据配自己的码（或反之）都按验证码错误拒绝。
- **fail-closed**：票据预检或原子消费时 Redis 读写失败返回 401，不签发令牌；邮件/短信验码过程中 Redis 故障返回 503「暂时无法登录」。预检只用于尽早拒绝已消费票据、避免重放请求白白烧掉一次性邮件/短信验证码，不是安全边界——预检与消费之间的并发窗口由原子消费兜底。
- **消费时点**：票据在验码成功后、登录 ACL 判定前消费。ACL 拒绝（403）或后续签发失败（如会话登记 Redis 故障 503）时票据已消费，需重新口令登录获取新票据。验证码错误则不消费。
- **已知边界**：邮件/短信验证码的消费是「读摘要-比对-删除」三步，非单命令原子；同一验证码配两张不同有效的票据并发提交时，理论上两个请求都能通过验码（各自票据仍只消费一次）。利用前提是攻击者已两次通过口令第一因子并截获验证码，属既有行为，原子化（Lua 比对并删除）列入后续任务。
- 请求/响应契约不变（`Login2FARequest`/`TokenResponse`，400/401/429/503），OpenAPI 仅更新本接口描述；审计语义不变——验证码失败写 `auth.login.failed`（不记验证码），成功写 `auth.login.succeeded`。

## 权限即时生效（B-3）

JWT 权限快照不再固定等 30 分钟过期才更新。每枚 access/refresh 令牌携带权限版本声明 `perm_ver`，对应用户行的 `users.permissions_version`：

- **变更即递增**：角色绑定增删、角色权限/菜单变更、角色对象权限新增、用户组成员增删/替换、用户组启用/停用、用户组角色替换、用户组删除，以及登录/API Key 路径补挂内置角色绑定，都在同一数据库事务内为受影响用户原子递增 `permissions_version`。事务回滚时变更与版本一起回滚。
- **认证即校验**：每次 JWT 认证把令牌 `perm_ver` 与用户行当前版本比对。一致时沿用签发时的快照（版本一致即代表签发后没有权限变更）；不一致（含缺失/非法声明的升级前旧令牌）时服务端用与登录/API Key 相同的 `RbacResolver` 实时重解析当前权限。**授予与收回都在下一次请求生效**，高权限收回立即 403，不会静默沿用旧快照。
- **不产生额外 401**：版本不一致走服务端重解析而不是拒绝，因此不会触发前端 B-2 的自动刷新，也不会把用户登出；权限被收回的用户在受保护接口上得到的是 403。refresh 成功时重新解析权限并携带最新版本，新令牌回到快照快路径，不存在刷新循环。
- **性能**：版本比对复用认证本就读取的用户行，正常请求零额外查询；只有权限刚变更的用户在令牌刷新/过期前多几次解析查询。不引入新的 Redis 键或缓存，无 TTL/失效传播问题；Redis 不可用时沿用既有黑名单检查的 fail-closed 401，语义不变。
- **多副本**：版本与权限都从数据库读取，副本间无缓存一致性问题。配置 `DATABASE_READ_REPLICA_URL` 时，版本与 `is_active` 走同一读路径，即时性受复制延迟约束（与既有停用检查同口径）；强一致场景可不配读副本。
- **运维注意**：绕过 API 直接改数据库的角色/绑定/成员数据时，必须同时递增受影响用户的 `permissions_version`（SQL 示例见[管理员手册](admin.md)「权限即时生效」），否则旧快照要等令牌刷新才更新。用户停用/启用仍由每请求的 `is_active` 检查即时拒绝，不依赖版本。
- API Key 路径本来就是实时解析，语义不变；登出、refresh 轮换/重用检测、口令与安全密钥截止线语义均不受影响。

## 审计写入收口与 SIEM 投递状态（B-6）

- **通用审计写接口已移除**：`POST /api/v1/audits/events`、`POST /api/v1/audits/operate-logs`、`POST /api/v1/audits/activity-logs` 不再存在（请求返回 405/404），也不提供等价替代写入口。审计事件只能由服务端内部钩子/内部服务写入（`AuditService.create_event`、`record_typed_event`、`record_file_transfer`、`record_password_change`、`record_job_log` 等），所有 GET 列表与报表接口保留。
- **连接器文件传输入库保持可用**：`POST /api/v1/connectors/{connector_id}/file-transfers` 只接受受约束的 `FileTransferIngest` 字段（会话/资产/账号/路径/方向/字节数/sha256/状态/错误码），审计 metadata 全部由服务端构造，不接受调用方自带 metadata；跨租户或非 active 连接器 404。
- **`audit:write` 语义收窄**：不再对应任意审计事件写入；仍用于报表目录创建（`POST /api/v1/governance/reports`）等既有语义。读审计仍要 `audit:read`，强制下线仅 `sessions:revoke`（E-4b 起 `admin` 不再作通配，见 [RBAC](rbac.md)「admin 通配符收敛」）。
- **SIEM 投递边界仍是桩**：默认未配置时当前事件不会离开本系统。未配置真实投递时事件 `siem_delivery_status` 为 `not_configured`（未投递/未配置），`siem_delivery_error` 为 null、不写重试时间、投递尝试为 0。原 `force_siem_failure` 测试钩子已移除，审计 metadata 不再影响投递行为。C-3 起投递经 outbox 异步解耦（见下节），真实远端 SIEM 端点尚未实现与验收（后续独立任务，不在 C-5 实现；C-5 已落地生产配置护栏与 outbox 事务外投递），见[审计类型](audit-types.md)与[运维手册](runbooks.md)。

## 审计账本加固与异步投递（C-3）

- **响应新增字段**：`AuditEvent` 增加 `hash_algorithm`（`hmac-sha256` 新链 / `sha256` 存量 legacy 链），标识该行链哈希算法；校验按该字段分派，存量链不被误判篡改。`SiemDeliveryStatus` 枚举新增 `dead_letter`（超过最大投递尝试次数，不再自动重试）。GET 列表与报表既有字段不变。
- **HMAC 链**：新事件 `event_hash` 用独立密钥 `AUDIT_CHAIN_HMAC_SECRET` 做 HMAC-SHA256（不复用 `SECRET_KEY`；生产缺省/弱值启动失败）。`siem_delivery_*` 与 `hash_algorithm` 不参与哈希载荷，投递状态/重试变化不破坏链。
- **异步投递语义**：审计创建在写事务内只落库——注入已配置投递客户端时事件为 `pending`（尝试 0），**创建接口不触发任何外部投递**；独立 worker 循环异步投递，成功 `delivered`、失败 `failed`（稳定码 + 重试时间）、超限 `dead_letter`。内置桩未配置时仍为 `not_configured`（尝试 0、无错误、无重试时间）。投递 at-least-once，接收方按事件 id 去重。
- **链头锚定与校验**：每租户默认每条事件同事务写锚定检查点（`audit_chain_anchors`），删尾/回滚/重写可被发现。运维只读校验：`python -m app.cli verify-audit-chain --tenant-id <id>`，输出只含计数、稳定问题码与 ID，一致退出码 0、异常退出码 1。
- **首条并发**：空租户并发首写经唯一约束冲突限次重试，全部成功且链完整；重试耗尽抛稳定码 `AUDIT_CHAIN_APPEND_CONFLICT`（未写入、不破坏链），审计写入失败不把业务变成 500 的既有语义保持。
- 迁移 `c3v1a2b3c4d5`（接在 `b7v1a2b3c4d5` 后）：`audit_events.hash_algorithm` + `audit_chain_anchors` 表。配置、密钥轮换与死信处置见[管理员手册](admin.md)「审计账本加固（C-3）」与[运维手册](runbooks.md)「审计链校验与 SIEM outbox 运维（C-3）」。

## 字段加密 fail-closed 语义（C-4）

- **契约不变**：C-4 不新增/删除路径，也不新增响应字段——加密与解密只在服务端发生，TOTP 种子、OIDC/OAuth2 Client Secret、RADIUS 共享密钥与通知渠道凭据永不出现在响应、审计或 OpenAPI 输出中。密文格式为 `v1:<key_id>:<base64url(nonce||ciphertext)>`（AES-256-GCM），`docs/site/openapi.json` 与 C-3 后逐字节一致。
- **失败不再静默**：字段密文无法解密时服务端抛 `FieldDecryptionError`（消息只有稳定码），不再把密文当明文返回。对外仍是各调用点既有的失败口径，不新增 HTTP 状态码：
  - TOTP：`POST /api/v1/auth/login/2fa` 与 `/auth/2fa/*` 按验证码错误拒绝（启用/停用 TOTP 报「TOTP 验证码错误」），不会用密文当种子放行。
  - RADIUS 回落：`POST /api/v1/auth/login` 返回 401「用户名或密码错误」，且不向 RADIUS 服务器发包。
  - OIDC：`GET /api/v1/auth/oidc/callback` 失败重定向（`error=无法登录`），服务端记 `OIDC_CLIENT_SECRET_UNDECRYPTABLE`，不向 IdP token 端点换票。
  - OAuth2：`GET /api/v1/auth/oauth2/start` 与 `/callback` 失败重定向，服务端记 `OAUTH2_CLIENT_SECRET_UNDECRYPTABLE`。
  - 邮件/短信 MFA：投递按 `EMAIL_MFA_CHANNEL_UNAVAILABLE` / `SMS_MFA_CHANNEL_UNAVAILABLE` 失败，不外呼、不留下可用验证码。
  - 通知渠道：投递失败记 `CHANNEL_CREDENTIAL_UNDECRYPTABLE`，`notification_deliveries.last_error` 只留该稳定码，按既有重试/死信处置。
- **内部稳定码**（只进脱敏日志与运维输出，不作为 HTTP `detail` 回显）：`FIELD_CIPHERTEXT_MALFORMED`、`FIELD_KEY_UNKNOWN`、`FIELD_DECRYPTION_FAILED`、`FIELD_LEGACY_DECRYPTION_DISABLED`；启动期配置校验失败为 `FIELD_ENCRYPTION_KEYRING_INVALID` / `FIELD_ENCRYPTION_KEY_INVALID` / `FIELD_ENCRYPTION_KEY_WEAK` / `FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY` / `FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN`。
- **存量兼容**：无前缀 legacy 密文在过渡期（`FIELD_ENCRYPTION_LEGACY_ENABLED=true`，默认）仍可读，升级不会让既有登录与通知失效。密钥环由 `FIELD_ENCRYPTION_KEYS`（`key_id=32字节密钥材料`）配置，新密文用 `FIELD_ENCRYPTION_ACTIVE_KEY_ID` 指定的 key，均独立于 `SECRET_KEY`。密钥配置、轮换步骤与旧密钥废除前置条件见[管理员手册](admin.md)「字段加密密钥与 fail-closed（C-4）」与[运维手册](runbooks.md)「字段加密密钥轮换与存量重加密（C-4）」。

## 租户与接口权限修复（B-7）

- **连接测试租户边界**：`POST /api/v1/assets/test-connection?asset_id=` 仍要求 `assets:test` 权限，但资产按调用者租户作用域解析（与资产列表同一 `scoped_select` 口径，管理员也只在本租户范围内）。跨租户、不存在、停用的 `asset_id` 统一返回 404「资产不存在」，不发起任何探测，也不泄露其他租户资产是否存在。显式 `address` 路径语义不变：必须命中 `ASSET_TEST_CONNECTION_ALLOWLIST`，否则 400；SSRF 私网拦截与白名单错误语义不变。
- **用户目录权限收紧**：`GET /api/v1/users/` 不再允许默认 `assets:read`（及空权限）访问。仅以下管理/配置权限可列出目录：`acl:read`（LoginACL 面板）、`rbac:read` / `rbac:manage`（用户组面板）、`workflow:admin`（工单审批面板）、`webhooks:read` / `webhooks:write`、`notifications:read` / `notifications:write`（通知订阅面板）、`assets:write`（资产授权面板）；system_admin 经显式完整权限集合命中，legacy `admin` 已在边界展开。未授权统一 404 `USERS_NOT_FOUND`（沿用既有隐藏语义）。只返回本租户活跃用户，不含密码哈希。
- **用户目录分页**：`limit` 默认 50、范围 1..200，`offset` 默认 0、≥0；响应为 `items` / `total` / `limit` / `offset`，按 `username asc, id asc` 稳定排序。控制台目录选择器（UserSelect、LoginACL 面板、资产授权面板）按 `limit=200` 逐页拉全目录，分页后不会漏用户；只读 `assets:read` 用户在「谁能连」里看到的用户主体回退为主体 id，不再解析同事用户名。
- **secret_records 租户隔离**：`secret_records` 增加 `tenant_id`（String(64) NOT NULL 带索引，迁移 `b7v1a2b3c4d5`，接在 `b3v1a2b3c4d5` 后）。信封加密存储与 provider 的创建/读取/解包/轮换/撤销全部强制同租户：跨租户用已知 `secret_id` 读取/轮换/撤销/覆盖统一按 `SECRET_NOT_FOUND` 处理，不泄露其他租户记录；缺租户上下文 fail-closed（`SECRET_TENANT_REQUIRED`）。会话解析、账号作业 worker、备份恢复与 SSH CA 签名路径都传入请求/账号所属租户。外部 Vault HTTP（`VAULT_PROVIDER=http`）的 secret 路径不变，其租户隔离由部署侧 mount/path 前缀与令牌策略承担。迁移 backfill 与升级说明见[管理员手册](admin.md)「租户与接口权限修复（B-7）」与[安装手册](install.md)。

## API Key 鉴权

除 JWT（`Authorization: Bearer <access_token>`）外，受保护接口也接受 API Key 请求头：

```
X-API-Key: <key_id>:<secret>
```

- `key_id` 与 `secret` 来自 `POST /api/v1/auth/apikeys` 的一次性响应。服务端只存 `secret` 的 SHA-256 哈希，创建后不再回显明文；`GET /api/v1/auth/apikeys` 只列自己的 key（不含 secret/哈希），`DELETE /api/v1/auth/apikeys/{key_id}` 吊销自己的 key（他人/不存在 404）。
- 认证成功后按 key 属主加载用户与租户上下文，权限实时按 RBAC 解析（与登录同一解析器，角色变更即时生效）。返回的 `permissions` 与 JWT 登录一致；API Key 路径不携带 `sid`。
- API Key 不受登录 ACL、JWT 黑名单、口令变更与安全密钥登记截止线影响；吊销（`is_active=false`）与停用用户立即拒绝。当前模型无过期时间字段，key 长期有效直到吊销。
- **能力边界（重要）**：API Key 只能调用普通业务 API（如 `/auth/me`、资产、会话等），**不能管理登录凭据**。以下自服务路由仅接受 JWT 登录会话，API Key 访问返回 `403`：API Key 创建/列表/吊销（`/auth/apikeys*`）、TOTP（`/auth/2fa/*`）、短信/邮件 MFA（`/auth/sms-mfa/*`、`/auth/email-mfa/*`）、安全密钥（`/auth/security-keys/*`，含 step-up/登记/删除）、通行密钥管理（`/auth/passkeys/`、`/auth/passkeys/register*`）、改密（`/auth/password/change`）。这是为了防止泄露的 API Key 铸造新 key、启用攻击者自有第二因子或登记/删除安全密钥来持久化接管账号。管理这些凭据请用浏览器登录会话。`/auth/logout` 对 API Key 是安全空操作（API Key 无 `sid`，不吊销任何会话）。
- **严格 Authorization 语义**：只要请求带了 `Authorization` 头（哪怕 `Basic`、空 `Bearer`、畸形或纯空白），就只走 JWT 路径，绝不回退 API Key；非可用 Bearer 直接 401。只有完全不带 `Authorization` 头时才允许 `X-API-Key`。两个凭证头都缺失返回 401。无效/格式错误/已吊销/停用用户的 key 返回 401，权限不足返回 403。
- secret 与哈希不出现在日志、响应或审计中。校验用恒定时间比较。`last_used_at` 按 60 秒窗口节流写入（窗口内重复认证不产生写事务）；API Key 认证目前没有独立的失败次数限流，应用当前也没有全局限流兜底（当前 HTTP 中间件不包含任何限流器，C-9 已移除未接线的全局限流死配置）。失败限流是后续任务，见任务书 §3.5 A-4 未做项；在此之前请妥善保管 key，泄露立即吊销。

## 连接器信任模型（C-6）

- **签发**：`POST /api/v1/connectors/enrollment-tokens`（`connectors:write`，按调用者租户）。请求可选绑定 `connector_name`/`environment`/`public_key_fingerprint`/`mtls_certificate_fingerprint`/`attestation_nonce`/`attestation_digest` 与 `ttl_seconds`（默认 900，范围 60–86400，越界 422）。attestation nonce/digest 必须成对（否则 400 `INVALID_CONNECTOR_ATTESTATION_BINDING`）；公钥/mTLS 指纹须带 `sha256:` 前缀。响应 201 **一次性**返回明文 `enrollment_token`（前缀 `jge_`）与 id/expires_at/created_at/ttl/绑定布尔；DB 只存 SHA-256 摘要，后续管理接口不再返回明文。
- **注册**：`POST /api/v1/connectors/enroll`，以 `enrollment_token` 为凭证，**不需要管理 JWT**，租户取自 token 记录。提交 name/environment/public_key_fingerprint/capabilities 及 token 绑定字段。成功 201 返回 `ConnectorResponse`（status 恒 active，只含 `mtls_bound`/`attestation_bound` 布尔，不含 enrollment token/attestation digest/私钥）。旧 `POST /api/v1/connectors/` 免 token 直建路径已移除（405/404）。
- **强制与原子性**：token 不存在/过期 401（`INVALID_ENROLLMENT_TOKEN`/`ENROLLMENT_TOKEN_EXPIRED`），已用 409（`ENROLLMENT_TOKEN_ALREADY_USED`），绑定缺失/不匹配或未绑定却自报绑定 403（`ENROLLMENT_TOKEN_BINDING_MISMATCH`），attestation 绑定但缺失 400（`CONNECTOR_ATTESTATION_REQUIRED`）、不匹配 403（`CONNECTOR_ATTESTATION_MISMATCH`），指纹格式非法 400（`INVALID_CONNECTOR_FINGERPRINT`/`INVALID_CONNECTOR_MTLS_FINGERPRINT`），同租户同名 409（`CONNECTOR_ALREADY_EXISTS`）。注册经条件 UPDATE（`used_at IS NULL`）原子消费，同一 token 并发只放行一个；校验/写库失败回滚不消耗 token。错误与日志不回显 token 明文或私钥。
- **管理接口保持**：列表/心跳/轮换仍按 `connectors:read`/`connectors:write` + 租户作用域；inactive/revoked 心跳/轮换 403 `CONNECTOR_NOT_ACTIVE`，跨租户 404 `CONNECTOR_NOT_FOUND`。
- **审计与 SDK**：签发 best-effort 写 `connector.enrollment_token.issued`（不含 token/摘要）。`ConnectorSdkClient.issue_enrollment_token`（管理 token）→ `enroll`（凭 token，不发送管理 bearer）→ `heartbeat`/`rotate_key`（管理 token）；SDK 异常不回显 token。
- 迁移 `c6v1a2b3c4d5`（当前唯一 head，接在 `c3v1a2b3c4d5` 后）新建 `connector_enrollment_tokens`。attestation 为注册期 nonce/digest 绑定（非硬件远程证明），传输层 mTLS 终止由部署/网关承担。详见[连接器信任模型](connectors-trust.md)与[管理员手册](admin.md)「连接器信任模型与 enrollment token（C-6）」。

## 组织切换（E-5d）

当前租户内组织切换（轻量归属模型，不新增成员表）。可访问集合 = 用户归属组织 ∪ 组织范围角色绑定（本人或启用用户组）对应的 active 组织；superuser/内置 `system_admin` 系统范围有效绑定可见当前租户全部 active 组织；跨租户永不可见。有效激活组织解析：`users.active_organization_id`（仍可访问）→ 归属组织（可访问）→ null。

- `GET /api/v1/tenancy/organizations/accessible`：任意已认证用户（读库），返回 `{items:[{id,tenant_id,name,status,domain,quotas}], active_organization_id, total}`，仅当前租户 active 可访问组织，稳定排序。
- `POST /api/v1/tenancy/active-organization`：仅 JWT 登录会话（API Key 403，写库），body `{organization_id}`。目标不存在/跨租户/不可访问/非 active 统一 404 `ORGANIZATION_NOT_FOUND`（不泄漏存在性）。成功切换同事务写 `active_organization_id` + 递增 `permissions_version` 并写审计 `tenancy.organization.switched`（metadata 仅 `from_organization_id`/`to_organization_id`）；同激活组织重复切换幂等 200。响应含 `active_organization_id`、`organization`、`permissions`、`menu_permissions`（按新激活组织解析）。
- `GET /api/v1/auth/me`：新增 `active_organization_id: string|null` 与 `organizations: [{id,name,status}]`；`permissions`/`menu_permissions` 按激活组织解析。

不信任 JWT 组织声明，每次认证从 DB 读有效激活组织；切换递增 `perm_ver` 使旧 JWT 下一次请求实时重解析（不 401）；refresh 重签新上下文；API Key 实时按激活组织解析但不能切换。组织范围绑定与对象权限仅激活组织生效；含组织/团队/项目列的数据模型按激活组织过滤；`scope:tenant-wide` 租户级数据可见性不因切换收窄。迁移 `e5d1a2b3c4d5`（50 versions）增 `users.active_organization_id`，存量无需回填。完整契约与示例见 `docs/api-contract.md`「E-5d 组织切换 API」，语义见 [RBAC](rbac.md)「组织切换（E-5d）」。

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

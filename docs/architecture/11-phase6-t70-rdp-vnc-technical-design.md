# Phase 6 #t70：RDP / VNC 图形通道（按当前代码）

> 本文描述 `dev` 上已经落地的图形通道。验收边界与 [`13-phase6-t70-integration.md`](13-phase6-t70-integration.md) 一致。
> 管理员入口见 [`../site/connectors-graphical.md`](../site/connectors-graphical.md)。

## 1. 已实现

浏览器不直连目标，也不收到目标口令。控制台先申请一次性 ticket，WebSocket 代理再把 Guacamole 流转到内部 guacd。目标地址、端口、用户名和口令只在服务端解析，并在 `connect` 指令里替换浏览器提交的参数。

协议只接受 `rdp` 和 `vnc`。其他协议返回 `GRAPHICAL_PROTOCOL_UNSUPPORTED`。这条路径与不做的 Applet / RemoteApp 无关。

默认 `GRAPHICAL_GATEWAY_ENABLED=false`。关闭时 WebSocket 代理拒绝建立，错误码 `GRAPHICAL_GATEWAY_DISABLED`。

## 2. 组件

| 组件 | 代码 | 职责 |
|---|---|---|
| 签发 API | `POST /api/v1/sessions/graphical-token` | 授权后签发租约，响应里只出现一次明文 ticket |
| 租约 | `GraphicalSessionLeaseService`、`graphical_session_leases` | 状态机、ticket 摘要、过期与单次消费 |
| 会话与审计 | `sync_graphical_session` | 写入 `SessionModel` 和 hash chain，不含 ticket |
| 参数解析 | `AssetVaultSessionConnectionResolver.resolve_graphical` | 从资产、账号和 Vault 得到 hostname、port、username、password |
| 浏览器代理 | `GuacamoleWebSocketProxy` | WebSocket `/api/v1/sessions/graphical/{lease_id}/ws` |
| guacd 适配器 | `GuacamoleGatewayAdapter` | 直接对 guacd 做 TCP 握手，供非浏览器调用 |
| 录像 | `GraphicalRecordingCoordinator` | 本地目录或 S3 兼容存储；pending `.part` 不可播放 |

guacd 地址来自 `GRAPHICAL_GATEWAY_HOST`（默认 `localhost`）、`GRAPHICAL_GATEWAY_PORT`（默认 `4822`）和 `GRAPHICAL_GATEWAY_TIMEOUT_SECONDS`（默认 10 秒）。

## 3. 签发

`issue_graphical_token` 的顺序是：

1. 协议必须是 `rdp` 或 `vnc`。
2. `SessionGatewayService.authorize_graphical_session` 做身份、租户、资产授权、账号、协议和 JIT grant 校验。
3. 生成 `session_id`，格式为 `graphical-{uuid}`。
4. `sync_graphical_session` 写入会话行和审计事件 `session.graphical.issued`。审计 metadata 只有 protocol、asset_id、account_id。
5. `GraphicalSessionLeaseService.issue` 生成 ticket。TTL 固定 300 秒，允许范围是 1 到 86400 秒。库里只存 SHA-256 摘要，唯一约束在 `ticket_digest`。

响应字段是 `lease_id`、`graphical_ticket`、`expires_at`、`workflow_request_id`、`asset_id`、`account_id`、`protocol`。

## 4. 租约状态

状态为 `issued`、`connecting`、`active`、`closed`、`failed`、`expired`。

WebSocket 使用 `claim_gateway_ticket(lease_id, ticket)`。摘要不匹配返回 `GRAPHICAL_TICKET_INVALID`。状态不是 `issued` 返回 `GRAPHICAL_TICKET_ALREADY_CONSUMED`。过期则把状态写成 `expired` 并返回 `GRAPHICAL_TICKET_EXPIRED`。claim 在数据库事务里对行加锁。

guacd 返回 `ready` 后，`activate` 写入 `gateway_session_id` 并把状态改为 `active`。代理正常结束则 `close`；未 ready、客户端断开或 gateway 错误则 `fail`，原因码来自异常的 `code`，否则是 `GRAPHICAL_GATEWAY_FAILED`。关闭和失败再写 `session.graphical.closed` 或 `session.graphical.failed`。

跨租户读取统一为 `GRAPHICAL_LEASE_SCOPE_MISMATCH` 或 `GRAPHICAL_TICKET_SCOPE_MISMATCH`。

## 5. 浏览器到 guacd

WebSocket 查询参数携带 ticket。服务端先 claim，再 `resolve_graphical`。解析结果在 hostname/port/username/password 之外，对 RDP 强制合并 `security=nla`、`ignore-cert=false`、`disable-auth=false`（见 `app.graphical.security`）。明文 `security=rdp`/`any` 或 `ignore-cert=true` fail-closed。口令来自 Vault `unwrap`，只留在内存。资产或账号不存在、账号未激活、口令为空，都是 `CONNECTOR_TARGET_UNRESOLVED`；用户侧文案「无法连接」。

代理要求浏览器第一条指令是 `select`，且参数等于租约协议，否则 `GRAPHICAL_PROTOCOL_MISMATCH`。随后把浏览器的 `size`、`audio`、`video`、`image`、`timezone` 原样转给 guacd。遇到 `connect` 时，服务端按 guacd `args` 的参数名填入解析结果，不采用浏览器带来的口令。`ready` 之后双向转发字节。单条指令上限 64 KiB。

握手里的固定默认值只存在于 `GuacamoleGatewayAdapter` 的直接握手：`size` 为 `1024`、`768`、`96`，时区为 `UTC`。浏览器代理保留客户端自己的 `size` 和 `timezone`。

## 6. 录像

`GRAPHICAL_RECORDING_STORE=local` 时写入 `GRAPHICAL_RECORDING_ROOT`（默认为系统临时目录下的 `janusgate-recordings`，遵循 `TMPDIR`，Linux 通常即 `/tmp/janusgate-recordings`；Helm / compose 显式配置）。`s3` 时使用 `S3CompatibleGraphicalRecordingStore`。endpoint 必须是 HTTPS，并配置 region、bucket、access key 和 secret key。对象键前缀默认 `graphical`。

WebSocket 在 claim 成功后 `begin`，把 guacd 发来的字节 `write` 进录像。`ready` 且代理正常结束才 `finalize`。未 ready、断线或失败则 `abort`。`.part` 在 finalize 之前不可播放。

`GET /api/v1/session-recordings/{recording_id}/graphical-manifest`、`graphical-playback` 与 `graphical-content` 要求同租户、状态 completed，并且 hash 与字节数一致。不一致返回 `GRAPHICAL_RECORDING_INTEGRITY_ERROR`。跨租户统一 404（不存在），不写「没权限」。控制台内用 Guacamole `SessionRecording` 重放；列表行「重放」入口来自 `graphical-replayable` / `sessions/{id}/graphical-recording`。

## 7. 本刀就绪与现场 blocker

本刀已落地：

- RDP NLA/TLS 参数强制与不安全参数 fail-closed；错凭据/网关失败用户文案「无法连接」；审计不含 ticket/口令；断线 abort 半成品不可播。
- 控制台内 Guacamole 图形重放（会话/审计列表「重放」；顶栏资产·用户·开始时间·协议；底栏播放/进度/倍速；审核标记刻度可选）。
- MinIO smoke（`scripts/phase6-s3-minio-smoke.sh`）含 PUT→manifest→GET hash，以及认证失败 fail-closed。

现场 blocker（环境缺失不算代码未完成）：

- 真 Windows RDP 目标：`scripts/phase6-windows-rdp-smoke.sh`（需 `JANUSGATE_RDP_*`）。
- 可拉取固定 MinIO/`mc` 镜像的环境。
- 真实目标上产生的录像内容抽检。

已有本地/替身验证：guacd handshake、VNC target smoke、S3Mock smoke、单元/API/前端回归。

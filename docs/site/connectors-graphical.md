# 图形通道（RDP / VNC）

#t70 的图形会话代码已合入。浏览器不直接拿目标地址和口令。控制台申请一次性 ticket，服务端用资产、账号和 Vault 解析 guacd 参数，再经 WebSocket 代理把图形流转到浏览器。

## 已落地

- `POST /api/v1/sessions/graphical-token` 签发一次性 ticket。服务端只保存 SHA-256 摘要。
- 申请 ticket 不扣授权次数。guacd 返回 ready 后，服务端校验授权并原子扣次，再把 ready 转发给浏览器。并发争用最后一次时，只有成功扣次的连接能使用图形通道。
- 本地录像默认存放于持久卷。S3 模式会在同一路径暂存待上传数据，上传完成后才能回放。详见[安装手册](install.md)。
- 签发时创建 `SessionModel`，并写入审计事件 `session.graphical.issued`。关闭与失败分别写入 `session.graphical.closed` 和 `session.graphical.failed`（失败文案「无法连接」）。审计不含 ticket/口令。
- WebSocket `/api/v1/sessions/graphical/{lease_id}/ws` 代理图形流。浏览器带来的 connect 参数会被服务端解析出的参数替换。
- RDP 强制 NLA（`security=nla`）与 TLS 校验（`ignore-cert=false`）；明文或不校验证书 fail-closed。
- 本地/S3 录像在 finalize 之后才可播放。pending / abort 半成品不可播。租约和录像的 `failure_reason` 只保存白名单错误码或异常类名；其它文本改成 `GRAPHICAL_GATEWAY_FAILED`。WebSocket 失败时客户端仍看到固定文案「无法连接」。
- 控制台内 Guacamole 图形重放：会话/审计列表行「重放」（仅可重放录像显示）。顶栏显示资产·用户·开始时间·协议；底栏播放/暂停、可拖进度、时间、倍速 1x/2x/4x；有审核标记才画刻度。空态「没有可重放的会话」/「暂无可重放内容」；错误「无法重放」。跨租户当不存在（404），不写「没权限」。
- 相关 API：`GET /api/v1/session-recordings/{id}/graphical-playback`、`graphical-manifest`、`graphical-content`；`GET /api/v1/session-recordings/graphical-replayable`；`GET /api/v1/sessions/{session_id}/graphical-recording`。
- S3 兼容存储适配器已用 S3Mock 与 MinIO smoke 脚本验证 PUT/GET/hash；认证失败与不可达 fail-closed。
- 租约保留清理（E-2a）：worker 保留循环只删**终态** `closed/failed/expired` 且 `COALESCE(closed_at, expires_at)` 超窗的 `graphical_session_leases`（默认 30 天 `GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS=2592000`，`0`=禁用），**绝不删** `issued/connecting/active` 非终态租约；分批、多副本幂等、不在启动时扫表。录像元数据 `session_recordings` 属合规/证据表，不默认自动清理。见[操作 Runbook](runbooks.md)「数据保留与容量（E-2a）」。

## 现场 blocker

代码门已可合入；下列现场证据挂起直至环境就绪。

- **真 Windows RDP（NLA）**：必须用真实或云上 Windows（`scripts/phase6-windows-rdp-smoke.sh` + `JANUSGATE_RDP_*`）。**不能**用 Windows Docker。Mac 本机与 Cursor 云端研发机均无法起 Windows 容器。
- **MinIO/OSS**：需要可写对象存储，或在自有 Compose/K8s 拉取固定 MinIO/`mc` 后跑 `scripts/phase6-s3-minio-smoke.sh`。Cursor 云端研发机无 Docker/root，不能在云端机内起 MinIO 当作正式现场证据。

协议只接受 `rdp` 与 `vnc`。其他协议返回 `GRAPHICAL_PROTOCOL_UNSUPPORTED`。这条路径与不做的 Applet / RemoteApp / 新主导航 / 原始录像下载入口 / 直播监看 / 人脸无关。

# 图形通道（RDP / VNC）

#t70 的图形会话代码已合入。浏览器不直接拿目标地址和口令。控制台申请一次性 ticket，服务端用资产、账号和 Vault 解析 guacd 参数，再经 WebSocket 代理把图形流转到浏览器。

## 已落地

- `POST /api/v1/sessions/graphical-token` 签发一次性 ticket。服务端只保存 SHA-256 摘要。
- 签发时创建 `SessionModel`，并写入审计事件 `session.graphical.issued`。关闭与失败分别写入 `session.graphical.closed` 和 `session.graphical.failed`。审计不含 ticket。
- WebSocket `/api/v1/sessions/graphical/{lease_id}/ws` 代理图形流。浏览器带来的 connect 参数会被服务端解析出的参数替换。
- 本地录像在 finalize 之后才可播放。`GET /api/v1/session-recordings/{recording_id}/graphical-manifest` 只在同租户、状态为 completed、且 hash 与字节数一致时返回。
- 控制台可以下载校验过的 `.guac` 文件。
- S3 兼容存储适配器已用 S3Mock 做过 PUT/GET 与 hash 校验。固定 guacd `1.6.0` 的握手，以及最小 RFB 服务上的 VNC `connect`，已有脚本验证。

## 尚未验收

- 真实 Windows RDP 的 NLA、TLS 和断线。
- 浏览器里的 Guacamole 图形重放。
- 在能拉取固定 MinIO 镜像的环境执行 `scripts/phase6-s3-minio-smoke.sh`。

协议只接受 `rdp` 与 `vnc`。其他协议返回 `GRAPHICAL_PROTOCOL_UNSUPPORTED`。这条路径与不做的 Applet / RemoteApp 无关。

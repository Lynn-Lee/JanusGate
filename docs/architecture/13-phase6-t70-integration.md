# Phase 6 #t70 集成记录

> 实现说明见 [`11-phase6-t70-rdp-vnc-technical-design.md`](11-phase6-t70-rdp-vnc-technical-design.md)。本文件只记录哪些连接点已经验证、哪些还没有目标环境。

## 本轮连接点

| 连接点 | 当前状态 | 证据 |
|---|---|---|
| `graphical-token` API → JIT/PolicyDecisionService | 已验证 | `backend/tests/test_graphical_api.py`、`backend/tests/test_sessions.py` |
| API → `GraphicalSessionLeaseService` | 已验证 | `POST /api/v1/sessions/graphical-token` 返回一次性 ticket；ticket 只存 SHA-256 摘要 |
| 图形会话 → `SessionModel` 与审计链 | 已验证 | 签发创建会话行并写 `session.graphical.issued`；关闭/失败写对应事件，审计不含 ticket |
| Asset/Account/Vault → gateway 参数 | 已验证 | `backend/tests/connectors/test_graphical_resolver.py`；跨租户返回 `CONNECTOR_TARGET_UNRESOLVED` |
| lease → `GraphicalGatewayService` → adapter | 已验证 | `backend/tests/test_graphical_gateway.py`；成功 activate，gateway 错误 fail |
| adapter → guacd TCP/Guacamole protocol | 真实容器已验证 | `scripts/phase6-guacd-handshake-smoke.sh`，固定 `guacamole/guacd:1.6.0`，RDP/VNC `select → args` 均通过 |
| guacd → VNC 测试目标 | 已验证 | `scripts/phase6-guacd-vnc-target-smoke.sh` 在 guacd 同 network namespace 启动最小 RFB server，实际 VNC `connect` 返回 `ready` |
| guacd → 真实 Windows RDP 目标 | 未验证 | 当前没有 Windows RDP 测试目标，尚未完成 NLA/TLS/断线验收 |
| 浏览器 WebSocket → guacd 图形流 | 代理契约已实现 | `backend/app/graphical/proxy.py` + `tests/test_graphical_proxy.py`；浏览器 `connect` 参数被服务端 resolver 参数替换 |
| 录像 begin/write/finalize/abort/playback manifest | 本地适配器已验证 | `backend/app/graphical/recording.py` + `tests/test_graphical_recording.py`；pending `.part` 不可播放，finalize 写 hash/字节数/manifest |
| SessionRecording DB 元数据与图形文件状态协调 | coordinator 已验证 | `GraphicalRecordingCoordinator` 创建/完成/失败元数据；迁移 `t70b2c3d4e5f6` 增加 hash、字节数和 failure reason |
| Playback manifest API | 已验证 | `GET /api/v1/session-recordings/{recording_id}/graphical-manifest`；同租户、completed、hash/字节数一致才返回 |
| 控制台图形录像入口 | 已验证 | `frontend/src/pages/SessionsPage.tsx` 加载 manifest 并通过鉴权下载 `.guac`；前端回归见 `mvp-pages.test.tsx` |
| S3-compatible/OSS recording adapter | fake client/MockTransport + 真实 S3Mock smoke 已验证 | `S3CompatibleGraphicalRecordingStore` + SigV4 HTTPS client；`scripts/phase6-s3-compatible-smoke.sh` 使用固定 `adobe/s3mock:3.10.0` 验证 PUT/GET、manifest、hash/字节数和本地 spool 清理；MinIO 专用 smoke 仍受本机 registry 访问限制 |
| WebSocket route → recording coordinator | fake 联调已验证 | `tests/test_graphical_websocket_api.py` 验证 begin → lease attach → proxy ready → finalize → lease close；真实 guacd 字节录像尚未在目标机验收 |

## 真实验证命令

```bash
scripts/phase6-guacd-handshake-smoke.sh
```

验证内容：

- Compose `graphical` profile 启动固定 `guacamole/guacd:1.6.0`；
- 在同一容器 network namespace 内运行 Python handshake probe；
- 依次发送 `select,rdp` 与 `select,vnc`；
- 验证 guacd 返回 `args` 且包含协议版本；
- smoke 退出时清理容器和本次创建的 Compose 网络。

对象存储真实兼容性 smoke：

```bash
scripts/phase6-s3-minio-smoke.sh
```

本机可执行的通用 S3-compatible smoke：

```bash
scripts/phase6-s3-compatible-smoke.sh
```

该脚本固定 MinIO 与 `mc` 镜像版本，临时生成仅用于测试的 TLS CA，启动临时
Docker network 和 bucket，并在实际 backend image 中执行 `S3CompatibleGraphicalRecordingStore`。
脚本不使用真实云凭据；若本机或 CI 无法匿名拉取镜像，应报告为外部镜像访问阻塞，不能当作
对象存储已验收。

## 替身与边界

- 单元测试使用 fake Guacamole server，只证明 framing、错误映射和生命周期，不证明真实目标连接。
- 真实 guacd smoke 只证明 guacd 进程和 RDP/VNC client plugin 可加载，不证明目标凭据、TLS/NLA、图形帧、录像或浏览器体验。
- 当时的验证没有连接真实云 bucket，也没有连接真实 Windows 目标。这两项仍未验收。

## 未完成项

1. 真实 Windows RDP 测试目标和更完整 VNC 目标连接与断线/超时/认证失败验证；
2. 真实 RDP/VNC 目标连接与录像内容产生；
3. 图形会话签发、关闭、失败已写入 `SessionModel` 与审计链；真实目标上的断线时序仍待验收；
4. 在可拉取固定 MinIO 镜像的环境执行 `scripts/phase6-s3-minio-smoke.sh`，并补真实
   bucket/OSS endpoint 的认证、生命周期策略和故障恢复证据；当前控制台提供 manifest
   校验和 `.guac` 下载，浏览器 Guacamole 图形重放体验仍待验收。

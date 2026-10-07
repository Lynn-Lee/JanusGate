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
| guacd → 真实 Windows RDP 目标 | 代码就绪；现场 blocker | NLA/TLS 已强制；需真实/云上 Windows（**非 Win Docker**；Mac/Cursor 云端机无法起 Windows 容器）；`scripts/phase6-windows-rdp-smoke.sh` + `JANUSGATE_RDP_*` |
| 浏览器 WebSocket → guacd 图形流 | 代理契约已实现 | `backend/app/graphical/proxy.py` + `tests/test_graphical_proxy.py`；浏览器 `connect` 参数被服务端 resolver 参数替换 |
| 录像 begin/write/finalize/abort/playback manifest | 本地适配器已验证 | `backend/app/graphical/recording.py` + `tests/test_graphical_recording.py`；pending `.part` 不可播放，finalize 写 hash/字节数/manifest |
| SessionRecording DB 元数据与图形文件状态协调 | coordinator 已验证 | `GraphicalRecordingCoordinator` 创建/完成/失败元数据；迁移 `t70b2c3d4e5f6` 增加 hash、字节数和 failure reason |
| Playback manifest API | 已验证 | `GET /api/v1/session-recordings/{recording_id}/graphical-manifest`；同租户、completed、hash/字节数一致才返回 |
| 控制台内 Guacamole 图形重放 | 已验证（单元/UI） | `GraphicalReplayView` + 会话/审计「重放」；`graphical-playback` API；跨租户 404；前端回归见 `mvp-pages.test.tsx` |
| S3-compatible/OSS recording adapter | fake + S3Mock 已验证；MinIO smoke 脚本就绪 | `S3CompatibleGraphicalRecordingStore`；认证失败/不可达 fail-closed；`scripts/phase6-s3-compatible-smoke.sh`；`scripts/phase6-s3-minio-smoke.sh`（含 auth fail）。**现场 blocker**：可写 OSS 或自有 Compose/K8s 拉 MinIO；**Cursor 云端机无 Docker/root，不可在云端机内起 MinIO 当正式证据** |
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
- 现场验收不得用 Win Docker 顶替 Windows；不得在无 Docker/root 的 Cursor 云端机内起 MinIO 顶替对象存储现场证据。代码门与现场证据分开：代码可合入，现场证据环境就绪后再补。

## 本刀就绪 / 现场 blocker

本刀已就绪（**代码门可合入**；下列现场证据挂起直至环境就绪，不以空转冒充验收）：

1. RDP NLA/TLS 强制、错凭据/网关失败「无法连接」、审计无 ticket/口令、断线 lease 关 + abort（半成品不可播）；
2. 控制台内 Guacamole 图形重放（非主导航；列表「重放」；Design 顶栏/底栏/空态/错误文案）；
3. MinIO smoke 脚本可跑（含认证失败 fail-closed）；对象存储不可达/鉴权失败有日志与稳定错误码。

### 现场验收环境约束

1. **真 Windows RDP（NLA）**  
   必须使用真实或云上 Windows 目标（设 `JANUSGATE_RDP_HOST/USER/PASSWORD` 后跑 `scripts/phase6-windows-rdp-smoke.sh`）。  
   **不能**用 Windows Docker 镜像顶替。Mac 本机与 Cursor 云端研发机均无法起 Windows 容器，因此不能在这些机器上「就地起 Win 容器」当现场证据。

2. **MinIO / OSS 现场 smoke**  
   需要可写对象存储，或可在**自有** Compose/K8s 上拉取固定 MinIO/`mc` 镜像后跑 `scripts/phase6-s3-minio-smoke.sh`。  
   Cursor 云端研发机无 Docker/root，**不能**在云端机内起 MinIO 当作正式现场证据。

3. 真实目标产生的录像内容抽检仍待现场；真实云 bucket 生命周期策略另案。

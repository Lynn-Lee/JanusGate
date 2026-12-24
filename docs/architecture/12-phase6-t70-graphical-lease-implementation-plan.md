# Phase 6 #t70 图形会话实现说明

> 本文按当前代码重写，不再是「只做租约、暂不接 guacd」的实施计划。行为以 [`11-phase6-t70-rdp-vnc-technical-design.md`](11-phase6-t70-rdp-vnc-technical-design.md) 为准，验收缺口以 [`13-phase6-t70-integration.md`](13-phase6-t70-integration.md) 为准。

## 数据

表 `graphical_session_leases`：

| 字段 | 作用 |
|---|---|
| `id` | 主键，形如 `glease_{hex}` |
| `tenant_id` / `subject_id` / `session_id` | 租户、用户和 PAM 会话 |
| `asset_id` / `account_id` / `protocol` | 绑定目标；protocol 只有 `rdp`、`vnc` |
| `ticket_digest` | ticket 的 SHA-256，唯一 |
| `status` | `issued` → `connecting` → `active`，或进入 `closed` / `failed` / `expired` |
| `expires_at` | 签发时现在加 TTL |
| `gateway_session_id` | guacd `ready` 返回的连接标识 |
| `recording_id` | 可空，指向 `session_recordings`，删除录像时置空 |
| `failure_reason` | 失败码，不存放口令或 ticket |
| `created_at` / `updated_at` / `closed_at` | 时间 |

`session_id` 由签发 API 生成，格式 `graphical-{uuid}`。同一条记录出现在 `SessionModel`。

## 服务

`GraphicalSessionLeaseService` 使用调用方传入的 `async_sessionmaker`。生产装配是 `AsyncSessionLocal`。

- `issue` 写 `issued` 行，明文 ticket 只出现在返回值。
- `claim` 按摘要锁定行，校验租户、用户、资产、账号和协议，然后改为 `connecting`。
- `claim_gateway_ticket` 按 `lease_id` 加 bearer ticket 做同样的原子消费，供 WebSocket 使用。
- `activate` 要求当前可以进入 `active`，并保存 `gateway_session_id`。
- `close` 与 `fail` 结束租约。`fail` 拒绝空的原因码。
- `attach_recording` 在 `connecting` 期间记下录像 id。

错误都是稳定 code，例如 `GRAPHICAL_TICKET_INVALID`、`GRAPHICAL_TICKET_ALREADY_CONSUMED`、`GRAPHICAL_TICKET_EXPIRED`、`GRAPHICAL_LEASE_STATE_INVALID`。

## HTTP 与 WebSocket

`POST /api/v1/sessions/graphical-token` 先授权，再写会话和审计，最后签发租约。TTL 为 300 秒。

`WebSocket /api/v1/sessions/graphical/{lease_id}/ws` 的首帧提交一次性 ticket，后续顺序如下。

1. `claim_gateway_ticket`。
2. `resolve_graphical` 得到 hostname、port、username、password。
3. `recording.begin`，并把 `recording_id` 挂到租约。
4. `GuacamoleWebSocketProxy.run`。浏览器 `connect` 被服务端参数替换。
5. `ready` 时 `activate`。之后 guacd 字节写入录像。
6. 正常结束则 `finalize`、`close` 租约，并写 `session.graphical.closed`。
7. 未 ready、断线或异常则 `abort` 录像、`fail` 租约，并写 `session.graphical.failed`。

`GRAPHICAL_GATEWAY_ENABLED` 为 false 时，代理依赖直接拒绝。

## 录像文件

本地存储在 finalize 之前只有 `.part`。finalize 写出最终文件、SHA-256 和字节数。读取 manifest 时核对租户、完成状态、hash 和字节数。

`GRAPHICAL_RECORDING_STORE=s3` 走 SigV4 HTTPS 客户端。缺 endpoint、region、bucket 或密钥时配置校验失败。endpoint 不是 HTTPS 时拒绝启动。对象存储认证失败 / 不可达 fail-closed，写错误日志，错误码含 `AUTH_FAILED` / `UNREACHABLE`。

RDP 连接参数经 `apply_graphical_connect_parameters` 强制 NLA/TLS。控制台重放契约：`graphical-playback`、`graphical-replayable`、`sessions/{session_id}/graphical-recording`。

## 测试

| 范围 | 位置 |
|---|---|
| 租约状态机 | `backend/tests/test_graphical_lease.py` |
| 签发 API 与授权 | `backend/tests/test_graphical_api.py`、`backend/tests/test_sessions.py` |
| gateway 适配器 | `backend/tests/test_graphical_gateway.py` |
| WebSocket 代理与录像联调 | `backend/tests/test_graphical_proxy.py`、`backend/tests/test_graphical_websocket_api.py` |
| 录像存储 | `backend/tests/test_graphical_recording.py` |
| 参数解析 | `backend/tests/connectors/test_graphical_resolver.py` |
| 控制台内重放 | `frontend/src/components/GraphicalReplayView.tsx`、`mvp-pages.test.tsx` |
| RDP 安全参数 | `backend/tests/test_graphical_security.py` |

这些测试使用 fake guacd 或内存存储。它们证明状态机、NLA 参数强制、参数替换、hash 校验与重放入口。真 Windows RDP / MinIO 镜像拉取仍是现场 blocker。

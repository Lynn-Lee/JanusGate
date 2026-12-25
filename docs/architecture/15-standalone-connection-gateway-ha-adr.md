# ADR 15 · 独立连接网关与多副本 HA

2026-12-24，W4-08 / S2，采用 D3=C。基线为 origin/dev 2c678d621。目标是任意副本首次接入、单写者和故障后状态收敛。故障时现有 TCP 流会中断，无法迁移 PTY 内存或未上传的录像字节。

## 边界和路由

- control_plane 可部署 N 份，负责 REST、认证、OIDC/SAML、RBAC、策略、审批与 JIT、签发会话和 ws-ticket、终止会话、查询审计与录像元数据。共享写库和 Redis，查询可配置读副本。连接授权、撤销复查和抢占只读写库。
- gateway 可部署 N 份，终止 WebSocket，运行 SSH PTY、Kubernetes 和图形连接器，采集录制流并写共享卷或上传对象存储，持有租约和心跳。两种角色都提供 /health、/health/ready 和 /metrics。
- all 保留单进程开发入口和既有 REST / WS 契约。内存模式沿用本机预连接。Redis 协调模式在接入时才开通道。
- /api/v1 下 sessions/{id}/terminal/ws（含管理员观察票）、session-sharing/joins/{id}/ws 和 sessions/graphical/{lease_id}/ws 转给网关，其余 API 转控制面。首次连接无需粘性，升级后由同一 TCP 流承载。Redis GETDEL 只消费一次票据，图形票据由写库摘要和状态条件原子认领。观察者使用 Redis Pub/Sub，不占写租约。
- 会话亲和无法解决源 Pod 消失，跨实例转发会引入第二跳和双重连接生命周期，因此选择独立网关。Redis 仅共享协调数据，连接器凭据始终由网关从资产和 Vault 解析。

## 状态和失败处理

1. 控制面授权 SSH/K8s 后保存 issued 和非敏感目标选项。任意网关验票、复核身份及授权、抢占会话后才 dispatch。首次通道成功后在同一事务激活并扣 JIT / 登录复核次数。重连需新票，复用有效的逻辑会话，重新建通道，不重复扣次。图形连接保留 guacd ready 扣次。管理端关闭与撤销通过写库状态传播。
2. 每进程唯一 INSTANCE_ID，默认生成 UUID。Redis 对每个会话 SET key token NX PX 30000，令牌包含实例和随机代次。每 10 秒 Lua 比对后 PEXPIRE，释放时比对后 DEL。DB 同时保存 owner_instance_id、代次和 last_heartbeat_at，旧连接不能清除新归属。续约失败停止传输，硬崩溃由 TTL 解锁。正常终端断开释放通道和归属，显式关闭才结束逻辑会话。memory 仅供单进程开发和测试。
3. gateway/all 启动注册实例并立即扫描，之后实例每 10 秒刷新 30 秒 TTL，每 15 秒扫描。停机取消任务并注销。只扫描有归属且心跳超过宽限期（默认 30 秒）的会话。实例或租约仍存活则保留。按原归属、代次、时间戳、状态和 closed_at 条件更新，只有胜者在同一事务写 closed、关闭原因 gateway_instance_lost、关联租约与录制终态和租户审计链事件。无归属的可重连会话不按断线时间自动关闭。Redis 故障不能当成实例死亡。
4. 以单个权威 Redis 主节点的原子操作为前提。异步故障转移、网络隔离和进程长暂停可能丢失锁或延迟停流，数据库代次保护状态写入。部署需统一密钥、Redis 命名空间、主库、时钟以及可跨节点访问的录像存储。升级先排空旧通道并迁移，回退先排空新网关，再回退应用与新增列。

## W6-01 扩展

`app/ssh_gateway` 在 gateway / all 进程监听 TCP 2222（默认关闭，`SSH_GATEWAY_ENABLED`）。监听器随 `GatewayRuntime` 生命周期启停，停机先于租约和 Redis 释放。

- 认证后按 Web 路径授权：`issue_connection_token` → `create_session(defer_terminal=True)`。随后复用 `GatewayRuntime.attach` 租约、`activate_session` 同事务扣次、`TerminalRecording` 和 `AuditService`。
- 连接器只建立已认证的目标连接（`dispatch_ssh_transport`），PTY、exec、SFTP 由网关按客户端请求打开。登录 shell 和 SFTP 先开通道再扣次；exec 一开即执行，先扣次再开。
- 一条原生 TCP 连接对应一条逻辑会话，断开即关闭，不做重新挂接。
- 网关角色读写主库做原生认证和建会话，这是对“控制面签发会话”分工的例外：原生客户端没有 REST 和 ws-ticket 环节。
- 撤销、强制终止、授权到期、停用用户靠每秒复查主库传播，与 Web 终端一致。

使用说明见[原生 SSH 代理网关](../site/native-ssh-gateway.md)。

验收见 backend/tests/test_gateway_ha_s2.py。CI 强制使用 PostgreSQL、Redis 和回环 AsyncSSH PTY，固定随机种子覆盖四种签发与接入组合。开发机无 Redis 时使用共享内存替身，禁止监听回环端口时使用内存回显通道。真实 Kubernetes 删除 Pod、跨节点共享存储、Redis 故障转移与目标机联调需单独验收。

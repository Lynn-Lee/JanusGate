# Phase 6 #t70：RDP / VNC 图形通道与录像技术方案（草案）

> **2026-10-07 阅读说明**：下文「尚未实现」描述的是起草时的范围，不是当前代码。当前实现以 [`13-phase6-t70-integration.md`](13-phase6-t70-integration.md) 和任务书 #t70 为准。租约、guacd 适配、WebSocket 代理、本地录像和 S3 兼容适配器已合入。真实 Windows RDP、浏览器图形重放和 MinIO 镜像环境未验收。
>
> 状态：Draft，起草时尚未批准。
>
> 基线：`dev` / `80a19b9d364699c8a33de0fa2c8b031d67d45079`；范围依据为
> [`10-master-evaluation-and-roadmap.md`](10-master-evaluation-and-roadmap.md) 的 #t70。

## 1. 目标与边界

### 目标

为 Windows RDP 和 VNC 资产提供：

1. 经 JanusGate 身份、租户、资产授权、账号和协议 ACL 判定后的图形会话；
2. 一次性、短 TTL、绑定用户/租户/资产/账号/协议的图形连接租约；
3. 默认关闭剪贴板、文件传输、打印等高风险重定向能力；
4. 图形会话开始、结束、失败和录像状态进入现有审计链；
5. 录像存储通过接口隔离，先支持本地开发适配器，再接入对象存储。

### 非目标

- 不实现 RDP/VNC 协议栈；
- 不实现 Applet / RemoteApp / VirtualApp；
- 不把 RDP/VNC 凭据返回给浏览器或 REST 响应；
- 不把图形帧写入现有命令事件表；
- 不在本切片同时实现会话共享、端点路由、录像转码集群和多区域复制。

## 2. 推荐架构

采用 Apache Guacamole 的 `guacd` 作为独立图形协议网关。Guacamole 官方文档明确支持 RDP/VNC，并通过 Guacamole 协议把图形会话传给 HTML5 客户端；其 RDP 配置也包含图形会话录像能力。

组件边界：

```text
Browser
  │ Guacamole WebSocket / short-lived graphical lease
  ▼
JanusGate API / GraphicalSessionGateway
  │ mTLS or private network + one-time gateway ticket
  ▼
guacd sidecar/service
  │ RDP or VNC
  ▼
Target asset

GraphicalRecordingStore
  ├─ local filesystem adapter (development / test)
  └─ S3-compatible adapter (production follow-up)
```

JanusGate 负责控制面，不把 `guacd` 当成授权来源。`guacd` 只接受由 JanusGate 创建且未使用的短期网关票据；票据过期、重复消费、租户/资产/账号/协议不匹配时必须拒绝。

### 2.1 为什么选择 guacd

推荐方案是 `guacd` + Guacamole protocol，而不是在 Python 中调用 FreeRDP 或自行实现 RDP/VNC 代理：

- RDP/VNC 的协议处理、浏览器图形传输和部分录像能力由成熟组件承担；
- JanusGate 继续复用现有 `ConnectorScheduler` / resolver / policy / audit 边界；
- 可以把外部二进制、协议崩溃和图形流量隔离在独立进程或 Pod；
- 测试可以用假的 Guacamole protocol server 做契约测试，不把 CI 绑定到真实 Windows/VNC 主机。

被否决的替代方案：

| 方案 | 结论 | 原因 |
|---|---|---|
| Python 内实现 RDP/VNC | 否决 | 协议和图形编码范围过大，安全审计面不可接受 |
| 后端直接 fork `xfreerdp` / `vncviewer` | 否决 | 凭据、进程生命周期和浏览器图形转发边界不清，难以水平扩展 |
| 自研 C/C++ 图形网关 | 暂不采用 | 可控性高但成本和安全验证周期显著增加 |

官方参考：

- [Apache Guacamole Introduction](https://guacamole.apache.org/doc/gug/introduction.html)
- [Guacamole protocol reference](https://guacamole.apache.org/doc/gug/protocol-reference)
- [Guacamole RDP/VNC configuration](https://guacamole.apache.org/doc/gug/configuring-guacamole.html)
- [Guacamole recording playback](https://guacamole.apache.org/doc/gug/recording-playback.html)

## 3. 控制面契约

### 3.1 GraphicalSessionLease

建议新增独立的图形租约实体，不把 `connection_url` 或 `connection_token` 扩展成含糊的多协议对象。

核心字段：

| 字段 | 语义 |
|---|---|
| `id` | JanusGate 图形租约 ID |
| `tenant_id` / `subject_id` | 租户和用户绑定 |
| `session_id` | 关联现有持久化 Session |
| `asset_id` / `account_id` | 目标资产和账号 |
| `protocol` | `rdp` 或 `vnc` |
| `gateway_ticket_digest` | 一次性网关票据摘要，不保存明文 |
| `status` | `issued` / `connecting` / `active` / `closed` / `failed` / `expired` |
| `expires_at` | 连接租约过期时间 |
| `gateway_session_id` | `guacd`/adapter 返回的会话标识 |
| `recording_id` | 关联录像记录，可为空但须受策略约束 |
| `created_at` / `closed_at` | 生命周期时间 |

合法状态迁移只能由服务端执行：

```text
issued -> connecting -> active -> closed
   │          │          └──────> failed
   │          └─────────────────> failed
   └────────────────────────────> expired
```

重复消费同一票据、重复关闭和过期关闭必须幂等；只有第一个合法消费者可以进入 `connecting`。

### 3.2 API 边界

第一版不暴露目标凭据和 `guacd` 原始参数。建议接口语义：

- `POST /api/v1/sessions/graphical-token`：复用现有用户、资产、账号、协议、JIT Grant 和 ACL 判定，返回短期图形租约与浏览器连接入口；
- `POST /api/v1/sessions/{session_id}/graphical-close`：关闭租约并触发录像收口；
- `GET /api/v1/session-recordings/{recording_id}/metadata`：返回脱敏录像元数据；
- 录像播放入口必须再次校验当前用户、租户、资产授权和录像状态，不返回存储端长期凭据。

是否直接由 JanusGate WebSocket 代理 Guacamole protocol，需在 POC 中用实际帧量和连接并发验证。默认建议第一版由独立 graphical gateway 负责 WebSocket，JanusGate 只签发短期 ticket，避免 API Pod 承担持续图形流量。

## 4. 凭据与安全边界

1. 浏览器只能得到短期、一次性、绑定资源的 graphical lease；不能得到 RDP/VNC 密码、Vault secret ID 的可解包权限或长期网关凭据。
2. graphical gateway 通过受控 resolver 获取目标参数，密码只在网关进程内存中存在，不写日志、URL、命令行、数据库或审计 metadata。
3. RDP 启用 TLS/NLA 等由目标端支持的强认证模式；VNC 仅允许配置的安全认证模式，禁止 TOFU。目标证书/主机指纹策略需要在 POC 中明确并纳入资产信任模型。
4. 剪贴板、磁盘映射、打印、音频和文件传输默认关闭；只有后续明确的策略 obligation 才能启用。
5. `guacd` 使用非 root、只读根文件系统、最小 Linux capabilities、独立网络策略和资源限制；录像目录只能写入专用挂载点。
6. 图形连接开始、结束、认证失败、目标不可达、录像开始/结束/失败和策略拒绝都写入现有 append-only 审计链；日志只记录租约 ID、资产 ID、协议、错误码和摘要。

若策略要求录像而录像存储不可用，连接必须 fail-closed；若策略明确允许“不录像”，才能在录像失败时建立连接，并产生高等级审计事件。

## 5. 录像存储抽象

定义 `GraphicalRecordingStore`，至少包含：

- `begin(recording_id, metadata) -> RecordingHandle`；
- `finalize(handle) -> RecordingManifest`；
- `abort(handle, reason)`；
- `get_playback_manifest(recording_id, actor_scope)`。

`RecordingManifest` 只包含格式、字节数、内容摘要、存储 key、开始/结束时间和状态，不包含凭据或原始连接参数。

第一版边界：

- 本地 adapter 仅用于开发和集成测试；
- 生产 adapter 必须使用对象存储或专用持久卷，并支持不可变 key、内容 hash、租户前缀和生命周期策略；
- 录像上传采用临时文件/分片完成后再 finalize，避免半成品被当成可播放录像；
- finalize 失败不能把状态标成 `completed`，只能是 `failed`，并允许受控重试或人工清理。

## 6. 失败、超时和恢复

| 场景 | 行为 |
|---|---|
| `guacd` 不可用 | 租约置 `failed`，返回稳定错误码，不泄露下游详情 |
| 目标连接超时 | 关闭 gateway ticket，租约 `failed`，审计 `GRAPHICAL_TARGET_TIMEOUT` |
| 认证失败 | 不重试凭据；租约 `failed`，审计 `GRAPHICAL_AUTH_FAILED` |
| 连接中断 | 最多一次关闭/录像 finalize；状态转 `closed` 或 `failed` |
| 录像开始失败且策略要求录像 | 不建立图形连接，fail-closed |
| 录像 finalize 失败 | 图形连接可关闭，但录像状态为 `failed`，进入补偿/告警队列 |
| 重复 ticket | 第二次请求返回稳定的已消费/已过期错误 |
| API Pod 重启 | 租约状态从数据库恢复；gateway heartbeat 超时后由清理任务关闭孤儿连接 |

所有重试必须有上限、退避和租约级幂等键；禁止无限重连或重复创建录像对象。

## 7. 部署与发布

### Compose

- 新增可选 `guacd` 服务，默认不开启，不影响 SSH/K8s/DB；
- API 通过内部网络访问 `guacd`，不直接暴露 `guacd` 端口到宿主机；
- 本地录像使用专用 volume；
- Compose smoke 只验证配置、健康检查和 ticket/recording adapter wiring，不伪装成真实 Windows RDP 验收。

### Helm

- 新增 `graphicalGateway.enabled=false` 默认关闭；
- 启用时单独 Deployment/Service、NetworkPolicy、资源限制和录像存储配置；
- API Deployment 不因 graphical gateway 不可用而启动失败，但图形租约必须 fail-closed；
- 启用图形能力需要显式版本锁定和镜像 digest，不允许 `latest`。

### 回滚

关闭 `graphicalGateway.enabled` 即停止新图形会话；已存在会话先按租约 TTL 和关闭流程收口。回滚不修改 SSH/K8s/DB 的 resolver、迁移或审计链。

## 8. 验证门槛

### 不依赖外部主机的验证

- lease 状态机：授权、过期、重复消费、跨租户、跨资产和幂等关闭；
- graphical gateway adapter：超时、认证失败、断线、重试上限和错误码映射；
- Guacamole protocol：握手、协议选择、ticket 绑定和 WebSocket 关闭；
- 录像 store：begin/finalize/abort、hash、半成品不可播放和租户隔离；
- 审计：开始/结束/失败/录像失败不泄露凭据；
- 静态安全门禁：无 shell 拼接、无明文 secret、无长期 URL token。

### 真实依赖验证

- 固定版本的 `guacd` 容器连接测试 RDP 和 VNC 测试服务；
- 至少一台 Windows RDP 和一台 VNC 目标验证 TLS/认证/断线/录像；
- 录像播放、内容 hash、对象存储生命周期和清理任务；
- 并发连接、CPU/内存、带宽、录像吞吐和 gateway 重启恢复。

在真实依赖验证完成前，#t70 只能标记为“设计完成 / 实现未完成”，不能标记 QA SHIP。

## 9. 待批准决策

以下决策需在进入实现前确认：

1. 是否接受 `guacd` 作为第一版 RDP/VNC gateway；
2. graphical WebSocket 是由独立 gateway 暴露，还是由 JanusGate API 代理；
3. 录像是否对所有 RDP/VNC 会话强制要求，还是由租户策略选择；
4. 生产首选对象存储是 S3-compatible、OSS，还是专用持久卷；
5. 第一版是否只做 RDP/VNC exec + 录像，暂不做会话共享、端点路由和高级重定向策略。

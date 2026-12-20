# K8s 连接器通道（exec / 交互 PTY / attach）

#t72 在 Connector 进程内实现了真实的 Kubernetes 通道（`backend/app/connectors/k8s_exec.py`），把「在 Pod 中执行一条命令」映射为一条对齐 #t46 命令事件管线的 `CommandEvent`，与 SSH 通道复用同一条命令审计管线。通道走 WebSocket 上的 `v4.channel.k8s.io` 子协议（stdin/stdout/stderr/error 单字节通道多路复用），基于纯 Python 的 `websockets`，不 fork `kubectl` 子进程。

## 语义要点

- **一次性 exec（非默认）**：`K8sExecChannel.run_command` 仍是「一次 `exec` 一条命令」独立 WebSocket；`run_script` 按序各建一次。交互式 PTY/attach 见下节长连接。
- **命令包裹**：操作员命令默认经 `/bin/sh -c <command>` 包裹为 argv（可通过 `exec_shell` 覆盖）。命令事件记录的 `command` 是**操作员命令原文**，而非包裹后的 argv。
- **退出码解析**：进程结束时 API Server 在 error 通道（channel 3）回传一个 `metav1.Status` 对象。`status == "Success"` 记为退出码 `0`；非零退出时从 `details.causes` 中 `reason == "ExitCode"` 的 cause 解析退出码。无法解析（无状态帧 / 非 JSON / 失败但未带退出码）时 `exit_code` 为 `null`，与 `CommandEvent` 契约一致。

## 安全约束

以下约束逐条对应 roadmap #t72「namespace 作用域强制生效」与 §3.6.3 的历史问题，均由 `backend/tests/connectors/test_k8s_exec.py` 证明关闭。

- **namespace 作用域强制**：通道以 `NamespaceScope`（授权 namespace 集合）授权。目标 namespace 不在集合内一律拒绝（`K8S_NAMESPACE_FORBIDDEN`），且在**建连之前**即阻断——即使调用方透传了越权的 `K8sTarget`，也绝不会向该 namespace 发起 exec。作用域应来自授权模型（资产授权 / #t68 namespace 作用域），不得由不可信输入直接构造。
- **TLS 强校验**（对标 SSH 的 P0#17 主机密钥强校验）：API Server 证书由调用方预置的 CA（`server_ca`，PEM）严格校验且校验主机名（`check_hostname` + `CERT_REQUIRED`）。未提供 CA 一律拒绝（`K8S_TLS_CA_MISSING`），绝不 trust on first use，也不暴露任何关闭校验的开关；不可信证书在握手阶段失败（`K8S_TLS_HANDSHAKE_FAILED`）。`api_server` 必须为 `https://`，明文 `http://` 被拒绝（`K8S_INSECURE_TRANSPORT`）。
- **凭据仅内存、不经命令行/URL**（对标 P0#15 / P0#16）：Bearer token 仅在内存持有、经 `Authorization` 请求头发送，绝不进入 URL query 或任何命令行；`K8sCredential` 的 token 字段在 `repr` 中屏蔽，避免日志、异常回溯与审计意外泄露。
- **库异常 detail**：握手、建连和 TokenRequest 的底层异常进入 `K8sChannelError.detail` 时只保留异常类名。原文经脱敏日志留下。连接超时和带 HTTP 状态码的固定提示保持原句。

## 命令事件入库端点

通道每执行一条命令即产生一条 `CommandEvent`（对齐 #t46 命令事件管线契约），字段与 SSH 通道同构：`sequence`（会话内单调递增序号）、`command`（命令原文）、`exit_code`（退出码，无法获取为 `null`）、`output_excerpt`（合并 stdout/stderr 并截断至 4096 字符的输出摘要，stderr 保留独立预算以保住失败取证）。

事件通过与 SSH 通道一致的端点入库，由注入的 `CommandEventSink` 投递：

```text
POST /api/v1/connectors/{connector_id}/session-recordings/{recording_id}/commands
```

## 目标与凭据

- **`K8sTarget`**：`api_server`（`https://host:port`）、`namespace`、`pod`、`container`（可选，`None` 时由 API Server 选默认容器）、`server_ca`（严格校验用的 CA PEM）。
- **`K8sCredential`**：`token`（ServiceAccount / OIDC Bearer token，内存字符串，`repr` 屏蔽）。
- **`NamespaceScope`**：`namespaces`（被授权的 namespace 名称集合）。

## 交互式 PTY 与 attach（#t72）

同一 `v4.channel.k8s.io` 帧协议上扩展了长连接会话（`backend/app/connectors/k8s_interactive.py`）：

- **交互终端（默认）**：`pods/exec` + `stdin=true` + `tty=true`，默认命令 `/bin/sh`；同一 WebSocket 上 `write_stdin` / `read_output` / `resize`（channel 4）。非「一命令一连」。
- **附加到容器**：`pods/attach` 最小流式（stdin/tty 对齐）；无 `command` 参数。错误容器 / namespace 越权在建连前拒绝（`K8S_CONTAINER_FORBIDDEN` / `K8S_NAMESPACE_FORBIDDEN`），不泄露 token。
- **一次性 `run_command` exec**：仍由 `K8sExecChannel` 提供并保持回归；控制台建连弹层默认「交互终端」，不把一次性 exec 作为默认入口。
- **审计**：会话建立 / 结束 / 失败经命令事件管线投递 `k8s.{pty|attach}.session_{start|end|fail}`，输出仅摘要；Bearer token 不进 URL / 日志。网关侧既有 `session.active` / `session.closed` / `session.failed` 生命周期事件不变。
- **控制台 IA**：现有建连弹层增加「方式」（交互终端 / 附加到容器）；Namespace 只读；Pod 必选；容器可选。缺 HTTPS/CA/ns 时在连接抽屉内提示并禁用建连。会话列表在 attach 会话上提示「已附加到容器」。不新开主导航；不做 port-forward / cp / logs -f / 集群浏览器 / 关 TLS。

## 已知边界

- **#t68 TokenRequest 已 QA SHIP**：账号可开启 `use_token_request`；建连时 Vault 仅提供 bootstrap，由 `AssetVaultSessionConnectionResolver` 经 K8s TokenRequest API 签发短期会话令牌（TTL 默认 900，夹紧 60..3600），失败 fail-closed「无法连接」且不回退长期 token。本通道仍只消费传入的会话 token，不负责签发与轮换。
- 与会话网关的接线（`session_runtime.py` 的 `ConnectorSessionMode.K8S`）沿用 SSH 通道已建立的 `SessionConnectionResolver` + `ConnectorScheduler` 边界。**#t72 生产 resolver**：从资产读取 API URL、预置 CA、单一 namespace；从建连弹层接收 pod（必选）、container（可选）、`k8s_stream_mode`（`pty` 默认 / `attach` / 非默认 `exec`）；建连前列 Running Pod 校验 pod/容器。HTTPS + CA 缺失一律「无法连接（需要 HTTPS 和 CA）」，在抽屉内展示；缺 namespace / 越权 / 错误容器一律「无法连接」。Pod 不落库。不是集群浏览器。
- **环境约束**：契约测试覆盖 PTY/attach/fail-closed；真集群现场交互证据不足时保持「代码已合入，现场未验收」，不假装 §4 该项已现场完成。浏览器端完整 xterm 字节桥接若未单独产品化，控制台仍走既有会话页 + 连接器侧长连接能力。

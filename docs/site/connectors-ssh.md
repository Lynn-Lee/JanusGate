# SSH 连接器通道

#t69 的 SSH 执行通道在 `backend/app/connectors/ssh_channel.py`，并接到生产 `AssetVaultSessionConnectionResolver`。通道使用 `asyncssh`，不启动 `ssh` 或 `sshpass`。命令结果进入命令事件管线。

## 安全约束

以下约束逐条对应 §3.6.3 的历史问题，均由 `backend/tests/connectors/test_ssh_channel.py` 证明关闭。

- **P0#7 弱算法**：仅协商 `MODERN_KEX_ALGS` / `MODERN_ENCRYPTION_ALGS` / `MODERN_MAC_ALGS` / `MODERN_HOST_KEY_ALGS` 白名单内的现代算法。服务端只提供 SHA-1 MAC、CBC 等弱算法时，协商直接失败并抛出 `SSH_ALGORITHM_NEGOTIATION_FAILED`。
- **P0#15 私钥落盘**：私钥仅以内存字节/字符串经 `asyncssh.import_private_key` 加载，全程不写临时文件、不引用磁盘路径。`SshCredential` 的私钥与密码字段在 `repr` 中屏蔽，避免日志、异常回溯与审计意外泄露。
- **P0#16 凭据经命令行**：凭据作为库调用参数传入，无子进程、无命令行参数。同时显式关闭 SSH agent（`agent_path=None`）、默认密钥扫描与用户 `ssh_config`（`config=None`），杜绝磁盘凭据来源。
- **P0#17 AutoAddPolicy**：`known_hosts` 由调用方提供的可信主机公钥严格构造。未知或不匹配的主机密钥一律拒绝连接（`SSH_HOST_KEY_REJECTED`），绝不 trust on first use。
- **库异常 detail**：`asyncssh` 等底层异常进入 `SshChannelError` 或 `SshSessionError` 的 detail 时只保留异常类名。原文经脱敏日志留下。连接超时和复制被拒绝等固定提示保持原句。会话响应仍优先读稳定 `.code`。

## 算法白名单要点

白名单在模块常量中集中声明，只保留现代套件：

- **密钥交换**：curve25519 / curve448、NIST ECDH、`diffie-hellman-group14-sha256` 及以上，以及后量子混合 `mlkem768x25519-sha256`；排除全部 SHA-1、`group1`、`gss-*` 与 `*.ssh.com` 遗留项。
- **对称加密**：仅 AEAD 与 CTR（`chacha20-poly1305`、`aes*-gcm`、`aes*-ctr`）；排除 CBC、arcfour、3des、blowfish、seed。
- **MAC**：仅 SHA-2（优先 ETM 变体）；排除 hmac-md5、hmac-sha1 及全部变体。
- **主机密钥**：ed25519 / ed448、NIST ECDSA、`rsa-sha2-256/512`；排除 `ssh-rsa`(SHA-1) 与 `ssh-dss`。

## 命令事件入库端点

通道每执行一条命令即产生一条 `CommandEvent`（对齐 #t46 命令事件管线契约），字段与入库端点的 `SessionCommandEventCreate` 一致：`sequence`（会话内单调递增序号）、`command`（命令原文）、`exit_code`（退出码，无法获取为 `null`）、`output_excerpt`（截断至 4096 字符的输出摘要）。

事件通过以下端点入库：

```text
POST /api/v1/connectors/{connector_id}/session-recordings/{recording_id}/commands
```

请求体示例：

```json
{
  "sequence": 0,
  "command": "id",
  "exit_code": 0,
  "output_excerpt": "uid=0(root) gid=0(root)"
}
```

`SshChannel.run_command` / `run_script` 通过注入的 `CommandEventSink` 投递事件，由 Sink 实现负责将事件 POST 到该端点；Sink 实现需保证幂等或按 `sequence` 去重。

## 交互式 PTY 通道与命令流解析

SSH 和 Kubernetes 交互终端由服务端选择模式。创建或更新审批策略时，按资产和账号选择目标并设置 `terminal_mode`。多个匹配策略中只要有一条要求按行受控，签发的授权就保留该限制。浏览器无法通过输入帧切换策略。两种模式都校验登录、资产和账号范围、授权期限及会话状态。SSH 仍要求已审批的主机公钥，Kubernetes 仍校验 CA 和命名空间。

| 模式 | 输入与拦截边界 | 录像和审计 |
| --- | --- | --- |
| `raw_pty`（默认） | 打开交互通道即就绪，无需更改目标 shell 或提示符。键盘字节直接送往目标，支持 vi、top、Tab、Ctrl-C、中文、窗口缩放和 sudo 提示。**逐行拒绝、命令复核与输出掩码不在透传路径上执行**。 | 记录目标输出和尺寸变化。输入仅用于旁路还原有回显的命令，摘要尽力匹配，无法准确还原补全、历史编辑、全屏程序或多行粘贴。无回显输入不写入录像。 |
| `line_buffered` | 服务端按行编辑，回车后复核授权并在执行前检查命令策略。拒绝时只显示拒绝标记。限制作用于提交的命令行，不能约束获准程序内部执行的每一步。全屏交互、补全、交互式口令和运行中中断不适用。 | 保存经过脱敏的命令和输出摘要，回放为命令级重建。 |

原始录像会包含屏幕上实际出现的敏感值。请限制录像读取权限和持久卷访问。原始模式每次接入生成一段 asciicast v2，使用图形录像相同的本地卷或 S3 配置。创建、追加或封存失败时关闭会话并释放连接器。回放前校验审计链中的文件与命令摘要。旧版命令级录像仍可读取。

## SFTP 文件传输与传输审计

`backend/app/connectors/ssh_sftp.py` 在同一安全连接之上提供 SFTP 传输（`SftpChannel`，安全约束不放宽），每次上传/下载产出一条 `FileTransferEvent` 传输审计事件投递到下游 sink。

- **审计字段**：`remote_path`、`direction`（`upload`/`download`）、`size_bytes`、`sha256`、`status`（`success`/`failed`）、`error_code`。携带 SHA-256 摘要与字节数，便于并入 #t61 的 hash chain 与 WORM 归档（#t78 约束）。
- **失败可见**：传输失败时先投递一条 `status=failed` 的事件再抛出类型化错误（`SSH_SFTP_UPLOAD_FAILED` / `SSH_SFTP_DOWNLOAD_FAILED`），保证失败传输在审计中不丢失。
- **落库**：`POST /api/v1/connectors/{connector_id}/file-transfers` 把传输事件写入审计 hash chain。列表接口是 `GET /api/v1/audits/file-transfers`。
- **分块流式（C-8，S-13）**：上传/下载按 `SFTP_TRANSFER_CHUNK_BYTES`（默认 256 KiB）分块读写并增量计算 SHA-256 与字节计数，内部工作内存只与块大小相关，不再整文件入内存。另提供流式 API `upload_stream(remote_path, chunks)`（异步字节迭代器）与 `download_stream(remote_path)`（异步产出块）。`upload_bytes`/`download_bytes` 保留并走分块路径。单次传输超过 `SFTP_MAX_TRANSFER_BYTES`（默认 100 MiB）时 fail-closed，抛稳定码 `SSH_SFTP_TRANSFER_TOO_LARGE` 并投递 `status=failed` 事件（`sha256` 空串），不静默截断。两项配置启动校验 >0。成功事件的 `sha256`/`size_bytes` 与方向/状态语义不变。

用系统 `ssh` / `scp` / `sftp` 客户端接入见[原生 SSH 代理网关](native-ssh-gateway.md)，它复用本页的目标连接约束。

## 主机密钥采集（scan → 审批 → 固定）

严格主机密钥校验（P0#17）要求 `SshTarget` 预置可信主机公钥，而这个 key 需要一条安全的获取途径。`backend/app/connectors/ssh_hostkey.py` 提供堡垒机常见的「采集主机密钥」步骤：

- **`scan_host_key(host, port)`**：仅完成密钥交换取回目标主机公钥即断开，**不做用户认证、不信任该 key**。返回 `HostKeyScan`（`key_type`、`public_key` 单行、`SHA256:` 指纹）。
- **闭环**：管理员带外核对 `fingerprint` 并审批后，`public_key` 即可作为 `SshTarget.trusted_host_key` 固定，启用严格校验。
- **采集期强制现代算法**：只提供弱算法（如 SHA-1 KEX）的服务器在协商阶段被拒绝（`SSH_HOST_KEY_SCAN_FAILED`），不会被采集固定，与通道的 P0#7 约束一致。
- **SSRF 注意**：`scan_host_key` 会向传入 `host` 发起连接，调用方须先用资产白名单 / SSRF 防护校验 `host`，不得透传不可信输入。

## 接线到会话网关（进程内）

`backend/app/connectors/session_runtime.py` 把上述连接器能力接到会话网关 `SessionGatewayService` 的 `CONNECTING → ACTIVE` 环节。

- **进程边界**：`ConnectorScheduler` 这个协议就是连接器进程边界——生产环境 `dispatch` 是发往远端连接器的 RPC。`ConnectorRuntimeScheduler` 是它的**进程内实现**（dev / 单机 / 测试）：在同进程内解析目标 + 凭据并打开真实通道。要换远端形态，另写一个实现 `ConnectorScheduler` 的传输类即可，网关无需改动。
- **凭据边界**：网关只向 `dispatch` 传身份（`ConnectorDispatchRequest`：tenant/subject/asset/account/protocol），**不持有凭据**；凭据仅在连接器侧经 `SessionConnectionResolver` 解析后出现。
- **生命周期**：`ConnectorSessionRuntime` 按 `ConnectorSessionMode`（`exec`/`interactive`/`sftp`）打开对应通道并登记；网关会话 `close`/`revoke` 时通过 `release` 释放连接器会话（释放失败降级为审计事件，不阻断关闭，另有心跳租约兜底回收）。
- **生产装配**：默认 HTTP 装配使用 `AssetVaultSessionConnectionResolver`。SSH 使用已批准主机密钥，不信任第一次见到的密钥。同一 resolver 也解析 K8s、数据库和图形协议。测试可以注入 Noop 或假 resolver。未批准、拒绝或不匹配的主机密钥一律显示「无法连接」。

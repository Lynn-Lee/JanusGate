# 原生 SSH 代理网关

用系统自带的 `ssh`、`scp`、`sftp` 连接资产，授权、录像和审计与 Web 终端走同一套代码。默认关闭。

## 启用

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `SSH_GATEWAY_ENABLED` | `false` | 只在 `SERVICE_ROLE` 为 `gateway` 或 `all` 的进程监听，`control_plane` 不监听 |
| `SSH_GATEWAY_HOST` / `SSH_GATEWAY_PORT` | `0.0.0.0` / `2222` | 监听地址与端口 |
| `SSH_GATEWAY_HOST_KEY_PATH` | 空 | 网关主机私钥（PEM 或 OpenSSH，无口令）。生产必填，缺失则启动失败；开发留空时每次启动临时生成 |
| `SSH_GATEWAY_BANNER` | 空 | 认证前展示的提示 |
| `SSH_GATEWAY_MAX_CONNECTIONS` | `100` | 单进程同时连接数，超出直接断开 |
| `SSH_GATEWAY_LOGIN_GRACE_SECONDS` | `60` | 认证超时 |

启用后 `/health/ready` 增加 `checks.ssh_gateway`。

生成主机私钥，并把指纹发给用户核对：

```bash
ssh-keygen -t ed25519 -N '' -f ssh_host_ed25519_key
ssh-keygen -lf ssh_host_ed25519_key.pub
```

所有网关副本必须使用同一把私钥。轮换私钥后，客户端需要更新 `known_hosts`。

### Docker Compose

默认编排不发布 SSH 端口。叠加 `docker-compose.ssh.yml` 启用：

```bash
docker compose -f docker-compose.yml -f docker-compose.ssh.yml up -d
```

生产在 `.env` 里设 `SSH_GATEWAY_HOST_KEY_DIR=/path/to/keys` 和 `SSH_GATEWAY_HOST_KEY_PATH=/etc/janusgate/ssh/ssh_host_ed25519_key`。私钥须能被容器内 UID 1000 读取。端口默认只发布到回环地址，远程访问调整 `JANUSGATE_BIND_ADDRESS`；宿主 2222 被占用时改 `SSH_GATEWAY_PUBLISH_PORT`。

HA 不叠加上述文件，而是用 `docker-compose.ha.yml`：设 `SSH_GATEWAY_ENABLED=true` 和同样的两个私钥变量，启动时加 `--profile ssh`，由 `ssh-proxy` 在两个网关副本间做 TCP 分发。

### Helm

```bash
kubectl create secret generic janusgate-ssh-hostkey --from-file=ssh_host_ed25519_key
helm upgrade --install janusgate deploy/helm/janusgate \
  --set sshGateway.enabled=true \
  --set sshGateway.hostKey.existingSecret=janusgate-ssh-hostkey
```

Chart 另建 `<fullname>-ssh` Service，默认 `ClusterIP`，按需设 `sshGateway.service.type`。Ingress 不承载原始 TCP。

## 用户名写法

```
[租户/]用户名[@账号]@资产
```

| 写法 | 含义 |
| --- | --- |
| `alice@web-01` | 用户 `alice` 连资产 `web-01`，账号取唯一有权的那个 |
| `alice@deploy@web-01` | 指定资产账号 `deploy`（账号名或账号 ID） |
| `acme/alice@web-01` | 指定租户。用户名全局唯一，省略时取该用户所在租户 |
| `alice@17`、`alice@10.0.0.5` | 资产 ID、资产名称或地址；纯数字优先按 ID |

匹配到多个有权的资产或账号时拒绝连接并列出可选项。无权和不存在返回同一句提示。用户名、账号和资产名里不能含 `@`。

```bash
ssh -p 2222 alice@web-01@gateway.example.com
ssh -p 2222 -l 'alice@deploy@Web Server 01' gateway.example.com
ssh -p 2222 alice@web-01@gateway.example.com 'uptime'
scp -P 2222 ./app.tar.gz alice@web-01@gateway.example.com:/tmp/
sftp -P 2222 alice@web-01@gateway.example.com
```

## 认证

- 口令认证，认证源与 Web 登录一致（本地、LDAP、RADIUS），共用登录限流、登录 ACL 和登录审计。
- TOTP 用户走 keyboard-interactive，依次输入口令和动态码。动态码不可重放。
- 安全密钥、短信、邮件二次验证无法在原生客户端完成，这类账号会被拒绝，请使用 Web 控制台。
- 暂不支持 SSH 公钥登录（系统没有用户公钥登记功能）。
- 用户需要 `sessions:connect` 权限。

## 授权

- 有常驻授权（永久 AssetPermission 且无需审批）时直接连接。
- 否则使用本人有效的 JIT grant。限次 grant 在目标通道建立成功时扣次；目标连不上、命令被拒绝、录像初始化失败都不扣。
- 每条原生连接是一条独立会话，重新连接会再扣一次。
- 一条连接只承载一个会话通道。开启了 `ControlMaster` 复用的客户端要对网关关闭它。
- 策略要求按行受控（`line_buffered`）的会话拒绝原生接入。
- 不支持端口转发、agent 转发、X11 和不带 PTY 的交互 shell（`ssh -T`）。

会话进行中，管理员强制终止、grant 撤销或到期、用户停用、空闲超时都会在约 1 秒内断开客户端和目标连接。空闲超时按租户设置：交互 shell 只计键盘输入，`exec` 和文件传输的数据流动也算活动。原有限制保留：撤销常驻 AssetPermission 不会打断已建立的会话。

## 命令策略

- `ssh … '命令'` 在执行前过命令过滤 ACL，拒绝的命令不下发，记 `session.command.rejected`。高危类别无 ACL 放行时默认拒绝。
- 交互 shell 是原始字节透传，与 Web 终端一致，不拦截按键；有回显的命令行写入命令索引。
- 命令过滤只检查 `exec` 的命令行，不检查经标准输入喂给远端解释器的内容（如 `… 'bash' < script.sh`）。输出进录像，输入只记长度和 SHA-256。

## 文件传输

现代 `scp` 和 `sftp` 走 SFTP 子系统，权限与 Web SFTP 相同：读需要 `sftp:read` 或 `sftp:write`，改动需要 `sftp:write`。内置普通用户角色不带这两个权限。单文件上限为 `SFTP_MAX_TRANSFER_BYTES`。符号链接、硬链接、`statvfs` 不开放。

每次传输写 `session.file_transfer` 审计事件（路径、大小、SHA-256、结果）。续传或乱序读写时摘要留空。录像里记录操作与结果，不记录文件内容。

旧协议 `scp -O` 在目标机上执行 `scp -t/-f` 命令，因此还要过命令策略：默认按高危拒绝，需要用命令 ACL 显式放行 `scp`。它的审计事件记录协议流的字节数和摘要，下载内容会进入录像。只接受单一的 `-t` / `-f` 传输命令（单个目标路径，不含 shell 操作符或展开），其他以 `scp` 开头的命令，以及经赋值前缀、包装命令（如 `exec`、`env`、`nohup`）、展开分组或 shell 解释器（如 `sh -c`、`eval`）间接执行 `scp` 的命令，一律拒绝。优先用默认的 SFTP 模式。

## 录像与审计

每条会话生成 asciicast v2 录像，SHA-256 封存到租户审计链，回放入口与 Web 终端相同。录像无法初始化时拒绝连接；写入失败时立即断开，未落盘的输出不发给客户端。

审计事件：`auth.login.succeeded` / `auth.login.failed`、`session.active`、`session.native_ssh.opened`、`session.native_ssh.denied`、`session.recording.sealed`、`session.closed`。

## 多副本与停机

会话租约、实例心跳和孤儿回收沿用[独立连接网关](../architecture/15-standalone-connection-gateway-ha-adr.md)。副本故障时已建立的连接中断，客户端重连到其他副本。停机时先停止接入，收尾并封存在途会话。

## 已知边界

- 网关看到的客户端 IP 是 TCP 对端地址，不解析 PROXY protocol。经四层负载均衡时，按 IP 的登录限流和策略看到的是均衡器地址。
- 验收范围是 OpenSSH 客户端对 Linux OpenSSH 目标。Windows 客户端（PuTTY、WinSCP）和跨节点生产环境尚未验收。

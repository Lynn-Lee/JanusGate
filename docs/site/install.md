# JanusGate 安装手册

本手册覆盖最小可重复部署路径。生产环境不得把真实密钥、数据库连接串、license signing secret、license validation token 或 license private key 写入 Git、ConfigMap 或普通 values 文件。离线公钥验签模式只在部署环境注入 `JANUSGATE_LICENSE_PUBLIC_KEY`，签名私钥必须保存在授权系统外部；外部授权服务模式只允许通过 Secret 注入 `JANUSGATE_LICENSE_VALIDATION_TOKEN`。

## 本地 Docker Compose

1. 生成 `.env`：

   ```bash
   cp .env.example .env
   python -c 'import secrets; print(secrets.token_hex(32))'
   ```

2. 将生成值写入 `.env` 的 `SECRET_KEY`，并设置 `POSTGRES_PASSWORD`。

   如需本地验证 enterprise license，可设置 `JANUSGATE_EDITION=enterprise`、`JANUSGATE_LICENSE_VERIFIER=hmac|ed25519|external-http`、`JANUSGATE_LICENSE_KEY`，并按验签模式提供 `JANUSGATE_LICENSE_SIGNING_SECRET`、`JANUSGATE_LICENSE_PUBLIC_KEY`，或 `JANUSGATE_LICENSE_VALIDATION_URL` + `JANUSGATE_LICENSE_VALIDATION_TOKEN`；也可由管理员调用 `POST /api/v1/admin/license-config` 写入持久化配置。不要把 license key、signing secret、validation token 或私钥提交到 Git。

3. 启动：

   ```bash
   docker compose up --build -d
   curl -fsS http://localhost:8000/health
   ```

4. 停止：

   ```bash
   docker compose down
   ```

### 镜像仓库

默认是 Docker Hub。只改前缀，镜像名、tag 和 `@sha256` 不变。

- `JANUSGATE_IMAGE_REGISTRY` 默认 `docker.io/library`，用于 `postgres`、`redis`、`python`，并作为 Compose 的 `BASE_REGISTRY` 构建参数。
- `JANUSGATE_GUACD_REGISTRY` 默认 `docker.io/guacamole`，后面接 `/guacd`。
- `BASE_REGISTRY` 是 Dockerfile 参数，默认 `docker.io/library`。

中国大陆可先把同一张 index 镜像同步到自己的 ACR 命名空间，再设 `JANUSGATE_IMAGE_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。仓库路径是 `<namespace>/postgres`、`<namespace>/redis`、`<namespace>/python`，变量只写到命名空间。guacd 设 `JANUSGATE_GUACD_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。digest 只有在整份多架构 index 原样复制时才一致：用 `docker buildx imagetools create`、`skopeo copy --all --preserve-digests` 或 `crane copy`。`docker pull` 单架构再 tag、push 会换掉 index digest。

离线复制加上 `--preserve-digests`，digest 被改掉时命令会失败。四张镜像的 index digest：

- `python:3.12-slim-bookworm`（构建基础镜像）`sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258`
- `postgres:16-alpine` `sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea`
- `redis:7-alpine` `sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499`
- `guacamole/guacd:1.6.0`（图形网关）`sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f`

有网机器：`skopeo copy --all --preserve-digests docker://docker.io/library/postgres@sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea oci-archive:postgres.tar`。内网仓库：`skopeo copy --all --preserve-digests oci-archive:postgres.tar docker://<internal>/<namespace>/postgres:16-alpine`。skopeo 的源引用写成 `镜像名@sha256`。tag 写在推送目标上。python 和 redis 同样处理。guacd 源是 `docker://docker.io/guacamole/guacd@sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f`。

单机、没有内网仓库时，经典 Docker 镜像库在 `docker load` 之后没有 RepoDigest，Compose 的 `@sha256` 会再去拉取并失败。在离线机器上跑一个 `registry:2`。这张镜像没有 digest 钉扎：有网机器执行 `docker save registry:2 -o registry.tar`，离线机器执行 `docker load -i registry.tar`；也可以 `skopeo copy docker://docker.io/library/registry:2 docker-daemon:registry:2`。然后只绑定回环地址，不得暴露到其他网卡：

```bash
docker run -d --restart=always -p 127.0.0.1:5000:5000 --name registry registry:2
```

本地仓库是明文 HTTP。推送到它的每条 `skopeo copy` 都要加 `--dest-tls-verify=false`，目标路径和下面两个变量一致：`JANUSGATE_IMAGE_REGISTRY=localhost:5000/library`，`JANUSGATE_GUACD_REGISTRY=localhost:5000/guacamole`。

```bash
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:postgres.tar docker://localhost:5000/library/postgres:16-alpine
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:redis.tar docker://localhost:5000/library/redis:7-alpine
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:python.tar docker://localhost:5000/library/python:3.12-slim-bookworm
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:guacd.tar docker://localhost:5000/guacamole/guacd:1.6.0
```

也可以改用 containerd image store。`docker pull --platform` 加 `docker save` / `docker load` 只带一个平台，这四张应用镜像的 digest 会变。

## Helm 安装

先创建 Secret：

```bash
kubectl create namespace janusgate
kubectl create secret generic janusgate-backend-secret \
  -n janusgate \
  --from-literal=SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')" \
  --from-literal=DATABASE_URL="postgresql+asyncpg://janusgate:${JANUSGATE_DB_PASSWORD}@postgresql:5432/janusgate" \
  --from-literal=JWT_ALGORITHM="HS256" \
  --from-literal=ACCESS_TOKEN_EXPIRE_MINUTES="30" \
  --from-literal=REFRESH_TOKEN_EXPIRE_DAYS="7"
```

安装或升级：

```bash
helm upgrade --install janusgate deploy/helm/janusgate \
  -n janusgate \
  --set image.repository=ghcr.io/lynn-lee/janusgate-backend \
  --set image.tag=0.1.0 \
  --set secret.existingSecret=janusgate-backend-secret \
  --set config.redisUrl='redis://redis-master:6379/0'
```

验证：

```bash
kubectl rollout status deployment/janusgate -n janusgate
kubectl port-forward svc/janusgate 8000:8000 -n janusgate
curl -fsS http://localhost:8000/health
```


## Vault / 合规云 KMS（#t50 / #t54）

正式云厂商默认 **AWS KMS**（同账号 CMK）。本地 AES 与 `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` **不满足**正式云要求。

Vault envelope（DEK wrap/unwrap）：

```bash
KMS_PROVIDER=aws-kms
KMS_KEY_ID=alias/janusgate-vault   # 或 CMK ARN；证据中可 redact
KMS_AWS_REGION=ap-southeast-1
# 可选：KMS_AWS_ENDPOINT_URL=https://kms.ap-southeast-1.amazonaws.com
# 凭证：AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_SESSION_TOKEN 或 IAM 角色
```

SOC2 `report_signature`（GenerateMac / VerifyMac，需 **HMAC** 规格 CMK，可与 vault 对称 CMK 分离）：

```bash
COMPLIANCE_REPORT_SIGNER_PROVIDER=aws-kms
COMPLIANCE_REPORT_AWS_KMS_KEY_ID=alias/janusgate-compliance-mac
COMPLIANCE_REPORT_AWS_KMS_REGION=ap-southeast-1
COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM=HMAC_SHA_256
```

WORM 外部归档：

```bash
COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http
COMPLIANCE_REPORT_WORM_ARCHIVE_URL=https://worm.example.internal/archive
COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN=...   # 仅 Secret 注入
```

现场 blocker：无 AWS CMK 权限时无法出具真实 wrap/unwrap 与云签章证据；非 dev Vault HTTPS 仍需目标集群。可用 `scripts/phase4-aws-kms-field-smoke.py` 探测环境并打印 redact 后的配置摘要。

## 自动化 worker

API 进程不拉起自动化作业。单独的进程入口是 `python -m app.worker`（`backend/app/worker/__main__.py`）。

存活心跳和就绪文件是两个文件：

- 存活心跳读环境变量 `WORKER_HEARTBEAT_FILE`，默认 `/tmp/janusgate-worker.heartbeat`。进程还在就 touch，包括空闲阻塞、在途作业和 Redis 退避重连。两次更新的最大间隔是 **15 秒**。存活探针看这个文件的 mtime，阈值要大于 15 秒。退避期间它继续更新，重连不会把进程杀掉。
- 就绪文件读环境变量 `WORKER_READY_FILE`，默认 `/tmp/janusgate-worker.ready`。只有 Redis 已连上且消费组已就绪时，每一轮循环 touch 一次，间隔同样不超过 15 秒。进入退避时删除这个文件，重连成功后再恢复。重连期间 Pod 未就绪，但还活着。
- 根文件系统只读，容器里只有 `/tmp` 这个 emptyDir 可写。存活心跳、就绪文件和 `ANSIBLE_RUNTIME_ROOT` 解析后必须在 `/tmp` 下，否则进程以退出码 1 结束，不往别处建目录。部署约定是 `ANSIBLE_RUNTIME_ROOT=/tmp/janusgate-ansible-runtime`，以 uid 1000 运行。应用配置里的默认 runtime 目录保持不变。

消费和续约：

- 每次入队前都执行 `XGROUP CREATE <stream> <group> $ MKSTREAM`，不按进程缓存，这样流被淘汰后重建也能再把组建上。忽略 `BUSYGROUP`，不移动游标。起始 id 固定是 `$`，不用 `0`。建组前已经在流里的消息不重放；那些从未执行的 queued 行由 runbook「首次启用前的 queued 行」收口。组一旦建好，之后写入的消息都不会被跳过。
- Redis 不可用时入队返回 **503**，`code` 为 `AUTOMATION_QUEUE_UNAVAILABLE`。不会返回成功，也不会把 Redis 异常原文放进响应。
- consumer 名是主机名或 Pod 名（`HOSTNAME`）加上 pid。流是 `janusgate:automation:jobs`，组是 `janusgate-automation-workers`。
- 取回最小空闲是 `ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS + 60` 秒，默认 **360 秒**。已知最长硬超时是 playbook 与 adhoc 的 300 秒。轮换、备份和 SSH 账号作业没有更长的硬超时，处理函数里也没有重试循环。
- 作业在跑时不 `XREADGROUP`、不 `XAUTOCLAIM`。每一轮对自己手上的消息做 `XCLAIM <stream> <group> <self> 0 <id> JUSTID`。间隔是循环上限，默认不超过 **15 秒**，远小于 360 秒。存活心跳的 mtime 不会重置 PEL 空闲时间，这次续约才会。其它副本因此拿不走在跑的消息。硬超时只是补充。
- 续约失败就停掉在途作业，不 ack，计数 `janusgate_automation_claim_renewal_cancellations_total`。两种情况：`XCLAIM JUSTID` 返回空（消息已经不在 PEL）；或者距上次续约成功达到 `AUTOMATION_RENEW_SAFETY_SECONDS`（默认 **240 秒**）。handler 在宽限内结束时循环可以继续。宽限后任务仍 pending 时进程以非 0 退出，不再派发新消息，并计入 `janusgate_automation_abandoned_handler_exits_total`。窗口、循环片长和停机宽限之和必须严格小于取回最小空闲：240 + 15 + 45 = 300 < 360。连接错误仍按退避重试。退避的每一片睡眠也按剩余安全窗口封顶，不会在窗口还剩不到 15 秒时再睡满一个循环片长。窗口一到就取消，避免 Redis 中断到取回空闲时两个副本跑同一条 playbook 或改密。
- 每种作业都有可配置的作业级硬超时，包住整个 handler，默认 **300 秒**（`AUTOMATION_JOB_TIMEOUT_SECONDS`，也可用 `AUTOMATION_TIMEOUT_PLAYBOOK_SECONDS` 等按类型覆盖）。过了截止时间且 handler 已经返回（包括吞掉取消后 return）就按超时处理：写入白名单码、ack，并计入 `janusgate_automation_job_timeouts_total`，队列继续。只有截止前正常跑完才按成功 ack。宽限后任务仍 pending 时不 ack，改为进程以非 0 退出，循环不再拉新消息。每种 `AUTOMATION_TIMEOUT_*_SECONDS` 以及共享默认值，本身和加上停机宽限之后，都必须严格小于取回最小空闲。默认 300 + 45 = 345 < 360。`job_timeout=350` 时 350 + 45 = 395，启动会拒绝。码：`asset.scan` 为 `AUTOMATION_SCAN_TIMED_OUT`，`credential.rotate` 为 `AUTOMATION_ROTATION_TIMED_OUT`，`account.change_secret` 为 `AUTOMATION_CHANGE_SECRET_TIMED_OUT`，`account.backup` 为 `AUTOMATION_BACKUP_TIMED_OUT`，`account.push` 为 `AUTOMATION_PUSH_TIMED_OUT`，`account.verify` 为 `AUTOMATION_VERIFY_TIMED_OUT`，`account.check` 为 `AUTOMATION_CHECK_TIMED_OUT`，`account.gather` 为 `AUTOMATION_GATHER_TIMED_OUT`，`account.remove` 为 `AUTOMATION_REMOVE_TIMED_OUT`，`account.verify_gateway` 为 `AUTOMATION_GATEWAY_VERIFY_TIMED_OUT`，playbook / adhoc 仍是 `ANSIBLE_PLAYBOOK_TIMED_OUT` / `ANSIBLE_ADHOC_TIMED_OUT`。
- 更底层的超时：playbook / adhoc 执行器自己的 `asyncio.wait_for` 仍是 300 秒，没有应用层重试。本地 Vault 立即拒绝轮换（`LOCAL_VAULT_ROTATION_REFUSED`）。HTTP Vault 与 KMS 客户端超时默认 5 秒。SSH 连接超时默认 10 秒（`SSH_CONNECT_TIMEOUT`），主机密钥采集超时默认 10 秒（`SSH_HOST_KEY_SCAN_TIMEOUT`），交互读取超时默认 30 秒（`SSH_INTERACTIVE_READ_TIMEOUT`）。`account.push` 的 SFTP 读写和 `run_command` 使用 `SSH_OPERATION_TIMEOUT_SECONDS`（默认 30 秒），超时码是 `SSH_SFTP_TIMEOUT` / `SSH_COMMAND_TIMEOUT`。取消时会杀掉 playbook 进程组，并断开 SSH。Worker 自己的数据库连接设置 `statement_timeout`（默认 30 秒）和 `lock_timeout`（默认 5 秒）；API 进程的连接不加这两项。
- `XREADGROUP`、`XAUTOCLAIM` 和 `XCLAIM` 遇到 Redis 连接错误时进程不退出。退避从 **1 秒**起，每次翻倍，上限 **30 秒**。等待按最多 15 秒切分，可被 `SIGTERM` 打断，不忙等。退避期间继续 touch 存活心跳，并删除就绪文件。
- 同一条消息投递超过 5 次，或 `credential.rotate` / `account.change_secret` 撞上 `automation_job_runs.message_id` 主键时：先把 run 写成 `failed` 并写入白名单错误码（`AUTOMATION_DELIVERY_EXHAUSTED` 或 `AUTOMATION_POISON_PRIMARY_KEY`），再 `XADD` 死信流 `janusgate:automation:jobs:dead`（近似 `MAXLEN` 10000），最后 ack。死信只存 `original_message_id`、`job_type`、`reason`（白名单码）、`times_delivered` 和 `run_id`（有 run 时，值是 `automation_job_runs.message_id`）。不存 `payload_json`。重放从库里的 run 取。计数指标是 `janusgate_automation_dead_letters_total`。近似裁剪不返回删了几条，另外用 gauge `janusgate_automation_dead_letter_stream_length` 记录死信流当前长度。
- 带 `job_id` 的作业中心消息要求库里已经提交了对应的 `job_executions` 行。XADD 成功但提交失败时，worker ack 这条消息、计数 `janusgate_automation_missing_run_refusals_total`，不执行、不重试。直接入队、载荷里没有 `job_id` 的 playbook 仍由 handler 自己建 run。
- `account.verify` 和 `account.verify_gateway` 会先把状态写成 `verifying` 并提交。入队返回 503 时把状态改回提交前的值，客户端仍然收到 503。
- 收到 `SIGTERM` 后不再拉新消息，取消正在跑的作业。合作式 handler 在 `SHUTDOWN_GRACE_SECONDS`（45 秒）内结束时，进程以退出码 0 返回。宽限到点任务仍 pending 时，先写日志，计入 `janusgate_automation_abandoned_handler_exits_total`，再尽力 `aclose`（短超时），然后 `os._exit` 非 0，不把丢掉的任务交回 `asyncio.run`。续约失败和作业超时在宽限后仍 pending 时走同一条退出，由编排器重启；宽限内结束的，循环可以继续。取消后还没 ack 的消息留在 PEL。ansible 子进程在取消时直接 `SIGKILL`，没有额外的 terminate 超时。XCLAIM 续约在停止后不再做，进程也不等待 360 秒的取回空闲。Helm `terminationGracePeriodSeconds` 和 Compose `stop_grace_period` 都是 **60 秒**，必须大于 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 加余量。余量至少包含退出前 1 秒的 `aclose`。45 + 1 < 60，所以保持 60 秒。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时必须同时调高这两处。退出码是 1，日志是 `abandoned automation handler still running after shutdown grace; exiting process reason=%s`。Compose 的 worker 服务是 `restart: unless-stopped`。Kubernetes `restartPolicy` 是 `Always`。重启后 `XAUTOCLAIM` 要等最小空闲（默认 360 秒）才取回同一条未 ack 消息，不会立刻打成崩溃循环。worker 进程没有 `/metrics`，这些 `janusgate_automation_*` 计数留在进程内存里，退出后抓不到。API 的 `GET /metrics` 只渲染 API 进程。异常退出看重启次数和这行日志。存活探针看 `WORKER_HEARTBEAT_FILE` 的 mtime，超过 60 秒失败。就绪探针看 `WORKER_READY_FILE`，文件存在且 mtime 小于 45 秒才通过。
- 取消耗时（`scripts/measure_automation_cancel_latency.py`，每种触发 2 次取最大，墙钟）。触发点：`SIGTERM` 是发出信号的时刻；续约失败是 `XCLAIM JUSTID` 返回空的时刻；作业超时是截止时刻。作业停下是阻塞操作返回的时刻，进程退出是子进程 `wait` 返回的时刻。测量里循环上限是 0.05 秒，所以续约行是取消传播，不含生产环境里空 `XCLAIM` 最多 15 秒的发现等待。安全窗口在截止点醒来，不再加这 15 秒。

| 作业 | SIGTERM 停下 | SIGTERM 退出 | 续约失败停下 | 续约失败退出 | 作业超时停下 | 作业超时退出 |
| --- | --- | --- | --- | --- | --- | --- |
| playbook 子进程 | 1.21 ms | 164.35 ms | 1.08 ms | 163.44 ms | 1.12 ms | 215.86 ms |
| SSH `run_command` | 0.69 ms | 164.26 ms | 0.39 ms | 163.53 ms | 0.67 ms | 165.70 ms |
| SFTP 读 | 0.64 ms | 164.23 ms | 0.40 ms | 163.79 ms | 1.10 ms | 165.00 ms |
| 卡在 DB advisory lock | 7.91 ms | 164.28 ms | 6.57 ms | 163.70 ms | 7.35 ms | 165.56 ms |

上表只适用于合作式取消（阻塞操作收到取消后返回）。合作式取消的实测上界：作业停下 **7.91 ms**，进程退出 **215.86 ms**。handler 吞掉 `CancelledError` 并继续跑时，不以这张表为准：取消发出后最多再等 **45 秒**（`SHUTDOWN_GRACE_SECONDS`），然后进程 `os._exit(1)`，日志是 `abandoned automation handler still running after shutdown grace; exiting process reason=%s`，由编排器重启，不 ack。重启后要等 360 秒最小空闲才取回同一条消息。Helm `terminationGracePeriodSeconds` 与 Compose `stop_grace_period` 都是 **60 秒**，必须大于这 45 秒加 1 秒关闭余量。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时一起调高容器宽限。worker 进程没有 `/metrics`。存活探针 60 秒，就绪探针 45 秒。`SSH_OPERATION_TIMEOUT_SECONDS`（30 秒）和 `WORKER_LOCK_TIMEOUT_MS`（5 秒）是操作自己的上限；这次测量里 SFTP `abort` 和 asyncpg 取消都在上表的毫秒级返回，没有走到这两个上限。

首次启用：消费组用 `$` 创建，不会重放建组前已经在流里的消息。启用前库里仍是 `queued` 的作业运行和作业执行，按操作 Runbook 的 SQL 收口。先 SELECT 预览，再 UPDATE。截止时间用 worker 首次启用时刻，或 `now() - interval '1 hour'`。不要在启动时自动改这些行。`credential_rotations.status = scheduled` 不在这条 SQL 里。

- playbook / adhoc 终态 job 审计按 `(message_id, status)` 去重，旁路表 `automation_job_audit_keys`（Alembic `t20w1a2b3c4d5`，接在 `t76bs1a2b3c4d5` 之后）。审计写入失败只记异常类名、`message_id` 和 `job_type`，不记异常文本，也不附 traceback。去重键删除失败计入 `janusgate_automation_audit_key_release_failures_total`。这张表还没有按时间清理的策略。
- `VAULT_PROVIDER=local` 时拒绝执行轮换，错误码 `LOCAL_VAULT_ROTATION_REFUSED`。HTTP Vault 当前没有主机侧改密执行器，失败码是 `CONNECTOR_ROTATION_FAILED`。
- 本进程在持有 Redis 单例锁时调用 `tick_due_jobs`（全部租户）和 `run_due_rotations`。锁是 `SET key value NX PX`，键 `janusgate:automation:scheduler-lock`，值是 consumer 名，TTL 默认 30 秒，循环里续期。选用 Redis 而不是 Postgres advisory lock，是因为消费和入队本来就依赖 Redis：Redis 不可用时调度进队列也会失败。锁丢了（过期或被别的副本持有）这一轮就停止调度，不继续入队。在途作业期间只续锁，不并行执行到期轮换。
- 启动并在消费组就绪后，对没有 pending、空闲达到 `AUTOMATION_CONSUMER_IDLE_CLEANUP_MS`（默认 1 小时）的其它 consumer 执行 `XGROUP DELCONSUMER`。不删自己，也不删仍有 pending 的 consumer。
- **不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。** PR2 已作为 #65 合入 `dev`（`7c405ca53`）。默认仍是 false。宽限期保持 60 秒。

### 部署

镜像 target 是 `worker`，在 runtime 上安装 `ansible-core==2.21.5` 和 `openssh-client`。API 镜像仍是 target `runtime`，`CMD` 是 `uvicorn app.main:app`。`BASE_REGISTRY` 默认 `docker.io/library`。runtime 阶段在升级 pip 的同一条 RUN 里删除 `pip/_vendor/bom.cdx.json`，worker 阶段装完依赖后再删除整个 pip。Trivy 会读取历史层里的这份 SBOM，后一层删除 pip 盖不住它。Helm `worker.enabled` 默认 **false**，不渲染 Deployment，也没有 Service。副本固定为 1。Compose 服务在 profile `worker` 下，默认 `docker compose up` 不启动。

续约失败先取消且不 ack。handler 在 45 秒内结束时循环继续。宽限后仍 pending 才 `os._exit(1)`，由 Compose `restart: unless-stopped` 或 Kubernetes `restartPolicy: Always` 重启。停机宽限 60 秒必须大于 45 秒加 1 秒关闭余量。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时一起调高容器宽限。宽限内结束的作业超时仍按超时落库并 ack。重启后要等 360 秒最小空闲才取回同一条消息。

启用顺序：先 `alembic upgrade head`（升到 head，其中包含 `t20w1a2b3c4d5`），再按操作 Runbook「首次启用前的 queued 行」的截止时间 SQL 收口旧的 `queued` 行，然后才启用 worker。生产在现场验收通过前不要做最后一步。只升到 `t20w1a2b3c4d5` 会漏掉后面的 `t76n1a2b3c4d5` 和当前 head `t76w1a2b3c4d5`（`auth_type` 规范化，后者再去掉首尾制表符、回车和换行）；库已经在 head 时再指定这个祖先修订会报错。

容器宽限期是 60 秒，理由见上一节。只读根文件系统，`/tmp` 是 emptyDir（Compose 用 `tmpfs`）。环境变量是 `ANSIBLE_RUNTIME_ROOT`、`WORKER_HEARTBEAT_FILE`、`WORKER_READY_FILE`。worker 进程没有 `/metrics`。`janusgate_automation_dead_letters_total` 只在 worker 内存里。`janusgate_automation_audit_key_release_failures_total` 由 API 审计路径写入，出现在 API 的 `/metrics`。详见 `deploy/README.md` 和操作 Runbook「Worker 退出与重启」。

## 多副本前置条件

- `SESSION_CONNECTION_TOKEN_STORE=redis`。
- Redis 连接可用，并已通过 connection token 主链路 smoke。
- 如启用 `DATABASE_READ_REPLICA_URL`，确认读副本延迟不会影响需要强一致的写后读路径。
- Helm HPA 在 memory token store 下会 fail-closed，必须先切到 Redis-backed token store。

## 回滚入口

```bash
helm history janusgate -n janusgate
helm rollback janusgate <REVISION> -n janusgate
kubectl rollout status deployment/janusgate -n janusgate
curl -fsS http://localhost:8000/health
```

涉及数据库迁移时，先按 `deploy/README.md` 的发布与回滚 runbook 判断 schema 是否向后兼容。

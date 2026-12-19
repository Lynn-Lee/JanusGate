# JanusGate 部署与交付基线

本目录归 DevOps owner 维护，覆盖 CI/CD、Docker Compose、Helm 以及发布/回滚操作。共享协作规则仍以 `origin/dev` 为准：开工前先 `git pull --ff-only origin dev`，跨 owner 目录修改前先在频道确认。

## 1. CI/CD 门禁

GitHub Actions 工作流位于 `.github/workflows/ci.yml`，当前包含：

- `ruff check .`：Python lint / import ordering
- `mypy app`：后端类型检查
- `pytest`：后端单元测试与 smoke 测试
- `bandit -q -r app`：应用代码安全扫描
- `pip-audit --skip-editable`：依赖漏洞扫描
- `pip-audit -r backend/requirements-worker.txt`：worker 镜像的 `ansible-core` 钉版扫描
- `npm ci`：前端依赖按 lockfile 可复现安装
- `npm run lint`：前端 ESLint 检查
- `npm run typecheck`：前端 TypeScript 类型检查
- `npm test -- --run`：前端 Vitest 组件/API smoke 测试
- `npm run build`：前端生产构建检查
- `scripts/phase5-supply-chain-security-smoke.sh`：校验 Phase 5 SBOM、镜像签名和漏洞扫描 CI wiring
- `scripts/phase5-runtime-monitoring-smoke.sh`：校验 Phase 5 运行时加固配置和 `/metrics` 回归契约
- `deploy/monitoring/phase5-runtime-alerts.yaml`：Prometheus 运行时异常告警规则基线，覆盖高 5xx、p95 延迟和 metrics 缺失
- `deploy/monitoring/phase5-prometheus.yaml`：Prometheus `rule_files` + `alerting.alertmanagers` 接线片段
- `deploy/monitoring/phase5-alertmanager.yaml`：Alertmanager 路由基线（phase5/janusgate-backend → `janusgate-incident`）
- `deploy/helm/janusgate/values-ha.yaml`：Phase 5 #t53 HA overlay（`replicaCount: 2` + Redis token store；默认 `values.yaml` 仍为单副本）
- Trivy high/critical vulnerability gate：对仓库文件系统执行高危/严重漏洞扫描
- Docker Buildx：构建 backend 镜像，显式 target `runtime`；仅 `v*` tag 会推送到 GHCR。用户部署默认仍从 Docker Hub 拉镜像。CI 把 `JANUSGATE_GUACD_REGISTRY` 设为 `mirror.gcr.io/guacamole`。`docker-compose.ci.yml` 覆盖 postgres、redis、backend 和 worker 的 `BASE_REGISTRY`，digest 不变。使用前按 `CI_PREPULL_REGISTRIES`（默认 mirror → ECR Public → Docker Hub）预拉取，整批必须来自同一个仓库。每个仓库对一张镜像最多 3 次：失败后等 5 秒再试，再失败后等 10 秒；仍失败就换下一个仓库并重拉整批。预拉取步骤把选中的仓库写到 `registry` 输出。镜像构建的 `BASE_REGISTRY` 和 Phase 3 的 `JANUSGATE_BASE_REGISTRY` 都用这个输出，不写死镜像仓库。Buildx 的 `moby/buildkit` 只在 CI 使用 `mirror.gcr.io`。更新 digest：`docker buildx imagetools inspect docker.io/library/<image>:<tag>`，把 index `Digest` 写回 tag 后面。
- Docker Buildx worker target：同一 job 里的同一次预拉取输出作为 `BASE_REGISTRY`，构建 `janusgate-worker`；仅 `v*` tag 推送 `ghcr.io/lynn-lee/janusgate-worker`，并同样生成 SBOM 和 Cosign 签名
- Trivy high/critical image gate：扫描 worker 镜像，规则与文件系统扫描相同（HIGH/CRITICAL，`ignore-unfixed`）
- release tag SBOM：对已推送的 backend 镜像 digest 生成 SPDX JSON SBOM artifact
- release tag Cosign signing：通过 GitHub OIDC 对 backend 镜像 digest 执行 keyless signing
- `helm lint deploy/helm/janusgate`：Helm chart 基础校验
- `docker compose config`：Compose 配置渲染 smoke，验证关键环境变量 fail-closed 约束可被 CI 测试值满足
- `scripts/phase3-compose-health-smoke.sh`：启动 Compose backend 及依赖并请求 `/health`，再构建 worker 镜像、跑 `alembic upgrade head`（含 `t20w1a2b3c4d5`）、确认就绪文件和心跳，并对在途作业发 SIGTERM。退出时清理本轮容器和卷
- `helm template janusgate deploy/helm/janusgate` + CI 一次性测试 `secret.secretKey` / `secret.databaseUrl`：Helm chart 渲染 smoke，防止只通过 lint 但模板输出损坏，同时保留默认缺失 secret 时 fail-closed
- `scripts/helm-ldap-kms-values-smoke.sh`：校验 `config` 中的 LDAP/KMS 非敏感项进入 ConfigMap、密钥只进入 Secret，且旧的 `secret.*` 位置仍可渲染

安全边界：工作流只使用 `GITHUB_TOKEN` 在 release tag 场景推送 GHCR，并通过 GitHub OIDC 给 Cosign keyless signing 换取短期签名身份；不会读取或打印业务密钥。CI 中的 `SECRET_KEY` 是一次性测试值，不用于部署。

## 2. 本地 Docker Compose

首次启动：

```bash
cp .env.example .env
python -c 'import secrets; print(secrets.token_hex(32))'
# 将生成值写入 .env 的 SECRET_KEY，并替换 POSTGRES_PASSWORD
docker compose up --build -d
curl -fsS http://localhost:8000/health
```

Phase 3 部署 smoke 可直接运行：

```bash
scripts/phase3-compose-health-smoke.sh
```

脚本默认使用 `COMPOSE_PROJECT_NAME=janusgate-phase3-smoke`，适合 CI 或一次性本地验证；如未提供 `.env`，脚本会创建一次性测试 env 文件并在退出时删除。Compose 默认只发布 backend `8000`，PostgreSQL/Redis 仅在 Compose 网络内暴露，避免与本机数据库或缓存端口冲突。

停止并保留数据：

```bash
docker compose down
```

清理本地数据卷：

```bash
docker compose down -v
```

### 镜像仓库前缀

默认是 Docker Hub。变量只改前缀，镜像名、tag 和 digest 不变。

- `JANUSGATE_IMAGE_REGISTRY` 默认 `docker.io/library`（postgres、redis、python，以及构建参数 `BASE_REGISTRY`）。
- `JANUSGATE_GUACD_REGISTRY` 默认 `docker.io/guacamole`（后面接 `/guacd`）。
- Dockerfile 的 `BASE_REGISTRY` 默认 `docker.io/library`。Compose 用 `JANUSGATE_IMAGE_REGISTRY` 传入。未设置这些变量时 `docker compose config` 渲染 `docker.io`。

CI 的 `docker-compose.ci.yml` 在未覆盖时把 postgres、redis 和 `BASE_REGISTRY` 默认到 `mirror.gcr.io/library`，`JANUSGATE_GUACD_REGISTRY` 设为 `mirror.gcr.io/guacamole`。预拉取把整批镜像固定在同一个成功的仓库上，再把该仓库传给后面的 Compose 和 guacd 步骤。未设置 `COMPOSE_FILE` 时 `docker compose config` 仍渲染 `docker.io`。脚本在变量为空时仍回到 Docker Hub。

中国大陆：把同一 index 镜像同步到自己的 ACR 命名空间后，设 `JANUSGATE_IMAGE_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。仓库是 `<namespace>/postgres` 这类路径，所以变量是前缀。digest 只有整份多架构 index 原样复制才一致（`docker buildx imagetools create`、`skopeo copy --all --preserve-digests` 或 `crane copy`）。单架构 `docker pull` 再 tag、push 会改掉 index digest。

离线复制加上 `--preserve-digests`，digest 被改掉时命令会失败。四张 index：

- `python:3.12-slim-bookworm`（构建基础镜像）`sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258`
- `postgres:16-alpine` `sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea`
- `redis:7-alpine` `sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499`
- `guacamole/guacd:1.6.0`（图形网关）`sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f`

示例：`skopeo copy --all --preserve-digests docker://docker.io/library/postgres@sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea oci-archive:postgres.tar`，再到内网 `skopeo copy --all --preserve-digests oci-archive:postgres.tar docker://<internal>/<namespace>/postgres:16-alpine`。skopeo 的源引用写成 `镜像名@sha256`。tag 写在推送目标上。python 和 redis 同样处理。guacd 源是 `docker://docker.io/guacamole/guacd@sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f`。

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

也可以改用 containerd image store。`docker pull --platform` 加 `save`/`load` 只带一个平台，这四张应用镜像的 digest 对不上文件里的 `@sha256`。

## 3. Helm 部署

生产或测试集群不要把真实密钥或含用户名/密码的数据库 DSN 写入 Git、ConfigMap 或普通 values 文件。推荐先创建 Kubernetes Secret：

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

LDAP / KMS 的开关、URL、bind DN、base DN、用户过滤器、租户、超时、自动开通、provider、地址和 key id 写在 `config.*`，渲染进 ConfigMap。`secret.ldapBindPassword` 与 `secret.kmsToken` 只进入 Secret；设置了 `secret.existingSecret` 时由该 Secret 提供这两项。

```bash
--set config.ldapEnabled=true \
--set config.ldapUrl='ldaps://ldap.example.test:636' \
--set config.ldapBindDn='cn=svc,dc=example,dc=test' \
--set config.ldapBaseDn='ou=people,dc=example,dc=test' \
--set config.ldapAutoProvision=false \
--set config.kmsProvider=external-http \
--set config.kmsHttpAddr='https://kms.example.test' \
--set config.kmsKeyId=key-sample \
--set secret.ldapBindPassword="$LDAP_BIND_PASSWORD" \
--set secret.kmsToken="$KMS_TOKEN"
```

`config.*` 已设值时优先。对应 `config` 为空时，升级前就写在 `secret` 下的 LDAP/KMS 非敏感项（口令与 token 除外）仍会渲染进 ConfigMap。自动开通只读 `config.ldapAutoProvision`，默认 false。显式 `config.ldapEnabled=false` 会关掉 LDAP，即使旧的 `secret.ldapEnabled=true` 还在。`config.ldapEnabled` 写成 `~` 或 null（未设置）时会回退到旧的 `secret.ldapEnabled`，这和 `false` 不是一回事。`secret.secretKey` 与 `secret.databaseUrl` 在未设置 `secret.existingSecret` 时缺失即 fail-closed。

升级后，原先留在 `secret.ldap*` / `secret.kms*` 里、之前被忽略的非敏感值会开始生效。Deployment 没有 ConfigMap checksum 注解，修改 ConfigMap 后需要手动重启 Pod，例如 `kubectl rollout restart deployment/janusgate -n janusgate`。

### Automation worker

**不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。** PR2 已作为 #65 合入 `dev`（`7c405ca53`）。默认仍是 false。续约失败先取消在途作业且不 ack，并不立刻退出。handler 在 `AUTOMATION_SHUTDOWN_GRACE_SECONDS`（默认 45 秒）内结束时循环继续。只有宽限到点任务仍 pending 时才 `os._exit(1)`。SIGTERM 和作业超时走同一条路径。日志是 `abandoned automation handler still running after shutdown grace; exiting process reason=%s`。Compose 的 worker 服务是 `restart: unless-stopped`。Kubernetes Deployment 的 `restartPolicy` 是 `Always`。重启后 `XAUTOCLAIM` 要等最小空闲（默认 360 秒）才取回同一条消息，不会立刻打成崩溃循环。作业硬超时默认 300 秒，加上 45 秒宽限是 345 秒，必须严格小于取回最小空闲 360 秒。续约窗口默认 240 秒，加上循环片长 15 秒和宽限 45 秒是 300 秒，也必须严格小于 360 秒。过了截止时间且 handler 已返回时按超时落库并 ack，吞掉取消后返回也不算成功。

Worker 镜像是 Dockerfile target `worker`（`ghcr.io/lynn-lee/janusgate-worker`）。它从 runtime 阶段安装钉死的 `ansible-core==2.21.5`（`backend/requirements-worker.txt`）和 `openssh-client`。API 构建显式 target `runtime`，Dockerfile 最后一阶段也是 `FROM runtime`，所以默认镜像的 `CMD` 仍是 `uvicorn app.main:app`。构建参数 `BASE_REGISTRY` 默认 `docker.io/library`，与 API 相同。CI 的镜像构建和 Phase 3 都使用同一次预拉取步骤的 `registry` 输出，不写死镜像仓库。`pip install --upgrade pip` 会在同一层写入 `pip/_vendor/bom.cdx.json`。runtime 阶段在这条 RUN 里删掉该文件，避免 Trivy 从历史层把 vendored 的 msgpack、setuptools、urllib3 当成已安装包。worker 阶段装完依赖后再删除整个 pip。

Helm `worker.enabled` 默认 `false`，不渲染 worker Deployment，也没有 Service 或 HPA。打开后副本数在模板里固定为 1，不要横向扩。

启用顺序：

1. `alembic upgrade head`（升到 head，其中包含 `t20w1a2b3c4d5` 的 `automation_job_audit_keys`，接在 `t76bs1a2b3c4d5` 之后）。只升到 `t20w1a2b3c4d5` 会漏掉后面的 `t76n1a2b3c4d5` 和当前 head `t76w1a2b3c4d5`（`auth_type` 规范化，后者再去掉首尾制表符、回车和换行）；库已经在 head 时再指定这个祖先修订会报错。
2. 按 `docs/site/runbooks.md`「首次启用前的 queued 行」里的截止时间 SQL，先 SELECT 再 UPDATE，收口仍是 `queued` 的旧行。不要在进程启动时自动改这些行。
3. 最后才把 `worker.enabled` 设为 true。生产在现场验收通过前停在第 2 步。PR2 已作为 #65 合入。

```bash
helm upgrade --install janusgate deploy/helm/janusgate \
  -n janusgate \
  --set worker.enabled=true \
  --set worker.image.repository=ghcr.io/lynn-lee/janusgate-worker \
  --set worker.image.tag=0.1.0
```

`terminationGracePeriodSeconds` 与 Compose `stop_grace_period` 都是 **60 秒**，必须大于 `AUTOMATION_SHUTDOWN_GRACE_SECONDS`（默认 45 秒）加余量。余量至少包含退出前 1 秒的连接关闭（`ABANDON_CLOSE_TIMEOUT_SECONDS`）。45 + 1 < 60，所以保持 60 秒。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时必须同时调高这两处，否则编排器会在 `os._exit` 之前 SIGKILL。合作式 handler 在宽限内结束时进程以 0 退出。宽限后任务仍 pending 时，先尽力关掉 Redis 和数据库，再 `os._exit(1)`。ansible / adhoc 在取消时对子进程直接 `SIGKILL`，没有单独的 terminate 等待。未 ack 的消息留在 PEL。不要把容器宽限拉到 300 秒以上。调度锁是 Redis `SET NX PX`，键 `janusgate:automation:scheduler-lock`，TTL 默认 30 秒。

存活探针读 `WORKER_HEARTBEAT_FILE`（默认 `/tmp/janusgate-worker.heartbeat`），文件缺失或 mtime 超过 60 秒则失败。就绪探针读 `WORKER_READY_FILE`（默认 `/tmp/janusgate-worker.ready`），文件存在且 mtime 小于 45 秒才通过。心跳在空闲、在途和退避时最多每 15 秒更新一次。就绪文件只在 Redis 已连接且消费组就绪时更新，进入退避时删除。

worker 进程的 `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8）；显式配置 `WORKER_METRICS_PORT`（1..65535）后在 `WORKER_METRICS_HOST`（默认 127.0.0.1）提供 `GET/HEAD /metrics`，可在运行期抓取本进程计数（现场抓取未验收）。默认关闭时 `janusgate_automation_dead_letters_total`、`janusgate_automation_abandoned_handler_exits_total` 以及续约取消、作业超时、死信流长度、调度锁续期失败（`janusgate_automation_scheduler_lock_lost_total`）、审计键清理失败（`janusgate_automation_audit_key_cleanup_failures_total`）这些计数只在 worker 进程内存里，`os._exit(1)` 之后抓不到。API 的 `GET /metrics` 渲染 API 进程自己的 registry。`janusgate_automation_audit_key_release_failures_total` 在 API 审计路径里递增，会出现在 API 的 `/metrics`。异常退出看 `kube_pod_container_status_restarts_total` 或 `docker inspect` 的 `RestartCount`，以及日志 `abandoned automation handler still running after shutdown grace; exiting process`。详见 `docs/site/runbooks.md`「Worker 退出与重启」。

轮换必须使用 HTTP Vault。本地 Vault 是进程内内存，worker 会拒绝在其上轮换。

Worker 与 API 共用 ConfigMap 和 Secret，并使用同一套 `securityContext`（只读根文件系统，`/tmp` 是 emptyDir）。非机密项：`ANSIBLE_PLAYBOOK_ROOT`、`ANSIBLE_RUNTIME_ROOT`（`/tmp/janusgate-ansible-runtime`）、`ANSIBLE_PLAYBOOK_EXECUTABLE`、`ANSIBLE_PLAYBOOK_TIMEOUT_SECONDS`、`ANSIBLE_PLAYBOOK_MEMORY_LIMIT_MB`、`ANSIBLE_PLAYBOOK_CPU_LIMIT_SECONDS`、`WORKER_HEARTBEAT_FILE`、`WORKER_READY_FILE`。入口命令是 `python -m app.worker`。Compose 里该服务在 `worker` profile 下，`read_only: true`，`tmpfs: /tmp`，`depends_on` postgres 和 redis。默认 `docker compose up` 不启动它。Phase 3 smoke 会构建这个镜像并在 CI 里跑。

验证：

```bash
kubectl rollout status deployment/janusgate -n janusgate
kubectl port-forward svc/janusgate 8000:8000 -n janusgate
curl -fsS http://localhost:8000/health
```

## 4. Connection token store 与多副本部署

默认 session connection token store 仍为后端进程内短期存储，适合本地开发和单副本部署。为避免 token 签发和消费落到不同 Pod，默认 Helm `replicaCount` 保持为 `1`。

多副本一等公民路径使用 HA overlay（不改默认单副本安全值）：

```bash
helm upgrade --install janusgate deploy/helm/janusgate \
  -n janusgate --create-namespace \
  -f deploy/helm/janusgate/values.yaml \
  -f deploy/helm/janusgate/values-ha.yaml \
  --set secret.secretKey="$SECRET_KEY" \
  --set secret.databaseUrl="$DATABASE_URL" \
  --set secret.databaseReadReplicaUrl="$DATABASE_READ_REPLICA_URL" \
  --set config.redisUrl="$REDIS_URL"
```

`values-ha.yaml` 将 `replicaCount` 设为 `2`，并启用 `config.sessionConnectionTokenStore=redis`。Helm 在 `replicaCount > 1` 或 `autoscaling.enabled=true` 且 token store 仍为 `memory` 时 fail-closed。

Phase 5 #t53 起可通过共享 Redis token store 支撑无状态 Core 前置验证：

```bash
SESSION_CONNECTION_TOKEN_STORE=redis
REDIS_URL=redis://redis-master:6379/0
REDIS_MODE=single
SESSION_CONNECTION_TOKEN_REDIS_KEY_PREFIX=janusgate:session:connection-token:
```

Redis 模式只保存 token digest key 和 JSON 元数据，签发时使用 TTL，消费时通过 Redis `GETDEL` 原子删除，原始 connection token 不写入 Redis。启用多副本前必须确认 Redis 可用性、持久连接配置和 `/api/v1/sessions/connection-token` → `/api/v1/sessions/` 主链路 smoke。

如果必须在 memory store 下临时多副本部署，只允许作为过渡方案并满足以下条件：

1. 入口负载均衡启用粘性会话，确保同一 connection token 生命周期内的签发、消费、撤销请求固定到同一后端实例。
2. 发布前执行 connection token smoke：申请 JIT grant → 签发 connection token → 创建会话 → revoke → 查询审计事件。
3. 回滚时优先回滚到上一版单副本或同样具备粘性策略的版本，避免 token 消费路径跨实例失败。

生产推荐方案是启用 Redis-backed shared token store，要求 token 短 TTL、一次性消费、撤销状态和审计事件在副本间一致；完成 Redis 模式主链路验证前，不把无粘性多副本视为可放行生产形态。

数据库默认仍使用 `DATABASE_URL` 单写库连接。Phase 5 #t53 起可通过 `DATABASE_READ_REPLICA_URL` 配置可选只读副本；未设置时只读 session factory 复用写库 engine，保持本地开发、Compose 和单副本部署行为不变。资产列表、资产详情、平台列表、账号列表、账号轮换列表、会话列表、会话录制命令时间线、命令检索、Tenancy Organization/Team/Project 列表、WebHook endpoint 列表、通知规则列表、通知投递列表、Connector 列表、SSH CA 列表、SSH CA trust bundle、SSH certificate 列表、Automation job run 列表、approval policy 列表、认证态用户详情 `/api/v1/auth/me`、Workflow request 列表/详情以及 active JIT grant 列表 GET 路由已接入 read session dependency；audit events/summary GET 当前仍读取进程内 audit service，不使用 SQLAlchemy session，数据库路由回归测试已将其登记为显式 DB-free 例外。写入、删除、连接测试、登录、2FA、refresh token、MFA/密码/API key 变更、connection token 签发、会话创建/关闭、轮换调度、命令事件上报、录制关闭、WebHook endpoint 创建、通知规则创建、通知投递入队、Connector 创建/心跳/key rotation、SSH CA 创建/禁用、SSH certificate 签发/撤销、Automation job 调度、approval policy 创建/版本/回滚/模拟以及 Workflow request 创建/提交/审批/拒绝/撤销等可能改变状态或要求强一致的路径仍走 writer session。该值属于数据库连接串，Helm 中通过 Secret 注入，不写入 ConfigMap 或普通 values 明文；启用前应确认 PostgreSQL 主从复制延迟不会影响需要强一致的写后读路径。

合规报表默认使用本地 HMAC signer，签名 secret 复用 `SECRET_KEY`。Phase 5 #t54 起可通过配置驱动 external HMAC signer adapter foundation：

```bash
COMPLIANCE_REPORT_SIGNER_PROVIDER=external-hmac
COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID=kms-key-prod-1
COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET=<external-signing-secret>
```

`COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 属于 signing secret，必须通过 Secret 注入，不写入 ConfigMap、values 明文或日志。启用 external HMAC provider 时缺少 key id 或 signing secret 会 fail-closed；真实云 KMS/证书签章服务接入仍需后续 adapter。

合规报表 WORM 归档默认使用进程内 append-only store，适合本地开发和 API 契约 smoke。需要接入外部 WORM 归档服务时可启用 `external-http` adapter foundation：

```bash
COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http
COMPLIANCE_REPORT_WORM_ARCHIVE_URL=https://worm-archive.example.com/v1/compliance-reports
COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN=<worm-archive-bearer-token>
COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS=5
```

`COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 必须通过 Secret 注入，不写入 ConfigMap、values 明文或日志。外部 adapter 只发送合规报表摘要、hash chain、签名元数据和 `worm_content_hash`，不发送原始 audit metadata、message、resource_id、session_id、token、secret 或连接串；URL 非 HTTPS、缺 token、外部服务非 2xx 或响应缺少 `record_id` / `sequence_number` 时会 fail-closed。

License / Edition 默认使用 community。Phase 5 #t58 起，enterprise license 支持三种验签模式：

```bash
# HMAC foundation
JANUSGATE_EDITION=enterprise
JANUSGATE_LICENSE_VERIFIER=hmac
JANUSGATE_LICENSE_KEY=<license-key>
JANUSGATE_LICENSE_SIGNING_SECRET=<license-signing-secret>

# Offline public-key foundation
JANUSGATE_EDITION=enterprise
JANUSGATE_LICENSE_VERIFIER=ed25519
JANUSGATE_LICENSE_KEY=<license-key>
JANUSGATE_LICENSE_PUBLIC_KEY=<base64-raw-ed25519-public-key>

# External commercial license service foundation
JANUSGATE_EDITION=enterprise
JANUSGATE_LICENSE_VERIFIER=external-http
JANUSGATE_LICENSE_KEY=<opaque-license-key>
JANUSGATE_LICENSE_VALIDATION_URL=https://license.example.com/v1/validate
JANUSGATE_LICENSE_VALIDATION_TOKEN=<service-bearer-token>
JANUSGATE_LICENSE_VALIDATION_TIMEOUT_SECONDS=5
```

`JANUSGATE_LICENSE_KEY`、`JANUSGATE_LICENSE_SIGNING_SECRET`、`JANUSGATE_LICENSE_VALIDATION_TOKEN` 和任何签名私钥都不得写入 Git、ConfigMap、values 明文或日志。Ed25519 模式只需要在部署环境注入公钥；签名私钥必须保留在外部授权系统。`external-http` 模式只向 HTTPS validation endpoint 发送 opaque license key，缺少 URL、服务不可用、非 200 或无效 payload 都 fail-closed 回退 community。

管理员也可以通过 `POST /api/v1/admin/license-config` 写入当前激活 license 配置；后续 `GET /api/v1/admin/license-summary` 会优先读取 DB 中的持久化配置，无记录时回退上述环境变量。该接口只返回脱敏摘要，不回显 license key、signing secret、公钥或原始 payload。生产环境仍应把数据库备份、访问控制和审计日志纳入 license 配置保护范围。

后端 Redis client 支持三种部署形态：

```bash
# 单节点，默认
REDIS_MODE=single
REDIS_URL=redis://redis-master:6379/0

# Sentinel
REDIS_MODE=sentinel
REDIS_SENTINEL_URLS=redis://redis-sentinel-0:26379/0,redis://redis-sentinel-1:26379/0
REDIS_SENTINEL_MASTER_NAME=mymaster

# Cluster
REDIS_MODE=cluster
REDIS_CLUSTER_URLS=redis://redis-cluster-0:6379/0,redis://redis-cluster-1:6379/0
```

`REDIS_MODE=sentinel` 时必须提供 `REDIS_SENTINEL_URLS` 和 master name；`REDIS_MODE=cluster` 时必须提供 `REDIS_CLUSTER_URLS`。Helm 可通过 `config.redisMode`、`config.redisSentinelUrls`、`config.redisSentinelMasterName`、`config.redisClusterUrls` 和 `config.redisSocketTimeoutSeconds` 注入这些配置。

Helm chart 支持可选 HPA，但默认关闭。启用前必须显式切换到 Redis-backed connection token store，避免多副本下签发与消费落到不同 Pod：

```bash
helm upgrade --install janusgate deploy/helm/janusgate \
  -n janusgate \
  --set autoscaling.enabled=true \
  --set autoscaling.minReplicas=2 \
  --set autoscaling.maxReplicas=5 \
  --set config.sessionConnectionTokenStore=redis \
  --set config.redisMode=sentinel \
  --set config.redisSentinelUrls='redis://redis-sentinel-0:26379/0,redis://redis-sentinel-1:26379/0' \
  --set config.redisSentinelMasterName=mymaster \
  --set config.redisUrl='redis://redis-master:6379/0'
```

如果 `autoscaling.enabled=true` 但 `config.sessionConnectionTokenStore` 仍为 `memory`，Helm 模板会拒绝渲染。

Phase 5 高可用配置 smoke 可在本地或 CI 运行：

```bash
scripts/phase5-ha-config-smoke.sh
```

该脚本执行 `docker compose config`，确认 Compose read-replica 环境变量可渲染；随后验证 Helm 在 `autoscaling.enabled=true` 或 `replicaCount>1` 且 `config.sessionConnectionTokenStore=memory` 时 fail-closed；再渲染 Redis-backed connection token store、Sentinel Redis 配置、HPA 和 `DATABASE_READ_REPLICA_URL` Secret 注入；最后用 `-f values.yaml -f values-ha.yaml` 确认一等公民 HA overlay（`replicas: 2` + Redis token + read replica）。它是配置级 smoke，不会启动真实多副本集群。

真实 Kubernetes 多副本 smoke 使用当前 kube context，按 `values-ha.yaml` 部署 Helm release，等待至少 2 个 ready Pod，通过 Service port-forward 请求 `/health`，并默认执行 kill-one-pod 后再次 `/health`（可用 `JANUSGATE_SMOKE_KILL_POD=0` 关闭）：

```bash
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export DATABASE_URL='postgresql+asyncpg://janusgate:***@postgres-writer:5432/janusgate'
export DATABASE_READ_REPLICA_URL='postgresql+asyncpg://janusgate_reader:***@postgres-read:5432/janusgate'
export REDIS_URL='redis://redis-master:6379/0'
scripts/phase5-k8s-multi-replica-smoke.sh
```

**现场 blocker**：若 `kubectl config current-context` 未设置或无可达集群，脚本会以 `FIELD BLOCKER` 退出；此时 #t53 保持「代码已合入，现场未验收」，不得把 Studio 配置锁当成现场验收。kill-one-pod 的 `/health` 连续性不等于完整 connection-token 签发→消费主链路；带认证的主链路仍需现场补跑。

脚本要求 `helm`、`kubectl` 和 `curl` 可用，当前 Kubernetes 身份可创建 namespace，并且外部 PostgreSQL writer/read replica 与 Redis 已可被集群内 Pod 访问。它会把敏感值写入本地权限为 `0600` 的临时 Helm values 文件，不通过命令行 `--set` 打印 secret；退出时会卸载 smoke release，并在本轮创建 namespace 时删除 namespace。GitHub Actions 中该 smoke 默认不运行；只有显式设置 repository variable `JANUSGATE_RUN_K8S_SMOKE=1` 且提供 `JANUSGATE_SMOKE_SECRET_KEY`、`JANUSGATE_SMOKE_DATABASE_URL`、`JANUSGATE_SMOKE_DATABASE_READ_REPLICA_URL` 和 `JANUSGATE_SMOKE_REDIS_URL` secrets 时才会执行。

## 5. 版本发布与回滚 runbook

发布前检查：

1. 确认 `backend/pyproject.toml`、`backend/app/main.py`、`deploy/helm/janusgate/Chart.yaml` 和 `deploy/helm/janusgate/values.yaml` 的版本号一致，且使用 `MAJOR.MINOR.PATCH` 语义版本。
2. 运行 `scripts/phase5-release-readiness-smoke.sh`，确认 release tag、镜像发布、迁移和回滚文档门禁仍可被 CI 检查。
3. 迁移前备份 PostgreSQL，并记录备份对象、时间点、目标版本和操作者；涉及破坏性 schema 变更时，先在 staging 以生产级数据快照演练恢复。
4. 数据迁移必须通过 Alembic 路径执行；发布前至少运行 `alembic current` 和待发布迁移的 dry-run/离线 SQL 复核，不允许在事故中手写生产 DDL。

发布最小步骤：

1. 合并已 review 的 PR 到 `dev`。
2. 打 `v*` tag 触发 GHCR 镜像推送。
3. 使用该镜像 tag 执行 `helm upgrade --install`。
4. 执行 `/health` 与核心 API smoke 测试。
5. 记录发布版本、镜像 digest、Helm revision、迁移版本和 smoke 结果。

回滚：

```bash
helm history janusgate -n janusgate
helm rollback janusgate <REVISION> -n janusgate
kubectl rollout status deployment/janusgate -n janusgate
curl -fsS http://localhost:8000/health
```

数据回滚边界：

- 只要本次发布包含数据库迁移，先评估 schema 是否向后兼容；若新旧应用不能共用 schema，必须按备份恢复或显式 down migration runbook 执行，不把 `helm rollback` 误认为数据回滚。
- 回滚后重复执行 `/health`、登录、JIT grant、connection token 和审计写入 smoke，确认旧版本应用仍能读写当前 schema。
- 如回滚仍失败，优先缩容入口流量或恢复上一版镜像 tag；不要在事故中临时把密钥写入 values 或日志。

### 破坏性迁移演练（#t57）

Studio 配置锁提供可重复的版本门禁与演练脚本；**无真实集群时不得声称现场验收**。

1. 离线门禁：`scripts/phase5-release-readiness-smoke.sh`（版本一致性、release tag、迁移/回滚文档、演练脚本与证据契约）。
2. 现场/准生产演练脚本：`scripts/phase5-release-upgrade-rollback-drill.sh`
   - 无 `kubectl` current-context 时以 **FIELD BLOCKER** 退出，并保持 #t57「代码已合入，现场未验收」。
   - 有 context 时仍默认拒绝改集群；显式设置 `JANUSGATE_RELEASE_DRILL_LIVE=1` 后才执行：记录升级前版本与 `/health` → `helm upgrade --install` → 升级后 `/health` → 破坏性迁移检查点（备份/兼容性）→ `helm rollback` → 恢复后 `/health`。
3. 证据契约：`docs/site/fixtures/release-drill-evidence.json`（含 `studio_redacted_drill`，**不是**现场验收）。
4. 数据边界：破坏性 schema 变更必须先记录 PostgreSQL 备份对象/时间/操作者；`helm rollback` **不是**数据回滚；不兼容时按备份恢复或显式 down migration。

**现场 blocker**：无可用 kube context / 未设 `JANUSGATE_RELEASE_DRILL_LIVE=1` 时，只能保留 Studio 锁；任务行保持「代码已合入，现场未验收」。

## 6. 密钥与环境变量边界

- `.env`、真实 Helm values、Kubernetes Secret 明文不得提交仓库。
- 本地开发通过 `.env` 注入；Compose 使用 `${VAR:?message}` 对关键变量 fail-closed。
- Kubernetes 通过 Secret/ConfigMap 注入；`DATABASE_URL`、`SECRET_KEY`、JWT 配置必须来自 Secret，不能放入 ConfigMap 或普通 values 文件；共享环境优先使用 `secret.existingSecret`。
- CI 不依赖生产密钥；依赖扫描和镜像构建不得输出 token、数据库密码或 JWT secret。
- backend 镜像以非 root 用户运行，并启用 no-new-privileges/read-only root filesystem（Compose/Helm 环境）。

## 7. 运行时监控与告警

Phase 5 #t56 提供 Prometheus 告警规则基线与 Alertmanager 接线：

- 规则：`deploy/monitoring/phase5-runtime-alerts.yaml`
- Prometheus handoff：`deploy/monitoring/phase5-prometheus.yaml`（`rule_files` → Alertmanager）
- Alertmanager 路由：`deploy/monitoring/phase5-alertmanager.yaml`（phase5/janusgate-backend 与三条 JanusGateRuntime* 告警 → `janusgate-incident`）

当前规则只依赖 JanusGate 后端 `/metrics` 已暴露的 HTTP request counter 和 latency histogram，避免读取请求体、响应体、token、secret 或连接串。

最小告警覆盖：

1. `JanusGateRuntimeHigh5xxRate`：5 分钟窗口内 5xx 比例高于 2%，持续 10 分钟。
2. `JanusGateRuntimeHighP95Latency`：5 分钟窗口 p95 延迟高于 1.5 秒，持续 10 分钟。
3. `JanusGateRuntimeMetricsEndpointMissing`：Prometheus 未收到 JanusGate HTTP 指标，持续 5 分钟（Studio controlled firable 优先选用此规则做合成演练）。

部署到真实监控平台前，需要把上述文件接入目标 Prometheus/Alertmanager，并在目标环境记录一次 `promtool check rules` 或等价校验结果，以及至少一次 controlled firable→通知送达（脱敏归档）。仓库内 `scripts/phase5-runtime-monitoring-smoke.sh` 校验规则、Prometheus/Alertmanager wiring 与证据契约，不假设本地存在 Prometheus。

Phase 5 #t56 runtime alert evidence manifest 位于 `docs/site/fixtures/runtime-alert-evidence.json`，固定证据字段：目标环境、规则校验命令、receiver owner、路由策略、测试告警时间、通知送达结果、ack owner 和升级联系人；并包含 `studio_redacted_controlled_fire` 脱敏示例记录（**不是**现场验收）。记录时只保存配置状态和演练结果，不保存 Prometheus 凭据、receiver token、Alertmanager webhook payload、通知平台 secret 或客户指标明细。该 manifest 会随 `scripts/build-docs-site.sh dist/docs-site` 发布。

**现场 blocker**：无目标 Prometheus/Alertmanager 时不得把 Studio wiring 当成现场演练完成；#t56 保持「代码已合入，现场未验收」。

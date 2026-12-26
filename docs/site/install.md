# JanusGate 安装手册

本手册覆盖最小可重复部署路径。生产环境不得把真实密钥、数据库连接串或任何 signing secret 写入 Git、ConfigMap 或普通 values 文件。项目按 Apache-2.0 直接开源（E-6b），部署不再需要任何 license 环境变量。

## 本地 Docker Compose

1. 生成 `.env`：

   ```bash
   cp .env.example .env
   python -c 'import secrets; print(secrets.token_hex(32))'
   ```

2. 将生成值写入 `.env` 的 `SECRET_KEY`，并设置 `POSTGRES_PASSWORD`。

3. 启动：

   ```bash
   docker compose up --build -d
   curl -fsS http://localhost:8000/health
   curl -fsS http://localhost:8000/health/ready
   curl -fsS http://localhost:8080/
   ```

   `up` 会先运行一次性 `migrate` 服务：与 backend 同一 runtime 镜像执行 `alembic upgrade head`，迁移成功退出（exit 0）后 backend 才启动；启用 `worker` profile 时 worker 同样等待迁移完成。迁移失败时 backend 不会启动，用 `docker compose logs migrate` 查看原因。镜像已内置 `alembic.ini` 与 `alembic/`，也可手动执行 `docker compose run --rm --no-deps backend alembic upgrade head`。

   `frontend` 服务在 backend 就绪（`/health/ready` 通过）后启动，浏览器访问 `http://localhost:8080` 即控制台。宿主端口可用 `FRONTEND_PORT` 覆盖（默认 8080），见「前端控制台（nginx）」。backend/frontend 端口默认只绑定 `127.0.0.1`（`JANUSGATE_BIND_ADDRESS` 可覆盖），远程访问需显式放开并配 TLS/反向代理，见「访问入口」。

   首次启动成功后系统没有任何内置账号，先按「创建初始管理员」创建首个管理员再登录控制台。

4. 停止：

   ```bash
   docker compose down
   ```

### 镜像仓库

默认是 Docker Hub。只改前缀，镜像名、tag 和 `@sha256` 不变。

- `JANUSGATE_IMAGE_REGISTRY` 默认 `docker.io/library`，用于 `postgres`、`redis`、`python`、`node`、`nginx`，并作为 Compose 的 `BASE_REGISTRY` 构建参数（backend 与 frontend 共用）。
- `JANUSGATE_GUACD_REGISTRY` 默认 `docker.io/guacamole`，后面接 `/guacd`。
- `BASE_REGISTRY` 是 Dockerfile 参数，默认 `docker.io/library`。

中国大陆可先把同一张 index 镜像同步到自己的 ACR 命名空间，再设 `JANUSGATE_IMAGE_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。仓库路径是 `<namespace>/postgres`、`<namespace>/redis`、`<namespace>/python`、`<namespace>/node`、`<namespace>/nginx`，变量只写到命名空间。guacd 设 `JANUSGATE_GUACD_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。digest 只有在整份多架构 index 原样复制时才一致：用 `docker buildx imagetools create`、`skopeo copy --all --preserve-digests` 或 `crane copy`。`docker pull` 单架构再 tag、push 会换掉 index digest。

离线复制加上 `--preserve-digests`，digest 被改掉时命令会失败。六张镜像的 index digest：

- `python:3.12-slim-bookworm`（构建基础镜像）`sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258`
- `node:24-alpine`（前端构建阶段）`sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f`
- `nginx:1.28-alpine`（前端运行阶段）`sha256:a8b39bd9cf0f83869a2162827a0caf6137ddf759d50a171451b335cecc87d236`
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
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:node.tar docker://localhost:5000/library/node:24-alpine
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:nginx.tar docker://localhost:5000/library/nginx:1.28-alpine
skopeo copy --all --preserve-digests --dest-tls-verify=false oci-archive:guacd.tar docker://localhost:5000/guacamole/guacd:1.6.0
```

也可以改用 containerd image store。`docker pull --platform` 加 `docker save` / `docker load` 只带一个平台，这六张应用镜像的 digest 会变。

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

安装或升级时，chart 会先以 `pre-install,pre-upgrade` hook Job（`<release>-migrate`）执行 `alembic upgrade head`，使用与 backend 相同的镜像、ConfigMap 与 Secret 环境；迁移成功后才创建或更新 Deployment。ConfigMap 与 chart 生成的 Secret 也是更早权重的 hook，保证首次安装时 Job 能读到环境。迁移 Job 失败会阻断本次安装/升级，用 `kubectl logs job/<release>-migrate -n janusgate` 查看原因。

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
curl -fsS http://localhost:8000/health/ready
```

默认 `frontend.enabled=true`，chart 同时部署 `janusgate-frontend` Deployment/Service（nginx SPA 控制台）。**注意：默认镜像 `ghcr.io/lynn-lee/janusgate-frontend:0.1.0` 尚未发布，CI 也还没有前端镜像构建 job**；直接安装会拉取失败（ImagePullBackOff）。启用前先本地构建并推送到自有仓库（`docker build -t <registry>/janusgate-frontend:<tag> frontend`），再用 `--set frontend.image.repository=... --set frontend.image.tag=...` 指向它；或临时 `--set frontend.enabled=false` 只部署 backend。验证与访问见「前端控制台（nginx）」。

## 就绪与存活检查

- `GET /health` 是轻量 liveness：进程能响应即返回 200，不查外部依赖。Dockerfile `HEALTHCHECK` 与 Helm `livenessProbe` 用它。
- `GET /health/ready` 是 readiness：并发探测数据库（`SELECT 1`）与 Redis（`PING`），单项超时上限 2 秒。两项都通过返回 200；任一失败或超时返回 503，正文只含 `checks.database` / `checks.redis` 的 `ok`/`error` 状态，不回显异常原文。
- Compose backend 的 `healthcheck` 与 Helm `readinessProbe` 指向 `/health/ready`：数据库或 Redis 不可用时 Pod/容器不就绪，但不会被 liveness 重启。
- worker 没有 HTTP 探针，仍用 `WORKER_HEARTBEAT_FILE`（存活）与 `WORKER_READY_FILE`（就绪）文件探针，见「自动化 worker」。Helm 分别为 liveness（心跳 60s）与 readiness（就绪 45s）exec 探针；Compose 的 worker `healthcheck` 同时检查两个文件（心跳 60s 内且就绪 45s 内才 healthy），Redis 未连上/消费组未就绪时标记 unhealthy 但不重启。
- frontend 探针：Compose `healthcheck` 与 Helm liveness/readiness 都请求 `/`（返回 index.html，200）。
- 数据库备份与恢复演练（`pg_dump`/`pg_restore`、必须与库同保护的密钥、恢复后验证清单）见[运维手册「备份与恢复演练（E-2b）」](runbooks.md)。

## 创建初始管理员

系统不内置默认账号。首次部署（迁移完成、`/health/ready` 返回 200）后，在 backend 容器内执行 bootstrap CLI 创建首个系统管理员：

```bash
# 先无回显读入口令，避免明文留在 shell 历史
read -rs ADMIN_PASSWORD

# Docker Compose：口令经标准输入传入
printf '%s\n' "$ADMIN_PASSWORD" | docker compose exec -T backend \
  python -m app.cli create-admin --username admin --email admin@example.com

# 或用环境变量传口令：先 read -rs 再 export，
# docker compose exec -e 只传变量名，值从当前 shell 环境读取
read -rs JANUSGATE_ADMIN_PASSWORD
export JANUSGATE_ADMIN_PASSWORD
docker compose exec -T -e JANUSGATE_ADMIN_PASSWORD backend \
  python -m app.cli create-admin --username admin
unset JANUSGATE_ADMIN_PASSWORD

# Helm / Kubernetes（复用上面 read -rs 读入的 ADMIN_PASSWORD）
printf '%s\n' "$ADMIN_PASSWORD" | kubectl exec -i -n janusgate deploy/janusgate -- \
  python -m app.cli create-admin --username admin
```

口令来源按优先级：`--password` → 环境变量 `JANUSGATE_ADMIN_PASSWORD` → 标准输入。交互终端下标准输入走无回显提示；管道读一行。**不要用 `--password`，也不要把口令明文内联赋值在命令前的环境变量里**：明文都会留在 shell 历史（`--password` 还会出现在进程列表），用上面的 `read -rs` 方式读入。`--tenant-id` 默认 `default`；租户行与四个内置角色按现有约定 get-or-create / 幂等补齐。

口令策略与 API 完全一致：复杂度（大小写、数字、特殊字符、全局最小 8 位）+ 租户 `password_min_length` overlay + 泄露密码库（`weak_password_check_enabled` 开启时）。校验失败输出明确原因并以退出码 1 拒绝创建。

创建的用户 `is_superuser=true`、`auth_type=local`，并幂等绑定内置 `system_admin` 角色（与登录路径同一绑定函数），登录即拥有全部管理权限与菜单。

幂等语义：同名用户已是本租户、本地来源、激活的系统管理员时，重复执行输出「已存在」、退出码 0，**不覆盖密码、不改任何状态**（此时可不提供口令）。同名但属于其它租户、非本地账号、非管理员或已停用时清晰失败（退出码 1），不接管、不复活、不修改既有用户。

脱敏：命令输出、日志与审计都不含明文口令、`password_hash` 或令牌。创建成功写一条 `admin.bootstrapped` 审计（只记用户名、租户、用户 id）；审计写入失败只记异常类名，不影响创建结果。数据库连接等意外失败只输出异常类名，不回显可能含连接串的异常原文。

退出码：0＝创建成功或已存在；1＝校验/冲突/连接失败；2＝参数错误；130＝交互中断（Ctrl-C / `KeyboardInterrupt`）。

脚本/CI 以本人身份调用 API 时，可在浏览器登录后创建 API Key（`X-API-Key` 请求头）。API Key 不能管理登录凭据（创建/吊销 key、2FA、安全密钥、改密等自服务路由仅接受 JWT 登录会话），用法与能力边界见[管理员手册「API Key」](admin.md)与[API 文档「API Key 鉴权」](api.md)。

## 前端控制台（nginx）

前端是 Vite + React SPA，部署产物为多阶段镜像：`node:24-alpine` 阶段 `npm ci` + `npm run build`（`tsc -b && vite build`，产物在 `dist/`），运行阶段为 `nginx:1.28-alpine`，静态文件放在 `/usr/share/nginx/html`。构建上下文由 `frontend/.dockerignore` 排除 `node_modules`、`dist`、`tsconfig.tsbuildinfo`。

### 访问入口

- **Compose**：`frontend` 服务依赖 backend `service_healthy` 后启动，宿主端口 `${FRONTEND_PORT:-8080}` 映射容器 8080。浏览器访问 `http://localhost:8080`。backend 的 8000 端口供 API 直连与探针；控制台入口是 frontend。**E-2b（Q-06）起两个端口默认只发布到回环地址**：`${JANUSGATE_BIND_ADDRESS:-127.0.0.1}:8000:8000` 与 `${JANUSGATE_BIND_ADDRESS:-127.0.0.1}:${FRONTEND_PORT:-8080}:8080`，仅本机可访问。远程访问必须显式设置 `JANUSGATE_BIND_ADDRESS`（`0.0.0.0` 或指定网卡地址），并前置 TLS/反向代理与防火墙/安全组限制来源；不要把明文 HTTP 直接暴露到公网。`.env.example` 默认 `JANUSGATE_BIND_ADDRESS=127.0.0.1`。
- **Helm**：`frontend.enabled` 默认 `true`，渲染 `<release>-frontend` Deployment + Service（ClusterIP 80 → 容器 8080）。本地访问：

  ```bash
  kubectl rollout status deployment/janusgate-frontend -n janusgate
  kubectl port-forward svc/janusgate-frontend 8080:80 -n janusgate
  # 浏览器打开 http://localhost:8080
  ```

  启用 ingress 时默认路由：`/api`（Prefix）→ backend Service，`/`（Prefix）→ frontend Service。每条 `ingress.hosts[].paths[]` 可用 `service: backend|frontend` 指定目标（缺省 backend，兼容旧 values）；`frontend.enabled=false` 时仍指向 frontend 的路径会渲染失败并提示改回 backend。也可以把全部路径指到 frontend，由 nginx 转发 `/api/`。

### nginx 反向代理与 SPA

配置模板是 `frontend/nginx.conf.template`，容器启动时用 `envsubst` 只替换 `BACKEND_HOST` / `BACKEND_PORT` 两个变量，渲染到 `/tmp/nginx.conf` 后启动：

- Compose 注入 `BACKEND_HOST=backend`、`BACKEND_PORT=8000`；Helm 默认注入本 release 的 backend Service 名与 `service.port`，可用 `frontend.backendHost` / `frontend.backendPort` 覆盖（API 在 chart 外部时）。
- `location /api/` 反代到 backend，保留 `Host`、`X-Real-IP`、`X-Forwarded-For`、`X-Forwarded-Proto`、`X-Forwarded-Host`；`Upgrade`/`Connection` 头支持 WebSocket（会话观察 `/api/v1/session-sharing/joins/<id>/ws`），读写超时 3600s 以维持长连接。
- `/health` 与 `/health/ready` 也由 nginx 精确反代到 backend（设置页「当前版本 / 健康状态」卡片同源调用 `GET /health`，不在 `/api` 前缀下）；ingress 把 `/` 指到 frontend 时这两个路径同样经 nginx 转发，无需单独路由。
- nginx 在启动时解析一次 upstream 域名并缓存结果：Compose 重建 backend 容器导致 IP 变化后，如出现 502 请 `docker compose restart frontend`（Helm 中 backend Service 的 ClusterIP 稳定，不受 Pod 重建影响）。
- SPA history fallback：`try_files $uri /index.html`。不尝试 `$uri/` 目录匹配：dist 里真实存在的 `/assets` 目录会把 SPA 路由 `/assets` 301 重定向进静态 location；`/assets/` 下未命中的路径同样回退 index.html（内部重定向到 `location = /index.html`，带 no-cache）。
- 缓存：`/assets/` 下带内容 hash 的产物 `Cache-Control: public, max-age=31536000, immutable`；`index.html` `no-cache`，保证发版后入口即时更新。
- gzip 开启（css/js/json/svg/text），`server_tokens off`，`client_max_body_size 16m`。
- 前端 API 客户端默认同源相对路径（`VITE_API_BASE_URL` 缺省为空），经 nginx 代理后无跨域问题，不需要也不应在生产构建里硬编码 `localhost`。若确需跨源直连 API，要同时放宽 CSP `connect-src` 并配置后端 CORS。

### 认证会话的部署要求（C-7）

- 浏览器 refresh token 走 HttpOnly cookie（SameSite=Strict、Path=/api/v1/auth、生产 Secure）：前端与 API 必须**同站**部署（经 nginx/Ingress 同域代理，默认即如此）；跨站部署 cookie 不生效，刷新页签无法恢复会话。
- 生产必须 HTTPS：`APP_ENV=production` 时 cookie 加 Secure，后端并下发 `Strict-Transport-Security`。开发/测试 http 下 cookie 无 Secure。
- 跨源直连 API（`VITE_API_BASE_URL`）时目标源须在 `CORS_ORIGINS` 白名单且允许 credentials；localhost 不同端口属同站可用，不同站点不支持 cookie 会话。详见[认证安全](auth-security.md)。

### 安全头与 CSP 取舍

`frontend/security-headers.conf` 对所有响应附加：`X-Content-Type-Options: nosniff`、`Referrer-Policy: strict-origin-when-cross-origin`、`X-Frame-Options: DENY`，以及保守 CSP：

```
default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self' ws: wss:;
object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'
```

取舍说明：antd v5 运行时注入内联 `<style>`，`style-src` 必须保留 `'unsafe-inline'`；脚本全部是 Vite 外置 bundle，`script-src` 不需要 `'unsafe-inline'`。`connect-src` 放行 `ws: wss:` 以兼容会话观察 WebSocket；收紧为仅 `'self'` 前需确认目标浏览器对 CSP3 同源 WebSocket 的匹配行为。CSP 与后端 CORS 不冲突（同源代理下不触发 CORS）。

C-7 起后端也统一下发安全响应头（`backend/app/core/security_headers.py`）：API/health/错误响应带 nosniff、DENY、Referrer-Policy 与保守 CSP（`default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`）；`APP_ENV=production` 时加 `Strict-Transport-Security: max-age=31536000; includeSubDomains`（TLS 在 ingress/负载均衡终结，HSTS 经 API 响应对整个主机生效）；`/api/v1/auth` 响应加 `Cache-Control: no-store`。开发态 `/docs`、`/redoc`、`/openapi.json` 豁免 CSP，生产这些路由关闭。

### 容器安全与 TLS

- nginx 以官方镜像内置 `nginx` 用户（uid 101）非 root 运行；pid 与各类 temp 路径都在 `/tmp`，配合只读根文件系统（Compose `read_only: true` + `tmpfs /tmp`；Helm `readOnlyRootFilesystem: true` + `/tmp` emptyDir、`runAsNonRoot`、drop ALL capabilities）。
- 探针：Compose healthcheck 与 Helm liveness/readiness 都请求 `/`（返回 index.html，200）。
- nginx 只监听 HTTP 8080，不做 TLS 终结。生产 TLS 建议放在 ingress / 负载均衡层（Helm `ingress.tls` 配置证书），并向 nginx 传递 `X-Forwarded-Proto`；backend 侧按 `trustedProxyCidrs` 信任代理网段。

### Helm frontend values 摘要

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `frontend.enabled` | `true` | 渲染 frontend Deployment/Service |
| `frontend.image.repository` / `tag` | `ghcr.io/lynn-lee/janusgate-frontend` / `0.1.0` | 镜像**尚未发布**（CI 暂无前端镜像 job），需本地构建推送后覆盖，见「Helm 安装」 |
| `frontend.replicas` | `1` | 无状态静态服务，可按需调大 |
| `frontend.service.type` / `port` | `ClusterIP` / `80` | Service 暴露端口 |
| `frontend.container.port` | `8080` | nginx 监听端口 |
| `frontend.backendHost` / `backendPort` | 空（取本 release backend Service 与 `service.port`） | nginx upstream 覆盖 |
| `frontend.resources` | 50m/64Mi → 200m/128Mi | 请求/限额 |

本地构建镜像：`docker build -t janusgate-frontend:local frontend`（Compose 默认即此 tag）。离线/内网仓库同步 `node:24-alpine` 与 `nginx:1.28-alpine` 的方式见「镜像仓库」。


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

## 合规报表生产护栏（C-5）

`APP_ENV=production` 时启动校验 fail-fast（报错只含配置项名与稳定说明，不回显密钥/令牌）：

| 配置项 | 生产要求 | 不满足时 |
| --- | --- | --- |
| `COMPLIANCE_REPORT_SIGNER_PROVIDER` | 必须 `aws-kms`；`local-hmac`/`external-hmac` 仅开发/测试边界，**不算**云 KMS 签章 | 启动失败 |
| `COMPLIANCE_REPORT_AWS_KMS_KEY_ID` / `COMPLIANCE_REPORT_AWS_KMS_REGION` | 必填（可回落 `KMS_KEY_ID`/`KMS_AWS_REGION`）；MAC 算法非空（HMAC 规格 CMK）；`COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL` 可选、设置时必须 `https://` | 启动失败 |
| `COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER` | 必须 `external-http`；`memory` 不构成 WORM 保护 | 启动失败 |
| `COMPLIANCE_REPORT_WORM_ARCHIVE_URL` | 必须 `https://` 开头 | 启动失败 |
| `COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` | 非空（仅 Secret 注入） | 启动失败 |
| `COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS` | `> 0` | 启动失败 |

开发/测试（`APP_ENV=development`）维持 `local-hmac` + `memory` 默认，本地开发与既有测试不受影响。Helm pre-install/pre-upgrade migrate Job 读取同一份 Settings：必填运维值未补齐时迁移 Job 同样 fail-fast，这是预期行为，先补值再安装/升级。

**Compose 生产部署必须显式设置 `APP_ENV=production`**：`docker-compose.yml` 经 `env_file: .env` 注入配置、不内置 `APP_ENV` 默认值；`.env.example` 是本地开发示例（`APP_ENV=development`）。生产若照抄示例或未显式设置 `APP_ENV=production`，应用按开发环境启动，生产护栏不生效，静默保留开发默认 `local-hmac` + `memory` WORM（S-07 原缺口）。生产 `.env` 必须同时配齐上表 aws-kms 与 external-http 必填项；Helm 形态不受此影响（chart 默认 `config.appEnv: production`）。

Helm values（非敏感进 ConfigMap，敏感只进 Secret）：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `config.complianceReportSignerProvider` | `aws-kms` | 生产安全默认；生产改其它值启动失败 |
| `config.complianceReportExternalSigningKeyId` | 空 | external-hmac key_id（仅开发/测试边界） |
| `config.complianceReportAwsKmsKeyId` / `config.complianceReportAwsKmsRegion` | 空 | **生产必填运维值**（或回落 `config.kmsKeyId`/KMS region）；未填启动失败 |
| `config.complianceReportAwsKmsEndpointUrl` | 空 | 可选 KMS endpoint，设置时必须 HTTPS |
| `config.complianceReportAwsKmsMacAlgorithm` | `HMAC_SHA_256` | 须为 HMAC 规格 |
| `config.complianceReportWormArchiveProvider` | `external-http` | 生产安全默认；生产改 `memory` 启动失败 |
| `config.complianceReportWormArchiveUrl` | 空 | **生产必填运维值**，`https://` 开头 |
| `config.complianceReportWormArchiveTimeoutSeconds` | `"5"` | 必须为正 |
| `secret.complianceReportWormArchiveToken` | 空 | **生产必填**，只进 Secret；`existingSecret` 提供 `COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 键 |
| `secret.complianceReportExternalHmacSecret` | 空 | 仅开发/测试边界，只进 Secret；`existingSecret` 提供 `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 键 |

真实远端 SIEM HTTP/syslog/Kafka 投递端点不在 C-5 范围（后续独立任务）；C-5 已把 outbox worker 改为「短事务 claim → 事务外投递 → 短事务更新」，外部投递期间不持有数据库行锁，见 [runbooks](runbooks.md)「合规报表生产护栏（C-5）」。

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
- 收到 `SIGTERM` 后不再拉新消息，取消正在跑的作业。合作式 handler 在 `SHUTDOWN_GRACE_SECONDS`（45 秒）内结束时，进程以退出码 0 返回。宽限到点任务仍 pending 时，先写日志，计入 `janusgate_automation_abandoned_handler_exits_total`，再尽力 `aclose`（短超时），然后 `os._exit` 非 0，不把丢掉的任务交回 `asyncio.run`。续约失败和作业超时在宽限后仍 pending 时走同一条退出，由编排器重启；宽限内结束的，循环可以继续。取消后还没 ack 的消息留在 PEL。ansible 子进程在取消时直接 `SIGKILL`，没有额外的 terminate 超时。XCLAIM 续约在停止后不再做，进程也不等待 360 秒的取回空闲。Helm `terminationGracePeriodSeconds` 和 Compose `stop_grace_period` 都是 **60 秒**，必须大于 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 加余量。余量至少包含退出前 1 秒的 `aclose`。45 + 1 < 60，所以保持 60 秒。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时必须同时调高这两处。退出码是 1，日志是 `abandoned automation handler still running after shutdown grace; exiting process reason=%s`。Compose 的 worker 服务是 `restart: unless-stopped`。Kubernetes `restartPolicy` 是 `Always`。重启后 `XAUTOCLAIM` 要等最小空闲（默认 360 秒）才取回同一条未 ack 消息，不会立刻打成崩溃循环。worker 进程的 `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8），这些 `janusgate_automation_*` 计数留在进程内存里，默认关闭或退出后抓不到；显式配置 `WORKER_METRICS_PORT`（1..65535）后在 `WORKER_METRICS_HOST`（默认 127.0.0.1）提供 `GET/HEAD /metrics`，可在运行期抓取本进程计数（现场抓取未验收）。API 的 `GET /metrics` 只渲染 API 进程。异常退出看重启次数和这行日志。存活探针看 `WORKER_HEARTBEAT_FILE` 的 mtime，超过 60 秒失败。就绪探针看 `WORKER_READY_FILE`，文件存在且 mtime 小于 45 秒才通过。
- 取消耗时（`scripts/measure_automation_cancel_latency.py`，每种触发 2 次取最大，墙钟）。触发点：`SIGTERM` 是发出信号的时刻；续约失败是 `XCLAIM JUSTID` 返回空的时刻；作业超时是截止时刻。作业停下是阻塞操作返回的时刻，进程退出是子进程 `wait` 返回的时刻。测量里循环上限是 0.05 秒，所以续约行是取消传播，不含生产环境里空 `XCLAIM` 最多 15 秒的发现等待。安全窗口在截止点醒来，不再加这 15 秒。

| 作业 | SIGTERM 停下 | SIGTERM 退出 | 续约失败停下 | 续约失败退出 | 作业超时停下 | 作业超时退出 |
| --- | --- | --- | --- | --- | --- | --- |
| playbook 子进程 | 1.21 ms | 164.35 ms | 1.08 ms | 163.44 ms | 1.12 ms | 215.86 ms |
| SSH `run_command` | 0.69 ms | 164.26 ms | 0.39 ms | 163.53 ms | 0.67 ms | 165.70 ms |
| SFTP 读 | 0.64 ms | 164.23 ms | 0.40 ms | 163.79 ms | 1.10 ms | 165.00 ms |
| 卡在 DB advisory lock | 7.91 ms | 164.28 ms | 6.57 ms | 163.70 ms | 7.35 ms | 165.56 ms |

上表只适用于合作式取消（阻塞操作收到取消后返回）。合作式取消的实测上界：作业停下 **7.91 ms**，进程退出 **215.86 ms**。handler 吞掉 `CancelledError` 并继续跑时，不以这张表为准：取消发出后最多再等 **45 秒**（`SHUTDOWN_GRACE_SECONDS`），然后进程 `os._exit(1)`，日志是 `abandoned automation handler still running after shutdown grace; exiting process reason=%s`，由编排器重启，不 ack。重启后要等 360 秒最小空闲才取回同一条消息。Helm `terminationGracePeriodSeconds` 与 Compose `stop_grace_period` 都是 **60 秒**，必须大于这 45 秒加 1 秒关闭余量。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时一起调高容器宽限。worker 进程的 `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8）；显式配置 `WORKER_METRICS_PORT`（1..65535）后在 `WORKER_METRICS_HOST`（默认 127.0.0.1）提供 `GET/HEAD /metrics`，渲染本进程 Prometheus 计数；现场抓取未验收。存活探针 60 秒，就绪探针 45 秒。`SSH_OPERATION_TIMEOUT_SECONDS`（30 秒）和 `WORKER_LOCK_TIMEOUT_MS`（5 秒）是操作自己的上限；这次测量里 SFTP `abort` 和 asyncpg 取消都在上表的毫秒级返回，没有走到这两个上限。

首次启用：消费组用 `$` 创建，不会重放建组前已经在流里的消息。启用前库里仍是 `queued` 的作业运行和作业执行，按操作 Runbook 的 SQL 收口。先 SELECT 预览，再 UPDATE。截止时间用 worker 首次启用时刻，或 `now() - interval '1 hour'`。不要在启动时自动改这些行。`credential_rotations.status = scheduled` 不在这条 SQL 里。

- playbook / adhoc 终态 job 审计按 `(message_id, status)` 去重，旁路表 `automation_job_audit_keys`（Alembic `t20w1a2b3c4d5`，接在 `t76bs1a2b3c4d5` 之后）。审计写入失败只记异常类名、`message_id` 和 `job_type`，不记异常文本，也不附 traceback。去重键删除失败计入 `janusgate_automation_audit_key_release_failures_total`。这张表还没有按时间清理的策略。
- `VAULT_PROVIDER=local` 时拒绝执行轮换，错误码 `LOCAL_VAULT_ROTATION_REFUSED`。HTTP Vault 当前没有主机侧改密执行器，失败码是 `CONNECTOR_ROTATION_FAILED`。
- 本进程在持有 Redis 单例锁时调用 `tick_due_jobs`（全部租户）和 `run_due_rotations`。锁是 `SET key value NX PX`，键 `janusgate:automation:scheduler-lock`，值是 consumer 名，TTL 默认 30 秒，循环里续期。选用 Redis 而不是 Postgres advisory lock，是因为消费和入队本来就依赖 Redis：Redis 不可用时调度进队列也会失败。锁丢了（过期或被别的副本持有）这一轮就停止调度，不继续入队。在途作业期间只续锁，不并行执行到期轮换。
- 启动并在消费组就绪后，对没有 pending、空闲达到 `AUTOMATION_CONSUMER_IDLE_CLEANUP_MS`（默认 1 小时）的其它 consumer 执行 `XGROUP DELCONSUMER`。不删自己，也不删仍有 pending 的 consumer。
- **不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。** PR2 已作为 #65 合入 `dev`（`7c405ca53`）。默认仍是 false。宽限期保持 60 秒。

### 通知投递循环

同一 worker 进程还运行通知投递定时循环（`app/worker/notifications.py`），消费 `notification_deliveries` 队列（WebHook / 官方 IM / HTTPS 网关 / 站内信）。它与自动化消费循环并行，不占用消费循环的心跳 slice，探针语义不变。

- 开关 `NOTIFICATION_DELIVERY_ENABLED` 默认 **true**，但只在 worker 进程里生效。Helm 经 `config.notificationDeliveryEnabled` 暴露（默认 true）；`worker.enabled=false` 时整个 worker 不渲染，投递队列保持 pending、不外呼。Compose 在 `worker` profile 下同理。
- 通用 WebHook 默认仅允许公网 HTTPS。升级前检查已有内网目标。自托管环境如需向内网发消息，先用出口策略限定可达服务，再在 API 和 worker 同时设置 `NOTIFICATION_WEBHOOK_ALLOW_PRIVATE_NETWORKS=true`（Helm 用 `config.notificationWebhookAllowPrivateNetworks`，默认 false）。此开关对部署内所有租户生效，仅额外允许 RFC 1918 和 IPv6 ULA。关闭后下一次投递会重新校验。通用 WebHook 直连经校验的 IP，不使用环境代理，证书须匹配原主机名。
- 只有持有 Redis 单例锁 `janusgate:notification-delivery:scheduler-lock`（与自动化调度锁 `janusgate:automation:scheduler-lock` 分开）的副本投递，多副本安全。
- 调优环境变量：`NOTIFICATION_DELIVERY_INTERVAL_SECONDS`（默认 30）、`NOTIFICATION_DELIVERY_BATCH_SIZE`（20）、`NOTIFICATION_DELIVERY_TIMEOUT_SECONDS`（5）、`NOTIFICATION_DELIVERY_MAX_ATTEMPTS`（3）、`NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS`（300）、`NOTIFICATION_DELIVERY_LOCK_TTL_MS`（120000）。启动校验强制锁 TTL 大于 batch × timeout × 1000，避免批处理中途锁过期。
- 投递是 at-least-once：发出后、提交前进程退出时同一 `delivery_id` 重启后重投，接收方按 `delivery_id` 去重。失败重试 3 次、间隔 300 秒后转 `dead_letter`；单轮异常只记异常类名，不终止循环。SIGTERM 时循环随消费循环停止，未提交投递保持 pending。
- 启用顺序与自动化 worker 一致：先迁移、收口 queued 行，再启用 worker。生产在现场验收通过前不要启用 worker，因此通知投递也不会在生产外呼。详见[通知渠道](notification-channels.md)。

### 数据保留清理循环（E-2a）

同一 worker 进程还运行三表数据保留清理循环（`app/worker/retention_cleanup.py`，基线 Q-07），与消费循环并行、不占用其心跳 slice，随 worker 优雅停机。沿用 C-8 审计键清理模式：周期运行、单批上限、**首轮等待一个间隔不在启动时扫表**、多副本幂等（条件删除）不加单例锁、单轮异常只记异常类名并计专用指标且不终止循环。**无新迁移**。

- 清理表与默认窗口：`connector_enrollment_tokens`（已用/已过期，`COALESCE(used_at, expires_at)` 超窗，默认 7 天 `CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS=604800`）、`graphical_session_leases`（仅终态 closed/failed/expired 且关闭/过期超窗，默认 30 天 `GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS=2592000`）、`automation_job_runs`（仅终态 completed/failed 且 `updated_at` 超窗，默认 90 天 `AUTOMATION_JOB_RUN_RETENTION_SECONDS=7776000`）。**绝不删非终态**（issued/connecting/active 租约、running/queued 作业）。
- 每表保留秒 `0`=禁用该表清理；共享 `RETENTION_CLEANUP_INTERVAL_SECONDS=3600`（须 >0）、`RETENTION_CLEANUP_BATCH_SIZE=500`（须 >=1），保留秒须 >=0，启动校验失败只报配置项名。
- 注入路径：Helm `config.retentionCleanupIntervalSeconds`/`retentionCleanupBatchSize`/`connectorEnrollmentTokenRetentionSeconds`/`graphicalSessionLeaseRetentionSeconds`/`automationJobRunRetentionSeconds`（ConfigMap，非敏感）；Compose backend/worker 共享 `environment` 锚点（worker 进程消费）；`.env.example` 同名变量。`worker.enabled=false` 时整个 worker 不渲染，清理不运行。
- 指标 `janusgate_retention_cleanup_deleted_total`/`janusgate_retention_cleanup_failures_total`（固定低基数 `table` 标签）只在 worker 进程 registry，`WORKER_METRICS_PORT>0` 时经 `GET /metrics` 抓取（默认关闭，现场抓取未验收）。
- **`audit_events`/`audit_chain_anchors` 不自动删除**（删行破坏 hash chain 与锚定校验）；审计保留靠外部归档/WORM。`sessions`/`session_recordings`/`session_command_events`/`account_backups` 等合规/证据表不默认自动清理。表清单、核对 SQL、容量/索引/归档指引与审计链删除前置（`verify-audit-chain`+备份+工单）见[操作 Runbook](runbooks.md)「数据保留与容量（E-2a）」。

### 结构化日志与追踪（E-2c）

app 与 worker 启动时配置根日志（`app/observability/logging.py`，基线 Q-06）。`LOG_FORMAT=text`（默认，行为兼容）或 `json`（每行固定字段 JSON：timestamp/level/logger/message/service/environment，活跃 span 时带 trace_id/span_id）；`LOG_LEVEL` 启动校验（DEBUG/INFO/WARNING/ERROR/CRITICAL）。不记录请求体/查询串/Authorization/Cookie/令牌/密钥。uvicorn/uvicorn.error/uvicorn.access 接入根日志（json 时访问/启动日志同样 JSON），访问日志请求行查询串（`?token=`/`share_token=`/`ticket=` 等凭据）经 filter 剥离；lifespan 前的启动横幅与导入期 warning 走 stderr（纯文本），Promtail 丢弃 stderr。

OpenTelemetry 追踪（`app/observability/tracing.py`）**默认关闭**：`OTEL_EXPORTER_OTLP_ENDPOINT` 留空=不创建 exporter/provider、不外发。启用时填 OTLP HTTP collector 基地址（导出路径自动追加 `/v1/traces`）；`OTEL_SERVICE_NAME=janusgate`（非空）、`OTEL_TRACES_SAMPLER_RATIO=1.0`（0..1）、`OTEL_TRACES_EXPORT_TIMEOUT_SECONDS=10`（>0）启动校验，报错只含配置项名；生产设置 endpoint 时必须 https://。span 保留路由模板/方法/状态码/scheme/host/port 与客户端地址（net.peer.ip/port）/Host（http.server_name）等低敏属性，查询串/用户输入/请求响应头在 span 结束前统一脱敏，异常事件只留异常类名；`/health`、`/health/ready`、`/metrics` 排除；导出失败不影响业务请求，停机优雅 flush。OTel 四依赖精确 pin（镜像 `pip install .` 不读 uv.lock，pin 防版本漂移）。worker 本期只有结构化日志、不接 span。注入路径：Helm `config.logFormat`/`otelServiceName`/`otelExporterOtlpEndpoint`/`otelTracesSamplerRatio`/`otelTracesExportTimeoutSeconds`（ConfigMap，非敏感；未来 collector 认证 token 只放 Secret）、Compose 共享 environment 锚点、`.env.example` 同名变量。Loki/Promtail 样例在 `deploy/monitoring/loki.yaml`/`promtail.yaml`。字段表、启用步骤、标签/保留/脱敏约定与现场未验收项见[可观测性](observability.md)。

### 部署

镜像 target 是 `worker`，在 runtime 上安装 `ansible-core==2.21.5` 和 `openssh-client`。API 镜像仍是 target `runtime`，`CMD` 是 `uvicorn app.main:app`。`BASE_REGISTRY` 默认 `docker.io/library`。runtime 阶段在升级 pip 的同一条 RUN 里删除 `pip/_vendor/bom.cdx.json`，worker 阶段装完依赖后再删除整个 pip。Trivy 会读取历史层里的这份 SBOM，后一层删除 pip 盖不住它。Helm `worker.enabled` 默认 **false**，不渲染 Deployment，也没有 Service。副本固定为 1。Compose 服务在 profile `worker` 下，默认 `docker compose up` 不启动。

续约失败先取消且不 ack。handler 在 45 秒内结束时循环继续。宽限后仍 pending 才 `os._exit(1)`，由 Compose `restart: unless-stopped` 或 Kubernetes `restartPolicy: Always` 重启。停机宽限 60 秒必须大于 45 秒加 1 秒关闭余量。调高 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 时一起调高容器宽限。宽限内结束的作业超时仍按超时落库并 ack。重启后要等 360 秒最小空闲才取回同一条消息。

启用顺序：迁移已自动执行——Compose 的 `migrate` 服务与 Helm 的 `pre-install,pre-upgrade` Job 都会先 `alembic upgrade head`（升到 head，其中包含 `t20w1a2b3c4d5`），再按操作 Runbook「首次启用前的 queued 行」的截止时间 SQL 收口旧的 `queued` 行，然后才启用 worker。生产在现场验收通过前不要做最后一步。只升到 `t20w1a2b3c4d5` 会漏掉后面的 `t76n1a2b3c4d5` 和当前 head `t76w1a2b3c4d5`（`auth_type` 规范化，后者再去掉首尾制表符、回车和换行）；库已经在 head 时再指定这个祖先修订会报错。

容器宽限期是 60 秒，理由见上一节。只读根文件系统，`/tmp` 是 emptyDir（Compose 用 `tmpfs`）。环境变量是 `ANSIBLE_RUNTIME_ROOT`、`WORKER_HEARTBEAT_FILE`、`WORKER_READY_FILE`。worker 进程的 `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8）；显式配置 `WORKER_METRICS_PORT`（1..65535）后在 `WORKER_METRICS_HOST`（默认 127.0.0.1）提供 `GET/HEAD /metrics`，渲染本进程 Prometheus 计数；现场抓取未验收。`janusgate_automation_dead_letters_total` 只在 worker 内存里。`janusgate_automation_audit_key_release_failures_total` 由 API 审计路径写入，出现在 API 的 `/metrics`。详见 `deploy/README.md` 和操作 Runbook「Worker 退出与重启」。

## 本地开发与依赖锁定（C-1）

后端用 [uv](https://docs.astral.sh/uv/) 管理虚拟环境与依赖，锁文件是 `backend/uv.lock`。CI 与本地都按锁文件安装，避免工具链版本漂移（基线 Q-01：本地 mypy 2.4.0 报 19 errors，而 CI 当时用未锁的 `pip install -e ".[dev]"` 装到不同版本）。

```bash
cd backend
# 按锁文件精确重建 .venv（含 dev 工具）；--frozen 禁止隐式重解析
uv sync --frozen --extra dev
# 校验锁文件与 pyproject 是否一致（CI 同款门禁）
uv lock --check
```

- **dev 工具精确 pin**：`pyproject.toml` 的 `[project.optional-dependencies].dev` 把 mypy、ruff、pytest 家族、bandit、pip-audit、types-defusedxml 等钉到本地验证过的版本（如 `mypy==2.4.0`、`ruff==0.15.20`）。运行依赖保留 `>=` 区间声明，由 `uv.lock` 锁定具体版本。
- **全部直接依赖入锁**：defusedxml、boto3、signxml、lxml、pglast 等都在 `uv.lock` 中。`pglast` 是 dev 依赖，供 `tests/test_cleanup_sql_parse.py` 用 libpg_query 解析清洗 SQL；`uv sync --frozen --extra dev` 后该 4 条用例可收集运行。
- **CI locked 安装**：`.github/workflows/ci.yml` 的 backend-quality job 用 `astral-sh/setup-uv` 装 uv，先 `uv lock --check` 门禁，再 `uv sync --frozen --extra dev`，随后把 `.venv/bin` 加入 PATH 跑 ruff/mypy/pytest/bandit/pip-audit。系统依赖 `libldap2-dev libsasl2-dev` 保留（python-ldap 编译需要）。
- 后端单测运行到 90 秒时由 faulthandler 转储线程栈，120 秒时由 pytest-timeout 的 thread 模式终止。CI 的 Pytest 步骤启用 `PYTHONFAULTHANDLER=1`。前端 Vitest 单测、钩子和清理超时分别为 20、30、10 秒，CI 通过 `npm run test:coverage` 只跑一轮。
- **升级依赖**：改 `pyproject.toml` 的 pin/区间 → `uv lock` 刷新 → 本地跑全量门禁（ruff/mypy/pytest/bandit/pip-audit）通过 → 同一变更提交 `pyproject.toml` 与 `uv.lock`。不要只改其一，否则 `uv lock --check` 会失败。
- **安全升级与 pip-audit 门禁**：CI 跑 `pip-audit --skip-editable`（backend 锁定环境）与 `pip-audit -r requirements-worker.txt`（worker 镜像依赖），均须 0 known vulnerabilities。`uv lock` 不带 `--upgrade` 是增量解析，会保留旧锁陈旧版本；修漏洞用 `uv lock --upgrade-package <pkg>` 定向升级（或 `uv lock --upgrade` 全量升级后回归全量门禁），再 `uv sync --frozen --extra dev` 重跑 pip-audit 确认 exit 0。worker 镜像依赖 pin 在 `backend/requirements-worker.txt`（msgpack/setuptools/urllib3），漏洞修复同步升该文件 pin。
- **mypy 口径**：`mypy app` 在 strict 配置下 0 errors。SQLAlchemy 2.0.51 的 `Select` 泛型参数是元组（`Select[tuple[T]]`），`scoped_select` 与多实体查询按此注解。

## 真实 PG/Redis 集成测试（C-2）

基线 Q-02：测试曾重度依赖 FakeDB/FakeRedis/sqlite，CI 无真实 PG/Redis，迁移只在 sqlite 验证。C-2 起 CI 的 backend-quality job 带真实 **PostgreSQL 16** 与 **Redis 7** service，并落地真库迁移门禁与真实并发/集成用例。

- **CI service**：`postgres:16-alpine` 与 `redis:7-alpine`，镜像 digest 与 `docker-compose.yml`/`docker-compose.ci.yml` 钉扎的一致；PG 凭据 `janusgate/janusgate`、库 `janusgate`、端口 `5432:5432`（`pg_isready` 健康检查），Redis 端口 `6379:6379`（`redis-cli ping` 健康检查）。
- **真库迁移门禁**：`scripts/check-migrations.sh` 设置 `JANUSGATE_PG_MIGRATION_URL`（**仅接受 `postgresql+asyncpg://`** 异步驱动连接串，其它形式清晰报错失败）时，对真实 PG 执行 `upgrade head → alembic check → downgrade base`，并用 `pg_indexes`/`information_schema` 校验 PostgreSQL 专有对象（GIN 表达式索引 `ix_session_command_events_search_vector`、`secret_records.tenant_id` 及其索引）真实建/删，同时断言模型 metadata 仍含该 GIN 索引（防模型侧删除被静默跳过）。未设置该变量时保持原有临时 sqlite 行为。该库会被升级再回滚，**请指向专用测试库，不要指向生产库**。
- **真实并发/集成用例**：`backend/tests/test_real_services_integration.py` 连接真实 PG/Redis，覆盖 refresh 并发重用只放行一次并吊销令牌族（B-1）、2FA 票据正确码并发只签发一次/错误码不消费（B-5）、权限版本并发同事务递增不丢更新（B-3）、`secret_records` 同租户读写与跨租户拒绝（B-7）、真实 PG 迁移后关键对象存在，以及 P2-1 回归（产品路径建用户后立即 login/me/refresh 可用、改密后旧令牌跨秒仍被吊销）。配套 `tests/test_cutoff_second_granularity.py` 以确定性单元锁定截止线整秒对齐语义。
- **截止线整秒对齐（P2-1 产品修复）**：JWT `iat` 取整秒而真实 PG `now()` 带微秒，曾导致建用户/改密后同一秒内登录被口令截止线误拒（/me、refresh 401）。`app/core/deps.py` 的口令/会话截止线比较已把截止线对齐到整秒（覆盖含微秒存量行，跨秒拒绝语义不削弱）；详见任务书第 48 条。
- **环境变量与 skip/强制语义**：
  - `JANUSGATE_REAL_PG_URL`、`JANUSGATE_REAL_REDIS_URL`：真实服务连接串。Redis **必须用非 0 号逻辑库**（如 `redis://localhost:6379/15`），用例会在该库上 `FLUSHDB` 做隔离，指向 0 号库会直接失败以免误清生产数据。
  - 未设置或服务不可达：默认优雅 **skip**（本地无服务不阻断）。
  - `JANUSGATE_REQUIRE_REAL_SERVICES=1`（CI 强制开关）：服务不可用直接 **fail**，真实用例不允许以 skip 通过。CI 的 pytest 步骤已设该开关与上述连接串。
- **本地用 Docker 跑真库用例**：

```bash
# 起临时 PG16 + Redis7（端口避开已占用；这里用 5433/6380）
docker run -d --name janusgate-pg -e POSTGRES_USER=janusgate -e POSTGRES_PASSWORD=janusgate \
  -e POSTGRES_DB=janusgate -p 127.0.0.1:5433:5432 postgres:16-alpine
docker run -d --name janusgate-redis -p 127.0.0.1:6380:6379 redis:7-alpine

cd backend
export JANUSGATE_REAL_PG_URL=postgresql+asyncpg://janusgate:janusgate@127.0.0.1:5433/janusgate
export JANUSGATE_REAL_REDIS_URL=redis://127.0.0.1:6380/15
export JANUSGATE_REQUIRE_REAL_SERVICES=1   # 强制真实执行；不设则无服务时 skip
uv sync --frozen --extra dev
uv run pytest tests/test_real_services_integration.py
# 真库迁移门禁（可选）
JANUSGATE_PG_MIGRATION_URL="$JANUSGATE_REAL_PG_URL" ../scripts/check-migrations.sh

docker rm -f janusgate-pg janusgate-redis   # 用完清理
```

- **失败表现**：强制开关打开时，PG/Redis 连不上、迁移失败或并发用例断言不成立都会让 pytest 失败（非 skip）；真库迁移门禁失败会让对应 CI 步骤 exit 非 0。用例在专用临时 PG 库（`janusgate_c2_<hex>`）上跑完整迁移链并在结束后 `DROP`，Redis 用独立逻辑库，互不污染。
- **口径边界**：真实远端 CI run 未在本环境联网验证；真实环境验证仅本机 Docker（PG16/Redis7 临时容器）。多副本 Redis/Sentinel/Cluster 与真实远端部署的现场验收仍属后续（见任务书第 3.5 节 C-2 行）。

## 字段加密密钥环（C-4）

TOTP 种子、OIDC/OAuth2 Client Secret、RADIUS 共享密钥与通知渠道凭据在库里都是
AES-256-GCM 密文。C-4 起这些列使用**独立于 `SECRET_KEY` 的字段加密密钥环**，密文自带
版本与 key_id：`v1:<key_id>:<base64url(nonce||ciphertext)>`。

| 变量 | 说明 |
|------|------|
| `FIELD_ENCRYPTION_KEYS` | 密钥环，`key_id=密钥材料` 逗号分隔。key_id 限 `[A-Za-z0-9_-]{1,32}`，`legacy` 是保留字。密钥材料必须是 32 字节：64 位 hex（推荐）或 base64/base64url。 |
| `FIELD_ENCRYPTION_ACTIVE_KEY_ID` | 新密文使用的 key_id。单密钥可留空（自动取唯一 key）；多密钥必填且必须命中密钥环。 |
| `FIELD_ENCRYPTION_LEGACY_ENABLED` | 默认 `true`：过渡期允许读取无前缀 legacy 密文（密钥 `sha256(SECRET_KEY)`）。存量重加密完成并验证后设 `false` 废除。 |
| `FIELD_ENCRYPTION_LEGACY_KEY` | 可选，显式指定 legacy 密钥材料（32 字节）。留空按既有派生方式 `sha256(SECRET_KEY)`。 |

生成密钥（每个 key_id 一条，不要复用 `SECRET_KEY`）：

```bash
python -c 'import secrets; print(secrets.token_hex(32))'
```

生产（`APP_ENV=production`）**必须显式设置密钥环**：缺失、弱值（可枚举字节）、与
`SECRET_KEY` 相同或同源（`sha256(SECRET_KEY)`）都会在启动时失败，不静默降级。开发/测试
留空时用代码内公开的确定性常量，不构成生产保护。

Helm：密钥材料只进 Secret（`secret.fieldEncryptionKeys` / `secret.fieldEncryptionLegacyKey`
或 `existingSecret`），`config.fieldEncryptionActiveKeyId` 与
`config.fieldEncryptionLegacyEnabled` 是非敏感配置进 ConfigMap。Compose 经 `.env`
（`env_file`）注入，backend/worker/migrate 三个服务共用同一份密钥环。

**升级注意**：C-4 不新增数据库迁移（C-4 当时唯一 head 为 `c3v1a2b3c4d5`；C-6 起 head 为 `c6v1a2b3c4d5`）。已验证
`users.totp_secret` 的 `String(200)` 足够容纳新格式：TOTP 种子固定 32 字符，
最长 key_id（32 字符）下密文约 116 字符；其余加密列都是 `Text`。升级后既有 legacy
密文仍可读（`FIELD_ENCRYPTION_LEGACY_ENABLED=true`），随后按
[运维手册](runbooks.md)「字段加密密钥轮换与存量重加密（C-4）」跑重加密。

解密失败一律 fail-closed：抛 `FieldDecryptionError`（消息只有稳定码），不再把密文当
明文返回。各调用点的对外口径见[管理员手册](admin.md)「字段加密密钥与 fail-closed（C-4）」。

## Wave 6 升级（共 58 versions，唯一 head `w6a1a2b3c4d5`）

迁移 `w6a1a2b3c4d5` 为组织增加域名，为团队增加状态（默认 `active`），并为组织、团队和项目增加配额字段。域名和配额允许为空，可直接 `alembic upgrade head`。回退执行 `alembic downgrade w5a1a2b3c4d5`，会丢弃这些字段。

## Wave 5 Batch 3 升级

迁移 `w5a1a2b3c4d5` 为会话分享增加权限、账号增加 Windows 域、资产增加 RDP 证书模式与剪贴板策略；均带默认值，可直接 `alembic upgrade head`。回退执行 `alembic downgrade w4d1a2b3c4d5`，会丢弃这些字段。

## Wave 4 升级（Batch 2B）

维护窗口内先备份数据库，停止旧后端写入，再执行 `alembic upgrade head`。迁移 `w4a1a2b3c4d5` 增加租户 IdP Entity ID。使用 SAML 的管理员须先保留本地登录入口，升级后按[管理员手册](admin.md)补填实体 ID。迁移 `w4b1a2b3c4d5` 保留存量授权的次数和限制，新签发的会话授权默认可重连。回退前先关闭在途连接并导出策略和 IdP 配置，降级会移除新增配置列。

迁移 `w4c1a2b3c4d5` 为审批策略和会话新增终端模式，为现有录像表增加格式与命令摘要。升级前关闭在途会话，确认 `GRAPHICAL_RECORDING_ROOT` 和对象存储可写且有足够容量。若高危资产需要逐行拦截，请在恢复访问前将对应审批策略设为 `line_buffered` 并重新签发授权。存量策略默认使用原始 PTY。回退至 Batch 1 前导出新录像和策略并备份数据库，执行 `alembic downgrade w4b1a2b3c4d5` 将删除新增字段，旧版不能校验或播放新格式。

## Wave 5 Batch 1 升级

升级前排空连接，备份数据库和现有密钥，并更新 API 客户端。控制面、网关、worker 与前端应在同一维护窗口升级。原 URL 票据方式已移除，未兑换的旧分享也应重新签发。高危变更新增必填理由，详见[接口文档](api.md)。回退时整组回退，保留新旧密钥和对应备份。旧版本无法读取仅由新主密钥保护的记录。

生产环境必须配置外部 KMS（`KMS_PROVIDER=aws-kms` 或 `external-http`）或显式本地主密钥。使用本地 KMS 时把独立生成的 32 字节随机密钥按 Base64 编码，作为 `VAULT_LOCAL_KMS_MASTER_KEY` 注入所有实例。Helm 建议通过 `secret.existingSecret` 提供同名键。生产拒绝空主密钥及由登录密钥派生的默认主密钥。开发环境仍兼容原回退行为。

在隔离的密钥管理环境中，把旧本地主密钥按 Base64 编码后加入 `VAULT_LOCAL_KMS_PREVIOUS_KEYS`，多把以逗号分隔。原先未配置本地主密钥的部署，旧值为当时 `SECRET_KEY` 的 UTF-8 字节的 SHA-256 摘要，需编码摘要的原始 32 字节。不要输出密钥到日志或在命令行传递密钥。先验证存量解密，再逐项轮换凭据。新写入只使用当前主密钥，确认全部旧记录和备份已妥善迁移后才能移除旧钥。这个密钥环只适用于本地信封加密，切换外部提供方前另行迁移。

`KMS_HTTP_TIMEOUT_SECONDS` 默认 5 秒，范围为大于 0 且不超过 120 秒。外部 KMS 调用在线程池执行，等待超时返回失败。已开始的线程可能继续运行至 SDK 网络超时。

## 独立连接网关与图形录像

HA 配置默认关闭图形网关。RDP/VNC 需要所有连接网关都能访问内部 guacd。Helm 叠加 `values-ha.yaml` 时同时设置 `graphicalGateway.enabled=true`。Compose 在 `.env` 设置 `GRAPHICAL_GATEWAY_ENABLED=true`，启动时增加 `--profile graphical`。确认网络策略允许网关访问 guacd 的 4822 端口，并按下文配置共享录像存储。

[ADR 15](../architecture/15-standalone-connection-gateway-ha-adr.md) 采用 D3=C。迁移 `w4d1a2b3c4d5` 在 sessions 增加实例归属、租约代次、心跳、关闭原因和建连参数。先备份主库和录像，排空旧会话并停止签发，再升级数据库和两个角色。回退前关闭新会话、停止新进程，恢复旧版并执行 `alembic downgrade w4c1a2b3c4d5`，该操作会丢弃新增字段。

- 本地默认 `SERVICE_ROLE=all`。要在同机演示两个控制面和两个网关，使用支持 `!reset` 的 Compose，运行 `docker compose -f docker-compose.yml -f docker-compose.ha.yml up -d --build`。浏览器仍访问 8080，代理监听 8000。该示例共用一台主机、一个 PostgreSQL 和一个 Redis。
- 在 Helm 生产参数上叠加 `-f deploy/helm/janusgate/values-ha.yaml`，再覆盖域名、TLS、Redis、密钥和存储。默认 ingress-nginx 通过 `connectionGateway.paths` 把终端、图形和分享观察 WS 转给网关，REST 转给控制面。使用其他入口时配置等价路径和 Upgrade，保留 Host 和 Origin，禁止记录票据查询串。不要把整个 sessions 前缀转给网关。直接访问前端 Service 会绕过 Ingress。
- 两个角色共用写库、密钥、Redis 和录像。未指定 `secret.existingSecret` 且未传 `secret.secretKey` 和 `secret.databaseUrl` 时，须预建 `<fullname>-secret`，缺失会阻止迁移和启动。内联方式须同时传入两项并满足生产配置检查。
- `SESSION_ATTACH_LOCK_STORE=auto` 在拆分模式或 Redis 票据模式下使用 Redis，票据与观察广播也使用 Redis。memory 仅用于单进程。每个进程默认生成独立 UUID，手动配置 `INSTANCE_ID` 时不能跨副本复用。
- `SESSION_ATTACH_LEASE_TTL_SECONDS` 和 `INSTANCE_HEARTBEAT_TTL_SECONDS` 默认 30，`SESSION_ATTACH_RENEW_INTERVAL_SECONDS` 和 `INSTANCE_HEARTBEAT_INTERVAL_SECONDS` 默认 10，间隔必须小于对应 TTL。网关启动时立即扫描，此后每 `ZOMBIE_REAPER_INTERVAL_SECONDS`（默认 15 秒）检查一次。超过 `ZOMBIE_SESSION_GRACE_SECONDS`（默认 30 秒）且实例心跳和租约均消失时，写库关闭孤儿会话并追加审计事件。

HA 使用本地文件后端时，Helm 申请 ReadWriteMany。确认 StorageClass 支持跨节点读写。已有 ReadWriteOnce PVC 无法原地改访问模式，先停写并复制到新的 RWX 卷，再用 `recordings.existingClaim` 指向新卷，或迁移至 S3。

Compose 默认使用命名卷 `graphical_recordings`，Helm 默认申请 20Gi ReadWriteOnce PVC，两者都挂载到 `/var/lib/janusgate/recordings`。确认 UID/GID 1000 可写。Helm 可设置 `recordings.storageClass`、`recordings.size` 或 `recordings.existingClaim`，单副本本地卷采用 Recreate，升级会短暂停服。卸载时保留 PVC，重装可指定原有 claim。配置 S3 存储后 Helm 不再申请 PVC。

升级前先归档旧临时目录并核对历史录像路径，备份数据库和录像卷，避免执行 `docker compose down -v`。生产环境下 `GRAPHICAL_RECORDING_ROOT` 必须为绝对路径，解析后指向 `/tmp`、`/var/tmp` 或其子目录会使启动失败。升级后录制一段会话，重建后端并验证同一录像可回放。

启用多副本前核对以下条件，并按[操作手册](runbooks.md)进行故障演练。

- `SESSION_CONNECTION_TOKEN_STORE=redis`。
- Redis 连接可用，并已通过 connection token 主链路 smoke。
- 如启用 `DATABASE_READ_REPLICA_URL`，确认读副本延迟不会影响需要强一致的写后读路径。
- Helm HPA 在 memory token store 下会 fail-closed，必须先切到 Redis-backed token store。

原生 SSH 接入默认关闭。启用、主机私钥和端口暴露见[原生 SSH 代理网关](native-ssh-gateway.md)。

## 回滚入口

```bash
helm history janusgate -n janusgate
helm rollback janusgate <REVISION> -n janusgate
kubectl rollout status deployment/janusgate -n janusgate
curl -fsS http://localhost:8000/health
```

涉及数据库迁移时，先按 `deploy/README.md` 的发布与回滚 runbook 判断 schema 是否向后兼容。备份与恢复步骤、必须与数据库一同保护的密钥（`SECRET_KEY`/`AUDIT_CHAIN_HMAC_SECRET`/`FIELD_ENCRYPTION_KEYS` 与 active key_id/legacy 开关）及恢复后验证清单见[运维手册「备份与恢复演练（E-2b）」](runbooks.md)；破坏性迁移前先备份并跑一次 `scripts/backup-restore-drill.sh`。

B-7 升级说明：迁移 `b7v1a2b3c4d5`（接在 `b3v1a2b3c4d5` 后）为 `secret_records` 增加 `tenant_id` 并按已知拥有者（`accounts.secret_id` → `account_backups.secret_id` → `credential_rotations.previous_secret_id`/`new_secret_id` → `ssh_certificate_authorities.private_key_secret_id`）回填存量行；同一 secret 被多租户引用时按该优先级取第一个拥有者，无法推导的孤儿行回退 `default`，不丢数据。升级后建议抽查 `SELECT id, tenant_id FROM secret_records;` 确认归属。该迁移的 downgrade 只删除索引与列，不删除 secret 行；回滚到旧版本后跨租户隔离随之失效，回滚前请评估。

C-3 升级说明：迁移 `c3v1a2b3c4d5`（接在 `b7v1a2b3c4d5` 后，C-6 前为唯一 head）为 `audit_events` 增加 `hash_algorithm`（存量行回填 `sha256`，新事件写 `hmac-sha256`），并新建 `audit_chain_anchors` 链头锚定表。**生产升级前必须设置 `AUDIT_CHAIN_HMAC_SECRET`**（≥32 字符且不同于 `SECRET_KEY`，生成命令 `python -c 'import secrets; print(secrets.token_hex(32))'`；Helm 经 `secret.auditChainHmacSecret` 或 `existingSecret` 注入），否则应用启动即失败——这是有意的 fail-closed，不静默降级为无密钥 SHA-256。存量 legacy 行仍按无密钥 SHA-256 校验，不被误判篡改；升级后建议运行 `python -m app.cli verify-audit-chain --tenant-id <id>` 确认链干净。SIEM 投递 outbox 循环随 worker 进程（`AUDIT_SIEM_DELIVERY_ENABLED` 默认 true；`worker.enabled` 默认 false，现场未验收前不要在生产开启）。downgrade 删锚定表与算法列，不删事件行；回滚后锚定与新链校验失效，回滚前请评估。密钥轮换与死信处置见[运维手册](runbooks.md)「审计链校验与 SIEM outbox 运维（C-3）」。

C-4 升级说明：字段加密密钥环独立于 `SECRET_KEY`，**生产升级前必须设置
`FIELD_ENCRYPTION_KEYS`**（32 字节密钥材料，不得与 `SECRET_KEY` 相同或同源；Helm 经
`secret.fieldEncryptionKeys` 或 `existingSecret` 注入），否则应用启动即失败。不新增迁移
（C-4 当时唯一 head 为 `c3v1a2b3c4d5`，C-6 起为 `c6v1a2b3c4d5`）；`users.totp_secret` 的 `String(200)` 已验证足够容纳
`v1:<key_id>:<base64url(nonce||ct)>`（32 字符 TOTP 种子 + 最长 32 字符 key_id 约 116 字符），
其余加密列为 `Text`。升级后存量无前缀 legacy 密文仍按 `sha256(SECRET_KEY)` 读取
（`FIELD_ENCRYPTION_LEGACY_ENABLED=true`），不会导致既有 TOTP/OIDC/OAuth2/RADIUS/通知凭据
失效；随后运行 `python -m app.cli rotate-field-encryption --dry-run` 与
`python -m app.cli rotate-field-encryption` 把存量重加密到 active key，确认 dry-run 计数为 0
后才可移除旧 key 或把 `FIELD_ENCRYPTION_LEGACY_ENABLED` 设为 `false`。解密失败改为
fail-closed（拒绝认证/拒绝投递），不再静默把密文当秘密使用。回滚到 C-4 之前的版本后，
新格式 `v1:` 密文无法被旧代码解密（旧实现会把密文原样返回），回滚前请评估。

C-6 升级说明：迁移 `c6v1a2b3c4d5`（接在 `c3v1a2b3c4d5` 后）新建
`connector_enrollment_tokens` 表，持久化一次性连接器 enrollment token：只存 SHA-256
摘要（`token_digest` 唯一约束），永不存明文；`used_at`/`used_by_connector_id` 记录原子
消费结果，可选绑定 name/environment/公钥指纹/mTLS 证书指纹/attestation nonce/digest。
升级后管理端不能再无 token 直建受信任连接器：`POST /api/v1/connectors/` 直建路径已移除，
改为管理端 `POST /api/v1/connectors/enrollment-tokens` 签发、连接器 `POST /api/v1/connectors/enroll`
凭 token 注册（详见[连接器信任模型](connectors-trust.md)）。downgrade 删除该表（含未使用
token），不删除已注册连接器；回滚到 C-6 之前后旧直建路径恢复、enrollment 强制失效，回滚前请评估。

E-5a 升级说明：迁移 `e5a1a2b3c4d5`（接在 `c6v1a2b3c4d5` 后）新建
`notification_templates` 租户级通知消息模板表（名称租户内唯一），并为 `notification_deliveries`
补 `(tenant_id, created_at)` 复合索引支撑投递报表时间窗口筛选。模板渲染为应用层白名单变量替换，
不引入模板引擎依赖；downgrade 删除模板表与复合索引，已入队投递的渲染结果随 payload 保留。

E-5b 升级说明：迁移 `e5b1a2b3c4d5`（接在 `e5a1a2b3c4d5` 后，E-5b 当时为唯一 head、49 versions）为
`report_definitions` 增加可空 `sql_text` 列，承载租户级自定义只读 SQL 报表原文（内置模板报表该列为空），
不新增表、不新增权限名。自定义 SQL 报表仅允许保守只读 SELECT 子集（白名单租户表列、必须绑定
`tenant_id = :tenant_id`、行数上限 1000、PG 只读事务 + `statement_timeout = 5000`），创建与运行两处校验，
错误只回稳定码（详见[平台治理](platform-governance.md)「自定义 SQL 报表（E-5b）」）。downgrade 删除
`sql_text` 列（已保存的自定义 SQL 报表定义随之丢失，内置模板/保存模板不受影响）；回滚前请评估。

E-5c 升级说明：**不新增迁移**。更多资源类型标签（asset/account/session）复用既有
`resource_label_bindings` 表（已支持任意 `resource_type`/`resource_id`），E-5c 本身不新增表/权限名/运行时依赖
（E-5c 当时唯一 head 仍 `e5b1a2b3c4d5`；E-5d 后唯一 head 为 `e5d1a2b3c4d5`）。新增通用绑定接口 `PUT /api/v1/governance/labels/{label_id}/bindings/{resource_type}`，
旧资产绑定接口与 `asset_ids` 字段含义不变（详见[平台治理](platform-governance.md)「资源标签」）。无需数据库变更，回滚无 schema 影响。

E-5d 升级说明：迁移 `e5d1a2b3c4d5`（接在 `e5b1a2b3c4d5` 后，E-5d 当时为唯一 head、50 versions）为
`users` 增加可空 `active_organization_id` 列（`String(64)`），承载当前租户内用户显式激活的组织上下文，
不新增表（E-4c 表清单 81/73/8 不变）、不新增权限名/运行时依赖。**存量行无需回填**：认证边界按
「存储值（仍可访问且 active）→ 用户归属组织（可访问）→ null」解析有效激活组织，未切换过的用户行为不变。
切换接口 `POST /api/v1/tenancy/active-organization` 仅 JWT 登录会话可用（API Key 403），目标不存在/跨租户/
不可访问/非 active 统一 404 `ORGANIZATION_NOT_FOUND`；成功切换同事务递增 `users.permissions_version`，
旧 JWT 下一次请求实时重解析新组织权限。downgrade 仅删除 `active_organization_id` 列（已切换用户的激活组织
选择随之丢失，归属组织/角色绑定/权限版本不受影响）；回滚到 E-5d 之前后组织切换能力失效，回滚前请评估。
详见 [RBAC](rbac.md)「组织切换（E-5d）」与[管理员手册](admin.md)「组织切换（E-5d）」。

Wave 3 升级说明（52 versions）。先暂停作业调度并排空 worker，备份数据库，执行 `alembic upgrade head` 到当时的 head `w3a1a2b3c4d5`，再更新 API、worker 和前端。此迁移接在 `e6b1a2b3c4d5` 后，为执行记录增加输出和时间列，为作业增加删除标识。历史输出无法补录。升级失败时先停止写入，优先恢复备份。降级会丢失日志和删除标识，降级前须导出并处理已归档定义。

E-6b 升级说明：迁移 `e6b1a2b3c4d5`（接在 `e5d1a2b3c4d5` 后）删除
`license_configurations` 表。按产品负责人书面决策（2026-12-18），项目直接开源（Apache-2.0），
`#t58` Edition/License 商业授权功能整体下线：`JANUSGATE_EDITION` 与全部 `JANUSGATE_LICENSE_*`
配置项、`GET /api/v1/admin/license-summary`、`POST /api/v1/admin/license-config`、`license:manage`
权限与前端 License / Edition 卡片均已移除，所有功能统一按开源版提供。升级前请从 `.env` /
ConfigMap / Secret 中清理已废弃的 `JANUSGATE_EDITION`、`JANUSGATE_LICENSE_*` 变量（保留不再被读取，
但应避免残留密钥材料）；表内历史授权配置随删表丢失，如需留档请先备份。downgrade 按 baseline
重建空的 `license_configurations` 表，不恢复历史数据；回滚到 E-6b 之前后商业授权端点恢复但
历史配置不恢复，回滚前请评估。许可口径见[许可合规与待决策事项](license-compliance.md)。

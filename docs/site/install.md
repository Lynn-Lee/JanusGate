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

中国大陆可先把同一张 index 镜像同步到自己的 ACR 命名空间，再设 `JANUSGATE_IMAGE_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。仓库路径是 `<namespace>/postgres`、`<namespace>/redis`、`<namespace>/python`，变量只写到命名空间。guacd 设 `JANUSGATE_GUACD_REGISTRY=registry.cn-hangzhou.aliyuncs.com/<namespace>`。digest 只有在整份多架构 index 原样复制时才一致：用 `docker buildx imagetools create`、`skopeo copy --all` 或 `crane copy`。`docker pull` 单架构再 tag、push 会换掉 index digest。

离线机器保持 digest：在有网的机器上 `skopeo copy --all docker://docker.io/library/postgres:16-alpine@sha256:<digest> oci-archive:postgres.tar`，再 `skopeo copy --all oci-archive:postgres.tar docker://<internal>/<namespace>/postgres:16-alpine`。`docker pull --platform` 加 `docker save` / `docker load` 只带一个平台，digest 会变，不能再对上文件里的 `@sha256`。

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

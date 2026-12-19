# JanusGate 操作 Runbook

本页把安装手册与部署基线中的操作步骤整理为可交接的运行清单。真实生产发布前仍以 `deploy/README.md` 的部署与回滚基线为准。

## Operation evidence manifest

可交接的操作证据字段固定在 `docs/site/fixtures/operation-runbook-evidence.json`。该 manifest 把 release、多副本 smoke、rollback 和 secret handling 清单映射到必须记录的命令、结果和密钥边界，随 `scripts/build-docs-site.sh dist/docs-site` 发布到 `fixtures/operation-runbook-evidence.json`，便于审计或外部交付复核。

## License operations evidence manifest

License / Edition 运营证据字段固定在 `docs/site/fixtures/license-operations-evidence.json`，并随 `scripts/build-docs-site.sh dist/docs-site` 发布到 `fixtures/license-operations-evidence.json`。该 manifest 覆盖 external-http 授权服务 SLA、fail-closed drill、timeout budget、目标环境、升级联系人、key custody owner、rotation cadence 和 revocation process。

记录证据时只保存配置状态、负责人和演练结果。不得在 run log、截图、manifest 或 Git 中保存 license key、signing secret、`JANUSGATE_LICENSE_VALIDATION_TOKEN`、私钥、原始授权 payload 或外部授权服务返回的客户数据。

## Runtime alert evidence manifest

运行时告警证据字段固定在 `docs/site/fixtures/runtime-alert-evidence.json`，并随 `scripts/build-docs-site.sh dist/docs-site` 发布到 `fixtures/runtime-alert-evidence.json`。该 manifest 覆盖 Prometheus 规则校验、Alertmanager 路由演练、接收人 owner、通知结果、升级联系人和敏感字段边界。

记录证据时只保存目标环境、规则校验命令、路由策略名称、通知结果和负责人。不得在 run log、manifest 或 Git 中保存 Prometheus 凭据、receiver token、Alertmanager webhook payload、PagerDuty/Slack/email relay secret 或客户指标明细。

## Release checklist

1. 确认 `dev` 已合并目标变更，且 CI 通过。
2. 确认 `backend/pyproject.toml`、`backend/app/main.py`、`deploy/helm/janusgate/Chart.yaml` 和 `deploy/helm/janusgate/values.yaml` 使用一致的 `MAJOR.MINOR.PATCH` 版本。
3. 运行发布门禁：

   ```bash
   git diff --check
   scripts/phase5-release-readiness-smoke.sh
   scripts/build-docs-site.sh dist/docs-site
   scripts/phase5-docs-browser-screenshots-smoke.sh
   ```

4. 如包含数据库迁移，先备份 PostgreSQL，并记录备份对象、时间点、目标版本和操作者。
5. 打 `v*` tag 触发 release pipeline，等待 GHCR image、SBOM 和 Cosign signing 结果。
6. 使用 release image tag 执行 Helm upgrade，并记录 Helm revision。
7. 执行 `/health`、登录、JIT grant、connection token、会话创建和审计写入 smoke。

## Runtime alert drill checklist

目标环境接入运行时告警前，先确认：

- `deploy/monitoring/phase5-runtime-alerts.yaml` 已由目标 Prometheus 或等价规则管理器加载
- `deploy/monitoring/phase5-prometheus.yaml`（或等价配置）已把 `rule_files` 与 `alerting.alertmanagers` 接到 Alertmanager
- `deploy/monitoring/phase5-alertmanager.yaml`（或等价路由）已把 phase5/janusgate-backend 与三条 JanusGateRuntime* 告警送到 incident receiver

1. 运行仓库内 wiring smoke：

   ```bash
   scripts/phase5-runtime-monitoring-smoke.sh
   ```

2. 在目标监控环境执行规则校验，并记录命令与结果：

   ```bash
   promtool check rules deploy/monitoring/phase5-runtime-alerts.yaml
   ```

3. 确认 `JanusGateRuntimeHigh5xxRate`、`JanusGateRuntimeHighP95Latency` 和 `JanusGateRuntimeMetricsEndpointMissing` 都路由到生产 incident receiver（对照 `phase5-alertmanager.yaml`）。
4. 触发一次 controlled firable（推荐合成 `JanusGateRuntimeMetricsEndpointMissing`），确认通知有记录；归档目标环境、路由策略、时间戳、送达结果、ack owner 和升级联系人。
5. 按 `docs/site/fixtures/runtime-alert-evidence.json` 归档证据（含 `studio_redacted_controlled_fire` 字段契约）；不要归档 receiver token、Alertmanager webhook payload、通知平台 secret 或客户指标明细。
6. **现场 blocker**：无目标 Prometheus/Alertmanager 时只保留 Studio wiring；任务行保持「代码已合入，现场未验收」，不得用脱敏示例冒充现场演练。

## Docs screenshot checklist

管理员文档截图更新必须保留固定 evidence id 和脱敏边界。

1. 先确认前端回归测试仍覆盖 Settings License / Edition、Audits SOC2 export 和 Sessions recording timeline。
2. 默认 CI 只执行截图证据 wiring smoke：

   ```bash
   scripts/phase5-docs-browser-screenshots-smoke.sh
   ```

3. 需要重新捕获真实浏览器截图时，在可访问前端 dev/test 控制台和 Playwright 环境中执行；脚本会注入 `docs/site/fixtures/admin-screenshot-data.json`，按 `capture_actions` 完成页面操作，并在截图前校验 `must_show` / `must_not_show`：

   ```bash
   JANUSGATE_CAPTURE_DOC_SCREENSHOTS=1 \
   JANUSGATE_FRONTEND_BASE_URL=http://127.0.0.1:5173 \
   scripts/phase5-docs-browser-screenshots-smoke.sh
   ```

4. 捕获后复核 `docs/site/assets/screenshots/live-screenshots/*.png`，不得包含 bearer token、license key、signing secret、连接串、私钥或真实客户数据；根目录 SVG 资产保留为静态发布包脱敏基线证据。
5. 重新运行 `scripts/build-docs-site.sh dist/docs-site`，确认 manifest 仍包含截图资产和 `screenshotCapture`。

## Capacity load-test checklist

#t55 Studio 锁覆盖压测 runner、证据模板与脱敏 fill helper；无真实 `JANUSGATE_LOAD_TEST_BASE_URL` 时保持「代码已合入，现场未验收」。

1. 离线校验证据合约与容量模型：

   ```bash
   scripts/phase5-capacity-model-smoke.sh
   scripts/phase5-load-test-evidence-smoke.sh
   ```

2. 有真实目标 URL 与环境注入的 access token 时执行：

   ```bash
   JANUSGATE_LOAD_TEST_BASE_URL=https://janusgate.example.internal \
   JANUSGATE_LOAD_TEST_ACCESS_TOKEN=<from-env-only> \
   JANUSGATE_LOAD_TEST_EVIDENCE_OUT=artifacts/phase5-load-test/evidence.json \
   scripts/phase5-core-api-load-test.sh
   ```

3. 无 URL 时 runner 以 **FIELD BLOCKER** 退出；可用 fill helper 仅生成 studio/pending 证据，不得把模板占位数字当成现场验收：

   ```bash
   scripts/phase5-load-test-fill-evidence.sh
   ```

4. 证据不得包含 password/secret/token/private_key/connection_string 字段名或明文。
5. **现场 blocker**：无真实压测目标时任务行保持「代码已合入，现场未验收」。

## Multi-replica smoke checklist


多副本部署必须先满足共享 token store 和数据库读副本条件。默认 `values.yaml` 保持 `replicaCount: 1`；多副本使用 `deploy/helm/janusgate/values-ha.yaml` overlay。

1. 设置 `SESSION_CONNECTION_TOKEN_STORE=redis`，并确认 Redis 可用。
2. 如启用 `DATABASE_READ_REPLICA_URL`，确认读副本延迟不会影响写后读路径。
3. 执行配置级 smoke（含 values-ha 渲染与 `replicaCount>1` fail-closed）：

   ```bash
   scripts/phase5-ha-config-smoke.sh
   ```

4. 在目标 Kubernetes context 中提供真实 PostgreSQL writer/read replica、Redis 和 `SECRET_KEY` 后执行：

   ```bash
   scripts/phase5-k8s-multi-replica-smoke.sh
   ```

5. 验证至少 2 个 ready Pod，并通过 Service port-forward 请求 `/health`。
6. 确认 kill-one-pod 后剩余副本仍可通过 Service 提供 `/health`（脚本默认开启；`JANUSGATE_SMOKE_KILL_POD=0` 可关闭）。
7. 再跑登录到 connection token 消费的主链路 smoke，确认 kill 后 token 签发和消费不丢（Redis GETDEL 路径，不落回单进程假设）。
8. **现场 blocker**：`kubectl config current-context` 未设置或无可达集群时，记录 FIELD BLOCKER，任务行保持「代码已合入，现场未验收」；Studio 配置锁不等于现场验收。

## Release upgrade and destructive migration drill

#t57 Studio 锁覆盖版本门禁与升级/回滚演练路径；无真实集群时保持「代码已合入，现场未验收」。

1. 先跑离线门禁：

   ```bash
   scripts/phase5-release-readiness-smoke.sh
   scripts/check-migrations.sh
   ```

   包含破坏性迁移时，先按「备份与恢复演练（E-2b）」完成 `pg_dump` 备份并跑一次 `scripts/backup-restore-drill.sh` 确认备份可恢复。

2. 在目标（准）生产 kube context 中执行演练（默认拒绝改集群，需显式打开 live）：

   ```bash
   JANUSGATE_RELEASE_DRILL_LIVE=1 \
   JANUSGATE_RELEASE_NAMESPACE=janusgate \
   JANUSGATE_RELEASE_NAME=janusgate \
   scripts/phase5-release-upgrade-rollback-drill.sh
   ```

3. 记录升级前/后 Helm revision 与 `/health`、破坏性迁移备份决策、回滚后 `/health` 与 `rollback_restored_service`。
4. 按 `docs/site/fixtures/release-drill-evidence.json` 归档（含 `studio_redacted_drill` 字段契约）；不要归档数据库密码、连接串或客户数据备份。
5. **现场 blocker**：无 kube context 或未设 `JANUSGATE_RELEASE_DRILL_LIVE=1` 时记录 FIELD BLOCKER；Studio 配置锁不等于现场验收。

## Rollback checklist


应用回滚：

```bash
helm history janusgate -n janusgate
helm rollback janusgate <REVISION> -n janusgate
kubectl rollout status deployment/janusgate -n janusgate
curl -fsS http://localhost:8000/health
```

数据边界：

1. 若本次发布包含数据库迁移，先判断 schema 是否向后兼容。
2. 如果新旧应用不能共用 schema，按备份恢复或显式 down migration runbook 执行（备份与恢复步骤见下「备份与恢复演练（E-2b）」）。
3. 不把 `helm rollback` 误认为数据回滚。
4. 回滚后重复 `/health`、登录、JIT grant、connection token 和审计写入 smoke。

## 备份与恢复演练（E-2b）

基线 Q-06「无备份演练」。本节给出 PostgreSQL 备份策略、可重复的备份恢复演练脚本与恢复后验证清单。与「数据保留与容量（E-2a）」配套：保留清理只删满足条件的运维行，审计链不自动删；任何删除、破坏性迁移或升级前先按本节备份。

### 备份策略

- **逻辑备份**：`pg_dump -Fc`（custom 格式，演练脚本采用）+ `pg_restore --no-owner --no-privileges --exit-on-error`。适合单库迁移、演练与跨版本恢复；大库耗时长，恢复期间无写入一致性点之外的增量。
- **物理备份 + PITR**：`pg_basebackup` 全量 + 持续 WAL 归档到对象存储（如 S3），可恢复到任意时间点（RPO 分钟级）。**真实对象存储 WAL 归档与 PITR 恢复演练需要现场 PG 备份基础设施（验收项 D-7），本仓库脚本不覆盖**；上线前必须在目标环境完成一次 PITR 演练并记录 RTO/RPO。
- **频率建议**：每日全量 + 持续 WAL 归档；破坏性迁移/升级前即时全量（见「Release upgrade and destructive migration drill」第 1 步与 `deploy/README.md`）。
- 备份文件含全部业务数据与字段密文，按生产秘密分级保管与加密存储；不要把备份、连接串或客户数据归档进工单、聊天或文档站。

### 必须与数据库一同保护的密钥

恢复备份只还原数据；下列密钥缺失或不匹配时，恢复出来的库**无法解密字段、无法校验审计链**，业务不可用。密钥与备份必须同等级保护、异地存放，且密钥轮换记录要能与备份时间点对应（恢复旧备份需要当时的 keyring）：

| 密钥/配置 | 用途 | 缺失或不匹配的后果 |
|-----------|------|--------------------|
| `SECRET_KEY` | JWT 签名；legacy 字段解密派生（`sha256(SECRET_KEY)`）；SSH CA master key、账号备份封存等既有派生用途 | 已签发令牌失效；legacy 密文、SSH CA 私钥与账号备份封存不可解 |
| `AUDIT_CHAIN_HMAC_SECRET` | 审计链 keyed HMAC-SHA256 事件哈希（C-3） | `verify-audit-chain` 对 hmac 行报哈希不匹配，无法证明链完整 |
| `FIELD_ENCRYPTION_KEYS` + `FIELD_ENCRYPTION_ACTIVE_KEY_ID` | `v1:<key_id>:` 字段密文解密（C-4，TOTP/OIDC/OAuth2/RADIUS/通知渠道凭据） | 对应 key_id 的密文 fail-closed 拒绝解密，认证/轮换/通知链路不可用 |
| `FIELD_ENCRYPTION_LEGACY_ENABLED` | legacy 无前缀存量密文读取开关 | 关闭后 legacy 存量不可读；恢复旧备份时须按当时开关与 keyring 配置 |

记录备份时同时记录当时的 key_id 清单（**只记 key_id，不记密钥材料**）与 `alembic_version`。

### 演练脚本 `scripts/backup-restore-drill.sh`

流程：读源库 `alembic_version` → 目标库存在性检查 → `pg_dump -Fc` → `CREATE DATABASE` 演练库 → `pg_restore` → 校验 head/关键表/序列/索引 → 可选 `verify-audit-chain` → 退出时 `DROP` 演练库并清理临时目录。输出只含结构化摘要（步骤/对象/计数/耗时），密码与完整连接串一律脱敏，不回显业务行内容。

| 环境变量 | 必填 | 说明 |
|----------|------|------|
| `JANUSGATE_BACKUP_SOURCE_URL` | 是 | 源库 URL：`postgresql://`、`postgres://` 或 `postgresql+asyncpg://`，`user[:password]@host[:port]/dbname`；密码特殊字符须 percent-encode；不接受 query/fragment |
| `JANUSGATE_BACKUP_DRILL_DB` | 是 | 演练目标库名，`[A-Za-z_][A-Za-z0-9_]{0,62}`；**必须不同于源库，已存在即拒绝**（不覆盖任何既有库） |
| `JANUSGATE_BACKUP_EXPECTED_HEAD` | 否 | 预期 alembic head；默认以源库实测为准，设置后源库不符即拒绝 |
| `JANUSGATE_BACKUP_VERIFY_TENANT_ID` | 否 | 设置后对演练库跑 `python -m app.cli verify-audit-chain --tenant-id <id>`；需要与源部署一致的 `SECRET_KEY`/`AUDIT_CHAIN_HMAC_SECRET`/`FIELD_ENCRYPTION_*` 环境。未设置时输出 `status=skipped` 及原因，不假装已跑 |
| `JANUSGATE_BACKUP_PYTHON` | 否 | 跑 CLI 的解释器（默认 `python3`，建议指向锁定环境） |
| `PG_DUMP` / `PG_RESTORE` / `PSQL` | 否 | 客户端命令覆盖（可多词，按空白拆分）；便于容器/测试 shim。覆盖时不做 Docker host 重写 |
| `JANUSGATE_BACKUP_CLIENT_IMAGE` | 否 | Docker 自动模式的客户端镜像（默认 `postgres:16-alpine`） |

客户端解析顺序：显式覆盖 > 本机 `pg_dump`/`pg_restore`/`psql` > Docker 客户端容器（`localhost`/`127.0.0.1` 自动重写为 `host.docker.internal`，临时目录挂进容器）。密码只经 `PGPASSWORD` 传递，不进命令行参数。任何步骤失败非零退出；演练库创建后失败或成功结束都会 `DROP`，清理失败也非零退出。注意 `SIGKILL`（kill -9）无法被 trap 捕获：强杀脚本后须手工 `DROP DATABASE <演练库>` 并删除其 `mktemp` 临时目录（`TMPDIR` 下本轮新建目录），再重跑演练。

本机 Docker PG16 示例（源库已在 head，临时端口按现场空闲选择）：

```bash
docker run -d --name janusgate-drill-pg \
  -e POSTGRES_USER=janusgate -e POSTGRES_PASSWORD=<口令> -e POSTGRES_DB=janusgate \
  -p 127.0.0.1:<端口>:5432 postgres:16-alpine
# 源库先升到 head（alembic upgrade head），再跑演练：
JANUSGATE_BACKUP_SOURCE_URL='postgresql+asyncpg://janusgate:<口令>@127.0.0.1:<端口>/janusgate' \
JANUSGATE_BACKUP_DRILL_DB=janusgate_drill_$(date +%Y%m%d) \
JANUSGATE_BACKUP_VERIFY_TENANT_ID=default \
JANUSGATE_BACKUP_PYTHON=<锁定环境 python> \
scripts/backup-restore-drill.sh
docker rm -f janusgate-drill-pg
```

确定性回归：`backend/tests/test_backup_restore_drill_script.py` 用假客户端 shim 覆盖拒绝路径、步骤顺序、trap 清理与输出脱敏，不依赖数据库。

### 恢复步骤（真实恢复，非演练）

1. 评估 RTO/RPO，停止或隔离写入（维护窗口/只读入口），记录恢复决策与操作者。
2. **恢复到新库，不要直接覆盖生产库**：`CREATE DATABASE <恢复库>` 后 `pg_restore --no-owner --no-privileges --exit-on-error -d <恢复库> <备份文件>`；PITR 则按 `pg_basebackup` + `restore_command`/`recovery_target_time` 起恢复实例。
3. 恢复后验证清单（全部通过才切换）：
   - `alembic_version` 与备份记录的 head 一致；关键表行数与备份时点计数抽查一致；
   - 应用指向恢复库后 `GET /health/ready` 返回 200（DB `SELECT 1` + Redis `PING`）；
   - 管理员登录成功，JIT grant / connection token / 审计写入 smoke 通过；
   - `python -m app.cli verify-audit-chain --tenant-id <id>` 链校验通过（密钥须与备份时点一致）；
   - 字段加密抽查：TOTP 登录、OIDC/通知渠道凭据解密正常（keyring 与 active key_id 对齐备份时点）。
4. 切换连接串/流量到恢复库，观察错误率与审计写入；旧库保留现场供调查，不要立即删除。

### Redis 是可丢缓存，不在 PG 演练范围

Redis 承载会话、refresh 吊销/拉黑、connection token、登录限流等**可丢缓存**：丢失后在线会话失效（用户重新登录）、限流计数清零；**吊销/拉黑记录丢失会使已吊销的 refresh token 在剩余有效期内可能重新可用**，灾难恢复后应评估强制全员重新登录或缩短令牌有效期。Compose 默认 `appendonly yes` 只是缓存持久化，不构成与 PG 一致的时间点备份；Redis RDB/AOF 的备份与恢复不在本 PG 演练脚本范围内。

### 破坏性迁移前备份与恢复顺序

1. 迁移前：`pg_dump` 全量（或确认最近全量 + WAL 可覆盖），记录 head、key_id 清单、时间点与操作者（「Release upgrade and destructive migration drill」第 1 步）。
2. 执行迁移/升级；失败时先应用回滚（`helm rollback`，见「Rollback checklist」），再判断 schema 是否向后兼容。
3. 新旧应用不能共用 schema 时按上「恢复步骤」恢复到新库 → 验证 → 切换；`helm rollback` 不是数据回滚。

### 演练记录字段

每次演练/真实恢复归档：日期与操作者；源库标识（**不含连接串与口令**）；备份格式/大小/存放位置；源与恢复库 `alembic_version`；关键表计数对比；dump/restore/校验/总耗时；`verify-audit-chain` 结果或跳过原因；备份时点 key_id 清单（不含材料）；演练库与临时文件清理确认；失败时的步骤与稳定错误码。

## 错误码历史值

`credential_rotations.error_code` 和 `automation_job_runs.error_code` 现在只保存白名单中的精确错误码。不在白名单里的异常只保存异常类名，并截断到 120，与 `varchar(120)` 一致。覆盖凭据轮换、`account.push` / `account.verify` / `account.backup` / `account.gather` / `account.remove` / `account.verify_gateway`，以及 `ansible.playbook` 和 `job.adhoc`。同一次 `credential.rotate` / `account.change_secret` 写入两列时使用同一个值。

不用前缀。`ACCOUNT_SUP3RS3CRET` 这种带前缀的伪造串不在白名单里，不会落库。全大写口令、`PASSWORD=SECRET`、私钥片段、超长文本和自定义 `__str__` 同样只留下异常类名。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它会把该时刻之前、非空且不在白名单枚举里的值改成 `LEGACY_ROTATION_ERROR`。白名单中的值（例如 `CONNECTOR_ROTATION_FAILED`、`VAULT_SECRET_UNAVAILABLE`、`ANSIBLE_PLAYBOOK_FAILED`、`HOST_KEY_UNAPPROVED`）会保留。异常类名不在白名单里，截止时间之前的历史类名也会被改成这个固定值；截止时间之后新写入的类名不会被这条语句碰到。

幂等：白名单中的值不满足 `NOT IN`，重复执行不会改它们。已经被写成 `LEGACY_ROTATION_ERROR` 的行不在白名单里，再次执行仍写成同一个值，结果不变。可以重复执行。

`account.check` 只写入配置枚举，不写异常原文，所以不在 `automation_job_runs` 的 `job_type` 条件里。那些配置枚举已经在同一白名单中；如果去掉 `job_type` 条件，它们仍会保留。

```sql
UPDATE credential_rotations
SET error_code = 'LEGACY_ROTATION_ERROR'
WHERE error_code IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-09 00:00:00+00'
  AND error_code NOT IN (
    'ACCOUNT_BACKUP_FAILED',
    'ACCOUNT_BACKUP_RESTORE_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
    'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
    'ACCOUNT_GATHER_FAILED',
    'ACCOUNT_INACTIVE',
    'ACCOUNT_NOT_FOUND',
    'ACCOUNT_NOT_ZONE_GATEWAY',
    'ACCOUNT_PROTOCOL_MISSING',
    'ACCOUNT_PUSH_FAILED',
    'ACCOUNT_PUSH_KEY_ONLY',
    'ACCOUNT_PUSH_SSH_ONLY',
    'ACCOUNT_REMOVE_FAILED',
    'ACCOUNT_REMOVE_SSH_ONLY',
    'ACCOUNT_SECRET_REFERENCE_MISSING',
    'ACCOUNT_USERNAME_MISSING',
    'ACCOUNT_VERIFY_FAILED',
    'ACCOUNT_VERIFY_SSH_ONLY',
    'ADHOC_ARGS_NOT_ALLOWED',
    'ADHOC_ARGS_REQUIRED',
    'ADHOC_ARGS_TOO_LONG',
    'ADHOC_MODULE_NOT_ALLOWED',
    'ANSIBLE_ADHOC_FAILED',
    'ANSIBLE_ADHOC_TIMED_OUT',
    'ANSIBLE_PLAYBOOK_FAILED',
    'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
    'ANSIBLE_PLAYBOOK_TIMED_OUT',
    'ASSET_INACTIVE',
    'AUTOMATION_BACKUP_TIMED_OUT',
    'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
    'AUTOMATION_CHECK_TIMED_OUT',
    'AUTOMATION_DELIVERY_EXHAUSTED',
    'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
    'AUTOMATION_GATHER_TIMED_OUT',
    'AUTOMATION_POISON_PRIMARY_KEY',
    'AUTOMATION_PUSH_TIMED_OUT',
    'AUTOMATION_REMOVE_TIMED_OUT',
    'AUTOMATION_ROTATION_TIMED_OUT',
    'AUTOMATION_SCAN_TIMED_OUT',
    'AUTOMATION_VERIFY_TIMED_OUT',
    'BACKUP_KEY_UNAVAILABLE',
    'BACKUP_NOT_FOUND',
    'CONNECTOR_ROTATION_FAILED',
    'GATEWAY_VERIFY_PROBE_FAILED',
    'HOST_KEY_UNAPPROVED',
    'KMS_AWS_SDK_UNAVAILABLE',
    'KMS_UNWRAP_DENIED',
    'KMS_UNWRAP_RESPONSE_INVALID',
    'KMS_WRAP_FAILED',
    'KMS_WRAP_RESPONSE_INVALID',
    'LOCAL_VAULT_ROTATION_REFUSED',
    'SECRET_DATA_KEY_INVALID',
    'SECRET_DATA_KEY_MISSING',
    'SECRET_DECRYPT_FAILED',
    'SECRET_NOT_FOUND',
    'SECRET_REVOKED',
    'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
    'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
    'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
    'SSH_ALGORITHM_NEGOTIATION_FAILED',
    'SSH_AUTH_FAILED',
    'SSH_CLOSE_FAILED',
    'SSH_COMMAND_FAILED',
    'SSH_COMMAND_TIMEOUT',
    'SSH_CONNECT_FAILED',
    'SSH_CONNECT_TIMEOUT',
    'SSH_CREDENTIAL_MISSING',
    'SSH_HOST_KEY_REJECTED',
    'SSH_HOST_KEY_SCAN_FAILED',
    'SSH_HOST_KEY_SCAN_TIMEOUT',
    'SSH_INTERACTIVE_IO_FAILED',
    'SSH_INTERACTIVE_OPEN_FAILED',
    'SSH_INTERACTIVE_READ_TIMEOUT',
    'SSH_PRIVATE_KEY_INVALID',
    'SSH_PUBLIC_KEY_DERIVE_FAILED',
    'SSH_PUBLIC_KEY_INVALID',
    'SSH_PUSH_FAILED',
    'SSH_SFTP_DOWNLOAD_FAILED',
    'SSH_SFTP_OPEN_FAILED',
    'SSH_SFTP_TIMEOUT',
    'SSH_SFTP_UPLOAD_FAILED',
    'SSH_TRUSTED_HOST_KEY_MISSING',
    'SSH_VERIFY_PROBE_FAILED',
    'UNSUPPORTED_KMS_WRAPPED_KEY',
    'VAULT_SECRET_ID_INVALID',
    'VAULT_SECRET_RESPONSE_INVALID',
    'VAULT_SECRET_UNAVAILABLE'
);

UPDATE automation_job_runs
SET error_code = 'LEGACY_ROTATION_ERROR'
WHERE job_type IN (
    'credential.rotate',
    'account.change_secret',
    'account.verify',
    'account.push',
    'account.remove',
    'account.gather',
    'account.verify_gateway',
    'account.backup',
    'ansible.playbook',
    'job.adhoc'
  )
  AND error_code IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-09 00:00:00+00'
  AND error_code NOT IN (
    'ACCOUNT_BACKUP_FAILED',
    'ACCOUNT_BACKUP_RESTORE_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
    'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
    'ACCOUNT_GATHER_FAILED',
    'ACCOUNT_INACTIVE',
    'ACCOUNT_NOT_FOUND',
    'ACCOUNT_NOT_ZONE_GATEWAY',
    'ACCOUNT_PROTOCOL_MISSING',
    'ACCOUNT_PUSH_FAILED',
    'ACCOUNT_PUSH_KEY_ONLY',
    'ACCOUNT_PUSH_SSH_ONLY',
    'ACCOUNT_REMOVE_FAILED',
    'ACCOUNT_REMOVE_SSH_ONLY',
    'ACCOUNT_SECRET_REFERENCE_MISSING',
    'ACCOUNT_USERNAME_MISSING',
    'ACCOUNT_VERIFY_FAILED',
    'ACCOUNT_VERIFY_SSH_ONLY',
    'ADHOC_ARGS_NOT_ALLOWED',
    'ADHOC_ARGS_REQUIRED',
    'ADHOC_ARGS_TOO_LONG',
    'ADHOC_MODULE_NOT_ALLOWED',
    'ANSIBLE_ADHOC_FAILED',
    'ANSIBLE_ADHOC_TIMED_OUT',
    'ANSIBLE_PLAYBOOK_FAILED',
    'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
    'ANSIBLE_PLAYBOOK_TIMED_OUT',
    'ASSET_INACTIVE',
    'AUTOMATION_BACKUP_TIMED_OUT',
    'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
    'AUTOMATION_CHECK_TIMED_OUT',
    'AUTOMATION_DELIVERY_EXHAUSTED',
    'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
    'AUTOMATION_GATHER_TIMED_OUT',
    'AUTOMATION_POISON_PRIMARY_KEY',
    'AUTOMATION_PUSH_TIMED_OUT',
    'AUTOMATION_REMOVE_TIMED_OUT',
    'AUTOMATION_ROTATION_TIMED_OUT',
    'AUTOMATION_SCAN_TIMED_OUT',
    'AUTOMATION_VERIFY_TIMED_OUT',
    'BACKUP_KEY_UNAVAILABLE',
    'BACKUP_NOT_FOUND',
    'CONNECTOR_ROTATION_FAILED',
    'GATEWAY_VERIFY_PROBE_FAILED',
    'HOST_KEY_UNAPPROVED',
    'KMS_AWS_SDK_UNAVAILABLE',
    'KMS_UNWRAP_DENIED',
    'KMS_UNWRAP_RESPONSE_INVALID',
    'KMS_WRAP_FAILED',
    'KMS_WRAP_RESPONSE_INVALID',
    'LOCAL_VAULT_ROTATION_REFUSED',
    'SECRET_DATA_KEY_INVALID',
    'SECRET_DATA_KEY_MISSING',
    'SECRET_DECRYPT_FAILED',
    'SECRET_NOT_FOUND',
    'SECRET_REVOKED',
    'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
    'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
    'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
    'SSH_ALGORITHM_NEGOTIATION_FAILED',
    'SSH_AUTH_FAILED',
    'SSH_CLOSE_FAILED',
    'SSH_COMMAND_FAILED',
    'SSH_COMMAND_TIMEOUT',
    'SSH_CONNECT_FAILED',
    'SSH_CONNECT_TIMEOUT',
    'SSH_CREDENTIAL_MISSING',
    'SSH_HOST_KEY_REJECTED',
    'SSH_HOST_KEY_SCAN_FAILED',
    'SSH_HOST_KEY_SCAN_TIMEOUT',
    'SSH_INTERACTIVE_IO_FAILED',
    'SSH_INTERACTIVE_OPEN_FAILED',
    'SSH_INTERACTIVE_READ_TIMEOUT',
    'SSH_PRIVATE_KEY_INVALID',
    'SSH_PUBLIC_KEY_DERIVE_FAILED',
    'SSH_PUBLIC_KEY_INVALID',
    'SSH_PUSH_FAILED',
    'SSH_SFTP_DOWNLOAD_FAILED',
    'SSH_SFTP_OPEN_FAILED',
    'SSH_SFTP_TIMEOUT',
    'SSH_SFTP_UPLOAD_FAILED',
    'SSH_TRUSTED_HOST_KEY_MISSING',
    'SSH_VERIFY_PROBE_FAILED',
    'UNSUPPORTED_KMS_WRAPPED_KEY',
    'VAULT_SECRET_ID_INVALID',
    'VAULT_SECRET_RESPONSE_INVALID',
    'VAULT_SECRET_UNAVAILABLE'
);
```


## 会话失败原因历史值

`sessions.failure_reason` 现在只保存白名单中的精确错误码，或截断到 120 的异常类名。`JIT_GRANT_NOT_ACTIVE:` 后面只允许 `active`、`used`、`expired`、`revoked`。连接失败的 HTTP `detail` 和 `session.failed` / `session.connector_release_failed` 的 `reason_code` 使用同一个值。图形租约和录像不在这里清理，见下面的「图形失败原因历史值」。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它幂等：白名单中的值不满足 `NOT IN`，重复执行不会改它们。已经被写成 `LEGACY_SESSION_FAILURE` 的行不在白名单里，再次执行仍写成同一个值。不更新 `audit_events`。

```sql
UPDATE sessions
SET failure_reason = 'LEGACY_SESSION_FAILURE'
WHERE failure_reason <> ''
  AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
  AND failure_reason NOT IN (
    'ACCOUNT_BACKUP_FAILED',
    'ACCOUNT_BACKUP_RESTORE_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
    'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
    'ACCOUNT_GATHER_FAILED',
    'ACCOUNT_INACTIVE',
    'ACCOUNT_NOT_FOUND',
    'ACCOUNT_NOT_ZONE_GATEWAY',
    'ACCOUNT_PROTOCOL_MISSING',
    'ACCOUNT_PUSH_FAILED',
    'ACCOUNT_PUSH_KEY_ONLY',
    'ACCOUNT_PUSH_SSH_ONLY',
    'ACCOUNT_REMOVE_FAILED',
    'ACCOUNT_REMOVE_SSH_ONLY',
    'ACCOUNT_SECRET_REFERENCE_MISSING',
    'ACCOUNT_USERNAME_MISSING',
    'ACCOUNT_VERIFY_FAILED',
    'ACCOUNT_VERIFY_SSH_ONLY',
    'ADHOC_ARGS_NOT_ALLOWED',
    'ADHOC_ARGS_REQUIRED',
    'ADHOC_ARGS_TOO_LONG',
    'ADHOC_MODULE_NOT_ALLOWED',
    'ANSIBLE_ADHOC_FAILED',
    'ANSIBLE_ADHOC_TIMED_OUT',
    'ANSIBLE_PLAYBOOK_FAILED',
    'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
    'ANSIBLE_PLAYBOOK_TIMED_OUT',
    'APPROVAL_CONSTRAINT_MISMATCH',
    'APPROVAL_EXPIRED',
    'APPROVAL_GRANT_REQUIRED',
    'APPROVAL_REQUIRED',
    'ASSET_INACTIVE',
    'ASSET_PERMISSION_DENIED',
    'AUTOMATION_BACKUP_TIMED_OUT',
    'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
    'AUTOMATION_CHECK_TIMED_OUT',
    'AUTOMATION_DELIVERY_EXHAUSTED',
    'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
    'AUTOMATION_GATHER_TIMED_OUT',
    'AUTOMATION_POISON_PRIMARY_KEY',
    'AUTOMATION_PUSH_TIMED_OUT',
    'AUTOMATION_REMOVE_TIMED_OUT',
    'AUTOMATION_ROTATION_TIMED_OUT',
    'AUTOMATION_SCAN_TIMED_OUT',
    'AUTOMATION_VERIFY_TIMED_OUT',
    'BACKUP_KEY_UNAVAILABLE',
    'BACKUP_NOT_FOUND',
    'CONNECTION_TOKEN_ACCOUNT_MISMATCH',
    'CONNECTION_TOKEN_ACTION_MISMATCH',
    'CONNECTION_TOKEN_ASSET_MISMATCH',
    'CONNECTION_TOKEN_COLLISION',
    'CONNECTION_TOKEN_CONNECTOR_MISSING',
    'CONNECTION_TOKEN_EXPIRED',
    'CONNECTION_TOKEN_JIT_GRANT_MISMATCH',
    'CONNECTION_TOKEN_NOT_FOUND',
    'CONNECTION_TOKEN_PROTOCOL_MISMATCH',
    'CONNECTION_TOKEN_STORE_NOT_CONFIGURED',
    'CONNECTION_TOKEN_SUBJECT_MISMATCH',
    'CONNECTION_TOKEN_TENANT_MISMATCH',
    'CONNECTOR_NOT_TRUSTED',
    'CONNECTOR_PROTOCOL_UNSUPPORTED',
    'CONNECTOR_ROTATION_FAILED',
    'CONNECTOR_TARGET_UNRESOLVED',
    'CONNECT_METHOD_ACL_REJECTED',
    'ENDPOINT_ROUTE_UNAVAILABLE',
    'GATEWAY_VERIFY_PROBE_FAILED',
    'HOST_KEY_CHANGED',
    'HOST_KEY_REJECTED',
    'HOST_KEY_UNAPPROVED',
    'JIT_GRANT_ACCOUNT_MISMATCH',
    'JIT_GRANT_ACTION_MISMATCH',
    'JIT_GRANT_ASSET_MISMATCH',
    'JIT_GRANT_CLIENT_NOT_CONFIGURED',
    'JIT_GRANT_EXPIRED',
    'JIT_GRANT_NOT_ACTIVE:active',
    'JIT_GRANT_NOT_ACTIVE:expired',
    'JIT_GRANT_NOT_ACTIVE:revoked',
    'JIT_GRANT_NOT_ACTIVE:used',
    'JIT_GRANT_NOT_FOUND',
    'JIT_GRANT_PROTOCOL_MISMATCH',
    'JIT_GRANT_RESERVATION_CONFLICT',
    'JIT_GRANT_SUBJECT_MISMATCH',
    'JIT_GRANT_USAGE_EXHAUSTED',
    'K8S_COMMAND_DENIED',
    'K8S_CONNECT_FAILED',
    'K8S_CONNECT_TIMEOUT',
    'K8S_CONTAINER_FORBIDDEN',
    'K8S_CREDENTIAL_MISSING',
    'K8S_EXEC_REJECTED',
    'K8S_HTTPS_CA_REQUIRED',
    'K8S_INSECURE_TRANSPORT',
    'K8S_NAMESPACE_FORBIDDEN',
    'K8S_NAMESPACE_MISSING',
    'K8S_NAMESPACE_OVERREACH',
    'K8S_POD_REQUIRED',
    'K8S_TARGET_INCOMPLETE',
    'K8S_TLS_CA_INVALID',
    'K8S_TLS_CA_MISSING',
    'K8S_TLS_HANDSHAKE_FAILED',
    'K8S_TOKEN_REQUEST_FAILED',
    'KMS_AWS_SDK_UNAVAILABLE',
    'KMS_UNWRAP_DENIED',
    'KMS_UNWRAP_RESPONSE_INVALID',
    'KMS_WRAP_FAILED',
    'KMS_WRAP_RESPONSE_INVALID',
    'LOCAL_VAULT_ROTATION_REFUSED',
    'LOGIN_ACL_REJECTED',
    'LOGIN_ACL_REVIEW_REQUIRED',
    'LOGIN_ASSET_ACL_REJECTED',
    'LOGIN_ASSET_ACL_REVIEW_REQUIRED',
    'MFA_REQUIRED',
    'MISSING_ACTION',
    'NO_MATCHING_POLICY',
    'POLICY_CLIENT_NOT_CONFIGURED',
    'POLICY_DENY',
    'POLICY_EVALUATE_FAILED',
    'SECRET_DATA_KEY_INVALID',
    'SECRET_DATA_KEY_MISSING',
    'SECRET_DECRYPT_FAILED',
    'SECRET_NOT_FOUND',
    'SECRET_REVOKED',
    'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
    'SESSION_NOT_CLOSABLE',
    'SESSION_NOT_FOUND',
    'SESSION_OWNER_MISMATCH',
    'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
    'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
    'SSH_ALGORITHM_NEGOTIATION_FAILED',
    'SSH_AUTH_FAILED',
    'SSH_CLOSE_FAILED',
    'SSH_COMMAND_FAILED',
    'SSH_COMMAND_TIMEOUT',
    'SSH_CONNECT_FAILED',
    'SSH_CONNECT_TIMEOUT',
    'SSH_CREDENTIAL_MISSING',
    'SSH_HOST_KEY_REJECTED',
    'SSH_HOST_KEY_SCAN_FAILED',
    'SSH_HOST_KEY_SCAN_TIMEOUT',
    'SSH_INTERACTIVE_IO_FAILED',
    'SSH_INTERACTIVE_OPEN_FAILED',
    'SSH_INTERACTIVE_READ_TIMEOUT',
    'SSH_PRIVATE_KEY_INVALID',
    'SSH_PUBLIC_KEY_DERIVE_FAILED',
    'SSH_PUBLIC_KEY_INVALID',
    'SSH_PUSH_FAILED',
    'SSH_SFTP_DOWNLOAD_FAILED',
    'SSH_SFTP_OPEN_FAILED',
    'SSH_SFTP_TIMEOUT',
    'SSH_SFTP_UPLOAD_FAILED',
    'SSH_TRUSTED_HOST_KEY_MISSING',
    'SSH_VERIFY_PROBE_FAILED',
    'TENANT_MISMATCH',
    'UNKNOWN_RESOURCE',
    'UNKNOWN_SUBJECT',
    'UNSUPPORTED_KMS_WRAPPED_KEY',
    'VAULT_SECRET_ID_INVALID',
    'VAULT_SECRET_RESPONSE_INVALID',
    'VAULT_SECRET_UNAVAILABLE',
    'ZONE_GATEWAY_UNAVAILABLE'
  )
```

## 通知投递错误历史值

`notification_deliveries.last_error` 只保存 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED`、`CHANNEL_CREDENTIAL_UNDECRYPTABLE`（C-4：渠道凭据密文不可解密，fail-closed 不外呼）或截断到 120 的异常类名。HTTP 状态码、下游正文、URL userinfo 和口令不写入该列。资产连通性探测的 `error` 没有独立数据列，不在这里清理。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它幂等：白名单中的值不满足 `NOT IN`，重复执行不会改它们。已经被写成 `LEGACY_DELIVERY_ERROR` 的行不在白名单里，再次执行仍写成同一个值。

```sql
UPDATE notification_deliveries
SET last_error = 'LEGACY_DELIVERY_ERROR'
WHERE last_error IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
  AND last_error NOT IN (
    'WEBHOOK_DELIVERY_HTTP_FAILED',
    'WEBHOOK_DELIVERY_TRANSPORT_FAILED',
    'CHANNEL_CREDENTIAL_UNDECRYPTABLE'
  )
```

## SIEM 投递错误历史值

SIEM 投递边界仍是桩（B-6 明确声明，S-07）：默认未配置时当前事件不会离开本系统。未配置真实投递时事件 `siem_delivery_status` 为 `not_configured`（未投递/未配置），`siem_delivery_error` 为 null、不写重试时间、投递尝试为 0。原 `force_siem_failure` 测试钩子已移除（B-6），审计 metadata 不再影响投递行为；通用审计写 POST 接口也已移除，审计仅由服务端钩子写入。C-3 起投递经 outbox 异步解耦（见下方「审计链校验与 SIEM outbox 运维」）：注入已配置客户端时创建只落库 `pending`，worker 投递成功才 `delivered`、失败才 `failed`、超限进 `dead_letter`。真实远端 SIEM 端点尚未实现与验收（后续独立任务，不在 C-5 范围；C-5 已落地生产配置护栏与 outbox 事务外投递边界，见下方「合规报表生产护栏（C-5）」）。

`audit_events.siem_delivery_error` 只保存 `SIEM_DELIVERY_FAILED` 或异常类名。hash chain 的计算排除 `siem_delivery_*`，只改这一列不破坏 hash。作业 `error_code` 白名单未改，这里不新增 `error_code` 清洗。`account.check` 仍不在上面「错误码历史值」的 `job_type` 条件里。下面的清洗 SQL 仅约束落库错误值，不代表已有真实投递。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它幂等：白名单中的值不满足 `NOT IN`，重复执行不会改它们。已经被写成 `LEGACY_SIEM_DELIVERY_ERROR` 的行不在白名单里，再次执行仍写成同一个值。

```sql
UPDATE audit_events
SET siem_delivery_error = 'LEGACY_SIEM_DELIVERY_ERROR'
WHERE siem_delivery_error IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
  AND siem_delivery_error NOT IN (
    'SIEM_DELIVERY_FAILED'
  )
```

## 审计链校验与 SIEM outbox 运维（C-3）

### 链校验与锚定

- 定期或 incident 后运行 `python -m app.cli verify-audit-chain --tenant-id <id>`（容器内 `docker compose exec -T backend python -m app.cli verify-audit-chain --tenant-id default`）。只读，不写库、不投递；一致退出码 0，异常退出码 1。输出只含计数、稳定问题码、序号与事件/锚定 ID，不含消息正文或密钥。
- 问题码处置：`AUDIT_CHAIN_EVENT_HASH_MISMATCH`（行内容被改或密钥不匹配）→ 先确认是否刚轮换密钥（见下），再查该行变更来源；`AUDIT_CHAIN_PREVIOUS_HASH_MISMATCH`/`AUDIT_CHAIN_SEQUENCE_GAP`（链衔接断裂）→ 按篡改/误删调查，保留现场；`AUDIT_CHAIN_TAIL_TRUNCATED`/`AUDIT_CHAIN_ANCHOR_EVENT_MISMATCH`（尾部被删/回滚）→ 对照备份与 binlog/WAL 定位删除点；`AUDIT_CHAIN_ANCHOR_HASH_MISMATCH`/`AUDIT_CHAIN_ANCHOR_LINK_MISMATCH`（锚定被改）→ 锚定表与事件表一并核查。
- 锚定默认每条事件同事务写入（`AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS=1`）。调大 N 减少锚定行，但尾部删除的检测粒度变粗（只能发现最后锚点之后的删除）。纯 legacy 链（C-3 前写入、无锚定）校验不报 `ANCHOR_MISSING`；写入新事件后开始锚定。
- 锚定与事件同库，防部分篡改与误操作；整库沦陷（事件与锚定一起被重写）无法靠本机制发现，需外部 WORM 归档（合规报表导出路径）兜底。不要虚报「已外部锚定」。**同库沦陷降级向量（审核探针证实）**：攻击者可删除全部 `audit_chain_anchors`，把每行 `hash_algorithm` 改为 `sha256` 并用无密钥 SHA-256 重算整链，库内 `verify-audit-chain` 会返回通过——无密钥降级重写无法靠库内校验发现，必须依赖外部 WORM/离线锚定兜底（定期把链头/合规报表导出到库外只读存储）。

### 密钥轮换

- `AUDIT_CHAIN_HMAC_SECRET` 轮换后，旧 HMAC 行用新密钥重算会报 `AUDIT_CHAIN_EVENT_HASH_MISMATCH`——这是预期：HMAC 校验依赖写入时的密钥。轮换前先用旧密钥跑一次链校验确认基线干净，归档旧密钥（离线保管）供历史行校验；服务端校验函数支持显式传密钥（`verify_tenant_chain(..., secret=<旧密钥>)`）。legacy `sha256` 行不受密钥轮换影响。
- 不要复用 `SECRET_KEY` 作为审计链密钥（生产 Settings 校验直接拒绝）。密钥只经环境/Secret 注入，不在响应、审计或日志中回显。

### outbox 重试与死信

- 投递循环随 worker 进程运行（`AUDIT_SIEM_DELIVERY_ENABLED` 默认 true；`worker.enabled` 默认 false，现场未验收前不要在生产开启 worker）。独立单例锁 `janusgate:audit-siem-delivery:scheduler-lock`，只有持锁副本投递。
- 失败事件按 `AUDIT_SIEM_DELIVERY_RETRY_DELAY_SECONDS`（默认 300s）重试，达到 `AUDIT_SIEM_DELIVERY_MAX_ATTEMPTS`（默认 3）进 `dead_letter`，不再自动重试。查死信：`SELECT id, tenant_id, sequence_number, siem_delivery_error, siem_delivery_attempts FROM audit_events WHERE siem_delivery_status = 'dead_letter';`。核查下游后如需重投，把状态改回 `pending` 并清空 `siem_next_retry_at`（只改投递列，不破坏 hash 链）；该操作本身应留运维记录。
- 投递是 at-least-once：claim 短事务先提交尝试次数与可见性窗口，投递后、更新提交前退出时事件保持 `pending`/`failed`，可见性窗口到期后重投，接收方按事件 id 去重。`siem_delivery_attempts` 在 claim 提交时即落库：系统性崩溃也会推进次数，预算耗尽的行在下一轮 claim 直接进 `dead_letter`，不再无限重投（监控仍应关注长期 pending/failed 的事件）。单轮异常只记异常类名不终止循环；SIGTERM 随消费循环优雅取消。
- **事务边界（C-5，审核 P2-1 已修复）**：worker 按「短事务 claim+commit → 事务外投递 → 短事务更新」三段处理。claim 用 `FOR UPDATE SKIP LOCKED` 领取到期行、递增尝试次数并把 `siem_next_retry_at` 推后一个可见性窗口（批大小×单条超时+60s），提交后立即释放行锁；外部投递期间不持有数据库行/表锁，同租户新事件追加（`latest_for_update`）不会被慢外呼阻塞（真实 PG 回归：慢外呼期间同租户追加毫秒级完成）；更新短事务只写 `siem_delivery_*` 列。可见性窗口内在途行不会被其它 tick/副本重复领取。真实远端 SIEM HTTP/syslog/Kafka 端点仍是后续独立任务（见「SIEM 投递错误历史值」）。
- 内置桩未配置（`is_configured=False`）时事件为 `not_configured`，worker 空操作、永不领取；监控不应把「SIEM failed=0」当作投递健康。

## 合规报表生产护栏（C-5）

- **生产强制形态**：`APP_ENV=production` 时 `COMPLIANCE_REPORT_SIGNER_PROVIDER` 必须 `aws-kms`（拒绝 `local-hmac`/`external-hmac`，二者仅开发/测试边界，不算云 KMS 签章），`COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER` 必须 `external-http`（拒绝 `memory`，内存归档不构成 WORM 保护）。`external-http` 启动即校验：`COMPLIANCE_REPORT_WORM_ARCHIVE_URL` 必须 `https://` 开头、`COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 非空、`COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS > 0`（不再懒到构造归档存储才报错）。`aws-kms` 必填 key_id/region（可回落 `KMS_KEY_ID`/`KMS_AWS_REGION`），endpoint 设置时必须 HTTPS，MAC 算法非空。
- **fail-fast 排障**：以上任一不满足时进程启动即失败（含 Helm pre-install/pre-upgrade migrate Job——alembic env 读取同一份 Settings）。报错只含配置项名与稳定说明，不回显密钥/令牌材料（`hide_input_in_errors`）。处置：按 [install.md](install.md)「合规报表生产护栏（C-5）」补齐 ConfigMap/Secret 值后重启；不要用降级 provider 绕过生产护栏。开发/测试（`APP_ENV=development`）维持 `local-hmac` + `memory` 默认，本地不受影响。**Compose 生产部署必须在 `.env` 显式设置 `APP_ENV=production`**：compose 不内置该默认，未显式设置时按开发环境启动、护栏不生效（静默保留 local-hmac + memory），排查「生产为何没拦住」时先核对 `APP_ENV`。
- **注入路径**：非敏感配置经 Helm `config.complianceReport*`（ConfigMap）；`COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 与 `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 只经 `secret.complianceReportWormArchiveToken` / `secret.complianceReportExternalHmacSecret`（或 `existingSecret` 同名键）进 Secret，绝不进 ConfigMap。chart 默认 `config.appEnv: production` + signer `aws-kms` + WORM `external-http`：未填写必填运维值（KMS key/region、WORM URL/token）时启动 fail-fast 是预期行为。
- **投递事务边界**：outbox worker 外部投递期间不持有数据库行/表锁（短事务 claim → 事务外投递 → 短事务更新），慢外呼不阻塞同租户审计追加；详见上方「审计链校验与 SIEM outbox 运维（C-3）」的 outbox 小节。真实远端 SIEM 端点接入是后续独立任务，接入时复用本事务边界，不得把外呼移回事务内。

## 字段加密密钥轮换与存量重加密（C-4）

覆盖列：`users.totp_secret`、`oidc_providers.client_secret_encrypted`、
`oauth2_providers.client_secret_encrypted`、`radius_providers.secret_encrypted`、
`webhook_endpoints.credential_encrypted`。密文格式 `v1:<key_id>:<base64url(nonce||ct)>`；
无前缀的是 legacy 存量（密钥 `sha256(SECRET_KEY)`）。

### 轮换前准备

1. 备份数据库（至少上述五列所在表），并记录当前 `FIELD_ENCRYPTION_KEYS` 的 key_id 清单（不要记录密钥材料到工单/聊天）。
2. 生成新密钥：`python -c 'import secrets; print(secrets.token_hex(32))'`。新 key_id 不得复用旧 id，不得用保留字 `legacy`。
3. 先用当前密钥跑一次 `python -m app.cli rotate-field-encryption --dry-run`，确认 `failed=0`（存在损坏密文时先处置，见排障）。

### 分步替换密钥

1. 把新 key **追加**进密钥环（旧 key 保留），并把 active 指向新 key：
   - Compose/`.env`：`FIELD_ENCRYPTION_KEYS=old=<旧材料>,new=<新材料>`、`FIELD_ENCRYPTION_ACTIVE_KEY_ID=new`。
   - Helm：`secret.fieldEncryptionKeys`（或 `existingSecret` 的同名键）+ `config.fieldEncryptionActiveKeyId=new`。密钥材料只进 Secret，不进 ConfigMap。
2. 滚动重启 backend 与 worker（两者必须拿到同一份密钥环）。此时新写入用新 key，读取仍能解旧 key 与 legacy 密文。
3. 重加密存量：
   ```bash
   docker compose exec -T backend python -m app.cli rotate-field-encryption --dry-run
   docker compose exec -T backend python -m app.cli rotate-field-encryption --batch-size 200
   ```
   命令按主键分批扫描、逐批提交；已是 active key 的行跳过，重复执行无副作用。单行解密失败只计数并**保留原值**，批内成功行照常提交；扫描后值被并发改写时乐观守卫不命中、不覆盖（计入 `conflicted`，再跑一轮即可）。输出只含表名/列名、计数与稳定码，不含密文、明文、密钥材料或 key_id。存在失败行退出码 1。
4. 验证：再跑一次 `--dry-run`，确认 `rotated=0`、`unversioned=0`、`failed=0`；抽查业务链路（TOTP 登录、OIDC/OAuth2 登录、RADIUS 回落、通知渠道投递）正常。命令对已是 active key 的密文做**只验不改**的 AEAD 校验，损坏行计入 `failed`（不算 `current`，dry-run 同样识别），所以该前置条件不会被损坏的 active 密文骗过；出现 `failed` 必须先按排障表处置再重跑。

### 废除旧密钥与 legacy 读取

- **前置条件（必须全部满足）**：最近一次 `--dry-run` 的 `rotated=0` 且 `failed=0`；业务链路抽查通过；旧密钥已离线归档（供历史备份恢复）。
- 满足后从 `FIELD_ENCRYPTION_KEYS` 移除旧 key_id 并滚动重启。此后旧 key 密文按 `FIELD_KEY_UNKNOWN` 拒绝（fail-closed），不会静默放行。
- 存量全部为 `v1:` 新格式后，把 `FIELD_ENCRYPTION_LEGACY_ENABLED=false`（Helm `config.fieldEncryptionLegacyEnabled`）废除 legacy 读取，切断字段加密对 `SECRET_KEY` 的最后依赖。此后 legacy 密文按 `FIELD_LEGACY_DECRYPTION_DISABLED` 拒绝。
- 回滚注意：回滚到 C-4 之前的版本后，旧代码无法解密 `v1:` 密文（旧实现会把密文原样返回），回滚前必须评估；密钥环本身不回滚数据库内容。

### 故障排障

| 稳定码 | 含义 | 处置 |
|--------|------|------|
| `FIELD_CIPHERTEXT_MALFORMED` | 密文格式/长度/编码非法 | 该行可能被误写或截断。先查变更来源与备份，不要手工拼接密文；确认后从备份恢复该列或让用户重新登记（TOTP 重新 setup、认证源重新填 secret、渠道重新填凭据）。 |
| `FIELD_KEY_UNKNOWN` | 密文 key_id 不在密钥环 | 多半是过早移除旧 key。把旧 key 加回密钥环并重启，再跑重加密。 |
| `FIELD_DECRYPTION_FAILED` | AEAD 认证失败（密钥不匹配或密文被改） | 确认密钥环是否配错/被改；排除后按篡改调查，保留现场。 |
| `FIELD_LEGACY_DECRYPTION_DISABLED` | legacy 读取已废除但仍有 legacy 存量 | 临时把开关设回 `true` 并重启，跑重加密后再废除。 |
| `FIELD_ENCRYPTION_KEYRING_INVALID` / `FIELD_ENCRYPTION_KEY_INVALID` / `FIELD_ENCRYPTION_KEY_WEAK` / `FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY` / `FIELD_ENCRYPTION_ACTIVE_KEY_UNKNOWN` | 启动期配置校验失败 | 按消息里的配置项名修正密钥环/active key_id；生产不允许留空或复用 `SECRET_KEY`。 |

- 对外表现：TOTP 校验失败（「TOTP 验证码错误」）、RADIUS 回落 401「用户名或密码错误」且不发包、OIDC/OAuth2 登录失败重定向（服务端记 `OIDC_CLIENT_SECRET_UNDECRYPTABLE`/`OAUTH2_CLIENT_SECRET_UNDECRYPTABLE`）、邮件/短信 MFA `EMAIL_MFA_CHANNEL_UNAVAILABLE`/`SMS_MFA_CHANNEL_UNAVAILABLE`、通知投递 `CHANNEL_CREDENTIAL_UNDECRYPTABLE`（按既有重试/死信处置，`notification_deliveries.last_error` 只留该码）。
- 重加密命令不写审计事件（跨租户运维操作，输出即记录）；执行前后请留运维工单。密钥材料、明文与原始密文不得出现在日志、工单、审计或响应中。

## 图形失败原因历史值

`graphical_session_leases.failure_reason` 和 `session_recordings.failure_reason` 只保存图形码、会话码、JIT 四态或作业白名单中的精确值，或带小写字母的异常类名。其它文本，包括全大写口令、带前缀的伪造码、PEM、URL userinfo、DBAPI 参数和超长文本，改成 `GRAPHICAL_GATEWAY_FAILED`。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它幂等：白名单中的值不满足 `NOT IN`，重复执行不会改它们。已经被写成 `LEGACY_GRAPHICAL_FAILURE` 的行不在白名单里，再次执行仍写成同一个值。截止时间之前的异常类名也会被改成这个固定值；截止时间之后新写入的类名不会被这条语句碰到。

```sql
UPDATE graphical_session_leases
SET failure_reason = 'LEGACY_GRAPHICAL_FAILURE'
WHERE failure_reason <> ''
  AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
  AND failure_reason NOT IN (
    'ACCOUNT_BACKUP_FAILED',
    'ACCOUNT_BACKUP_RESTORE_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
    'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
    'ACCOUNT_GATHER_FAILED',
    'ACCOUNT_INACTIVE',
    'ACCOUNT_NOT_FOUND',
    'ACCOUNT_NOT_ZONE_GATEWAY',
    'ACCOUNT_PROTOCOL_MISSING',
    'ACCOUNT_PUSH_FAILED',
    'ACCOUNT_PUSH_KEY_ONLY',
    'ACCOUNT_PUSH_SSH_ONLY',
    'ACCOUNT_REMOVE_FAILED',
    'ACCOUNT_REMOVE_SSH_ONLY',
    'ACCOUNT_SECRET_REFERENCE_MISSING',
    'ACCOUNT_USERNAME_MISSING',
    'ACCOUNT_VERIFY_FAILED',
    'ACCOUNT_VERIFY_SSH_ONLY',
    'ADHOC_ARGS_NOT_ALLOWED',
    'ADHOC_ARGS_REQUIRED',
    'ADHOC_ARGS_TOO_LONG',
    'ADHOC_MODULE_NOT_ALLOWED',
    'ANSIBLE_ADHOC_FAILED',
    'ANSIBLE_ADHOC_TIMED_OUT',
    'ANSIBLE_PLAYBOOK_FAILED',
    'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
    'ANSIBLE_PLAYBOOK_TIMED_OUT',
    'APPROVAL_CONSTRAINT_MISMATCH',
    'APPROVAL_EXPIRED',
    'APPROVAL_GRANT_REQUIRED',
    'APPROVAL_REQUIRED',
    'ASSET_INACTIVE',
    'ASSET_PERMISSION_DENIED',
    'AUTOMATION_BACKUP_TIMED_OUT',
    'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
    'AUTOMATION_CHECK_TIMED_OUT',
    'AUTOMATION_DELIVERY_EXHAUSTED',
    'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
    'AUTOMATION_GATHER_TIMED_OUT',
    'AUTOMATION_POISON_PRIMARY_KEY',
    'AUTOMATION_PUSH_TIMED_OUT',
    'AUTOMATION_REMOVE_TIMED_OUT',
    'AUTOMATION_ROTATION_TIMED_OUT',
    'AUTOMATION_SCAN_TIMED_OUT',
    'AUTOMATION_VERIFY_TIMED_OUT',
    'BACKUP_KEY_UNAVAILABLE',
    'BACKUP_NOT_FOUND',
    'CONNECTION_TOKEN_ACCOUNT_MISMATCH',
    'CONNECTION_TOKEN_ACTION_MISMATCH',
    'CONNECTION_TOKEN_ASSET_MISMATCH',
    'CONNECTION_TOKEN_COLLISION',
    'CONNECTION_TOKEN_CONNECTOR_MISSING',
    'CONNECTION_TOKEN_EXPIRED',
    'CONNECTION_TOKEN_JIT_GRANT_MISMATCH',
    'CONNECTION_TOKEN_NOT_FOUND',
    'CONNECTION_TOKEN_PROTOCOL_MISMATCH',
    'CONNECTION_TOKEN_STORE_NOT_CONFIGURED',
    'CONNECTION_TOKEN_SUBJECT_MISMATCH',
    'CONNECTION_TOKEN_TENANT_MISMATCH',
    'CONNECTOR_NOT_TRUSTED',
    'CONNECTOR_PROTOCOL_UNSUPPORTED',
    'CONNECTOR_ROTATION_FAILED',
    'CONNECTOR_TARGET_UNRESOLVED',
    'CONNECT_METHOD_ACL_REJECTED',
    'ENDPOINT_ROUTE_UNAVAILABLE',
    'GATEWAY_VERIFY_PROBE_FAILED',
    'GRAPHICAL_CLIENT_DISCONNECTED',
    'GRAPHICAL_GATEWAY_DISABLED',
    'GRAPHICAL_GATEWAY_FAILED',
    'GRAPHICAL_GATEWAY_NOT_READY',
    'GRAPHICAL_GATEWAY_PROTOCOL_ERROR',
    'GRAPHICAL_GATEWAY_REJECTED',
    'GRAPHICAL_GATEWAY_SESSION_REQUIRED',
    'GRAPHICAL_GATEWAY_TIMEOUT',
    'GRAPHICAL_GATEWAY_UNAVAILABLE',
    'GRAPHICAL_LEASE_NOT_FOUND',
    'GRAPHICAL_LEASE_SCOPE_MISMATCH',
    'GRAPHICAL_LEASE_STATE_INVALID',
    'GRAPHICAL_OBJECT_STORAGE_GET_AUTH_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_GET_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_GET_UNREACHABLE',
    'GRAPHICAL_OBJECT_STORAGE_PUT_AUTH_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_PUT_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_PUT_UNREACHABLE',
    'GRAPHICAL_PROTOCOL_ERROR',
    'GRAPHICAL_PROTOCOL_MISMATCH',
    'GRAPHICAL_PROTOCOL_UNSUPPORTED',
    'GRAPHICAL_RDP_INSECURE_SECURITY',
    'GRAPHICAL_RDP_INSECURE_TLS',
    'GRAPHICAL_RECORDING_DATA_INVALID',
    'GRAPHICAL_RECORDING_EXISTS',
    'GRAPHICAL_RECORDING_FINALIZED',
    'GRAPHICAL_RECORDING_ID_INVALID',
    'GRAPHICAL_RECORDING_INTEGRITY_ERROR',
    'GRAPHICAL_RECORDING_IN_PROGRESS',
    'GRAPHICAL_RECORDING_MANIFEST_INVALID',
    'GRAPHICAL_RECORDING_NOT_FOUND',
    'GRAPHICAL_RECORDING_NOT_READY',
    'GRAPHICAL_RECORDING_SCOPE_MISMATCH',
    'GRAPHICAL_RECORDING_STATE_INVALID',
    'GRAPHICAL_RECORDING_STORAGE_URI_MISMATCH',
    'GRAPHICAL_TENANT_INVALID',
    'GRAPHICAL_TICKET_ALREADY_CONSUMED',
    'GRAPHICAL_TICKET_EXPIRED',
    'GRAPHICAL_TICKET_INVALID',
    'GRAPHICAL_TICKET_SCOPE_MISMATCH',
    'GRAPHICAL_TTL_INVALID',
    'HOST_KEY_CHANGED',
    'HOST_KEY_REJECTED',
    'HOST_KEY_UNAPPROVED',
    'JIT_GRANT_ACCOUNT_MISMATCH',
    'JIT_GRANT_ACTION_MISMATCH',
    'JIT_GRANT_ASSET_MISMATCH',
    'JIT_GRANT_CLIENT_NOT_CONFIGURED',
    'JIT_GRANT_EXPIRED',
    'JIT_GRANT_NOT_ACTIVE:active',
    'JIT_GRANT_NOT_ACTIVE:expired',
    'JIT_GRANT_NOT_ACTIVE:revoked',
    'JIT_GRANT_NOT_ACTIVE:used',
    'JIT_GRANT_NOT_FOUND',
    'JIT_GRANT_PROTOCOL_MISMATCH',
    'JIT_GRANT_RESERVATION_CONFLICT',
    'JIT_GRANT_SUBJECT_MISMATCH',
    'JIT_GRANT_USAGE_EXHAUSTED',
    'K8S_COMMAND_DENIED',
    'K8S_CONNECT_FAILED',
    'K8S_CONNECT_TIMEOUT',
    'K8S_CONTAINER_FORBIDDEN',
    'K8S_CREDENTIAL_MISSING',
    'K8S_EXEC_REJECTED',
    'K8S_HTTPS_CA_REQUIRED',
    'K8S_INSECURE_TRANSPORT',
    'K8S_NAMESPACE_FORBIDDEN',
    'K8S_NAMESPACE_MISSING',
    'K8S_NAMESPACE_OVERREACH',
    'K8S_POD_REQUIRED',
    'K8S_TARGET_INCOMPLETE',
    'K8S_TLS_CA_INVALID',
    'K8S_TLS_CA_MISSING',
    'K8S_TLS_HANDSHAKE_FAILED',
    'K8S_TOKEN_REQUEST_FAILED',
    'KMS_AWS_SDK_UNAVAILABLE',
    'KMS_UNWRAP_DENIED',
    'KMS_UNWRAP_RESPONSE_INVALID',
    'KMS_WRAP_FAILED',
    'KMS_WRAP_RESPONSE_INVALID',
    'LOCAL_VAULT_ROTATION_REFUSED',
    'LOGIN_ACL_REJECTED',
    'LOGIN_ACL_REVIEW_REQUIRED',
    'LOGIN_ASSET_ACL_REJECTED',
    'LOGIN_ASSET_ACL_REVIEW_REQUIRED',
    'MFA_REQUIRED',
    'MISSING_ACTION',
    'NO_MATCHING_POLICY',
    'POLICY_CLIENT_NOT_CONFIGURED',
    'POLICY_DENY',
    'POLICY_EVALUATE_FAILED',
    'SECRET_DATA_KEY_INVALID',
    'SECRET_DATA_KEY_MISSING',
    'SECRET_DECRYPT_FAILED',
    'SECRET_NOT_FOUND',
    'SECRET_REVOKED',
    'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
    'SESSION_NOT_CLOSABLE',
    'SESSION_NOT_FOUND',
    'SESSION_OWNER_MISMATCH',
    'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
    'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
    'SSH_ALGORITHM_NEGOTIATION_FAILED',
    'SSH_AUTH_FAILED',
    'SSH_CLOSE_FAILED',
    'SSH_COMMAND_FAILED',
    'SSH_COMMAND_TIMEOUT',
    'SSH_CONNECT_FAILED',
    'SSH_CONNECT_TIMEOUT',
    'SSH_CREDENTIAL_MISSING',
    'SSH_HOST_KEY_REJECTED',
    'SSH_HOST_KEY_SCAN_FAILED',
    'SSH_HOST_KEY_SCAN_TIMEOUT',
    'SSH_INTERACTIVE_IO_FAILED',
    'SSH_INTERACTIVE_OPEN_FAILED',
    'SSH_INTERACTIVE_READ_TIMEOUT',
    'SSH_PRIVATE_KEY_INVALID',
    'SSH_PUBLIC_KEY_DERIVE_FAILED',
    'SSH_PUBLIC_KEY_INVALID',
    'SSH_PUSH_FAILED',
    'SSH_SFTP_DOWNLOAD_FAILED',
    'SSH_SFTP_OPEN_FAILED',
    'SSH_SFTP_TIMEOUT',
    'SSH_SFTP_UPLOAD_FAILED',
    'SSH_TRUSTED_HOST_KEY_MISSING',
    'SSH_VERIFY_PROBE_FAILED',
    'TENANT_MISMATCH',
    'UNKNOWN_RESOURCE',
    'UNKNOWN_SUBJECT',
    'UNSUPPORTED_KMS_WRAPPED_KEY',
    'VAULT_SECRET_ID_INVALID',
    'VAULT_SECRET_RESPONSE_INVALID',
    'VAULT_SECRET_UNAVAILABLE',
    'ZONE_GATEWAY_UNAVAILABLE'
  )
```

```sql
UPDATE session_recordings
SET failure_reason = 'LEGACY_GRAPHICAL_FAILURE'
WHERE failure_reason <> ''
  AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
  AND failure_reason NOT IN (
    'ACCOUNT_BACKUP_FAILED',
    'ACCOUNT_BACKUP_RESTORE_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_FAILED',
    'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
    'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
    'ACCOUNT_GATHER_FAILED',
    'ACCOUNT_INACTIVE',
    'ACCOUNT_NOT_FOUND',
    'ACCOUNT_NOT_ZONE_GATEWAY',
    'ACCOUNT_PROTOCOL_MISSING',
    'ACCOUNT_PUSH_FAILED',
    'ACCOUNT_PUSH_KEY_ONLY',
    'ACCOUNT_PUSH_SSH_ONLY',
    'ACCOUNT_REMOVE_FAILED',
    'ACCOUNT_REMOVE_SSH_ONLY',
    'ACCOUNT_SECRET_REFERENCE_MISSING',
    'ACCOUNT_USERNAME_MISSING',
    'ACCOUNT_VERIFY_FAILED',
    'ACCOUNT_VERIFY_SSH_ONLY',
    'ADHOC_ARGS_NOT_ALLOWED',
    'ADHOC_ARGS_REQUIRED',
    'ADHOC_ARGS_TOO_LONG',
    'ADHOC_MODULE_NOT_ALLOWED',
    'ANSIBLE_ADHOC_FAILED',
    'ANSIBLE_ADHOC_TIMED_OUT',
    'ANSIBLE_PLAYBOOK_FAILED',
    'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
    'ANSIBLE_PLAYBOOK_TIMED_OUT',
    'APPROVAL_CONSTRAINT_MISMATCH',
    'APPROVAL_EXPIRED',
    'APPROVAL_GRANT_REQUIRED',
    'APPROVAL_REQUIRED',
    'ASSET_INACTIVE',
    'ASSET_PERMISSION_DENIED',
    'AUTOMATION_BACKUP_TIMED_OUT',
    'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
    'AUTOMATION_CHECK_TIMED_OUT',
    'AUTOMATION_DELIVERY_EXHAUSTED',
    'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
    'AUTOMATION_GATHER_TIMED_OUT',
    'AUTOMATION_POISON_PRIMARY_KEY',
    'AUTOMATION_PUSH_TIMED_OUT',
    'AUTOMATION_REMOVE_TIMED_OUT',
    'AUTOMATION_ROTATION_TIMED_OUT',
    'AUTOMATION_SCAN_TIMED_OUT',
    'AUTOMATION_VERIFY_TIMED_OUT',
    'BACKUP_KEY_UNAVAILABLE',
    'BACKUP_NOT_FOUND',
    'CONNECTION_TOKEN_ACCOUNT_MISMATCH',
    'CONNECTION_TOKEN_ACTION_MISMATCH',
    'CONNECTION_TOKEN_ASSET_MISMATCH',
    'CONNECTION_TOKEN_COLLISION',
    'CONNECTION_TOKEN_CONNECTOR_MISSING',
    'CONNECTION_TOKEN_EXPIRED',
    'CONNECTION_TOKEN_JIT_GRANT_MISMATCH',
    'CONNECTION_TOKEN_NOT_FOUND',
    'CONNECTION_TOKEN_PROTOCOL_MISMATCH',
    'CONNECTION_TOKEN_STORE_NOT_CONFIGURED',
    'CONNECTION_TOKEN_SUBJECT_MISMATCH',
    'CONNECTION_TOKEN_TENANT_MISMATCH',
    'CONNECTOR_NOT_TRUSTED',
    'CONNECTOR_PROTOCOL_UNSUPPORTED',
    'CONNECTOR_ROTATION_FAILED',
    'CONNECTOR_TARGET_UNRESOLVED',
    'CONNECT_METHOD_ACL_REJECTED',
    'ENDPOINT_ROUTE_UNAVAILABLE',
    'GATEWAY_VERIFY_PROBE_FAILED',
    'GRAPHICAL_CLIENT_DISCONNECTED',
    'GRAPHICAL_GATEWAY_DISABLED',
    'GRAPHICAL_GATEWAY_FAILED',
    'GRAPHICAL_GATEWAY_NOT_READY',
    'GRAPHICAL_GATEWAY_PROTOCOL_ERROR',
    'GRAPHICAL_GATEWAY_REJECTED',
    'GRAPHICAL_GATEWAY_SESSION_REQUIRED',
    'GRAPHICAL_GATEWAY_TIMEOUT',
    'GRAPHICAL_GATEWAY_UNAVAILABLE',
    'GRAPHICAL_LEASE_NOT_FOUND',
    'GRAPHICAL_LEASE_SCOPE_MISMATCH',
    'GRAPHICAL_LEASE_STATE_INVALID',
    'GRAPHICAL_OBJECT_STORAGE_GET_AUTH_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_GET_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_GET_UNREACHABLE',
    'GRAPHICAL_OBJECT_STORAGE_PUT_AUTH_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_PUT_FAILED',
    'GRAPHICAL_OBJECT_STORAGE_PUT_UNREACHABLE',
    'GRAPHICAL_PROTOCOL_ERROR',
    'GRAPHICAL_PROTOCOL_MISMATCH',
    'GRAPHICAL_PROTOCOL_UNSUPPORTED',
    'GRAPHICAL_RDP_INSECURE_SECURITY',
    'GRAPHICAL_RDP_INSECURE_TLS',
    'GRAPHICAL_RECORDING_DATA_INVALID',
    'GRAPHICAL_RECORDING_EXISTS',
    'GRAPHICAL_RECORDING_FINALIZED',
    'GRAPHICAL_RECORDING_ID_INVALID',
    'GRAPHICAL_RECORDING_INTEGRITY_ERROR',
    'GRAPHICAL_RECORDING_IN_PROGRESS',
    'GRAPHICAL_RECORDING_MANIFEST_INVALID',
    'GRAPHICAL_RECORDING_NOT_FOUND',
    'GRAPHICAL_RECORDING_NOT_READY',
    'GRAPHICAL_RECORDING_SCOPE_MISMATCH',
    'GRAPHICAL_RECORDING_STATE_INVALID',
    'GRAPHICAL_RECORDING_STORAGE_URI_MISMATCH',
    'GRAPHICAL_TENANT_INVALID',
    'GRAPHICAL_TICKET_ALREADY_CONSUMED',
    'GRAPHICAL_TICKET_EXPIRED',
    'GRAPHICAL_TICKET_INVALID',
    'GRAPHICAL_TICKET_SCOPE_MISMATCH',
    'GRAPHICAL_TTL_INVALID',
    'HOST_KEY_CHANGED',
    'HOST_KEY_REJECTED',
    'HOST_KEY_UNAPPROVED',
    'JIT_GRANT_ACCOUNT_MISMATCH',
    'JIT_GRANT_ACTION_MISMATCH',
    'JIT_GRANT_ASSET_MISMATCH',
    'JIT_GRANT_CLIENT_NOT_CONFIGURED',
    'JIT_GRANT_EXPIRED',
    'JIT_GRANT_NOT_ACTIVE:active',
    'JIT_GRANT_NOT_ACTIVE:expired',
    'JIT_GRANT_NOT_ACTIVE:revoked',
    'JIT_GRANT_NOT_ACTIVE:used',
    'JIT_GRANT_NOT_FOUND',
    'JIT_GRANT_PROTOCOL_MISMATCH',
    'JIT_GRANT_RESERVATION_CONFLICT',
    'JIT_GRANT_SUBJECT_MISMATCH',
    'JIT_GRANT_USAGE_EXHAUSTED',
    'K8S_COMMAND_DENIED',
    'K8S_CONNECT_FAILED',
    'K8S_CONNECT_TIMEOUT',
    'K8S_CONTAINER_FORBIDDEN',
    'K8S_CREDENTIAL_MISSING',
    'K8S_EXEC_REJECTED',
    'K8S_HTTPS_CA_REQUIRED',
    'K8S_INSECURE_TRANSPORT',
    'K8S_NAMESPACE_FORBIDDEN',
    'K8S_NAMESPACE_MISSING',
    'K8S_NAMESPACE_OVERREACH',
    'K8S_POD_REQUIRED',
    'K8S_TARGET_INCOMPLETE',
    'K8S_TLS_CA_INVALID',
    'K8S_TLS_CA_MISSING',
    'K8S_TLS_HANDSHAKE_FAILED',
    'K8S_TOKEN_REQUEST_FAILED',
    'KMS_AWS_SDK_UNAVAILABLE',
    'KMS_UNWRAP_DENIED',
    'KMS_UNWRAP_RESPONSE_INVALID',
    'KMS_WRAP_FAILED',
    'KMS_WRAP_RESPONSE_INVALID',
    'LOCAL_VAULT_ROTATION_REFUSED',
    'LOGIN_ACL_REJECTED',
    'LOGIN_ACL_REVIEW_REQUIRED',
    'LOGIN_ASSET_ACL_REJECTED',
    'LOGIN_ASSET_ACL_REVIEW_REQUIRED',
    'MFA_REQUIRED',
    'MISSING_ACTION',
    'NO_MATCHING_POLICY',
    'POLICY_CLIENT_NOT_CONFIGURED',
    'POLICY_DENY',
    'POLICY_EVALUATE_FAILED',
    'SECRET_DATA_KEY_INVALID',
    'SECRET_DATA_KEY_MISSING',
    'SECRET_DECRYPT_FAILED',
    'SECRET_NOT_FOUND',
    'SECRET_REVOKED',
    'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_REQUIRED',
    'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
    'SESSION_NOT_CLOSABLE',
    'SESSION_NOT_FOUND',
    'SESSION_OWNER_MISMATCH',
    'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
    'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
    'SSH_ALGORITHM_NEGOTIATION_FAILED',
    'SSH_AUTH_FAILED',
    'SSH_CLOSE_FAILED',
    'SSH_COMMAND_FAILED',
    'SSH_COMMAND_TIMEOUT',
    'SSH_CONNECT_FAILED',
    'SSH_CONNECT_TIMEOUT',
    'SSH_CREDENTIAL_MISSING',
    'SSH_HOST_KEY_REJECTED',
    'SSH_HOST_KEY_SCAN_FAILED',
    'SSH_HOST_KEY_SCAN_TIMEOUT',
    'SSH_INTERACTIVE_IO_FAILED',
    'SSH_INTERACTIVE_OPEN_FAILED',
    'SSH_INTERACTIVE_READ_TIMEOUT',
    'SSH_PRIVATE_KEY_INVALID',
    'SSH_PUBLIC_KEY_DERIVE_FAILED',
    'SSH_PUBLIC_KEY_INVALID',
    'SSH_PUSH_FAILED',
    'SSH_SFTP_DOWNLOAD_FAILED',
    'SSH_SFTP_OPEN_FAILED',
    'SSH_SFTP_TIMEOUT',
    'SSH_SFTP_UPLOAD_FAILED',
    'SSH_TRUSTED_HOST_KEY_MISSING',
    'SSH_VERIFY_PROBE_FAILED',
    'TENANT_MISMATCH',
    'UNKNOWN_RESOURCE',
    'UNKNOWN_SUBJECT',
    'UNSUPPORTED_KMS_WRAPPED_KEY',
    'VAULT_SECRET_ID_INVALID',
    'VAULT_SECRET_RESPONSE_INVALID',
    'VAULT_SECRET_UNAVAILABLE',
    'ZONE_GATEWAY_UNAVAILABLE'
  )
```

## Worker 退出与重启

`python -m app.worker` 默认不提供 HTTP 服务，`/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8）。显式配置 `WORKER_METRICS_PORT`（1..65535）后在 `WORKER_METRICS_HOST`（默认 127.0.0.1）上提供 `GET/HEAD /metrics`，渲染本进程 registry（其它路径 404、其它方法 405，限制请求头大小与读取超时），可在运行期抓取下列计数；现场抓取未验收。`janusgate_automation_claim_renewal_cancellations_total`、`janusgate_automation_abandoned_handler_exits_total`、`janusgate_automation_job_timeouts_total`、`janusgate_automation_dead_letters_total`、`janusgate_automation_dead_letter_stream_length`、`janusgate_automation_missing_run_refusals_total`、`janusgate_automation_scheduler_lock_lost_total`（调度锁续期失败，C-8）和 `janusgate_automation_audit_key_cleanup_failures_total`（审计键清理失败，C-8）只加在这个进程的内存里。默认关闭或 `os._exit(1)` 之后这些计数不会被抓取。API 的 `GET /metrics` 渲染的是 API 进程自己的 registry。`janusgate_automation_audit_key_release_failures_total` 在 API 的审计写入路径里递增，会出现在 API 的 `/metrics`。

续约失败先取消在途作业且不 ack，并不立刻退出。只有 `AUTOMATION_SHUTDOWN_GRACE_SECONDS`（默认 45 秒）到点、handler 仍 pending 时，进程才 `os._exit(1)`。SIGTERM 和作业超时走同一条路径。退出日志是：

```text
abandoned automation handler still running after shutdown grace; exiting process reason=<renewal_failure|sigterm|job_timeout>
```

Compose 的 worker 服务是 `restart: unless-stopped`。`docker stop` 或 `compose down` 之后的退出码 1 不会被 `unless-stopped` 再拉起，这是正常停机，不是故障。Kubernetes Deployment 的 `restartPolicy` 是 `Always`。重启后不会立刻重取同一条消息：`XAUTOCLAIM` 要等最小空闲（默认 360 秒）。未 ack 的消息留在 PEL，所以退出码 1 不会马上打成崩溃循环。

告警看重启次数，不要等 worker 的 `/metrics`。Kubernetes 用 `kube_pod_container_status_restarts_total`。Compose 用 `docker inspect` 的 `RestartCount`。同时匹配上面的退出日志。

同一进程还运行通知投递定时循环（`app/worker/notifications.py`，独立单例锁 `janusgate:notification-delivery:scheduler-lock`）。SIGTERM 时它随消费循环一起取消，未提交的投递保持 pending，重启后按 at-least-once 重投，接收方按 `delivery_id` 去重。开关与调优见安装手册「通知投递循环」。

同一进程还运行三表数据保留清理循环（`app/worker/retention_cleanup.py`，E-2a，每表保留窗口 `0`=禁用，多副本幂等无单例锁，首轮等待一个间隔不在启动时扫表），随消费循环一起优雅停机；`janusgate_retention_cleanup_deleted_total`/`janusgate_retention_cleanup_failures_total`（固定 `table` 标签）只加在本进程内存里。表清单、默认窗口、核对 SQL 与审计链不可自动删原则见「数据保留与容量（E-2a）」。

`terminationGracePeriodSeconds` 和 `stop_grace_period` 都是 60 秒，必须大于 `AUTOMATION_SHUTDOWN_GRACE_SECONDS` 加余量。余量至少包含退出前 1 秒的连接关闭。调高这个环境变量时，两处容器宽限一起调高。作业硬超时默认 300 秒，加上 45 秒宽限是 345 秒，必须严格小于取回最小空闲 360 秒。续约窗口默认 240 秒，加上循环片长 15 秒和宽限 45 秒是 300 秒，也必须严格小于 360 秒。

不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。默认仍是 false。

## 首次启用前的 queued 行

自动化 worker 的消费组用起始 id `$` 创建，不重放建组前已经在流里的消息。生产流里可能有几周前从未执行的改密和 playbook，起始 id 不能改成 `0`。组一旦建好，之后的新消息都会被消费。建组前留在库里、状态仍是 `queued` 的行用下面的语句收口。不随进程启动自动执行，也不是迁移。

`automation_job_runs` 上没有单独的 `expired`、`skipped` 或 `cancelled`。这里把仍为 `queued` 的行改成已经存在的终态 `failed`。这两条 UPDATE 只改状态，不改 `error_code`。清错误码要和上面的白名单清理 SQL 一起跑，否则旧的错误码会留在已经改成 `failed` 的行上。`job_executions` 同样只改状态为 `queued` 的行，时间列是 `queued_at`。`credential_rotations` 的 `scheduled` 是定时 tick 的输入，下面的语句不动那张表。

`:cutoff` 取 worker 首次启用时刻，或 `now() - interval '1 hour'`，避免误伤正在排队的新 run。SELECT 预览和 UPDATE 都带这个时间下限。先看行数，再更新。只匹配 `queued`，重复执行不会改已经收口的行。

```sql
-- 把 :cutoff 换成首次启用时刻，或 now() - interval '1 hour'。
SELECT message_id, tenant_id, job_type, status, created_at
FROM automation_job_runs
WHERE status = 'queued'
  AND created_at < :cutoff;

UPDATE automation_job_runs
SET status = 'failed'
WHERE status = 'queued'
  AND created_at < :cutoff;

SELECT id, message_id, status, queued_at
FROM job_executions
WHERE status = 'queued'
  AND queued_at < :cutoff;

UPDATE job_executions
SET status = 'failed'
WHERE status = 'queued'
  AND queued_at < :cutoff;
```

## 数据保留与容量（E-2a）

基线 Q-07「大表无保留/分区」。worker 进程内新增三表数据保留清理循环（`app/worker/retention_cleanup.py`，沿用 C-8 审计键清理模式：周期运行、单批上限、**首轮等待一个间隔不在启动时扫表**、多副本幂等不加单例锁、单轮异常只记异常类名并计专用指标且不终止循环、随 worker 优雅停机）。**无新迁移**，不改表结构。

### 清理表清单与默认窗口

| 表 | 删除条件 | 默认保留窗口 | 配置项（秒，`0`=禁用该表） |
|----|----------|--------------|----------------------------|
| `connector_enrollment_tokens` | `COALESCE(used_at, expires_at) < cutoff`（已用或已过期超窗；关闭 C-6 遗留「过期/已用 token 定时清理未做」） | 7 天 | `CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS=604800` |
| `graphical_session_leases` | 仅终态 `closed/failed/expired` 且 `COALESCE(closed_at, expires_at) < cutoff`；**绝不删** `issued/connecting/active` | 30 天 | `GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS=2592000` |
| `automation_job_runs` | 仅终态 `completed/failed` 且 `updated_at < cutoff`；**绝不删** `running/queued` 等非终态 | 90 天 | `AUTOMATION_JOB_RUN_RETENTION_SECONDS=7776000` |

共享调度：`RETENTION_CLEANUP_INTERVAL_SECONDS=3600`（间隔，须 >0）、`RETENTION_CLEANUP_BATCH_SIZE=500`（单批上限，须 >=1）。保留秒须 >=0。启动校验失败只报配置项名，不回显敏感值。终态集合按代码状态机固定：图形租约见 `app/graphical/lease.py` 的 `GraphicalLeaseStatus`（close/fail/claim 过期分别落 closed/failed/expired，均写 `closed_at`）；作业记录代码只把 `running/failed/completed` 落库，终态仅 `completed/failed`，`queued` 只是 API 响应/历史遗留值，与 `running` 一样属非终态。

**禁用方式**：把某表保留秒设 `0` 即禁用该表清理（其余表不受影响）；三表全 `0` 时循环空转不删任何行。配置经 Helm `config.retentionCleanup*` / `config.connectorEnrollmentTokenRetentionSeconds` / `config.graphicalSessionLeaseRetentionSeconds` / `config.automationJobRunRetentionSeconds`（ConfigMap）、Compose `environment`（backend/worker 共享锚点，worker 进程消费）、`.env.example` 注入。

### 核对 SQL

只读预览本轮将被清理的行（把 `:cutoff` 换成 `now() - interval '<窗口>'`，先 SELECT 计数再决定是否调窗口）：

```sql
-- enrollment token：已用/已过期超窗。
SELECT count(*) FROM connector_enrollment_tokens
WHERE COALESCE(used_at, expires_at) < now() - interval '7 days';

-- 图形租约：仅终态且关闭/过期超窗。
SELECT count(*) FROM graphical_session_leases
WHERE status IN ('closed','failed','expired')
  AND COALESCE(closed_at, expires_at) < now() - interval '30 days';

-- 作业记录：仅终态且 updated_at 超窗。
SELECT count(*) FROM automation_job_runs
WHERE status IN ('completed','failed')
  AND updated_at < now() - interval '90 days';
```

清理按主键分批（`SELECT … ORDER BY <pk> LIMIT batch` 后 `DELETE … WHERE pk IN (…)`），条件删除天然幂等：重复执行、多副本并发都只删满足条件的行，不会误删未到期/非终态行。

### 指标

worker 进程 registry（`WORKER_METRICS_PORT>0` 时经 `GET /metrics` 抓取，默认关闭，现场抓取未验收）新增固定低基数 `table` 标签（仅上述三表，无租户/业务维度）：

- `janusgate_retention_cleanup_deleted_total{table="…"}`：各表累计精确删除条数。
- `janusgate_retention_cleanup_failures_total{table="…"}`：各表单轮清理失败次数（只计次数，日志只记异常类名，不含原文/租户）。

单表失败不影响其它表与消费主循环。API 进程的 `GET /metrics` 渲染 API 自己的 registry，不含这些 worker 计数。

### 审计链不可自动删除（原则）

**`audit_events` 与 `audit_chain_anchors` 不自动删除，不在任何保留清理循环范围。** 删行会破坏 hash chain 连续性（`previous_event_hash`/序号衔接）与锚定校验，`verify-audit-chain` 会报 `AUDIT_CHAIN_PREVIOUS_HASH_MISMATCH`/`AUDIT_CHAIN_SEQUENCE_GAP`/`AUDIT_CHAIN_TAIL_TRUNCATED`/`AUDIT_CHAIN_ANCHOR_*`。审计保留 = **外部归档/WORM**（合规报表导出路径，见「合规报表生产护栏（C-5）」与 [audit-types](audit-types.md)「审计链加固（C-3）」），不是库内删除。

如确需删除历史审计行（例如合规到期销毁），必须按顺序：

1. 先运行 `python -m app.cli verify-audit-chain --tenant-id <id>` 确认链基线干净并归档结果；
2. 完整备份数据库（含 `audit_events`/`audit_chain_anchors`，见「备份与恢复演练（E-2b）」）；
3. 走变更工单审批，记录删除范围/时间/操作人；
4. 删除后再次 `verify-audit-chain` 评估链状态——删尾/删段必然破坏链校验，需同步归档外部 WORM 副本兜底，不得虚报「链仍完整」。

整库沦陷（事件与锚定一起被无密钥降级重写）无法靠库内校验发现，必须依赖外部 WORM/离线锚定兜底（见「审计链校验与 SIEM outbox 运维（C-3）」）。

### 大表容量、索引与归档指引

- `audit_events` 是 append-only 大表，按租户序号链式增长。容量规划参考第 5 节容量模型；查询走 `(tenant_id, sequence)` 与分类索引。声明式分区本期不做（见下「有理由遗留」），先靠外部归档/WORM 控制在线库体积。
- `session_command_events` 全文检索走 GIN 表达式索引 `ix_session_command_events_search_vector`（PG 专有，迁移门禁校验）。`sessions`/`session_recordings`/`session_command_events`/`account_backups` 等**合规/证据表不默认自动清理**——保留期需合规决策，本期只给容量/归档指引，不纳入保留循环。
- 归档路线：合规报表导出 + 外部 WORM（`COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER=external-http`，生产强制）；离线备份 `pg_dump`/`pg_basebackup`+WAL/PITR（见「备份与恢复演练（E-2b）」）。归档后再评估在线库瘦身，删除前务必先备份与链校验。

### JSON 列当前边界与迁移回填分批约定

- JSON 列（如 `audit_events` 载荷、作业 `payload_json` 等）当前**只在应用写入边界校验形状**，无 DB 级 CHECK/形状约束。存量数据形状未盘点，且 sqlite/PG 方言差异与新迁移成本高，DB 级约束列后续独立迁移项（见下）。
- 历史迁移 `t76n`/`t76w`/`b7v1a2b3c4d5` 的回填**不改写为分批**（已进入测试迁移链，改写已执行迁移风险高）。**约定：后续数据迁移按主键分批、逐批提交、幂等可重跑**（参考 C-4 字段加密存量重加密 CLI 的分批扫描/乐观守卫/失败保留原值做法），并带进度输出；不在单事务里全表 UPDATE。

### 有理由遗留（本期不做，列后续）

(a) `audit_events` 声明式分区——需改主键/唯一约束包含分区键，与链序号/锚定及 sqlite 兼容/迁移链冲突，且引入新迁移，列后续独立迁移项；本期给外部归档/WORM 与容量指引。(b) JSON 列 DB 级 CHECK/形状约束——存量未盘点 + sqlite/PG 方言 + 新迁移成本，维持应用写入边界校验，列后续。(c) 历史迁移回填分批——见上约定。(d) 合规/证据表不默认自动清理。(e) **现场未验收**：真实 PG 大规模删除的锁/膨胀/autovacuum 影响、多副本 worker 并发清理（幂等由条件删除保证，本机单节点验证）、worker 生产仍 `worker.enabled=false`。详见任务书第 3.5 节 E-2a 行与第 4 节。

## 可观测性（E-2c）

结构化日志、OpenTelemetry 追踪与 Loki/Promtail 采集的运维入口（基线 Q-06/§4 第 8 项）。字段表、配置快照、启用步骤、标签/保留/脱敏约定与现场未验收项的权威说明在[可观测性](observability.md)；本节只列运维动作。

- **切换 JSON 日志**：backend/worker 设 `LOG_FORMAT=json`（默认 `text` 行为兼容），重启生效；`LOG_LEVEL` 非法值启动即失败（报错只含配置项名）。JSON 行固定字段 timestamp/level/logger/message/service/environment，活跃 span 时带 trace_id/span_id。uvicorn 访问/启动日志接入根日志（json 时同样 JSON），访问日志查询串（`?token=`/`share_token=`/`ticket=` 凭据）经 filter 剥离；lifespan 前启动横幅与导入期 warning 走 stderr（纯文本）。日志不含请求体/查询串/Authorization/Cookie/令牌/密钥——排障时不要临时加打印敏感内容的日志。
- **启用追踪**：`OTEL_EXPORTER_OTLP_ENDPOINT` 指向 OTLP HTTP collector 基地址（默认空=关闭、不外发）；生产必须 https://。采样调 `OTEL_TRACES_SAMPLER_RATIO`（0..1，默认 1.0），导出超时 `OTEL_TRACES_EXPORT_TIMEOUT_SECONDS`（>0，默认 10）。collector 不可达只丢遥测、不影响业务请求；停机自动 flush。`/health`、`/health/ready`、`/metrics` 不产生 span。span 属性在结束前脱敏（查询串/用户输入/请求响应头），异常事件只留异常类名；OTel 依赖精确 pin 防镜像版本漂移。
- **日志采集**：按 `deploy/monitoring/promtail.yaml` 起 Promtail（只采集 stdout 应用 JSON 行：`{stream="stderr"}` 丢弃 stderr，`{service=""}` 丢弃非 JSON/缺 service 行），`loki.yaml` 起 Loki（样例保留 168h，按合规调整）。标签只有 service/environment/level；trace_id 不做标签，查询用 `{service="janusgate-backend"} | json | trace_id="<id>"` 关联同一请求的日志与 trace。
- **与指标分工**：趋势/告警仍走 Prometheus（API `/metrics`、worker `WORKER_METRICS_PORT>0` 时的 `/metrics`，默认关闭）+ Alertmanager（`phase5-prometheus.yaml`/`phase5-runtime-alerts.yaml`）；Loki 看单事件日志，OTel collector→Tempo/Jaeger 看单请求 trace。
- **现场未验收**：真实 Collector/Loki/Grafana 联调、日志留存/采样调优、前端浏览器追踪、worker 全链路 span（worker 本期只有结构化日志）、新增依赖后镜像构建与现场部署。

## Secret handling

- Do not print `SECRET_KEY`、`DATABASE_URL`、`DATABASE_READ_REPLICA_URL`、Redis 密码、license key 或 signing secret。
- 不把密钥写入 Git、ConfigMap、普通 values 文件或 run log。
- Helm 生产部署优先使用 `secret.existingSecret`。
- smoke 临时 values 文件必须限制为 `0600` 权限，并在脚本退出时清理。

## 依赖与工具链升级（C-1）

后端依赖与 dev 工具由 `backend/uv.lock` 锁定，CI 与本地都按锁文件安装。升级流程：

1. 在 `backend/pyproject.toml` 修改运行依赖区间或 dev 工具 pin（dev 工具为精确 `==`，运行依赖为 `>=` 区间）。
2. `cd backend && uv lock` 刷新锁文件；`uv lock --check` 必须通过。
3. `uv sync --frozen --extra dev` 重建本地 `.venv`，运行 `ruff check .`、`mypy app`、`pytest -q`、`bandit -q -r app`、`pip-audit --skip-editable`、`pip-audit -r requirements-worker.txt` 全量门禁。
4. 同一变更提交 `pyproject.toml` 与 `uv.lock`，二者缺一会让 CI 的 `uv lock --check` 门禁失败。

注意：

- mypy/ruff 等工具升级可能引入新报错（如 SQLAlchemy `Select` 泛型口径变化），须先在本地修到 0 errors 再提交，不要靠放宽 `pyproject.toml` 的 strict 配置或加 `# type: ignore` 掩盖。
- **安全漏洞修复**：`uv lock` 不带 `--upgrade` 是增量解析，保留旧锁陈旧版本，可能让 `pip-audit` 报已知漏洞。用 `uv lock --upgrade-package <pkg>` 定向升级到修复版本（或 `uv lock --upgrade` 全量升级），`uv sync --frozen --extra dev` 后重跑 `pip-audit --skip-editable` 须 exit 0；连带升级的包须回归全量门禁。worker 镜像依赖漏洞同步升 `backend/requirements-worker.txt` 的 pin（msgpack/setuptools/urllib3），`pip-audit -r requirements-worker.txt` 须 exit 0。
- `pglast` 是 dev 依赖，缺失时 `tests/test_cleanup_sql_parse.py` 的 4 条用例无法收集；锁定环境安装后可运行。
- 运行时镜像 `backend/Dockerfile` 仍用 `pip install .`（不读 uv.lock），镜像侧依赖锁定不在 C-1 范围，见任务书第 4 节第 10 条。

## 真实 PG/Redis 门禁与集成测试（C-2）

CI 的 backend-quality job 自 C-2 起带真实 PostgreSQL 16 + Redis 7 service（镜像 digest 与 Compose 钉扎一致），门禁包含：

1. **sqlite 迁移一致性**：`scripts/check-migrations.sh`（临时 aiosqlite，upgrade head → alembic check → downgrade base）。
2. **真库 PG 迁移一致性**：同一脚本设 `JANUSGATE_PG_MIGRATION_URL=postgresql+asyncpg://janusgate:janusgate@localhost:5432/janusgate`，对真实 PG16 执行同样链路，并校验 GIN 表达式索引、`secret_records.tenant_id` 及索引真实建/删。
3. **真实并发/集成用例**：pytest 步骤设 `JANUSGATE_REAL_PG_URL`、`JANUSGATE_REAL_REDIS_URL`（独立 15 号逻辑库）与 `JANUSGATE_REQUIRE_REAL_SERVICES=1`，`tests/test_real_services_integration.py` 必须真实执行。

运维要点：

- **强制开关语义**：`JANUSGATE_REQUIRE_REAL_SERVICES=1` 时真实服务不可用即失败（非 skip）；本地不设该开关且无服务时优雅跳过。Redis 集成连接串必须用非 0 号逻辑库（用例 `FLUSHDB` 隔离），指向 0 号库会失败以免误清生产数据。
- **真库迁移门禁的目标库**会被升级到 head 再回滚到 base，务必指向专用测试库，不要指向生产库。
- **alembic check 与表达式索引**：PG 的 GIN 表达式索引 `ix_session_command_events_search_vector`（`to_tsvector('simple'::regconfig, …)`）autogenerate 无法可靠反射比对，`backend/alembic/env.py` 补了 REGCONFIG 字面量渲染，并**仅排除「模型与库两侧都存在」时的变更比对**；模型侧删除（库有模型无）不排除，仍会被 `alembic check` 检出。其 DB 侧真实存在由迁移门禁用 `pg_indexes` 校验，模型侧存在由门禁断言 `Base.metadata` 仍含该索引。sqlite 门禁不受影响。
- **连接串形式**：`JANUSGATE_PG_MIGRATION_URL` 仅接受 `postgresql+asyncpg://`（校验段用 async 引擎）；传 `postgresql://` 等非法形式会清晰报错失败。
- **截止线整秒对齐（P2-1）**：JWT `iat` 整秒 vs 真实 PG `now()` 微秒曾致建用户/改密后同秒登录被误拒，`app/core/deps.py` 截止线比较已整秒对齐（覆盖存量微秒行，跨秒拒绝语义不变），见任务书第 48 条与 `tests/test_cutoff_second_granularity.py`。
- **本地复现**：用 Docker 起 PG16/Redis7 临时容器（端口避开已占用），导出上述环境变量后 `uv run pytest tests/test_real_services_integration.py`；步骤见 `install.md`「真实 PG/Redis 集成测试（C-2）」。用完 `docker rm -f` 清理容器。
- **边界**：真实远端 CI run 未在本环境联网验证；真实环境仅本机 Docker 验证。多副本 Redis/Sentinel/Cluster 与远端部署现场验收仍属后续。

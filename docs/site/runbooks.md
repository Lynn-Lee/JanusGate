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
2. 如果新旧应用不能共用 schema，按备份恢复或显式 down migration runbook 执行。
3. 不把 `helm rollback` 误认为数据回滚。
4. 回滚后重复 `/health`、登录、JIT grant、connection token 和审计写入 smoke。

## 凭据轮换错误码

`credential_rotations.error_code` 现在只保存异常类名，或整段消息已是稳定错误码（仅大写字母、数字和下划线）时的该错误码。同一次 `credential.rotate` / `account.change_secret` 写入的 `automation_job_runs.error_code` 使用同一个值。本修复之前的历史行可能仍保存着轮换器异常的原文，其中可能含有口令或私钥片段。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它会把该时刻之前、非空且不是稳定错误码的值改成固定值。已经匹配稳定错误码的行会保留。

```sql
UPDATE credential_rotations
SET error_code = 'LEGACY_ROTATION_ERROR'
WHERE error_code IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-09 00:00:00+00'
  AND error_code !~ '^[A-Z][A-Z0-9_]{0,119}$';

UPDATE automation_job_runs
SET error_code = 'LEGACY_ROTATION_ERROR'
WHERE job_type IN ('credential.rotate', 'account.change_secret')
  AND error_code IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-09 00:00:00+00'
  AND error_code !~ '^[A-Z][A-Z0-9_]{0,119}$';
```

## Secret handling

- Do not print `SECRET_KEY`、`DATABASE_URL`、`DATABASE_READ_REPLICA_URL`、Redis 密码、license key 或 signing secret。
- 不把密钥写入 Git、ConfigMap、普通 values 文件或 run log。
- Helm 生产部署优先使用 `secret.existingSecret`。
- smoke 临时 values 文件必须限制为 `0600` 权限，并在脚本退出时清理。

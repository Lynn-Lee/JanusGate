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
    'ACCOUNT_CHECK_FAILED',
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
    'VAULT_SECRET_UNAVAILABLE',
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
    'ACCOUNT_CHECK_FAILED',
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
    'VAULT_SECRET_UNAVAILABLE',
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
    'ACCOUNT_CHECK_FAILED',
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

`notification_deliveries.last_error` 只保存 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED` 或截断到 120 的异常类名。HTTP 状态码、下游正文、URL userinfo 和口令不写入该列。资产连通性探测的 `error` 没有独立数据列，不在这里清理。

下面的语句只是运维清理示例，不是迁移，仓库里没有对应的 Alembic revision。执行前把时间换成本次修复的实际上线时刻，并先备份。它幂等：白名单中的值不满足 `NOT IN`，重复执行不会改它们。已经被写成 `LEGACY_DELIVERY_ERROR` 的行不在白名单里，再次执行仍写成同一个值。

```sql
UPDATE notification_deliveries
SET last_error = 'LEGACY_DELIVERY_ERROR'
WHERE last_error IS NOT NULL
  AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
  AND last_error NOT IN (
    'WEBHOOK_DELIVERY_HTTP_FAILED',
    'WEBHOOK_DELIVERY_TRANSPORT_FAILED'
  )
```

## SIEM 投递错误历史值

`audit_events.siem_delivery_error` 只保存 `SIEM_DELIVERY_FAILED` 或异常类名。hash chain 的计算排除 `siem_delivery_*`，只改这一列不破坏 hash。作业 `error_code` 白名单未改，这里不新增 `error_code` 清洗。`account.check` 仍不在上面「错误码历史值」的 `job_type` 条件里。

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
    'ACCOUNT_CHECK_FAILED',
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
    'ACCOUNT_CHECK_FAILED',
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

`python -m app.worker` 没有 HTTP 服务，也没有 `/metrics`。`janusgate_automation_claim_renewal_cancellations_total`、`janusgate_automation_abandoned_handler_exits_total`、`janusgate_automation_job_timeouts_total`、`janusgate_automation_dead_letters_total`、`janusgate_automation_dead_letter_stream_length` 和 `janusgate_automation_missing_run_refusals_total` 只加在这个进程的内存里。`os._exit(1)` 之后这些计数不会被抓取。API 的 `GET /metrics` 渲染的是 API 进程自己的 registry。`janusgate_automation_audit_key_release_failures_total` 在 API 的审计写入路径里递增，会出现在 API 的 `/metrics`。

续约失败先取消在途作业且不 ack，并不立刻退出。只有 `AUTOMATION_SHUTDOWN_GRACE_SECONDS`（默认 45 秒）到点、handler 仍 pending 时，进程才 `os._exit(1)`。SIGTERM 和作业超时走同一条路径。退出日志是：

```text
abandoned automation handler still running after shutdown grace; exiting process reason=<renewal_failure|sigterm|job_timeout>
```

Compose 的 worker 服务是 `restart: unless-stopped`。`docker stop` 或 `compose down` 之后的退出码 1 不会被 `unless-stopped` 再拉起，这是正常停机，不是故障。Kubernetes Deployment 的 `restartPolicy` 是 `Always`。重启后不会立刻重取同一条消息：`XAUTOCLAIM` 要等最小空闲（默认 360 秒）。未 ack 的消息留在 PEL，所以退出码 1 不会马上打成崩溃循环。

告警看重启次数，不要等 worker 的 `/metrics`。Kubernetes 用 `kube_pod_container_status_restarts_total`。Compose 用 `docker inspect` 的 `RestartCount`。同时匹配上面的退出日志。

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

## Secret handling

- Do not print `SECRET_KEY`、`DATABASE_URL`、`DATABASE_READ_REPLICA_URL`、Redis 密码、license key 或 signing secret。
- 不把密钥写入 Git、ConfigMap、普通 values 文件或 run log。
- Helm 生产部署优先使用 `secret.existingSecret`。
- smoke 临时 values 文件必须限制为 `0600` 权限，并在脚本退出时清理。

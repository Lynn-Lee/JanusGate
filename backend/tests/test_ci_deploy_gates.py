import json
import logging
import os
import re
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_ci_runs_phase3_deploy_smoke_gates() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()

    assert "docker compose config" in workflow
    assert "scripts/phase3-compose-health-smoke.sh" in workflow
    assert "helm template" in workflow


def test_pytest_timeout_and_early_stack_dump(pytestconfig: pytest.Config) -> None:
    config = tomllib.loads((REPO_ROOT / "backend/pyproject.toml").read_text())
    assert "pytest-timeout==2.4.0" in config["project"]["optional-dependencies"]["dev"]
    options = config["tool"]["pytest"]["ini_options"]
    assert options["addopts"] == "-v --tb=short --timeout=120 --timeout-method=thread -o faulthandler_timeout=90"
    assert options.get("timeout", 120) == 120
    assert options.get("faulthandler_timeout", 90) == 90
    assert pytestconfig.pluginmanager.hasplugin("timeout")


def test_ci_backend_quality_installs_from_uv_lockfile() -> None:
    """C-1：backend-quality 用 uv 锁文件安装，锁校验门禁在前，不再用未锁的 pip install。"""
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["backend-quality"]["steps"]
    runs = [step.get("run", "") for step in steps]
    joined = "\n".join(runs)

    # 用 setup-uv 装 uv，并按锁文件安装 dev 依赖。
    assert any(
        str(step.get("uses", "")).startswith("astral-sh/setup-uv@") for step in steps
    )
    assert "uv lock --check" in joined
    assert "uv sync --frozen --extra dev" in joined
    # 旧的未锁安装方式不得再出现。
    assert 'pip install -e ".[dev]"' not in joined
    # 系统依赖（python-ldap 编译需要）保留。
    assert "libldap2-dev" in joined
    assert "libsasl2-dev" in joined
    # 锁校验门禁在 locked 安装之前；质量工具仍在安装之后运行。
    names = [step.get("name", "") for step in steps]
    assert names.index("Check uv.lock is in sync with pyproject") < names.index(
        "Install backend with dev tools from lockfile"
    )
    assert names.index("Install backend with dev tools from lockfile") < names.index(
        "Mypy typecheck"
    )
    # pytest 覆盖率门禁与环境变量保留。
    pytest_step = next(step for step in steps if step.get("name") == "Pytest")
    assert "--cov-fail-under=80" in pytest_step["run"]
    assert "--strict-config" in pytest_step["run"]
    assert pytest_step["env"]["SECRET_KEY"]
    assert "DATABASE_URL" in pytest_step["env"]
    assert pytest_step["env"]["PYTHONFAULTHANDLER"] == "1"
    # bandit 与 pip-audit（backend 环境 + worker requirements）步骤保留，且在 locked 安装之后。
    install_idx = names.index("Install backend with dev tools from lockfile")
    bandit_step = next(step for step in steps if step.get("name") == "Bandit security scan")
    assert "bandit -q -r app" in bandit_step["run"]
    assert install_idx < names.index("Bandit security scan")
    audit_env_step = next(
        step for step in steps if step.get("name") == "pip-audit dependency scan"
    )
    assert "pip-audit --skip-editable" in audit_env_step["run"]
    assert install_idx < names.index("pip-audit dependency scan")
    audit_worker_step = next(
        step for step in steps if step.get("name") == "pip-audit worker image requirements"
    )
    assert "pip-audit -r requirements-worker.txt" in audit_worker_step["run"]
    assert install_idx < names.index("pip-audit worker image requirements")


def test_c2_backend_quality_runs_real_pg_redis_services_and_gates() -> None:
    """C-2：backend-quality 含 PG16/Redis7 service、真库迁移门禁与真实服务强制开关。"""
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    job = workflow["jobs"]["backend-quality"]
    services = job["services"]
    steps = job["steps"]
    names = [step.get("name", "") for step in steps]

    # PG16 / Redis7 service，镜像 digest 与 Compose 钉扎一致。
    postgres = services["postgres"]
    redis = services["redis"]
    assert postgres["image"].startswith("postgres:16-alpine@sha256:")
    assert redis["image"].startswith("redis:7-alpine@sha256:")
    compose_pg_digest = compose["services"]["postgres"]["image"].split("@", 1)[1]
    compose_redis_digest = compose["services"]["redis"]["image"].split("@", 1)[1]
    assert postgres["image"].split("@", 1)[1] == compose_pg_digest
    assert redis["image"].split("@", 1)[1] == compose_redis_digest

    # 凭据/端口/健康检查。
    assert postgres["env"]["POSTGRES_USER"] == "janusgate"
    assert postgres["env"]["POSTGRES_PASSWORD"]
    assert postgres["env"]["POSTGRES_DB"] == "janusgate"
    assert "5432:5432" in postgres["ports"]
    assert "pg_isready" in postgres["options"]
    assert "6379:6379" in redis["ports"]
    assert "redis-cli ping" in redis["options"]

    # 真库 PG 迁移门禁步骤：对 PG service 跑 check-migrations.sh（带 PG 连接串）。
    pg_migration_step = next(
        step for step in steps if step.get("name") == "Alembic migration consistency on PostgreSQL 16"
    )
    assert "scripts/check-migrations.sh" in pg_migration_step["run"]
    assert pg_migration_step["env"]["JANUSGATE_PG_MIGRATION_URL"].startswith("postgresql")
    assert "localhost:5432" in pg_migration_step["env"]["JANUSGATE_PG_MIGRATION_URL"]
    # sqlite 迁移门禁仍保留，且在真库门禁之前。
    assert "Alembic migration consistency" in names
    assert names.index("Alembic migration consistency") < names.index(
        "Alembic migration consistency on PostgreSQL 16"
    )

    # pytest 强制真实服务开关与连接串；服务不可用即失败，不允许 skip 通过。
    pytest_step = next(step for step in steps if step.get("name") == "Pytest")
    assert pytest_step["env"]["JANUSGATE_REQUIRE_REAL_SERVICES"] == "1"
    assert pytest_step["env"]["JANUSGATE_REAL_PG_URL"].startswith("postgresql")
    assert pytest_step["env"]["JANUSGATE_REAL_REDIS_URL"].startswith("redis://")
    # Redis 集成用独立非 0 逻辑库，避免 FLUSHDB 误清。
    assert pytest_step["env"]["JANUSGATE_REAL_REDIS_URL"].rstrip("/").endswith("/15")
    # 真库门禁与 pytest 都在 locked 安装之后。
    install_idx = names.index("Install backend with dev tools from lockfile")
    assert install_idx < names.index("Alembic migration consistency on PostgreSQL 16")
    assert install_idx < names.index("Pytest")

    # C-1 锁安装门禁不被弱化。
    joined = "\n".join(step.get("run", "") for step in steps)
    assert "uv lock --check" in joined
    assert "uv sync --frozen --extra dev" in joined
    assert any(str(step.get("uses", "")).startswith("astral-sh/setup-uv@") for step in steps)


def test_c2_migration_script_supports_real_postgresql_gate() -> None:
    """C-2：check-migrations.sh 支持 PG 连接串并校验 PG 专有对象真实建/删。"""
    script = (REPO_ROOT / "scripts/check-migrations.sh").read_text()

    assert "JANUSGATE_PG_MIGRATION_URL" in script
    assert "postgresql" in script
    assert "upgrade head" in script
    assert "downgrade base" in script
    # PG 专有对象真实校验：GIN 表达式索引与租户列/索引。
    assert "ix_session_command_events_search_vector" in script
    assert "USING gin" in script
    assert "ix_secret_records_tenant_id" in script
    assert "pg_indexes" in script
    # P3-2：仅接受 async 驱动连接串，不再收 postgresql://（校验段用 async 引擎）。
    assert "postgresql+asyncpg://*" in script
    assert "postgresql://*|" not in script
    # P3-1：门禁断言模型 metadata 仍含该 GIN 索引（防模型侧删除静默通过）。
    assert "Base.metadata" in script
    assert "模型侧缺失 GIN 表达式索引定义" in script
    # 未提供 PG 连接串时仍走临时 sqlite。
    assert "sqlite+aiosqlite" in script


def test_c3_audit_chain_config_migration_and_worker_wiring() -> None:
    """C-3：审计链密钥/锚定/outbox 配置、迁移门禁与 worker 接线结构化门禁。"""
    env_example = (REPO_ROOT / ".env.example").read_text()
    values = (REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text()
    secret_tpl = (REPO_ROOT / "deploy/helm/janusgate/templates/secret.yaml").read_text()
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()
    config_py = (REPO_ROOT / "backend/app/core/config.py").read_text()
    script = (REPO_ROOT / "scripts/check-migrations.sh").read_text()
    worker_main = (REPO_ROOT / "backend/app/worker/__main__.py").read_text()

    # 审计链专用 HMAC 密钥：env/Helm secret/Settings 生产 fail-closed 校验。
    assert "AUDIT_CHAIN_HMAC_SECRET" in env_example
    assert "AUDIT_CHAIN_HMAC_SECRET" in secret_tpl
    assert "auditChainHmacSecret" in values
    assert "auditChainHmacSecret" in secret_tpl
    assert "AUDIT_CHAIN_HMAC_SECRET" in config_py
    assert "不得与 SECRET_KEY 相同" in config_py
    assert "DEVELOPMENT_AUDIT_CHAIN_HMAC_SECRET" in config_py
    # 锚定间隔与 outbox 开关进 configmap/values/env。
    assert "AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS" in configmap
    assert "auditChainAnchorEveryNEvents" in values
    assert "AUDIT_SIEM_DELIVERY_ENABLED" in configmap
    assert "auditSiemDeliveryEnabled" in values
    assert "AUDIT_SIEM_DELIVERY_ENABLED" in env_example
    assert "AUDIT_SIEM_DELIVERY_LOCK_TTL_MS" in config_py

    # 迁移：c3 revision 接在 b7v1 后；迁移门禁校验新对象真实建/删。
    versions = list((REPO_ROOT / "backend/alembic/versions").glob("*c3v1a2b3c4d5*.py"))
    assert len(versions) == 1
    migration = versions[0].read_text()
    assert 'down_revision: str | None = "b7v1a2b3c4d5"' in migration
    assert "hash_algorithm" in migration
    assert "audit_chain_anchors" in migration
    assert "uq_audit_chain_anchors_tenant_sequence" in migration
    assert "hash_algorithm" in script
    assert "audit_chain_anchors" in script
    assert "AUDIT_CHAIN_HMAC_SECRET" in script

    # worker 接线：独立 outbox 循环、开关 gating、停机优雅取消。
    assert "AuditSiemDeliveryLoop" in worker_main
    assert "settings.AUDIT_SIEM_DELIVERY_ENABLED" in worker_main
    assert "audit_siem_stop.set()" in worker_main
    assert "audit_siem_task.cancel()" in worker_main
    loop_source = (REPO_ROOT / "backend/app/worker/audit_siem.py").read_text()
    assert "janusgate:audit-siem-delivery:scheduler-lock" in loop_source
    assert "try_scheduler_lock" in loop_source
    # 写服务不得在写事务内调用外部投递（outbox 解耦）。
    service_source = (REPO_ROOT / "backend/app/api/audits/service.py").read_text()
    assert "await self._siem_client.deliver" not in service_source


def test_phase3_compose_health_smoke_script_runs_backend_healthcheck() -> None:
    script = (REPO_ROOT / "scripts/phase3-compose-health-smoke.sh").read_text()

    assert "docker compose" in script
    assert "up --build -d backend" in script
    assert "http://localhost:8000/health" in script
    assert "curl -fsS" in script
    assert "down -v --remove-orphans" in script


def test_ci_runs_phase5_ha_config_smoke_gate() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()

    assert "scripts/phase5-ha-config-smoke.sh" in workflow


def test_ci_runs_phase5_k8s_multi_replica_smoke_gate() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()

    assert "scripts/phase5-k8s-multi-replica-smoke.sh" in workflow


def test_ci_runs_phase5_capacity_model_smoke_gate() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()

    assert "scripts/phase5-capacity-model-smoke.sh" in workflow


def test_phase5_ha_config_smoke_covers_redis_hpa_and_read_replica() -> None:
    script = (REPO_ROOT / "scripts/phase5-ha-config-smoke.sh").read_text()
    values_ha = (REPO_ROOT / "deploy/helm/janusgate/values-ha.yaml").read_text()
    deployment = (
        REPO_ROOT / "deploy/helm/janusgate/templates/deployment.yaml"
    ).read_text()

    assert "autoscaling.enabled=true" in script
    assert "config.sessionConnectionTokenStore=redis" in script
    assert "DATABASE_READ_REPLICA_URL" in script
    assert "autoscaling requires config.sessionConnectionTokenStore=redis" in script
    assert "replicaCount > 1 requires config.sessionConnectionTokenStore=redis" in script
    assert "values-ha.yaml" in script
    assert "docker compose config" in script
    profile = yaml.safe_load(values_ha)
    assert profile["replicaCount"] == 2 and profile["autoscaling"]["enabled"]
    assert profile["connectionGateway"]["enabled"] and profile["connectionGateway"]["replicaCount"] == 2
    assert profile["config"]["sessionAttachLockStore"] == "redis"
    assert profile["config"]["sessionObservationBroker"] == "redis"
    assert "sessionConnectionTokenStore: redis" in values_ha
    assert "replicaCount > 1 requires config.sessionConnectionTokenStore=redis" in deployment


def test_phase5_k8s_multi_replica_smoke_verifies_live_cluster_rollout() -> None:
    script = (REPO_ROOT / "scripts/phase5-k8s-multi-replica-smoke.sh").read_text()

    assert "command -v kubectl" in script
    assert "kubectl auth can-i create namespace" in script
    assert "kubectl config current-context" in script
    assert "FIELD BLOCKER" in script
    assert "values-ha.yaml" in script
    assert "JANUSGATE_SMOKE_KILL_POD" in script
    assert "kubectl delete pod" in script
    assert "kubectl rollout status deployment/" in script
    assert "kubectl wait --for=condition=ready pod" in script
    assert "jsonpath='{.items[*].metadata.name}'" in script
    assert "wc -w" in script
    assert "kubectl port-forward svc/" in script
    assert "http://127.0.0.1:${local_port}/health" in script
    assert "helm uninstall" in script


def test_phase5_capacity_model_smoke_defines_slo_and_load_inputs() -> None:
    script = (REPO_ROOT / "scripts/phase5-capacity-model-smoke.sh").read_text()
    baseline = (REPO_ROOT / "docs/performance/phase5-capacity-model.md").read_text()

    assert "JANUSGATE_LOAD_TEST_RPS" in script
    assert "JANUSGATE_LOAD_TEST_P95_MS" in script
    assert "JANUSGATE_CAPACITY_MODEL_MAX_CORE_RPS" in script
    assert "JANUSGATE_SLO_P95_MS" in script
    assert "capacity_headroom_percent" in script
    assert "Phase 5 #t55" in baseline
    assert "SLO" in baseline
    assert "p95" in baseline
    assert "capacity_headroom_percent" in baseline


def test_phase5_runtime_monitoring_smoke_covers_runtime_security_and_metrics() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    script = (REPO_ROOT / "scripts/phase5-runtime-monitoring-smoke.sh").read_text()
    deploy_readme = (REPO_ROOT / "deploy/README.md").read_text()
    alert_rules = yaml.safe_load(
        (REPO_ROOT / "deploy/monitoring/phase5-runtime-alerts.yaml").read_text()
    )
    runtime_alert_evidence = (
        REPO_ROOT / "docs/site/fixtures/runtime-alert-evidence.json"
    ).read_text()

    assert "scripts/phase5-runtime-monitoring-smoke.sh" in workflow
    assert "read_only: true" in script
    assert "no-new-privileges:true" in script
    assert "runAsNonRoot: true" in script
    assert "readOnlyRootFilesystem: true" in script
    assert "allowPrivilegeEscalation: false" in script
    assert "drop:\n      - ALL" in script
    assert "GET /metrics" in script
    assert "janusgate_http_requests_total" in script
    assert "phase5-runtime-alerts.yaml" in script
    assert "phase5-alertmanager.yaml" in script
    assert "phase5-prometheus.yaml" in script
    assert "JanusGateRuntimeHigh5xxRate" in script
    assert "JanusGateRuntimeHighP95Latency" in script
    assert "runtime-alert-evidence.json" in script
    assert "studio_redacted_controlled_fire" in script
    assert "promtool check rules" in deploy_readme
    assert "Alertmanager" in deploy_readme
    assert "phase5-alertmanager.yaml" in deploy_readme
    assert "janusgate.docs.runtime-alert-evidence.v1" in runtime_alert_evidence
    assert "alertmanager_route_drill" in runtime_alert_evidence
    assert "studio_redacted_controlled_fire" in runtime_alert_evidence
    assert "receiver token" in runtime_alert_evidence
    alertmanager = (
        REPO_ROOT / "deploy/monitoring/phase5-alertmanager.yaml"
    ).read_text()
    prometheus = (REPO_ROOT / "deploy/monitoring/phase5-prometheus.yaml").read_text()
    assert "janusgate-incident" in alertmanager
    assert "phase5-runtime-alerts.yaml" in prometheus
    assert "alertmanagers:" in prometheus

    alert_names = {
        rule["alert"]
        for group in alert_rules["groups"]
        for rule in group["rules"]
        if "alert" in rule
    }
    assert {
        "JanusGateRuntimeHigh5xxRate",
        "JanusGateRuntimeHighP95Latency",
        "JanusGateRuntimeMetricsEndpointMissing",
    } <= alert_names


def test_phase5_release_readiness_smoke_covers_versioning_migrations_and_rollback() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    script = (REPO_ROOT / "scripts/phase5-release-readiness-smoke.sh").read_text()
    deploy_readme = (REPO_ROOT / "deploy/README.md").read_text()
    drill = (REPO_ROOT / "scripts/phase5-release-upgrade-rollback-drill.sh").read_text()
    evidence = (
        REPO_ROOT / "docs/site/fixtures/release-drill-evidence.json"
    ).read_text()

    assert "scripts/phase5-release-readiness-smoke.sh" in workflow
    assert "scripts/phase5-release-upgrade-rollback-drill.sh" in workflow
    assert "JANUSGATE_RUN_RELEASE_DRILL" in workflow
    assert "backend/pyproject.toml" in script
    assert "backend/app/main.py" in script
    assert "deploy/helm/janusgate/Chart.yaml" in script
    assert "deploy/helm/janusgate/values.yaml" in script
    assert "release tag" in script
    assert "helm rollback" in script
    assert "alembic" in script
    assert "phase5-release-upgrade-rollback-drill.sh" in script
    assert "release-drill-evidence.json" in script
    assert "破坏性迁移演练" in script
    assert "版本发布与回滚 runbook" in deploy_readme
    assert "迁移前备份" in deploy_readme
    assert "破坏性迁移演练" in deploy_readme
    assert "FIELD BLOCKER" in deploy_readme
    assert "FIELD BLOCKER" in drill
    assert "JANUSGATE_RELEASE_DRILL_LIVE" in drill
    assert "helm upgrade" in drill
    assert "helm rollback" in drill
    assert "janusgate.docs.release-drill-evidence.v1" in evidence
    assert "studio_redacted_drill" in evidence
    assert "field_blocker" in evidence


def test_compose_internal_dependencies_do_not_bind_fixed_host_ports() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())

    assert "ports" not in compose["services"]["postgres"]
    assert "ports" not in compose["services"]["redis"]


def test_helm_chart_supports_hpa_without_static_replicas_when_enabled() -> None:
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    hpa_template = (REPO_ROOT / "deploy/helm/janusgate/templates/hpa.yaml").read_text()
    deployment_template = (
        REPO_ROOT / "deploy/helm/janusgate/templates/deployment.yaml"
    ).read_text()

    assert values["autoscaling"] == {
        "enabled": False,
        "minReplicas": 2,
        "maxReplicas": 5,
        "targetCPUUtilizationPercentage": 70,
        "targetMemoryUtilizationPercentage": 80,
    }
    assert values["config"]["sessionConnectionTokenStore"] == "memory"
    assert "kind: HorizontalPodAutoscaler" in hpa_template
    assert "scaleTargetRef:" in hpa_template
    assert "autoscaling requires config.sessionConnectionTokenStore=redis" in hpa_template
    assert "{{- if not .Values.autoscaling.enabled }}" in deployment_template


def test_helm_chart_exposes_redis_ha_configuration() -> None:
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    configmap_template = (
        REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml"
    ).read_text()

    assert values["config"]["redisMode"] == "single"
    assert values["config"]["redisSentinelUrls"] == ""
    assert values["config"]["redisSentinelMasterName"] == "mymaster"
    assert values["config"]["redisClusterUrls"] == ""
    assert values["config"]["redisSocketTimeoutSeconds"] == "5"
    assert "REDIS_MODE:" in configmap_template
    assert "REDIS_SENTINEL_URLS:" in configmap_template
    assert "REDIS_SENTINEL_MASTER_NAME:" in configmap_template
    assert "REDIS_CLUSTER_URLS:" in configmap_template
    assert "REDIS_SOCKET_TIMEOUT_SECONDS:" in configmap_template


def test_helm_chart_exposes_database_read_replica_secret() -> None:
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    secret_template = (REPO_ROOT / "deploy/helm/janusgate/templates/secret.yaml").read_text()

    assert values["secret"]["databaseReadReplicaUrl"] == ""
    assert "DATABASE_READ_REPLICA_URL:" in secret_template


def test_runtime_image_bundles_alembic_for_deploy_migrations() -> None:
    dockerfile = (REPO_ROOT / "backend/Dockerfile").read_text()
    dockerignore = (REPO_ROOT / "backend/.dockerignore").read_text()

    assert "COPY --chown=appuser:appuser alembic.ini ./" in dockerfile
    assert "COPY --chown=appuser:appuser alembic ./alembic" in dockerfile
    assert "alembic" not in dockerignore


def test_compose_runs_migrate_before_backend_and_worker() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    ci_overlay = yaml.safe_load((REPO_ROOT / "docker-compose.ci.yml").read_text())

    migrate = compose["services"]["migrate"]
    assert migrate["command"] == ["alembic", "upgrade", "head"]
    assert migrate["restart"] == "no"
    assert migrate["build"]["target"] == "runtime"
    assert migrate["image"] == compose["services"]["backend"]["image"]
    assert migrate["depends_on"]["postgres"] == {"condition": "service_healthy"}
    for name in ("backend", "worker"):
        depends_on = compose["services"][name]["depends_on"]
        assert depends_on["migrate"] == {"condition": "service_completed_successfully"}
    assert "migrate" in ci_overlay["services"]
    assert "BASE_REGISTRY" in ci_overlay["services"]["migrate"]["build"]["args"]


def test_helm_migration_job_runs_as_pre_install_pre_upgrade_hook() -> None:
    templates = REPO_ROOT / "deploy/helm/janusgate/templates"
    job = (templates / "migration-job.yaml").read_text()
    configmap = (templates / "configmap.yaml").read_text()
    secret = (templates / "secret.yaml").read_text()

    assert "kind: Job" in job
    assert '"helm.sh/hook": pre-install,pre-upgrade' in job
    assert '"helm.sh/hook-delete-policy": before-hook-creation' in job
    assert 'command: ["alembic", "upgrade", "head"]' in job
    assert "configMapRef:" in job
    assert "secretRef:" in job
    # ConfigMap/Secret must render before the Job on a fresh install.
    for template in (configmap, secret):
        assert '"helm.sh/hook": pre-install,pre-upgrade' in template
        assert '"helm.sh/hook-weight": "-5"' in template
    assert '"helm.sh/hook-weight": "0"' in job


def test_readiness_probe_checks_dependencies_and_liveness_stays_lightweight() -> None:
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    main_source = (REPO_ROOT / "backend/app/main.py").read_text()

    assert values["readinessProbe"]["httpGet"]["path"] == "/health/ready"
    assert values["livenessProbe"]["httpGet"]["path"] == "/health"
    assert "/health/ready" in " ".join(compose["services"]["backend"]["healthcheck"]["test"])
    assert 'app.get("/health/ready")(health_ready)' in main_source
    assert "SELECT 1" in main_source


def test_frontend_dockerfile_is_multistage_npm_ci_build_to_nginx() -> None:
    dockerfile = (REPO_ROOT / "frontend/Dockerfile").read_text()
    dockerignore = (REPO_ROOT / "frontend/.dockerignore").read_text()

    assert "AS build" in dockerfile
    assert "node:24-alpine" in dockerfile
    assert "npm ci" in dockerfile
    assert "npm run build" in dockerfile
    assert "nginx:1.28-alpine" in dockerfile
    assert "COPY --from=build /app/dist /usr/share/nginx/html" in dockerfile
    assert "USER nginx" in dockerfile
    assert "envsubst '${BACKEND_HOST} ${BACKEND_PORT}'" in dockerfile
    assert "node_modules" in dockerignore
    assert "dist" in dockerignore
    assert "tsconfig.tsbuildinfo" in dockerignore


def test_frontend_nginx_has_spa_fallback_api_proxy_websocket_and_cache_policy() -> None:
    nginx_conf = (REPO_ROOT / "frontend/nginx.conf.template").read_text()
    security_headers = (REPO_ROOT / "frontend/security-headers.conf").read_text()

    assert "try_files $uri /index.html" in nginx_conf
    assert "location /api/" in nginx_conf
    # SettingsPage calls /health same-origin; it must reach the backend, not
    # the SPA fallback (review P1-1).
    assert "location ~ ^/health(/ready)?$" in nginx_conf
    health_block = nginx_conf.split("location ~ ^/health(/ready)?$", 1)[1].split(
        "location /api/", 1
    )[0]
    assert "proxy_pass http://${BACKEND_HOST}:${BACKEND_PORT}" in health_block
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for" in health_block
    assert "proxy_pass http://${BACKEND_HOST}:${BACKEND_PORT}" in nginx_conf
    assert "proxy_set_header Host $host" in nginx_conf
    assert "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for" in nginx_conf
    assert "proxy_set_header X-Forwarded-Proto $scheme" in nginx_conf
    assert "proxy_set_header Upgrade $http_upgrade" in nginx_conf
    assert "proxy_set_header Connection $connection_upgrade" in nginx_conf
    assert "proxy_read_timeout 3600s" in nginx_conf
    assert "gzip on" in nginx_conf
    assert "max-age=31536000, immutable" in nginx_conf
    assert 'add_header Cache-Control "no-cache" always' in nginx_conf
    assert "pid /tmp/nginx.pid" in nginx_conf
    assert "include /etc/nginx/security-headers.conf" in nginx_conf
    assert "X-Content-Type-Options nosniff" in security_headers
    assert "Referrer-Policy strict-origin-when-cross-origin" in security_headers
    assert "X-Frame-Options DENY" in security_headers
    assert "Content-Security-Policy" in security_headers
    assert "style-src 'self' 'unsafe-inline'" in security_headers


def test_compose_frontend_waits_for_healthy_backend_and_port_is_overridable() -> None:
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    ci_overlay = yaml.safe_load((REPO_ROOT / "docker-compose.ci.yml").read_text())

    frontend = compose["services"]["frontend"]
    assert frontend["build"]["context"] == "./frontend"
    assert frontend["depends_on"]["backend"] == {"condition": "service_healthy"}
    assert frontend["ports"] == [
        "${JANUSGATE_BIND_ADDRESS:-127.0.0.1}:${FRONTEND_PORT:-8080}:8080"
    ]
    assert frontend["environment"]["BACKEND_HOST"] == "backend"
    assert frontend["environment"]["BACKEND_PORT"] == "8000"
    assert frontend["read_only"] is True
    assert frontend["tmpfs"] == ["/tmp"]
    assert "no-new-privileges:true" in frontend["security_opt"]
    assert "BASE_REGISTRY" in ci_overlay["services"]["frontend"]["build"]["args"]


def test_helm_frontend_deployment_service_and_ingress_routing() -> None:
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    templates = REPO_ROOT / "deploy/helm/janusgate/templates"
    deployment = (templates / "frontend-deployment.yaml").read_text()
    service = (templates / "frontend-service.yaml").read_text()
    helpers = (templates / "_helpers.tpl").read_text()
    ingress = (templates / "ingress.yaml").read_text()

    frontend = values["frontend"]
    assert frontend["enabled"] is True
    assert frontend["image"]["repository"] == "ghcr.io/lynn-lee/janusgate-frontend"
    assert frontend["container"]["port"] == 8080
    assert frontend["service"]["port"] == 80
    assert frontend["podSecurityContext"]["runAsNonRoot"] is True
    assert frontend["securityContext"]["readOnlyRootFilesystem"] is True
    assert frontend["securityContext"]["allowPrivilegeEscalation"] is False

    assert '{{- if .Values.frontend.enabled }}' in deployment
    assert '{{- if .Values.frontend.enabled }}' in service
    assert "janusgate.frontend.fullname" in deployment
    assert "janusgate.frontend.fullname" in service
    assert "janusgate.frontend.selectorLabels" in deployment
    assert "janusgate.frontend.selectorLabels" in service
    assert "janusgate.frontend.selectorLabels" in helpers
    assert "BACKEND_HOST" in deployment
    assert "BACKEND_PORT" in deployment
    assert "janusgate.frontend.backendHost" in helpers
    assert "janusgate.frontend.backendPort" in helpers
    assert "mountPath: /tmp" in deployment

    # Frontend pods must not match the backend Service selector.
    assert 'printf "%s-frontend" (include "janusgate.name" .)' in helpers

    assert 'default "backend" .service' in ingress
    assert "janusgate.frontend.fullname" in ingress
    assert "ingress path targets frontend but frontend.enabled=false" in ingress
    paths = values["ingress"]["hosts"][0]["paths"]
    assert {"path": "/api", "pathType": "Prefix", "service": "backend"} in paths
    assert {"path": "/", "pathType": "Prefix", "service": "frontend"} in paths


def test_c4_field_encryption_keyring_config_and_rotation_wiring() -> None:
    """C-4：字段加密密钥环配置、密钥只进 Secret、fail-closed 与重加密 CLI 接线。"""
    env_example = (REPO_ROOT / ".env.example").read_text()
    values = (REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text()
    secret_tpl = (REPO_ROOT / "deploy/helm/janusgate/templates/secret.yaml").read_text()
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()
    config_py = (REPO_ROOT / "backend/app/core/config.py").read_text()
    security_py = (REPO_ROOT / "backend/app/core/security.py").read_text()
    crypto_py = (REPO_ROOT / "backend/app/core/field_encryption.py").read_text()
    cli_main = (REPO_ROOT / "backend/app/cli/__main__.py").read_text()
    rotation_py = (REPO_ROOT / "backend/app/cli/field_rotation.py").read_text()

    # 密钥环配置进 env / Settings / Helm；密钥材料只进 Secret，不进 ConfigMap。
    for name in (
        "FIELD_ENCRYPTION_KEYS",
        "FIELD_ENCRYPTION_ACTIVE_KEY_ID",
        "FIELD_ENCRYPTION_LEGACY_ENABLED",
    ):
        assert name in env_example
        assert name in config_py
    assert "FIELD_ENCRYPTION_KEYS" in secret_tpl
    assert "fieldEncryptionKeys" in values
    assert "fieldEncryptionKeys" in secret_tpl
    assert "FIELD_ENCRYPTION_ACTIVE_KEY_ID" in configmap
    assert "fieldEncryptionActiveKeyId" in values
    assert "FIELD_ENCRYPTION_LEGACY_ENABLED" in configmap
    assert "fieldEncryptionLegacyEnabled" in values
    # 泄露风险自检：密钥材料不得出现在 ConfigMap。
    assert "FIELD_ENCRYPTION_KEYS" not in configmap
    assert "FIELD_ENCRYPTION_LEGACY_KEY" not in configmap
    assert "fieldEncryptionKeys" not in configmap

    # 生产 fail-fast 校验与开发确定性常量；不复用 SECRET_KEY 派生。
    assert "resolve_field_keyring" in config_py
    assert "DEVELOPMENT_FIELD_ENCRYPTION_KEY" in crypto_py
    assert "FIELD_ENCRYPTION_KEY_REUSES_SECRET_KEY" in crypto_py
    assert "FIELD_ENCRYPTION_KEY_WEAK" in crypto_py
    assert "_get_aes_key" not in security_py
    assert "sha256(settings.SECRET_KEY" not in security_py

    # 版本化密文 + AEAD + fail-closed（解密失败不返回输入值）。
    assert 'FIELD_CIPHERTEXT_VERSION = "v1"' in crypto_py
    assert "AESGCM" in crypto_py
    assert "class FieldDecryptionError" in crypto_py
    assert "FIELD_LEGACY_DECRYPTION_DISABLED" in crypto_py
    decrypt_body = crypto_py.split("def decrypt_field(", 1)[1].split("\ndef ", 1)[0]
    # 空值原样返回是既有语义；失败路径必须抛异常，不得吞异常后返回输入密文。
    assert "raise FieldDecryptionError" in decrypt_body
    assert "except" not in decrypt_body

    # 重加密 CLI：子命令、dry-run、分批与五列全覆盖。
    assert "rotate-field-encryption" in cli_main
    assert "--dry-run" in cli_main
    assert "--batch-size" in cli_main
    for model, column in (
        ("User", "totp_secret"),
        ("OidcProvider", "client_secret_encrypted"),
        ("OAuth2Provider", "client_secret_encrypted"),
        ("RadiusProvider", "secret_encrypted"),
        ("WebhookEndpoint", "credential_encrypted"),
    ):
        assert f'_encrypted_column({model}, "{column}")' in rotation_py
    assert "dry_run" in rotation_py

    # Wave 3 作业输出迁移接在 E-6b 之后，仍需唯一 head。
    # 不依赖 down_revision 的具体注解写法，也不硬编码版本条数。
    revisions: set[str] = set()
    children: set[str] = set()
    for path in (REPO_ROOT / "backend/alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions, "未解析到任何 alembic revision"
    assert revisions - children == {"w5a1a2b3c4d5"}


def test_c5_compliance_guardrails_helm_exposure_and_outbox_transaction_boundary() -> None:
    """C-5：生产合规护栏、Helm 敏感/非敏感分流与 outbox 事务外投递结构化门禁。"""
    env_example = (REPO_ROOT / ".env.example").read_text()
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    values_text = (REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text()
    secret_tpl = (REPO_ROOT / "deploy/helm/janusgate/templates/secret.yaml").read_text()
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()
    config_py = (REPO_ROOT / "backend/app/core/config.py").read_text()

    # 非敏感合规配置进 ConfigMap/values/env；chart 默认采用生产安全形态。
    non_sensitive = (
        "COMPLIANCE_REPORT_SIGNER_PROVIDER",
        "COMPLIANCE_REPORT_EXTERNAL_SIGNING_KEY_ID",
        "COMPLIANCE_REPORT_AWS_KMS_KEY_ID",
        "COMPLIANCE_REPORT_AWS_KMS_REGION",
        "COMPLIANCE_REPORT_AWS_KMS_ENDPOINT_URL",
        "COMPLIANCE_REPORT_AWS_KMS_MAC_ALGORITHM",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_URL",
        "COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS",
    )
    for name in non_sensitive:
        assert name in configmap
        assert name in env_example
        assert name in config_py
    config_values = values["config"]
    assert config_values["complianceReportSignerProvider"] == "aws-kms"
    assert config_values["complianceReportWormArchiveProvider"] == "external-http"
    for camel in (
        "complianceReportSignerProvider",
        "complianceReportExternalSigningKeyId",
        "complianceReportAwsKmsKeyId",
        "complianceReportAwsKmsRegion",
        "complianceReportAwsKmsEndpointUrl",
        "complianceReportAwsKmsMacAlgorithm",
        "complianceReportWormArchiveProvider",
        "complianceReportWormArchiveUrl",
        "complianceReportWormArchiveTimeoutSeconds",
    ):
        assert camel in config_values
        assert camel in configmap

    # 敏感值只进 Secret（secret.* 或 existingSecret），绝不进 ConfigMap。
    for name, camel in (
        ("COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN", "complianceReportWormArchiveToken"),
        ("COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET", "complianceReportExternalHmacSecret"),
    ):
        assert name in secret_tpl
        assert camel in secret_tpl
        assert camel in values["secret"]
        assert name in env_example
        assert name not in configmap
        assert camel not in configmap
    assert "existingSecret" in values_text

    # 生产 fail-fast 护栏：拒绝开发边界 provider，external-http 启动即校验必填。
    assert "must be aws-kms in production" in config_py
    assert "must be external-http" in config_py
    assert "COMPLIANCE_REPORT_WORM_ARCHIVE_URL must be HTTPS" in config_py
    assert "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN must be set" in config_py
    assert "COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS must be positive" in config_py
    assert "hide_input_in_errors=True" in config_py

    # outbox worker：deliver 不得位于任何 session 上下文内（事务外投递），
    # claim 用 SKIP LOCKED，claim 与更新各自独立短事务。
    worker_src = (
        REPO_ROOT / "backend/app/services/audit_siem_delivery_worker.py"
    ).read_text()
    assert worker_src.count("async with self._session_factory()") >= 2
    assert "with_for_update(skip_locked=True)" in worker_src
    session_stack: list[int] = []
    deliver_inside_session = False
    for line in worker_src.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(stripped)
        while session_stack and indent <= session_stack[-1]:
            session_stack.pop()
        if "async with self._session_factory()" in stripped:
            session_stack.append(indent)
        if "self._siem_client.deliver" in stripped and session_stack:
            deliver_inside_session = True
    assert not deliver_inside_session, "外部投递不得在数据库事务/行锁持有期间发生"

    # Wave 3 作业输出迁移接在 E-6b 之后。
    revisions: set[str] = set()
    children: set[str] = set()
    for path in (REPO_ROOT / "backend/alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions, "未解析到任何 alembic revision"
    assert revisions - children == {"w5a1a2b3c4d5"}


def test_c6_connector_enrollment_trust_model_security_constraints() -> None:
    """C-6：enrollment token 持久化/一次性原子消费/绑定强制/旧直建路径关闭结构化门禁。"""
    versions = list((REPO_ROOT / "backend/alembic/versions").glob("*c6v1a2b3c4d5*.py"))
    assert len(versions) == 1
    migration = versions[0].read_text()
    assert 'down_revision: str | None = "c3v1a2b3c4d5"' in migration
    assert "connector_enrollment_tokens" in migration
    assert "uq_connector_enrollment_tokens_digest" in migration
    assert "token_digest" in migration
    # 只存摘要：迁移不得引入明文 token 列。
    assert "plaintext" not in migration
    assert "enrollment_token\"" not in migration

    script = (REPO_ROOT / "scripts/check-migrations.sh").read_text()
    assert "connector_enrollment_tokens" in script
    assert "uq_connector_enrollment_tokens_digest" in script

    model = (REPO_ROOT / "backend/app/models/connector.py").read_text()
    assert "class ConnectorEnrollmentTokenRecord" in model
    assert "token_digest" in model
    assert "used_at" in model
    assert "used_by_connector_id" in model
    models_init = (REPO_ROOT / "backend/app/models/__init__.py").read_text()
    assert "ConnectorEnrollmentTokenRecord" in models_init

    api = (REPO_ROOT / "backend/app/api/connectors.py").read_text()
    # 旧免 token 直建路径已移除：不得再有 POST "/" 创建路由。
    assert '@router.post("/"' not in api
    assert "async def create_connector" not in api
    # enroll 注册不依赖管理 JWT；签发依赖 current_user。
    enroll_block = api.split("async def enroll_connector", 1)[1].split("\n@router", 1)[0]
    assert "current_user" not in enroll_block.split(") -> ConnectorResponse:", 1)[0]
    assert '"/enroll"' in api
    assert '"/enrollment-tokens"' in api
    # 原子消费：条件 UPDATE used_at IS NULL + rowcount 校验。
    assert "used_at.is_(None)" in api
    assert "rowcount != 1" in api
    assert "synchronize_session=False" in api
    # 稳定错误码与绑定强制。
    for code in (
        "INVALID_ENROLLMENT_TOKEN",
        "ENROLLMENT_TOKEN_EXPIRED",
        "ENROLLMENT_TOKEN_ALREADY_USED",
        "ENROLLMENT_TOKEN_BINDING_MISMATCH",
        "CONNECTOR_ATTESTATION_REQUIRED",
        "CONNECTOR_ATTESTATION_MISMATCH",
        "INVALID_CONNECTOR_FINGERPRINT",
        "INVALID_CONNECTOR_MTLS_FINGERPRINT",
    ):
        assert code in api
    # 摘要存储，不回显明文：签发只存 digest。
    assert "ConnectorEnrollmentToken.digest(plaintext)" in api

    sdk = (REPO_ROOT / "backend/app/connectors/sdk.py").read_text()
    assert "async def issue_enrollment_token" in sdk
    assert "async def enroll" in sdk
    assert "async def create_connector" not in sdk
    # enroll 路径不发送管理 bearer。
    assert "authenticated=False" in sdk
    assert "/api/v1/connectors/enroll" in sdk
    assert "/api/v1/connectors/enrollment-tokens" in sdk


def test_c7_cookie_hygiene_and_security_headers_wiring() -> None:
    """C-7（S-08）：cookie 属性/清理中间件与安全头中间件的结构门禁。"""

    main_source = (REPO_ROOT / "backend/app/main.py").read_text()
    cookies_source = (REPO_ROOT / "backend/app/core/auth_cookies.py").read_text()
    headers_source = (REPO_ROOT / "backend/app/core/security_headers.py").read_text()
    auth_source = (REPO_ROOT / "backend/app/api/auth.py").read_text()
    nginx_headers = (REPO_ROOT / "frontend/security-headers.conf").read_text()

    # 中间件在 CORS 之后注册（最外层），覆盖预检与已处理错误响应；
    # cookie 清理在安全头之外，才能看到安全头兜底发出的未处理异常 500。
    cors_index = main_source.index("CORSMiddleware")
    headers_add = main_source.index("app.add_middleware(SecurityHeadersMiddleware)", cors_index)
    cookies_add = main_source.index("app.add_middleware(AuthCookieHygieneMiddleware)", cors_index)
    assert headers_add > cors_index
    assert cookies_add > headers_add

    # cookie 属性：HttpOnly、SameSite=Strict、最小 Path、生产 Secure、寿命对齐 refresh。
    assert 'REFRESH_COOKIE_PATH = "/api/v1/auth"' in cookies_source
    assert 'samesite="strict"' in cookies_source
    assert "httponly=True" in cookies_source
    assert 'secure=settings.APP_ENV == "production"' in cookies_source
    assert "settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60" in cookies_source
    # refresh 失败与 POST logout 全响应清 cookie；OPTIONS/GET 不清。
    assert "status_code >= 400" in cookies_source
    assert "LOGOUT_ENDPOINT_PATH" in cookies_source
    assert 'scope.get("method") != "POST"' in cookies_source

    # 安全头保守值与生产 HSTS、auth no-store、开发 docs 豁免。
    assert "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'" in headers_source
    assert 'settings.APP_ENV == "production"' in headers_source
    assert "Cache-Control" in headers_source
    assert "_DOCS_PATHS" in headers_source
    assert "setdefault" in headers_source
    # 未处理异常兜底 500：带安全头、统一错误形状、不回显异常原文。
    assert "except Exception" in headers_source
    assert "INTERNAL_ERROR" in headers_source
    assert "response_started" in headers_source

    # refresh：cookie 兜底 + query 非凭据 + cookie 路径拒绝非 JSON Content-Type。
    assert "request.cookies.get(REFRESH_COOKIE_NAME)" in auth_source
    assert "application/json" in auth_source
    assert "set_refresh_cookie(response, new_refresh)" in auth_source

    # 前端 nginx 安全头取舍不被 C-7 破坏（antd 内联样式仍需 unsafe-inline）。
    assert "style-src 'self' 'unsafe-inline'" in nginx_headers
    assert "X-Frame-Options DENY" in nginx_headers


def test_c8_s12_s13_security_hardening_wiring() -> None:
    """C-8（S-12/S-13）：bcrypt  off-loop、Redis 超时、SFTP 流式、限流 Lua/并发预占、
    TOTP 防重放、sign_count、会话清理、TDS/CAS、worker 锁续期/DELCONSUMER/审计键清理/metrics、
    account.check 确定性失败 ack 的结构门禁。"""

    security = (REPO_ROOT / "backend/app/core/security.py").read_text()
    redis_factory = (REPO_ROOT / "backend/app/core/redis.py").read_text()
    sftp = (REPO_ROOT / "backend/app/connectors/ssh_sftp.py").read_text()
    auth_service = (REPO_ROOT / "backend/app/services/auth.py").read_text()
    password_history = (REPO_ROOT / "backend/app/services/password_history.py").read_text()
    rate_limit = (REPO_ROOT / "backend/app/services/login_rate_limit.py").read_text()
    login_sessions = (REPO_ROOT / "backend/app/services/login_sessions.py").read_text()
    passkey = (REPO_ROOT / "backend/app/services/passkey_auth.py").read_text()
    cas = (REPO_ROOT / "backend/app/services/cas_auth.py").read_text()
    tds = (REPO_ROOT / "backend/app/connectors/sqlserver_proxy.py").read_text()
    security_keys = (REPO_ROOT / "backend/app/api/security_keys.py").read_text()
    account_check = (REPO_ROOT / "backend/app/services/account_check.py").read_text()
    worker = (REPO_ROOT / "backend/app/services/automation_worker.py").read_text()
    redis_stream = (REPO_ROOT / "backend/app/worker/redis_stream.py").read_text()
    worker_main = (REPO_ROOT / "backend/app/worker/__main__.py").read_text()
    metrics_server = (REPO_ROOT / "backend/app/worker/metrics_server.py").read_text()
    cleanup = (REPO_ROOT / "backend/app/worker/audit_key_cleanup.py").read_text()
    config = (REPO_ROOT / "backend/app/core/config.py").read_text()

    # S-13：async 调用点经 to_thread；同步函数保留。单机 Redis socket_timeout。
    assert "asyncio.to_thread(verify_password" in auth_service
    assert "asyncio.to_thread(hash_password" in auth_service
    assert "asyncio.to_thread(verify_password" in password_history
    assert "def hash_password" in security and "def verify_password" in security
    assert "socket_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS" in redis_factory
    # SFTP 分块流式 + 增量 SHA-256 + 超限稳定码。
    assert "async def upload_stream" in sftp and "async def download_stream" in sftp
    assert "SSH_SFTP_TRANSFER_TOO_LARGE" in sftp
    assert "hashlib.sha256()" in sftp
    assert "SFTP_TRANSFER_CHUNK_BYTES" in config and "SFTP_MAX_TRANSFER_BYTES" in config

    # S-12 第 35 条：限流 Lua 原子 + 并发预占 + 零/负限额启动拒绝。
    assert "_INCR_WITH_TTL_LUA" in rate_limit
    assert "redis.call('INCR', KEYS[1])" in rate_limit
    assert "redis.call('EXPIRE', KEYS[1], ARGV[1])" in rate_limit
    assert "async def password_verification_slot" in rate_limit
    assert "RATE_LIMIT_LOGIN_PER_MINUTE must be positive" in config
    assert "RATE_LIMIT_LOGIN_IP_PER_MINUTE must be positive" in config

    # S-12 第 43 条：TOTP 全局防重放（SET NX EX，用户+码摘要，登录/step-up/启用/禁用共用）。
    assert "async def consume_totp_replay" in login_sessions
    assert "TOTP_REPLAY_TTL_SECONDS = 90" in login_sessions
    assert "nx=True" in login_sessions
    assert "consume_totp_replay" in security_keys
    auth_api = (REPO_ROOT / "backend/app/api/auth.py").read_text()
    assert "consume_totp_replay" in auth_api

    # S-12 第 16 条：sign_count 非 0 回退拒绝。第 12 条：CAS forbid_dtd。第 11 条：TDS。
    assert "previous_sign_count > 0 and sign_count == 0" in passkey
    assert "forbid_dtd=True" in cas
    assert "_TOKEN_ORDER = 0xA9" in tds
    assert "idx + 6 > end" in tds

    # S-12 第 30 条：登记清理残留会话（提交成功后）。
    assert "async def revoke_other_user_sessions" in login_sessions
    assert "revoke_other_user_sessions" in security_keys

    # S-12 第 33 条：account.check 确定性失败正常返回（ack），不再 raise 滞留 PEL。
    assert "raise ValueError(\"ACCOUNT_CHECK_FAILED\")" not in account_check

    # S-12 第 31/32 条：调度锁运行期续期；DELCONSUMER 原子检查+删除。
    assert "_run_due_with_lock_renewal" in worker
    assert "record_automation_scheduler_lock_lost" in worker
    assert "xgroup_delconsumer_if_idle" in worker
    assert "_DELCONSUMER_IF_NO_PENDING" in redis_stream
    assert "XGROUP', 'DELCONSUMER'" in redis_stream

    # S-12 第 22 条：审计键保留窗口清理循环（不在启动时扫表）+ 专用指标。
    assert "class AuditKeyCleanupLoop" in cleanup
    assert "record_automation_audit_key_cleanup_failure" in cleanup
    assert "AuditKeyCleanupLoop" in worker_main
    assert "AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS" in config

    # S-12/Q-06：worker /metrics 默认关闭、仅 GET/HEAD /metrics、404/405、限头/超时。
    assert "WORKER_METRICS_PORT: int = 0" in config
    assert 'WORKER_METRICS_HOST: str = "127.0.0.1"' in config
    assert "class WorkerMetricsServer" in metrics_server
    assert "WorkerMetricsServer" in worker_main
    assert "405" in metrics_server and "404" in metrics_server
    assert "MAX_HEADER_BYTES" in metrics_server
    assert "PROMETHEUS_CONTENT_TYPE" in metrics_server


def test_c9_dead_dependencies_and_configs_removed() -> None:
    """C-9（Q-09）：死依赖/死配置/死常量不得残留于依赖清单、运行时配置与部署模板。"""
    pyproject = (REPO_ROOT / "backend/pyproject.toml").read_text()
    lock = (REPO_ROOT / "backend/uv.lock").read_text()
    worker_reqs = (REPO_ROOT / "backend/requirements-worker.txt").read_text()
    config = (REPO_ROOT / "backend/app/core/config.py").read_text()
    security = (REPO_ROOT / "backend/app/core/security.py").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())

    # 结构化解析依赖清单（单/双引号 TOML 写法均覆盖），不靠引号字面匹配。
    pyproject_data = tomllib.loads(pyproject)
    declared = list(pyproject_data["project"]["dependencies"])
    for extra_deps in pyproject_data["project"].get("optional-dependencies", {}).values():
        declared.extend(extra_deps)
    declared_names = {re.split(r"[\s\[<>=!~;]", d.strip())[0].lower() for d in declared}
    lock_names = {p["name"] for p in tomllib.loads(lock)["package"]}

    dead_deps = ("celery", "azure-identity", "openai", "structlog", "jinja2", "argon2-cffi")
    for dep in dead_deps:
        assert dep not in declared_names, dep
        assert dep not in lock_names, dep
        assert dep not in worker_reqs, dep

    assert "celery_broker_url" not in config
    assert "celery_result_backend" not in config
    assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in config
    assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in env_example
    assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in configmap
    assert "rateLimitGlobalPerMinute" not in values["config"]
    assert "PASSWORD_EXPIRE_DAYS" not in security


def test_e1_playwright_e2e_and_coverage_gates_wired() -> None:
    """E-1（Q-03）：Playwright E2E、前端整体/管理端覆盖率门槛、后端管理端覆盖率脚本
    的真实 wiring 门禁。锁定依赖、脚本、配置、CI 步骤与产物忽略，防止回退成空壳。"""
    frontend = REPO_ROOT / "frontend"
    package = json.loads((frontend / "package.json").read_text())
    lock = json.loads((frontend / "package-lock.json").read_text())
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    vite_config = (frontend / "vite.config.ts").read_text()
    playwright_config = (frontend / "playwright.config.ts").read_text()
    gitignore = (REPO_ROOT / ".gitignore").read_text()

    # 依赖与脚本：@playwright/test 与匹配 vitest 的 coverage-v8 进 devDependencies 并进锁。
    dev_deps = package["devDependencies"]
    assert "@playwright/test" in dev_deps
    assert "@vitest/coverage-v8" in dev_deps
    assert "node_modules/@playwright/test" in lock["packages"]
    assert "node_modules/@vitest/coverage-v8" in lock["packages"]
    scripts = package["scripts"]
    assert scripts["test:e2e"] == "playwright test"
    assert scripts["test:coverage"] == "vitest run --coverage"
    assert scripts["preview"] == "vite preview"

    # Playwright 配置：e2e 目录、单 worker、禁重试、chromium、webServer 承载生产构建。
    assert "testDir: './e2e'" in playwright_config
    assert "workers: 1" in playwright_config
    assert "retries: 0" in playwright_config
    assert "chromium" in playwright_config
    assert "npm run build" in playwright_config and "preview" in playwright_config
    assert (frontend / "e2e").is_dir()
    e2e_specs = list((frontend / "e2e").glob("*.spec.ts"))
    assert len(e2e_specs) >= 3
    fixtures = (frontend / "e2e/fixtures.ts").read_text()
    assert "page.route" in fixtures
    # P2-1：夹具字段对齐后端真实 schema（AssetResponse 的 platform_id 等），
    # 资产行平台列断言存在，契约漂移可被 E2E 捕获。
    assert "platform_id" in fixtures
    assert "PLATFORM_FIXTURES" in fixtures
    permissions_spec = (frontend / "e2e/permissions.spec.ts").read_text()
    assert "platform_id" in permissions_spec
    # C-7：仅允许 Wave 1 和 Wave 3 矩阵初始化语言和主题，不接受令牌键、动态键或其他写入。
    for spec in [*e2e_specs, frontend / "e2e/fixtures.ts"]:
        source = spec.read_text()
        if spec.name in {"wave-one.spec.ts", "wave3-guardrails.spec.ts"}:
            for preference in ("locale", "theme"):
                source = source.replace(f"localStorage.setItem('jg.{preference}', {preference});", "")
        assert not re.search(r"\b(?:localStorage|sessionStorage)\s*(?:\?\.|[.\[])", source), spec.name
    assert "expectNoTokenInWebStorage(page)" in (frontend / "e2e/auth.spec.ts").read_text()

    # P3-2：e2e 与 playwright.config 纳入 typecheck/lint，不再是检查盲区。
    tsconfig = json.loads((frontend / "tsconfig.json").read_text())
    assert "e2e" in tsconfig["include"]
    assert "playwright.config.ts" in tsconfig["include"]
    assert "e2e" in scripts["lint"]

    # Vitest 覆盖率：v8 provider、include src、排除 e2e、整体与管理端阈值非形式化。
    assert "provider: 'v8'" in vite_config
    assert "include: ['src/**/*.{ts,tsx}']" in vite_config
    assert "'e2e/**'" in vite_config
    assert "thresholds:" in vite_config
    assert "'src/pages/settings/**'" in vite_config
    for metric in ("statements", "branches", "functions", "lines"):
        match = re.search(rf"{metric}: (\d+)", vite_config)
        assert match, metric
        assert int(match.group(1)) >= 70, f"global {metric} threshold too low"

    # CI frontend-quality：保留 lint/typecheck/vitest/build，新增覆盖率与 E2E 步骤。
    frontend_steps = workflow["jobs"]["frontend-quality"]["steps"]
    frontend_runs = "\n".join(str(step.get("run", "")) for step in frontend_steps)
    assert "npm run check:ui-guardrails" in frontend_runs
    assert "npm run lint" in frontend_runs
    assert "npm run typecheck" in frontend_runs
    assert "npm test" not in frontend_runs
    assert "npm run build" in frontend_runs
    assert frontend_runs.count("npm run test:coverage") == 1
    assert not re.search(r"\b(?:npm run test(?![:\w-])|vitest\s+run)\b", frontend_runs)
    test_config = vite_config.split("test: {", 1)[1].split("coverage: {", 1)[0]
    for option, expected in (("testTimeout", 20000), ("hookTimeout", 30000), ("teardownTimeout", 10000)):
        assert re.findall(rf"^\s*{option}:\s*(\d+),", test_config, re.MULTILINE) == [str(expected)]
    assert "npx playwright install --with-deps chromium" in frontend_runs
    assert "npm run test:e2e" in frontend_runs

    # CI backend-quality：全量 pytest 产出 coverage.json，管理端覆盖率门禁消费它。
    backend_steps = workflow["jobs"]["backend-quality"]["steps"]
    backend_runs = "\n".join(str(step.get("run", "")) for step in backend_steps)
    assert "--cov-report=json:coverage.json" in backend_runs
    assert "scripts/check-admin-coverage.sh backend/coverage.json" in backend_runs

    # 管理端覆盖率脚本：覆盖基线点名模块，阈值非形式化。
    admin_script = (REPO_ROOT / "scripts/check-admin-coverage.sh").read_text()
    for module in ("notification_fanout", "session_sharing", "rbac", "admin_users", "user_groups", "governance"):
        assert module in admin_script, module
    assert "70" in admin_script

    # 产物忽略：不提交浏览器/报告/结果。
    for artifact in ("frontend/test-results/", "frontend/playwright-report/", "frontend/blob-report/"):
        assert artifact in gitignore, artifact


def test_e2a_retention_cleanup_wiring() -> None:
    """E-2a（Q-07）：三表保留清理循环、配置启动校验、专用指标、worker 接线与
    Helm/Compose/.env.example 同步的结构化门禁。反向注入漏项（删终态过滤/配置/指标/
    wiring/部署键）应失败。不硬编码统计条数，不锁临时审核措辞。"""
    cleanup = (REPO_ROOT / "backend/app/worker/retention_cleanup.py").read_text()
    config = (REPO_ROOT / "backend/app/core/config.py").read_text()
    metrics = (REPO_ROOT / "backend/app/observability/metrics.py").read_text()
    worker_main = (REPO_ROOT / "backend/app/worker/__main__.py").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())

    # 清理循环：周期/批上限/首轮不启动扫表/幂等无单例锁/异常只记类名+指标/优雅停机。
    assert "class RetentionCleanupLoop" in cleanup
    assert "class _TableCleanupWorker" in cleanup
    assert "record_retention_cleanup_failure" in cleanup
    assert "record_retention_cleanup_deleted" in cleanup
    assert "type(exc).__name__" in cleanup
    assert "asyncio.wait_for(stop.wait()" in cleanup
    assert ".limit(self._batch_size)" in cleanup
    # 三表条件：enrollment COALESCE(used_at,expires_at)；租约终态+COALESCE(closed_at,expires_at)；
    # 作业终态+updated_at。终态集合按状态机固定，非终态不删。
    assert "ConnectorEnrollmentTokenRecord.used_at" in cleanup
    assert "ConnectorEnrollmentTokenRecord.expires_at" in cleanup
    assert "GraphicalSessionLease.closed_at" in cleanup
    assert "AutomationJobRun.updated_at" in cleanup
    assert "GRAPHICAL_LEASE_TERMINAL_STATUSES" in cleanup
    assert "AUTOMATION_JOB_RUN_TERMINAL_STATUSES" in cleanup
    assert "GraphicalLeaseStatus.CLOSED.value" in cleanup
    assert "GraphicalLeaseStatus.FAILED.value" in cleanup
    assert "GraphicalLeaseStatus.EXPIRED.value" in cleanup
    assert 'frozenset({"completed", "failed"})' in cleanup
    # 0=禁用该表；审计链不在清理范围（不引用 audit_events/audit_chain_anchors 模型）。
    assert "> 0" in cleanup
    assert "AuditEvent" not in cleanup and "AuditChainAnchor" not in cleanup
    # 无新迁移：清理模块只做 DML（delete/select），不含 DDL/alembic。
    assert "from sqlalchemy import and_, delete, select" in cleanup
    for ddl in ("create_table", "alembic", "add_column", "drop_table", "alter_column"):
        assert ddl not in cleanup, ddl

    # 配置项与启动校验（间隔>0、批>=1、保留秒>=0；错误只含配置项名）。
    config_keys = (
        "RETENTION_CLEANUP_INTERVAL_SECONDS",
        "RETENTION_CLEANUP_BATCH_SIZE",
        "CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS",
        "GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS",
        "AUTOMATION_JOB_RUN_RETENTION_SECONDS",
    )
    for key in config_keys:
        assert key in config, key
        assert key in env_example, key
    assert "RETENTION_CLEANUP_INTERVAL_SECONDS must be positive" in config
    assert "RETENTION_CLEANUP_BATCH_SIZE must be >= 1" in config
    for key in config_keys[2:]:
        assert f"{key} must be >= 0" in config, key

    # 指标：固定低基数 table 标签，精确删除计数与失败计数，render() 输出，reset 清零。
    assert "RETENTION_CLEANUP_TABLES" in metrics
    assert "def record_retention_cleanup_deleted" in metrics
    assert "def record_retention_cleanup_failure" in metrics
    assert "janusgate_retention_cleanup_deleted_total" in metrics
    assert "janusgate_retention_cleanup_failures_total" in metrics
    assert "_labels(table=table)" in metrics

    # worker 接线：创建循环、消费 settings、finally 与绑定失败路径都优雅停机。
    assert "RetentionCleanupLoop" in worker_main
    assert "from app.worker.retention_cleanup import RetentionCleanupLoop" in worker_main
    assert "settings.RETENTION_CLEANUP_INTERVAL_SECONDS" in worker_main
    assert "settings.CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS" in worker_main
    assert "settings.GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS" in worker_main
    assert "settings.AUTOMATION_JOB_RUN_RETENTION_SECONDS" in worker_main
    assert worker_main.count("retention_cleanup_stop.set()") >= 2
    assert worker_main.count("retention_cleanup_task.cancel()") >= 2

    # Helm ConfigMap 暴露五个非敏感键；values 默认值与代码一致（字符串）。
    camel_keys = {
        "retentionCleanupIntervalSeconds": "3600",
        "retentionCleanupBatchSize": "500",
        "connectorEnrollmentTokenRetentionSeconds": "604800",
        "graphicalSessionLeaseRetentionSeconds": "2592000",
        "automationJobRunRetentionSeconds": "7776000",
    }
    for camel, default in camel_keys.items():
        assert values["config"][camel] == default, camel
    for key in config_keys:
        assert f"{key}:" in configmap, key

    # Compose backend/worker 共享 environment 锚点含五个键（worker 经 merge 继承）。
    backend_env = compose["services"]["backend"]["environment"]
    worker_env = compose["services"]["worker"]["environment"]
    for key in config_keys:
        assert key in backend_env, key
        assert key in worker_env, key


def test_e2b_backup_drill_readiness_and_compose_bind_gates() -> None:
    """E-2b（Q-06）：备份恢复演练脚本安全结构、readiness/liveness 探针矩阵与
    Compose 默认回环绑定的结构化门禁。反向注入漏项（删拒绝/清理/脱敏/探针/绑定
    默认值）应失败。不硬编码统计条数，不锁临时审核措辞。"""
    script_path = REPO_ROOT / "scripts" / "backup-restore-drill.sh"
    script = script_path.read_text()
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())
    ci_overlay = yaml.safe_load((REPO_ROOT / "docker-compose.ci.yml").read_text())
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    env_example = (REPO_ROOT / ".env.example").read_text()
    templates = REPO_ROOT / "deploy/helm/janusgate/templates"
    worker_deployment = (templates / "worker-deployment.yaml").read_text()
    frontend_deployment = (templates / "frontend-deployment.yaml").read_text()
    main_source = (REPO_ROOT / "backend/app/main.py").read_text()

    # 演练脚本：可执行、严格模式、显式源/目标、拒绝同名/已存在/非法输入、
    # dump→restore→校验、失败清理、输出脱敏、可选审计链校验如实 skipped。
    assert os.access(script_path, os.X_OK)
    assert "set -euo pipefail" in script
    assert "JANUSGATE_BACKUP_SOURCE_URL" in script
    assert "JANUSGATE_BACKUP_DRILL_DB" in script
    assert "trap cleanup EXIT" in script
    assert "mktemp -d" in script
    assert 'rm -rf "$workdir"' in script
    assert "DROP DATABASE IF EXISTS" in script
    assert "differ from the source" in script
    assert "already exists" in script
    assert "pg_dump" in script and "pg_restore" in script
    assert "--exit-on-error" in script
    assert "alembic_version" in script
    assert "verify-audit-chain" in script
    assert "status=skipped" in script
    assert "PGPASSWORD" in script
    assert "[REDACTED]" in script
    assert "eval " not in script

    # readiness/liveness 矩阵：backend /health/ready（DB SELECT 1 + Redis PING）、
    # liveness 轻量 /health；worker 文件探针（Helm exec + Compose healthcheck 双文件）；
    # frontend / 探针。
    assert values["readinessProbe"]["httpGet"]["path"] == "/health/ready"
    assert values["livenessProbe"]["httpGet"]["path"] == "/health"
    assert values["frontend"]["readinessProbe"]["httpGet"]["path"] == "/"
    assert values["frontend"]["livenessProbe"]["httpGet"]["path"] == "/"
    assert 'app.get("/health/ready")(health_ready)' in main_source
    assert "SELECT 1" in main_source
    assert ".ping()" in main_source
    backend_health = " ".join(compose["services"]["backend"]["healthcheck"]["test"])
    assert "/health/ready" in backend_health
    frontend_health = " ".join(compose["services"]["frontend"]["healthcheck"]["test"])
    assert "8080" in frontend_health
    worker_health = " ".join(compose["services"]["worker"]["healthcheck"]["test"])
    assert "WORKER_HEARTBEAT_FILE" in worker_health
    assert "WORKER_READY_FILE" in worker_health
    assert "livenessProbe" in worker_deployment
    assert "readinessProbe" in worker_deployment
    assert "WORKER_HEARTBEAT_FILE" in worker_deployment
    assert "WORKER_READY_FILE" in worker_deployment
    assert "livenessProbe" in frontend_deployment
    assert "readinessProbe" in frontend_deployment

    # Compose 默认回环绑定（可配置），.env.example 同步；CI overlay 不发布端口、
    # postgres/redis 仍不绑宿主端口。
    assert compose["services"]["backend"]["ports"] == [
        "${JANUSGATE_BIND_ADDRESS:-127.0.0.1}:8000:8000"
    ]
    assert compose["services"]["frontend"]["ports"] == [
        "${JANUSGATE_BIND_ADDRESS:-127.0.0.1}:${FRONTEND_PORT:-8080}:8080"
    ]
    assert "JANUSGATE_BIND_ADDRESS=127.0.0.1" in env_example
    for service in ("backend", "frontend"):
        assert "ports" not in ci_overlay["services"].get(service, {})
    assert "ports" not in compose["services"]["postgres"]
    assert "ports" not in compose["services"]["redis"]


def test_e2c_observability_wiring() -> None:
    """E-2c（Q-06/§4 第 8 项）：结构化日志、OTel 追踪默认关闭与脱敏、worker
    日志接线、依赖入锁、Loki/Promtail 样例与 Helm/Compose/.env.example 同步的
    结构化门禁。反向注入漏项（删默认关闭守卫/脱敏 hook/配置校验/部署键/样例
    文件）应失败。不硬编码统计条数，不锁临时审核措辞。"""
    config = (REPO_ROOT / "backend/app/core/config.py").read_text()
    logging_module = (REPO_ROOT / "backend/app/observability/logging.py").read_text()
    tracing = (REPO_ROOT / "backend/app/observability/tracing.py").read_text()
    main_source = (REPO_ROOT / "backend/app/main.py").read_text()
    worker_main = (REPO_ROOT / "backend/app/worker/__main__.py").read_text()
    dockerfile = (REPO_ROOT / "backend/Dockerfile").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())

    # 配置项与启动校验（错误只含配置项名；生产 endpoint 更严须 HTTPS）。
    config_keys = (
        "LOG_FORMAT",
        "OTEL_SERVICE_NAME",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_TRACES_SAMPLER_RATIO",
        "OTEL_TRACES_EXPORT_TIMEOUT_SECONDS",
    )
    for key in config_keys:
        assert key in config, key
        assert key in env_example, key
    assert 'LOG_FORMAT: Literal["text", "json"] = "text"' in config
    assert "LOG_LEVEL must be one of DEBUG, INFO, WARNING, ERROR, CRITICAL" in config
    assert "OTEL_SERVICE_NAME must not be empty" in config
    assert "OTEL_TRACES_SAMPLER_RATIO must be between 0 and 1" in config
    assert "OTEL_TRACES_EXPORT_TIMEOUT_SECONDS must be positive" in config
    assert "OTEL_EXPORTER_OTLP_ENDPOINT must be an http:// or https:// URL" in config
    assert "OTEL_EXPORTER_OTLP_ENDPOINT must be HTTPS in production" in config

    # 日志模块：固定字段 JSON formatter、trace 关联、幂等单 handler、stdout、
    # uvicorn 接入根日志（P2-2）、访问日志查询串剥离 filter。
    assert "class JsonLogFormatter" in logging_module
    assert "def configure_logging" in logging_module
    assert '"trace_id"' in logging_module and '"span_id"' in logging_module
    assert '"timestamp"' in logging_module and '"service"' in logging_module
    assert "StreamHandler(sys.stdout)" in logging_module
    assert "_HANDLER_FLAG" in logging_module
    assert "_UVICORN_LOGGERS" in logging_module
    assert "uvicorn.access" in logging_module
    assert "class _AccessLogQueryStripFilter" in logging_module
    assert ".propagate = True" in logging_module
    assert "handler.addFilter(_AccessLogQueryStripFilter())" in logging_module

    # 追踪模块：默认关闭守卫、OTLP HTTP、异步批处理、排除探针、结束前脱敏
    # 处理器（P3-1 响应头/P3-3 异常事件都在 _on_ending 覆盖）。
    assert "OTLPSpanExporter" in tracing
    assert "BatchSpanProcessor" in tracing
    assert "FastAPIInstrumentor" in tracing
    assert "if not endpoint:" in tracing and "return None" in tracing
    assert '"/v1/traces"' in tracing
    assert 'EXCLUDED_URLS = "/health,/health/ready,/metrics"' in tracing
    assert "class LowSensitivitySpanProcessor" in tracing
    assert "def _on_ending" in tracing
    assert "_redact_exception_events" in tracing
    assert "exception.type" in tracing
    assert "http.request.header." in tracing and "http.response.header." in tracing
    assert "def build_tracer_provider" in tracing
    assert "def configure_tracing" in tracing

    # app 接线：启动配置日志、导入期接 tracing（默认关）、停机 shutdown provider。
    assert "from app.observability.logging import configure_logging" in main_source
    assert "configure_logging(" in main_source
    assert 'service="janusgate-backend"' in main_source
    assert "app.state.tracer_provider = configure_tracing(app, settings)" in main_source
    assert "tracer_provider.shutdown()" in main_source

    # worker 接线：同一套结构化日志（本期不接 span，覆盖边界在文档）。
    assert "from app.observability.logging import configure_logging" in worker_main
    assert "configure_logging(" in worker_main
    assert 'service="janusgate-worker"' in worker_main

    # 依赖精确入 pyproject 并进锁；worker 镜像 FROM runtime 继承依赖。
    # OTel 四依赖必须精确 pin（==）：镜像 pip install . 不读 uv.lock，区间约束
    # 会让镜像解析到时序不同的 instrumentation 版本、脱敏静默失效（P3-5）。
    pyproject = tomllib.loads((REPO_ROOT / "backend/pyproject.toml").read_text())
    deps = pyproject["project"]["dependencies"]
    for package in (
        "opentelemetry-api",
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp-proto-http",
        "opentelemetry-instrumentation-fastapi",
    ):
        assert any(d.startswith(f"{package}==") for d in deps), package
    lock_names = {
        p["name"] for p in tomllib.loads((REPO_ROOT / "backend/uv.lock").read_text())["package"]
    }
    for package in (
        "opentelemetry-api",
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp-proto-http",
        "opentelemetry-instrumentation-fastapi",
    ):
        assert package in lock_names, package
    assert "FROM runtime AS worker" in dockerfile

    # Helm ConfigMap 暴露非敏感键；values 默认与代码一致（text/关闭）。
    camel_defaults = {
        "logFormat": "text",
        "otelServiceName": "janusgate",
        "otelExporterOtlpEndpoint": "",
        "otelTracesSamplerRatio": "1.0",
        "otelTracesExportTimeoutSeconds": "10",
    }
    for camel, default in camel_defaults.items():
        assert values["config"][camel] == default, camel
    for key in config_keys:
        assert f"{key}:" in configmap, key

    # Compose backend/worker 共享 environment 锚点含五键（worker 经 merge 继承）。
    backend_env = compose["services"]["backend"]["environment"]
    worker_env = compose["services"]["worker"]["environment"]
    for key in config_keys:
        assert key in backend_env, key
        assert key in worker_env, key
    assert backend_env["LOG_FORMAT"] == "${LOG_FORMAT:-text}"
    assert backend_env["OTEL_EXPORTER_OTLP_ENDPOINT"] == "${OTEL_EXPORTER_OTLP_ENDPOINT:-}"

    # Loki/Promtail 样例：只采集 stdout、JSON pipeline、低基数标签、保留窗口。
    monitoring = REPO_ROOT / "deploy/monitoring"
    loki = yaml.safe_load((monitoring / "loki.yaml").read_text())
    promtail = yaml.safe_load((monitoring / "promtail.yaml").read_text())
    assert loki["limits_config"]["retention_period"] == "168h"
    assert loki["compactor"]["retention_enabled"] is True
    scrape = promtail["scrape_configs"][0]
    assert "docker_sd_configs" in scrape
    stages = scrape["pipeline_stages"]
    assert any("docker" in stage for stage in stages)
    assert any("json" in stage for stage in stages)
    # docker stage 的 stdout/stderr 字段是 stream（不是 output）；stderr 丢弃
    # 必须用 {stream="stderr"}，否则永不匹配（审核 P2-1）。
    match_stages = [stage["match"] for stage in stages if "match" in stage]
    selectors = {m["selector"] for m in match_stages}
    assert '{stream="stderr"}' in selectors
    assert '{output="stderr"}' not in selectors
    assert all(m["action"] == "drop" for m in match_stages)
    # 非 JSON/缺 service 行显式丢弃（json 解析失败不会自动丢行，审核 P2-1/P3-6）。
    assert '{service=""}' in selectors
    labels_stage = next(stage["labels"] for stage in stages if "labels" in stage)
    assert set(labels_stage) == {"service", "environment", "level"}
    assert "trace_id" not in labels_stage
    # 顺序：stderr 丢弃在 json 解析前；非 JSON 丢弃在 labels 提升后。
    stage_keys = [next(iter(stage)) for stage in stages]
    assert stage_keys.index("docker") < stage_keys.index("json")
    stderr_drop_idx = next(
        i for i, s in enumerate(stages) if s.get("match", {}).get("selector") == '{stream="stderr"}'
    )
    service_drop_idx = next(
        i for i, s in enumerate(stages) if s.get("match", {}).get("selector") == '{service=""}'
    )
    assert stderr_drop_idx < stage_keys.index("json")
    assert service_drop_idx > stage_keys.index("labels")


def test_e3a_page_split_and_route_lazy_loading_wired() -> None:
    """E-3a（Q-04/Q-05 前端）：Settings/Assets 巨型页面拆分为子模块且主文件
    不回归巨型，App.tsx 路由级 React.lazy+Suspense（可访问 fallback），vendor
    manualChunks 与合理 chunkSizeWarningLimit，导出契约保持，运行时依赖不新增，
    E2E/组件测试 wiring。反向注入漏项（删子模块/回退巨型/去 lazy/抬阈值）应失败。"""
    frontend = REPO_ROOT / "frontend"
    pages = frontend / "src/pages"

    def line_count(path: Path) -> int:
        return len(path.read_text().splitlines())

    # 主文件保留组合/权限判定，不回归巨型；子模块存在且不盲目碎片化（单文件上限）。
    assert line_count(pages / "SettingsPage.tsx") <= 350
    assert line_count(pages / "AssetsPage.tsx") <= 350
    settings_modules = [
        "permissions.ts",
        "RuntimeSummaryCards.tsx",
        "EndpointRoutingPanel.tsx",
        "AccountTemplatePanels.tsx",
        "ZonePanels.tsx",
        "OverlayAclPanels.tsx",
        "overlayAclShared.ts",
    ]
    assets_modules = [
        "connectProtocols.ts",
        "treeUtils.ts",
        "AssetConnectPanel.tsx",
        "AssetManagePanel.tsx",
        "NodeWorkspace.tsx",
        "DirectAssetsTab.tsx",
        "WhoCanConnectTab.tsx",
        "AddGrantModal.tsx",
        "CreateNodeButton.tsx",
    ]
    for name in settings_modules:
        path = pages / "settings" / name
        assert path.is_file(), name
        assert line_count(path) <= 450, name
    for name in assets_modules:
        path = pages / "assets" / name
        assert path.is_file(), name
        assert line_count(path) <= 450, name

    # AssetsPage 导出契约保持（兼容既有测试/引用的具名 re-export）。
    assets_page = (pages / "AssetsPage.tsx").read_text()
    reexport = re.search(
        r"export\s*\{([^}]+)\}\s*from\s*'\./assets/connectProtocols'", assets_page
    )
    assert reexport, "AssetsPage 缺少 connectProtocols re-export"
    for export in (
        "WIRED_CONNECT_PROTOCOLS",
        "isWiredConnectProtocol",
        "connectProtocolsForPlatform",
        "connectProtocolsForAsset",
        "k8sConnectBlockedCopy",
    ):
        assert export in reexport.group(1), export

    # 工作台和控制台共用部分页面，个人偏好页也须按需加载。
    # 登录页保留入口同步加载（首屏即登录页）。
    app = (frontend / "src/App.tsx").read_text()
    for page in (
        "AssetsPage", "AccountsPage", "SessionsPage", "WorkflowPage", "TenancyPage",
        "SshCaPage", "AuditsPage", "JobsPage", "SettingsPage", "ProfilePage",
    ):
        assert f"const {page} = lazy(() => import('./pages/{page}')" in app, page
        assert not re.search(rf"from ['\"]\./pages/{page}['\"]", app), page
        assert f"<LazyRoute><{page} " in app, page
    assert '<Suspense fallback={<RouteLoading />}>{children}</Suspense>' in app
    assert 'role="status"' in app
    assert "t('nav.shell.loading')" in app
    assert "import { LoginPage } from './pages/LoginPage'" in app

    # vendor 拆分与合理告警阈值：不得用超大阈值掩盖单 chunk 过大。
    vite_config = (frontend / "vite.config.ts").read_text()
    assert "manualChunks" in vite_config
    assert "vendor-react" in vite_config
    assert "vendor-antd" in vite_config
    assert "vendor-guacamole" in vite_config
    limit = re.search(r"chunkSizeWarningLimit:\s*(\d+)", vite_config)
    assert limit, "chunkSizeWarningLimit 缺失"
    assert 0 < int(limit.group(1)) <= 1400

    # Wave 2B 仅新增终端及其三个插件，仍严格校验全部依赖。
    package = json.loads((frontend / "package.json").read_text())
    assert set(package["dependencies"]) == {
        "@ant-design/icons",
        "@ant-design/v5-patch-for-react-19",
        "antd",
        "dayjs",
        "guacamole-common-js",
        "@xterm/xterm",
        "@xterm/addon-fit",
        "@xterm/addon-search",
        "@xterm/addon-web-links",
        "react",
        "react-dom",
        "react-router-dom",
    }

    # 管理端各范围独立达标，不能用目录平均值替代共用组件的门槛。
    thresholds = vite_config.split("thresholds: {", 1)[1]
    for scope in (
        "src/pages/settings/**",
        "src/components/AppShell.tsx",
        "src/components/UserSelect.tsx",
        "src/components/StatusView.tsx",
    ):
        block = re.search(rf"'{re.escape(scope)}':\s*\{{([^}}]+)\}}", thresholds)
        assert block, scope
        for metric, minimum in (("statements", 90), ("branches", 81), ("functions", 83), ("lines", 90)):
            match = re.search(rf"{metric}:\s*(\d+)", block.group(1))
            assert match and int(match.group(1)) >= minimum, (scope, metric)

    # 测试 wiring：懒加载组件测试、拆分面板测试与 E2E 按路由 chunk 断言。
    assert (frontend / "src/App.lazy.test.tsx").is_file()
    for name in (
        "OverlayAclPanels.test.tsx",
        "ZonePanels.test.tsx",
        "AccountTemplatePanels.test.tsx",
        "EndpointRoutingPanel.test.tsx",
    ):
        assert (pages / "settings" / name).is_file(), name
    assert (pages / "assets" / "AssetManagePanels.test.tsx").is_file()
    route_chunks = (frontend / "e2e/route-chunks.spec.ts").read_text()
    assert "SettingsPage" in route_chunks
    assert "127.0.0.1:8417" in route_chunks
    assert "Content Security Policy" in route_chunks


def test_e3b_accessibility_baseline_wired() -> None:
    """E-3b（Q-05）：AppShell landmark/skip-link/aria-current、focus-visible 与
    skip-link 样式、Settings 分区导航（权限过滤/键盘/aria-controls/aria-current）、
    关键 role=alert/aria-live 反馈、LiveRegion 接线、仅图标控件可访问名称、
    E2E/组件测试 wiring、不新增依赖、覆盖率阈值不降。反向注入漏项应失败。"""
    frontend = REPO_ROOT / "frontend"
    src = frontend / "src"

    # 可访问名称须同时接到真实控件和双语词典。
    for key, zh, en in (
        ("nav.shell.primary", "主导航", "Main navigation"),
        ("nav.shell.skip", "跳到主要内容", "Skip to main content"),
        ("nav.shell.restoring", "正在恢复登录状态…", "Restoring session…"),
        ("nav.space.switch", "切换空间", "Switch space"),
        ("console.settings.sections", "设置分区导航", "Settings sections"),
        ("workspace.sessions.window", "图形会话重放窗口", "Graphical Session Replay Window"),
    ):
        for locale, label in (("zh-CN", zh), ("en-US", en)):
            catalog = src / "i18n/locales" / locale / (key.split(".")[0] + ".ts")
            assert f"'{key}': \"{label}\"" in catalog.read_text(), (locale, key)

    shell = (src / "components/AppShell.tsx").read_text()
    sidebar = (src / "components/shell/Sidebar.tsx").read_text()
    assert "<Sidebar nav={nav}" in shell
    assert "<nav aria-label={t('nav.shell.primary')}>" in sidebar
    assert 'className="jg-skip-link"' in shell
    assert 'href="#jg-main-content"' in shell
    assert "t('nav.shell.skip')" in shell
    assert re.search(r'<main\b[^>]*id="jg-main-content"[^>]*tabIndex=\{-1\}', shell)
    assert "aria-current={path === pathname ? 'page' : undefined}" in sidebar
    assert 'aria-live="polite"' in shell
    assert "t('nav.shell.restoring')" in shell
    assert "<Icon aria-hidden" in sidebar

    # 样式：focus-visible 可见焦点、skip link 平时隐藏聚焦可见、读屏隐藏文案、
    styles = (src / "styles.css").read_text()
    theme = (src / "theme/variables.css").read_text()
    assert re.search(r":focus-visible\s*\{[^}]*outline:\s*[1-9]\d*px solid", theme)
    assert ".jg-skip-link" in styles
    assert ".jg-skip-link:focus-visible" in styles
    assert ".jg-visually-hidden" in styles
    assert ".jg-settings-layout" in styles and ".jg-settings-sider" in styles
    assert ".jg-settings-section" not in styles

    # 全局播报区与 toast 接线：useApiMessage 成功/失败均播报。
    live_region = (src / "components/LiveRegion.tsx").read_text()
    assert 'aria-live="polite"' in live_region
    assert 'aria-atomic="true"' in live_region
    assert "export function announceStatus" in live_region
    page_utils = (src / "pages/pageUtils.ts").read_text()
    assert "announceStatus" in page_utils
    messages_block = page_utils.split("export function useApiMessage", 1)[1]
    assert messages_block.count("announceStatus(text)") >= 2
    app = (src / "App.tsx").read_text()
    assert "<LiveRegion />" in app
    assert "import './theme/variables.css'" in app
    assert "if (restoring) return <RestoringSession />" in app

    # 状态视图：加载/空态 status，错误态走 antd Alert（role=alert）。
    status_view = (src / "components/StatusView.tsx").read_text()
    for variant in ("loading", "empty", "error"):
        assert f'<DataState variant="{variant}"' in status_view
    data_state = (src / "ui/DataState.tsx").read_text()
    assert data_state.count('role="status"') >= 2
    assert '<Alert type="error"' in data_state

    # 登录页：错误 alert、提交 status、装饰图标隐藏；不改令牌/refresh 逻辑。
    login = (src / "pages/LoginPage.tsx").read_text()
    assert 'role="alert"' in login
    assert 'role="status"' in login
    assert "aria-hidden" in login

    # Wave 3 selects one accessible section by URL. AntD Menu handles keyboard navigation.
    settings = (src / "pages/SettingsPage.tsx").read_text()
    assert "<nav aria-label={t('console.settings.sections')}" in settings
    assert "<Menu " in settings and "<Select " in settings
    assert "'aria-controls': 'settings-panel'" in settings and 'id="settings-panel"' in settings
    assert "'aria-current': key === current.key" in settings
    assert "params.get('section')" in settings and "setParams({ section })" in settings
    assert ".filter(section => section.visible)" in settings and "{current.content}" in settings
    assert "scrollIntoView" not in settings and "AdminUserPanels" not in settings
    for key in ("general", "sso", "zones", "acl", "templates", "flows", "labels", "notifications", "sql-reports"):
        assert f"key: '{key}'" in settings

    # 管理/连接由空间切换器承载，展开与折叠时均须有可访问名称。
    assert "<SpaceSwitcher " in sidebar
    assert "<Segmented<SpaceName> aria-label={t('nav.space.switch')}" in sidebar
    assert "value={space} onChange={change}" in sidebar
    assert "<Button aria-label={label} icon={<SwapOutlined" in sidebar
    # Wave 2B moves playback out of the hidden-header dialog into a named main landmark.
    replay = (src / "pages/replay/ReplayPage.tsx").read_text()
    assert "aria-label={t('workspace.sessions.window')}" in replay
    assert "replay.controls.timeline" in replay
    assert "replay.controls.seek" in replay
    assert '<Route element={<ProtectedFullscreen />}>' in app
    for page, module in (
        ("ConnectDispatcherPage", "connect/ConnectDispatcherPage"),
        ("ReplayPage", "replay/ReplayPage"),
        ("SessionDetailPage", "sessions/SessionDetailPage"),
        ("AuditReportsPage", "audits/AuditReportsPage"),
    ):
        assert f"const {page} = lazy(() => import('./pages/{module}')" in app
        assert f"<LazyRoute><{page} " in app
        assert len((src / "pages" / f"{module}.tsx").read_text().splitlines()) <= 450

    # 组件测试与 E2E a11y smoke wiring。
    for name in (
        "components/AppShell.a11y.test.tsx",
        "components/LiveRegion.test.tsx",
        "pages/LoginPage.a11y.test.tsx",
        "pages/SettingsPage.sections.test.tsx",
        "pages/AssetsPage.a11y.test.tsx",
    ):
        assert (src / name).is_file(), name
    a11y_spec = (frontend / "e2e/a11y.spec.ts").read_text()
    assert "主导航" in a11y_spec
    assert "跳到主要内容" in a11y_spec
    assert "querySelectorAll('button')" in a11y_spec
    assert "设置分区导航" in a11y_spec
    assert "getByRole('alert')" in a11y_spec

    # 不新增依赖（E-3b 纯前端无障碍改动，不引入 axe 等）。
    package = json.loads((frontend / "package.json").read_text())
    assert set(package["dependencies"]) == {
        "@ant-design/icons",
        "@ant-design/v5-patch-for-react-19",
        "antd",
        "dayjs",
        "guacamole-common-js",
        "@xterm/xterm",
        "@xterm/addon-fit",
        "@xterm/addon-search",
        "@xterm/addon-web-links",
        "react",
        "react-dom",
        "react-router-dom",
    }
    assert set(package["devDependencies"]) == {
        "@eslint/js",
        "@playwright/test",
        "@testing-library/jest-dom",
        "@testing-library/react",
        "@testing-library/user-event",
        "@types/guacamole-common-js",
        "@types/node",
        "@types/react",
        "@types/react-dom",
        "@vitejs/plugin-react",
        "@vitest/coverage-v8",
        "eslint",
        "eslint-plugin-react-hooks",
        "eslint-plugin-react-refresh",
        "globals",
        "jsdom",
        "typescript",
        "typescript-eslint",
        "vite",
        "vitest",
    }

    # 覆盖率阈值不因 E-3b 降低（整体口径）。
    vite_config = (frontend / "vite.config.ts").read_text()
    thresholds_block = vite_config.split("thresholds: {", 1)[1].split("'src/pages/settings/**'", 1)[0]
    for metric, minimum in (
        ("statements", 75),
        ("branches", 81),
        ("functions", 70),
        ("lines", 75),
    ):
        match = re.search(rf"{metric}:\s*(\d+)", thresholds_block)
        assert match, metric
        assert int(match.group(1)) >= minimum, metric


def test_e4a_backend_service_split_wired() -> None:
    """E-4a（Q-04 后端）：workflows/sessions/audits 三巨型服务拆为内聚子模块，
    主/子模块 ≤500 行、re-export 契约与对象同一性、分层边界、不新增第三方依赖。
    反向注入漏项（删子模块/回退巨型/断 re-export/越层导入）应失败。"""
    import ast
    import importlib
    import sys

    api = REPO_ROOT / "backend" / "app" / "api"
    layout = {
        "workflows": [
            "service_models.py",
            "service_protocols.py",
            "service_store.py",
            "service_store_sql.py",
            "service_core.py",
            "service_approval.py",
            "service_review.py",
        ],
        "sessions": [
            "service_models.py",
            "service_protocols.py",
            "service_helpers.py",
            "service_policy_client.py",
            "service_token_store.py",
            "service_session_store.py",
            "service_core.py",
            "service_authorization.py",
        ],
        "audits": [
            "service_compliance.py",
            "service_hashing.py",
            "service_redaction.py",
            "service_repository.py",
        ],
    }

    def line_count(path: Path) -> int:
        return len(path.read_text().splitlines())

    for pkg, modules in layout.items():
        main = api / pkg / "service.py"
        assert main.is_file(), pkg
        assert line_count(main) <= 500, f"{pkg}/service.py 回退巨型"
        for name in modules:
            path = api / pkg / name
            assert path.is_file(), f"{pkg}/{name} 缺失"
            assert line_count(path) <= 500, f"{pkg}/{name} 超行数上限"
        # 目录内全部 service*.py 均受上限约束（防新增巨型子模块绕过清单）。
        for path in (api / pkg).glob("service*.py"):
            assert line_count(path) <= 500, f"{pkg}/{path.name} 超行数上限"

    # re-export 契约：既有导入路径可用，门面符号与子模块对象同一。
    wf = importlib.import_module("app.api.workflows.service")
    ss = importlib.import_module("app.api.sessions.service")
    au = importlib.import_module("app.api.audits.service")
    wf_store = importlib.import_module("app.api.workflows.service_store")
    wf_store_sql = importlib.import_module("app.api.workflows.service_store_sql")
    wf_core = importlib.import_module("app.api.workflows.service_core")
    wf_approval = importlib.import_module("app.api.workflows.service_approval")
    wf_review = importlib.import_module("app.api.workflows.service_review")
    ss_token = importlib.import_module("app.api.sessions.service_token_store")
    ss_session = importlib.import_module("app.api.sessions.service_session_store")
    ss_policy = importlib.import_module("app.api.sessions.service_policy_client")
    ss_core = importlib.import_module("app.api.sessions.service_core")
    ss_authz = importlib.import_module("app.api.sessions.service_authorization")
    au_compliance = importlib.import_module("app.api.audits.service_compliance")
    au_hashing = importlib.import_module("app.api.audits.service_hashing")
    au_redaction = importlib.import_module("app.api.audits.service_redaction")
    au_repository = importlib.import_module("app.api.audits.service_repository")

    for name in (
        "InMemoryWorkflowStore",
        "JitGrantRecord",
        "JitGrantStatus",
        "SQLAlchemyWorkflowStore",
        "TicketStepRecord",
        "WorkflowRequestRecord",
        "WorkflowRequestStatus",
        "WorkflowService",
        "build_workflow_service",
    ):
        assert hasattr(wf, name), f"workflows.service 缺导出 {name}"
    for name in (
        "ConnectionToken",
        "ConnectionTokenIssue",
        "ConnectionTokenStore",
        "ConnectorDispatchRequest",
        "InMemoryConnectionTokenStore",
        "InMemorySessionStore",
        "JitGrantSessionBinding",
        "PolicyDecisionServiceClient",
        "RedisConnectionTokenClient",
        "RedisConnectionTokenStore",
        "SessionGatewayService",
        "SessionRecord",
        "SessionStatus",
        "SqlAlchemySessionStore",
    ):
        assert hasattr(ss, name), f"sessions.service 缺导出 {name}"
    for name in (
        "AuditChainAppendError",
        "AuditEventRepository",
        "AuditService",
        "AwsKmsMacComplianceReportSigner",
        "ComplianceReportArchiveRecord",
        "ExternalHttpComplianceReportArchiveStore",
        "HASH_ALGORITHM_HMAC_SHA256",
        "HASH_ALGORITHM_LEGACY_SHA256",
        "SIEM_DELIVERY_ERROR_CODES",
        "SiemDeliveryClient",
        "SiemDeliveryError",
        "_is_sensitive_key",
        "_compliance_report_signing_payload",
        "_safe_filename_token",
        "_sign_compliance_report_with_secret",
        "_to_audit_event",
        "_to_model",
        "audit_service",
        "build_compliance_report_archive_store",
        "build_compliance_report_signer",
        "calculate_anchor_hash",
        "calculate_compliance_report_content_hash",
        "calculate_event_hash",
        "calculate_legacy_event_hash",
        "compliance_signer_meets_cloud_kms_requirement",
        "repository",
        "verify_event_hash",
    ):
        assert hasattr(au, name), f"audits.service 缺导出 {name}"

    assert wf.InMemoryWorkflowStore is wf_store.InMemoryWorkflowStore
    assert wf.SQLAlchemyWorkflowStore is wf_store_sql.SQLAlchemyWorkflowStore
    assert wf._validate_grant_for_session is wf_store._validate_grant_for_session
    assert wf._consume_grant is wf_store._consume_grant
    assert issubclass(wf.WorkflowService, wf_review.WorkflowReviewMixin)
    assert issubclass(wf_review.WorkflowReviewMixin, wf_approval.WorkflowApprovalMixin)
    assert issubclass(wf_approval.WorkflowApprovalMixin, wf_core.WorkflowServiceCore)
    assert ss.RedisConnectionTokenStore is ss_token.RedisConnectionTokenStore
    assert ss.InMemoryConnectionTokenStore is ss_token.InMemoryConnectionTokenStore
    assert ss.SqlAlchemySessionStore is ss_session.SqlAlchemySessionStore
    assert ss.PolicyDecisionServiceClient is ss_policy.PolicyDecisionServiceClient
    assert issubclass(ss.SessionGatewayService, ss_authz.SessionAuthorizationMixin)
    assert issubclass(ss_authz.SessionAuthorizationMixin, ss_core.SessionGatewayServiceCore)
    assert au.AuditEventRepository is au_repository.AuditEventRepository
    assert au._to_audit_event is au_repository._to_audit_event
    assert au._to_model is au_repository._to_model
    assert au.calculate_event_hash is au_hashing.calculate_event_hash
    assert au.verify_event_hash is au_hashing.verify_event_hash
    assert au.calculate_anchor_hash is au_hashing.calculate_anchor_hash
    assert au._is_sensitive_key is au_redaction._is_sensitive_key
    assert au.redact_metadata is au_redaction.redact_metadata
    assert au.build_compliance_report_signer is au_compliance.build_compliance_report_signer
    assert au.build_compliance_report_archive_store is au_compliance.build_compliance_report_archive_store
    assert au._compliance_report_signing_payload is au_compliance._compliance_report_signing_payload
    assert au._safe_filename_token is au_compliance._safe_filename_token
    assert au._sign_compliance_report_with_secret is au_compliance._sign_compliance_report_with_secret
    assert isinstance(au.audit_service, au.AuditService)
    assert isinstance(au.repository, au.AuditEventRepository)
    assert isinstance(au.siem_client, au.SiemDeliveryClient)

    # 分层边界：每个子模块只允许依赖白名单内的兄弟模块（防越层/循环依赖），
    # 门面必须经 re-export 组合子模块（而不是把实现搬回主文件）。
    layers = {
        "workflows": {
            "service_models.py": set(),
            "service_protocols.py": {"service_models"},
            "service_store.py": {"service_models", "service_protocols"},
            "service_store_sql.py": {"service_models", "service_protocols", "service_store"},
            "service_core.py": {"service_models", "service_protocols", "service_store"},
            "service_approval.py": {"service_models", "service_core"},
            "service_review.py": {"service_models", "service_store", "service_approval"},
        },
        "sessions": {
            "service_models.py": set(),
            "service_protocols.py": {"service_models"},
            "service_helpers.py": set(),
            "service_policy_client.py": set(),
            "service_token_store.py": {"service_models", "service_protocols", "service_helpers"},
            "service_session_store.py": {"service_models"},
            "service_core.py": {
                "service_models",
                "service_protocols",
                "service_helpers",
                "service_session_store",
            },
            "service_authorization.py": {"service_models", "service_helpers", "service_core"},
        },
        "audits": {
            "service_compliance.py": set(),
            "service_hashing.py": set(),
            "service_redaction.py": set(),
            "service_repository.py": {"service_compliance", "service_hashing"},
        },
    }
    for pkg, rules in layers.items():
        for name, allowed in rules.items():
            tree = ast.parse((api / pkg / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    prefix = f"app.api.{pkg}."
                    if node.module.startswith(prefix):
                        sibling = node.module[len(prefix):]
                        if sibling.startswith("service_"):
                            assert sibling in allowed, f"{pkg}/{name} 越层依赖 {sibling}"
        facade_src = (api / pkg / "service.py").read_text()
        assert f"from app.api.{pkg}.service_" in facade_src, pkg
        assert "__all__" in facade_src, pkg

    # 不新增第三方运行时依赖：拆出模块的第三方导入必须已在 pyproject 声明。
    pyproject = tomllib.loads((REPO_ROOT / "backend" / "pyproject.toml").read_text())
    declared = {
        re.split(r"[<>=!\[;~ ]", dep, maxsplit=1)[0].strip().lower()
        for dep in pyproject["project"]["dependencies"]
    }
    allowed_roots = set(sys.stdlib_module_names) | {"app"} | declared
    for pkg in layout:
        for path in (api / pkg).glob("service*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    roots = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    roots = [node.module.split(".")[0]]
                else:
                    continue
                for root in roots:
                    assert root.lower() in allowed_roots, f"{path.name} 引入新依赖 {root}"


async def test_e4a_split_services_core_behavior_regression(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """E-4a 核心行为回归：拆分后工作流审批签发 grant、审计链 HMAC 衔接、
    会话网关未绑定策略时 fail-closed、会话失败日志 logger 名保持拆分前
    模块名（E-2c logger 字段不漂移），语义与拆分前一致。"""
    from app.api.audits.schemas import AuditEventCreate
    from app.api.audits.service import audit_service, verify_event_hash
    from app.api.sessions.service import PolicyDeniedError, SessionGatewayService
    from app.api.workflows.service import WorkflowService

    actor = {"id": "u1", "username": "alice", "tenant_id": "t-e4a", "permissions": []}
    approver = {
        "id": "u2",
        "username": "bob",
        "tenant_id": "t-e4a",
        "permissions": ["workflow:approve"],
    }
    service = WorkflowService()
    request = await service.create_request(
        actor=actor,
        asset_id="asset-1",
        account_id="root",
        protocol="ssh",
        action="connect",
        reason="e4a",
        requested_ttl_seconds=600,
        metadata={},
    )
    await service.submit_request(request.id, actor_id="u1", tenant_id="t-e4a")
    approved = await service.approve_request(
        request.id, actor=approver, decision_reason="ok", grant_ttl_seconds=600
    )
    assert approved.status.value == "approved"
    assert approved.grant_id
    grant = await service.get_grant(approved.grant_id, tenant_id="t-e4a")
    assert grant is not None and grant.status.value == "active"

    payload = AuditEventCreate(
        event_type="session.started",
        action="start_session",
        resource_type="asset",
        resource_id="asset-1",
    )
    first = await audit_service.create_event(payload, actor)
    second = await audit_service.create_event(payload, actor)
    assert second.sequence_number == first.sequence_number + 1
    assert second.previous_event_hash == first.event_hash
    assert verify_event_hash(first) and verify_event_hash(second)

    gateway = SessionGatewayService()
    try:
        await gateway.create_session(
            subject_id="u1",
            asset_id="asset-1",
            account_id="root",
            protocol="ssh",
            connection_token="raw-token",
        )
        raise AssertionError("未绑定策略客户端必须 fail-closed")
    except PolicyDeniedError as exc:
        assert exc.code == "POLICY_CLIENT_NOT_CONFIGURED"

    # P2 回归：连接失败路径的脱敏日志必须仍记在拆分前的 logger 名下。
    class _AllowPolicy:
        async def evaluate(self, request: dict) -> dict:
            return {"decision": "allow", "obligations": []}

    class _BrokenTokenStore:
        async def issue(self, token) -> None:
            raise ValueError("CONNECTION_TOKEN_STORE_NOT_CONFIGURED")

        async def consume(self, token_id, now) -> None:
            raise ValueError("CONNECTION_TOKEN_NOT_FOUND")

    failing = SessionGatewayService(policy_client=_AllowPolicy(), token_store=_BrokenTokenStore())
    with caplog.at_level(logging.ERROR, logger="app.api.sessions.service"):
        try:
            await failing.create_session(
                subject_id="u1",
                asset_id="asset-1",
                account_id="root",
                protocol="ssh",
                connection_token="raw-token",
            )
            raise AssertionError("令牌消费失败必须抛出原异常")
        except ValueError as exc:
            assert str(exc) == "CONNECTION_TOKEN_NOT_FOUND"
    assert any(record.name == "app.api.sessions.service" for record in caplog.records)
    assert not any(
        record.name == "app.api.sessions.service_helpers" for record in caplog.records
    )


def test_e4b_admin_wildcard_convergence_wired() -> None:
    """E-4b（Q-04/RBAC）：admin 通配符收敛到集中权限判定 + 显式权限名。

    结构化门禁：集中辅助模块存在并被守卫使用、app 内无散落 admin 通配字面量、
    system_admin 显式完整集合覆盖全部守卫权限、受限角色不扩张、scoped_select
    与旧 JWT 快照走显式作用域/兼容展开。反向注入（加回 admin 捷径/删集中模块/
    受限角色扩权）应失败。行为矩阵见 tests/rbac/test_admin_wildcard_convergence.py。
    """
    import ast

    from app.rbac import permissions as perm
    from app.rbac.constants import BUILTIN_ROLE_DEFINITIONS

    app_root = REPO_ROOT / "backend" / "app"

    # 集中辅助模块契约。
    assert perm.LEGACY_ADMIN_PERMISSION == "admin"
    assert isinstance(perm.SYSTEM_ADMIN_PERMISSIONS, frozenset)
    assert perm.SYSTEM_ADMIN_PERMISSIONS
    assert perm.LEGACY_ADMIN_PERMISSION not in perm.SYSTEM_ADMIN_PERMISSIONS
    for helper in (
        "has_permission",
        "has_any_permission",
        "require_permission_or_403",
        "require_any_permission_or_403",
        "expand_legacy_admin_permissions",
    ):
        assert callable(getattr(perm, helper)), helper
    expanded = set(perm.expand_legacy_admin_permissions([perm.LEGACY_ADMIN_PERMISSION]))
    assert expanded >= perm.SYSTEM_ADMIN_PERMISSIONS
    assert perm.LEGACY_ADMIN_PERMISSION in expanded
    # 兼容展开只对含 admin 的集合生效，受限集合原样。
    restricted = ("assets:read", "sessions:connect")
    assert tuple(sorted(perm.expand_legacy_admin_permissions(restricted))) == tuple(
        sorted(restricted)
    )

    # app 内除集中常量定义外不得出现裸 admin 字面量（散落通配捷径）。
    whitelist = {app_root / "rbac" / "permissions.py"}
    offenders: list[str] = []
    for path in app_root.rglob("*.py"):
        if "__pycache__" in path.parts or path in whitelist:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and node.value == perm.LEGACY_ADMIN_PERMISSION:
                offenders.append(f"{path.relative_to(app_root)}:{node.lineno}")
    assert not offenders, f"散落 admin 通配字面量: {offenders}"

    # system_admin 显式集合覆盖 app 内全部 domain:action 守卫权限名。
    non_permission = {"cas:user", "cas:authenticationSuccess"}
    referenced: set[str] = set()
    for path in app_root.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and ":" in node.value
                and node.value not in non_permission
            ):
                parts = node.value.split(":")
                if len(parts) == 2 and all(
                    p and p[0].islower() and p.replace("-", "").isalnum() for p in parts
                ):
                    referenced.add(node.value)
    assert referenced
    assert referenced <= set(perm.SYSTEM_ADMIN_PERMISSIONS), (
        f"system_admin 缺守卫权限: {sorted(referenced - set(perm.SYSTEM_ADMIN_PERMISSIONS))}"
    )

    # 内置 system_admin 定义含完整显式集合；受限角色不持 admin-only 权限、不含 admin。
    admin_only = {
        "governance:manage",
        "users:manage",
        "sessions:revoke",
        "sessions:manage",
        "security-keys:manage",
        "auth-providers:manage",
        "vault:break-glass",
        perm.SCOPE_TENANT_WIDE_PERMISSION,
    }
    sys_perms = set(BUILTIN_ROLE_DEFINITIONS["system_admin"]["permissions"])
    assert sys_perms >= perm.SYSTEM_ADMIN_PERMISSIONS
    for key in ("org_admin", "auditor", "user"):
        role_perms = set(BUILTIN_ROLE_DEFINITIONS[key]["permissions"])
        assert perm.LEGACY_ADMIN_PERMISSION not in role_perms
        assert not (role_perms & admin_only), key

    # 守卫确实委托集中辅助（抽样代表性文件），而非各自实现通配。
    for rel in (
        "api/governance.py",
        "api/rbac.py",
        "api/tenancy/routes.py",
        "api/oidc.py",
        "api/admin_users.py",
        "api/session_sharing.py",
        "api/workflows/routes.py",
        "vault/break_glass.py",
        "core/deps.py",
    ):
        src = (app_root / rel).read_text()
        assert "app.rbac.permissions" in src, rel

    # scoped_select 用显式作用域权限；认证边界对旧 JWT 快照做兼容展开。
    scope_src = (app_root / "tenancy" / "scope.py").read_text()
    assert "SCOPE_TENANT_WIDE_PERMISSION" in scope_src
    assert 'if "admin" in actor_scope.permissions' not in scope_src
    # 断言真实展开调用点（而非仅 import 字符串），删逻辑应失败。
    deps_src = (app_root / "core" / "deps.py").read_text()
    assert "permissions = list(expand_legacy_admin_permissions(permissions))" in deps_src
    resolver_src = (app_root / "rbac" / "resolver.py").read_text()
    assert "set(expand_legacy_admin_permissions(permissions))" in resolver_src


def test_e4c_rls_assessment_invariants() -> None:
    """E-4c（Q-04/多租户）：RLS 仅评估不实施的不变式 + ADR 表清单事实核对。

    结构化门禁：运行时/迁移链不得出现 RLS 实施 DDL/GUC 注入（本期仅评估）、
    迁移唯一 head 保持单一（Wave 5 Batch 3 后为 w5a1a2b3c4d5）、ADR 的有/无 tenant_id 表计数与名单和
    模型定义动态一致（不硬编码统计）。反向注入（迁移/运行时加 RLS、篡改表数）应失败。
    """
    app_root = REPO_ROOT / "backend" / "app"
    versions_dir = REPO_ROOT / "backend" / "alembic" / "versions"

    # 本期仅评估：运行时与迁移不得出现 RLS 实施痕迹。
    rls_tokens = (
        "ROW LEVEL SECURITY",
        "CREATE POLICY",
        "set_config(",
        "current_setting(",
    )
    for path in sorted(app_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        src = path.read_text()
        for token in rls_tokens:
            assert token not in src, f"运行时出现 RLS 实施痕迹 {token}: {path}"
    for path in sorted(versions_dir.glob("*.py")):
        src = path.read_text()
        for token in rls_tokens:
            assert token not in src, f"迁移出现 RLS DDL {token}: {path}"

    # 迁移唯一 head 不变（不新增迁移）。动态解析 revision 链，
    # 不依赖 down_revision 注解写法（含 tuple merge），不硬编码版本条数。
    revisions: set[str] = set()
    children: set[str] = set()
    for path in versions_dir.glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions, "未解析到任何 alembic revision"
    assert revisions - children == {"w5a1a2b3c4d5"}, "Wave 5 协作与 Windows 迁移必须是唯一 head"

    # ADR 表清单事实核对：动态解析模型 __tablename__ 与 tenant_id 列。
    models_dir = app_root / "models"
    with_tenant: set[str] = set()
    without_tenant: set[str] = set()
    for path in sorted(models_dir.glob("*.py")):
        text = path.read_text()
        for block in re.split(r"(?m)^class ", text)[1:]:
            name = re.search(r'__tablename__\s*=\s*"([^"]+)"', block)
            if not name:
                continue
            table = name.group(1)
            if re.search(r"(?m)^\s+tenant_id\s*:", block):
                with_tenant.add(table)
            else:
                without_tenant.add(table)
    total = len(with_tenant) + len(without_tenant)
    assert total and with_tenant and without_tenant

    adr = REPO_ROOT / "docs/architecture/14-postgres-rls-tenant-isolation-assessment.md"
    assert adr.is_file()
    adr_text = adr.read_text()
    assert f"共 {total} 张表" in adr_text, "ADR 表总数与模型不一致"
    assert f"{len(with_tenant)} 张带" in adr_text, "ADR 带 tenant_id 计数与模型不一致"
    assert f"{len(without_tenant)} 张不带" in adr_text, "ADR 无 tenant_id 计数与模型不一致"
    # 无 tenant_id 的表逐张在 ADR 名单中（分类处理依据）。
    for table in sorted(without_tenant):
        assert f"`{table}`" in adr_text, f"ADR 缺无 tenant_id 表 {table}"


def test_e5a_notification_template_and_report_invariants() -> None:
    """E-5a（#t75 模板/报表）：模板模型/迁移/渲染安全/投递接入/报表边界结构化门禁。

    反向注入（删模型/删迁移/去白名单校验/去投递接入/抬 limit 上限/改旧列表排序）应失败。
    不硬编码统计条数与临时审核措辞。
    """
    app_root = REPO_ROOT / "backend" / "app"

    # 模型：租户列 + 租户内名称唯一约束；导出与路由接线。
    model = (app_root / "models" / "webhook.py").read_text()
    assert "class NotificationTemplate(Base):" in model
    assert '__tablename__ = "notification_templates"' in model
    assert 'UniqueConstraint("tenant_id", "name", name="uq_notification_templates_tenant_name")' in model
    assert "ix_notification_deliveries_tenant_created" in model
    assert "NotificationTemplate" in (app_root / "models" / "__init__.py").read_text()
    main_src = (app_root / "main.py").read_text()
    assert "notification_templates" in main_src
    assert "app.include_router(notification_templates.router" in main_src

    # 迁移：接在 c6v1 后，建表/唯一约束/租户索引/复合索引；唯一 head 动态解析。
    versions = list((REPO_ROOT / "backend/alembic/versions").glob("*e5a1a2b3c4d5*.py"))
    assert len(versions) == 1
    migration = versions[0].read_text()
    assert 'down_revision: str | None = "c6v1a2b3c4d5"' in migration
    assert "notification_templates" in migration
    assert "uq_notification_templates_tenant_name" in migration
    assert "ix_notification_deliveries_tenant_created" in migration
    revisions: set[str] = set()
    children: set[str] = set()
    for path in (REPO_ROOT / "backend/alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions - children == {"w5a1a2b3c4d5"}
    script = (REPO_ROOT / "scripts/check-migrations.sh").read_text()
    assert "notification_templates" in script
    assert "uq_notification_templates_tenant_name" in script
    assert "ix_notification_deliveries_tenant_created" in script

    # 渲染安全：白名单常量、引擎定界符拒绝、长度上限；无表达式执行/模板引擎依赖。
    render_src = (app_root / "services" / "notification_templates.py").read_text()
    assert "TEMPLATE_VARIABLES" in render_src
    for variable in ("event_type", "tenant_id", "resource_name", "resource_id", "actor_username"):
        assert f'"{variable}"' in render_src, variable
    assert "NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER" in render_src
    assert "TEMPLATE_TITLE_MAX_LENGTH" in render_src and "TEMPLATE_BODY_MAX_LENGTH" in render_src
    assert "{%" in render_src and "{#" in render_src  # 引擎定界符显式拒绝
    for forbidden in ("eval(", "exec(", "jinja", "__import__", "Template("):
        assert forbidden not in render_src, forbidden
    assert "redact_notification_payload" in render_src
    render_body = render_src.split("def render_template_content(", 1)[1].split("\ndef ", 1)[0]
    assert "validate_template_content(" in render_body, "渲染期必须复校验占位符"

    # API：显式权限 + scoped_select 租户隔离 + 稳定错误码；不用 admin 通配。
    api_src = (app_root / "api" / "notification_templates.py").read_text()
    assert 'require_permission_or_403(user, "notifications:read")' in api_src
    assert 'require_permission_or_403(user, "notifications:write")' in api_src
    assert "scoped_select(NotificationTemplate" in api_src
    assert "NOTIFICATION_TEMPLATE_NOT_FOUND" in api_src
    assert "NOTIFICATION_TEMPLATE_NAME_CONFLICT" in api_src
    assert '"admin"' not in api_src

    # 投递路径接入：fanout 与直接入队都经模板应用；渠道层消费渲染结果。
    fanout_src = (app_root / "services" / "notification_fanout.py").read_text()
    assert "apply_notification_template(" in fanout_src
    deliveries_src = (app_root / "api" / "notification_deliveries.py").read_text()
    assert "apply_notification_template(" in deliveries_src
    channels_src = (app_root / "services" / "notification_channels.py").read_text()
    assert "rendered_template_from_payload(payload)" in channels_src

    # 报表：筛选参数上限/时间窗口校验/稳定码；旧列表契约（id 升序 items/total）保持。
    assert 'le=200' in deliveries_src
    assert "NOTIFICATION_REPORT_INVALID_TIME_WINDOW" in deliveries_src
    assert "NotificationDeliveryReportResponse" in deliveries_src
    assert "status_counts" in deliveries_src and "attempts_distribution" in deliveries_src
    assert "recent_failures" in deliveries_src
    legacy_list = deliveries_src.split("async def list_notification_deliveries(", 1)[1].split(
        "\n@router", 1
    )[0]
    assert ".order_by(NotificationDelivery.id)" in legacy_list
    assert "NotificationDeliveryListResponse(items=items, total=len(items))" in legacy_list

    # 前端：模板/报表面板存在并按通知权限接入设置页；不新增运行时依赖。
    settings = REPO_ROOT / "frontend" / "src" / "pages" / "SettingsPage.tsx"
    settings_src = settings.read_text()
    assert "NotificationTemplatePanel" in settings_src
    assert "NotificationDeliveryReportPanel" in settings_src
    assert "showSubscriptions ? <NotificationTemplatePanel" in settings_src
    assert "showSubscriptions ? <NotificationDeliveryReportPanel" in settings_src
    for panel in ("NotificationTemplatePanel.tsx", "NotificationDeliveryReportPanel.tsx"):
        assert (settings.parent / "settings" / panel).is_file(), panel
    package = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())
    assert "jinja" not in json.dumps(package)


def test_e5b_sql_report_invariants() -> None:
    """E-5b（自定义 SQL 报表）：守卫白名单/租户强制/只读执行/模型迁移/API 权限/前端接线门禁。

    反向注入（删白名单校验/去租户强制/抬行数上限/去运行期复校验/删迁移/改权限/去前端面板）应失败。
    不硬编码统计条数与临时审核措辞。
    """
    app_root = REPO_ROOT / "backend" / "app"

    # 守卫：白名单表列、聚合函数、稳定码、长度/行数上限、租户强制、只读事务/超时；无代码执行/新依赖。
    guard = (app_root / "services" / "sql_report_guard.py").read_text()
    for table in ("assets", "accounts", "sessions", "audit_events"):
        assert f'"{table}"' in guard, table
    assert "SQL_TABLE_COLUMNS" in guard
    assert "SQL_AGGREGATE_FUNCTIONS" in guard
    for func in ("COUNT", "SUM", "MIN", "MAX", "AVG"):
        assert f'"{func}"' in guard, func
    for code in (
        "SQL_REPORT_INVALID",
        "SQL_REPORT_FORBIDDEN",
        "SQL_REPORT_TIMEOUT",
        "SQL_REPORT_FAILED",
    ):
        assert code in guard, code
    assert "SQL_MAX_ROWS" in guard and "SQL_MAX_LENGTH" in guard
    assert "is_tenant_guard" in guard
    assert "tenant_id = :tenant_id" in guard or 'left.name == "tenant_id"' in guard
    assert "SET LOCAL transaction_read_only = on" in guard
    assert "statement_timeout" in guard
    assert "bindparams(tenant_id=tenant_id)" in guard
    assert "fetchmany(SQL_MAX_ROWS + 1)" in guard
    for forbidden in ("eval(", "exec(", "__import__", "pg_sleep"):
        assert forbidden not in guard, forbidden
    # 敏感列不得进入白名单（按完整列名 token 核对，credential_type 等非敏感列允许）。
    whitelist_block = guard.split("SQL_TABLE_COLUMNS", 1)[1].split("SQL_AGGREGATE_FUNCTIONS", 1)[0]
    for sensitive in ('"credential"', '"secret_id"', '"password_hash"', '"totp_secret"', '"event_metadata"', '"username"', '"message"', '"connection_url"'):
        assert sensitive not in whitelist_block, sensitive

    # P1-1 行为门禁：裸 */别名.*/混列必须拒绝（防绕过列白名单返回敏感列），COUNT(*) 仍允许，
    # 渲染永不输出 select star。直接加载守卫模块行为核对，反向注入复活 star 应失败。
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "sql_report_guard_gate", app_root / "services" / "sql_report_guard.py"
    )
    assert spec is not None and spec.loader is not None
    guard_mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = guard_mod
    spec.loader.exec_module(guard_mod)
    for table in ("assets", "accounts", "sessions", "audit_events"):
        with pytest.raises(guard_mod.SqlReportError):
            guard_mod.validate_sql_report(f"SELECT * FROM {table} WHERE tenant_id = :tenant_id")
    for star_sql in (
        "SELECT a.* FROM assets a WHERE a.tenant_id = :tenant_id",
        "SELECT *, name FROM assets WHERE tenant_id = :tenant_id",
    ):
        with pytest.raises(guard_mod.SqlReportError):
            guard_mod.validate_sql_report(star_sql)
    count_plan = guard_mod.validate_sql_report(
        "SELECT COUNT(*) FROM assets WHERE tenant_id = :tenant_id"
    )
    assert "COUNT(*)" in count_plan.sql
    assert "SELECT *" not in count_plan.sql

    # 模型：sql_text 可空列；迁移接在 e5a1 后增列；唯一 head 动态解析。
    model = (app_root / "models" / "governance.py").read_text()
    assert "sql_text: Mapped[str | None]" in model
    versions = list((REPO_ROOT / "backend/alembic/versions").glob("*e5b1a2b3c4d5*.py"))
    assert len(versions) == 1
    migration = versions[0].read_text()
    assert 'down_revision: str | None = "e5a1a2b3c4d5"' in migration
    assert "sql_text" in migration
    assert "report_definitions" in migration
    revisions: set[str] = set()
    children: set[str] = set()
    for path in (REPO_ROOT / "backend/alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions - children == {"w5a1a2b3c4d5"}
    script = (REPO_ROOT / "scripts/check-migrations.sh").read_text()
    assert "sql_text" in script and "report_definitions" in script

    # API：显式权限 + scoped_select 租户隔离 + 稳定码 + 运行期复校验；不用 admin 通配。
    api_src = (app_root / "api" / "governance.py").read_text()
    assert "execute_sql_report" in api_src and "validate_sql_report" in api_src
    assert "SQL_REPORT_NAME_CONFLICT" in api_src and "REPORT_NOT_SQL" in api_src
    assert "scoped_select(ReportDefinition" in api_src
    assert 'require_permission_or_403' in api_src
    assert '_require(user, "audit:write")' in api_src
    assert "async def update_sql_report(" in api_src and "async def delete_sql_report(" in api_src
    run_block = api_src.split("async def run_report(", 1)[1].split("\n@router", 1)[0]
    assert "execute_sql_report(" in run_block, "运行期必须复校验并执行 stored SQL"
    assert "saved.sql_text is not None" in run_block
    # 新建/更新/删除端点不得用 admin 通配。
    for func in ("create_sql_report", "update_sql_report", "delete_sql_report"):
        body = api_src.split(f"async def {func}(", 1)[1].split("\n@router", 1)[0].split("\nasync def ", 1)[0]
        assert '"admin"' not in body, func

    # 前端：SQL 报表面板存在并按报表权限接入审计页；不新增运行时依赖。
    settings_dir = REPO_ROOT / "frontend" / "src" / "pages" / "settings"
    panel = settings_dir / "SqlReportPanel.tsx"
    assert panel.is_file()
    assert (settings_dir / "SqlReportPanel.test.tsx").is_file()
    permissions = (settings_dir / "permissions.ts").read_text()
    assert "canReadReports" in permissions and "canWriteReports" in permissions
    audits = (REPO_ROOT / "frontend" / "src" / "pages" / "audits" / "AuditReportsPage.tsx").read_text()
    assert "SqlReportPanel" in audits and "canReadReports" in audits and "canWriteReports" in audits
    package = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())
    assert "sqlparse" not in json.dumps(package)


def test_e5c_resource_label_invariants() -> None:
    """E-5c（更多资源类型标签）：白名单类型/作用域校验/稳定码/权限/兼容/无新迁移/前端接线门禁。

    反向注入（删类型白名单/去 scoped_select/改权限/删通用接口/破坏旧资产接口/去前端绑定）应失败。
    不硬编码统计条数与临时审核措辞。
    """
    app_root = REPO_ROOT / "backend" / "app"
    api_src = (app_root / "api" / "governance.py").read_text()
    schemas = (app_root / "api" / "governance_schemas.py").read_text()

    # 类型白名单与稳定码。
    assert "_LABEL_RESOURCE_TYPES" in api_src
    for resource_type in ('"asset"', '"account"', '"session"'):
        assert resource_type in api_src, resource_type
    for code in (
        "LABEL_RESOURCE_TYPE_UNSUPPORTED",
        "LABEL_RESOURCE_ID_INVALID",
        "ASSET_NOT_FOUND",
        "ACCOUNT_NOT_FOUND",
        "SESSION_NOT_FOUND",
    ):
        assert code in api_src, code
    # 作用域校验：三类资源均经 scoped_select。
    assert "scoped_select(model, actor_scope)" in api_src
    assert "from app.models.account import Account" in api_src
    assert "from app.models.session import SessionModel" in api_src
    # 通用绑定接口存在且按类型替换；权限沿用 assets:write，不用 admin 通配。
    assert "async def replace_label_resource_bindings(" in api_src
    assert '/labels/{label_id}/bindings/{resource_type}' in api_src
    bind_block = api_src.split("async def replace_label_resource_bindings(", 1)[1].split("\n@router", 1)[0]
    assert '_require(user, "assets:write")' in bind_block
    assert '"admin"' not in bind_block
    assert "_LABEL_RESOURCE_TYPES" in bind_block
    # 旧资产接口契约保持。
    assert "async def replace_label_assets(" in api_src
    assert '/labels/{label_id}/assets' in api_src
    # 统一 bindings 响应字段与旧 asset_ids 兼容。
    assert "class LabelBinding(BaseModel)" in schemas
    assert "resource_type: str" in schemas and "resource_id: str" in schemas
    assert "bindings: list[LabelBinding]" in schemas
    assert "asset_ids: list[int]" in schemas
    assert "class LabelResourceBindingUpdate(BaseModel)" in schemas

    # E-5c 本身不新增迁移（绑定表已通用）；唯一 head 动态解析，Wave 5 Batch 3 后为 w5a1a2b3c4d5。
    model = (app_root / "models" / "governance.py").read_text()
    assert "resource_type: Mapped[str]" in model and "resource_id: Mapped[str]" in model
    revisions: set[str] = set()
    children: set[str] = set()
    for path in (REPO_ROOT / "backend/alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions - children == {"w5a1a2b3c4d5"}, "Wave 5 协作与 Windows 迁移必须是唯一 head"

    # 路由登记：通用绑定写路由走写库依赖。
    routing = (REPO_ROOT / "backend" / "tests" / "test_database_routing.py").read_text()
    assert '("PUT", "/governance/labels/{label_id}/bindings/{resource_type}")' in routing

    # 前端：标签面板支持按资源类型维护绑定，测试存在，不新增运行时依赖。
    settings_dir = REPO_ROOT / "frontend" / "src" / "pages" / "settings"
    panel = (settings_dir / "GovernancePanels.tsx").read_text()
    assert "value={bindingType}" in panel
    selector = panel.split("value={bindingType}", 1)[1].split("/>", 1)[0]
    assert "changeBindingType(" in selector
    assert set(re.findall(r"value: '(\w+)'", selector)) == {"asset", "account", "session"}
    assert "labelIdsForType(bindingLabel, type)" in panel
    assert "b.resource_type === type" in panel
    assert "if (bindingType === 'asset')" in panel
    label_path = "/api/v1/governance/labels/${bindingLabel.id}"
    assert label_path + "/assets" in panel and "asset_ids: assetIds" in panel
    assert label_path + "/bindings/${bindingType}" in panel and "resource_ids: bindingIds" in panel
    assert (settings_dir / "GovernancePanels.test.tsx").is_file()
    package = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())
    for forbidden in ("tag-input", "react-tags", "downshift"):
        assert forbidden not in json.dumps(package), forbidden


def test_e5d_organization_switch_invariants() -> None:
    """E-5d（组织切换）：可访问集合/激活组织解析/权限解析接入/JWT 与 API Key 语义/
    统一 404/perm_ver 递增/审计/读写路由/前端切换器/迁移与唯一 head 门禁。

    反向注入（删接口/去 perm_ver 递增/信任 JWT 组织/跨租户不统一 404/绕过
    current_login_user/去审计/前端去切换器/去文档小节）应失败。不硬编码统计条数与临时审核措辞。
    """
    app_root = REPO_ROOT / "backend" / "app"

    # 模型：users.active_organization_id 可空列；迁移接在 e5b1 后增列；唯一 head 动态解析。
    model = (app_root / "models" / "user.py").read_text()
    assert "active_organization_id: Mapped[str | None]" in model
    versions = list((REPO_ROOT / "backend/alembic/versions").glob("*e5d1a2b3c4d5*.py"))
    assert len(versions) == 1
    migration = versions[0].read_text()
    assert 'down_revision: str | None = "e5b1a2b3c4d5"' in migration
    assert "active_organization_id" in migration and "users" in migration
    revisions: set[str] = set()
    children: set[str] = set()
    for path in (REPO_ROOT / "backend/alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r"^revision\b[^=\n]*=\s*['\"]([^'\"]+)['\"]", text, re.M)
        down = re.search(r"^down_revision\b[^=\n]*=\s*(.+)$", text, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            children.update(re.findall(r"['\"]([^'\"]+)['\"]", down.group(1)))
    assert revisions - children == {"w5a1a2b3c4d5"}

    # 组织上下文服务：可访问集合（active/同租户/组织绑定/system_admin/superuser）与激活组织解析。
    service = (app_root / "services" / "organization_context.py").read_text()
    assert "async def resolve_organization_context(" in service
    assert "def rbac_scope_from_user(" in service
    assert 'Organization.status == "active"' in service
    assert "SCOPE_ORGANIZATION" in service and "SCOPE_SYSTEM" in service
    assert 'builtin_key == "system_admin"' in service
    assert "is_superuser" in service
    assert "active_organization_id" in service

    # 认证边界：JWT 与 API Key 都从库解析组织上下文，不信任 JWT 组织声明；
    # 存在激活组织时重解析，user dict 注入 active_organization_id。
    deps = (app_root / "core" / "deps.py").read_text()
    assert "resolve_organization_context" in deps and "rbac_scope_from_user" in deps
    jwt_block = deps.split("async def _jwt_user(", 1)[1].split("\nasync def ", 1)[0]
    assert "resolve_organization_context" in jwt_block
    assert "org_context.active_organization_id is not None" in jwt_block
    assert '"active_organization_id": org_context.active_organization_id' in jwt_block
    # 数据作用域组织来自 DB 上下文，绝不采纳 JWT 组织声明（防伪造越权）。
    assert '"organization_id": org_context.organization_id' in jwt_block
    assert 'payload.get("organization_id")' not in jwt_block
    assert 'payload.get("active_organization_id")' not in jwt_block
    # P2-1：org_ctx 快照标记与 DB 有效激活组织一致性比较，回退 null 也强制重解析。
    assert 'payload.get("org_ctx") != org_context.active_organization_id' in jwt_block
    # P3-A：缺 org_ctx 声明的升级前旧令牌一律重解析（不信任任何 JWT 组织声明）。
    assert '"org_ctx" not in payload' in jwt_block
    api_key_block = deps.split("async def _api_key_user(", 1)[1].split("\ndef ", 1)[0]
    assert "resolve_organization_context" in api_key_block
    assert '"active_organization_id": org_context.active_organization_id' in api_key_block

    # 登录/refresh 签发按激活组织解析。
    auth_src = (app_root / "api" / "auth.py").read_text()
    token_block = auth_src.split("async def _token_data_for_user(", 1)[1]
    assert "resolve_organization_context" in token_block
    assert "rbac_scope_from_user" in token_block
    # 签发组织快照标记 org_ctx（仅一致性比较，非授权依据）。
    assert '"org_ctx": org_context.active_organization_id' in token_block
    # /auth/me 返回 active_organization_id 与 organizations。
    me_block = auth_src.split("async def get_me(", 1)[1].split("\n@router", 1)[0]
    assert "active_organization_id=" in me_block and "organizations=" in me_block
    me_schema = (app_root / "schemas" / "auth.py").read_text()
    assert "active_organization_id: str | None" in me_schema
    assert "organizations: list[UserMeOrganization]" in me_schema

    # /rbac/effective 按激活组织上下文解析。
    rbac_src = (app_root / "api" / "rbac.py").read_text()
    effective_block = rbac_src.split("async def get_effective_rbac(", 1)[1].split("\n@router", 1)[0]
    assert "rbac_scope_from_user(user)" in effective_block

    # 接口：accessible GET 读库 + current_user；switch POST 写库 + current_login_user（拒 API Key）；
    # 统一 404 ORGANIZATION_NOT_FOUND（不用 403 区分跨租户）；perm_ver 递增 + 审计。
    tenancy = (app_root / "api" / "tenancy" / "routes.py").read_text()
    assert "async def list_accessible_organizations(" in tenancy
    assert '/organizations/accessible' in tenancy
    accessible_block = tenancy.split("async def list_accessible_organizations(", 1)[1].split("\n@router", 1)[0]
    assert "get_read_db" in accessible_block and "current_user" in accessible_block
    assert "async def switch_active_organization(" in tenancy
    assert '/active-organization' in tenancy
    switch_block = tenancy.split("async def switch_active_organization(", 1)[1].split("\nasync def ", 1)[0]
    assert "get_db" in switch_block and "current_login_user" in switch_block
    assert "current_user" not in switch_block.replace("current_login_user", "")
    assert switch_block.count('detail="ORGANIZATION_NOT_FOUND"') >= 1
    # 跨租户/不可访问统一 404，不在切换体内用 403 区分（API Key 403 由 current_login_user 依赖产生）。
    assert "status_code=403" not in switch_block and "HTTP_403" not in switch_block
    assert "bump_permissions_version" in switch_block
    assert "record_typed_event" in switch_block
    assert "tenancy.organization.switched" in switch_block
    assert "from_organization_id" in switch_block and "to_organization_id" in switch_block
    assert "await db.commit()" in switch_block

    # 路由登记：accessible GET 读路由、switch POST 写路由。
    routing = (REPO_ROOT / "backend" / "tests" / "test_database_routing.py").read_text()
    assert '("GET", "/tenancy/organizations/accessible")' in routing
    assert '("POST", "/tenancy/active-organization")' in routing

    # 前端：组织切换器存在并接入 AppShell（以激活组织为 key 重挂载），AuthContext 提供切换方法，
    # 组件测试存在，不新增运行时依赖。
    components = REPO_ROOT / "frontend" / "src" / "components"
    switcher = (components / "OrganizationSwitcher.tsx").read_text()
    assert "aria-label={t('nav.org.switch')}" in switcher
    assert "'nav.org.switch': \"切换当前组织\"" in (components.parent / "i18n/locales/zh-CN/nav.ts").read_text()
    assert 'role="alert"' in switcher and 'role="status"' in switcher
    assert "switchOrganization(value)" in switcher
    assert "user?.organizations" in switcher and "user?.active_organization_id" in switcher
    assert (components / "OrganizationSwitcher.test.tsx").is_file()
    shell = (components / "AppShell.tsx").read_text()
    assert "<Topbar " in shell and "<Sidebar " in shell
    assert "{!onOpen && <OrganizationSwitcher />}" in (components / "shell/Topbar.tsx").read_text()
    assert "{!onToggle && <OrganizationSwitcher />}" in (components / "shell/Sidebar.tsx").read_text()
    assert "<Outlet key={user.active_organization_id ?? 'no-org'}" in shell
    auth_context = (REPO_ROOT / "frontend" / "src" / "auth" / "AuthContext.tsx").read_text()
    switch = auth_context.split("const switchOrganization = useCallback(", 1)[1].split("\n  );", 1)[0]
    assert re.search(
        r"await api\.post\('/api/v1/tenancy/active-organization', \{ organization_id: organizationId \}\);"
        r"\s*const currentUser = await api\.get<UserMe>\('/api/v1/auth/me'\);\s*setUser\(currentUser\)",
        switch,
    )
    assert "active_organization_id" in auth_context
    package = json.loads((REPO_ROOT / "frontend" / "package.json").read_text())
    for forbidden in ("org-switch", "react-org", "downshift"):
        assert forbidden not in json.dumps(package), forbidden


def test_e6b_opensource_license_and_commercial_removal_invariants() -> None:
    """E-6b（产品负责人 2026-12-18 书面决策）：根 LICENSE 为 Apache-2.0 完整文本、NOTICE 存在、
    包元数据 license 与仓库一致、商业授权后端/前端/配置/权限/迁移彻底移除、OpenAPI 无 license 契约、
    许可页记录决策与未完成法务事项、交付看板双口径不回退、README/index/build-docs-site wiring、
    roadmap E-6b 状态。结构化断言，不锁临时审核措辞。反向注入（残留 license 代码/配置/权限/
    契约、删 NOTICE/免责声明、虚报法务已完成、删现场未验收口径、漏 cp 行）应失败。"""
    license_text = (REPO_ROOT / "LICENSE").read_text()
    notice_text = (REPO_ROOT / "NOTICE").read_text()
    readme = (REPO_ROOT / "README.md").read_text()
    license_page = (REPO_ROOT / "docs/site/license-compliance.md").read_text()
    delivery_page = (REPO_ROOT / "docs/site/delivery-status.md").read_text()

    # 根 LICENSE 为 Apache-2.0 完整标准文本（标题/版本日期/条款/附录齐全），GPLv3 不再残留。
    for token in (
        "Apache License",
        "Version 2.0, January 2004",
        "TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION",
        "Grant of Copyright License",
        "Grant of Patent License",
        "Redistribution",
        "Disclaimer of Warranty",
        "Limitation of Liability",
        "END OF TERMS AND CONDITIONS",
        "APPENDIX: How to apply the Apache License to your work.",
    ):
        assert token in license_text, f"根 LICENSE 缺少 Apache-2.0 组成部分 {token}"
    assert "GNU GENERAL PUBLIC LICENSE" not in license_text

    # NOTICE 存在且含项目名与许可说明。
    assert "JanusGate" in notice_text
    assert "Apache" in notice_text

    # README License 与 LICENSE 一致：Apache-2.0/E-6/决策日期/不构成法律意见/链接许可页。
    license_section = readme.split("## License", 1)[1].split("\n## ", 1)[0]
    assert "Apache License 2.0" in license_section
    assert "E-6" in license_section
    assert "2026-12-18" in license_section
    assert "不构成法律意见" in license_section
    assert "docs/site/license-compliance.md" in license_section

    # README 文档导航：两页链接必须在导航小节。
    docs_nav = readme.split("## 文档", 1)[1].split("\n## ", 1)[0]
    assert "[交付状态看板](docs/site/delivery-status.md)" in docs_nav
    assert "[许可合规与待决策事项](docs/site/license-compliance.md)" in docs_nav

    # 包元数据 license 与仓库 Apache-2.0 一致（Helm 无标准字段，按 annotations 惯例）。
    pyproject = tomllib.loads((REPO_ROOT / "backend/pyproject.toml").read_text())
    package = json.loads((REPO_ROOT / "frontend/package.json").read_text())
    chart = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/Chart.yaml").read_text())
    assert pyproject["project"]["license"] == "Apache-2.0"
    assert package["license"] == "Apache-2.0"
    assert chart.get("annotations", {}).get("license") == "Apache-2.0"
    # 许可页不得再把已声明 license 的包元数据写成缺口。
    gap_lines = [line for line in license_page.splitlines() if "未声明 license 字段" in line]
    for name in ("pyproject.toml", "package.json", "Chart.yaml"):
        assert not any(name in line for line in gap_lines), f"{name} 已声明 license 但仍被写成缺口"
    assert "NOTICE" in license_page and "SPDX" in license_page

    # 商业授权后端彻底移除：模块/路由/模型文件不存在，配置/权限/注册无残留。
    app_root = REPO_ROOT / "backend" / "app"
    for rel in ("core/license.py", "api/admin.py", "models/admin.py"):
        assert not (app_root / rel).exists(), f"商业授权模块残留: {rel}"
    config_src = (app_root / "core/config.py").read_text()
    assert "JANUSGATE_EDITION" not in config_src
    assert "JANUSGATE_LICENSE" not in config_src
    perm_src = (app_root / "rbac/permissions.py").read_text()
    assert "license:manage" not in perm_src
    main_src = (app_root / "main.py").read_text()
    assert "app.include_router(admin.router" not in main_src
    models_init = (app_root / "models/__init__.py").read_text()
    assert "LicenseConfigurationModel" not in models_init
    env_example = (REPO_ROOT / ".env.example").read_text()
    assert "JANUSGATE_EDITION" not in env_example
    assert "JANUSGATE_LICENSE" not in env_example

    # 删表迁移存在且接在 e5d1 后；模型元数据不再含 license_configurations。
    versions = list((REPO_ROOT / "backend/alembic/versions").glob("*e6b1a2b3c4d5*.py"))
    assert len(versions) == 1
    migration = versions[0].read_text()
    assert 'down_revision: str | None = "e5d1a2b3c4d5"' in migration
    assert 'op.drop_table("license_configurations")' in migration

    # 前端商业授权卡片移除，Settings 不再渲染。
    frontend = REPO_ROOT / "frontend"
    assert not (frontend / "src/pages/settings/LicenseSummaryCard.tsx").exists()
    settings_page = (frontend / "src/pages/SettingsPage.tsx").read_text()
    assert "LicenseSummaryCard" not in settings_page

    # OpenAPI 契约无 license 路径/schema；许可端点不得复活。
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())
    assert "/api/v1/admin/license-summary" not in openapi["paths"]
    assert "/api/v1/admin/license-config" not in openapi["paths"]
    for schema in ("LicenseSummary", "LicenseConfigRequest"):
        assert schema not in openapi["components"]["schemas"]

    # 许可页：决策记录/免责声明/未完成法务事项，不得虚构法务已完成。
    assert "## 产品负责人书面决策（2026-12-18）" in license_page
    assert "不构成法律意见" in license_page
    assert "直接开源" in license_page and "双许可" in license_page
    assert "JANUSGATE_EDITION" in license_page
    assert "未完成" in license_page and "SBOM" in license_page
    for forbidden in ("法务已确认", "法务审查已完成", "法务审查已通过", "许可合规审查已完成"):
        assert forbidden not in license_page, forbidden

    # 禁止越权法律定案/商业授权定案宣称（README License 节与两个新页）。
    for doc_name, doc in (
        ("README License 节", license_section),
        ("license-compliance", license_page),
        ("delivery-status", delivery_page),
    ):
        for forbidden in (
            "商业授权已定案",
            "双许可已定案",
            "许可模式已定案",
            "商业授权已生效",
            "已转为商业许可",
            "已采用双许可",
            "许可定案已完成",
        ):
            assert forbidden not in doc, f"{doc_name} 出现越权定案措辞 {forbidden}"

    # 交付看板：双口径与现场未验收口径不得删除；不得虚报现场验收。
    assert "代码侧完成度" in delivery_page
    assert "现场验收" in delivery_page and "todo" in delivery_page
    assert "## 验证快照" in delivery_page
    assert "## 已知边界与现场未验收项" in delivery_page
    for forbidden in ("现场验收已通过", "现场验收已完成", "已全部交付"):
        assert forbidden not in delivery_page, f"交付看板虚报 {forbidden}"
    e6b_lines = [line for line in delivery_page.splitlines() if line.startswith("| E-6b")]
    assert e6b_lines, "交付看板缺少 E-6b 行"
    assert "已落地在工作区" in e6b_lines[0]
    assert "blocked" not in e6b_lines[0]

    # wiring：index 导航、cp 行与 manifest 页面集合动态一致。
    docs_index = (REPO_ROOT / "docs/site/index.md").read_text()
    assert "delivery-status.md" in docs_index
    assert "license-compliance.md" in docs_index
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("delivery-status.md", "license-compliance.md"):
        assert page in manifest_pages, page
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"
    actual_pages = {p.name for p in (REPO_ROOT / "docs/site").glob("*.md")}
    assert set(manifest_pages) == actual_pages, (
        f"manifest 与 docs/site 不一致: 多 {set(manifest_pages) - actual_pages} "
        f"缺 {actual_pages - set(manifest_pages)}"
    )
    # license 运营证据 fixture 与截图资产已移除，构建/截图脚本不得再引用。
    assert not (REPO_ROOT / "docs/site/fixtures/license-operations-evidence.json").exists()
    assert "license-operations-evidence" not in build_script
    screenshot_script = (REPO_ROOT / "scripts/phase5-docs-browser-screenshots-smoke.sh").read_text()
    assert "admin-settings-license-summary" not in screenshot_script

    # roadmap：§3.5 E-6a/E-6b 行、E-6b 状态已实现（工作区待审核）、§3.9 与第 68/69 条。
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    e6a_rows = [line for line in roadmap.splitlines() if line.startswith("| E-6a")]
    assert e6a_rows, "roadmap §3.5 缺少 E-6a 行"
    e6b_rows = [line for line in roadmap.splitlines() if line.startswith("| E-6b")]
    assert e6b_rows, "roadmap §3.5 缺少 E-6b 行"
    assert "Apache-2.0" in e6b_rows[0] and "已落地在工作区" in e6b_rows[0]
    # §5 系统配置行：License 不得再列为当前能力，必须含 E-6b 已下线标注（P2-1）。
    sysconfig_rows = [line for line in roadmap.splitlines() if line.startswith("| 系统配置 |")]
    assert sysconfig_rows, "roadmap §5 缺少系统配置行"
    capability_cell = sysconfig_rows[0].split("|")[2]
    assert "、License、" not in capability_cell, "§5 系统配置仍把 License 列为当前能力"
    assert not capability_cell.strip().startswith("环境变量、License"), (
        "§5 系统配置能力枚举仍以 License 开头"
    )
    assert "E-6b" in capability_cell and "已下线" in capability_cell, (
        "§5 系统配置行缺少 E-6b License 已下线标注"
    )
    assert "### 3.9" in roadmap
    item68 = [line for line in roadmap.splitlines() if line.startswith("68. ")]
    assert item68, "roadmap 第 4 节缺少第 68 条"
    assert "E-6a" in item68[0]
    item69 = [line for line in roadmap.splitlines() if line.startswith("69. ")]
    assert item69, "roadmap 第 4 节缺少第 69 条"
    assert "E-6b" in item69[0] and "Apache-2.0" in item69[0]


def test_real_targets_cannot_silently_disappear():
    jobs = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    job = jobs["real-target-integration"]
    assert "real-target-integration" in jobs["docker-image"]["needs"]
    for flag in ("JANUSGATE_REQUIRE_REAL_SSH", "JANUSGATE_REQUIRE_REAL_IDP", "PYTHONFAULTHANDLER"):
        assert job["env"][flag] == "1"
    steps = "\n".join(step.get("run", "") for step in job["steps"])
    assert "--junitxml=real-targets.xml" in steps
    assert "ci-real-targets-gate.py real-targets.xml real-targets.log" in steps
    assert "openssh-target keycloak-idp" in steps
    target = REPO_ROOT / "backend/tests/e2e_targets/openssh"
    assert all("PS1" not in file.read_text() for file in target.iterdir() if file.is_file())

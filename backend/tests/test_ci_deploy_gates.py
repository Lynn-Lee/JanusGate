from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_ci_runs_phase3_deploy_smoke_gates() -> None:
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()

    assert "docker compose config" in workflow
    assert "scripts/phase3-compose-health-smoke.sh" in workflow
    assert "helm template" in workflow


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
    assert "replicaCount: 2" in values_ha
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

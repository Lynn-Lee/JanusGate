#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

require_file_text() {
  local file="$1"
  local needle="$2"
  local description="$3"

  if ! grep -Fq "$needle" "$file"; then
    printf 'missing %s in %s\n' "$description" "$file" >&2
    exit 1
  fi
}

compose_file="$repo_root/docker-compose.yml"
helm_values="$repo_root/deploy/helm/janusgate/values.yaml"
helm_deployment="$repo_root/deploy/helm/janusgate/templates/deployment.yaml"
metrics_test="$repo_root/backend/tests/test_observability_metrics.py"
alert_rules="$repo_root/deploy/monitoring/phase5-runtime-alerts.yaml"
alertmanager_config="$repo_root/deploy/monitoring/phase5-alertmanager.yaml"
prometheus_config="$repo_root/deploy/monitoring/phase5-prometheus.yaml"
runtime_alert_evidence="$repo_root/docs/site/fixtures/runtime-alert-evidence.json"

require_file_text "$compose_file" "read_only: true" "Compose read-only backend filesystem"
require_file_text "$compose_file" "no-new-privileges:true" "Compose no-new-privileges runtime guard"
require_file_text "$compose_file" "tmpfs:" "Compose writable tmpfs for read-only runtime"

require_file_text "$helm_values" "runAsNonRoot: true" "Helm non-root pod security context"
require_file_text "$helm_values" "allowPrivilegeEscalation: false" "Helm privilege escalation guard"
require_file_text "$helm_values" "readOnlyRootFilesystem: true" "Helm read-only root filesystem"
require_file_text "$helm_values" "drop:
      - ALL" "Helm dropped Linux capabilities"
require_file_text "$helm_deployment" "mountPath: /tmp" "Helm writable /tmp volume mount"

require_file_text "$metrics_test" 'client.get("/metrics")' "GET /metrics runtime metrics endpoint regression"
require_file_text "$metrics_test" "janusgate_http_requests_total" "Prometheus request counter regression"
require_file_text "$metrics_test" "janusgate_http_request_duration_seconds" "Prometheus latency histogram regression"

require_file_text "$alert_rules" "JanusGateRuntimeHigh5xxRate" "runtime high 5xx alert rule"
require_file_text "$alert_rules" "JanusGateRuntimeHighP95Latency" "runtime p95 latency alert rule"
require_file_text "$alert_rules" "JanusGateRuntimeMetricsEndpointMissing" "runtime metrics missing alert rule"
require_file_text "$alert_rules" "janusgate_http_requests_total" "runtime alert request metric"
require_file_text "$alert_rules" "janusgate_http_request_duration_seconds_bucket" "runtime alert latency metric"

require_file_text "$prometheus_config" "phase5-runtime-alerts.yaml" "Prometheus rule_files wiring to Phase 5 runtime alerts"
require_file_text "$prometheus_config" "alerting:" "Prometheus alerting handoff"
require_file_text "$prometheus_config" "alertmanagers:" "Prometheus Alertmanager targets"
require_file_text "$prometheus_config" "alertmanager:9093" "Prometheus Alertmanager static target"

require_file_text "$alertmanager_config" "janusgate-incident" "Alertmanager JanusGate incident receiver"
require_file_text "$alertmanager_config" 'phase="phase5"' "Alertmanager phase5 route matcher"
require_file_text "$alertmanager_config" 'component="janusgate-backend"' "Alertmanager component route matcher"
require_file_text "$alertmanager_config" "JanusGateRuntimeHigh5xxRate" "Alertmanager firable 5xx route"
require_file_text "$alertmanager_config" "JanusGateRuntimeMetricsEndpointMissing" "Alertmanager firable metrics-missing route"
require_file_text "$alertmanager_config" "credentials_file" "Alertmanager receiver token credentials_file boundary"

require_file_text "$runtime_alert_evidence" "janusgate.docs.runtime-alert-evidence.v1" "runtime alert evidence schema"
require_file_text "$runtime_alert_evidence" "deploy/monitoring/phase5-runtime-alerts.yaml" "runtime alert rule source"
require_file_text "$runtime_alert_evidence" "deploy/monitoring/phase5-alertmanager.yaml" "Alertmanager route config source"
require_file_text "$runtime_alert_evidence" "deploy/monitoring/phase5-prometheus.yaml" "Prometheus Alertmanager handoff source"
require_file_text "$runtime_alert_evidence" "promtool check rules" "runtime alert rule validation record"
require_file_text "$runtime_alert_evidence" "alertmanager_route_drill" "Alertmanager route drill evidence"
require_file_text "$runtime_alert_evidence" "studio_redacted_controlled_fire" "controlled firable redacted notification record"
require_file_text "$runtime_alert_evidence" "receiver token" "runtime alert receiver token redaction boundary"
require_file_text "$runtime_alert_evidence" "Alertmanager webhook payload" "runtime alert webhook payload redaction boundary"
require_file_text "$runtime_alert_evidence" "notification_delivery_result" "controlled fire notification delivery record field"
require_file_text "$runtime_alert_evidence" "field_blocker" "Alertmanager field drill blocker record"

printf 'Phase 5 runtime monitoring smoke passed\n'

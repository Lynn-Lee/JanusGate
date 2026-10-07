#!/usr/bin/env bash
# Phase 5 #t57 release upgrade + destructive-migration rollback drill.
#
# Offline / no-cluster path: version gate via release-readiness smoke, then
# emit FIELD BLOCKER (Studio lock only; keep 代码已合入，现场未验收).
# Live path (kubectl context + JANUSGATE_RELEASE_DRILL_LIVE=1): record pre
# version/health, helm upgrade, post health, optional destructive migration
# note, helm rollback, restored health.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

namespace="${JANUSGATE_RELEASE_NAMESPACE:-janusgate}"
release="${JANUSGATE_RELEASE_NAME:-janusgate}"
chart_path="${JANUSGATE_RELEASE_CHART:-deploy/helm/janusgate}"
local_port="${JANUSGATE_RELEASE_LOCAL_PORT:-18081}"
timeout="${JANUSGATE_RELEASE_TIMEOUT:-180s}"
live="${JANUSGATE_RELEASE_DRILL_LIVE:-0}"
image_repository="${JANUSGATE_IMAGE_REPOSITORY:-}"
image_tag="${JANUSGATE_IMAGE_TAG:-}"
port_forward_pid=""
notes_dir="${JANUSGATE_RELEASE_DRILL_NOTES_DIR:-$repo_root/artifacts/phase5-release-drill}"
notes_file="$notes_dir/drill-notes.txt"

cleanup() {
  if [[ -n "${port_forward_pid}" ]] && kill -0 "$port_forward_pid" >/dev/null 2>&1; then
    kill "$port_forward_pid" >/dev/null 2>&1 || true
    wait "$port_forward_pid" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

printf 'Phase 5 #t57 release upgrade/rollback drill\n'
printf 'Running offline release readiness gate first...\n'
"$repo_root/scripts/phase5-release-readiness-smoke.sh"

mkdir -p "$notes_dir"
{
  printf 'phase5_release_drill_started_at=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf 'release=%s\n' "$release"
  printf 'namespace=%s\n' "$namespace"
  printf 'live_mode=%s\n' "$live"
} >"$notes_file"
chmod 600 "$notes_file" 2>/dev/null || true

if ! command -v kubectl >/dev/null 2>&1; then
  printf 'FIELD BLOCKER: kubectl is not installed; cannot run live #t57 helm upgrade/rollback drill.\n' >&2
  printf 'Keep #t57 status as 代码已合入，现场未验收. Studio lock covered by scripts/phase5-release-readiness-smoke.sh.\n' >&2
  printf 'field_blocker=kubectl_missing\n' >>"$notes_file"
  exit 1
fi

if ! kubectl config current-context >/dev/null 2>&1; then
  printf 'FIELD BLOCKER: kubectl current-context is not set; cannot run live #t57 helm upgrade/rollback drill.\n' >&2
  printf 'Keep #t57 status as 代码已合入，现场未验收. Document pre/post version+health and rollback notes on a real cluster before field acceptance.\n' >&2
  printf 'field_blocker=no_kube_context\n' >>"$notes_file"
  exit 1
fi

if [[ "$live" != "1" ]]; then
  printf 'FIELD BLOCKER: kube context is present but JANUSGATE_RELEASE_DRILL_LIVE!=1; refusing accidental cluster mutation.\n' >&2
  printf 'Set JANUSGATE_RELEASE_DRILL_LIVE=1 (and chart image/secrets as required) for a quasi-prod drill on the selected context.\n' >&2
  printf 'Keep #t57 status as 代码已合入，现场未验收 until the live upgrade→health→rollback→health path is recorded.\n' >&2
  printf 'field_blocker=live_flag_unset\n' >>"$notes_file"
  exit 1
fi

command -v helm >/dev/null 2>&1 || {
  printf 'helm is required for live release drill\n' >&2
  exit 1
}
command -v curl >/dev/null 2>&1 || {
  printf 'curl is required for live release drill\n' >&2
  exit 1
}

printf 'Recording pre-upgrade Helm revision and /health...\n'
pre_revision="$(helm history "$release" -n "$namespace" --max 1 -o json 2>/dev/null | python3 -c 'import json,sys; data=json.load(sys.stdin); print(data[0]["revision"] if data else "")' || true)"
printf 'pre_helm_revision=%s\n' "${pre_revision:-unknown}" | tee -a "$notes_file"

kubectl -n "$namespace" port-forward "svc/${release}" "${local_port}:8000" >/dev/null 2>&1 &
port_forward_pid="$!"
sleep 2
pre_health="$(curl -fsS "http://127.0.0.1:${local_port}/health" || true)"
printf 'pre_health=%s\n' "${pre_health:-unreachable}" | tee -a "$notes_file"
kill "$port_forward_pid" >/dev/null 2>&1 || true
wait "$port_forward_pid" >/dev/null 2>&1 || true
port_forward_pid=""

helm_args=(upgrade --install "$release" "$chart_path" -n "$namespace" --wait --timeout "$timeout")
if [[ -n "$image_repository" ]]; then
  helm_args+=(--set "image.repository=$image_repository")
fi
if [[ -n "$image_tag" ]]; then
  helm_args+=(--set "image.tag=$image_tag")
fi

printf 'Running helm upgrade --install (quasi-prod drill)...\n'
# Secrets must come from existing Secret / values file with 0600 perms — never print them.
helm "${helm_args[@]}"
post_revision="$(helm history "$release" -n "$namespace" --max 1 -o json | python3 -c 'import json,sys; data=json.load(sys.stdin); print(data[0]["revision"])')"
printf 'post_upgrade_helm_revision=%s\n' "$post_revision" | tee -a "$notes_file"

kubectl -n "$namespace" port-forward "svc/${release}" "${local_port}:8000" >/dev/null 2>&1 &
port_forward_pid="$!"
sleep 2
post_health="$(curl -fsS "http://127.0.0.1:${local_port}/health")"
printf 'post_upgrade_health=%s\n' "$post_health" | tee -a "$notes_file"
kill "$port_forward_pid" >/dev/null 2>&1 || true
wait "$port_forward_pid" >/dev/null 2>&1 || true
port_forward_pid=""

printf 'Destructive migration drill checkpoint (operator-recorded):\n' | tee -a "$notes_file"
printf '  1) PostgreSQL backup object/time/operator recorded before alembic upgrade\n' | tee -a "$notes_file"
printf '  2) alembic upgrade applied only through approved migration path\n' | tee -a "$notes_file"
printf '  3) If schema is not backward compatible, restore from backup or explicit down migration before helm rollback\n' | tee -a "$notes_file"
printf '  4) helm rollback alone is NOT a data rollback\n' | tee -a "$notes_file"

if [[ -z "$pre_revision" ]]; then
  printf 'No prior Helm revision to roll back to; upgrade health recorded. Mark destructive rollback as N/A for first install.\n' | tee -a "$notes_file"
else
  printf 'Rolling back to Helm revision %s...\n' "$pre_revision"
  helm rollback "$release" "$pre_revision" -n "$namespace" --wait --timeout "$timeout"
  kubectl -n "$namespace" rollout status "deployment/${release}" --timeout="$timeout"
  kubectl -n "$namespace" port-forward "svc/${release}" "${local_port}:8000" >/dev/null 2>&1 &
  port_forward_pid="$!"
  sleep 2
  restored_health="$(curl -fsS "http://127.0.0.1:${local_port}/health")"
  printf 'post_rollback_health=%s\n' "$restored_health" | tee -a "$notes_file"
  printf 'rollback_restored_service=yes\n' | tee -a "$notes_file"
fi

printf 'phase5_release_drill_finished_at=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" | tee -a "$notes_file"
printf 'Phase 5 #t57 live release upgrade/rollback drill completed\n'
printf 'notes_file=%s\n' "$notes_file"

#!/usr/bin/env bash
# #t70 真 Windows RDP NLA/TLS 现场验收。缺环境时以明确 blocker 退出，不算代码未就绪。
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

: "${JANUSGATE_RDP_HOST:?blocker: set JANUSGATE_RDP_HOST to a real Windows RDP target}"
: "${JANUSGATE_RDP_USER:?blocker: set JANUSGATE_RDP_USER}"
: "${JANUSGATE_RDP_PASSWORD:?blocker: set JANUSGATE_RDP_PASSWORD}"
JANUSGATE_RDP_PORT="${JANUSGATE_RDP_PORT:-3389}"

command -v docker >/dev/null 2>&1 || {
  printf '%s\n' 'blocker: docker is required for Phase 6 Windows RDP smoke' >&2
  exit 2
}

export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-janusgate-rdp-smoke-postgres}"
export SECRET_KEY="${SECRET_KEY:-janusgate-rdp-smoke-secret-key-must-be-long-enough-32}"

compose_project="${COMPOSE_PROJECT_NAME:-$(basename "$repo_root" | tr '[:upper:]' '[:lower:]')}"
compose_network="${compose_project}_default"
started_by_smoke="0"
cleanup() {
  if [ "$started_by_smoke" = "1" ]; then
    docker compose --profile graphical stop graphical-gateway >/dev/null 2>&1 || true
    docker compose --profile graphical rm -f graphical-gateway >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

existing_container="$(docker compose --profile graphical ps -aq graphical-gateway | head -n 1)"
if [ -n "$existing_container" ] && [ "$(docker inspect -f '{{.State.Running}}' "$existing_container")" = "true" ]; then
  container_id="$existing_container"
else
  docker compose --profile graphical up -d graphical-gateway >/dev/null
  started_by_smoke="1"
  container_id="$(docker compose --profile graphical ps -q graphical-gateway)"
fi

docker run --rm \
  --network "container:$container_id" \
  -e JANUSGATE_RDP_HOST \
  -e JANUSGATE_RDP_PORT \
  -e JANUSGATE_RDP_USER \
  -e JANUSGATE_RDP_PASSWORD \
  -v "$repo_root/scripts/phase6-windows-rdp-smoke.py:/smoke.py:ro" \
  python:3.12-slim \
  python /smoke.py

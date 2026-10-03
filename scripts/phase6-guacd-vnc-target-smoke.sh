#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf 'docker is required for Phase 6 guacd VNC target smoke\n' >&2
  exit 1
}

export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-janusgate-guacd-vnc-smoke-postgres}"
export SECRET_KEY="${SECRET_KEY:-janusgate-guacd-vnc-smoke-secret-key-guacd-vnc-smoke-32}"

compose_project="${COMPOSE_PROJECT_NAME:-$(basename "$repo_root" | tr '[:upper:]' '[:lower:]')}"
compose_network="${compose_project}_default"
network_preexisting="0"
if docker network inspect "$compose_network" >/dev/null 2>&1; then
  network_preexisting="1"
fi

existing_container="$(docker compose --profile graphical ps -aq graphical-gateway | head -n 1)"
started_by_smoke="0"

cleanup() {
  if [ "$started_by_smoke" = "1" ]; then
    docker compose --profile graphical stop graphical-gateway >/dev/null 2>&1 || true
    docker compose --profile graphical rm -f graphical-gateway >/dev/null 2>&1 || true
    if [ "$network_preexisting" = "0" ]; then
      docker network rm "$compose_network" >/dev/null 2>&1 || true
    fi
  fi
}
trap cleanup EXIT

if [ -n "$existing_container" ]; then
  if [ "$(docker inspect -f '{{.State.Running}}' "$existing_container")" != "true" ]; then
    printf 'pre-existing graphical-gateway container is not running: %s\n' "$existing_container" >&2
    exit 1
  fi
  container_id="$existing_container"
else
  docker compose --profile graphical up -d graphical-gateway >/dev/null
  started_by_smoke="1"
  container_id="$(docker compose --profile graphical ps -q graphical-gateway)"
fi

docker run --rm \
  --network "container:$container_id" \
  -v "$repo_root/scripts/phase6-guacd-vnc-target-smoke.py:/smoke.py:ro" \
  python:3.12-alpine python /smoke.py

#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf 'docker is required for Phase 6 guacd handshake smoke\n' >&2
  exit 1
}

export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-janusgate-guacd-smoke-postgres}"
export SECRET_KEY="${SECRET_KEY:-janusgate-guacd-smoke-secret-key-guacd-smoke-secret-key-32}"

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
  running="$(docker inspect -f '{{.State.Running}}' "$existing_container")"
  if [ "$running" != "true" ]; then
    printf 'pre-existing graphical-gateway container is not running: %s\n' "$existing_container" >&2
    exit 1
  fi
  container_id="$existing_container"
else
  docker compose --profile graphical up -d graphical-gateway >/dev/null
  started_by_smoke="1"
  container_id="$(docker compose --profile graphical ps -q graphical-gateway)"
fi

for _ in $(seq 1 20); do
  if [ "$(docker inspect -f '{{.State.Running}}' "$container_id")" = "true" ]; then
    break
  fi
  sleep 1
done

if [ "$(docker inspect -f '{{.State.Running}}' "$container_id")" != "true" ]; then
  printf 'graphical-gateway did not reach running state\n' >&2
  exit 1
fi

# Default Docker Hub. CI pre-pull sets JANUSGATE_PYTHON_REGISTRY to the registry that succeeded.
python_registry="${JANUSGATE_PYTHON_REGISTRY:-${JANUSGATE_IMAGE_REGISTRY:-docker.io/library}}"
python_image="${python_registry}/python:3.12-alpine@sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4"

docker run --rm \
  --network "container:$container_id" \
  -v "$repo_root/scripts/phase6-guacamole-handshake.py:/smoke.py:ro" \
  "$python_image" python /smoke.py

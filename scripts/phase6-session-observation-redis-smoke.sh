#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf '%s\n' 'docker is required for Redis session observation smoke' >&2
  exit 1
}

redis_image="redis:7-alpine"
container="janusgate-observation-redis-$$"
network="janusgate-observation-redis-$$"
redis_port=""

cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker network create "$network" >/dev/null
docker run -d --name "$container" \
  --network "$network" \
  -p 127.0.0.1::6379 \
  "$redis_image" redis-server --save '' --appendonly no >/dev/null

ready="0"
for _attempt in $(seq 1 30); do
  if docker exec "$container" redis-cli ping 2>/dev/null | grep -qx PONG; then
    ready="1"
    break
  fi
  sleep 1
done
if [ "$ready" != "1" ]; then
  printf '%s\n' 'Redis did not become ready' >&2
  docker logs "$container" >&2 || true
  exit 1
fi

redis_port="$(docker port "$container" 6379/tcp | sed -n 's/.*:\([0-9][0-9]*\)$/\1/p' | head -n 1)"
if [ -z "$redis_port" ]; then
  printf '%s\n' 'Redis host port was not assigned' >&2
  exit 1
fi

SESSION_OBSERVATION_REDIS_URL="redis://127.0.0.1:${redis_port}/0" \
  backend/.venv/bin/python scripts/phase6-session-observation-redis-smoke.py

#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf '%s\n' 'docker is required for S3-compatible recording smoke' >&2
  exit 1
}

image="adobe/s3mock:3.10.0"
container="janusgate-s3-compatible-smoke-$$"
cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run -d --name "$container" \
  -p 127.0.0.1::9090 \
  -p 127.0.0.1::9191 \
  -e initialBuckets=janusgate-recordings \
  "$image" >/dev/null

ready="0"
for _attempt in $(seq 1 30); do
  port="$(docker port "$container" 9191/tcp | sed -n 's/.*:\([0-9][0-9]*\)$/\1/p' | head -n 1)"
  if [ -n "$port" ] && curl -kfsS "https://127.0.0.1:${port}/" >/dev/null 2>&1; then
    ready="1"
    break
  fi
  sleep 1
done
if [ "$ready" != "1" ]; then
  docker logs "$container" >&2 || true
  exit 1
fi

port="$(docker port "$container" 9191/tcp | sed -n 's/.*:\([0-9][0-9]*\)$/\1/p' | head -n 1)"
S3_SMOKE_ENDPOINT="https://localhost:${port}" \
  backend/.venv/bin/python scripts/phase6-s3-compatible-smoke.py

#!/usr/bin/env bash
set -euo pipefail

compose_project="${COMPOSE_PROJECT_NAME:-janusgate-phase3-smoke}"
health_url="${JANUSGATE_HEALTH_URL:-http://localhost:8000/health}"
# Index digest of python:3.12-slim-bookworm. Do not change it here.
python_digest="sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258"

export COMPOSE_PROJECT_NAME="$compose_project"

created_env_file="0"

cleanup() {
  docker compose --profile worker down -v --remove-orphans
  if [ "$created_env_file" = "1" ]; then
    rm -f .env
  fi
}

trap cleanup EXIT

fail() {
  printf '%s\n' "$1" >&2
  docker compose ps || true
  docker compose logs --no-color backend worker migrate || true
  exit 1
}

# Registry 429s are common on public mirrors. Same idea as the rest of Phase 3:
# retry the pull, then continue.
retry() {
  local attempt=1
  local max_attempts=5
  local delay=5
  while true; do
    if "$@"; then
      return 0
    fi
    if [ "$attempt" -ge "$max_attempts" ]; then
      printf 'command failed after %s attempts: %s\n' "$max_attempts" "$*" >&2
      return 1
    fi
    printf 'attempt %s/%s failed; retrying in %ss: %s\n' "$attempt" "$max_attempts" "$delay" "$*" >&2
    sleep "$delay"
    attempt=$((attempt + 1))
    if [ "$delay" -lt 30 ]; then
      delay=$((delay * 2))
    fi
  done
}

if [ ! -f .env ]; then
  created_env_file="1"
  {
    echo "POSTGRES_PASSWORD=${POSTGRES_PASSWORD:-janusgate-smoke-postgres}"
    echo "SECRET_KEY=${SECRET_KEY:-janusgate-smoke-secret-key-janusgate-smoke-secret-key-32}"
  } > .env
fi

retry docker compose pull postgres redis
# CI sets JANUSGATE_BASE_REGISTRY from the pre-pull step output. Local runs
# stay on Docker Hub unless JANUSGATE_IMAGE_REGISTRY is set.
base_registry="${JANUSGATE_BASE_REGISTRY:-${JANUSGATE_IMAGE_REGISTRY:-docker.io/library}}"
retry docker pull "${base_registry}/python:3.12-slim-bookworm@${python_digest}"

docker compose up --build -d backend

backend_healthy=0
for _ in $(seq 1 30); do
  if curl -fsS "$health_url"; then
    printf '\nPhase 3 Compose health smoke passed: %s\n' "$health_url"
    backend_healthy=1
    break
  fi
  sleep 2
done

if [ "$backend_healthy" != "1" ]; then
  fail "Phase 3 Compose health smoke failed: ${health_url}"
fi

# Alembic ships in the runtime image and the migrate service already ran
# `alembic upgrade head` before backend started. Re-run without mounts as a
# no-op check that the image itself can execute migrations.
if ! docker compose run --rm --no-deps backend alembic upgrade head; then
  fail "Phase 3 worker smoke failed: alembic upgrade head"
fi

# Enqueue creates the group with id $ before XADD. A raw XADD before the group
# exists is skipped when the worker later creates the group at $.
group_out="$(docker compose exec -T redis redis-cli XGROUP CREATE janusgate:automation:jobs janusgate-automation-workers '$' MKSTREAM 2>&1 || true)"
case "$group_out" in
  OK|*BUSYGROUP*) ;;
  *)
    printf '%s\n' "$group_out" >&2
    fail "Phase 3 worker smoke failed: could not create the consumer group"
    ;;
esac

message_id="$(docker compose exec -T redis redis-cli XADD janusgate:automation:jobs '*' \
  tenant_id smoke \
  job_type account.check \
  requested_by smoke \
  payload_json '{"account_id":1}' \
  payload_format json)"
message_id="$(printf '%s' "$message_id" | tr -d '[:space:]')"
case "$message_id" in
  ''|*[!0-9-]*)
    fail "Phase 3 worker smoke failed: XADD returned an unexpected message id"
    ;;
esac
printf 'Phase 3 worker smoke: queued account.check %s before the worker started\n' "$message_id"

if ! retry docker compose --profile worker up --build -d worker; then
  fail "Phase 3 worker smoke failed: worker image did not start"
fi

if ! docker compose exec -T worker python - <<'PY'
import os
import sys
import time

heartbeat = os.environ["WORKER_HEARTBEAT_FILE"]
ready = os.environ["WORKER_READY_FILE"]
deadline = time.monotonic() + 30
first = None
while time.monotonic() < deadline:
    if os.path.isfile(heartbeat):
        mtime = os.stat(heartbeat).st_mtime_ns
        if first is None:
            first = mtime
        ready_fresh = (
            os.path.isfile(ready) and (time.time() - os.stat(ready).st_mtime) < 45
        )
        if ready_fresh and mtime > first:
            print("ready file is fresh and the heartbeat moved")
            sys.exit(0)
    time.sleep(0.5)
print("ready file or heartbeat did not update within 30s", file=sys.stderr)
sys.exit(1)
PY
then
  fail "Phase 3 worker smoke failed: ready file or heartbeat did not update within 30s"
fi

db_user="${POSTGRES_USER:-janusgate}"
db_name="${POSTGRES_DB:-janusgate}"
psql_exec() {
  docker compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U "$db_user" -d "$db_name" -tA -c "$1"
}

job_status=""
pending=""
for _ in $(seq 1 30); do
  job_status="$(psql_exec "SELECT status FROM automation_job_runs WHERE message_id = '${message_id}';" | tr -d '[:space:]' || true)"
  pending="$(docker compose exec -T redis redis-cli XPENDING janusgate:automation:jobs janusgate-automation-workers | head -n 1 | tr -d '[:space:]' || true)"
  if [ "$job_status" = "failed" ] || [ "$job_status" = "completed" ] || [ "$pending" = "0" ]; then
    break
  fi
  sleep 1
done

if [ "$job_status" != "failed" ] && [ "$job_status" != "completed" ] && [ "$pending" != "0" ]; then
  printf 'status=%s pending=%s\n' "${job_status:-none}" "${pending:-none}" >&2
  fail "Phase 3 worker smoke failed: message ${message_id} was not terminal or acked"
fi
printf 'Phase 3 worker smoke: message %s status=%s pending=%s\n' "$message_id" "${job_status:-none}" "${pending:-none}"

# In-flight SIGTERM. A local listener accepts SSH and then stalls, so ansible
# stays in _run_ansible_command until cancel does process.kill().
platform_id="$(psql_exec "INSERT INTO platforms (name, category, asset_type, protocols, is_active) VALUES ('smoke-linux', 'host', 'host', '[\"ssh\"]', true) RETURNING id;")"
platform_id="$(printf '%s' "$platform_id" | tr -d '[:space:]')"
asset_id="$(psql_exec "INSERT INTO assets (name, address, tenant_id, asset_type, platform_id, port, username, credential, is_active, description) VALUES ('smoke-hang', '127.0.0.1', 'smoke', 'host', ${platform_id}, 2222, '', '', true, '') RETURNING id;")"
asset_id="$(printf '%s' "$asset_id" | tr -d '[:space:]')"
case "$asset_id" in
  ''|*[!0-9]*)
    fail "Phase 3 worker smoke failed: could not insert the hang asset"
    ;;
esac

docker compose exec -d worker python -c 'import socket,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("127.0.0.1", 2222)); s.listen(1); c,_=s.accept(); time.sleep(300)'
# Do not connect: accept() only takes one client, and ansible has to be that client.
if ! docker compose exec -T worker python - <<'PY'
import sys
import time

deadline = time.time() + 10
while time.time() < deadline:
    with open("/proc/net/tcp", encoding="ascii") as handle:
        for line in handle.read().splitlines()[1:]:
            if line.split()[1].endswith(":08AE"):
                print("hang listener is bound")
                sys.exit(0)
    time.sleep(0.1)
print("hang listener did not bind", file=sys.stderr)
sys.exit(1)
PY
then
  fail "Phase 3 worker smoke failed: hang listener did not bind"
fi

hang_payload="$(printf '{"module":"command","args":"sleep 120","target_asset_ids":[%s],"check_mode":false}' "$asset_id")"
hang_id="$(docker compose exec -T redis redis-cli XADD janusgate:automation:jobs '*' \
  tenant_id smoke \
  job_type job.adhoc \
  requested_by smoke \
  payload_json "$hang_payload" \
  payload_format json)"
hang_id="$(printf '%s' "$hang_id" | tr -d '[:space:]')"
printf 'Phase 3 worker smoke: queued in-flight adhoc %s\n' "$hang_id"

inflight=0
for _ in $(seq 1 40); do
  if docker compose exec -T worker python - <<'PY'
import os
import sys

for name in os.listdir("/proc"):
    if not name.isdigit():
        continue
    try:
        command = open(f"/proc/{name}/cmdline", "rb").read().replace(b"\x00", b" ")
    except OSError:
        continue
    if b"ansible" in command:
        sys.exit(0)
sys.exit(1)
PY
  then
    inflight=1
    break
  fi
  sleep 0.5
done

if [ "$inflight" != "1" ]; then
  fail "Phase 3 worker smoke failed: ansible was not in flight before SIGTERM"
fi

# Read the compose grace so this assertion cannot drift from stop_grace_period.
worker_stop_grace_seconds="$(awk '/^  worker:/{found=1} found && /stop_grace_period:/{print $2; exit}' docker-compose.yml)"
worker_stop_grace_seconds="${worker_stop_grace_seconds%s}"
case "$worker_stop_grace_seconds" in
  ''|*[!0-9]*)
    fail "Phase 3 worker smoke failed: could not read worker stop_grace_period"
    ;;
esac

start_ms="$(python3 -c 'import time; print(int(time.time()*1000))')"
docker compose stop -t "$worker_stop_grace_seconds" worker
end_ms="$(python3 -c 'import time; print(int(time.time()*1000))')"
elapsed_ms="$((end_ms - start_ms))"
elapsed_seconds="$((elapsed_ms / 1000))"
printf 'Phase 3 worker smoke: in-flight SIGTERM returned in %s ms\n' "$elapsed_ms"

worker_id="$(docker compose ps -aq worker)"
exit_code="$(docker inspect -f '{{.State.ExitCode}}' "$worker_id")"
state="$(docker inspect -f '{{.State.Status}}' "$worker_id")"
printf 'Phase 3 worker smoke: worker status=%s exit=%s grace=%ss\n' "$state" "$exit_code" "$worker_stop_grace_seconds"

if [ "$state" != "exited" ] || [ "$exit_code" != "0" ]; then
  fail "Phase 3 worker smoke failed: worker exit code ${exit_code} status ${state}"
fi
if [ "$elapsed_seconds" -gt "$worker_stop_grace_seconds" ]; then
  fail "Phase 3 worker smoke failed: stop took ${elapsed_seconds}s, grace is ${worker_stop_grace_seconds}s"
fi

mkdir -p /opt/cursor/artifacts
printf 'elapsed_ms=%s\nexit_code=%s\nstatus=%s\ngrace_seconds=%s\n' \
  "$elapsed_ms" "$exit_code" "$state" "$worker_stop_grace_seconds" \
  > /opt/cursor/artifacts/worker-sigterm-inflight.txt

printf 'Phase 3 worker smoke passed.\n'

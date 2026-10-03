#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf 'docker is required for Phase 6 graphical gateway smoke\n' >&2
  exit 1
}
command -v helm >/dev/null 2>&1 || {
  printf 'helm is required for Phase 6 graphical gateway smoke\n' >&2
  exit 1
}

compose_rendered="$(mktemp)"
helm_disabled="$(mktemp)"
helm_enabled="$(mktemp)"
created_env_file="0"

cleanup() {
  if [ "$created_env_file" = "1" ]; then
    rm -f .env
  fi
  rm -f "$compose_rendered" "$helm_disabled" "$helm_enabled"
}
trap cleanup EXIT

export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-janusgate-graphical-smoke-postgres}"
export SECRET_KEY="${SECRET_KEY:-janusgate-graphical-smoke-secret-key-graphical-smoke-32}"

if [ ! -f .env ]; then
  created_env_file="1"
  {
    echo "POSTGRES_PASSWORD=$POSTGRES_PASSWORD"
    echo "SECRET_KEY=$SECRET_KEY"
  } >.env
fi

docker compose config >"$compose_rendered"
if grep -Fq 'guacamole/guacd:1.6.0' "$compose_rendered"; then
  printf 'default Compose config must not include profile-only graphical gateway\n' >&2
  exit 1
fi

GRAPHICAL_GATEWAY_ENABLED=true docker compose --profile graphical config >"$compose_rendered"
grep -Fq 'guacamole/guacd:1.6.0' "$compose_rendered"
grep -Fq 'GRAPHICAL_GATEWAY_ENABLED: "true"' "$compose_rendered"
graphical_service_block="$(sed -n '/^  graphical-gateway:/,/^volumes:/p' "$compose_rendered")"
if printf '%s\n' "$graphical_service_block" | grep -Fq 'published:'; then
  printf 'graphical gateway must not publish guacd port to the host\n' >&2
  exit 1
fi

helm template janusgate deploy/helm/janusgate \
  --set secret.secretKey="$SECRET_KEY" \
  --set secret.databaseUrl='postgresql+asyncpg://janusgate:smoke@postgres:5432/janusgate' \
  >"$helm_disabled"
if grep -Fq 'kind: Deployment' "$helm_disabled" && grep -Fq 'guacamole/guacd:1.6.0' "$helm_disabled"; then
  printf 'Helm graphical gateway must be disabled by default\n' >&2
  exit 1
fi

helm template janusgate deploy/helm/janusgate \
  --set secret.secretKey="$SECRET_KEY" \
  --set secret.databaseUrl='postgresql+asyncpg://janusgate:smoke@postgres:5432/janusgate' \
  --set graphicalGateway.enabled=true \
  >"$helm_enabled"
grep -Fq 'guacamole/guacd:1.6.0' "$helm_enabled"
grep -Fq 'GRAPHICAL_GATEWAY_ENABLED: "true"' "$helm_enabled"
grep -Fq 'containerPort: 4822' "$helm_enabled"

printf 'Phase 6 graphical gateway smoke passed\n'

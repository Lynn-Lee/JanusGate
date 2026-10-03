#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf '%s\n' 'docker is required for Vault HTTP smoke' >&2
  exit 1
}

vault_image="hashicorp/vault:1.18.5"
container="janusgate-vault-smoke-$$"
cert_dir="$(mktemp -d "${TMPDIR:-/tmp}/janusgate-vault-certs.XXXXXX")"

cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  rm -f "$cert_dir/vault-ca.pem" "$cert_dir/vault-cert.pem" "$cert_dir/vault-key.pem"
  rmdir "$cert_dir" >/dev/null 2>&1 || true
}
trap cleanup EXIT

docker run -d --name "$container" \
  -p 127.0.0.1::8200 \
  -v "$cert_dir:/vault/tls" \
  "$vault_image" server -dev-tls \
  -dev-root-token-id=janusgate-vault-smoke \
  -dev-tls-cert-dir=/vault/tls \
  -dev-tls-san=localhost >/dev/null

ready="0"
for _attempt in $(seq 1 30); do
  if docker logs "$container" 2>&1 | rg -q 'Root Token:'; then
    ready="1"
    break
  fi
  sleep 1
done
if [ "$ready" != "1" ]; then
  docker logs "$container" >&2 || true
  exit 1
fi

port="$(docker port "$container" 8200/tcp | sed -n 's/.*:\([0-9][0-9]*\)$/\1/p' | head -n 1)"
if [ -z "$port" ]; then
  printf '%s\n' 'Vault host port was not assigned' >&2
  exit 1
fi

docker exec "$container" env \
  VAULT_ADDR=https://127.0.0.1:8200 \
  VAULT_CACERT=/vault/tls/vault-ca.pem \
  VAULT_TOKEN=janusgate-vault-smoke \
  vault kv put secret/janusgate/sec_smoke value=real-vault-secret >/dev/null

VAULT_SMOKE_ENDPOINT="https://localhost:${port}" \
VAULT_SMOKE_CA_CERT="$cert_dir/vault-ca.pem" \
VAULT_SMOKE_TOKEN=janusgate-vault-smoke \
VAULT_SMOKE_EXPECTED=real-vault-secret \
backend/.venv/bin/python scripts/phase4-vault-http-smoke.py

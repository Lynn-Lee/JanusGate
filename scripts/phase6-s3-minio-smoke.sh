#!/usr/bin/env bash
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

command -v docker >/dev/null 2>&1 || {
  printf '%s\n' 'docker is required for Phase 6 MinIO S3 smoke' >&2
  exit 1
}
command -v openssl >/dev/null 2>&1 || {
  printf '%s\n' 'openssl is required for Phase 6 MinIO S3 smoke' >&2
  exit 1
}

minio_image="quay.io/minio/minio:RELEASE.2025-09-06T17-38-46Z"
mc_image="quay.io/minio/mc:RELEASE.2025-08-13T08-35-41Z"
backend_image="janusgate-s3-smoke:local-$$"
network="janusgate-s3-smoke-$$"
container="janusgate-s3-minio-$$"
cert_dir="$(mktemp -d "${TMPDIR:-/tmp}/janusgate-s3-certs.XXXXXX")"

cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  docker network rm "$network" >/dev/null 2>&1 || true
  docker image rm "$backend_image" >/dev/null 2>&1 || true
  rm -f "$cert_dir/private.key" "$cert_dir/public.crt" "$cert_dir/openssl.cnf"
  rmdir "$cert_dir" >/dev/null 2>&1 || true
}
trap cleanup EXIT

cat > "$cert_dir/openssl.cnf" <<'EOF'
[req]
distinguished_name = req_distinguished_name
req_extensions = v3_req
prompt = no

[req_distinguished_name]
CN = minio

[v3_req]
subjectAltName = DNS:minio,DNS:localhost,IP:127.0.0.1
EOF

openssl req -x509 -nodes -newkey rsa:2048 \
  -keyout "$cert_dir/private.key" \
  -out "$cert_dir/public.crt" \
  -days 1 \
  -config "$cert_dir/openssl.cnf" \
  >/dev/null 2>&1
chmod 600 "$cert_dir/private.key"
chmod 644 "$cert_dir/public.crt"

docker network create "$network" >/dev/null
docker run -d --name "$container" \
  --network "$network" \
  --network-alias minio \
  -e MINIO_ROOT_USER=janusgate-smoke \
  -e MINIO_ROOT_PASSWORD=janusgate-smoke-secret \
  -v "$cert_dir:/root/.minio/certs:ro" \
  "$minio_image" server /data --address :9000 >/dev/null

ready="0"
for _attempt in $(seq 1 30); do
  if docker run --rm --network "$network" "$mc_image" \
    --insecure alias set smoke https://minio:9000 janusgate-smoke janusgate-smoke-secret \
    >/dev/null 2>&1 \
    && docker run --rm --network "$network" "$mc_image" \
      --insecure mb --ignore-existing smoke/janusgate-recordings \
      >/dev/null 2>&1; then
    ready="1"
    break
  fi
  sleep 1
done
if [ "$ready" != "1" ]; then
  printf '%s\n' 'MinIO did not become ready' >&2
  docker logs "$container" >&2 || true
  exit 1
fi

docker build --quiet -t "$backend_image" "$repo_root/backend" >/dev/null
docker run --rm \
  --network "$network" \
  -v "$repo_root/scripts/phase6-s3-minio-smoke.py:/smoke.py:ro" \
  -v "$cert_dir/public.crt:/tmp/minio-ca.crt:ro" \
  -e GRAPHICAL_RECORDING_S3_ENDPOINT=https://minio:9000 \
  -e GRAPHICAL_RECORDING_S3_REGION=us-east-1 \
  -e GRAPHICAL_RECORDING_S3_BUCKET=janusgate-recordings \
  -e GRAPHICAL_RECORDING_S3_ACCESS_KEY=janusgate-smoke \
  -e GRAPHICAL_RECORDING_S3_SECRET_KEY=janusgate-smoke-secret \
  -e GRAPHICAL_RECORDING_S3_CA_CERT=/tmp/minio-ca.crt \
  "$backend_image" \
  python /smoke.py

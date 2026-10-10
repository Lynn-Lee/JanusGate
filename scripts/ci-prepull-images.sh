#!/usr/bin/env bash
# CI-only. Pull the named images one at a time.
# Registry order: mirror.gcr.io/library, public.ecr.aws/docker/library, docker.io/library.
# Three attempts per registry. After a failure, wait 5 seconds and retry; after the
# second failure, wait 10 seconds; then try the next registry. Digests stay the same.
# Usage: scripts/ci-prepull-images.sh postgres redis python-slim python-alpine
set -euo pipefail

if [ "$#" -lt 1 ]; then
  printf 'usage: %s <image-key>...\n' "$0" >&2
  exit 2
fi

catalog() {
  case "$1" in
    postgres)
      printf '%s\n' "postgres" "16-alpine" \
        "sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea" \
        "JANUSGATE_POSTGRES_REGISTRY"
      ;;
    redis)
      printf '%s\n' "redis" "7-alpine" \
        "sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499" \
        "JANUSGATE_REDIS_REGISTRY"
      ;;
    python-slim)
      printf '%s\n' "python" "3.12-slim-bookworm" \
        "sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258" \
        "JANUSGATE_BASE_REGISTRY"
      ;;
    python-alpine)
      printf '%s\n' "python" "3.12-alpine" \
        "sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4" \
        "JANUSGATE_PYTHON_REGISTRY"
      ;;
    *)
      printf 'unknown image key: %s\n' "$1" >&2
      return 1
      ;;
  esac
}

pull_digest() {
  local name="$1"
  local tag="$2"
  local digest="$3"
  local env_name="$4"
  local registry ref attempt delay
  local registries=(
    mirror.gcr.io/library
    public.ecr.aws/docker/library
    docker.io/library
  )

  for registry in "${registries[@]}"; do
    ref="${registry}/${name}:${tag}@${digest}"
    delay=5
    for attempt in 1 2 3; do
      if docker pull "$ref"; then
        printf 'pre-pulled %s:%s from %s\n' "$name" "$tag" "$registry"
        if [ -n "${GITHUB_ENV:-}" ]; then
          printf '%s=%s\n' "$env_name" "$registry" >>"$GITHUB_ENV"
        fi
        return 0
      fi
      printf 'pull attempt %s failed for %s\n' "$attempt" "$ref" >&2
      if [ "$attempt" -lt 3 ]; then
        sleep "$delay"
        delay=$((delay * 2))
      fi
    done
  done

  printf 'failed to pre-pull %s:%s from mirror.gcr.io, public.ecr.aws, and docker.io\n' "$name" "$tag" >&2
  return 1
}

for key in "$@"; do
  spec_text="$(catalog "$key")"
  mapfile -t spec <<<"$spec_text"
  pull_digest "${spec[0]}" "${spec[1]}" "${spec[2]}" "${spec[3]}"
done

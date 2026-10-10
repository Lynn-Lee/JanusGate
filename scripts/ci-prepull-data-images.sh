#!/usr/bin/env bash
# CI-only. Pull postgres and redis before compose up.
# Try mirror.gcr.io first (the CI compose overlay), then public.ecr.aws, then Docker Hub.
# Three attempts per registry, with exponential backoff. Same index digest on every hop.
set -euo pipefail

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
        printf 'pre-pulled %s from %s\n' "$name" "$registry"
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

  printf 'failed to pre-pull %s from mirror.gcr.io, public.ecr.aws, and docker.io\n' "$name" >&2
  return 1
}

pull_digest postgres 16-alpine \
  sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea \
  JANUSGATE_POSTGRES_REGISTRY
pull_digest redis 7-alpine \
  sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499 \
  JANUSGATE_REDIS_REGISTRY

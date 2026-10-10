#!/usr/bin/env bash
# CI-only. Pull every named image from one registry before trying the next.
# Default order: mirror.gcr.io/library, public.ecr.aws/docker/library, docker.io/library.
# Override with CI_PREPULL_REGISTRIES (space-separated).
# Three attempts per image per registry. After a failure, wait 5 seconds and retry;
# after the second failure, wait 10 seconds. If any image still fails, try the next
# registry for the whole list. Digests stay the same.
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
        "sha256:721873c34ceb9f8d8fc265984940dc982404c105f19ad51be9fdc5970a6080ea"
      ;;
    redis)
      printf '%s\n' "redis" "7-alpine" \
        "sha256:858f009f9709ce576febc734aa78b8f6d624b82571f9ddb6bda4377c833b3499"
      ;;
    python-slim)
      printf '%s\n' "python" "3.12-slim-bookworm" \
        "sha256:34386ef0cb081344d7ec1c103ba398e6e9f64e9ab3a1509accc92a4e24a07258"
      ;;
    python-alpine)
      printf '%s\n' "python" "3.12-alpine" \
        "sha256:1b668429b3511ab407d8e00648891631b0b1a4d7e15e3ca70f38ab5b91ad4ab4"
      ;;
    *)
      printf 'unknown image key: %s\n' "$1" >&2
      return 1
      ;;
  esac
}

pull_ref() {
  local ref="$1"
  local attempt delay
  delay=5
  for attempt in 1 2 3; do
    if docker pull "$ref"; then
      return 0
    fi
    printf 'pull attempt %s failed for %s\n' "$attempt" "$ref" >&2
    if [ "$attempt" -lt 3 ]; then
      sleep "$delay"
      delay=$((delay * 2))
    fi
  done
  return 1
}

read -r -a registries <<<"${CI_PREPULL_REGISTRIES:-mirror.gcr.io/library public.ecr.aws/docker/library docker.io/library}"

chosen=""
for registry in "${registries[@]}"; do
  failed=0
  for key in "$@"; do
    spec_text="$(catalog "$key")"
    mapfile -t spec <<<"$spec_text"
    ref="${registry}/${spec[0]}:${spec[1]}@${spec[2]}"
    if ! pull_ref "$ref"; then
      printf 'registry %s did not serve %s; trying the next registry for every image\n' "$registry" "$key" >&2
      failed=1
      break
    fi
    printf 'pre-pulled %s:%s from %s\n' "${spec[0]}" "${spec[1]}" "$registry"
  done
  if [ "$failed" -eq 0 ]; then
    chosen="$registry"
    break
  fi
done

if [ -z "$chosen" ]; then
  printf 'failed to pre-pull every image from: %s\n' "${registries[*]}" >&2
  exit 1
fi

printf 'selected registry %s\n' "$chosen"
if [ -n "${GITHUB_OUTPUT:-}" ]; then
  printf 'registry=%s\n' "$chosen" >>"$GITHUB_OUTPUT"
fi
if [ -n "${GITHUB_ENV:-}" ]; then
  printf 'registry=%s\n' "$chosen" >>"$GITHUB_ENV"
fi

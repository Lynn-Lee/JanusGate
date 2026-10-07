#!/usr/bin/env bash
# Fill Phase 5 #t55 load-test evidence JSON from a runner summary (no secrets).
# Reads docs/performance/phase5-load-test-evidence-template.json by default,
# overlays aggregate_results / run_metadata / runner_configuration from env,
# and writes a redacted evidence file suitable for phase5-load-test-evidence-smoke.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
template_file="${JANUSGATE_LOAD_TEST_EVIDENCE_TEMPLATE:-$repo_root/docs/performance/phase5-load-test-evidence-template.json}"
output_file="${JANUSGATE_LOAD_TEST_EVIDENCE_OUT:-$repo_root/artifacts/phase5-load-test/evidence.json}"
summary_file="${JANUSGATE_LOAD_TEST_SUMMARY_FILE:-}"

mkdir -p "$(dirname "$output_file")"

JANUSGATE_LOAD_TEST_EVIDENCE_TEMPLATE="$template_file" \
JANUSGATE_LOAD_TEST_EVIDENCE_OUT="$output_file" \
JANUSGATE_LOAD_TEST_SUMMARY_FILE="$summary_file" \
python3 - <<'PY'
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SENSITIVE_FRAGMENTS = ("password", "secret", "token", "private_key", "connection_string")


def fail(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


def scan_sensitive(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            lowered = str(key).lower()
            if any(fragment in lowered for fragment in SENSITIVE_FRAGMENTS):
                fail(f"refusing to write sensitive field at {path}.{key}")
            scan_sensitive(nested, f"{path}.{key}")
    elif isinstance(value, list):
        for index, nested in enumerate(value):
            scan_sensitive(nested, f"{path}[{index}]")


def read_float(name: str) -> float | None:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return None
    try:
        return float(raw)
    except ValueError as exc:
        raise SystemExit(f"{name} must be numeric, got {raw!r}") from exc


def read_int(name: str) -> int | None:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise SystemExit(f"{name} must be an integer, got {raw!r}") from exc


def load_summary(path: str) -> dict[str, str]:
    if not path:
        return {}
    summary_path = Path(path)
    if not summary_path.exists():
        fail(f"summary file not found: {summary_path}")
    values: dict[str, str] = {}
    for line in summary_path.read_text(encoding="utf-8").splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


template_path = Path(os.environ["JANUSGATE_LOAD_TEST_EVIDENCE_TEMPLATE"])
output_path = Path(os.environ["JANUSGATE_LOAD_TEST_EVIDENCE_OUT"])
summary = load_summary(os.environ.get("JANUSGATE_LOAD_TEST_SUMMARY_FILE", ""))

if not template_path.exists():
    fail(f"evidence template not found: {template_path}")

evidence = json.loads(template_path.read_text(encoding="utf-8"))
if not isinstance(evidence, dict):
    fail("evidence template root must be an object")

rps = read_float("JANUSGATE_LOAD_TEST_RPS")
if rps is None and "JANUSGATE_LOAD_TEST_RPS" in summary:
    rps = float(summary["JANUSGATE_LOAD_TEST_RPS"])
p95 = read_float("JANUSGATE_LOAD_TEST_P95_MS")
if p95 is None and "JANUSGATE_LOAD_TEST_P95_MS" in summary:
    p95 = float(summary["JANUSGATE_LOAD_TEST_P95_MS"])
error_rate = read_float("JANUSGATE_LOAD_TEST_ERROR_RATE_PERCENT")
if error_rate is None and "JANUSGATE_LOAD_TEST_ERROR_RATE_PERCENT" in summary:
    error_rate = float(summary["JANUSGATE_LOAD_TEST_ERROR_RATE_PERCENT"])
requests = read_int("JANUSGATE_LOAD_TEST_REQUESTS")

has_live_numbers = rps is not None and p95 is not None and error_rate is not None
field_mode = os.environ.get("JANUSGATE_LOAD_TEST_FIELD_MODE", "").strip().lower()
if not field_mode:
    field_mode = "field_run_pending" if has_live_numbers else "studio_contract_only"

now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
try:
    git_sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"],
        cwd=str(template_path.parents[1]),
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
except (subprocess.CalledProcessError, FileNotFoundError):
    git_sha = evidence.get("run_metadata", {}).get("git_sha", "unknown")

run_metadata = dict(evidence.get("run_metadata") or {})
run_metadata["ended_at"] = os.environ.get("JANUSGATE_LOAD_TEST_ENDED_AT", now)
if os.environ.get("JANUSGATE_LOAD_TEST_STARTED_AT"):
    run_metadata["started_at"] = os.environ["JANUSGATE_LOAD_TEST_STARTED_AT"]
run_metadata["git_sha"] = os.environ.get("JANUSGATE_LOAD_TEST_GIT_SHA", git_sha)
run_metadata["runner"] = "scripts/phase5-core-api-load-test.sh"
if os.environ.get("JANUSGATE_LOAD_TEST_OPERATOR"):
    run_metadata["operator"] = os.environ["JANUSGATE_LOAD_TEST_OPERATOR"]
evidence["run_metadata"] = run_metadata

runner_configuration = dict(evidence.get("runner_configuration") or {})
for env_name, key in (
    ("JANUSGATE_LOAD_TEST_DURATION_SECONDS", "duration_seconds"),
    ("JANUSGATE_LOAD_TEST_CONCURRENCY", "concurrency"),
    ("JANUSGATE_LOAD_TEST_REQUEST_TIMEOUT_SECONDS", "request_timeout_seconds"),
):
    value = read_int(env_name)
    if value is not None:
        runner_configuration[key] = value
runner_configuration["auth_source"] = "environment"
evidence["runner_configuration"] = runner_configuration

if os.environ.get("JANUSGATE_LOAD_TEST_ENVIRONMENT_NAME"):
    target = dict(evidence.get("target_environment") or {})
    target["environment_name"] = os.environ["JANUSGATE_LOAD_TEST_ENVIRONMENT_NAME"]
    if os.environ.get("JANUSGATE_LOAD_TEST_BASE_URL_REDACTED"):
        target["base_url"] = os.environ["JANUSGATE_LOAD_TEST_BASE_URL_REDACTED"]
    if os.environ.get("JANUSGATE_VERSION"):
        target["janusgate_version"] = os.environ["JANUSGATE_VERSION"]
    if os.environ.get("JANUSGATE_LOAD_TEST_BACKEND_REPLICAS"):
        target["backend_replicas"] = int(os.environ["JANUSGATE_LOAD_TEST_BACKEND_REPLICAS"])
    evidence["target_environment"] = target

aggregate = dict(evidence.get("aggregate_results") or {})
if requests is not None:
    aggregate["requests"] = requests
if rps is not None:
    aggregate["rps"] = rps
if p95 is not None:
    aggregate["p95_ms"] = p95
if error_rate is not None:
    aggregate["error_rate_percent"] = error_rate
evidence["aggregate_results"] = aggregate

capacity = dict(evidence.get("capacity_model") or {})
max_core_rps = read_float("JANUSGATE_CAPACITY_MODEL_MAX_CORE_RPS")
if max_core_rps is None:
    max_core_rps = float(capacity.get("max_core_rps", 200.0))
slo_p95 = float(capacity.get("slo_p95_ms", 500.0))
slo_error = float(capacity.get("slo_error_rate_percent", 1.0))
min_headroom = float(capacity.get("min_capacity_headroom_percent", 30.0))
observed_rps = float(aggregate.get("rps", 0.0) or 0.0)
if observed_rps > 0:
    headroom = ((max_core_rps - observed_rps) / observed_rps) * 100.0
else:
    headroom = 0.0
capacity["max_core_rps"] = max_core_rps
capacity["observed_capacity_headroom_percent"] = round(headroom, 1)
result = "pass"
if float(aggregate.get("p95_ms", 0.0)) > slo_p95:
    result = "fail"
if float(aggregate.get("error_rate_percent", 0.0)) > slo_error:
    result = "fail"
if headroom < min_headroom:
    result = "fail"
capacity["result"] = result
evidence["capacity_model"] = capacity

artifact_stdout = os.environ.get(
    "JANUSGATE_LOAD_TEST_ARTIFACT_STDOUT",
    "artifacts/phase5-load-test/stdout.txt",
)
artifact_capacity = os.environ.get(
    "JANUSGATE_LOAD_TEST_ARTIFACT_CAPACITY",
    "artifacts/phase5-load-test/capacity-smoke.txt",
)
evidence["artifact_manifest"] = [
    {"path": artifact_stdout, "content": "runner-output"},
    {"path": artifact_capacity, "content": "capacity-model-output"},
]

field_acceptance = {
    "status": field_mode,
    "purpose": (
        "Filled from live runner summary."
        if has_live_numbers
        else "Studio fill without live aggregate numbers; not field acceptance."
    ),
    "live_runner": "scripts/phase5-core-api-load-test.sh",
    "fill_helper": "scripts/phase5-load-test-fill-evidence.sh",
    "evidence_smoke": "scripts/phase5-load-test-evidence-smoke.sh",
}
if field_mode in {"studio_contract_only", "field_run_pending"}:
    field_acceptance["field_blocker"] = os.environ.get(
        "JANUSGATE_LOAD_TEST_FIELD_BLOCKER",
        (
            "Live load-test URL or bearer credential not provided, or field archive pending. "
            "Keep status 代码已合入，现场未验收."
            if not has_live_numbers
            else "Aggregate numbers filled from runner; target-environment field archive still pending operator sign-off. "
            "Keep status 代码已合入，现场未验收 until QA attaches signed field package."
        ),
    )
elif field_mode == "field_accepted":
    if not has_live_numbers:
        fail("field_accepted requires live aggregate numbers")
else:
    fail(
        "JANUSGATE_LOAD_TEST_FIELD_MODE must be studio_contract_only, "
        f"field_run_pending, or field_accepted; got {field_mode!r}"
    )
evidence["field_acceptance"] = field_acceptance

scan_sensitive(evidence)
output_path.parent.mkdir(parents=True, exist_ok=True)
output_path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(f"wrote_evidence={output_path}")
print(f"field_acceptance_status={field_mode}")
print(f"capacity_result={result}")
print(f"has_live_numbers={str(has_live_numbers).lower()}")
PY

#!/usr/bin/env bash
set -euo pipefail

# E-1（基线 Q-03）：管理端/协作模块独立行覆盖率门禁。
# 全局 80% 门槛之外，对基线点名的低覆盖管理/协作模块单独校验行覆盖率，
# 防止「全局达标、管理端空心」。阈值与范围见 docs/site/testing.md。
#
# 用法：
#   scripts/check-admin-coverage.sh <coverage.json>
#     校验既有 pytest --cov=app --cov-report=json:<file> 的输出（CI 复用全量 Pytest 步骤）。
#   scripts/check-admin-coverage.sh
#     自行在 backend/ 跑全量 pytest 生成覆盖率再校验（需锁定 venv 的 pytest 在 PATH，
#     并按 CI 同样设置 DATABASE_URL/REDIS_URL 等环境变量；真库变量可选）。

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cov_json="${1:-}"

if [[ -z "$cov_json" ]]; then
  cov_json="$repo_root/backend/coverage-admin.json"
  (cd "$repo_root/backend" && pytest -p no:cacheprovider --cov=app --cov-report=json:"$cov_json" -q)
fi

if [[ ! -f "$cov_json" ]]; then
  printf 'Missing coverage json: %s\n' "$cov_json" >&2
  exit 1
fi

python3 - "$cov_json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    data = json.load(handle)
files = data["files"]

# 组名 -> (路径前缀列表, 最低行覆盖率 %)。前缀按 backend/ 相对路径匹配。
GROUPS = {
    "notification_fanout": (["app/services/notification_fanout.py"], 70),
    "session_sharing": (["app/api/session_sharing.py"], 70),
    "rbac": (["app/rbac/", "app/api/rbac.py"], 70),
    "admin_users": (["app/api/admin_users.py"], 70),
    "user_groups": (["app/api/user_groups.py"], 70),
    "governance": (["app/api/governance.py"], 70),
    "notification_channels": (["app/services/notification_channels.py", "app/api/webhook_endpoints.py"], 70),
    "notification_rules": (["app/api/notification_rules.py"], 70),
    "notification_subscriptions": (["app/api/notification_subscriptions.py"], 70),
}

failed = []
print(f"{'module group':<28}{'lines':>10}{'covered':>10}{'pct':>9}{'min':>7}")
for group, (prefixes, minimum) in GROUPS.items():
    statements = 0
    covered = 0
    matched = 0
    for path, entry in files.items():
        normalized = path.replace("\\", "/")
        if any(normalized == prefix or normalized.startswith(prefix) for prefix in prefixes):
            summary = entry["summary"]
            statements += summary["num_statements"]
            covered += summary["covered_lines"]
            matched += 1
    if matched == 0:
        print(f"{group:<28}{'NO FILES MATCHED':>36}")
        failed.append(group)
        continue
    pct = 100.0 * covered / statements if statements else 100.0
    status = "ok" if pct >= minimum else "FAIL"
    print(f"{group:<28}{statements:>10}{covered:>10}{pct:>8.2f}%{minimum:>6}% {status}")
    if pct < minimum:
        failed.append(group)

if failed:
    print(f"Admin coverage gate FAILED for: {', '.join(failed)}", file=sys.stderr)
    sys.exit(1)
print("Admin coverage gate passed.")
PY
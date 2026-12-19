import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_phase5_docs_site_foundation_is_wired_for_operator_handoff() -> None:
    docs_readme = (REPO_ROOT / "docs/README.md").read_text()
    docs_index = (REPO_ROOT / "docs/site/index.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    screenshot_guide = (REPO_ROOT / "docs/site/admin-screenshots.md").read_text()
    screenshot_fixture_path = REPO_ROOT / "docs/site/fixtures/admin-screenshot-data.json"
    screenshot_archive_path = REPO_ROOT / "docs/site/fixtures/admin-screenshot-archive.json"
    runbook_evidence_path = REPO_ROOT / "docs/site/fixtures/operation-runbook-evidence.json"
    license_evidence_path = REPO_ROOT / "docs/site/fixtures/license-operations-evidence.json"
    runtime_alert_evidence_path = (
        REPO_ROOT / "docs/site/fixtures/runtime-alert-evidence.json"
    )
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    export_script = (REPO_ROOT / "scripts/export-openapi-json.sh").read_text()
    build_script_path = REPO_ROOT / "scripts/build-docs-site.sh"
    screenshot_script_path = REPO_ROOT / "scripts/phase5-docs-browser-screenshots-smoke.sh"
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    roadmap = (REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md").read_text()

    assert "docs/site/index.md" in docs_readme
    assert "Phase 5 #t59" in docs_index
    assert "admin.md" in docs_index
    assert "api.md" in docs_index
    assert "runbooks.md" in docs_index
    assert "admin-screenshots.md" in docs_index
    assert "connectors-db.md" in docs_index
    assert "connectors-graphical.md" in docs_index
    assert "zones.md" in docs_index
    assert "operation-runbook-evidence.json" in docs_index
    assert "license-operations-evidence.json" in docs_index
    assert "runtime-alert-evidence.json" in docs_index
    assert "audit-types.md" in docs_index
    assert "job-center.md" in docs_index
    assert "notification-channels.md" in docs_index
    assert "platform-governance.md" in docs_index
    assert "account-automation.md" in docs_index
    assert "radius-auth.md" in docs_index
    assert "email-mfa.md" in docs_index
    assert "sms-mfa.md" in docs_index
    assert "cas-auth.md" in docs_index
    assert "passkey-auth.md" in docs_index
    assert "security-key.md" in docs_index
    assert "saml-auth.md" in docs_index
    assert "SECRET_KEY" in install_guide
    assert "docker compose up --build -d" in install_guide
    assert "helm upgrade --install" in install_guide
    assert "alembic upgrade head" in install_guide
    assert "/health/ready" in install_guide
    assert "pre-install,pre-upgrade" in install_guide
    assert "python -m app.cli create-admin" in install_guide
    assert "JANUSGATE_ADMIN_PASSWORD" in install_guide
    assert "FRONTEND_PORT" in install_guide
    assert "http://localhost:8080" in install_guide
    assert "janusgate-frontend" in install_guide
    assert "frontend.enabled" in install_guide
    assert "License / Edition" in admin_guide
    assert "/api/v1/admin/license-summary" in admin_guide
    assert "External license service evidence" in admin_guide
    assert "截图证据" in admin_guide
    assert "Settings - License / Edition" in screenshot_guide
    assert "Audits - SOC2 report export" in screenshot_guide
    assert "Sessions - recording command timeline" in screenshot_guide
    assert "Tenancy - organization inventory" in screenshot_guide
    assert "Accounts - credential rotation custody" in screenshot_guide
    assert "SSH CA - trust bundle and certificates" in screenshot_guide
    assert "assets/screenshots/admin-settings-license-summary.svg" in screenshot_guide
    assert "assets/screenshots/admin-audits-soc2-export.svg" in screenshot_guide
    assert "assets/screenshots/admin-sessions-recording-timeline.svg" in screenshot_guide
    assert "assets/screenshots/admin-tenancy-organization-inventory.svg" in screenshot_guide
    assert "assets/screenshots/admin-accounts-credential-rotation.svg" in screenshot_guide
    assert "assets/screenshots/admin-ssh-ca-trust-bundle.svg" in screenshot_guide
    assert "frontend/src/pages/mvp-pages.test.tsx" in screenshot_guide
    assert "docs/site/fixtures/admin-screenshot-data.json" in screenshot_guide
    assert "docs/site/fixtures/admin-screenshot-archive.json" in screenshot_guide
    assert "scripts/phase5-docs-browser-screenshots-smoke.sh" in screenshot_guide
    assert "JANUSGATE_CAPTURE_DOC_SCREENSHOTS=1" in screenshot_guide
    screenshot_assets = [
        REPO_ROOT / "docs/site/assets/screenshots/admin-settings-license-summary.svg",
        REPO_ROOT / "docs/site/assets/screenshots/admin-audits-soc2-export.svg",
        REPO_ROOT / "docs/site/assets/screenshots/admin-sessions-recording-timeline.svg",
        REPO_ROOT / "docs/site/assets/screenshots/admin-tenancy-organization-inventory.svg",
        REPO_ROOT / "docs/site/assets/screenshots/admin-accounts-credential-rotation.svg",
        REPO_ROOT / "docs/site/assets/screenshots/admin-ssh-ca-trust-bundle.svg",
    ]
    for screenshot_asset in screenshot_assets:
        assert screenshot_asset.exists()
        assert "<svg" in screenshot_asset.read_text()
    assert "/api/v1/auth/login" in api_docs
    assert "/api/v1/notification-subscriptions/" in api_docs
    assert "通知渠道" in admin_guide
    assert "/api/v1/sessions/" in api_docs
    assert "/api/v1/admin/license-summary" in api_docs
    assert "scripts/export-openapi-json.sh" in api_docs
    assert "Release checklist" in runbooks
    assert "helm rollback" in runbooks
    assert "connection token" in runbooks
    assert "Do not print" in runbooks
    assert "Operation evidence manifest" in runbooks
    assert "License operations evidence manifest" in runbooks
    assert "Runtime alert evidence manifest" in runbooks
    assert "docs/site/fixtures/operation-runbook-evidence.json" in runbooks
    assert "docs/site/fixtures/license-operations-evidence.json" in runbooks
    assert "docs/site/fixtures/runtime-alert-evidence.json" in runbooks
    assert "app.main import app" in export_script
    assert "openapi.json" in export_script
    assert build_script_path.exists()
    build_script = build_script_path.read_text()
    assert "docs-site" in build_script
    assert "openapi.json" in build_script
    assert "index.md" in build_script
    assert "runbooks.md" in build_script
    assert "admin-screenshots.md" in build_script
    assert "assets/screenshots" in build_script
    assert "fixtures/admin-screenshot-data.json" in build_script
    assert "fixtures/admin-screenshot-archive.json" in build_script
    assert "fixtures/operation-runbook-evidence.json" in build_script
    assert "fixtures/license-operations-evidence.json" in build_script
    assert "fixtures/runtime-alert-evidence.json" in build_script
    assert "audit-types.md" in build_script
    assert "job-center.md" in build_script
    assert "notification-channels.md" in build_script
    assert "platform-governance.md" in build_script
    assert "account-automation.md" in build_script
    assert "radius-auth.md" in build_script
    assert "email-mfa.md" in build_script
    assert "sms-mfa.md" in build_script
    assert "cas-auth.md" in build_script
    assert "passkey-auth.md" in build_script
    assert "security-key.md" in build_script
    assert "saml-auth.md" in build_script
    assert "assets/screenshots/live-screenshots/admin-settings-license-summary.png" in build_script
    assert "connectors-db.md" in build_script
    assert "connectors-graphical.md" in build_script
    assert "zones.md" in build_script
    assert "rbac.md" in build_script
    assert "asset-types-protocols.md" in build_script
    assert screenshot_script_path.exists()
    screenshot_script = screenshot_script_path.read_text()
    assert screenshot_fixture_path.exists()
    assert screenshot_archive_path.exists()
    assert runbook_evidence_path.exists()
    assert license_evidence_path.exists()
    assert runtime_alert_evidence_path.exists()
    screenshot_fixture = screenshot_fixture_path.read_text()
    screenshot_archive = screenshot_archive_path.read_text()
    assert "admin-settings-license-summary" in screenshot_fixture
    assert "configured_edition" in screenshot_fixture
    assert "admin-audits-soc2-export" in screenshot_fixture
    assert "worm_content_hash" in screenshot_fixture
    assert "admin-sessions-recording-timeline" in screenshot_fixture
    assert '"label": "Recording ID"' in screenshot_fixture
    assert '"录制回放时间线"' in screenshot_fixture
    assert "password=[REDACTED]" in screenshot_fixture
    assert "admin-tenancy-organization-inventory" in screenshot_fixture
    assert "Tenant A Ops" in screenshot_fixture
    assert "admin-accounts-credential-rotation" in screenshot_fixture
    assert "sec_tenant_a_deploy" in screenshot_fixture
    assert "plaintext-password" in screenshot_fixture
    assert "admin-ssh-ca-trust-bundle" in screenshot_fixture
    assert "Tenant A SSH CA" in screenshot_fixture
    assert "/api/v1/ssh-certificates/5/revoke" in screenshot_fixture
    assert "private_key_secret_id" in screenshot_fixture
    assert "JANUSGATE_CAPTURE_DOC_SCREENSHOTS" in screenshot_script
    assert "docs/site/fixtures/admin-screenshot-data.json" in screenshot_script
    assert "docs/site/fixtures/admin-screenshot-archive.json" in screenshot_script
    assert "playwright" in screenshot_script
    assert "capture_actions" in screenshot_fixture
    assert "must_show" in screenshot_script
    assert "must_not_show" in screenshot_script
    assert "getByRole" in screenshot_script
    assert "getByLabel" in screenshot_script
    assert "live-screenshots" in screenshot_script
    assert "NODE_PATH" in screenshot_script
    assert "replace(/\\.svg$/u, '.png')" in screenshot_script
    assert "admin-settings-license-summary.svg" in screenshot_script
    assert "admin-settings-license-summary.png" in screenshot_script
    assert "admin-audits-soc2-export.svg" in screenshot_script
    assert "admin-sessions-recording-timeline.svg" in screenshot_script
    assert "admin-tenancy-organization-inventory.svg" in screenshot_script
    assert "admin-accounts-credential-rotation.svg" in screenshot_script
    assert "admin-ssh-ca-trust-bundle.svg" in screenshot_script
    assert "janusgate.docs.admin-screenshot-archive.v1" in screenshot_archive
    assert "JANUSGATE_FRONTEND_BASE_URL" in screenshot_archive
    assert "live_browser_capture" in screenshot_archive
    assert "live_output_directory" in screenshot_archive
    assert "assets/screenshots/live-screenshots/admin-settings-license-summary.png" in screenshot_archive
    assert "admin-settings-license-summary" in screenshot_archive
    assert "admin-ssh-ca-trust-bundle" in screenshot_archive
    runbook_evidence = runbook_evidence_path.read_text()
    assert "janusgate.docs.operation-runbook-evidence.v1" in runbook_evidence
    assert "release_checklist" in runbook_evidence
    assert "multi_replica_smoke_checklist" in runbook_evidence
    assert "rollback_checklist" in runbook_evidence
    assert "secret_handling_checklist" in runbook_evidence
    assert "scripts/phase5-release-readiness-smoke.sh" in runbook_evidence
    assert "scripts/phase5-ha-config-smoke.sh" in runbook_evidence
    assert "scripts/phase5-k8s-multi-replica-smoke.sh" in runbook_evidence
    assert "helm rollback" in runbook_evidence
    assert "DATABASE_URL" in runbook_evidence
    license_evidence = license_evidence_path.read_text()
    assert "janusgate.docs.license-operations-evidence.v1" in license_evidence
    assert "external_license_service_sla" in license_evidence
    assert "JANUSGATE_LICENSE_VALIDATION_URL" in license_evidence
    assert "JANUSGATE_LICENSE_VALIDATION_TIMEOUT_SECONDS" in license_evidence
    assert "key_custody_checklist" in license_evidence
    assert "JANUSGATE_LICENSE_VALIDATION_TOKEN" in license_evidence
    assert "license key" in license_evidence
    assert "signing secret" in license_evidence
    runtime_alert_evidence = runtime_alert_evidence_path.read_text()
    assert "janusgate.docs.runtime-alert-evidence.v1" in runtime_alert_evidence
    assert "alertmanager_route_drill" in runtime_alert_evidence
    assert "deploy/monitoring/phase5-runtime-alerts.yaml" in runtime_alert_evidence
    assert "deploy/monitoring/phase5-alertmanager.yaml" in runtime_alert_evidence
    assert "deploy/monitoring/phase5-prometheus.yaml" in runtime_alert_evidence
    assert "studio_redacted_controlled_fire" in runtime_alert_evidence
    assert "promtool check rules" in runtime_alert_evidence
    assert "receiver token" in runtime_alert_evidence
    assert "Alertmanager webhook payload" in runtime_alert_evidence
    assert "scripts/export-openapi-json.sh" in workflow
    assert "scripts/build-docs-site.sh" in workflow
    assert "scripts/phase5-docs-browser-screenshots-smoke.sh" in workflow
    assert "API 前缀" in api_contract
    assert "#t59" in roadmap
    assert "scripts/export-openapi-json.sh" in roadmap
    assert "scripts/build-docs-site.sh" in roadmap
    assert "scripts/phase5-docs-browser-screenshots-smoke.sh" in roadmap
    assert "docs/site/assets/screenshots/live-screenshots/" in roadmap
    assert "真实浏览器 PNG 已完成刷新" in docs_readme
    assert "docs/site/fixtures/operation-runbook-evidence.json" in roadmap
    assert "docs/site/fixtures/license-operations-evidence.json" in roadmap
    assert "docs/site/fixtures/runtime-alert-evidence.json" in roadmap
    assert "docs/site/fixtures/release-drill-evidence.json" in roadmap
    release_drill_evidence = (
        REPO_ROOT / "docs/site/fixtures/release-drill-evidence.json"
    ).read_text()
    assert "janusgate.docs.release-drill-evidence.v1" in release_drill_evidence
    assert "studio_redacted_drill" in release_drill_evidence
    assert "helm_upgrade_rollback_drill" in release_drill_evidence
    assert "phase5-release-upgrade-rollback-drill.sh" in runbook_evidence
    assert "capacity_load_test_checklist" in runbook_evidence
    assert "release_upgrade_rollback_drill_checklist" in runbook_evidence


def test_a4_notification_delivery_and_api_key_docs_are_wired() -> None:
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    notification_docs = (REPO_ROOT / "docs/site/notification-channels.md").read_text()
    openapi = (REPO_ROOT / "docs/site/openapi.json").read_text()

    assert "通知投递循环" in install_guide
    assert "NOTIFICATION_DELIVERY_ENABLED" in install_guide
    assert "janusgate:notification-delivery:scheduler-lock" in install_guide
    assert "at-least-once" in install_guide
    assert "投递 worker" in notification_docs
    assert "NOTIFICATION_DELIVERY_LOCK_TTL_MS" in notification_docs
    assert "dead_letter" in notification_docs
    assert "### API Key" in admin_guide
    assert "X-API-Key" in admin_guide
    assert "DELETE /api/v1/auth/apikeys/{key_id}" in admin_guide
    assert "## API Key 鉴权" in api_docs
    assert "X-API-Key: <key_id>:<secret>" in api_docs
    assert "GET /api/v1/auth/apikeys" in api_docs
    assert "能力边界" in api_docs
    assert "不能管理登录凭据" in api_docs
    assert "严格 Authorization 语义" in api_docs
    assert "能力边界" in admin_guide
    assert "不能管理登录凭据" in admin_guide
    assert '"/api/v1/auth/apikeys/{key_id}"' in openapi
    assert '"X-API-Key"' in openapi


def test_a5_install_manual_and_roadmap_drift_is_fixed() -> None:
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()

    # 初始管理员口令示例不得把明文内联赋值留在 shell 历史。
    assert "read -rs" in install_guide
    assert "JANUSGATE_ADMIN_PASSWORD='" not in install_guide
    assert "export JANUSGATE_ADMIN_PASSWORD" in install_guide
    assert "docker compose exec -T -e JANUSGATE_ADMIN_PASSWORD" in install_guide

    # API Key 失败限流措辞如实：无独立失败限流，也无全局限流兜底。
    # C-9 已移除未接线的全局限流死配置，旧配置名不得再作为配置说明出现。
    assert "依赖全局限流" not in api_docs
    assert "依赖全局限流" not in admin_guide
    assert "没有全局限流兜底" in api_docs
    assert "没有全局限流兜底" in admin_guide
    assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in api_docs
    assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in admin_guide
    assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in env_example

    # Helm 默认前端镜像未发布的事实必须写明。
    assert "尚未发布" in install_guide
    assert "frontend.enabled=false" in install_guide

    # SIEM 桩与通知投递循环在审计/runbook 文档中标明。
    assert "SIEM 投递当前是桩" in audit_types
    assert "SiemDeliveryClient" in audit_types
    assert "通知投递定时循环" in audit_types
    assert "通知投递定时循环" in runbooks
    assert "janusgate:notification-delivery:scheduler-lock" in runbooks

    # 任务书：A-5 行、刷新后的统计口径与 openapi CI 比对口径。
    # 不硬编码精确 collected 条数，避免统计刷新被门禁反向阻断。
    assert "A-5 修订安装手册与任务书状态" in roadmap
    assert "均已通过独立审核" in roadmap
    assert "collected" in roadmap
    # 统计日期随刷新变化，门禁只断言存在带日期的统计行，不锁具体日期阻断刷新。
    assert re.search(r"2026-12-\d{2} 统计", roadmap)
    assert "pytest --collect-only" in roadmap
    assert "pglast" in roadmap
    assert "CI 仍不比对该文件" not in roadmap
    assert "git diff --exit-code -- docs/site/openapi.json" in roadmap

    assert "FRONTEND_PORT=8080" in env_example


def test_b1_refresh_rotation_docs_are_wired() -> None:
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    assert "## 令牌刷新与轮换" in api_docs
    assert "POST /api/v1/auth/token/refresh" in api_docs
    assert "query 参数不再是有效凭据" in api_docs
    assert "轮换" in api_docs
    assert "重用检测" in api_docs
    assert "auth.refresh.reused" in api_docs
    assert "前端尚未接入" not in api_docs
    assert "fail-closed" in api_docs
    assert "auth.refresh.reused" in admin_guide
    assert "接受 JSON body 里的 `refresh_token`" in admin_guide
    assert "HttpOnly cookie" in admin_guide
    assert "auth.refresh.reused" in audit_types
    assert "不记令牌原文" in audit_types
    assert "SET NX" in api_contract
    assert "B-1 refresh 改 POST body + 轮换/拉黑/重用检测" in roadmap

    operation = openapi["paths"]["/api/v1/auth/token/refresh"]["post"]
    assert "requestBody" in operation
    # C-7：body 可选（浏览器走 HttpOnly cookie），query 仍不是凭据。
    assert operation["requestBody"].get("required", False) is False
    assert all(
        not (param.get("in") == "query" and param.get("name") == "refresh_token")
        for param in operation.get("parameters", [])
    )
    schema = openapi["components"]["schemas"]["RefreshTokenRequest"]
    assert "refresh_token" in schema["properties"]
    assert "refresh_token" not in schema.get("required", [])


def test_b2_frontend_refresh_and_logout_docs_are_wired() -> None:
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    assert "## 登出与会话吊销" in api_docs
    assert "前端已接入（B-2）" in api_docs
    assert "single-flight" in api_docs
    assert "过期 access 也能登出" in api_docs
    assert "不可伪造/越权" in api_docs
    assert "无破坏迁移" in api_docs
    assert "允许已过期的 access token" in admin_guide
    assert "B-2 前端接入 refresh + 登出必吊销 sid" in roadmap
    assert "logout_user" in roadmap
    assert "前端尚未接入 refresh" not in roadmap

    operation = openapi["paths"]["/api/v1/auth/logout"]["post"]
    assert "允许已过期的 access token" in operation["description"]
    assert "requestBody" not in operation


def test_b3_permission_immediacy_docs_are_wired() -> None:
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    rbac_docs = (REPO_ROOT / "docs/site/rbac.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    assert "## 权限即时生效（B-3）" in api_docs
    assert "perm_ver" in api_docs
    assert "permissions_version" in api_docs
    assert "不产生额外 401" in api_docs
    assert "single-flight" in api_docs  # B-2 刷新配合说明仍在
    assert "### 权限即时生效（B-3）" in admin_guide
    assert "UPDATE users SET permissions_version = permissions_version + 1" in admin_guide
    assert "不像 JWT 那样快照 30 分钟" not in admin_guide
    assert "权限即时生效（B-3）" in rbac_docs
    assert "b3v1a2b3c4d5" in rbac_docs
    assert "perm_ver" in api_contract
    assert "B-3 权限即时性（权限版本/截止线）" in roadmap
    assert "b3v1a2b3c4d5" in roadmap
    assert "待负责人审核" in roadmap  # B-3 行状态


def test_b4_command_filter_hardening_docs_are_wired() -> None:
    acl_docs = (REPO_ROOT / "docs/site/acl-command-filter.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    index_docs = (REPO_ROOT / "docs/site/index.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 定位澄清：纵深防御而非强安全边界，真正管控依赖授权/最小权限/审计/审批。
    assert "纵深防御" in acl_docs
    assert "不是强安全边界" in acl_docs
    assert "最小权限" in acl_docs
    assert "会话录制与审计" in acl_docs
    assert "别名" in acl_docs

    # 高危默认拒绝与 fail-closed 语义、白名单出口必须写明。
    assert "COMMAND_HIGH_RISK_DEFAULT_DENY" in acl_docs
    assert "COMMAND_EMPTY" in acl_docs
    assert "COMMAND_TOO_LONG" in acl_docs
    assert "COMMAND_PARSE_FAILED" in acl_docs
    assert "COMMAND_COMPLEXITY_LIMIT" in acl_docs
    assert "fail-closed" in acl_docs
    assert "白名单出口" in acl_docs
    assert "逐段" in acl_docs
    # 复审修复面与残留绕过面如实声明（P2-5 / P2-N3）。
    assert "续接" in acl_docs
    assert "ANSI-C" in acl_docs
    assert "dollar-quoting" in acl_docs
    assert "花括号组" in acl_docs
    assert "部分收口" in acl_docs
    # 三轮：仅显式协议路由（无首词启发式）、元命令/文件执行、explain_trace 不落审计。
    assert "不做 SQL 首关键词启发式" in acl_docs
    assert "--system" in acl_docs
    assert "sql_file_unknown" in acl_docs or "默认拒绝，白名单可解" in acl_docs
    assert "不落审计" in acl_docs
    assert "command_sha256" in acl_docs
    assert "COMMAND_HIGH_RISK_DEFAULT_DENY" in api_docs
    assert "纵深防御" in api_docs
    assert "纵深防御" in index_docs

    # 任务书：B-4 行与 S-03 部分收口条目。
    assert "B-4 命令过滤定位澄清 + 高危默认拒绝 + 对抗用例" in roadmap
    assert "S-03" in roadmap
    assert "command_normalization" in roadmap
    assert "部分收口" in roadmap
    assert "移除 SQL 首词启发式" in roadmap


def test_b5_mfa_challenge_verify_before_consume_docs_are_wired() -> None:
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    # 先验码后消费、错误码可重试、一次性原子消费与 fail-closed 必须写明。
    assert "## 2FA 挑战票据：先验码后消费（B-5）" in api_docs
    assert "错误验证码不消费票据" in api_docs
    assert "一次性原子消费" in api_docs
    assert "mfa:challenge:consumed:{jti}" in api_docs
    assert "fail-closed" in api_docs
    # 各方法差异与 S-12 边界如实声明。
    assert "TOTP 全局防重放" in api_docs
    assert "邮件/短信验证码本身是一次性的" in api_docs
    assert "### 2FA 挑战票据（B-5）" in admin_guide
    assert "先验码、验码成功后才原子消费" in admin_guide
    assert "验码成功后才原子消费（B-5）" in api_contract

    # 任务书：B-5 行与 S-10 收口条目。
    assert "B-5 2FA 票据验码后消费" in roadmap
    assert "S-10" in roadmap

    # 接口契约不变：login/2fa 仍是 Login2FARequest body + TokenResponse。
    operation = openapi["paths"]["/api/v1/auth/login/2fa"]["post"]
    assert "requestBody" in operation
    assert "200" in operation["responses"]
    assert "先验证码" in operation["description"]


def test_b6_audit_write_closure_and_siem_declaration_docs_are_wired() -> None:
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    # 通用审计写入口收口：仅服务端钩子写入，audit:write 语义收窄。
    assert "## 审计写入收口与 SIEM 投递状态（B-6）" in api_docs
    assert "通用审计写接口已移除" in api_docs
    assert "通用审计写接口已移除" in audit_types
    assert "通用审计写接口已移除" in admin_guide
    assert "仅由服务端内部钩子写入" in api_contract
    assert "不再对应任意审计事件写入" in audit_types
    assert "不再对应任意审计事件写入" in admin_guide
    assert "metadata 全部由服务端构造" in audit_types
    # 负向断言：保留通用写入口的旧表述不得再出现。
    assert "另保留 `POST /api/v1/audits/operate-logs`" not in audit_types
    assert "`POST /api/v1/audits/activity-logs`；登录" not in audit_types
    assert "审计事件创建、检索" not in api_contract

    # SIEM 明确声明：not_configured 诚实状态、后门移除、真实外投留待 C-3。
    assert "SIEM 投递当前是桩" in audit_types
    assert "当前事件不会离开本系统" in audit_types
    assert "not_configured" in audit_types
    assert "not_configured" in admin_guide
    assert "not_configured" in runbooks
    assert "not_configured" in api_contract
    assert "force_siem_failure" in audit_types
    assert "测试钩子已移除" in audit_types
    assert "C-3" in audit_types
    assert "仅约束落库错误值" in runbooks
    # 负向断言：旧后门触发表述不得再出现。
    assert "除测试钩子" not in audit_types
    assert "测试钩子 `force_siem_failure`（抛" not in audit_types

    # 任务书：B-6 行与 S-04/S-07 收口条目。
    assert "B-6 审计写入收口与 SIEM 真实投递/明确声明" in roadmap
    assert "S-04" in roadmap
    assert "S-07" in roadmap
    assert "not_configured" in roadmap

    # 契约：三个通用写 POST 不存在、GET 保留、枚举含 not_configured。
    for path in (
        "/api/v1/audits/events",
        "/api/v1/audits/operate-logs",
        "/api/v1/audits/activity-logs",
    ):
        assert "post" not in openapi["paths"][path]
        assert "get" in openapi["paths"][path]
    assert "not_configured" in openapi["components"]["schemas"]["SiemDeliveryStatus"]["enum"]
    assert "AuditEventCreate" not in openapi["components"]["schemas"]
    assert "TypedAuditLogCreate" not in openapi["components"]["schemas"]


def test_b7_tenant_and_directory_permission_docs_are_wired() -> None:
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    # 三处修复的新表述：test-connection 租户边界、用户目录权限收紧 + 分页、secret_records 租户列。
    assert "## 租户与接口权限修复（B-7）" in api_docs
    assert "### 租户与接口权限修复（B-7）" in admin_guide
    assert "只在调用者租户作用域内解析" in api_docs
    assert "不发起任何探测" in api_docs
    assert "管理员也只在本租户范围内" in api_docs
    assert "不再允许默认 `assets:read`" in api_docs
    assert "USERS_NOT_FOUND" in api_docs
    assert "USERS_NOT_FOUND" in api_contract
    assert "username asc, id asc" in api_docs
    assert "逐页拉全目录" in api_docs
    assert "b7v1a2b3c4d5" in api_docs
    assert "b7v1a2b3c4d5" in admin_guide
    assert "b7v1a2b3c4d5" in install_guide
    assert "b7v1a2b3c4d5" in api_contract
    assert "SECRET_NOT_FOUND" in api_docs
    assert "SECRET_TENANT_REQUIRED" in api_docs
    assert "回填" in install_guide
    assert "孤儿行回退 `default`" in admin_guide
    assert "不丢数据" in install_guide
    # 负向断言：旧的用户目录无权限/无分页误导表述不得再出现。
    assert "租户用户目录：LoginACL 与资产授权「谁能连」共用。不含密码哈希。" not in api_docs
    assert (
        "租户用户目录：LoginACL 与资产授权「谁能连」共用。不含密码哈希。"
        not in openapi["paths"]["/api/v1/users/"]["get"]["description"]
    )

    # 任务书：B-7 行、S-09 收口条目与已通过独立审核（复审 PASS）口径。
    assert "B-7 租户与接口权限修复" in roadmap
    assert "S-09" in roadmap
    b7_row = next(
        line for line in roadmap.splitlines() if line.startswith("| B-7 租户与接口权限修复")
    )
    assert "已通过独立审核" in b7_row
    assert "PASS" in b7_row
    assert "b7v1a2b3c4d5" in roadmap

    # 契约：用户目录分页参数与响应字段；test-connection 描述含租户边界。
    users_op = openapi["paths"]["/api/v1/users/"]["get"]
    params = {item["name"]: item for item in users_op["parameters"]}
    assert params["limit"]["schema"]["default"] == 50
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["maximum"] == 200
    assert params["offset"]["schema"]["default"] == 0
    assert params["offset"]["schema"]["minimum"] == 0
    directory_schema = openapi["components"]["schemas"]["UserDirectoryListResponse"]
    assert {"items", "total", "limit", "offset"} <= set(directory_schema["required"])
    assert "limit" in directory_schema["properties"]
    assert "offset" in directory_schema["properties"]
    test_conn = openapi["paths"]["/api/v1/assets/test-connection"]["post"]
    assert "租户作用域" in test_conn["description"]


def test_c1_locked_dependencies_and_ci_docs_are_wired() -> None:
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    pyproject = (REPO_ROOT / "backend/pyproject.toml").read_text()
    workflow = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 安装手册：本地开发与依赖锁定章节，locked 安装与锁校验、升级流程、pglast 口径。
    assert "## 本地开发与依赖锁定（C-1）" in install_guide
    assert "uv sync --frozen --extra dev" in install_guide
    assert "uv lock --check" in install_guide
    assert "uv lock" in install_guide
    assert "pglast" in install_guide
    assert "test_cleanup_sql_parse.py" in install_guide
    assert "Select[tuple[T]]" in install_guide
    # dev 工具精确 pin（锁定具体版本，防漂移）。
    assert "mypy==2.4.0" in pyproject
    assert "ruff==0.15.20" in pyproject
    # admin 运维门禁与 runbook 升级流程引用 locked 环境。
    assert "uv sync --frozen --extra dev" in admin_guide
    assert "uv lock --check" in admin_guide
    assert "## 依赖与工具链升级（C-1）" in runbooks
    assert "uv lock" in runbooks
    # CI 用 setup-uv + 锁校验 + locked 安装；旧的未锁 pip 安装不再出现。
    assert "astral-sh/setup-uv@" in workflow
    assert "uv lock --check" in workflow
    assert "uv sync --frozen --extra dev" in workflow
    assert 'pip install -e ".[dev]"' not in workflow
    # 任务书：C-1 行与第 46 条；C-1 已通过独立审核（负责人同步后的稳定口径，
    # 不锁「待独立审核」这类临时措辞）；旧的「待专刀刷新」误导表述不再出现。
    assert "C-1 修 mypy" in roadmap
    assert "已通过独立审核" in roadmap
    assert "46." in roadmap
    assert "待专刀刷新" not in roadmap


def test_c2_real_pg_redis_ci_and_docs_are_wired() -> None:
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    migration_script = (REPO_ROOT / "scripts/check-migrations.sh").read_text()
    workflow_text = (REPO_ROOT / ".github/workflows/ci.yml").read_text()
    workflow = yaml.safe_load(workflow_text)
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 安装手册：C-2 章节、环境变量与 skip/强制语义、本地 Docker 跑法、真库迁移门禁。
    assert "## 真实 PG/Redis 集成测试（C-2）" in install_guide
    assert "JANUSGATE_REAL_PG_URL" in install_guide
    assert "JANUSGATE_REAL_REDIS_URL" in install_guide
    assert "JANUSGATE_REQUIRE_REAL_SERVICES" in install_guide
    assert "JANUSGATE_PG_MIGRATION_URL" in install_guide
    assert "postgres:16-alpine" in install_guide
    assert "redis:7-alpine" in install_guide
    assert "test_real_services_integration.py" in install_guide
    assert "FLUSHDB" in install_guide
    assert "skip" in install_guide
    assert "fail" in install_guide
    assert "Q-02" in install_guide
    # runbooks 与 admin 同步 C-2 门禁口径。
    assert "## 真实 PG/Redis 门禁与集成测试（C-2）" in runbooks
    assert "JANUSGATE_REQUIRE_REAL_SERVICES" in runbooks
    assert "pg_indexes" in runbooks
    assert "C-2" in admin_guide
    assert "JANUSGATE_REQUIRE_REAL_SERVICES" in admin_guide

    # 迁移脚本：PG 连接串开关与 PG 专有对象真实校验，sqlite 默认保留。
    assert "JANUSGATE_PG_MIGRATION_URL" in migration_script
    assert "ix_session_command_events_search_vector" in migration_script
    assert "USING gin" in migration_script
    assert "sqlite+aiosqlite" in migration_script

    # CI 事实：backend-quality 含 PG16/Redis7 service 与强制开关（结构化断言）。
    services = workflow["jobs"]["backend-quality"]["services"]
    assert services["postgres"]["image"].startswith("postgres:16-alpine@sha256:")
    assert services["redis"]["image"].startswith("redis:7-alpine@sha256:")
    assert "pg_isready" in services["postgres"]["options"]
    assert "redis-cli ping" in services["redis"]["options"]
    assert "JANUSGATE_REQUIRE_REAL_SERVICES" in workflow_text
    steps = workflow["jobs"]["backend-quality"]["steps"]
    pytest_step = next(step for step in steps if step.get("name") == "Pytest")
    assert pytest_step["env"]["JANUSGATE_REQUIRE_REAL_SERVICES"] == "1"
    assert any(
        step.get("name") == "Alembic migration consistency on PostgreSQL 16" for step in steps
    )

    # 任务书：C-2 行、第 47 条、Q-02 收口口径（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-2 CI 增加 PG16 + Redis7 service" in roadmap
    assert "47." in roadmap
    assert "Q-02" in roadmap
    assert "test_real_services_integration" in roadmap
    # 复审修复：P2-1 真实缺陷立项（第 48 条）与截止线整秒对齐、确定性单元用例。
    assert "48." in roadmap
    assert "test_cutoff_second_granularity" in roadmap
    assert "整秒" in roadmap
    assert "test_cutoff_second_granularity" in install_guide
    assert "postgresql+asyncpg" in install_guide


def test_c3_audit_chain_hardening_docs_are_wired() -> None:
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    # HMAC 密钥化 / 算法版本 / 存量兼容：四处文档与契约同口径。
    assert "## 审计链加固（C-3）" in audit_types
    assert "## 审计账本加固与异步投递（C-3）" in api_docs
    assert "### 审计账本加固（C-3）" in admin_guide
    assert "## 审计链校验与 SIEM outbox 运维（C-3）" in runbooks
    for doc in (audit_types, admin_guide, runbooks, api_docs, install_guide):
        assert "AUDIT_CHAIN_HMAC_SECRET" in doc
    assert "hash_algorithm" in audit_types
    assert "hash_algorithm" in api_docs
    assert "hash_algorithm" in api_contract
    assert "hmac-sha256" in audit_types
    assert "legacy" in audit_types
    assert "不静默降级为无密钥 SHA-256" in audit_types
    assert "不同于 `SECRET_KEY`" in admin_guide
    assert "c3v1a2b3c4d5" in admin_guide
    assert "c3v1a2b3c4d5" in install_guide
    assert "c3v1a2b3c4d5" in api_contract

    # 锚定 / 只读校验入口 / 篡改检测问题码。
    assert "audit_chain_anchors" in audit_types
    assert "audit_chain_anchors" in admin_guide
    assert "verify-audit-chain" in audit_types
    assert "verify-audit-chain" in admin_guide
    assert "verify-audit-chain" in runbooks
    assert "verify-audit-chain" in api_docs
    assert "AUDIT_CHAIN_TAIL_TRUNCATED" in audit_types
    assert "AUDIT_CHAIN_TAIL_TRUNCATED" in runbooks
    assert "AUDIT_CHAIN_ANCHOR_MISSING" in audit_types
    assert "密钥轮换" in runbooks

    # outbox 异步投递：pending/dead_letter、独立循环、首条重试稳定码。
    assert "dead_letter" in audit_types
    assert "dead_letter" in api_docs
    assert "dead_letter" in api_contract
    assert "AUDIT_SIEM_DELIVERY_ENABLED" in audit_types
    assert "AUDIT_SIEM_DELIVERY_ENABLED" in admin_guide
    assert "AUDIT_SIEM_DELIVERY_ENABLED" in runbooks
    assert "AUDIT_CHAIN_APPEND_CONFLICT" in audit_types
    assert "AUDIT_CHAIN_APPEND_CONFLICT" in api_docs
    assert "at-least-once" in runbooks
    assert "pending" in api_contract
    # 负向断言：outbox 已落地，旧的「留待 C-3」误导表述不得再出现。
    for doc in (audit_types, admin_guide, runbooks, api_docs):
        assert "真实 SIEM 投递与 outbox 解耦为后续项（C-3）" not in doc
        assert "真实 SIEM 投递与 outbox 解耦是后续项（C-3）" not in doc

    # 任务书：C-3 行与第 49 条（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-3 审计账本加固" in roadmap
    assert "49." in roadmap
    assert "S-04" in roadmap

    # 契约：枚举扩展 dead_letter、AuditEvent 新增 hash_algorithm，既有路径不丢失。
    assert "dead_letter" in openapi["components"]["schemas"]["SiemDeliveryStatus"]["enum"]
    assert "hash_algorithm" in openapi["components"]["schemas"]["AuditEvent"]["properties"]
    assert "get" in openapi["paths"]["/api/v1/audits/events"]


def test_c4_field_encryption_docs_are_wired() -> None:
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi_text = (REPO_ROOT / "docs/site/openapi.json").read_text()

    # 密钥分离 / 版本化密文 / legacy 过渡：四处文档与契约同口径。
    assert "### 字段加密密钥与 fail-closed（C-4）" in admin_guide
    assert "## 字段加密密钥轮换与存量重加密（C-4）" in runbooks
    assert "## 字段加密 fail-closed 语义（C-4）" in api_docs
    assert "## 字段加密密钥环（C-4）" in install_guide
    for doc in (admin_guide, runbooks, api_docs, install_guide):
        assert "FIELD_ENCRYPTION_KEYS" in doc
        assert "FIELD_ENCRYPTION_ACTIVE_KEY_ID" in doc
        assert "FIELD_ENCRYPTION_LEGACY_ENABLED" in doc
        assert "v1:<key_id>:" in doc
    assert "FIELD_ENCRYPTION_KEYS" in api_contract
    assert "独立于 `SECRET_KEY`" in admin_guide
    assert "不静默降级" in install_guide

    # 存量兼容与旧密钥/legacy 废除前置条件。
    assert "legacy" in admin_guide
    assert "废除" in runbooks
    assert "rotate-field-encryption" in runbooks
    assert "rotate-field-encryption" in admin_guide
    assert "rotate-field-encryption" in install_guide
    assert "rotate-field-encryption" in api_contract
    assert "--dry-run" in runbooks
    assert "幂等" in runbooks or "无副作用" in runbooks

    # fail-closed：稳定码与调用点口径，不再静默返回密文。
    for code in (
        "FIELD_CIPHERTEXT_MALFORMED",
        "FIELD_KEY_UNKNOWN",
        "FIELD_DECRYPTION_FAILED",
        "FIELD_LEGACY_DECRYPTION_DISABLED",
    ):
        assert code in admin_guide
        assert code in runbooks
    assert "OIDC_CLIENT_SECRET_UNDECRYPTABLE" in admin_guide
    assert "OAUTH2_CLIENT_SECRET_UNDECRYPTABLE" in admin_guide
    assert "CHANNEL_CREDENTIAL_UNDECRYPTABLE" in admin_guide
    assert "CHANNEL_CREDENTIAL_UNDECRYPTABLE" in api_contract
    assert "不再把密文当明文返回" in api_docs or "不再把密文当明文返回" in api_contract

    # 不新增迁移、列宽已验证：唯一 head 仍是 c3v1a2b3c4d5。
    assert "不新增迁移" in admin_guide or "不新增数据库迁移" in install_guide
    assert "c3v1a2b3c4d5" in install_guide
    assert "String(200)" in admin_guide
    assert "String(200)" in install_guide

    # 契约不新增敏感字段：加密列与密钥配置不进 OpenAPI。
    for leaked in ("totp_secret", "client_secret_encrypted", "credential_encrypted", "FIELD_ENCRYPTION"):
        assert leaked not in openapi_text

    # 任务书：C-4 行与第 50 条（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-4" in roadmap
    assert "50." in roadmap
    assert "S-05" in roadmap


def test_c5_compliance_guardrails_docs_are_wired() -> None:
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    openapi_text = (REPO_ROOT / "docs/site/openapi.json").read_text()

    # 生产护栏：三处文档同口径（强制 provider、必填校验、fail-fast、开发边界）。
    assert "## 合规报表生产护栏（C-5）" in install_guide
    assert "### 合规报表生产护栏（C-5）" in admin_guide
    assert "## 合规报表生产护栏（C-5）" in runbooks
    for doc in (admin_guide, runbooks, install_guide):
        for name in (
            "COMPLIANCE_REPORT_SIGNER_PROVIDER",
            "COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER",
            "COMPLIANCE_REPORT_WORM_ARCHIVE_URL",
            "COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN",
            "COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS",
        ):
            assert name in doc
        assert "aws-kms" in doc
        assert "external-http" in doc
        assert "local-hmac" in doc
        assert "memory" in doc
    assert "fail-fast" in install_guide
    assert "不回显" in install_guide or "不回显" in admin_guide

    # Helm 分流：非敏感 config.*，敏感只进 secret.*/existingSecret。
    assert "config.complianceReportSignerProvider" in install_guide
    assert "config.complianceReportWormArchiveUrl" in install_guide
    assert "secret.complianceReportWormArchiveToken" in install_guide
    assert "secret.complianceReportExternalHmacSecret" in install_guide
    assert "existingSecret" in install_guide
    assert "complianceReportWormArchiveToken" in admin_guide

    # Compose 生产部署必须显式设置 APP_ENV=production：compose 经 env_file 注入、
    # 不内置该默认，.env.example 是本地开发示例；未显式设置则护栏不生效。
    for doc in (install_guide, admin_guide, runbooks):
        assert "Compose 生产部署必须" in doc
        assert "显式设置 `APP_ENV=production`" in doc
    assert "本地开发示例" in install_guide
    assert "护栏不生效" in install_guide
    env_example = (REPO_ROOT / ".env.example").read_text()
    assert "APP_ENV=production" in env_example
    assert "本地开发示例" in env_example

    # outbox 事务边界：claim → 事务外投递 → 更新；慢外呼不阻塞同租户追加。
    for doc in (runbooks, audit_types, admin_guide):
        assert "claim" in doc
        assert "事务外投递" in doc
        assert "不持有数据库行" in doc or "不持有数据库行/表锁" in doc
    # 负向断言：旧的「持锁外呼已知边界/接入前应改」误导表述不得再出现。
    for doc in (runbooks, audit_types, admin_guide):
        assert "接入真实 SIEM 客户端前应改为短事务" not in doc
        assert "已知边界（真实客户端接入前必读）" not in doc

    # 归属记录：真实 SIEM 端点与其余 SECRET_KEY 派生用途留后续独立任务。
    assert "后续独立任务" in runbooks
    assert "后续独立任务" in audit_types
    assert "后续独立密钥化任务" in admin_guide

    # 契约不泄露合规配置（配置项不进 OpenAPI）。
    assert "COMPLIANCE_REPORT" not in openapi_text

    # 任务书：C-5 行与第 44/49/50 条（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-5" in roadmap
    assert "44." in roadmap
    assert "49." in roadmap
    assert "50." in roadmap
    assert "S-07" in roadmap


def test_c6_connector_trust_docs_are_wired() -> None:
    trust = (REPO_ROOT / "docs/site/connectors-trust.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    index = (REPO_ROOT / "docs/site/index.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    architecture = (REPO_ROOT / "docs/architecture/03-connector-api-v2.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    # 专属文档页进 manifest 与导航，且构建脚本真实拷贝（防 manifest 列入却漏拷成死链）。
    assert "connectors-trust.md" in build_script
    assert "connectors-trust.md" in index
    assert (
        'cp "$repo_root/docs/site/connectors-trust.md" "$output_abs/connectors-trust.md"'
        in build_script
    )
    # 结构断言：manifest 列出的每个页面都有对应 cp 行（同类漏拷回归门禁）。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"
    assert "### 连接器信任模型与 enrollment token（C-6）" in admin_guide
    assert "## 连接器信任模型（C-6）" in api_docs

    # 一次性/摘要存储/绑定强制/原子消费/边界同口径。
    for doc in (trust, admin_guide, api_docs):
        assert "enrollment-tokens" in doc
        assert "/enroll" in doc
        assert "sha256" in doc.lower()
        assert "ENROLLMENT_TOKEN_ALREADY_USED" in doc
        assert "ENROLLMENT_TOKEN_BINDING_MISMATCH" in doc
    assert "connector_enrollment_tokens" in trust
    assert "used_at IS NULL" in trust
    assert "非硬件远程证明" in trust or "不是硬件远程证明" in trust
    assert "c6v1a2b3c4d5" in trust
    assert "c6v1a2b3c4d5" in install_guide
    assert "C-6 升级说明" in install_guide
    assert "c6v1a2b3c4d5" in api_contract
    assert "c6v1a2b3c4d5" in architecture
    assert "enrollment-tokens" in api_contract
    assert "/api/v1/connectors/enroll" in api_contract

    # 契约：新安全路径暴露，旧免 token 直建路径与 ConnectorCreate 已移除。
    paths = openapi["paths"]
    assert "post" in paths["/api/v1/connectors/enrollment-tokens"]
    assert "post" in paths["/api/v1/connectors/enroll"]
    assert "post" not in paths.get("/api/v1/connectors/", {})
    assert "ConnectorCreate" not in openapi["components"]["schemas"]
    assert "ConnectorEnrollmentTokenResponse" in openapi["components"]["schemas"]
    assert "ConnectorEnrollRequest" in openapi["components"]["schemas"]
    # 注册响应不泄露秘密字段。
    connector_props = openapi["components"]["schemas"]["ConnectorResponse"]["properties"]
    for leaked in ("enrollment_token", "attestation_digest", "private_key"):
        assert leaked not in connector_props

    # 任务书：C-6 行与第 51 条（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-6" in roadmap
    assert "51." in roadmap
    assert "S-06" in roadmap


def test_c7_token_storage_security_headers_and_menu_docs_are_wired() -> None:
    auth_security = (REPO_ROOT / "docs/site/auth-security.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    rbac_docs = (REPO_ROOT / "docs/site/rbac.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    index = (REPO_ROOT / "docs/site/index.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    openapi = json.loads((REPO_ROOT / "docs/site/openapi.json").read_text())

    # 专属文档页进 manifest 与导航，且构建脚本真实拷贝（C-6 教训：cp 与 manifest 缺一不可）。
    assert "auth-security.md" in index
    assert (
        'cp "$repo_root/docs/site/auth-security.md" "$output_abs/auth-security.md"'
        in build_script
    )
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    assert "auth-security.md" in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"

    # 存储评审与 cookie 契约同口径。
    for doc in (auth_security, admin_guide, api_docs, api_contract):
        assert "janusgate_refresh" in doc
        assert "HttpOnly" in doc
        assert "SameSite=Strict" in doc or "SameSite" in doc
    assert "localStorage" in auth_security
    assert "方案对比" in auth_security
    assert "残余风险" in auth_security
    assert "/api/v1/auth" in auth_security
    assert "Secure" in auth_security
    assert "CSRF" in auth_security
    assert "菜单权限收敛" in auth_security
    assert "### 令牌存储、安全头与菜单收敛（C-7）" in admin_guide
    assert "### 认证会话的部署要求（C-7）" in install_guide
    assert "menu_permissions" in rbac_docs
    assert "menu_permissions" in api_contract

    # 安全头：后端中间件接线与文档口径。
    main_source = (REPO_ROOT / "backend/app/main.py").read_text()
    assert "SecurityHeadersMiddleware" in main_source
    assert "AuthCookieHygieneMiddleware" in main_source
    headers_source = (REPO_ROOT / "backend/app/core/security_headers.py").read_text()
    assert "X-Content-Type-Options" in headers_source
    assert "Strict-Transport-Security" in headers_source
    assert "default-src 'none'" in headers_source
    assert "nosniff" in install_guide
    assert "Strict-Transport-Security" in install_guide

    # 前端：令牌不落 web storage、菜单映射存在、过时 MVP 标识移除。
    auth_context = (REPO_ROOT / "frontend/src/auth/AuthContext.tsx").read_text()
    client_source = (REPO_ROOT / "frontend/src/api/client.ts").read_text()
    app_shell = (REPO_ROOT / "frontend/src/components/AppShell.tsx").read_text()
    login_page = (REPO_ROOT / "frontend/src/pages/LoginPage.tsx").read_text()
    for source in (auth_context, client_source):
        assert "janusgate-access-token" not in source
        assert "janusgate-refresh-token" not in source
    assert "credentials: 'include'" in client_source
    assert "MENU_ROUTES" in app_shell
    assert "menu_permissions" in app_shell
    assert "Phase 3 MVP" not in app_shell
    assert "Phase 3 MVP" not in login_page
    screenshot_script = (
        REPO_ROOT / "scripts/phase5-docs-browser-screenshots-smoke.sh"
    ).read_text()
    assert "janusgate-access-token" not in screenshot_script

    # 契约：/auth/me 菜单字段、refresh body 可选、query 仍非凭据。
    me_schema = openapi["components"]["schemas"]["UserMeResponse"]
    assert me_schema["properties"]["menu_permissions"]["type"] == "array"
    operation = openapi["paths"]["/api/v1/auth/token/refresh"]["post"]
    assert operation["requestBody"].get("required", False) is False
    assert all(
        not (param.get("in") == "query" and param.get("name") == "refresh_token")
        for param in operation.get("parameters", [])
    )

    # 任务书：C-7 行与第 52 条（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-7" in roadmap
    assert "52." in roadmap
    assert "S-08" in roadmap
    assert "Q-05" in roadmap


def test_c8_s12_s13_security_hardening_docs_are_wired() -> None:
    auth_security = (REPO_ROOT / "docs/site/auth-security.md").read_text()
    ssh_docs = (REPO_ROOT / "docs/site/connectors-ssh.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    index = (REPO_ROOT / "docs/site/index.md").read_text()
    deploy_readme = (REPO_ROOT / "deploy/README.md").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    config_source = (REPO_ROOT / "backend/app/core/config.py").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    values = yaml.safe_load((REPO_ROOT / "deploy/helm/janusgate/values.yaml").read_text())
    configmap = (REPO_ROOT / "deploy/helm/janusgate/templates/configmap.yaml").read_text()

    # 认证安全 C-8 段：TOTP 防重放、登录限流原子/并发预占、sign_count、会话清理、bcrypt/Redis/CAS/TDS。
    assert "C-8 认证与连接器安全加固" in auth_security
    for keyword in (
        "TOTP 全局防重放", "totp:used:", "登录限流原子化", "login-rl:inflight:",
        "sign_count", "清理残留会话", "bcrypt 移出事件循环", "socket_timeout",
        "forbid_dtd", "ORDER 令牌",
    ):
        assert keyword in auth_security, keyword

    # SFTP 分块流式与超限稳定码。
    assert "分块流式（C-8，S-13）" in ssh_docs
    assert "SFTP_TRANSFER_CHUNK_BYTES" in ssh_docs
    assert "SFTP_MAX_TRANSFER_BYTES" in ssh_docs
    assert "SSH_SFTP_TRANSFER_TOO_LARGE" in ssh_docs
    assert "upload_stream" in ssh_docs and "download_stream" in ssh_docs

    # worker /metrics 默认关闭、显式端口开启；旧的「没有 /metrics」表述不再出现。
    for doc in (install_guide, runbooks, audit_types, index, deploy_readme):
        assert "WORKER_METRICS_PORT" in doc
        assert "worker 进程没有 `/metrics`" not in doc
        assert "没有 `/metrics`" not in doc
    assert "janusgate_automation_scheduler_lock_lost_total" in runbooks
    assert "janusgate_automation_audit_key_cleanup_failures_total" in runbooks

    # 配置项与启动校验。
    for key in (
        "SFTP_TRANSFER_CHUNK_BYTES", "SFTP_MAX_TRANSFER_BYTES", "WORKER_METRICS_PORT",
        "WORKER_METRICS_HOST", "AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS",
        "AUTOMATION_JOB_AUDIT_KEY_CLEANUP_INTERVAL_SECONDS", "AUTOMATION_JOB_AUDIT_KEY_CLEANUP_BATCH_SIZE",
    ):
        assert key in env_example, key
        assert key in config_source, key
    assert "RATE_LIMIT_LOGIN_PER_MINUTE must be positive" in config_source
    assert "RATE_LIMIT_LOGIN_IP_PER_MINUTE must be positive" in config_source
    assert "WORKER_METRICS_PORT must be 0 (disabled) or 1..65535" in config_source

    # Helm 默认关闭，ConfigMap 暴露非敏感键。
    assert values["config"]["workerMetricsPort"] == "0"
    assert values["config"]["workerMetricsHost"] == "127.0.0.1"
    assert "WORKER_METRICS_PORT:" in configmap
    assert "AUTOMATION_JOB_AUDIT_KEY_RETENTION_SECONDS:" in configmap

    # 任务书：C-8 行与 S-12/S-13（不硬编码统计条数，不锁临时审核措辞）。
    assert "C-8" in roadmap
    assert "S-12" in roadmap
    assert "S-13" in roadmap


def test_c9_dead_config_cleanup_and_license_docs_are_wired() -> None:
    """C-9（Q-09/Q-10）：死配置名不再残留于产品文档与任务书，README License 如实说明。"""
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    readme = (REPO_ROOT / "README.md").read_text()
    license_text = (REPO_ROOT / "LICENSE").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 旧死配置名不得再作为配置说明出现（Q-09）。
    for doc in (api_docs, admin_guide, install_guide, env_example, roadmap):
        assert "RATE_LIMIT_GLOBAL_PER_MINUTE" not in doc
    # camelCase Helm 键同样不得进入产品文档/配置说明；任务书台账的描述性提及不在此列。
    for doc in (api_docs, admin_guide, install_guide, env_example):
        assert "rateLimitGlobalPerMinute" not in doc

    # README License 如实：仓库 LICENSE 为 GPLv3，最终商业/双许可定案留 E-6。
    assert "GNU GENERAL PUBLIC LICENSE" in license_text
    assert "Version 3" in license_text
    license_section = readme.split("## License", 1)[1].split("\n## ", 1)[0]
    assert "GPLv3" in license_section
    assert "E-6" in license_section
    assert license_section.strip() != "待定"

    # 任务书：C-9 行存在，License 最终定案仍留 E-6（不硬编码统计条数）。
    assert "C-9" in roadmap
    assert "E-6" in roadmap


def test_account_automation_outer_codes_match_allowlist() -> None:
    # C-8 P2-1：account-automation.md 外层 ACCOUNT_*_FAILED 列表须与白名单交集一致，
    # ACCOUNT_CHECK_FAILED 已移出白名单，文档外层列表不得再列（结构化，不硬编码临时措辞）。
    from app.services.persisted_error_code import PERSISTED_ERROR_CODES

    text = (REPO_ROOT / "docs/site/account-automation.md").read_text()
    marker = "外层 `ACCOUNT_*_FAILED`（"
    start = text.index(marker) + len(marker)
    end = text.index("）", start)
    outer = set(re.findall(r"`(ACCOUNT_[A-Z_]+_FAILED)`", text[start:end]))
    assert outer, "外层码列表为空"
    assert outer <= set(PERSISTED_ERROR_CODES), outer - set(PERSISTED_ERROR_CODES)
    assert "ACCOUNT_CHECK_FAILED" not in PERSISTED_ERROR_CODES
    assert "ACCOUNT_CHECK_FAILED" not in outer


def test_e1_testing_docs_are_wired() -> None:
    """E-1（Q-03）：测试指南进文档站 manifest 与导航，构建脚本真实拷贝，
    任务书 E-1 行与覆盖率口径同步（结构化断言，不硬编码临时统计数字）。"""
    testing_guide = (REPO_ROOT / "docs/site/testing.md").read_text()
    docs_index = (REPO_ROOT / "docs/site/index.md").read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 指南覆盖 E2E、前端覆盖率、后端管理端覆盖率与 CI wiring 的关键命令/配置。
    assert "npm run test:e2e" in testing_guide
    assert "npm run test:coverage" in testing_guide
    assert "scripts/check-admin-coverage.sh" in testing_guide
    assert "playwright.config.ts" in testing_guide
    assert "page.route" in testing_guide
    assert "src/pages/settings/**" in testing_guide
    assert "coverage.thresholds" in testing_guide
    assert "npx playwright install" in testing_guide
    assert "notification_fanout" in testing_guide
    assert "session_sharing" in testing_guide

    # 专属文档页进 manifest 与导航，且构建脚本真实拷贝（防 manifest 列入却漏拷成死链）。
    assert "testing.md" in docs_index
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    assert "testing.md" in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"

    # 任务书：E-1 行存在，覆盖率口径与门禁脚本被引用（不硬编码精确百分比/条数）。
    assert "E-1" in roadmap
    assert "scripts/check-admin-coverage.sh" in roadmap
    assert "test:coverage" in roadmap
    assert "test:e2e" in roadmap


def test_e2a_retention_docs_are_wired() -> None:
    """E-2a（Q-07）：数据保留与容量 runbook、审计链不自动删原则、各域交叉说明与
    文档站 wiring 的结构化门禁。反向注入漏项（删章节/配置/指标/原则/交叉链接）应失败。
    不硬编码统计条数与临时审核措辞。"""
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    audit_types = (REPO_ROOT / "docs/site/audit-types.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    connectors_trust = (REPO_ROOT / "docs/site/connectors-trust.md").read_text()
    connectors_graphical = (REPO_ROOT / "docs/site/connectors-graphical.md").read_text()
    job_center = (REPO_ROOT / "docs/site/job-center.md").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # runbook 专属章节：表清单/默认窗口/禁用方式/核对 SQL/指标/审计链不可自动删原则。
    assert "数据保留与容量（E-2a）" in runbooks
    for table in (
        "connector_enrollment_tokens",
        "graphical_session_leases",
        "automation_job_runs",
    ):
        assert table in runbooks, table
    for key in (
        "CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS",
        "GRAPHICAL_SESSION_LEASE_RETENTION_SECONDS",
        "AUTOMATION_JOB_RUN_RETENTION_SECONDS",
        "RETENTION_CLEANUP_INTERVAL_SECONDS",
        "RETENTION_CLEANUP_BATCH_SIZE",
    ):
        assert key in runbooks, key
        assert key in install_guide, key
        assert key in env_example, key
    # 默认窗口与 0=禁用、终态/非终态边界。
    assert "604800" in runbooks and "2592000" in runbooks and "7776000" in runbooks
    assert "0`=禁用" in runbooks or "0=禁用" in runbooks
    assert "issued/connecting/active" in runbooks
    assert "running/queued" in runbooks
    # 核对 SQL（COALESCE 条件）。
    assert "COALESCE(used_at, expires_at)" in runbooks
    assert "COALESCE(closed_at, expires_at)" in runbooks
    # 指标。
    assert "janusgate_retention_cleanup_deleted_total" in runbooks
    assert "janusgate_retention_cleanup_failures_total" in runbooks
    # 审计链不可自动删原则：外部归档/WORM，删除前 verify-audit-chain+备份+工单。
    assert "audit_events" in runbooks and "audit_chain_anchors" in runbooks
    assert "不自动删除" in runbooks
    assert "verify-audit-chain" in runbooks
    assert "WORM" in runbooks
    assert "工单" in runbooks
    # 合规/证据表不默认自动清理；JSON 列边界与迁移分批约定。
    assert "session_recordings" in runbooks and "account_backups" in runbooks
    assert "不默认自动清理" in runbooks
    assert "按主键分批" in runbooks
    assert "t76n" in runbooks and "b7v1a2b3c4d5" in runbooks

    # audit-types：审计链不自动删 + 保留=外部归档交叉说明。
    assert "保留与容量（E-2a）" in audit_types
    assert "不自动删除" in audit_types
    assert "数据保留与容量（E-2a）" in audit_types

    # install：worker 保留清理子节。
    assert "数据保留清理循环（E-2a）" in install_guide
    assert "retention_cleanup.py" in install_guide

    # 各域交叉说明：C-6 遗留「过期清理未做」已收口，不再写「未做」。
    assert "数据保留与容量（E-2a）" in connectors_trust
    assert "过期清理（定时删除过期/已用行）未做" not in connectors_trust
    assert "数据保留与容量（E-2a）" in connectors_graphical
    assert "数据保留与容量（E-2a）" in job_center

    # 文档站 wiring：本期只在既有页增章节（无新页）， touched 页仍在 manifest 且有 cp 行。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in (
        "runbooks.md",
        "audit-types.md",
        "install.md",
        "connectors-trust.md",
        "connectors-graphical.md",
        "job-center.md",
    ):
        assert page in manifest_pages, page
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"

    # 任务书：E-2a 行存在，遗留与现场未验收口径被引用（不硬编码精确统计/临时措辞）。
    assert "E-2a" in roadmap
    assert "数据保留与容量" in roadmap


def test_e2b_backup_restore_docs_are_wired() -> None:
    """E-2b（Q-06）：备份与恢复演练 runbook、密钥保护清单、恢复后验证、Redis 可丢
    语义、Compose 回环绑定说明与文档站 wiring 的结构化门禁。反向注入漏项
    （删章节/密钥/拒绝语义/绑定默认/交叉链接）应失败。不硬编码统计条数与临时措辞。"""
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # runbook 专属章节：备份策略（pg_dump/pg_basebackup+WAL/PITR）、演练脚本用法。
    # 关键断言限定在 E-2b 章节内，交叉引用里的同名串不能替代章节本体。
    assert "## 备份与恢复演练（E-2b）" in runbooks
    e2b_section = runbooks.split("## 备份与恢复演练（E-2b）", 1)[1].split("\n## ", 1)[0]
    assert "pg_dump" in e2b_section and "pg_restore" in e2b_section
    assert "pg_basebackup" in e2b_section and "WAL" in e2b_section and "PITR" in e2b_section
    assert "scripts/backup-restore-drill.sh" in e2b_section
    for key in (
        "JANUSGATE_BACKUP_SOURCE_URL",
        "JANUSGATE_BACKUP_DRILL_DB",
        "JANUSGATE_BACKUP_EXPECTED_HEAD",
        "JANUSGATE_BACKUP_VERIFY_TENANT_ID",
        "PG_DUMP",
        "PG_RESTORE",
        "PSQL",
    ):
        assert key in e2b_section, key
    # 安全拒绝语义与脱敏。
    assert "必须不同于源库" in e2b_section
    assert "已存在即拒绝" in e2b_section
    assert "脱敏" in e2b_section
    # 必须与数据库一同保护的密钥与缺失后果。
    for key in (
        "SECRET_KEY",
        "AUDIT_CHAIN_HMAC_SECRET",
        "FIELD_ENCRYPTION_KEYS",
        "FIELD_ENCRYPTION_ACTIVE_KEY_ID",
        "FIELD_ENCRYPTION_LEGACY_ENABLED",
    ):
        assert key in e2b_section, key
    assert "无法解密字段" in e2b_section or "无法解密" in e2b_section
    assert "key_id 清单" in e2b_section
    # 恢复后验证清单：/health/ready、登录、审计链校验、字段加密抽查。
    assert "/health/ready" in e2b_section
    assert "verify-audit-chain" in e2b_section
    assert "字段加密抽查" in e2b_section
    assert "恢复到新库" in e2b_section
    # Redis 可丢缓存语义与吊销/拉黑丢失风险；RDB/AOF 不在 PG 演练范围。
    assert "可丢缓存" in e2b_section
    assert "吊销" in e2b_section and "拉黑" in e2b_section
    assert "RDB/AOF" in e2b_section
    # 破坏性迁移前备份顺序与演练记录字段。
    assert "破坏性迁移前备份与恢复顺序" in e2b_section
    assert "演练记录字段" in e2b_section
    assert "helm rollback` 不是数据回滚" in e2b_section
    # 与 E-2a 交叉引用不矛盾：审计链删除前置备份指向 E-2b 章节。
    assert "数据保留与容量（E-2a）" in runbooks
    assert "见「备份与恢复演练（E-2b）」" in runbooks

    # install：Compose 默认回环绑定、远程访问需显式放开并配 TLS/反代、
    # 就绪/回滚章节交叉链接 E-2b。
    assert "JANUSGATE_BIND_ADDRESS" in install_guide
    assert "JANUSGATE_BIND_ADDRESS=127.0.0.1" in env_example
    assert "默认只发布到回环地址" in install_guide or "默认只绑定" in install_guide
    assert "TLS/反向代理" in install_guide
    assert "备份与恢复演练（E-2b）" in install_guide
    assert "scripts/backup-restore-drill.sh" in install_guide
    assert "WORKER_READY_FILE" in install_guide

    # 文档站 wiring：本期只在既有页增章节（无新页），touched 页仍在 manifest 且有 cp 行。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("runbooks.md", "install.md"):
        assert page in manifest_pages, page
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"

    # 任务书：E-2b 行存在，遗留与现场未验收口径被引用（不硬编码精确统计/临时措辞）。
    assert "E-2b" in roadmap
    assert "备份恢复演练" in roadmap


def test_e2c_observability_docs_are_wired() -> None:
    """E-2c（Q-06/§4 第 8 项）：可观测性新页（JSON 字段/trace 关联/OTel 快照/
    默认关闭/导出失败/worker 边界/Loki 标签保留脱敏/指标关系/现场未验收）、
    manifest/cp/index 同步与 install/runbooks 交叉链接的结构化门禁。反向注入
    漏项（删章节/配置键/新页 wiring/交叉链接）应失败。不硬编码统计条数与临时措辞。"""
    observability = (REPO_ROOT / "docs/site/observability.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    runbooks = (REPO_ROOT / "docs/site/runbooks.md").read_text()
    index = (REPO_ROOT / "docs/site/index.md").read_text()
    env_example = (REPO_ROOT / ".env.example").read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 新页章节与关键语义：默认关闭、字段表、trace 关联、配置快照、导出失败、
    # worker 覆盖边界、Loki/Promtail 用法、标签/保留/脱敏、指标关系、现场未验收。
    assert "## 结构化 JSON 日志" in observability
    assert "## OpenTelemetry 追踪" in observability
    assert "## Loki/Promtail 样例" in observability
    assert "## 与 Prometheus 指标的关系" in observability
    assert "## 现场未验收项" in observability
    assert "### worker 覆盖边界" in observability
    for key in (
        "LOG_FORMAT",
        "LOG_LEVEL",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_SERVICE_NAME",
        "OTEL_TRACES_SAMPLER_RATIO",
        "OTEL_TRACES_EXPORT_TIMEOUT_SECONDS",
    ):
        assert key in observability, key
        assert key in env_example, key
    for field in ("timestamp", "level", "logger", "message", "service", "environment"):
        assert f"`{field}`" in observability, field
    assert "trace_id" in observability and "span_id" in observability
    assert "默认关闭" in observability
    assert "不创建 exporter/provider" in observability
    assert "不影响业务请求" in observability
    assert "/v1/traces" in observability
    assert "https://" in observability
    assert "http.route" in observability
    assert "[REDACTED]" in observability
    assert "/health/ready" in observability and "/metrics" in observability
    assert "本期 worker 不接 OTel span" in observability
    assert "deploy/monitoring/loki.yaml" in observability
    assert "deploy/monitoring/promtail.yaml" in observability
    assert "只采集 stdout" in observability
    assert "retention_period" in observability
    assert "绝不做标签" in observability
    assert "Secret" in observability
    assert "janusgate_retention_cleanup_deleted_total" in observability
    assert "WORKER_METRICS_PORT" in observability
    # P2-2：uvicorn 接入根日志、访问日志查询串剥离、启动横幅走 stderr。
    assert "uvicorn.access" in observability
    assert "propagate=True" in observability
    assert "full_path" in observability
    assert "stderr" in observability
    # P2-1/P3-6：promtail 用 stream 选择器丢 stderr、非 JSON 行显式丢弃。
    assert '{stream="stderr"}' in observability
    assert '{service=""}' in observability
    # P3-1/P3-3：结束前脱敏、响应头、异常事件只留类名。
    assert "_on_ending" in observability
    assert "exception.type" in observability
    assert "net.peer.ip" in observability
    # P3-5：OTel 依赖精确 pin。
    assert "精确 pin" in observability

    # install：E-2c 子节与配置键、默认关闭、生产 HTTPS、样例路径、新页链接。
    assert "### 结构化日志与追踪（E-2c）" in install_guide
    e2c_section = install_guide.split("### 结构化日志与追踪（E-2c）", 1)[1].split("\n### ", 1)[0]
    for key in ("LOG_FORMAT", "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_TRACES_SAMPLER_RATIO"):
        assert key in e2c_section, key
    assert "默认关闭" in e2c_section
    assert "https://" in e2c_section
    assert "observability.md" in e2c_section

    # runbooks：E-2c 运维入口章节，指向新页与样例，含切换/启用/采集动作。
    assert "## 可观测性（E-2c）" in runbooks
    e2c_runbook = runbooks.split("## 可观测性（E-2c）", 1)[1].split("\n## ", 1)[0]
    assert "observability.md" in e2c_runbook
    assert "LOG_FORMAT=json" in e2c_runbook
    assert "deploy/monitoring/promtail.yaml" in e2c_runbook
    assert "trace_id" in e2c_runbook
    assert "现场未验收" in e2c_runbook

    # 文档站 wiring：新页进 manifest pages 且有 cp 行；index 导航链接；
    # manifest 全部页面都有 cp 行（页数/列表漂移由这里抓漏）。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    assert "observability.md" in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"
    assert "[可观测性](observability.md)" in index

    # 任务书：E-2c 行存在，结构化日志/OTel/Loki 口径被引用（不硬编码统计/临时措辞）。
    assert "E-2c" in roadmap
    assert "LOG_FORMAT" in roadmap
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in roadmap
    assert "Loki" in roadmap


def test_e3a_frontend_split_docs_are_wired() -> None:
    """E-3a（Q-04/Q-05 前端）：控制台页面模块结构与路由按需加载小节进
    admin/testing 文档，模块布局、构建 chunk 口径、无行为变化边界与未做项齐全，
    任务书同步 E-3a。结构化断言，不硬编码统计条数与临时审核措辞。"""
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    testing_guide = (REPO_ROOT / "docs/site/testing.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    section = "控制台页面模块结构与路由按需加载（E-3a）"
    assert f"## {section}" in admin_guide
    assert f"## {section}" in testing_guide

    # 管理员手册：模块布局、懒加载结构、可访问 fallback、vendor chunk 口径、
    # 登录页入口策略、无行为变化边界与未做项。
    assert "pages/settings/" in admin_guide
    assert "pages/assets/" in admin_guide
    assert "React.lazy" in admin_guide
    assert "Suspense" in admin_guide
    assert 'role="status"' in admin_guide
    assert "manualChunks" in admin_guide
    assert "vendor-react" in admin_guide
    assert "vendor-antd" in admin_guide
    assert "chunkSizeWarningLimit" in admin_guide
    assert "登录页保留在入口" in admin_guide
    assert "零变化" in admin_guide
    assert "未做项" in admin_guide
    for export in (
        "WIRED_CONNECT_PROTOCOLS",
        "isWiredConnectProtocol",
        "connectProtocolsForPlatform",
        "connectProtocolsForAsset",
        "k8sConnectBlockedCopy",
    ):
        assert export in admin_guide, export

    # 测试指南：懒加载测试、面板不回归测试、E2E chunk 断言与覆盖率口径变化说明。
    assert "App.lazy.test.tsx" in testing_guide
    assert "route-chunks.spec.ts" in testing_guide
    assert "src/pages/settings/**" in testing_guide
    assert "90/81/83/90" in testing_guide
    assert "阈值不降" in testing_guide
    assert "manualChunks" in testing_guide

    # 任务书同步 E-3a 行与路由懒加载口径（不硬编码精确统计/临时措辞）。
    assert "E-3a" in roadmap
    assert "路由按需加载" in roadmap or "路由懒加载" in roadmap


def test_e3b_accessibility_docs_are_wired() -> None:
    """E-3b（Q-05）：无障碍基线与管理界面分区小节进 admin/testing 文档，
    landmark/skip link/focus-visible/aria 约定、Settings 分区导航、键盘操作、
    已知未做项齐全，任务书同步 E-3b。结构化断言，不硬编码统计条数与临时审核措辞。"""
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    testing_guide = (REPO_ROOT / "docs/site/testing.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()

    section = "无障碍基线与管理界面分区（E-3b）"
    assert f"## {section}" in admin_guide
    assert f"## {section}" in testing_guide

    # 管理员手册：landmark/skip link/focus-visible/aria 约定、分区导航与键盘、
    # 反馈语义、已知未做项。
    admin_section = admin_guide.split(f"## {section}", 1)[1].split("\n## ", 1)[0]
    assert "主导航" in admin_section
    assert "jg-skip-link" in admin_section
    assert "jg-main-content" in admin_section
    assert "aria-current" in admin_section
    assert ":focus-visible" in admin_section
    assert "设置分区导航" in admin_section
    assert "aria-controls" in admin_section
    assert "display:contents" in admin_section
    assert "资产视图切换" in admin_section
    assert 'role="alert"' in admin_section
    assert "aria-live" in admin_section
    assert "LiveRegion" in admin_section
    assert "方向键" in admin_section
    assert "已知未做项" in admin_section
    assert "WCAG" in admin_section
    assert "axe" in admin_section
    assert "屏幕阅读器" in admin_section
    assert "高对比" in admin_section

    # 测试指南：组件测试/E2E wiring、阈值不降、未做项。
    testing_section = testing_guide.split(f"## {section}", 1)[1].split("\n## ", 1)[0]
    assert "AppShell.a11y.test.tsx" in testing_section
    assert "LiveRegion.test.tsx" in testing_section
    assert "LoginPage.a11y.test.tsx" in testing_section
    assert "SettingsPage.sections.test.tsx" in testing_section
    assert "AssetsPage.a11y.test.tsx" in testing_section
    assert "a11y.spec.ts" in testing_section
    assert "阈值不降" in testing_section
    assert "90/81/83/90" in testing_section
    assert "test_e3b_accessibility_baseline_wired" in testing_section
    assert "已知未做项" in testing_section

    # 文档站 wiring：admin/testing 仍在 manifest 且全部页面有 cp 行（不新增页面）。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    assert "admin.md" in manifest_pages
    assert "testing.md" in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"

    # 任务书同步 E-3b（不锁「待独立审核/PASS」这类阶段性审核措辞，
    # 与 C-1/E-3a 门禁同口径；审核状态流转由 PM 回写，门禁只锁结构同步）。
    assert "E-3b" in roadmap
    assert "无障碍基线与管理界面体验" in roadmap
    e3b_rows = [line for line in roadmap.splitlines() if line.startswith("| E-3b")]
    assert e3b_rows, "roadmap §3.5 缺少 E-3b 行"
    assert "完成" in e3b_rows[0] and "独立审核" in e3b_rows[0]


def test_e4a_backend_service_structure_docs_are_wired() -> None:
    """E-4a（Q-04 后端）：后端服务模块结构小节进 testing 文档，三服务模块布局、
    行数上限、分层边界、公开导出兼容、未做项与现场未验收齐全，任务书同步 E-4a
    行。结构化断言，不硬编码统计条数与阶段性审核措辞。"""
    testing_guide = (REPO_ROOT / "docs/site/testing.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()

    section = "后端服务模块结构（E-4a）"
    assert f"## {section}" in testing_guide
    sec = testing_guide.split(f"## {section}", 1)[1].split("\n## ", 1)[0]

    # 三服务门面与全部拆出子模块、行数上限、分层/导出兼容、未做项与现场未验收。
    for token in (
        "workflows/service.py",
        "sessions/service.py",
        "audits/service.py",
        "service_models.py",
        "service_protocols.py",
        "service_store.py",
        "service_store_sql.py",
        "service_core.py",
        "service_approval.py",
        "service_review.py",
        "service_helpers.py",
        "service_policy_client.py",
        "service_token_store.py",
        "service_session_store.py",
        "service_authorization.py",
        "service_compliance.py",
        "service_hashing.py",
        "service_redaction.py",
        "service_repository.py",
        "≤500",
        "re-export",
        "__all__",
        "分层边界",
        "零变化",
        "未做项",
        "现场未验收",
        "test_e4a_backend_service_split_wired",
        "test_e4a_backend_service_structure_docs_are_wired",
    ):
        assert token in sec, token

    # 任务书同步 E-4a 行（不锁阶段性审核措辞；审核状态流转由 PM 回写）。
    assert "E-4a" in roadmap
    e4a_rows = [line for line in roadmap.splitlines() if line.startswith("| E-4a")]
    assert e4a_rows, "roadmap §3.5 缺少 E-4a 行"
    assert "完成" in e4a_rows[0] and "独立审核" in e4a_rows[0]

    # 文档站 wiring：不新增页面，testing.md 仍在 manifest 且全部页面有 cp 行。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    assert "testing.md" in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"


def test_e4b_admin_wildcard_convergence_docs_are_wired() -> None:
    """E-4b（Q-04/RBAC）：admin 通配符收敛语义进 rbac/admin/api/api-contract 文档，
    过时「admin 仍是/仍可作为通配符」表述清除，任务书同步 E-4b 行。结构化断言，
    不硬编码统计条数与阶段性审核措辞。"""
    rbac_guide = (REPO_ROOT / "docs/site/rbac.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()

    # 过时通配符表述必须清除。
    for doc in (rbac_guide, admin_guide, api_docs, api_contract):
        assert "仍可作为通配符" not in doc
        assert "仍是现有路由上的通配符" not in doc
        assert "仍可作为全局通配符" not in doc

    # rbac.md 收敛小节与关键语义齐全。
    section = "admin 通配符收敛（E-4b）"
    assert f"### {section}" in rbac_guide
    sec = rbac_guide.split(f"### {section}", 1)[1].split("\n### ", 1)[0].split("\n## ", 1)[0]
    for token in (
        "app/rbac/permissions.py",
        "SYSTEM_ADMIN_PERMISSIONS",
        "expand_legacy_admin_permissions",
        "scope:tenant-wide",
        "has_permission",
        "require_permission_or_403",
        "兼容标记",
        "受限角色",
        "is_superuser",
        "不新增迁移",
        "test_admin_wildcard_convergence",
    ):
        assert token in sec, token

    # admin/api/api-contract 写明专属显式权限与兼容展开。
    assert "auth-providers:manage" in admin_guide
    assert "license:manage" in admin_guide
    assert "sessions:revoke" in api_docs
    assert "SYSTEM_ADMIN_PERMISSIONS" in api_contract
    assert "expand_legacy_admin_permissions" in api_contract

    # 任务书同步 E-4b（§3.5 行存在；不锁审核状态措辞，由 PM 回写）。
    assert "E-4b" in roadmap
    e4b_rows = [line for line in roadmap.splitlines() if line.startswith("| E-4b")]
    assert e4b_rows, "roadmap §3.5 缺少 E-4b 行"
    assert "admin" in e4b_rows[0] and "收敛" in e4b_rows[0]

    # 文档站 wiring：不新增页面，rbac/admin/api 仍在 manifest 且全部页面有 cp 行。
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("rbac.md", "admin.md", "api.md"):
        assert page in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"


def test_e4c_rls_assessment_docs_are_wired() -> None:
    """E-4c（Q-04/多租户）：PostgreSQL RLS 评估 ADR + 文档站新页 wiring。

    结构化断言：ADR 存在且关键小节齐全、docs/site 新页进 manifest/cp/index、
    manifest 页面集合与 docs/site 实际 Markdown 一致（不硬编码页数）、
    roadmap §3.5 E-4c 行与第 4 节第 63 条存在。不锁阶段性审核措辞。
    """
    adr = REPO_ROOT / "docs/architecture/14-postgres-rls-tenant-isolation-assessment.md"
    assert adr.is_file(), "缺少 E-4c RLS 评估 ADR"
    adr_text = adr.read_text()

    # ADR 关键小节与核心语义齐全。
    for section in (
        "## 2. 现状盘点",
        "## 3. PostgreSQL RLS 对照与策略草案",
        "## 4. 兼容与落地风险",
        "## 5. 工作量估算与分阶段路线",
        "## 6. 待决策事项清单",
    ):
        assert section in adr_text, section
    for token in (
        "scoped_select",
        "scope:tenant-wide",
        "ENABLE ROW LEVEL SECURITY",
        "FORCE ROW LEVEL SECURITY",
        "WITH CHECK",
        "current_setting",
        "set_config",
        "BYPASSRLS",
        "fail-closed",
        "SQLite",
        "PgBouncer",
        "c6v1a2b3c4d5",
        "本期不实施",
    ):
        assert token in adr_text, token

    # 文档站新页存在、引用 ADR，且进 manifest/cp/index。
    site_page = REPO_ROOT / "docs/site/tenant-isolation-rls.md"
    assert site_page.is_file(), "缺少 docs/site 租户隔离 RLS 页"
    site_text = site_page.read_text()
    assert "14-postgres-rls-tenant-isolation-assessment.md" in site_text
    assert "仅评估" in site_text

    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    assert "tenant-isolation-rls.md" in manifest_pages
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"
    # manifest 页面集合 == docs/site 实际 Markdown 集合（动态，不硬编码页数）。
    actual_pages = {p.name for p in (REPO_ROOT / "docs/site").glob("*.md")}
    assert set(manifest_pages) == actual_pages, (
        f"manifest 与 docs/site 不一致: 多 {set(manifest_pages) - actual_pages} "
        f"缺 {actual_pages - set(manifest_pages)}"
    )
    docs_index = (REPO_ROOT / "docs/site/index.md").read_text()
    assert "tenant-isolation-rls.md" in docs_index

    # roadmap 同步：§3.5 E-4c 行、§3.7 拆解、第 4 节第 63 条（不锁审核措辞）。
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()
    e4c_rows = [line for line in roadmap.splitlines() if line.startswith("| E-4c")]
    assert e4c_rows, "roadmap §3.5 缺少 E-4c 行"
    assert "RLS" in e4c_rows[0]
    assert "E-4c" in roadmap.split("### 3.7", 1)[1].split("\n## ", 1)[0]
    item63 = [line for line in roadmap.splitlines() if line.startswith("63. ")]
    assert item63, "roadmap 第 4 节缺少第 63 条"
    assert "RLS" in item63[0]


def test_e5a_notification_template_and_report_docs_are_wired() -> None:
    """E-5a（#t75 模板/报表）：通知渠道页模板与报表小节、admin/api/api-contract/
    install 同步、roadmap §3.5 E-5a 行/§3.8/第 64 条、文档站 wiring。
    结构化断言，不硬编码统计条数与临时审核措辞。反向注入漏项应失败。"""
    channels = (REPO_ROOT / "docs/site/notification-channels.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 通知渠道页：模板与报表两个专属小节，白名单/稳定码/零回归/权限/上限齐全。
    assert "## 消息模板（E-5a）" in channels
    assert "## 投递报表（E-5a）" in channels
    for variable in (
        "{{ event_type }}",
        "{{ tenant_id }}",
        "{{ resource_name }}",
        "{{ resource_id }}",
        "{{ actor_username }}",
    ):
        assert variable in channels, variable
    for code in (
        "NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER",
        "NOTIFICATION_TEMPLATE_NAME_CONFLICT",
        "NOTIFICATION_TEMPLATE_NOT_FOUND",
        "NOTIFICATION_TEMPLATE_INVALID_CHANNEL_TYPE",
        "NOTIFICATION_REPORT_INVALID_TIME_WINDOW",
    ):
        assert code in channels, code
        assert code in api_contract, code
    assert "零回归" in channels
    assert "不是模板引擎" in channels
    assert "notifications:read" in channels and "notifications:write" in channels
    assert "1..200" in channels
    assert "status_counts" in channels
    assert "recent_failures" in channels
    assert "旧契约保持" in channels
    assert "e5a1a2b3c4d5" in channels

    # 管理员手册：E-5a 专属小节，权限显隐/预览/未做项。
    assert "## 通知模板与投递报表（E-5a）" in admin_guide
    assert "渲染预览" in admin_guide
    assert "未做项" in admin_guide.split("## 通知模板与投递报表（E-5a）", 1)[1]

    # api.md 与 api-contract：新路径登记。
    assert "/api/v1/notification-templates/" in api_docs
    assert "/api/v1/notification-deliveries/report" in api_docs
    assert "## E-5a 通知消息模板与投递报表 API" in api_contract
    for endpoint in (
        "POST `/api/v1/notification-templates/`",
        "PATCH `/api/v1/notification-templates/{template_id}`",
        "DELETE `/api/v1/notification-templates/{template_id}`",
        "POST `/api/v1/notification-templates/preview`",
        "GET `/api/v1/notification-deliveries/report`",
    ):
        assert endpoint in api_contract, endpoint

    # install：E-5a 迁移升级说明（head/回滚语义）；版本数动态核对当前迁移链（E-5b 起 49）。
    assert "E-5a 升级说明" in install_guide
    assert "e5a1a2b3c4d5" in install_guide
    version_count = len(list((REPO_ROOT / "backend/alembic/versions").glob("*.py")))
    assert f"{version_count} versions" in install_guide

    # roadmap 同步：§3.5 E-5a 行、§3.8 拆解、第 4 节第 64 条（不锁审核措辞）。
    e5a_rows = [line for line in roadmap.splitlines() if line.startswith("| E-5a")]
    assert e5a_rows, "roadmap §3.5 缺少 E-5a 行"
    assert "模板" in e5a_rows[0] and "报表" in e5a_rows[0]
    assert "E-5a" in roadmap.split("### 3.8", 1)[1].split("\n## ", 1)[0]
    item64 = [line for line in roadmap.splitlines() if line.startswith("64. ")]
    assert item64, "roadmap 第 4 节缺少第 64 条"
    assert "E-5a" in item64[0]

    # 文档站 wiring：不新增页面，touched 页仍在 manifest 且全部页面有 cp 行。
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("notification-channels.md", "admin.md", "api.md", "install.md"):
        assert page in manifest_pages, page
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"


def test_e5b_sql_report_docs_are_wired() -> None:
    """E-5b（自定义 SQL 报表）：平台治理/管理员/api/api-contract/install 同步、
    白名单表列/安全限制/稳定码/租户强制/行数上限齐全、roadmap §3.5 E-5b 行/§3.8/第 65 条、
    文档站 wiring。结构化断言，不硬编码统计条数与临时审核措辞。反向注入漏项应失败。"""
    governance = (REPO_ROOT / "docs/site/platform-governance.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 平台治理页：E-5b 专属小节，白名单表/列、租户强制、稳定码、上限、v1 限制齐全。
    assert "## 自定义 SQL 报表（E-5b）" in governance
    section = governance.split("## 自定义 SQL 报表（E-5b）", 1)[1].split("\n## ", 1)[0]
    for table in ("assets", "accounts", "sessions", "audit_events"):
        assert f"`{table}`" in section, table
    for code in (
        "SQL_REPORT_INVALID",
        "SQL_REPORT_FORBIDDEN",
        "SQL_REPORT_TIMEOUT",
        "SQL_REPORT_FAILED",
        "SQL_REPORT_NAME_CONFLICT",
        "REPORT_NOT_FOUND",
        "REPORT_NOT_SQL",
    ):
        assert code in section, code
        assert code in api_contract, code
    assert "tenant_id = :tenant_id" in section
    assert "transaction_read_only" in section
    assert "statement_timeout" in section
    assert "1000" in section and "4000" in section
    assert "COUNT" in section and "AVG" in section
    assert "audit:read" in section and "audit:write" in section
    assert "JOIN" in section and "RLS" in section  # v1 限制写明
    assert "拒绝裸" in section and "COUNT(*)" in section  # P1-1：star 拒绝写明
    for forbidden in ("credential", "secret_id", "username", "event_metadata"):
        assert forbidden in section, forbidden  # 敏感列排除清单写明

    # 管理员手册：E-5b 专属小节，权限显隐/安全边界/未做项。
    assert "## 自定义 SQL 报表（E-5b）" in admin_guide
    admin_section = admin_guide.split("## 自定义 SQL 报表（E-5b）", 1)[1].split("\n## ", 1)[0]
    assert "未做项" in admin_section
    assert "audit:read" in admin_section and "audit:write" in admin_section

    # api.md 与 api-contract：新路径登记。
    assert "/reports/sql" in api_docs
    assert "## E-5b 自定义 SQL 报表 API" in api_contract
    for endpoint in (
        "POST `/api/v1/governance/reports/sql`",
        "PATCH `/api/v1/governance/reports/{report_id}`",
        "DELETE `/api/v1/governance/reports/{report_id}`",
    ):
        assert endpoint in api_contract, endpoint

    # install：E-5b 迁移升级说明（head/版本数动态/回滚语义）。
    assert "E-5b 升级说明" in install_guide
    assert "e5b1a2b3c4d5" in install_guide
    version_count = len(list((REPO_ROOT / "backend/alembic/versions").glob("*.py")))
    assert f"{version_count} versions" in install_guide

    # roadmap 同步：§3.5 E-5b 行、§3.8 拆解、第 4 节第 65 条（不锁审核措辞）。
    e5b_rows = [line for line in roadmap.splitlines() if line.startswith("| E-5b")]
    assert e5b_rows, "roadmap §3.5 缺少 E-5b 行"
    assert "SQL" in e5b_rows[0]
    assert "E-5b" in roadmap.split("### 3.8", 1)[1].split("\n## ", 1)[0]
    item65 = [line for line in roadmap.splitlines() if line.startswith("65. ")]
    assert item65, "roadmap 第 4 节缺少第 65 条"
    assert "E-5b" in item65[0]

    # 文档站 wiring：不新增页面，touched 页仍在 manifest 且全部页面有 cp 行。
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("platform-governance.md", "admin.md", "api.md", "install.md"):
        assert page in manifest_pages, page
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"


def test_e5c_resource_label_docs_are_wired() -> None:
    """E-5c（更多资源类型标签）：平台治理/管理员/api/api-contract/install 同步、
    支持矩阵/通用绑定接口/统一 bindings/稳定码/权限与作用域/跨租户 404/未做项齐全、
    roadmap §3.5 E-5c 行/§3.8/第 66 条、文档站 wiring。结构化断言，不硬编码统计条数与临时审核措辞。
    反向注入漏项应失败。"""
    governance = (REPO_ROOT / "docs/site/platform-governance.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # 平台治理页：资源标签小节含支持矩阵、通用绑定接口、统一 bindings、稳定码、权限与作用域、未做项。
    assert "## 资源标签" in governance
    section = governance.split("## 资源标签", 1)[1].split("\n## ", 1)[0]
    for resource_type in ("asset", "account", "session"):
        assert f"`{resource_type}`" in section, resource_type
    assert "/labels/{label_id}/bindings/{resource_type}" in section
    assert "bindings" in section and "resource_type" in section and "resource_id" in section
    assert "asset_ids" in section  # 旧资产视图兼容写明
    for code in (
        "ASSET_NOT_FOUND",
        "ACCOUNT_NOT_FOUND",
        "SESSION_NOT_FOUND",
        "LABEL_RESOURCE_TYPE_UNSUPPORTED",
        "LABEL_RESOURCE_ID_INVALID",
    ):
        assert code in section, code
        assert code in api_contract, code
    assert "assets:read" in section and "assets:write" in section
    assert "scoped_select" in section
    assert "整体替换" in section and "不泄露存在性" in section
    assert "未做项" in section
    assert "不改变对资源本身的操作权限" in section

    # 管理员手册：E-5c 专属小节，权限显隐/支持矩阵/安全边界/未做项。
    assert "## 资源标签多资源类型（E-5c）" in admin_guide
    admin_section = admin_guide.split("## 资源标签多资源类型（E-5c）", 1)[1].split("\n## ", 1)[0]
    assert "未做项" in admin_section
    assert "assets:read" in admin_section and "assets:write" in admin_section
    for resource_type in ("asset", "account", "session"):
        assert resource_type in admin_section, resource_type

    # api.md 与 api-contract：通用绑定接口登记。
    assert "/labels/{label_id}/bindings/{resource_type}" in api_docs
    assert "## E-5c 资源标签多资源类型 API" in api_contract
    assert "PUT `/api/v1/governance/labels/{label_id}/bindings/{resource_type}`" in api_contract
    assert "PUT `/api/v1/governance/labels/{label_id}/assets`" in api_contract

    # install：E-5c 不新增迁移说明（head/版本数动态）。
    assert "E-5c 升级说明" in install_guide
    assert "不新增迁移" in install_guide
    assert "e5b1a2b3c4d5" in install_guide
    version_count = len(list((REPO_ROOT / "backend/alembic/versions").glob("*.py")))
    assert f"{version_count} versions" in install_guide

    # roadmap 同步：§3.5 E-5c 行、§3.8 拆解、第 4 节第 66 条（不锁审核措辞）。
    e5c_rows = [line for line in roadmap.splitlines() if line.startswith("| E-5c")]
    assert e5c_rows, "roadmap §3.5 缺少 E-5c 行"
    assert "标签" in e5c_rows[0]
    assert "E-5c" in roadmap.split("### 3.8", 1)[1].split("\n## ", 1)[0]
    item66 = [line for line in roadmap.splitlines() if line.startswith("66. ")]
    assert item66, "roadmap 第 4 节缺少第 66 条"
    assert "E-5c" in item66[0]

    # 文档站 wiring：不新增页面，touched 页仍在 manifest 且全部页面有 cp 行。
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("platform-governance.md", "admin.md", "api.md", "install.md"):
        assert page in manifest_pages, page
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"


def test_e5d_organization_switch_docs_are_wired() -> None:
    """E-5d（组织切换）：rbac/admin/api/api-contract/install 同步、可访问集合/激活组织/
    权限解析/JWT 与 API Key 语义/超级管理员租户级语义/轻量模型边界/统一 404/审计/迁移齐全、
    roadmap §3.5 E-5d 行/§3.8/第 67 条、文档站 wiring。结构化断言，不硬编码统计条数与临时审核措辞。
    反向注入漏项应失败。"""
    rbac_guide = (REPO_ROOT / "docs/site/rbac.md").read_text()
    admin_guide = (REPO_ROOT / "docs/site/admin.md").read_text()
    api_docs = (REPO_ROOT / "docs/site/api.md").read_text()
    api_contract = (REPO_ROOT / "docs/api-contract.md").read_text()
    install_guide = (REPO_ROOT / "docs/site/install.md").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # RBAC 页：组织切换小节含可访问集合/激活组织/权限解析/JWT 与 API Key/超级管理员/轻量模型边界。
    assert "### 组织切换（E-5d）" in rbac_guide
    section = rbac_guide.split("### 组织切换（E-5d）", 1)[1].split("\n## ", 1)[0]
    for keyword in (
        "可访问组织集合",
        "有效激活组织",
        "active_organization_id",
        "scope:tenant-wide",
        "current_login_user",
    ):
        assert keyword in section, keyword
    assert "system_admin" in section and "is_superuser" in section
    assert "不信任 JWT" in section and "API Key" in section
    assert "成员邀请" in section or "成员管理" in section
    assert "e5d1a2b3c4d5" in section

    # 管理员手册：切换器使用/审计/直接改库注意。
    assert "## 组织切换（E-5d）" in admin_guide
    admin_section = admin_guide.split("## 组织切换（E-5d）", 1)[1].split("\n## ", 1)[0]
    assert "切换当前组织" in admin_section
    assert "tenancy.organization.switched" in admin_section
    assert "from_organization_id" in admin_section and "to_organization_id" in admin_section
    assert "permissions_version" in admin_section
    assert "直接改库" in admin_section

    # api.md 与 api-contract：新接口/统一 404/审计/字段登记。
    for endpoint in (
        "/tenancy/organizations/accessible",
        "/tenancy/active-organization",
    ):
        assert endpoint in api_docs, endpoint
        assert endpoint in api_contract, endpoint
    assert "ORGANIZATION_NOT_FOUND" in api_docs and "ORGANIZATION_NOT_FOUND" in api_contract
    assert "active_organization_id" in api_docs and "organizations" in api_docs
    assert "## E-5d 组织切换 API" in api_contract
    assert "tenancy.organization.switched" in api_contract
    assert "permissions_version" in api_contract
    assert "current_login_user" in api_contract

    # install：E-5d 升级说明（head/版本数动态/存量无需回填/回滚）。
    assert "E-5d 升级说明" in install_guide
    assert "e5d1a2b3c4d5" in install_guide
    assert "active_organization_id" in install_guide
    assert "存量无需回填" in install_guide or "存量行无需回填" in install_guide
    assert "回滚" in install_guide
    version_count = len(list((REPO_ROOT / "backend/alembic/versions").glob("*.py")))
    assert f"{version_count} versions" in install_guide

    # roadmap 同步：§3.5 E-5d 行、§3.8 拆解、第 4 节第 67 条（不锁审核措辞）。
    e5d_rows = [line for line in roadmap.splitlines() if line.startswith("| E-5d")]
    assert e5d_rows, "roadmap §3.5 缺少 E-5d 行"
    assert "组织切换" in e5d_rows[0]
    assert "E-5d" in roadmap.split("### 3.8", 1)[1].split("\n## ", 1)[0]
    item67 = [line for line in roadmap.splitlines() if line.startswith("67. ")]
    assert item67, "roadmap 第 4 节缺少第 67 条"
    assert "E-5d" in item67[0]

    # 文档站 wiring：不新增页面，touched 页仍在 manifest 且全部页面有 cp 行。
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("rbac.md", "admin.md", "api.md", "install.md"):
        assert page in manifest_pages, page
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"


def test_e6a_license_facts_and_delivery_status_docs_are_wired() -> None:
    """E-6a（Q-10/交付双口径）：README License 统一且与 LICENSE 一致、license-compliance
    事实/待决策/免责声明、delivery-status 双口径/现场未验收/E-6b blocked、index 导航与
    manifest/cp 同步、roadmap §3.5 E-6a/E-6b 行/§3.9/第 68/69 条。
    结构化断言，不硬编码统计条数与临时审核措辞。反向注入漏项应失败。"""
    readme = (REPO_ROOT / "README.md").read_text()
    license_text = (REPO_ROOT / "LICENSE").read_text()
    license_page = (REPO_ROOT / "docs/site/license-compliance.md").read_text()
    delivery_page = (REPO_ROOT / "docs/site/delivery-status.md").read_text()
    docs_index = (REPO_ROOT / "docs/site/index.md").read_text()
    build_script = (REPO_ROOT / "scripts/build-docs-site.sh").read_text()
    roadmap = (
        REPO_ROOT / "docs/architecture/10-master-evaluation-and-roadmap.md"
    ).read_text()

    # README License 节：与根 LICENSE 事实一致，含 GPLv3/E-6、不构成定案与许可页链接。
    assert "GNU GENERAL PUBLIC LICENSE" in license_text
    assert "Version 3" in license_text
    license_section = readme.split("## License", 1)[1].split("\n## ", 1)[0]
    assert "GPLv3" in license_section
    assert "E-6" in license_section
    assert "不构成许可定案" in license_section
    assert "docs/site/license-compliance.md" in license_section
    assert "JumpServer" in license_section

    # README 文档导航：两新页链接必须在导航小节（P3-2）。
    docs_nav = readme.split("## 文档", 1)[1].split("\n## ", 1)[0]
    assert "[交付状态看板](docs/site/delivery-status.md)" in docs_nav
    assert "[许可合规与待决策事项](docs/site/license-compliance.md)" in docs_nav

    # 许可页：事实/待决策/免责声明/GPLv3 历史/Edition 技术能力边界/元数据缺口/责任方待定/E-6b blocked。
    assert "## 许可现状事实清单" in license_page
    assert "## 待决策事项清单" in license_page
    assert "不构成法律意见" in license_page
    assert "不构成正式许可定案" in license_page
    for token in (
        "GPLv3",
        "JumpServer",
        "0c2e833d2",
        "JANUSGATE_EDITION",
        "/api/v1/admin/license-summary",
        "/api/v1/admin/license-config",
        "fail-closed",
        "community",
        "不等于",
        "商业授权已授予",
        "pyproject.toml",
        "package.json",
        "Chart.yaml",
        "NOTICE",
        "SPDX",
        "SBOM",
        "法务",
        "产品",
        "工程",
        "E-6b",
        "blocked",
    ):
        assert token in license_page, token
    # 待决策清单覆盖七个决策域，每项有责任方与待定状态。
    decision_section = license_page.split("## 待决策事项清单", 1)[1].split("\n## ", 1)[0]
    for topic in (
        "许可模式",
        "商业授权条款",
        "商标",
        "SBOM",
        "NOTICE",
        "GPL 触发面",
        "签字人",
    ):
        assert topic in decision_section, topic
    assert decision_section.count("待定") >= 7

    # 交付看板：双口径/现场验收未完成/E-6b blocked/验证快照/已知边界与链接。
    assert "双口径" in delivery_page
    assert "代码侧完成度" in delivery_page and "现场验收" in delivery_page
    assert "todo" in delivery_page
    assert "不得写成" in delivery_page
    assert "E-6b" in delivery_page and "blocked" in delivery_page
    assert "## 验证快照" in delivery_page
    assert "## 已知边界与现场未验收项" in delivery_page
    assert "0 个功能域等价" in delivery_page and "19 个部分实现" in delivery_page
    for link in (
        "10-master-evaluation-and-roadmap.md",
        "remediation-task-plan.md",
        "license-compliance.md",
    ):
        assert link in delivery_page, link
    for boundary in (
        "worker.enabled",
        "SIEM",
        "RLS",
        "SQL 报表",
        "轻量归属模型",
        "契约夹具",
        "flaky",
    ):
        assert boundary in delivery_page, boundary

    # 两页 E-6b 状态必须明确 blocked/待决策，不得写成已完成/已定案（P3-1）。
    for page_name, page_text in (
        ("license-compliance", license_page),
        ("delivery-status", delivery_page),
    ):
        e6b_lines = [line for line in page_text.splitlines() if "E-6b" in line]
        assert any("blocked" in line for line in e6b_lines), (
            f"{page_name} 缺少 E-6b blocked 状态"
        )
        for line in e6b_lines:
            assert "已完成" not in line and "已定案" not in line, (
                f"{page_name} 把 E-6b 写成已完成/已定案"
            )

    # index 导航与 manifest/cp 同步（动态集合一致，不硬编码页数）。
    assert "delivery-status.md" in docs_index
    assert "license-compliance.md" in docs_index
    manifest_pages = re.findall(
        r'"([a-z0-9-]+\.md)"', build_script.split('"pages": [', 1)[1].split("]", 1)[0]
    )
    for page in ("delivery-status.md", "license-compliance.md"):
        assert page in manifest_pages, page
    for page in manifest_pages:
        assert f'"$output_abs/{page}"' in build_script, f"manifest 页面 {page} 缺 cp 行"
    actual_pages = {p.name for p in (REPO_ROOT / "docs/site").glob("*.md")}
    assert set(manifest_pages) == actual_pages, (
        f"manifest 与 docs/site 不一致: 多 {set(manifest_pages) - actual_pages} "
        f"缺 {actual_pages - set(manifest_pages)}"
    )

    # roadmap 同步：§3.5 E-6a/E-6b 行、§3.9 拆解、第 4 节第 68/69 条（不锁审核措辞）。
    e6a_rows = [line for line in roadmap.splitlines() if line.startswith("| E-6a")]
    assert e6a_rows, "roadmap §3.5 缺少 E-6a 行"
    e6b_rows = [line for line in roadmap.splitlines() if line.startswith("| E-6b")]
    assert e6b_rows, "roadmap §3.5 缺少 E-6b 行"
    assert "blocked" in e6b_rows[0]
    sec39 = roadmap.split("### 3.9", 1)[1].split("\n## ", 1)[0]
    assert "E-6a" in sec39 and "E-6b" in sec39
    item68 = [line for line in roadmap.splitlines() if line.startswith("68. ")]
    assert item68, "roadmap 第 4 节缺少第 68 条"
    assert "E-6a" in item68[0]
    item69 = [line for line in roadmap.splitlines() if line.startswith("69. ")]
    assert item69, "roadmap 第 4 节缺少第 69 条"
    assert "E-6b" in item69[0] and "blocked" in item69[0]

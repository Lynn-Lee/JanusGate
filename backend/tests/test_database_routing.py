"""Database engine routing regression tests."""
from __future__ import annotations

from typing import Any

from fastapi.routing import APIRoute

from app.api.accounts import router as accounts_router
from app.api.acl import router as acl_router
from app.api.admin_assets import router as admin_assets_router
from app.api.admin_users import router as admin_users_router
from app.api.assets import router as assets_router
from app.api.audits.routes import router as audits_router
from app.api.auth import router as auth_router
from app.api.automation import router as automation_router
from app.api.cas import router as cas_router
from app.api.connectors import router as connectors_router
from app.api.console import router as console_router
from app.api.endpoints import router as endpoints_router
from app.api.governance import router as governance_router
from app.api.job_center import router as job_center_router
from app.api.notification_deliveries import router as notification_deliveries_router
from app.api.notification_rules import router as notification_rules_router
from app.api.notification_subscriptions import router as notification_subscriptions_router
from app.api.notification_templates import router as notification_templates_router
from app.api.passkeys import router as passkeys_router
from app.api.personal import router as personal_router
from app.api.radius import router as radius_router
from app.api.saml import router as saml_router
from app.api.session_recordings import router as session_recordings_router
from app.api.session_sharing import router as session_sharing_router
from app.api.sessions.management import router as management_router
from app.api.sessions.routes import router as sessions_router
from app.api.ssh_certificate_authorities import router as ssh_ca_router
from app.api.ssh_certificates import router as ssh_certificates_router
from app.api.tenancy.routes import router as tenancy_router
from app.api.webhook_endpoints import router as webhook_endpoints_router
from app.api.workflows.routes import router as workflows_router
from app.core.config import Settings
from app.core.database import create_database_engines, get_db, get_read_db

DB_BACKED_GET_ROUTE_ROUTING_INVENTORY = {
    ("GET", "/accounts/"),
    ("GET", "/command-filter-acls/"),
    ("GET", "/command-filter-acls/{acl_id}"),
    ("GET", "/connect-method-acls/"),
    ("GET", "/connect-method-acls/{acl_id}"),
    ("GET", "/login-acls/"),
    ("GET", "/login-acls/{acl_id}"),
    ("GET", "/login-asset-acls/"),
    ("GET", "/login-asset-acls/{acl_id}"),
    ("GET", "/data-masking-rules/"),
    ("GET", "/data-masking-rules/{rule_id}"),
    ("GET", "/admin/users/"),
    ("GET", "/admin/assets/"),
    ("GET", "/admin/assets/{asset_id}"),
    ("GET", "/assets/{asset_id}/connectable-accounts"),
    ("GET", "/accounts/{account_id}/rotations"),
    ("GET", "/accounts/{account_id}/backups"),
    ("GET", "/assets/"),
    ("GET", "/assets/node-counts"),
    ("GET", "/assets/platforms"),
    ("GET", "/assets/{asset_id}/k8s/pods"),
    ("GET", "/assets/{asset_id}"),
    ("GET", "/auth/password/policy"),
    ("GET", "/job-center/executions/"),
    ("GET", "/job-center/executions/{execution_id}"),
    ("GET", "/job-center/jobs/"),
    ("GET", "/job-center/playbooks/"),
    ("GET", "/job-center/variables/"),
    ("GET", "/auth/me"),
    ("GET", "/auth/apikeys"),
    ("GET", "/auth/passkeys/"),
    ("GET", "/auth/radius/settings"),
    ("GET", "/auth/cas/settings"),
    ("GET", "/auth/cas/login-options"),
    ("GET", "/auth/cas/start"),
    ("GET", "/auth/cas/callback"),
    ("GET", "/auth/saml/settings"),
    ("GET", "/auth/saml/login-options"),
    ("GET", "/auth/saml/start"),
    ("GET", "/automation/jobs/runs"),
    ("GET", "/connectors/"),
    ("GET", "/endpoints/"),
    ("GET", "/endpoint-rules/"),
    ("GET", "/governance/labels/"),
    ("GET", "/governance/leak-passwords"),
    ("GET", "/governance/preferences"),
    ("GET", "/governance/reports"),
    ("GET", "/governance/settings"),
    ("GET", "/governance/settings/revisions"),
    ("GET", "/notification-deliveries/"),
    ("GET", "/notification-deliveries/report"),
    ("GET", "/notification-templates/"),
    ("GET", "/notification-templates/{template_id}"),
    ("GET", "/notification-rules/"),
    ("GET", "/notification-subscriptions/"),
    ("GET", "/in-app-messages/"),
    ("GET", "/session-recordings/{recording_id}/commands"),
    ("GET", "/session-recordings/commands"),
    ("GET", "/sessions/"),
    ("GET","/admin/sessions/"),
    ("GET","/sessions/{session_id}"),
    ("GET","/sessions/{session_id}/recordings"),
    ("GET","/session-recordings/{recording_id}"),
    ("GET","/session-recordings/{recording_id}/cast"),
    ("GET", "/ssh-certificate-authorities/"),
    ("GET", "/ssh-certificate-authorities/trust-bundle"),
    ("GET", "/ssh-certificates/"),
    ("GET", "/tenancy/organizations"),
    ("GET", "/tenancy/organizations/accessible"),
    ("GET", "/tenancy/check-slug"),
    ("GET", "/console/onboarding/status"),
    ("GET", "/tenancy/projects"),
    ("GET", "/tenancy/teams"),
    ("GET", "/webhook-endpoints/"),
    ("GET", "/workflows/approval-policies"),
    ("GET", "/workflows/ticket-flows"),
    ("GET", "/workflows/grants/active"),
    ("GET", "/workflows/requests"),
    ("GET", "/workflows/requests/{request_id}"),
    ("GET", "/workflows/ticket-flows"),
    ("GET", "/api/v1/audits/online-sessions"),
}

# #t61/#t78：审计已持久化，但 typed audit GET 路由通过 AuditService 自管读写会话
# （独立 append-only 账本），故这些路由不挂请求级 get_db/get_read_db 依赖。
AUDIT_SELF_MANAGED_GET_ROUTE_ROUTING_INVENTORY = {
    ("GET", "/api/v1/audits/events"),
    ("GET","/api/v1/audits/events/export"),
    ("GET","/api/v1/audits/reports/trends"),
    ("GET", "/api/v1/audits/operate-logs"),
    ("GET", "/api/v1/audits/activity-logs"),
    ("GET", "/api/v1/audits/file-transfers"),
    ("GET", "/api/v1/audits/password-changes"),
    ("GET", "/api/v1/audits/job-logs"),
    ("GET", "/api/v1/audits/login-sessions"),
    ("GET", "/api/v1/audits/reports/compliance"),
    ("GET", "/api/v1/audits/reports/summary"),
}

# #t70：图形录像 coordinator 自管 session factory 读取同租户录像/重放元数据，不挂请求级 DB 依赖。
GRAPHICAL_RECORDING_SELF_MANAGED_GET_ROUTE_ROUTING_INVENTORY = {
    ("GET", "/session-recordings/{recording_id}/graphical-manifest"),
    ("GET", "/session-recordings/{recording_id}/graphical-content"),
    ("GET", "/session-recordings/{recording_id}/graphical-playback"),
    ("GET", "/sessions/{session_id}/graphical-recording"),
    ("GET", "/session-recordings/graphical-replayable"),
}

SESSION_SHARING_DB_BACKED_GET_ROUTE_ROUTING_INVENTORY = {
    ("GET", "/session-sharing/sessions/{session_id}/capability"),
    ("GET", "/session-sharing/sessions/{session_id}/shares"),
    ("GET", "/session-sharing/sessions/{session_id}/joins"),
}

GET_ROUTE_ROUTING_INVENTORY = (
    DB_BACKED_GET_ROUTE_ROUTING_INVENTORY
    | {
        ("GET", "/accounts/vault-capabilities"),
        ("GET", "/auth/capabilities"),
        ("GET", "/auth/sessions"),
    }
    | AUDIT_SELF_MANAGED_GET_ROUTE_ROUTING_INVENTORY
    | GRAPHICAL_RECORDING_SELF_MANAGED_GET_ROUTE_ROUTING_INVENTORY
    | SESSION_SHARING_DB_BACKED_GET_ROUTE_ROUTING_INVENTORY
)

ROUTERS_WITH_GET_ROUTES = [
    accounts_router,
    acl_router,
    admin_assets_router,
    admin_users_router,
    assets_router,
    audits_router,
    auth_router,
    passkeys_router,
    cas_router,
    radius_router,
    saml_router,
    automation_router,
    connectors_router,
    console_router,
    endpoints_router,
    governance_router,
    job_center_router,
    personal_router,
    notification_deliveries_router,
    notification_rules_router,
    notification_subscriptions_router,
    notification_templates_router,
    session_recordings_router,
    session_sharing_router,
    sessions_router,
    management_router,
    ssh_ca_router,
    ssh_certificates_router,
    tenancy_router,
    webhook_endpoints_router,
    workflows_router,
]


def test_all_get_routes_are_classified_in_database_routing_inventory() -> None:
    assert _all_get_route_keys() == GET_ROUTE_ROUTING_INVENTORY


def test_audit_routes_self_manage_sessions_without_request_db_dependency() -> None:
    # #t61：审计已持久化，但 AuditService 自管读写会话（写走主库、读走只读副本），
    # 故审计读路由不挂请求级 get_db/get_read_db 依赖。
    # B-6：通用审计写 POST 路由已删除，审计事件只由服务端内部钩子写入。
    audit_routes = [
        ("GET", "/api/v1/audits/events"),
        ("GET", "/api/v1/audits/reports/compliance"),
        ("GET", "/api/v1/audits/reports/summary"),
    ]
    for method, path in audit_routes:
        dependencies = _route_dependency_calls(router=audits_router, method=method, path=path)
        assert get_db not in dependencies
        assert get_read_db not in dependencies


def test_create_database_engines_defaults_read_engine_to_writer() -> None:
    created_urls: list[str] = []

    def fake_create_engine(url: str, **_: Any) -> str:
        created_urls.append(url)
        return f"engine:{url}"

    settings = Settings(
        SECRET_KEY="test-secret-key-test-secret-key-32",
        DATABASE_URL="postgresql+asyncpg://writer/janusgate",
        DATABASE_READ_REPLICA_URL="",
        _env_file=None,
    )

    engines = create_database_engines(settings=settings, engine_factory=fake_create_engine)

    assert engines.writer == "engine:postgresql+asyncpg://writer/janusgate"
    assert engines.reader == engines.writer
    assert created_urls == ["postgresql+asyncpg://writer/janusgate"]


def test_create_database_engines_uses_configured_read_replica() -> None:
    created_urls: list[str] = []

    def fake_create_engine(url: str, **_: Any) -> str:
        created_urls.append(url)
        return f"engine:{url}"

    settings = Settings(
        SECRET_KEY="test-secret-key-test-secret-key-32",
        DATABASE_URL="postgresql+asyncpg://writer/janusgate",
        DATABASE_READ_REPLICA_URL="postgresql+asyncpg://reader/janusgate",
        _env_file=None,
    )

    engines = create_database_engines(settings=settings, engine_factory=fake_create_engine)

    assert engines.writer == "engine:postgresql+asyncpg://writer/janusgate"
    assert engines.reader == "engine:postgresql+asyncpg://reader/janusgate"
    assert created_urls == [
        "postgresql+asyncpg://writer/janusgate",
        "postgresql+asyncpg://reader/janusgate",
    ]


def test_asset_read_routes_use_read_database_dependency() -> None:
    for path in ("/admin/assets/", "/admin/assets/{asset_id}"):
        dependencies = _route_dependency_calls(router=admin_assets_router, method="GET", path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies
    read_routes = [
        ("GET", "/assets/{asset_id}/connectable-accounts"),
        ("GET", "/assets/"),
        ("GET", "/assets/node-counts"),
        ("GET", "/assets/platforms"),
        ("GET", "/assets/{asset_id}/k8s/pods"),
        ("GET", "/assets/{asset_id}"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_asset_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/assets/"),
        ("DELETE", "/assets/{asset_id}"),
        ("POST", "/assets/platforms"),
        ("PATCH", "/assets/platforms/{platform_id}"),
        ("DELETE", "/assets/platforms/{platform_id}"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_account_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/accounts/"),
        ("GET", "/accounts/{account_id}/rotations"),
        ("GET", "/accounts/{account_id}/backups"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=accounts_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_account_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/accounts/"),
        ("POST", "/accounts/{account_id}/rotations"),
        ("POST", "/accounts/{account_id}/verify-gateway"),
        ("POST", "/accounts/{account_id}/backups"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=accounts_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_admin_users_read_route_uses_read_database_dependency() -> None:
    dependencies = _route_dependency_calls(
        router=admin_users_router, method="GET", path="/admin/users/"
    )

    assert get_read_db in dependencies
    assert get_db not in dependencies


def test_session_recording_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/session-recordings/{recording_id}/commands"),
        ("GET", "/session-recordings/commands"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(
            router=session_recordings_router, method=method, path=path
        )
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_session_recording_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/sessions/{session_id}/recordings"),
        ("POST", "/session-recordings/{recording_id}/commands"),
        ("POST", "/connectors/{connector_id}/session-recordings/{recording_id}/commands"),
        ("POST", "/session-recordings/{recording_id}/close"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(
            router=session_recordings_router, method=method, path=path
        )
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_notification_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        (notification_rules_router, "GET", "/notification-rules/"),
        (notification_deliveries_router, "GET", "/notification-deliveries/"),
        (notification_subscriptions_router, "GET", "/notification-subscriptions/"),
        (notification_subscriptions_router, "GET", "/in-app-messages/"),
        (notification_templates_router, "GET", "/notification-templates/"),
        (notification_templates_router, "GET", "/notification-templates/{template_id}"),
        (notification_deliveries_router, "GET", "/notification-deliveries/report"),
    ]

    for router, method, path in read_routes:
        dependencies = _route_dependency_calls(router=router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_notification_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        (notification_rules_router, "POST", "/notification-rules/"),
        (notification_deliveries_router, "POST", "/notification-rules/{rule_id}/deliveries"),
        (notification_subscriptions_router, "POST", "/notification-subscriptions/"),
        (notification_subscriptions_router, "POST", "/notification-events/"),
        (notification_templates_router, "POST", "/notification-templates/"),
        (notification_templates_router, "PATCH", "/notification-templates/{template_id}"),
        (notification_templates_router, "DELETE", "/notification-templates/{template_id}"),
    ]

    for router, method, path in write_routes:
        dependencies = _route_dependency_calls(router=router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_webhook_endpoint_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/webhook-endpoints/"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(
            router=webhook_endpoints_router, method=method, path=path
        )
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_webhook_endpoint_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/webhook-endpoints/"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(
            router=webhook_endpoints_router, method=method, path=path
        )
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_governance_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/governance/labels/"),
        ("GET", "/governance/settings"),
        ("GET", "/governance/settings/revisions"),
        ("GET", "/governance/preferences"),
        ("GET", "/governance/leak-passwords"),
        ("GET", "/governance/reports"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=governance_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_governance_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/governance/labels/"),
        ("PATCH", "/governance/labels/{label_id}"),
        ("DELETE", "/governance/labels/{label_id}"),
        ("PUT", "/governance/labels/{label_id}/assets"),
        ("PUT", "/governance/labels/{label_id}/bindings/{resource_type}"),
        ("PUT", "/governance/settings"),
        ("PUT", "/governance/preferences"),
        ("POST", "/governance/leak-passwords"),
        ("POST", "/governance/reports"),
        ("POST", "/governance/reports/run"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=governance_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_tenancy_organization_switch_routes_use_expected_database_dependencies() -> None:
    # E-5d：accessible GET 只走读库；active-organization 切换 POST 只走写库。
    read_routes = [
        ("GET", "/tenancy/organizations/accessible"),
    ]
    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=tenancy_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies

    write_routes = [
        ("POST", "/tenancy/active-organization"),
    ]
    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=tenancy_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_ticket_flow_read_route_uses_read_database_dependency() -> None:
    dependencies = _route_dependency_calls(
        router=workflows_router, method="GET", path="/workflows/ticket-flows"
    )
    assert get_read_db in dependencies
    assert get_db not in dependencies




def test_acl_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/command-filter-acls/"),
        ("GET", "/command-filter-acls/{acl_id}"),
        ("GET", "/data-masking-rules/"),
        ("GET", "/data-masking-rules/{rule_id}"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=acl_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_acl_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/command-filter-acls/"),
        ("PATCH", "/command-filter-acls/{acl_id}"),
        ("DELETE", "/command-filter-acls/{acl_id}"),
        ("POST", "/data-masking-rules/"),
        ("PATCH", "/data-masking-rules/{rule_id}"),
        ("DELETE", "/data-masking-rules/{rule_id}"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=acl_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_connector_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/connectors/"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=connectors_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_connector_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/connectors/enrollment-tokens"),
        ("POST", "/connectors/enroll"),
        ("POST", "/connectors/{connector_id}/heartbeat"),
        ("POST", "/connectors/{connector_id}/rotate-key"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=connectors_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_ssh_ca_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        (ssh_ca_router, "GET", "/ssh-certificate-authorities/"),
        (ssh_ca_router, "GET", "/ssh-certificate-authorities/trust-bundle"),
        (ssh_certificates_router, "GET", "/ssh-certificates/"),
    ]

    for router, method, path in read_routes:
        dependencies = _route_dependency_calls(router=router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_ssh_ca_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        (ssh_ca_router, "POST", "/ssh-certificate-authorities/"),
        (ssh_ca_router, "POST", "/ssh-certificate-authorities/{authority_id}/disable"),
        (ssh_certificates_router, "POST", "/ssh-certificates/"),
        (ssh_certificates_router, "POST", "/ssh-certificates/{certificate_id}/revoke"),
    ]

    for router, method, path in write_routes:
        dependencies = _route_dependency_calls(router=router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_automation_job_run_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/automation/jobs/runs"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=automation_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_automation_job_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/automation/jobs/credential-rotations"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=automation_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_auth_me_read_route_uses_read_database_dependency() -> None:
    dependencies = _route_dependency_calls(
        router=auth_router, method="GET", path="/auth/me", recursive=True
    )

    assert get_read_db in dependencies
    assert get_db not in dependencies


def test_auth_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/auth/login"),
        ("POST", "/auth/login/2fa"),
        ("POST", "/auth/token/refresh"),
        ("POST", "/auth/2fa/setup"),
        ("POST", "/auth/2fa/verify"),
        ("POST", "/auth/2fa/disable"),
        ("POST", "/auth/password/change"),
        ("POST", "/auth/apikeys"),
        ("DELETE", "/auth/apikeys/{key_id}"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=auth_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_auth_apikeys_read_route_uses_read_database_dependency() -> None:
    dependencies = _route_dependency_calls(
        router=auth_router, method="GET", path="/auth/apikeys", recursive=True
    )

    assert get_read_db in dependencies
    assert get_db not in dependencies


def test_session_list_read_route_uses_read_service_dependency() -> None:
    dependency_names = _route_dependency_names(
        router=sessions_router, method="GET", path="/sessions/"
    )

    assert "get_read_session_gateway_service" in dependency_names
    assert "get_session_gateway_service" not in dependency_names


def test_session_write_routes_keep_writer_service_dependency() -> None:
    write_routes = [
        ("POST", "/sessions/connection-token"),
        ("POST", "/sessions/"),
        ("POST", "/sessions/{session_id}/close"),
    ]

    for method, path in write_routes:
        dependency_names = _route_dependency_names(
            router=sessions_router, method=method, path=path
        )
        assert "get_session_gateway_service" in dependency_names
        assert "get_read_session_gateway_service" not in dependency_names


def test_workflow_approval_policy_read_routes_use_read_database_dependency() -> None:
    read_routes = [
        ("GET", "/workflows/approval-policies"),
        ("GET", "/workflows/ticket-flows"),
    ]

    for method, path in read_routes:
        dependencies = _route_dependency_calls(router=workflows_router, method=method, path=path)
        assert get_read_db in dependencies
        assert get_db not in dependencies


def test_workflow_approval_policy_write_routes_keep_writer_database_dependency() -> None:
    write_routes = [
        ("POST", "/workflows/approval-policies"),
        ("POST", "/workflows/approval-policies/{policy_id}/versions"),
        ("POST", "/workflows/approval-policies/{policy_id}/rollback"),
    ]

    for method, path in write_routes:
        dependencies = _route_dependency_calls(router=workflows_router, method=method, path=path)
        assert get_db in dependencies
        assert get_read_db not in dependencies


def test_workflow_request_read_routes_use_read_service_dependency() -> None:
    read_routes = [
        ("GET", "/workflows/requests"),
        ("GET", "/workflows/requests/{request_id}"),
        ("GET", "/workflows/grants/active"),
    ]

    for method, path in read_routes:
        dependency_names = _route_dependency_names(
            router=workflows_router, method=method, path=path
        )
        assert "get_read_workflow_service" in dependency_names
        assert "get_workflow_service" not in dependency_names


def test_workflow_request_write_routes_keep_writer_service_dependency() -> None:
    write_routes = [
        ("POST", "/workflows/requests"),
        ("POST", "/workflows/requests/{request_id}/submit"),
        ("POST", "/workflows/requests/{request_id}/approve"),
        ("POST", "/workflows/requests/{request_id}/reject"),
        ("POST", "/workflows/requests/{request_id}/revoke"),
    ]

    for method, path in write_routes:
        dependency_names = _route_dependency_names(
            router=workflows_router, method=method, path=path
        )
        assert "get_workflow_service" in dependency_names
        assert "get_read_workflow_service" not in dependency_names


def _route_dependency_calls(
    *, router: Any = assets_router, method: str, path: str, recursive: bool = False
) -> set[Any]:
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path == path and method in route.methods:
            dependencies = route.dependant.dependencies
            if recursive:
                return _dependency_calls_recursive(dependencies)
            return {dependency.call for dependency in dependencies}
    raise AssertionError(f"Route not found: {method} {path}")


def _route_dependency_names(*, router: Any, method: str, path: str) -> set[str]:
    return {
        getattr(call, "__name__", repr(call))
        for call in _route_dependency_calls(router=router, method=method, path=path)
    }


def _dependency_calls_recursive(dependencies: Any) -> set[Any]:
    calls: set[Any] = set()
    stack = list(dependencies)
    while stack:
        dependency = stack.pop()
        calls.add(dependency.call)
        stack.extend(dependency.dependencies)
    return calls


def _all_get_route_keys() -> set[tuple[str, str]]:
    routes: set[tuple[str, str]] = set()
    for router in ROUTERS_WITH_GET_ROUTES:
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            if "GET" in route.methods:
                routes.add(("GET", route.path))
    return routes

"""对外 HTTP detail/message 与审计 reason 不得带上异常原文。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.api import assets as assets_api
from app.api import governance as governance_api
from app.api import passkeys as passkeys_api
from app.api import radius as radius_api
from app.api import rbac as rbac_api
from app.api import security_keys as security_keys_api
from app.api import session_recordings as recordings_api
from app.api import ssh_certificates as ssh_certificates_api
from app.api.audits.service import audit_service
from app.api.auth import AuthService
from app.api.workflows import routes as workflow_routes
from app.connectors.exception_detail import connector_failure_detail
from app.connectors.k8s_exec import K8sChannelError
from app.connectors.ssh_channel import SshChannelError
from app.core.database import get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.main import app
from app.models.session_recording import SessionCommandEvent
from app.protocols.validation import ProtocolValidationError
from app.rbac.permissions import expand_legacy_admin_permissions
from app.services.auth_public_error import AUTH_PUBLIC_ERROR_CODES, auth_public_error
from app.services.command_search import CommandSearchBackendError, ElasticsearchCommandSearchBackend
from app.services.http_public_error import (
    JOB_CENTER_PUBLIC_ERROR_CODES,
    client_public_error,
    logged_client_error,
)
from app.services.safe_exception import redact_sensitive_text
from tests.test_auth_api_and_service import async_raise, user
from tests.test_auth_exception_text import LeakError, _hidden

_PASSWORD = "hunter2-secret"
_TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0.signaturepart"
_PEM = "-----BEGIN PRIVATE KEY-----\nMIIEsecret\n-----END PRIVATE KEY-----"
_URL = "https://alice:s3cret@idp.example/callback"
_DBAPI = "[parameters: {'password': 'hunter2-secret'}]"
_USER = {
    "id": 1,
    "username": "alice",
    "tenant_id": "default",
    "permissions": list(expand_legacy_admin_permissions([
        "admin",
        "assets:write",
        "rbac:manage",
        "session-recordings:read",
        "ssh-certificates:issue",
        "workflow:admin",
    ])),
}


@pytest.fixture(autouse=True)
def _clear_overrides() -> None:
    app.dependency_overrides.clear()
    yield
    app.dependency_overrides.clear()


def _install_user() -> None:
    app.dependency_overrides[current_user] = lambda: dict(_USER)
    app.dependency_overrides[get_db] = lambda: object()
    app.dependency_overrides[get_read_db] = lambda: object()
    app.dependency_overrides[get_redis] = lambda: object()


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/",
            "raw_path": b"/",
            "query_string": b"",
            "headers": [(b"x-request-id", b"req-leak")],
            "client": ("127.0.0.1", 1234),
            "server": ("test", 80),
        }
    )


def test_url_userinfo_and_policy_text_stay_precise() -> None:
    cleaned = redact_sensitive_text(
        f"callback {_URL} {_DBAPI} password={_PASSWORD} {_PEM} Bearer {_TOKEN}"
    )
    assert "s3cret" not in cleaned
    assert "https://[redacted-userinfo]@idp.example/callback" in cleaned
    assert "[redacted-parameters]" in cleaned
    assert redact_sensitive_text("https://idp.example/ok") == "https://idp.example/ok"
    assert "OIDC discovery 响应无效" in AUTH_PUBLIC_ERROR_CODES
    assert "OIDC discovery 缺少 authorization_endpoint" in AUTH_PUBLIC_ERROR_CODES
    assert "OIDC discovery 缺少 token_endpoint" in AUTH_PUBLIC_ERROR_CODES
    assert "OIDC 端点必须是 HTTPS" in AUTH_PUBLIC_ERROR_CODES
    assert "token 响应无效" in AUTH_PUBLIC_ERROR_CODES
    assert "缺少邮箱" in AUTH_PUBLIC_ERROR_CODES
    assert auth_public_error(ValueError("OIDC discovery 响应无效")) == "OIDC discovery 响应无效"

    kept = "密码长度不能少于 12 位; 必须包含至少 1 个大写字母"
    assert client_public_error(ValueError(kept)) == kept
    assert client_public_error(ValueError("当前密码错误")) == "当前密码错误"
    assert client_public_error(ValueError("TOTP 验证码错误")) == "TOTP 验证码错误"
    assert client_public_error(ValueError("密码长度不能少于 7 位")) == "ValueError"
    assert client_public_error(ValueError("密码长度不能少于 129 位")) == "ValueError"
    assert client_public_error(ValueError(f"{kept}; password={_PASSWORD}")) == "ValueError"
    assert client_public_error(ValueError("INVALID_WORKFLOW_TRANSITION:draft->pending")) == (
        "INVALID_WORKFLOW_TRANSITION:draft->pending"
    )
    assert (
        client_public_error(ValueError("INVALID_WORKFLOW_TRANSITION:draft->secret")) == "ValueError"
    )
    assert (
        client_public_error(PermissionError("JIT_GRANT_NOT_ACTIVE:used"))
        == "JIT_GRANT_NOT_ACTIVE:used"
    )
    assert client_public_error(PermissionError("JIT_GRANT_NOT_ACTIVE:nope")) == "PermissionError"
    assert client_public_error(LeakError()) == "LeakError"


def test_logged_client_error_and_connector_detail_drop_secrets(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    logger = logging.getLogger("test.response.exception")
    assert logged_client_error(logger, "closed", LeakError()) == "LeakError"
    detail = connector_failure_detail(logger, "ssh auth failed", LeakError())
    channel = SshChannelError("SSH_AUTH_FAILED", detail)
    k8s = K8sChannelError(
        "K8S_EXEC_FAILED", connector_failure_detail(logger, "k8s exec failed", LeakError())
    )
    assert channel.detail == "LeakError"
    assert k8s.detail == "LeakError"
    assert _PASSWORD not in str(channel)
    assert _URL not in str(k8s)
    _hidden(caplog.text)


@pytest.mark.asyncio
async def test_unhandled_value_error_keeps_validation_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.ERROR)
    handler = app.exception_handlers[ValueError]
    leaked = await handler(_request(), LeakError())
    body = json.loads(leaked.body)
    assert leaked.status_code == 400
    assert body["code"] == "VALIDATION_ERROR"
    assert body["message"] == "LeakError"
    assert body["detail"] == "LeakError"
    _hidden(json.dumps(body))

    known = await handler(_request(), ValueError("SCOPE_TYPE_INVALID"))
    known_body = json.loads(known.body)
    assert known_body["code"] == "VALIDATION_ERROR"
    assert known_body["message"] == "SCOPE_TYPE_INVALID"
    assert known_body["detail"] == "SCOPE_TYPE_INVALID"
    _hidden(caplog.text)

    for code in (
        "RUNAS_ACCOUNT_NOT_FOUND",
        "AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET",
        "ANSIBLE_PLAYBOOK_NOT_ALLOWED",
        "ADHOC_MODULE_NOT_ALLOWED",
    ):
        kept = await handler(_request(), ValueError(code))
        kept_body = json.loads(kept.body)
        assert kept_body["code"] == "VALIDATION_ERROR"
        assert kept_body["detail"] == code
        assert kept_body["message"] == code


def test_job_center_codes_stay_exact_and_leaks_collapse() -> None:
    for code in JOB_CENTER_PUBLIC_ERROR_CODES:
        assert client_public_error(ValueError(code)) == code
    leaked = ValueError(f"RUNAS_ACCOUNT_NOT_FOUND password={_PASSWORD}")
    assert client_public_error(leaked) == "ValueError"
    assert "password=" not in client_public_error(leaked)


def test_auth_password_and_totp_responses_hide_exception_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    _install_user()
    monkeypatch.setattr(AuthService, "setup_totp", async_raise(LeakError()))
    monkeypatch.setattr(AuthService, "enable_totp", async_raise(LeakError()))
    monkeypatch.setattr(AuthService, "disable_totp", async_raise(LeakError()))
    monkeypatch.setattr(AuthService, "change_password", async_raise(LeakError()))
    with TestClient(app) as client:
        setup = client.post("/api/v1/auth/2fa/setup")
        enable = client.post("/api/v1/auth/2fa/verify", json={"totp_code": "123456"})
        disable = client.post("/api/v1/auth/2fa/disable", json={"totp_code": "123456"})
        changed = client.post(
            "/api/v1/auth/password/change",
            json={"old_password": "old-password", "new_password": "NewPass-123"},
        )
    for response in (setup, enable, disable, changed):
        assert response.status_code == 400
        assert response.json()["detail"] == "LeakError"
        assert response.json()["message"] == "LeakError"
        _hidden(response.text)

    monkeypatch.setattr(AuthService, "change_password", async_raise(ValueError("当前密码错误")))
    with TestClient(app) as client:
        kept = client.post(
            "/api/v1/auth/password/change",
            json={"old_password": "old-password", "new_password": "NewPass-123"},
        )
    assert kept.status_code == 400
    assert kept.json()["detail"] == "当前密码错误"
    assert kept.json()["message"] == "当前密码错误"
    _hidden(caplog.text)


def test_security_key_audit_reason_hides_exception_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    _install_user()
    captured: list[dict[str, Any]] = []

    async def _capture(event: Any, _actor: dict[str, Any]) -> None:
        captured.append(event.metadata)

    account = user(totp_enabled=True)

    async def _load(*_args: object, **_kwargs: object) -> Any:
        return account

    async def _verify(*_args: object, **_kwargs: object) -> bool:
        raise LeakError()

    monkeypatch.setattr(security_keys_api, "_load_current_user", _load)
    monkeypatch.setattr(AuthService, "verify_totp", _verify)
    monkeypatch.setattr(audit_service, "create_event", _capture)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/auth/security-keys/step-up", json={"purpose": "register", "code": "000000"}
        )
    assert response.status_code == 400
    assert response.json()["detail"] == "验证失败"
    assert captured[-1]["reason"] == "LeakError"
    _hidden(response.text)
    _hidden(json.dumps(captured[-1]))

    decode_error = json.JSONDecodeError(f"password={_PASSWORD} {_URL}", "{", 0)
    assert (
        security_keys_api._audit_reason(decode_error, "security key step-up failed")
        == "JSONDecodeError"
    )
    assert security_keys_api._audit_reason(KeyError("missing"), "security key step-up failed") == (
        "PASSKEY_PAYLOAD_INVALID"
    )
    _hidden(caplog.text)


def test_domain_http_details_hide_exception_text(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    _install_user()

    def _scope(**_kwargs: object) -> None:
        raise LeakError()

    async def _settings(*_args: object, **_kwargs: object) -> None:
        raise LeakError()

    async def _protocols(*_args: object, **_kwargs: object) -> None:
        return None

    async def _binding(*_args: object, **_kwargs: object) -> None:
        raise ProtocolValidationError(f"password={_PASSWORD} {_PEM} {_DBAPI}")

    def _host(_host: str) -> str:
        raise LeakError()

    monkeypatch.setattr(rbac_api, "validate_scope", _scope)
    monkeypatch.setattr(governance_api, "upsert_settings", _settings)
    monkeypatch.setattr(assets_api, "ensure_builtin_protocols", _protocols)
    monkeypatch.setattr(assets_api, "validate_asset_protocol_binding", _binding)
    monkeypatch.setattr(radius_api, "_validate_host", _host)

    async def _consume(*_args: object, **_kwargs: object) -> str:
        return json.dumps({"challenge": "abc", "user_id": 1})

    monkeypatch.setattr(passkeys_api, "_consume", _consume)
    monkeypatch.setattr(passkeys_api, "b64url_decode", lambda _value: b"x")
    monkeypatch.setattr(
        passkeys_api, "check_registration", lambda **_kwargs: (_ for _ in ()).throw(LeakError())
    )

    async def _visible(**_kwargs: object) -> None:
        return None

    class _Signer:
        def __init__(self, **_kwargs: object) -> None:
            return None

        async def issue_certificate(self, **_kwargs: object) -> None:
            raise ValueError(f"{_URL} {_TOKEN}")

    monkeypatch.setattr(ssh_certificates_api, "_assert_account_visible", _visible)
    monkeypatch.setattr(ssh_certificates_api, "SshCertificateService", _Signer)
    app.dependency_overrides[ssh_certificates_api.get_ssh_certificate_signer] = lambda: object()

    class _Workflow:
        async def submit_request(self, *_args: object, **_kwargs: object) -> None:
            raise PermissionError(f"password={_PASSWORD}")

    app.dependency_overrides[workflow_routes.get_workflow_service] = lambda: _Workflow()

    async def _delete(self: object, _flow_id: str, *, tenant_id: str) -> None:
        del self, tenant_id
        raise LeakError()

    monkeypatch.setattr(workflow_routes.TicketFlowRepository, "delete_flow", _delete)
    monkeypatch.setattr(recordings_api.settings, "COMMAND_SEARCH_BACKEND", "elasticsearch")
    monkeypatch.setattr(
        recordings_api.settings, "COMMAND_SEARCH_ENDPOINT", "https://search.example"
    )
    monkeypatch.setattr(recordings_api.settings, "COMMAND_SEARCH_INDEX", "commands")
    monkeypatch.setattr(recordings_api.settings, "COMMAND_SEARCH_BEARER_TOKEN", "search-token")

    async def _search(self: object, **_kwargs: object) -> None:
        del self
        raise CommandSearchBackendError(
            f"password={_PASSWORD} Bearer {_TOKEN} {_PEM} {_URL} {_DBAPI}"
        )

    monkeypatch.setattr(ElasticsearchCommandSearchBackend, "search", _search)

    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        role = client.post(
            "/api/v1/roles/",
            json={"name": "ops", "display_name": "Ops", "scope_type": "system"},
        )
        settings = client.put("/api/v1/governance/settings", json={"items": []})
        asset = client.post(
            "/api/v1/assets/",
            json={"name": "host", "address": "10.0.0.8", "platform_id": 1},
        )
        radius = client.put(
            "/api/v1/auth/radius/settings",
            json={"enabled": False, "host": "radius.example", "shared_secret": "shared-secret"},
        )
        passkey = client.post(
            "/api/v1/auth/passkeys/register",
            json={
                "challenge_id": "challenge-1",
                "credential_id": "credential-1",
                "client_data_json": "e30",
                "authenticator_data": "e30",
                "public_key_spki": "e30",
            },
        )
        certificate = client.post(
            "/api/v1/ssh-certificates/",
            json={
                "ca_id": 1,
                "asset_id": 1,
                "account_id": 1,
                "principal": "root",
                "public_key": "ssh-ed25519 AAAA",
            },
        )
        workflow = client.post("/api/v1/workflows/requests/req-1/submit")
        ticket = client.delete("/api/v1/workflows/ticket-flows/flow-1")
        search = client.get("/api/v1/session-recordings/commands", params={"query": "id"})

    expected = {
        role: (400, "LeakError"),
        settings: (400, "LeakError"),
        asset: (400, "ProtocolValidationError"),
        radius: (400, "LeakError"),
        passkey: (400, "LeakError"),
        certificate: (400, "ValueError"),
        workflow: (403, "PermissionError"),
        ticket: (400, "LeakError"),
        search: (503, "CommandSearchBackendError"),
    }
    for response, (status_code, detail) in expected.items():
        assert response.status_code == status_code
        assert response.json()["detail"] == detail
        assert response.json()["message"] == detail
        _hidden(response.text)
    _hidden(caplog.text)


def test_known_domain_codes_remain_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_user()

    class _Missing:
        async def submit_request(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("WORKFLOW_REQUEST_NOT_FOUND")

    class _Transition:
        async def submit_request(self, *_args: object, **_kwargs: object) -> None:
            raise ValueError("INVALID_WORKFLOW_TRANSITION:draft->pending")

    class _Approve:
        async def submit_request(self, *_args: object, **_kwargs: object) -> None:
            raise PermissionError("WORKFLOW_APPROVE_NOT_ALLOWED")

    async def _missing(self: object, _flow_id: str, *, tenant_id: str) -> None:
        del self, tenant_id
        raise ValueError("TICKET_FLOW_NOT_FOUND")

    async def _busy(self: object, _flow_id: str, *, tenant_id: str) -> None:
        del self, tenant_id
        raise ValueError("TICKET_FLOW_IN_PROGRESS")

    async def _type(self: object, _flow_id: str, *, tenant_id: str) -> None:
        del self, tenant_id
        raise ValueError("TICKET_FLOW_TYPE_INVALID")

    monkeypatch.setattr(
        rbac_api,
        "validate_scope",
        lambda **_kwargs: (_ for _ in ()).throw(ValueError("SCOPE_TYPE_INVALID")),
    )
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        scope = client.post(
            "/api/v1/roles/",
            json={"name": "ops", "display_name": "Ops", "scope_type": "system"},
        )
    assert scope.status_code == 400
    assert scope.json()["detail"] == "SCOPE_TYPE_INVALID"

    app.dependency_overrides[workflow_routes.get_workflow_service] = lambda: _Missing()
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        missing = client.post("/api/v1/workflows/requests/req-1/submit")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "WORKFLOW_REQUEST_NOT_FOUND"

    app.dependency_overrides[workflow_routes.get_workflow_service] = lambda: _Transition()
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        transition = client.post("/api/v1/workflows/requests/req-1/submit")
    assert transition.json()["detail"] == "INVALID_WORKFLOW_TRANSITION:draft->pending"

    app.dependency_overrides[workflow_routes.get_workflow_service] = lambda: _Approve()
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        denied = client.post("/api/v1/workflows/requests/req-1/submit")
    assert denied.status_code == 403
    assert denied.json()["detail"] == "WORKFLOW_APPROVE_NOT_ALLOWED"

    monkeypatch.setattr(workflow_routes.TicketFlowRepository, "delete_flow", _missing)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        absent = client.delete("/api/v1/workflows/ticket-flows/flow-1")
    assert absent.status_code == 404
    assert absent.json()["detail"] == "TICKET_FLOW_NOT_FOUND"

    monkeypatch.setattr(workflow_routes.TicketFlowRepository, "delete_flow", _busy)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        busy = client.delete("/api/v1/workflows/ticket-flows/flow-1")
    assert busy.status_code == 400
    assert busy.json()["detail"] == "有进行中的工单"

    monkeypatch.setattr(workflow_routes.TicketFlowRepository, "delete_flow", _type)
    with TestClient(app, headers={"reason": "approved maintenance"}) as client:
        invalid = client.delete("/api/v1/workflows/ticket-flows/flow-1")
    assert invalid.status_code == 400
    assert invalid.json()["detail"] == "不支持的审批流类型"


@pytest.mark.asyncio
async def test_observation_log_has_no_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)

    async def _publish(*_args: object, **_kwargs: object) -> None:
        raise LeakError()

    monkeypatch.setattr(recordings_api.session_observation_broker, "publish", _publish)
    event = SessionCommandEvent(
        tenant_id="default",
        recording_id=1,
        session_id="sess-1",
        sequence=1,
        command="id",
        exit_code=0,
        output_excerpt="",
        occurred_at=datetime(2026, 10, 10, tzinfo=UTC),
    )
    await recordings_api._publish_observation_event(event)
    assert "Traceback" not in caplog.text
    _hidden(caplog.text)

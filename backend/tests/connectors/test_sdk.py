from __future__ import annotations

import httpx
import pytest

from app.connectors.schemas import ConnectorCapability


def _connector_json(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": 7,
        "tenant_id": "tenant-a",
        "name": "koko-prod-1",
        "environment": "prod",
        "public_key_fingerprint": "sha256:key-old",
        "previous_public_key_fingerprint": None,
        "capabilities": ["ssh"],
        "status": "active",
        "mtls_bound": True,
        "attestation_bound": False,
        "registered_at": "2026-07-04T00:00:00Z",
        "last_heartbeat_at": None,
        "key_rotated_at": None,
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
async def test_connector_sdk_issue_enroll_heartbeat_rotate_auth_boundaries() -> None:
    from app.connectors.sdk import ConnectorSdkClient

    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/api/v1/connectors/enrollment-tokens" and request.method == "POST":
            assert request.headers["authorization"] == "Bearer admin-token"
            return httpx.Response(
                201,
                json={
                    "id": 3,
                    "enrollment_token": "jge_secret-enrollment-token",
                    "expires_at": "2026-07-04T00:15:00Z",
                    "created_at": "2026-07-04T00:00:00Z",
                    "ttl_seconds": 900,
                    "connector_name": None,
                    "environment": None,
                    "public_key_bound": False,
                    "mtls_bound": True,
                    "attestation_bound": False,
                },
            )
        if path == "/api/v1/connectors/enroll" and request.method == "POST":
            # 注册路径不得携带管理 bearer。
            assert "authorization" not in request.headers
            return httpx.Response(201, json=_connector_json())
        if path == "/api/v1/connectors/7/heartbeat" and request.method == "POST":
            assert request.headers["authorization"] == "Bearer admin-token"
            return httpx.Response(
                200, json=_connector_json(last_heartbeat_at="2026-07-04T00:01:00Z")
            )
        if path == "/api/v1/connectors/7/rotate-key" and request.method == "POST":
            assert request.headers["authorization"] == "Bearer admin-token"
            return httpx.Response(
                200,
                json=_connector_json(
                    public_key_fingerprint="sha256:key-new",
                    previous_public_key_fingerprint="sha256:key-old",
                    last_heartbeat_at="2026-07-04T00:01:00Z",
                    key_rotated_at="2026-07-04T00:02:00Z",
                ),
            )
        return httpx.Response(404, json={"code": "NOT_FOUND", "detail": "NOT_FOUND"})

    async with httpx.AsyncClient(
        base_url="https://janusgate.example",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        sdk = ConnectorSdkClient(
            base_url="https://janusgate.example",
            access_token="admin-token",
            http_client=http_client,
        )
        issued = await sdk.issue_enrollment_token(
            mtls_certificate_fingerprint="sha256:client-cert"
        )
        assert issued.enrollment_token == "jge_secret-enrollment-token"
        created = await sdk.enroll(
            enrollment_token=issued.enrollment_token,
            name="koko-prod-1",
            environment="prod",
            public_key_fingerprint="sha256:key-old",
            capabilities=[ConnectorCapability.SSH],
            mtls_certificate_fingerprint="sha256:client-cert",
        )
        heartbeat = await sdk.heartbeat(created.id)
        rotated = await sdk.rotate_key(created.id, public_key_fingerprint="sha256:key-new")

    assert [request.url.path for request in seen] == [
        "/api/v1/connectors/enrollment-tokens",
        "/api/v1/connectors/enroll",
        "/api/v1/connectors/7/heartbeat",
        "/api/v1/connectors/7/rotate-key",
    ]
    assert created.id == 7
    assert heartbeat.last_heartbeat_at is not None
    assert rotated.public_key_fingerprint == "sha256:key-new"
    assert rotated.previous_public_key_fingerprint == "sha256:key-old"


@pytest.mark.asyncio
async def test_connector_sdk_error_does_not_leak_access_token() -> None:
    from app.connectors.sdk import ConnectorSdkClient, ConnectorSdkError

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret-admin-token"
        return httpx.Response(
            403,
            json={
                "code": "CONNECTOR_NOT_ACTIVE",
                "detail": "CONNECTOR_NOT_ACTIVE",
                "message": "CONNECTOR_NOT_ACTIVE",
            },
        )

    async with httpx.AsyncClient(
        base_url="https://janusgate.example",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        sdk = ConnectorSdkClient(
            base_url="https://janusgate.example",
            access_token="secret-admin-token",
            http_client=http_client,
        )
        with pytest.raises(ConnectorSdkError) as exc_info:
            await sdk.heartbeat(7)

    assert exc_info.value.status_code == 403
    assert exc_info.value.code == "CONNECTOR_NOT_ACTIVE"
    assert "secret-admin-token" not in str(exc_info.value)


@pytest.mark.asyncio
async def test_connector_sdk_enroll_error_does_not_leak_tokens() -> None:
    from app.connectors.sdk import ConnectorSdkClient, ConnectorSdkError

    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        return httpx.Response(
            409,
            json={
                "code": "ENROLLMENT_TOKEN_ALREADY_USED",
                "detail": "ENROLLMENT_TOKEN_ALREADY_USED",
            },
        )

    async with httpx.AsyncClient(
        base_url="https://janusgate.example",
        transport=httpx.MockTransport(handler),
    ) as http_client:
        sdk = ConnectorSdkClient(
            base_url="https://janusgate.example",
            access_token="secret-admin-token",
            http_client=http_client,
        )
        with pytest.raises(ConnectorSdkError) as exc_info:
            await sdk.enroll(
                enrollment_token="jge_secret-enrollment-token",
                name="koko-prod-1",
                environment="prod",
                public_key_fingerprint="sha256:key-old",
                capabilities=[ConnectorCapability.SSH],
            )

    assert exc_info.value.status_code == 409
    assert exc_info.value.code == "ENROLLMENT_TOKEN_ALREADY_USED"
    assert "jge_secret-enrollment-token" not in str(exc_info.value)
    assert "secret-admin-token" not in str(exc_info.value)

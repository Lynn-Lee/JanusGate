"""Lightweight HTTP SDK for connector management clients."""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import httpx

from app.api.connector_schemas import (
    ConnectorEnrollmentTokenResponse,
    ConnectorResponse,
)
from app.connectors.schemas import ConnectorCapability


class ConnectorSdkError(RuntimeError):
    """SDK error that carries API error metadata without secret-bearing context."""

    def __init__(self, *, status_code: int, code: str, detail: str) -> None:
        self.status_code = status_code
        self.code = code
        self.detail = detail
        super().__init__(f"JanusGate connector API error {status_code}: {code}")


class ConnectorSdkClient:
    """Small async client for JanusGate connector lifecycle calls."""

    def __init__(
        self,
        *,
        base_url: str,
        access_token: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/") + "/"
        self._access_token = access_token
        self._client = http_client or httpx.AsyncClient()

    async def issue_enrollment_token(
        self,
        *,
        ttl_seconds: int = 900,
        connector_name: str | None = None,
        environment: str | None = None,
        public_key_fingerprint: str | None = None,
        mtls_certificate_fingerprint: str | None = None,
        attestation_nonce: str | None = None,
        attestation_digest: str | None = None,
    ) -> ConnectorEnrollmentTokenResponse:
        """用管理 access_token 签发一次性 enrollment token（明文仅此一次返回）。"""
        payload: dict[str, Any] = {"ttl_seconds": ttl_seconds}
        if connector_name is not None:
            payload["connector_name"] = connector_name
        if environment is not None:
            payload["environment"] = environment
        if public_key_fingerprint is not None:
            payload["public_key_fingerprint"] = public_key_fingerprint
        if mtls_certificate_fingerprint is not None:
            payload["mtls_certificate_fingerprint"] = mtls_certificate_fingerprint
        if attestation_nonce is not None:
            payload["attestation_nonce"] = attestation_nonce
        if attestation_digest is not None:
            payload["attestation_digest"] = attestation_digest

        response = await self._request(
            "POST", "/api/v1/connectors/enrollment-tokens", json=payload
        )
        return ConnectorEnrollmentTokenResponse.model_validate(response)

    async def enroll(
        self,
        *,
        enrollment_token: str,
        name: str,
        environment: str,
        public_key_fingerprint: str,
        capabilities: list[ConnectorCapability],
        mtls_certificate_fingerprint: str | None = None,
        attestation_nonce: str | None = None,
        attestation_digest: str | None = None,
    ) -> ConnectorResponse:
        """凭 enrollment token 注册连接器；不向该路径发送管理 bearer。"""
        payload: dict[str, Any] = {
            "enrollment_token": enrollment_token,
            "name": name,
            "environment": environment,
            "public_key_fingerprint": public_key_fingerprint,
            "capabilities": [capability.value for capability in capabilities],
        }
        if mtls_certificate_fingerprint is not None:
            payload["mtls_certificate_fingerprint"] = mtls_certificate_fingerprint
        if attestation_nonce is not None:
            payload["attestation_nonce"] = attestation_nonce
        if attestation_digest is not None:
            payload["attestation_digest"] = attestation_digest

        response = await self._request(
            "POST", "/api/v1/connectors/enroll", json=payload, authenticated=False
        )
        return ConnectorResponse.model_validate(response)

    async def heartbeat(self, connector_id: int) -> ConnectorResponse:
        response = await self._request(
            "POST", f"/api/v1/connectors/{connector_id}/heartbeat"
        )
        return ConnectorResponse.model_validate(response)

    async def rotate_key(
        self,
        connector_id: int,
        *,
        public_key_fingerprint: str,
    ) -> ConnectorResponse:
        response = await self._request(
            "POST",
            f"/api/v1/connectors/{connector_id}/rotate-key",
            json={"public_key_fingerprint": public_key_fingerprint},
        )
        return ConnectorResponse.model_validate(response)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self._access_token}"} if authenticated else {}
        response = await self._client.request(
            method,
            self._url(path),
            headers=headers,
            json=json,
        )
        if response.is_error:
            raise self._error_from_response(response)
        parsed: dict[str, Any] = response.json()
        return parsed

    def _url(self, path: str) -> str:
        return urljoin(self._base_url, path.lstrip("/"))

    @staticmethod
    def _error_from_response(response: httpx.Response) -> ConnectorSdkError:
        body: dict[str, Any]
        try:
            parsed = response.json()
            body = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            body = {}
        code = str(body.get("code") or body.get("detail") or f"HTTP_{response.status_code}")
        detail = str(body.get("detail") or code)
        return ConnectorSdkError(
            status_code=response.status_code,
            code=code,
            detail=detail,
        )

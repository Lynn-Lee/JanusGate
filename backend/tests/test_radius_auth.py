"""#t76 RADIUS Access-Request：口令隐藏、响应认证字、拒绝与超时。"""

from __future__ import annotations

import hashlib

import pytest

from app.services.radius_auth import (
    ACCESS_ACCEPT,
    ACCESS_REJECT,
    RadiusAuthenticator,
    access_accepted,
    build_access_request,
    hide_user_password,
)


class FakeTransport:
    def __init__(self, response: bytes | None = None, *, fail: str | None = None) -> None:
        self.response = response
        self.fail = fail
        self.payloads: list[bytes] = []

    async def exchange(self, *, host: str, port: int, payload: bytes, timeout_seconds: float) -> bytes:
        del host, port, timeout_seconds
        self.payloads.append(payload)
        if self.fail:
            raise ValueError(self.fail)
        assert self.response is not None
        return self.response


def _signed_response(*, code: int, identifier: int, request_authenticator: bytes, secret: str) -> bytes:
    length = 20
    header = bytes((code, identifier)) + length.to_bytes(2, "big") + b"\x00" * 16
    authenticator = hashlib.md5(
        header[:4] + request_authenticator + secret.encode(), usedforsecurity=False
    ).digest()
    return header[:4] + authenticator


class ResigningTransport(FakeTransport):
    def __init__(self, secret: str) -> None:
        super().__init__(b"")
        self.secret = secret

    async def exchange(self, *, host: str, port: int, payload: bytes, timeout_seconds: float) -> bytes:
        await super().exchange(host=host, port=port, payload=payload, timeout_seconds=timeout_seconds)
        return _signed_response(
            code=ACCESS_ACCEPT,
            identifier=payload[1],
            request_authenticator=payload[4:20],
            secret=self.secret,
        )


@pytest.mark.asyncio
async def test_radius_accept_hides_password_and_checks_response_authenticator() -> None:
    secret = "radius-secret"
    password = "radius-password"
    authenticator = b"0123456789abcdef"
    request = build_access_request(
        identifier=7,
        authenticator=authenticator,
        username="alice",
        password=password,
        shared_secret=secret,
        nas_identifier="janusgate",
    )
    assert password.encode() not in request
    assert secret.encode() not in request
    assert hide_user_password(password, secret, authenticator) in request
    transport = ResigningTransport(secret)
    assert await RadiusAuthenticator(transport=transport).authenticate(
        host="radius.example.test",
        port=1812,
        shared_secret=secret,
        username="alice",
        password=password,
    )
    assert password.encode() not in transport.payloads[0]


@pytest.mark.asyncio
async def test_radius_reject_and_bad_authenticator_fail_closed() -> None:
    secret = "radius-secret"
    request_authenticator = b"0123456789abcdef"
    reject = _signed_response(
        code=ACCESS_REJECT, identifier=3, request_authenticator=request_authenticator, secret=secret
    )
    assert access_accepted(
        reject, request_authenticator=request_authenticator, shared_secret=secret, identifier=3
    ) is False
    tampered = bytearray(reject)
    tampered[4] ^= 0x01
    with pytest.raises(ValueError, match="RADIUS_RESPONSE_INVALID"):
        access_accepted(
            bytes(tampered),
            request_authenticator=request_authenticator,
            shared_secret=secret,
            identifier=3,
        )


@pytest.mark.asyncio
async def test_radius_timeout_does_not_echo_secret() -> None:
    transport = FakeTransport(fail="RADIUS_TIMEOUT")
    client = RadiusAuthenticator(transport=transport)
    with pytest.raises(ValueError, match="RADIUS_TIMEOUT") as caught:
        await client.authenticate(
            host="radius.example.test",
            port=1812,
            shared_secret="radius-secret",
            username="alice",
            password="radius-password",
        )
    assert "radius-secret" not in str(caught.value)
    assert "radius-password" not in str(caught.value)

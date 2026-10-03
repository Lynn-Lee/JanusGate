"""#t76 RADIUS Access-Request 客户端。

共享密钥与用户口令只在本次调用内存中出现。异常码不携带口令、共享密钥或原始报文。
响应必须校验 Response Authenticator，失败即 fail-closed。
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from collections.abc import Awaitable
from typing import Protocol

ACCESS_REQUEST = 1
ACCESS_ACCEPT = 2
ACCESS_REJECT = 3
ATTR_USER_NAME = 1
ATTR_USER_PASSWORD = 2
ATTR_NAS_IDENTIFIER = 32
_HEADER_LENGTH = 20
_BLOCK = 16


class RadiusTransport(Protocol):
    def exchange(
        self,
        *,
        host: str,
        port: int,
        payload: bytes,
        timeout_seconds: float,
    ) -> Awaitable[bytes]: ...


class UdpRadiusTransport:
    """真实 UDP 传输。测试注入假传输，避免依赖外部 RADIUS。"""

    async def exchange(
        self,
        *,
        host: str,
        port: int,
        payload: bytes,
        timeout_seconds: float,
    ) -> bytes:
        loop = asyncio.get_running_loop()
        response: asyncio.Future[bytes] = loop.create_future()

        def protocol_factory() -> asyncio.DatagramProtocol:
            return _RadiusDatagramProtocol(response)

        try:
            transport, _protocol = await asyncio.wait_for(
                loop.create_datagram_endpoint(protocol_factory, remote_addr=(host, port)),
                timeout=timeout_seconds,
            )
        except TimeoutError as exc:
            raise ValueError("RADIUS_TIMEOUT") from exc
        except OSError as exc:
            raise ValueError("RADIUS_TRANSPORT_FAILED") from exc
        try:
            transport.sendto(payload)
            return await asyncio.wait_for(response, timeout=timeout_seconds)
        except TimeoutError as exc:
            raise ValueError("RADIUS_TIMEOUT") from exc
        finally:
            transport.close()


class RadiusAuthenticator:
    """发送 User-Name / User-Password Access-Request，并校验响应认证字。"""

    def __init__(self, *, transport: RadiusTransport | None = None) -> None:
        self._transport = transport or UdpRadiusTransport()

    async def authenticate(
        self,
        *,
        host: str,
        port: int,
        shared_secret: str,
        username: str,
        password: str,
        nas_identifier: str = "janusgate",
        timeout_seconds: float = 5.0,
    ) -> bool:
        if not username.strip() or not password or not shared_secret:
            raise ValueError("RADIUS_AUTH_FAILED")
        request_id = secrets.randbelow(256)
        request_authenticator = secrets.token_bytes(_BLOCK)
        packet = build_access_request(
            identifier=request_id,
            authenticator=request_authenticator,
            username=username,
            password=password,
            shared_secret=shared_secret,
            nas_identifier=nas_identifier,
        )
        response = await self._transport.exchange(
            host=host,
            port=port,
            payload=packet,
            timeout_seconds=timeout_seconds,
        )
        return access_accepted(
            response,
            request_authenticator=request_authenticator,
            shared_secret=shared_secret,
            identifier=request_id,
        )


def build_access_request(
    *,
    identifier: int,
    authenticator: bytes,
    username: str,
    password: str,
    shared_secret: str,
    nas_identifier: str,
) -> bytes:
    """构造 Access-Request。口令按 RFC 2865 隐藏，报文中不出现明文。"""

    if len(authenticator) != _BLOCK:
        raise ValueError("RADIUS_AUTH_FAILED")
    attributes = b"".join(
        (
            _attribute(ATTR_USER_NAME, username.encode()),
            _attribute(
                ATTR_USER_PASSWORD,
                hide_user_password(password, shared_secret, authenticator),
            ),
            _attribute(ATTR_NAS_IDENTIFIER, nas_identifier.encode()),
        )
    )
    length = _HEADER_LENGTH + len(attributes)
    header = bytes((ACCESS_REQUEST, identifier)) + length.to_bytes(2, "big") + authenticator
    return header + attributes


def access_accepted(
    packet: bytes,
    *,
    request_authenticator: bytes,
    shared_secret: str,
    identifier: int,
) -> bool:
    """校验响应认证字后判断 Access-Accept / Access-Reject。"""

    if len(packet) < _HEADER_LENGTH:
        raise ValueError("RADIUS_RESPONSE_INVALID")
    code = packet[0]
    response_id = packet[1]
    length = int.from_bytes(packet[2:4], "big")
    if length != len(packet) or length > 4096 or response_id != identifier:
        raise ValueError("RADIUS_RESPONSE_INVALID")
    expected = hashlib.md5(
        packet[:4] + request_authenticator + packet[_HEADER_LENGTH:length] + shared_secret.encode(),
        usedforsecurity=False,
    ).digest()
    if not secrets.compare_digest(expected, packet[4:_HEADER_LENGTH]):
        raise ValueError("RADIUS_RESPONSE_INVALID")
    if code == ACCESS_ACCEPT:
        return True
    if code == ACCESS_REJECT:
        return False
    raise ValueError("RADIUS_AUTH_FAILED")


def hide_user_password(password: str, shared_secret: str, authenticator: bytes) -> bytes:
    raw = password.encode()
    if not raw or len(raw) > 128:
        raise ValueError("RADIUS_AUTH_FAILED")
    if len(raw) % _BLOCK:
        raw += b"\x00" * (_BLOCK - len(raw) % _BLOCK)
    secret = shared_secret.encode()
    hidden = bytearray()
    previous = authenticator
    for offset in range(0, len(raw), _BLOCK):
        digest = hashlib.md5(secret + previous, usedforsecurity=False).digest()
        block = bytes(left ^ right for left, right in zip(raw[offset : offset + _BLOCK], digest, strict=True))
        hidden.extend(block)
        previous = block
    return bytes(hidden)


def _attribute(attr_type: int, value: bytes) -> bytes:
    if not value or len(value) > 253:
        raise ValueError("RADIUS_AUTH_FAILED")
    return bytes((attr_type, len(value) + 2)) + value


class _RadiusDatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, response: asyncio.Future[bytes]) -> None:
        self._response = response

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        del addr
        if not self._response.done():
            self._response.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self._response.done():
            self._response.set_exception(ValueError("RADIUS_TRANSPORT_FAILED"))
        del exc

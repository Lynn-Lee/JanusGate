"""Validate generic WebHook targets and connect only to an approved address."""
from __future__ import annotations

import asyncio
import socket
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

import httpx

from app.core.config import settings

_INTRANET = tuple(ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


class ChannelValidationError(ValueError):
    """渠道 URL / 凭据校验失败，`args[0]` 为稳定业务错误码。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _allowed(address: IPv4Address | IPv6Address) -> bool:
    if isinstance(address, IPv6Address):
        if address.is_site_local or address.scope_id is not None:
            return False
        address = address.ipv4_mapped or address
    if settings.NOTIFICATION_WEBHOOK_ALLOW_PRIVATE_NETWORKS and any(
        address in network for network in _INTRANET
    ):
        return True
    return address.is_global and not address.is_multicast and not address.is_reserved


def resolve_webhook_target(url: str) -> tuple[httpx.URL, str]:
    try:
        target = httpx.URL(url)
        host = target.raw_host.decode("ascii")
        if target.scheme != "https" or not host or target.userinfo or "%" in host:
            raise ValueError
        if target.port is not None and not 1 <= target.port <= 65535:
            raise ValueError
        try:
            addresses = [ip_address(host)]
        except ValueError:
            records = socket.getaddrinfo(
                host, target.port or 443, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM,
            )
            addresses = [ip_address(record[4][0]) for record in records]
    except (ValueError, httpx.InvalidURL, OSError, OverflowError):
        raise ChannelValidationError("INVALID_WEBHOOK_URL") from None
    if not addresses or not all(map(_allowed, addresses)):
        raise ChannelValidationError("CHANNEL_HOST_NOT_ALLOWED")
    return target, str(addresses[0])


def webhook_http_client(timeout_seconds: float) -> httpx.AsyncClient:
    # HTTP pools key on IP after pinning. Never reuse TLS sessions between virtual hosts.
    transport = httpx.AsyncHTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))
    return httpx.AsyncClient(
        transport=transport, timeout=timeout_seconds, trust_env=False, follow_redirects=False,
    )


async def post_webhook(
    client: httpx.AsyncClient, url: str, *, headers: dict[str, str], body: dict[str, object],
) -> httpx.Response:
    # DNS and HTTPS share one delivery budget under the worker's scheduler lock.
    async with asyncio.timeout(settings.NOTIFICATION_DELIVERY_TIMEOUT_SECONDS):
        target, address = await asyncio.to_thread(resolve_webhook_target, url)
        # Build Host from the original authority (including port), without client cookies.
        request = httpx.Request(
            "POST", target, headers={**headers, "Connection": "close"}, json=body,
            extensions={"sni_hostname": target.raw_host.decode("ascii")},
        )
        request.url = target.copy_with(host=address)
        return await client.send(request, follow_redirects=False)

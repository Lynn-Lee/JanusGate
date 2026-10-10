"""登录相关的客户端 IP。

``TRUSTED_PROXY_CIDRS`` 为空时只用连接对端，不读 ``X-Forwarded-For``。
配置后，仅当对端落在受信网段内，才从 ``X-Forwarded-For`` 自右向左取第一个非受信地址。
"""

from __future__ import annotations

import ipaddress

from fastapi import Request

_IP_LIMIT = 120


def parse_trusted_proxy_cidrs(
    raw: str,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """逗号分隔的 CIDR。空字符串表示不信任任何代理。非法项直接拒绝。"""

    if not raw or not raw.strip():
        return ()
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        try:
            networks.append(ipaddress.ip_network(item, strict=False))
        except ValueError as exc:
            raise ValueError(f"TRUSTED_PROXY_CIDRS 无法解析: {item}") from exc
    return tuple(networks)


def resolve_client_ip(request: Request, trusted_cidrs: str) -> str:
    """返回用于限流、活动日志和登录会话的客户端 IP，最长 120 字。"""

    peer = _peer_host(request)
    try:
        networks = parse_trusted_proxy_cidrs(trusted_cidrs)
    except ValueError:
        networks = ()
    if not networks or not _is_trusted(peer, networks):
        return _clip(peer)
    for token in reversed(_forwarded_tokens(request)):
        host = _ip_token(token)
        if not host or _is_trusted(host, networks):
            continue
        return _clip(host)
    return _clip(peer)


def _peer_host(request: Request) -> str:
    client = request.client
    if client is None or not client.host:
        return ""
    return client.host


def _forwarded_tokens(request: Request) -> list[str]:
    header = request.headers.get("x-forwarded-for") or ""
    return [part.strip() for part in header.split(",") if part.strip()]


def _ip_token(token: str) -> str:
    text = token.strip().strip('"')
    if text.startswith("[") and "]" in text:
        text = text[1 : text.index("]")]
    if _is_ip(text):
        return text
    if text.count(":") == 1:
        host, port = text.rsplit(":", 1)
        if port.isdigit() and _is_ip(host):
            return host
    return ""


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _is_trusted(
    host: str,
    networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in networks)


def _clip(value: str) -> str:
    return value[:_IP_LIMIT]

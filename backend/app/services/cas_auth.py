"""#t76 CAS 3.0 service ticket 校验。

CAS 服务器必须是 HTTPS。校验响应里的票据和 XML 不进入异常文本。
不自动创建本地用户。
"""

from __future__ import annotations

from urllib.parse import urlencode, urlparse

import httpx
from defusedxml import ElementTree as DefusedET
from defusedxml.common import DefusedXmlException

CAS_NS = {"cas": "http://www.yale.edu/tp/cas"}


def validate_cas_server_url(server_url: str) -> str:
    cleaned = (server_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() != "https" or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError("CAS_SERVER_MUST_BE_HTTPS")
    if parsed.query or parsed.fragment:
        raise ValueError("CAS_SERVER_MUST_BE_HTTPS")
    return cleaned


def build_login_url(*, server_url: str, service_url: str) -> str:
    base = validate_cas_server_url(server_url)
    if not service_url.strip():
        raise ValueError("CAS_SERVICE_MISSING")
    return f"{base}/login?{urlencode({'service': service_url})}"


def parse_cas_username(body: str) -> str:
    """从 serviceValidate XML 取出用户名。失败、DOCTYPE 和空用户都拒绝。"""

    text = body or ""
    lowered = text.lower()
    if "<!doctype" in lowered or "<!entity" in lowered:
        raise ValueError("CAS_RESPONSE_INVALID")
    try:
        root = DefusedET.fromstring(text, forbid_dtd=True)
    except (DefusedET.ParseError, DefusedXmlException) as exc:
        raise ValueError("CAS_RESPONSE_INVALID") from exc
    success = root.find("cas:authenticationSuccess", CAS_NS)
    if success is None:
        raise ValueError("CAS_AUTH_FAILED")
    user_node = success.find("cas:user", CAS_NS)
    username = (user_node.text or "").strip() if user_node is not None else ""
    if not username or any(char.isspace() for char in username):
        raise ValueError("CAS_AUTH_FAILED")
    return username


class CasServiceValidator:
    """向 CAS /p3/serviceValidate 校验一次性票据。"""

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def validate(self, *, server_url: str, service_url: str, ticket: str) -> str:
        base = validate_cas_server_url(server_url)
        if not _safe_ticket(ticket) or not service_url.strip():
            raise ValueError("CAS_TICKET_INVALID")
        url = f"{base}/p3/serviceValidate?{urlencode({'service': service_url, 'ticket': ticket})}"
        client = self._client or httpx.AsyncClient(timeout=5.0, verify=True, follow_redirects=False)
        owns_client = self._client is None
        try:
            response = await client.get(url)
        except httpx.HTTPError as exc:
            raise ValueError("CAS_VALIDATE_FAILED") from exc
        finally:
            if owns_client:
                await client.aclose()
        if response.status_code != 200:
            raise ValueError("CAS_VALIDATE_FAILED")
        return parse_cas_username(response.text)


def _safe_ticket(ticket: str) -> bool:
    value = (ticket or "").strip()
    if not value.startswith("ST-") or len(value) > 255:
        return False
    return all(char.isalnum() or char in "-_" for char in value)

"""#t76 LDAPS external authentication adapter。

只负责外部目录 bind/search 契约，不负责本地 User provisioning；用户名/password 只存在
本次调用内存，异常不携带 LDAP 下游响应或用户密码。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ExternalIdentity:
    username: str
    email: str
    display_name: str


class LdapAuthenticator:
    """通过 LDAPS 服务账号查找用户，再使用用户密码执行二次 bind。"""

    def __init__(
        self,
        *,
        url: str,
        bind_dn: str,
        bind_password: str,
        base_dn: str,
        user_filter: str = "(uid={username})",
        timeout_seconds: float = 5.0,
        connection_factory: Callable[[str], Any] | None = None,
    ) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "ldaps" or not parsed.netloc or parsed.query or parsed.fragment:
            raise ValueError("LDAP_URL must use ldaps:// without query or fragment")
        if not bind_dn.strip() or not bind_password or not base_dn.strip():
            raise ValueError("LDAP bind credentials and base DN are required")
        if "{username}" not in user_filter:
            raise ValueError("LDAP_USER_FILTER must contain {username}")
        self._url = url
        self._bind_dn = bind_dn
        self._bind_password = bind_password
        self._base_dn = base_dn
        self._user_filter = user_filter
        self._timeout_seconds = timeout_seconds
        self._connection_factory = connection_factory or _default_connection_factory

    def authenticate(self, username: str, password: str) -> ExternalIdentity | None:
        if not username.strip() or not password:
            return None
        import ldap.filter  # type: ignore[import-untyped]

        escaped_username = ldap.filter.escape_filter_chars(username)
        filter_string = self._user_filter.format(username=escaped_username)
        search_connection = self._open_connection()
        try:
            try:
                search_connection.simple_bind_s(self._bind_dn, self._bind_password)
                rows = search_connection.search_ext_s(
                    self._base_dn,
                    _scope_subtree(),
                    filter_string,
                    ["mail", "displayName", "cn"],
                )
            except Exception as exc:  # noqa: BLE001 - LDAP must not leak downstream details
                raise ValueError("LDAP_SEARCH_FAILED") from exc
        finally:
            _safe_unbind(search_connection)
        if len(rows) != 1:
            raise ValueError("LDAP_USER_NOT_UNIQUE")

        user_dn, attributes = rows[0]
        user_connection = self._open_connection()
        try:
            try:
                user_connection.simple_bind_s(str(user_dn), password)
            except Exception as exc:  # noqa: BLE001 - do not expose LDAP auth details
                raise ValueError("LDAP_AUTH_FAILED") from exc
        finally:
            _safe_unbind(user_connection)

        return ExternalIdentity(
            username=username,
            email=_attribute_text(attributes, "mail"),
            display_name=_attribute_text(attributes, "displayName")
            or _attribute_text(attributes, "cn")
            or username,
        )

    async def authenticate_async(self, username: str, password: str) -> ExternalIdentity | None:
        """在线程池执行 python-ldap 阻塞调用，避免阻塞 FastAPI event loop。"""

        return await asyncio.to_thread(self.authenticate, username, password)

    def _open_connection(self) -> Any:
        connection = self._connection_factory(self._url)
        try:
            import ldap  # type: ignore[import-untyped]

            connection.set_option(ldap.OPT_NETWORK_TIMEOUT, self._timeout_seconds)
            connection.set_option(ldap.OPT_TIMEOUT, self._timeout_seconds)
        except Exception:
            _safe_unbind(connection)
            raise ValueError("LDAP_CONNECTION_CONFIG_FAILED") from None
        return connection


def _default_connection_factory(url: str) -> Any:
    import ldap  # type: ignore[import-untyped]

    return ldap.initialize(url)


def _scope_subtree() -> int:
    import ldap  # type: ignore[import-untyped]

    return ldap.SCOPE_SUBTREE


def _safe_unbind(connection: Any) -> None:
    try:
        connection.unbind_s()
    except Exception:
        return None


def _attribute_text(attributes: Mapping[str, object], name: str) -> str:
    values = attributes.get(name)
    if not isinstance(values, (list, tuple)) or not values:
        return ""
    value = values[0]
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)

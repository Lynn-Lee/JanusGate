"""#t76 LDAP/LDAPS authentication adapter contract tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.services.ldap_auth import ExternalIdentity, LdapAuthenticator


class FakeLdapConnection:
    def __init__(self, *, search_rows=None, bind_error: Exception | None = None) -> None:
        self.search_rows = search_rows or []
        self.bind_error = bind_error
        self.calls: list[tuple[str, tuple]] = []
        self.unbound = False

    def set_option(self, option, value) -> None:  # noqa: ANN001
        self.calls.append(("set_option", (option, value)))

    def simple_bind_s(self, bind_dn: str, password: str) -> None:
        self.calls.append(("bind", (bind_dn, password)))
        if self.bind_error:
            raise self.bind_error

    def search_ext_s(self, base_dn: str, scope, filter_string: str, attrs: list[str]):  # noqa: ANN001
        self.calls.append(("search", (base_dn, scope, filter_string, tuple(attrs))))
        return self.search_rows

    def unbind_s(self) -> None:
        self.unbound = True


def test_ldap_authenticator_searches_with_escaped_username_and_binds_user() -> None:
    connections: list[FakeLdapConnection] = []

    def factory(_url: str) -> FakeLdapConnection:
        connection = FakeLdapConnection(
            search_rows=[
                (
                    "uid=alice,ou=people,dc=example,dc=test",
                    {"mail": [b"alice@example.test"], "displayName": [b"Alice"]},
                )
            ]
        )
        connections.append(connection)
        return connection

    authenticator = LdapAuthenticator(
        url="ldaps://ldap.example.test:636",
        bind_dn="cn=service,dc=example,dc=test",
        bind_password="service-password",
        base_dn="ou=people,dc=example,dc=test",
        connection_factory=factory,
    )
    identity = authenticator.authenticate("alice*)(", "user-password")

    assert identity == ExternalIdentity(
        username="alice*)(",
        email="alice@example.test",
        display_name="Alice",
    )
    assert len(connections) == 2
    search_call = next(call for call in connections[0].calls if call[0] == "search")
    assert "alice\\2a\\29\\28" in search_call[1][2]
    assert next(call for call in connections[0].calls if call[0] == "bind")[1][0] == (
        "cn=service,dc=example,dc=test"
    )
    assert next(call for call in connections[1].calls if call[0] == "bind")[1] == (
        "uid=alice,ou=people,dc=example,dc=test",
        "user-password",
    )


def test_ldap_authenticator_fails_closed_for_zero_or_multiple_users() -> None:
    for rows in ([], [("uid=a", {}) , ("uid=b", {})]):
        authenticator = LdapAuthenticator(
            url="ldaps://ldap.example.test",
            bind_dn="cn=service",
            bind_password="service-password",
            base_dn="ou=people",
            connection_factory=lambda _url, rows=rows: FakeLdapConnection(search_rows=rows),
        )
        with pytest.raises(ValueError, match="LDAP_USER_NOT_UNIQUE"):
            authenticator.authenticate("alice", "password")


def test_ldap_settings_require_ldaps_and_service_credentials() -> None:
    with pytest.raises(ValidationError, match="LDAP_URL"):
        Settings(
            SECRET_KEY="test-secret-key-test-secret-key-32",
            LDAP_ENABLED=True,
            LDAP_URL="ldap://ldap.example.test",
            LDAP_BIND_DN="cn=service",
            LDAP_BIND_PASSWORD="password",
            LDAP_BASE_DN="dc=example",
            _env_file=None,
        )

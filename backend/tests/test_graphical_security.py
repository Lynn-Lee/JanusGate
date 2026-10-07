"""#t70 RDP NLA/TLS 参数加固。"""

import pytest

from app.graphical.security import (
    GRAPHICAL_CONNECT_DENIED_COPY,
    GraphicalSecurityError,
    apply_graphical_connect_parameters,
    is_graphical_connect_denied,
)


def test_rdp_forces_nla_and_tls_validation() -> None:
    params = apply_graphical_connect_parameters(
        "rdp",
        {"hostname": "10.0.0.8", "port": "3389", "username": "u", "password": "p"},
    )
    assert params["security"] == "nla"
    assert params["ignore-cert"] == "false"
    assert params["disable-auth"] == "false"
    assert params["password"] == "p"


def test_rdp_rejects_cleartext_security() -> None:
    with pytest.raises(GraphicalSecurityError, match="GRAPHICAL_RDP_INSECURE_SECURITY"):
        apply_graphical_connect_parameters("rdp", {"security": "rdp", "hostname": "h"})


def test_rdp_rejects_ignore_cert() -> None:
    with pytest.raises(GraphicalSecurityError, match="GRAPHICAL_RDP_INSECURE_TLS"):
        apply_graphical_connect_parameters("rdp", {"ignore-cert": "true", "hostname": "h"})


def test_vnc_passes_through_without_rdp_flags() -> None:
    params = apply_graphical_connect_parameters(
        "vnc", {"hostname": "10.0.0.9", "port": "5900", "password": "v"}
    )
    assert "security" not in params
    assert params["password"] == "v"


def test_connect_denied_copy_and_codes() -> None:
    assert GRAPHICAL_CONNECT_DENIED_COPY == "无法连接"
    assert is_graphical_connect_denied("GRAPHICAL_GATEWAY_REJECTED")
    assert not is_graphical_connect_denied("GRAPHICAL_TICKET_INVALID")

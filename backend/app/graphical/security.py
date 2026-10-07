"""#t70 RDP/VNC gateway 连接参数加固：强制 NLA/TLS，禁止明文不安全。"""

from __future__ import annotations

from collections.abc import Mapping

# Guacamole RDP：security=nla 走 CredSSP/NLA；ignore-cert=false 校验 TLS。
# 明确拒绝 security=rdp（无加密）与 ignore-cert=true。
_RDP_FORCED: dict[str, str] = {
    "security": "nla",
    "ignore-cert": "false",
    "disable-auth": "false",
}

_RDP_FORBIDDEN_SECURITY = frozenset({"rdp", "any", ""})

GRAPHICAL_CONNECT_DENIED_COPY = "无法连接"


class GraphicalSecurityError(ValueError):
    """可安全返回控制面的图形安全校验错误，不含目标凭据。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def apply_graphical_connect_parameters(
    protocol: str, parameters: Mapping[str, str]
) -> dict[str, str]:
    """合并服务端解析参数与协议强制安全项；绝不信任浏览器侧安全开关。"""

    merged = {str(key): str(value) for key, value in parameters.items()}
    protocol_key = protocol.lower().strip()
    if protocol_key == "rdp":
        requested = merged.get("security", "nla").strip().lower()
        if requested in _RDP_FORBIDDEN_SECURITY:
            raise GraphicalSecurityError("GRAPHICAL_RDP_INSECURE_SECURITY")
        ignore_cert = merged.get("ignore-cert", "false").strip().lower()
        if ignore_cert in {"true", "1", "yes"}:
            raise GraphicalSecurityError("GRAPHICAL_RDP_INSECURE_TLS")
        merged.update(_RDP_FORCED)
    return merged


def is_graphical_connect_denied(code: str) -> bool:
    """网关/凭据/目标失败应对用户展示「无法连接」。"""

    return code in {
        "GRAPHICAL_GATEWAY_REJECTED",
        "GRAPHICAL_GATEWAY_TIMEOUT",
        "GRAPHICAL_GATEWAY_UNAVAILABLE",
        "GRAPHICAL_GATEWAY_FAILED",
        "GRAPHICAL_GATEWAY_NOT_READY",
        "GRAPHICAL_GATEWAY_PROTOCOL_ERROR",
        "GRAPHICAL_GATEWAY_DISABLED",
        "GRAPHICAL_RDP_INSECURE_SECURITY",
        "GRAPHICAL_RDP_INSECURE_TLS",
        "GRAPHICAL_CLIENT_DISCONNECTED",
        "CONNECTOR_TARGET_UNRESOLVED",
    }

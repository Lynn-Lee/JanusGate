"""SSH 用户名里携带的目标：``[tenant/]user[@account]@asset``。

``ssh`` 按最后一个 ``@`` 切分用户名和网关主机，所以网关收到的就是上面这个整串。
资产段可以是资产 ID、名称或地址。各段都不能包含 ``@``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

SYNTAX = "[tenant/]user[@account]@asset"
_TENANT = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")


class TargetSyntaxError(ValueError):
    pass


@dataclass(frozen=True)
class LoginTarget:
    tenant_id: str | None
    username: str
    account: str | None
    asset: str


def _field(value: str, name: str, limit: int) -> str:
    if not value or value != value.strip() or len(value) > limit:
        raise TargetSyntaxError(f"invalid {name}; expected {SYNTAX}")
    return value


def parse_login(value: str) -> LoginTarget:
    if not value.isprintable():
        raise TargetSyntaxError(f"invalid characters; expected {SYNTAX}")
    parts = value.split("@")
    if len(parts) not in (2, 3):
        raise TargetSyntaxError(f"missing or extra '@'; expected {SYNTAX}")
    user, tenant = parts[0], None
    if "/" in user:
        tenant, _, user = user.partition("/")
        if not _TENANT.match(tenant):
            raise TargetSyntaxError(f"invalid tenant; expected {SYNTAX}")
    # 与 LoginRequest.username、Account.username、Asset.name/address 的列宽一致。
    username = _field(user, "username", 30)
    if "/" in username or any(char.isspace() for char in username):
        raise TargetSyntaxError(f"invalid username; expected {SYNTAX}")
    account = _field(parts[1], "account", 100) if len(parts) == 3 else None
    return LoginTarget(tenant, username, account, _field(parts[-1], "asset", 200))

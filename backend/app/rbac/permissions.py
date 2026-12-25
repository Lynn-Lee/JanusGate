"""E-4b 集中权限判定与 legacy ``admin`` 兼容展开。

授权判定只认显式权限名；``admin`` 仅作遗留角色/前端菜单的兼容标记，任何守卫
都不再把它当通配符。兼容展开只允许出现在三类边界：RBAC resolver、认证快照
（旧 JWT）与测试夹具认证边界，统一调用 :func:`expand_legacy_admin_permissions`。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from fastapi import HTTPException

LEGACY_ADMIN_PERMISSION: Final = "admin"

# 显式全租户作用域权限：scoped_select 据此跳过 organization/team/project 维度过滤。
SCOPE_TENANT_WIDE_PERMISSION: Final = "scope:tenant-wide"

# system_admin 的显式完整权限集合，覆盖全部受保护路由守卫与作用域判定。
# 不含 ``admin`` 标记本身；标记由内置角色定义/兼容展开单独保留。
SYSTEM_ADMIN_PERMISSIONS: Final[frozenset[str]] = frozenset(
    {
        "acl:read",
        "acl:write",
        "accounts:read",
        "accounts:write",
        "accounts:rotate",
        "assets:read",
        "assets:write",
        "assets:test",
        "audit:read",
        "audit:write",
        "auth-providers:manage",
        "automation:read",
        "automation:write",
        "connectors:read",
        "connectors:write",
        "endpoints:read",
        "endpoints:write",
        "governance:manage",
        "notifications:read",
        "notifications:write",
        "rbac:read",
        "rbac:manage",
        "security-keys:manage",
        "session-recordings:read",
        "session-recordings:write",
        "sessions:connect",
        "sftp:read",
        "sftp:write",
        "sessions:share",
        "sessions:manage",
        "sessions:revoke",
        "ssh-certificate-authorities:read",
        "ssh-certificate-authorities:create",
        "ssh-certificate-authorities:disable",
        "ssh-certificates:read",
        "ssh-certificates:issue",
        "ssh-certificates:revoke",
        "tenancy:read",
        "tenancy:write",
        "users:manage",
        "vault:break-glass",
        "webhooks:read",
        "webhooks:write",
        "workflow:approve",
        "workflow:audit",
        "workflow:admin",
        SCOPE_TENANT_WIDE_PERMISSION,
    }
)


def has_permission(permissions: Iterable[str], permission: str) -> bool:
    """精确成员判定，不做任何通配展开。"""
    return permission in set(permissions)


def has_any_permission(permissions: Iterable[str], *required: str) -> bool:
    granted = set(permissions)
    return any(permission in granted for permission in required)


def require_permission_or_403(user: dict[str, Any], permission: str) -> None:
    if not has_permission(user.get("permissions", []), permission):
        raise HTTPException(status_code=403, detail=f"缺少权限: {permission}")


def require_any_permission_or_403(user: dict[str, Any], *permissions: str) -> None:
    if not has_any_permission(user.get("permissions", []), *permissions):
        raise HTTPException(status_code=403, detail=f"缺少权限: {permissions[0]}")


def expand_legacy_admin_permissions(permissions: Iterable[str]) -> tuple[str, ...]:
    """兼容边界专用：含 ``admin`` 的存量角色/快照展开为显式完整集合并保留标记。

    不含 ``admin`` 时原样返回（排序去重），不授予任何额外权限。
    """
    granted = set(permissions)
    if LEGACY_ADMIN_PERMISSION in granted:
        granted.update(SYSTEM_ADMIN_PERMISSIONS)
    return tuple(sorted(granted))

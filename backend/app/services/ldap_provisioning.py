"""#t76-A LDAP 首登自动开户（JIT provisioning）。

仅在 ``LDAP_AUTO_PROVISION=true`` 且 LDAPS 二次 bind 已成功后调用：

- 用户名先 ``NFKC`` 归一、去首尾空格、转小写，再按白名单 ``^[a-z0-9._@-]{1,30}$``
  校验（30＝``users.username`` 列宽＝登录 schema 上限）；不符一律拒绝（``username_invalid``）。
  目录（AD / OpenLDAP RFC 4518）对全角、兼容字符、大小写不敏感，归一后查找与建号都用
  同一值，``ａｌｉｃｅ`` 与 ``alice`` 视为同一人，不会绕过停用或冒充本地用户另建账号；
  只放行 ASCII 也避开了 Python ``lower()`` 与数据库 ``lower()``（C collation）对非 ASCII 的差异。
- 同名用户（按归一后的用户名比对）已存在：
  仅当它是本租户、``auth_type`` 归一后为 ``ldap`` 且 active 时复用。归一去掉首尾空格、制表符、回车和换行再小写。非 LDAP 来源、其它租户或已停用
  一律拒绝（不复活、不接管、不修改既有用户）。
- LDAP 返回的 email 已被本租户其他用户占用 → 拒绝；无 ``mail`` 时 email 留空，不自造。
- 新用户：``LDAP_TENANT_ID`` 下 active、``auth_type=ldap``、无本地 ``password_hash``；
  本函数不绑角色、不入用户组、不建 AssetPermission（零权限 fail-closed）。

拒绝时返回 ``None``，调用方统一按登录失败处理，不向客户端暴露冲突类型。审计只记来源、
用户名、租户与拒绝原因码；不记密码、DN、email 或其它 LDAP 下游属性原文。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.models.user import User
from app.services.auth_type_norm import normalize_auth_type
from app.services.ldap_auth import ExternalIdentity

LDAP_AUTH_TYPE = "ldap"
PROVISIONED_EVENT = "user.provisioned"
PROVISION_DENIED_EVENT = "user.provision_denied"
LOGIN_DENIED_EVENT = "ldap.login_denied"
LdapLoginDeniedReason = Literal["ambiguous_match", "no_local_ldap_user"]

# 与 users 表列宽一致（username 30 / display_name 50 / email 100）。
_USERNAME_MAX = 30
_DISPLAY_NAME_MAX = 50
_EMAIL_MAX = 100
_USERNAME_PATTERN = re.compile(rf"[a-z0-9._@-]{{1,{_USERNAME_MAX}}}")


def normalize_ldap_username(raw: str) -> str | None:
    """NFKC → strip → lower，再按 ASCII 白名单校验；不合法返回 ``None``。"""

    username = unicodedata.normalize("NFKC", raw).strip().lower()
    return username if _USERNAME_PATTERN.fullmatch(username) else None


async def resolve_or_provision_ldap_user(
    db: AsyncSession, identity: ExternalIdentity, *, tenant_id: str
) -> User | None:
    """返回可登录的 LDAP 来源用户；冲突或无法建号时记拒绝审计并返回 ``None``。"""

    username = normalize_ldap_username(identity.username)
    if username is None:
        await _audit_denied(
            unicodedata.normalize("NFKC", identity.username).strip(), tenant_id, "username_invalid"
        )
        return None

    rows = (
        (await db.execute(select(User).where(func.lower(User.username) == username)))
        .scalars()
        .all()
    )
    if rows:
        existing = rows[0]
        if (
            len(rows) > 1
            or normalize_auth_type(existing.auth_type) != LDAP_AUTH_TYPE
            or existing.tenant_id != tenant_id
        ):
            await _audit_denied(username, tenant_id, "username_conflict")
            return None
        if not existing.is_active:
            await _audit_denied(username, tenant_id, "user_disabled")
            return None
        return existing

    email = identity.email.strip()
    if len(email) > _EMAIL_MAX:
        email = ""  # 超出列宽不截断改写，按无 mail 处理
    if email:
        taken = await db.execute(
            select(User.id)
            .where(User.tenant_id == tenant_id)
            .where(func.lower(User.email) == email.lower())
            .limit(1)
        )
        if taken.first() is not None:
            await _audit_denied(username, tenant_id, "email_conflict")
            return None

    user = User(
        username=username,
        display_name=(identity.display_name.strip() or username)[:_DISPLAY_NAME_MAX],
        email=email,
        tenant_id=tenant_id,
        password_hash="",  # nosec B106 - 空 hash＝无本地口令（纯 IdP 用户），非硬编码口令
        is_active=True,
        is_superuser=False,
        auth_type=LDAP_AUTH_TYPE,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        # 并发首登抢先建了同名用户：本次拒绝，下次登录走复用分支。
        await db.rollback()
        await _audit_denied(username, tenant_id, "username_conflict")
        return None
    await db.refresh(user)
    await _record(
        AuditEventCreate(
            event_type=PROVISIONED_EVENT,
            category=AuditCategory.auth,
            action="user.provision",
            resource_type="user",
            resource_id=str(user.id),
            severity=AuditSeverity.medium,
            message="LDAP 首登自动开户",
            metadata={"source": LDAP_AUTH_TYPE, "username": username, "tenant_id": tenant_id},
        ),
        {"id": str(user.id), "username": username, "tenant_id": tenant_id},
    )
    return user


async def _audit_denied(username: str, tenant_id: str, reason: str) -> None:
    await _record(
        AuditEventCreate(
            event_type=PROVISION_DENIED_EVENT,
            category=AuditCategory.auth,
            action="user.provision",
            resource_type="user",
            resource_id=username[:120] or "unknown",
            severity=AuditSeverity.medium,
            message="LDAP 首登开户被拒绝",
            metadata={"source": LDAP_AUTH_TYPE, "reason": reason, "tenant_id": tenant_id},
        ),
        {"id": "anonymous", "username": username[:120], "tenant_id": tenant_id},
    )


async def audit_ldap_login_denied(
    username: str, tenant_id: str, reason: LdapLoginDeniedReason
) -> None:
    """开关关闭时 LDAP bind 成功但本地绑定被拒：只记归一用户名、租户与原因码。"""

    await _record(
        AuditEventCreate(
            event_type=LOGIN_DENIED_EVENT,
            category=AuditCategory.auth,
            action="ldap.login",
            resource_type="user",
            resource_id=username[:120] or "unknown",
            severity=AuditSeverity.medium,
            message="LDAP 登录未能绑定本地用户",
            metadata={"reason": reason, "username": username[:120], "tenant_id": tenant_id},
        ),
        {"id": "anonymous", "username": username[:120], "tenant_id": tenant_id},
    )


async def _record(payload: AuditEventCreate, actor: dict[str, Any]) -> None:
    from app.api.audits.service import audit_service

    await audit_service.create_event(payload, actor)

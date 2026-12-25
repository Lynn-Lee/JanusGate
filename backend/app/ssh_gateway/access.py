"""把 SSH 目标解析成一条已授权的逻辑会话。

授权完全走 Web 建会话的路径：常驻授权优先，其次有效的 JIT grant；签发一次性连接
令牌后 ``create_session(defer_terminal=True)``。JIT 次数在通道打开成功时扣。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.audits.schemas import AuditCategory, AuditEventCreate, AuditSeverity
from app.api.audits.service import audit_service
from app.api.sessions import routes
from app.api.sessions.access import organization
from app.api.sessions.service import SessionGatewayService
from app.api.workflows.service_store_sql import _HAS_REMAINING_USES
from app.models.account import Account
from app.models.asset import Asset
from app.models.session import SessionModel
from app.models.workflow import JitGrantModel
from app.rbac.permissions import has_permission
from app.services.session_public_error import session_public_error
from app.ssh_gateway.target import LoginTarget
from app.tenancy.scope import actor_scope_from_user, scoped_select

logger = logging.getLogger(__name__)
NOT_FOUND = "Asset or account not found, or you are not authorized to connect."


class AccessDeniedError(Exception):
    pass


@dataclass(frozen=True)
class _Candidate:
    asset: Asset
    account: Account
    account_id: str
    jit_grant_id: str


async def _matching_assets(db: AsyncSession, tenant: str, selector: str) -> list[Asset]:
    scoped = select(Asset).where(Asset.tenant_id == tenant, Asset.is_active.is_(True))
    if selector.isascii() and selector.isdigit() and len(selector) < 10:
        by_id = list(await db.scalars(scoped.where(Asset.id == int(selector))))
        if by_id:
            return by_id
    return list(
        await db.scalars(
            scoped.where(or_(Asset.name == selector, Asset.address == selector)).limit(50)
        )
    )


async def _jit_grant(
    db: AsyncSession, user: dict[str, Any], asset: Asset, account: Account
) -> JitGrantModel | None:
    grant: JitGrantModel | None = await db.scalar(
        select(JitGrantModel)
        .where(
            JitGrantModel.tenant_id == user["tenant_id"],
            JitGrantModel.subject_id == str(user["id"]),
            JitGrantModel.asset_id == str(asset.id),
            JitGrantModel.account_id.in_((str(account.id), account.username)),
            JitGrantModel.protocol == "ssh",
            JitGrantModel.action == "session.connect",
            JitGrantModel.status == "active",
            JitGrantModel.expires_at > datetime.now(UTC),
            _HAS_REMAINING_USES,
        )
        .order_by(JitGrantModel.expires_at)
        .limit(1)
    )
    return grant


async def _candidates(
    db: AsyncSession, user: dict[str, Any], login: LoginTarget, service: SessionGatewayService
) -> list[_Candidate]:
    assets = {a.id: a for a in await _matching_assets(db, user["tenant_id"], login.asset)}
    if not assets:
        return []
    query = scoped_select(Account, actor_scope_from_user(user)).where(
        Account.asset_id.in_(assets), Account.protocol == "ssh", Account.status == "active"
    )
    if login.account:
        selector = Account.username == login.account
        if login.account.isascii() and login.account.isdigit() and len(login.account) < 10:
            selector = or_(selector, Account.id == int(login.account))
        query = query.where(selector)
    found: list[_Candidate] = []
    for account in list(await db.scalars(query.order_by(Account.id).limit(50))):
        asset = assets[account.asset_id]
        try:
            await service.authorize_direct(
                tenant_id=user["tenant_id"],
                subject_id=str(user["id"]),
                subject_group_ids=tuple(user.get("group_ids", ())),
                asset_id=str(asset.id),
                account_id=str(account.id),
                protocol="ssh",
            )
            found.append(_Candidate(asset, account, str(account.id), ""))
        except PermissionError:
            if grant := await _jit_grant(db, user, asset, account):
                found.append(_Candidate(asset, account, grant.account_id, grant.id))
    return found


def _choose(found: list[_Candidate]) -> _Candidate:
    """歧义提示只列出调用者本来就有权连接的对象。"""

    if not found:
        raise AccessDeniedError(NOT_FOUND)
    assets = sorted({c.asset.id for c in found})
    if len(assets) > 1:
        raise AccessDeniedError(
            f"Asset is ambiguous; use one of these asset IDs: {', '.join(map(str, assets))}"
        )
    if len(found) > 1:
        names = ", ".join(sorted(c.account.username for c in found))
        raise AccessDeniedError(f"Several accounts are available ({names}); use user@account@asset.")
    return found[0]


async def open_access(
    user: dict[str, Any],
    login: LoginTarget,
    *,
    client_ip: str,
    factory: async_sessionmaker[AsyncSession],
    base: SessionGatewayService,
) -> SessionModel:
    """返回状态为 ``issued`` 的会话行；拒绝时抛 :class:`AccessDeniedError` 并留审计。"""

    try:
        if not has_permission(user.get("permissions", ()), "sessions:connect"):
            raise AccessDeniedError(NOT_FOUND)
        async with factory() as db:
            service = routes._build_session_gateway_service(
                db, policy_client=await routes._tenant_policy_client(db, user), base=base
            )
            chosen = _choose(await _candidates(db, user, login, service))
            identity: dict[str, Any] = {
                "subject_id": str(user["id"]),
                "subject_group_ids": tuple(user.get("group_ids", ())),
                "tenant_id": user["tenant_id"],
                "asset_id": str(chosen.asset.id),
                "account_id": chosen.account_id,
                "protocol": "ssh",
                "jit_grant_id": chosen.jit_grant_id,
            }
            issue = await service.issue_connection_token(**identity)
            await db.commit()
            record = await service.create_session(
                **identity,
                connection_token=issue.connection_token,
                client_ip=client_ip,
                client_ip_source="ssh_gateway",
                organization_id=organization(user),
                defer_terminal=True,
            )
            await db.commit()
            row = await db.get(SessionModel, record.id, populate_existing=True)
            assert row is not None  # nosec B101
            return row
    except (AccessDeniedError, PermissionError, ValueError) as exc:
        message = str(exc) if isinstance(exc, AccessDeniedError) else session_public_error(exc)
        await audit_service.create_event(
            AuditEventCreate(
                event_type="session.native_ssh.denied",
                category=AuditCategory.policy,
                action="session.connect",
                resource_type="asset",
                resource_id=login.asset[:120],
                severity=AuditSeverity.medium,
                metadata={"client_ip": client_ip, "account": login.account or ""},
            ),
            user,
        )
        raise AccessDeniedError(message) from exc

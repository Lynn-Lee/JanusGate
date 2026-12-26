"""资产 API 路由。"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from time import monotonic
from typing import Any, Literal
from typing import cast as cast_to

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import Select, String, and_, cast, delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_access_change, audit_reason
from app.api.audits.typed import record_operate_after_commit
from app.api.sessions.routes import _raise_connect_denied
from app.api.sessions.service import ConnectorDispatchRequest
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import require_permission
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.asset_favorite import AssetFavorite
from app.models.asset_tree import AssetPermissionModel, NodeModel
from app.models.governance import ResourceLabelBinding
from app.models.protocol import PlatformProtocolModel
from app.models.user import User
from app.models.zone import Zone
from app.policy.schemas import PolicyDecision, PolicyDecisionRequest, ResourceRef, SubjectRef
from app.protocols.catalog import validate_protocol_for_asset
from app.protocols.repository import ensure_builtin_protocols, sync_platform_protocols
from app.protocols.validation import (
    ProtocolValidationError,
    load_json_list,
    validate_asset_protocol_binding,
)
from app.schemas.asset import (
    AssetCreate,
    AssetFavoriteState,
    AssetPage,
    AssetResponse,
    AssetUpdate,
    ClipboardPolicy,
    ConnectableAccount,
    ConnectableAccounts,
    K8sPodListResponse,
    K8sPodResponse,
    PlatformCreate,
    PlatformResponse,
    PlatformUpdate,
    RdpTlsMode,
)
from app.services import asset_diagnose
from app.services.asset import AssetService
from app.services.asset_diagnose import STEP_ORDER, DiagnoseStep, StepName
from app.services.asset_diagnose import step as diagnose_step
from app.services.asset_favorite import delete_favorite, list_favorite_asset_ids, put_favorite
from app.services.http_public_error import logged_client_error
from app.tenancy.scope import ActorScope, actor_scope_from_user, scoped_select

router = APIRouter(prefix="/assets", tags=["资产管理"])
logger = logging.getLogger(__name__)


def subtree_ids(scope: ActorScope, node_id: str) -> Select[tuple[str]]:
    nodes = scoped_select(NodeModel, scope).with_only_columns(NodeModel.id)
    tree = nodes.where(NodeModel.id == node_id).cte("subtree", recursive=True)
    tree = tree.union(nodes.join(tree, NodeModel.parent_id == tree.c.id))
    return select(tree.c.id)


def _visible_assets(user: dict[str, Any], protocol: str = "") -> Select[tuple[Asset]]:
    scope = actor_scope_from_user(user)
    p = AssetPermissionModel
    grants = scoped_select(p, scope).where(
        p.action == "connect",
        or_(p.expires_at.is_(None), p.expires_at > datetime.now(UTC)),
        or_(
            and_(p.subject_type == "user", p.subject_id == scope.user_id),
            and_(p.subject_type == "user_group",
                 p.subject_id.in_([str(g) for g in user.get("group_ids", ())])),
        ),
    )
    if protocol:
        grants = grants.where(p.protocol.in_(("", "*", protocol)))
    direct = grants.with_only_columns(p.resource_id).where(p.resource_type == "asset")
    folders = grants.with_only_columns(p.resource_id).where(p.resource_type == "node")
    nodes = scoped_select(NodeModel, scope).with_only_columns(NodeModel.id)
    covered = nodes.where(NodeModel.parent_id.is_not(None), NodeModel.id.in_(folders)).cte(
        "covered", recursive=True
    )
    covered = covered.union(nodes.join(covered, NodeModel.parent_id == covered.c.id))
    query = scoped_select(Asset, scope).where(or_(
        cast(Asset.id, String).in_(direct), Asset.node_id.in_(select(covered.c.id))
    ))
    if protocol:
        matches = Platform.protocols.contains(json.dumps(protocol), autoescape=True)
        if protocol == "ssh":
            matches = or_(matches, Platform.protocols.in_(("", "[]")))
        protocols = select(Platform.id).where(Platform.is_active.is_(True), matches)
        query = query.where(Asset.platform_id.in_(protocols))
    return query


async def _asset_page(
    db: AsyncSession, user: dict[str, Any], query: Select[tuple[Asset]],
    favorite: bool, offset: int, limit: int,
) -> AssetPage:
    scope = actor_scope_from_user(user)
    starred = scoped_select(AssetFavorite, scope).where(
        AssetFavorite.user_id == scope.user_id, AssetFavorite.asset_id == Asset.id
    ).exists()
    if favorite:
        query = query.where(starred)
    total = await db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    rows = (await db.execute(query.add_columns(starred).offset(offset).limit(limit))).all()
    summaries: dict[int, ConnectableAccounts] = {}
    protocols = await _connect_protocols_by_asset(db, user, [row[0] for row in rows], summaries=summaries)
    items = []
    for asset, is_favorite in rows:
        item = _asset_response(asset, connect_protocols=protocols.get(asset.id, []), is_favorite=is_favorite)
        if summary := summaries.get(asset.id):
            item.access_mode = summary.access_mode
            item.default_account_id = summary.default_account_id
        items.append(item)
    return AssetPage(
        items=items,
        total=total or 0, limit=limit, offset=offset,
    )


@router.get("/")
async def list_assets(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    offset: int | None = Query(None, ge=0),
    favorite: bool = False,
    q: str = Query("", max_length=200),
    protocol: str = Query("", max_length=32),
    node_id: str | None = None,
    subtree: str | None = None,
    ungrouped: bool = False,
    label_id: int | None = None,
    ids: list[int] | None = Query(None, max_length=200),
    trusted_ssh_ca_id: int | None = None,
    active: bool | None = None,
    sort: Literal["id", "name", "address", "created_at"] = "id",
    order: Literal["asc", "desc"] = "asc",
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> AssetPage | list[AssetResponse]:
    """有效 connect 授权资产。传 offset 返回带 total 的分页对象，旧 skip 调用仍返回数组。"""
    query = _visible_assets(user, protocol.strip().lower())
    if term := q.strip():
        query = query.where(or_(Asset.name.icontains(term, autoescape=True),
                                Asset.address.icontains(term, autoescape=True),
                                Asset.description.icontains(term, autoescape=True)))
    if node_id is not None:
        query = query.where(Asset.node_id == node_id)
    if subtree is not None:
        query = query.where(Asset.node_id.in_(subtree_ids(actor_scope_from_user(user), subtree)))
    if ungrouped:
        query = query.where(Asset.node_id.is_(None))
    if label_id is not None:
        binding = ResourceLabelBinding
        labels = scoped_select(binding, actor_scope_from_user(user)).where(
            binding.resource_type == "asset", binding.label_id == label_id,
        )
        query = query.where(cast(Asset.id, String).in_(labels.with_only_columns(binding.resource_id)))
    if ids is not None:
        query = query.where(Asset.id.in_(ids))
    if active is not None:
        query = query.where(Asset.is_active == active)
    if trusted_ssh_ca_id is not None:
        query = query.where(Asset.trusted_ssh_ca_id == trusted_ssh_ca_id)
    column = getattr(Asset, sort)
    query = query.order_by(column.desc() if order == "desc" else column.asc(), Asset.id)
    page = await _asset_page(db, user, query, favorite, skip if offset is None else offset, limit)
    return page.items if offset is None else page


@router.get("/node-counts")
async def node_counts(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> dict[str, int]:
    counts = _visible_assets(user).with_only_columns(Asset.node_id, func.count()).group_by(Asset.node_id)
    return {node_id or "ungrouped": count for node_id, count in await db.execute(counts)}


async def _check_platform(db: AsyncSession, data: AssetCreate | Asset) -> None:
    try:
        await validate_asset_protocol_binding(
            db, asset_type=data.asset_type, platform_id=data.platform_id
        )
    except ProtocolValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail=logged_client_error(logger, "asset protocol rejected", exc),
        ) from exc


@router.post("/", response_model=AssetResponse)
async def create_asset(
    data: AssetCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> AssetResponse:
    await ensure_builtin_protocols(db)
    await _check_platform(db, data)
    scope = actor_scope_from_user(user)
    if data.zone_id is not None and not await db.scalar(
        scoped_select(Zone, scope).where(Zone.id == data.zone_id)
    ):
        raise HTTPException(400, "ZONE_NOT_FOUND")
    asset = await AssetService.create_asset(db, {**data.model_dump(), "tenant_id": scope.tenant_id})
    await record_operate_after_commit(
        actor=user,
        action="asset.create",
        resource_type="asset",
        resource_id=str(asset.id),
        message=f"创建资产 {asset.name}",
        metadata={
            "resource_name": asset.name,
            "name": asset.name,
            "asset_type": asset.asset_type,
        },
    )
    return _asset_response(asset)


@router.patch(
    "/{asset_id}",
    response_model=AssetResponse,
    dependencies=[Depends(
        audit_access_change({"rdp_tls_mode", "rdp_cert_fingerprint", "clipboard_policy"}),
        scope="function",
    )],
)
async def update_asset(
    asset_id: int,
    data: AssetUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> AssetResponse:
    """更新资产；zone_id 为空表示直连。不得在此创建网域。"""

    payload = data.model_dump(exclude_unset=True)
    if "rdp_tls_mode" in payload or "rdp_cert_fingerprint" in payload:
        current = await AssetService.get_asset(db, asset_id)
        # 跨租户与不存在须同样 404，前置校验不能泄露资产是否存在。
        if not current or current.tenant_id != actor_scope_from_user(user).tenant_id:
            raise HTTPException(404, "资产不存在")
        if (payload.get("rdp_tls_mode") or current.rdp_tls_mode) == "pinned" and not (
            payload.get("rdp_cert_fingerprint", current.rdp_cert_fingerprint)
        ):
            raise HTTPException(422, "RDP_CERT_FINGERPRINT_REQUIRED")
    if data.is_active is True:
        existing = await AssetService.get_asset(db, asset_id)
        if not existing or existing.tenant_id != actor_scope_from_user(user).tenant_id:
            raise HTTPException(404, "资产不存在")
        await _check_platform(db, existing)
    if "zone_id" in payload and payload["zone_id"] is not None:
        actor_scope = actor_scope_from_user(user)
        result = await db.execute(
            scoped_select(Zone, actor_scope).where(Zone.id == payload["zone_id"])
        )
        if result.scalar_one_or_none() is None:
            raise HTTPException(status_code=400, detail="网域不存在")
    asset = await AssetService.update_asset(
        db, asset_id, payload, tenant_id=actor_scope_from_user(user).tenant_id
    )
    if not asset:
        raise HTTPException(404, "资产不存在")
    await record_operate_after_commit(
        actor=user,
        action="asset.update",
        resource_type="asset",
        resource_id=str(asset.id),
        message="更新资产",
        metadata={
            "resource_name": asset.name,
            "changed_fields": sorted(payload.keys()),
        },
    )
    return _asset_response(asset)


@router.delete("/{asset_id}", dependencies=[Depends(audit_reason, scope="function")])
async def delete_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> dict[str, str]:
    await delete_owned_asset(db, user, asset_id)
    return {"status": "ok"}


async def delete_owned_asset(db: AsyncSession, user: dict[str, Any], asset_id: int) -> None:
    """单条与批量删除共用：同一租户校验、占用冲突与审计。"""

    existing = await AssetService.get_asset(db, asset_id)
    if (
        existing is None
        or (existing.tenant_id or "default") != actor_scope_from_user(user).tenant_id
    ):
        raise HTTPException(404, "资产不存在")
    resource_name = existing.name
    try:
        deleted = await AssetService.delete_asset(db, asset_id)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "ASSET_IN_USE") from exc
    if not deleted:
        raise HTTPException(404, "资产不存在")
    await record_operate_after_commit(
        actor=user,
        action="asset.delete",
        resource_type="asset",
        resource_id=str(asset_id),
        message=f"删除资产 {resource_name}",
        metadata={"resource_name": resource_name},
    )


@router.put("/{asset_id}/favorite", response_model=AssetFavoriteState)
async def favorite_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> AssetFavoriteState:
    """收藏已授权资产。重复调用不新增行，也不创建 AssetPermission。"""

    await _require_visible_asset(db, user, asset_id)
    await put_favorite(db, user, asset_id)
    return AssetFavoriteState(is_favorite=True)


@router.delete("/{asset_id}/favorite", response_model=AssetFavoriteState)
async def unfavorite_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> AssetFavoriteState:
    """取消收藏。尚未收藏时同样成功。无授权或跨租户返回 404。"""

    await _require_visible_asset(db, user, asset_id)
    await delete_favorite(db, user, asset_id)
    return AssetFavoriteState(is_favorite=False)


@router.post("/test-connection")
async def test_connection(
    asset_id: int | None = None,
    address: str | None = None,
    port: int = 22,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:test")),
) -> dict[str, Any]:
    """连通性测试。asset_id 只在调用者租户作用域内解析；跨租户/不存在/停用统一 404，不发起探测。"""

    if asset_id is not None:
        result = await db.execute(
            scoped_select(Asset, actor_scope_from_user(user)).where(Asset.id == asset_id)
        )
        asset = result.scalar_one_or_none()
        if not asset or not asset.is_active:
            raise HTTPException(404, "资产不存在")
        return await AssetService.test_connection(asset.address, asset.port)
    if not address or address not in settings.ASSET_TEST_CONNECTION_ALLOWLIST:
        raise HTTPException(400, "连接测试目标必须是已登记资产或显式 allowlist")
    return await AssetService.test_connection(address, port)


class AssetDiagnosis(BaseModel):
    asset_id: int
    status: Literal["ok", "warn", "fail"]
    checked_at: datetime
    total_duration_ms: float
    steps: list[DiagnoseStep]


@router.post("/{asset_id}/diagnose")
async def diagnose_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:test")),
) -> AssetDiagnosis:
    """分步诊断。租户校验先于任何探测；跨租户、不存在和停用统一 404。"""

    asset = await db.scalar(
        scoped_select(Asset, actor_scope_from_user(user)).where(Asset.id == asset_id)
    )
    if not asset or not asset.is_active:
        raise HTTPException(404, "资产不存在")
    started = monotonic()
    steps: dict[StepName, DiagnoseStep] = {}
    try:
        async with asyncio.timeout(asset_diagnose.OVERALL_TIMEOUT_SECONDS):
            steps["auth"] = await _diagnose_auth(db, user, asset)
            steps["permission"] = await _diagnose_permission(db, user, asset)
            address, port = asset.address, asset.port
            # 网络探测期间不占用数据库连接。
            await db.commit()
            if targets := await asset_diagnose.probe_dns(steps, address, port):
                await asset_diagnose.probe_tcp(steps, targets, port)
    except TimeoutError:
        for name in STEP_ORDER:
            steps.setdefault(name, diagnose_step(name, "fail", "诊断总超时", "稍后重试"))
    for name in STEP_ORDER:
        steps.setdefault(name, diagnose_step(name, "skipped", "前置步骤未通过"))
    states = {item.status for item in steps.values()}
    return AssetDiagnosis(
        asset_id=asset_id,
        status="fail" if "fail" in states else "warn" if "warn" in states else "ok",
        checked_at=datetime.now(UTC),
        total_duration_ms=round((monotonic() - started) * 1000, 1),
        steps=[steps[name] for name in STEP_ORDER],
    )


async def _diagnose_auth(db: AsyncSession, user: dict[str, Any], asset: Asset) -> DiagnoseStep:
    """只读账号校验记录，不解密凭据、不在请求内登录目标。"""

    started = monotonic()
    states = list(await db.scalars(
        scoped_select(Account, actor_scope_from_user(user))
        .where(Account.asset_id == asset.id, Account.status == "active")
        .with_only_columns(Account.verify_status)
    ))
    if not states:
        return diagnose_step("auth", "fail", "没有可用账号", "为资产添加账号和凭据", started=started)
    if "success" in states:
        return diagnose_step("auth", "ok", "已有账号通过凭据校验", started=started)
    if all(state == "failed" for state in states):
        return diagnose_step("auth", "fail", "账号凭据校验失败", "更新凭据后重新校验", started=started)
    return diagnose_step("auth", "warn", "账号尚未校验", "在账号页执行校验", started=started)


async def _diagnose_permission(
    db: AsyncSession, user: dict[str, Any], asset: Asset
) -> DiagnoseStep:
    started = monotonic()
    summaries: dict[int, ConnectableAccounts] = {}
    allowed = await _connect_protocols_by_asset(db, user, [asset], summaries=summaries)
    if not allowed.get(asset.id):
        return diagnose_step(
            "permission", "fail", "当前用户没有连接授权", "配置资产授权或发起访问申请", started=started
        )
    summary = summaries.get(asset.id)
    if summary and summary.items and all(i.access_mode == "jit_required" for i in summary.items):
        return diagnose_step("permission", "warn", "连接前需要审批", "发起访问申请", started=started)
    return diagnose_step("permission", "ok", "当前用户有连接授权", started=started)


async def _platform_admin(
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> dict[str, Any]:
    if not await db.scalar(
        select(User.is_superuser).where(
            User.id == int(user["id"]),
            User.tenant_id == actor_scope_from_user(user).tenant_id,
            User.is_active.is_(True),
        )
    ):
        raise HTTPException(403, "SUPER_ADMIN_REQUIRED")
    return user


@router.post("/platforms", response_model=PlatformResponse)
async def create_platform(
    data: PlatformCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_platform_admin),
) -> PlatformResponse:
    _validated_protocols(data.asset_type, data.protocols)
    await ensure_builtin_protocols(db)
    platform = Platform(**data.model_dump())
    db.add(platform)
    return await _save_platform(db, platform, user, "platform.create")


def _validated_protocols(asset_type: str, raw: str) -> list[str]:
    try:
        protocols = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "INVALID_PROTOCOLS") from exc
    if (
        not isinstance(protocols, list)
        or not protocols
        or not all(
            isinstance(p, str) and validate_protocol_for_asset(asset_type, p)
            for p in protocols
        )
        or len(set(protocols)) != len(protocols)
    ):
        raise HTTPException(400, "INVALID_PROTOCOLS")
    return protocols


async def _save_platform(
    db: AsyncSession, platform: Platform, user: dict[str, Any], action: str
) -> PlatformResponse:
    try:
        await sync_platform_protocols(db, platform)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "PLATFORM_EXISTS") from exc
    await db.refresh(platform)
    await record_operate_after_commit(
        actor=user,
        action=action,
        resource_type="platform",
        resource_id=str(platform.id),
        message=action,
        metadata={"resource_name": platform.name},
    )
    return _platform_response(platform)


@router.patch("/platforms/{platform_id}")
async def update_platform(
    platform_id: int,
    data: PlatformUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_platform_admin),
) -> PlatformResponse:
    await ensure_builtin_protocols(db)
    platform = await db.get(Platform, platform_id, with_for_update=True)
    if not platform:
        raise HTTPException(404, "PLATFORM_NOT_FOUND")
    protocols = _validated_protocols(
        platform.asset_type, platform.protocols if data.protocols is None else data.protocols
    )
    # Order determines the primary protocol. Whitespace-only JSON edits are harmless.
    disabling = platform.is_active and data.is_active is False
    if (disabling or protocols != load_json_list(platform.protocols)) and await db.scalar(
        select(Asset.id).where(Asset.platform_id == platform_id, Asset.is_active.is_(True)).limit(1)
    ) is not None:
        raise HTTPException(409, "PLATFORM_IN_USE")
    for key, value in data.model_dump(exclude_none=True).items():
        setattr(platform, key, value)
    return await _save_platform(db, platform, user, "platform.update")


@router.delete("/platforms/{platform_id}", dependencies=[Depends(audit_reason, scope="function")])
async def delete_platform(
    platform_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(_platform_admin),
) -> dict[str, str]:
    platform = await db.get(Platform, platform_id, with_for_update=True)
    if not platform:
        raise HTTPException(404, "PLATFORM_NOT_FOUND")
    # The catalog is global, so check references across all tenants without disclosing them.
    if (
        await db.scalar(select(Asset.id).where(Asset.platform_id == platform_id).limit(1))
        is not None
    ):
        raise HTTPException(400, "PLATFORM_IN_USE")
    await db.execute(
        delete(PlatformProtocolModel).where(PlatformProtocolModel.platform_id == platform_id)
    )
    await db.delete(platform)
    await db.commit()
    await record_operate_after_commit(
        actor=user,
        action="platform.delete",
        resource_type="platform",
        resource_id=str(platform_id),
        message="删除平台",
        metadata={"resource_name": platform.name},
    )
    return {"status": "ok"}


@router.get("/platforms", response_model=list[PlatformResponse])
async def list_platforms(
    db: AsyncSession = Depends(get_read_db),
    _user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> list[PlatformResponse]:
    result = await db.execute(select(Platform).order_by(Platform.id))
    platforms = result.scalars().all()
    return [_platform_response(p) for p in platforms]


def _platform_response(platform: Platform) -> PlatformResponse:
    return PlatformResponse(
        id=platform.id,
        name=platform.name,
        category=platform.category,
        asset_type=getattr(platform, "asset_type", platform.category),
        protocols=platform.protocols,
        is_active=platform.is_active,
    )


def _asset_response(
    asset: Asset,
    *,
    connect_protocols: list[str] | None = None,
    is_favorite: bool = False,
) -> AssetResponse:
    return AssetResponse(
        id=asset.id,
        name=asset.name,
        address=asset.address,
        platform_id=asset.platform_id,
        asset_type=getattr(asset, "asset_type", None) or "host",
        port=asset.port,
        username=asset.username,
        is_active=asset.is_active,
        description=asset.description,
        created_at=asset.created_at.isoformat() if asset.created_at else "",
        namespace=getattr(asset, "namespace", "") or "",
        has_server_ca=bool((getattr(asset, "server_ca", "") or "").strip()),
        connect_protocols=list(connect_protocols or []),
        zone_id=getattr(asset, "zone_id", None),
        is_favorite=is_favorite,
        clipboard_policy=cast_to(ClipboardPolicy, asset.clipboard_policy or "bidirectional"),
        rdp_tls_mode=cast_to(RdpTlsMode, asset.rdp_tls_mode or "strict"),
        rdp_cert_fingerprint=asset.rdp_cert_fingerprint or "",
    )


@router.get("/{asset_id}/k8s/pods", response_model=K8sPodListResponse)
async def list_k8s_pods(
    asset_id: int,
    account_id: str = Query(default=""),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> K8sPodListResponse:
    """列出资产单一 namespace 内可 exec 的 Pod。失败不打开建连弹层。"""

    asset = await db.scalar(_visible_assets(user).where(Asset.id == asset_id))
    if asset is None:
        raise HTTPException(404, "资产不存在")
    selected_account = account_id.strip() or asset.username or "default"
    protocol_map = await _connect_protocols_by_asset(db, user, [asset], account_id=selected_account)
    allowed = {item.lower() for item in protocol_map.get(asset.id, [])}
    if "k8s" not in allowed and "kubernetes" not in allowed:
        raise HTTPException(status_code=403, detail="无法连接")

    from app.connectors.session_runtime import build_production_session_resolver

    resolver = build_production_session_resolver()
    request = ConnectorDispatchRequest(
        session_id="k8s-pod-list",
        connector_id="default-connector",
        tenant_id=str(user.get("tenant_id") or "default"),
        subject_id=str(user["id"]),
        asset_id=str(asset.id),
        account_id=selected_account,
        protocol="k8s",
    )
    try:
        namespace, pods = await resolver.list_k8s_pods(request)
    except Exception as exc:
        _raise_connect_denied(exc)
    return K8sPodListResponse(
        namespace=namespace,
        items=[K8sPodResponse(name=pod.name, containers=list(pod.containers)) for pod in pods],
        total=len(pods),
    )


@router.get("/{asset_id}/connectable-accounts")
async def connectable_accounts(
    asset_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> ConnectableAccounts:
    asset = await _require_visible_asset(db, user, asset_id)
    summaries: dict[int, ConnectableAccounts] = {}
    await _connect_protocols_by_asset(db, user, [asset], summaries=summaries)
    return summaries.get(asset.id, ConnectableAccounts(items=[]))


@router.get("/{asset_id}", response_model=AssetResponse)
async def get_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> AssetResponse:
    asset = await _require_visible_asset(db, user, asset_id)
    protocol_map = await _connect_protocols_by_asset(db, user, [asset])
    favorite_ids = await list_favorite_asset_ids(db, user)
    return _asset_response(
        asset,
        connect_protocols=protocol_map.get(asset.id, []),
        is_favorite=asset.id in favorite_ids,
    )


async def _require_visible_asset(db: AsyncSession, user: dict[str, Any], asset_id: int) -> Asset:
    asset = await db.scalar(_visible_assets(user).where(Asset.id == asset_id))
    if asset is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    return asset


def _platform_protocols(platform: Platform | None) -> list[str]:
    raw = ["ssh"]
    if platform is not None and platform.protocols:
        try:
            parsed = json.loads(platform.protocols)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list) and parsed:
            raw = [str(item) for item in parsed if str(item).strip()]
    return raw


def _connect_request(
    user: dict[str, Any], asset: Asset, account: str, protocol: str
) -> PolicyDecisionRequest:
    scope = actor_scope_from_user(user)
    return PolicyDecisionRequest(
        subject=SubjectRef(id=scope.user_id, tenant_id=scope.tenant_id),
        action="session.connect",
        resource=ResourceRef(id=str(asset.id), type="asset", tenant_id=scope.tenant_id),
        context={
            "account_id": account,
            "protocol": protocol,
            "group_ids": [str(group_id) for group_id in user.get("group_ids", ())],
        },
        connector_trusted=True,
    )


async def _connect_protocols_by_asset(
    db: AsyncSession, user: dict[str, Any], assets: list[Asset], *, account_id: str | None = None,
    summaries: dict[int, ConnectableAccounts] | None = None,
) -> dict[int, list[str]]:
    if not assets:
        return {}
    try:
        result = await db.execute(select(Platform).where(Platform.id.in_({a.platform_id for a in assets})))
        platforms = {item.id: item for item in result.scalars().all()}
        from app.policy.repository import build_tenant_policy_service, permits_direct
        from app.workflows.repository import SQLAlchemyWorkflowRepository

        scope = actor_scope_from_user(user)
        policies = await SQLAlchemyWorkflowRepository(db).list_approval_policies(tenant_id=scope.tenant_id)
        policy = await build_tenant_policy_service(db, scope, approval_policies=policies,
            asset_node_ids={str(a.id): a.node_id for a in assets})
    except Exception:
        return {}

    accounts: dict[int, list[Account]] = {}
    if summaries is not None:
        for row in await db.scalars(scoped_select(Account, scope).where(
            Account.status == "active", Account.asset_id.in_([asset.id for asset in assets])
        ).order_by(Account.id)):
            accounts.setdefault(row.asset_id, []).append(row)
    mapped: dict[int, list[str]] = {}
    for asset in assets:
        allowed: list[str] = []
        platform = platforms.get(asset.platform_id)
        if platform and not platform.is_active:
            continue
        for protocol in _platform_protocols(platform):
            decision = policy.evaluate(
                _connect_request(user, asset, account_id or asset.username or "default", protocol)
            )
            if decision.decision == PolicyDecision.ALLOW:
                allowed.append(protocol)
        if summaries is not None and asset.is_active and platform:
            summary = ConnectableAccounts(items=[])
            for account in accounts.get(asset.id, []):
                if account.protocol not in _platform_protocols(platform):
                    continue
                selectors = [str(account.id)]
                if not account.username.isdigit():
                    selectors.append(account.username)
                for selector in selectors:
                    request = _connect_request(user, asset, selector, account.protocol)
                    decision = policy.evaluate(request)
                    if decision.decision != PolicyDecision.ALLOW and decision.reason_code != "LOGIN_ASSET_ACL_REVIEW_REQUIRED":
                        continue
                    permanent = decision.obligations.get("permanent") and permits_direct(policy, request, account)
                    summary.items.append(ConnectableAccount(
                        account_id=selector, username=account.username, protocol=account.protocol,
                        verify_status=account.verify_status, access_mode="permanent" if permanent else "jit_required",
                    ))
                    if account.protocol not in allowed:
                        allowed.append(account.protocol)
                    break
            if len(summary.items) == 1:
                summary.access_mode = summary.items[0].access_mode
                summary.default_account_id = summary.items[0].account_id
            summaries[asset.id] = summary
        mapped[asset.id] = allowed
    return mapped

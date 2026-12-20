"""资产 API 路由。"""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.typed import record_operate_after_commit
from app.api.sessions.routes import _raise_connect_denied
from app.api.sessions.service import ConnectorDispatchRequest
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import require_permission
from app.models.account import Account
from app.models.asset import Asset, Platform
from app.models.protocol import PlatformProtocolModel
from app.models.user import User
from app.models.zone import Zone
from app.policy.asset_permission import connectable_asset_ids
from app.policy.asset_tree_ops import list_assets as list_scoped_assets
from app.policy.asset_tree_ops import list_nodes, list_permissions, nodes_by_id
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
    AssetResponse,
    AssetUpdate,
    ConnectableAccount,
    ConnectableAccounts,
    K8sPodListResponse,
    K8sPodResponse,
    PlatformCreate,
    PlatformResponse,
    PlatformUpdate,
)
from app.services.asset import AssetService
from app.services.asset_favorite import delete_favorite, list_favorite_asset_ids, put_favorite
from app.services.http_public_error import logged_client_error
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/assets", tags=["资产管理"])
logger = logging.getLogger(__name__)


@router.get("/", response_model=list[AssetResponse])
async def list_assets(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    favorite: bool = Query(False),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> list[AssetResponse]:
    """使用面：只返回当前有效 connect 的资产。admin 不绕过。favorite=true 再按当前用户的收藏收窄。授权被收回的资产不会出现，即使收藏行还在。"""

    visible = await _visible_assets(db, user)
    favorite_ids = await list_favorite_asset_ids(db, user)
    if favorite:
        visible = [asset for asset in visible if asset.id in favorite_ids]
    sliced = visible[skip : skip + limit]
    protocol_map = await _connect_protocols_by_asset(db, user, sliced)
    return [
        _asset_response(
            asset,
            connect_protocols=protocol_map.get(asset.id, []),
            is_favorite=asset.id in favorite_ids,
        )
        for asset in sliced
    ]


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


@router.patch("/{asset_id}", response_model=AssetResponse)
async def update_asset(
    asset_id: int,
    data: AssetUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> AssetResponse:
    """更新资产；zone_id 为空表示直连。不得在此创建网域。"""

    payload = data.model_dump(exclude_unset=True)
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


@router.delete("/{asset_id}")
async def delete_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(require_permission("assets:write")),
) -> dict[str, str]:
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
    return {"status": "ok"}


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


@router.delete("/platforms/{platform_id}")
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
    )


@router.get("/{asset_id}/k8s/pods", response_model=K8sPodListResponse)
async def list_k8s_pods(
    asset_id: int,
    account_id: str = Query(default=""),
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> K8sPodListResponse:
    """列出资产单一 namespace 内可 exec 的 Pod。失败不打开建连弹层。"""

    visible = await _visible_assets(db, user)
    asset = next((item for item in visible if item.id == asset_id), None)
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
    from app.policy.repository import build_tenant_policy_service

    asset = await _require_visible_asset(db, user, asset_id)
    platform = await db.get(Platform, asset.platform_id)
    if not asset.is_active or not platform or not platform.is_active:
        return ConnectableAccounts(items=[])
    scope = actor_scope_from_user(user)
    policy = await build_tenant_policy_service(db, scope)
    accounts = await db.scalars(
        scoped_select(Account, scope)
        .where(
            Account.asset_id == asset.id,
            Account.status == "active",
            Account.protocol.in_(_platform_protocols(platform)),
        )
        .order_by(Account.id)
    )
    items = []
    for account in accounts:
        # Numeric selectors resolve to primary keys, never to numeric usernames.
        selectors = [str(account.id)]
        if not account.username.isdigit():
            selectors.append(account.username)
        for selector in selectors:
            decision = policy.evaluate(_connect_request(user, asset, selector, account.protocol))
            if decision.decision == PolicyDecision.ALLOW:
                items.append(
                    ConnectableAccount(
                        account_id=selector,
                        username=account.username,
                        protocol=account.protocol,
                        verify_status=account.verify_status,
                    )
                )
                break
    return ConnectableAccounts(items=items)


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
    visible = await _visible_assets(db, user)
    asset = next((item for item in visible if item.id == asset_id), None)
    if asset is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    return asset


async def _visible_assets(db: AsyncSession, user: dict[str, Any]) -> list[Asset]:
    actor_scope = actor_scope_from_user(user)
    assets = await list_scoped_assets(db, actor_scope)
    nodes = nodes_by_id(await list_nodes(db, actor_scope))
    permissions = await list_permissions(db, actor_scope)
    allowed = connectable_asset_ids(
        subject_id=str(user["id"]),
        subject_group_ids=tuple(str(group_id) for group_id in user.get("group_ids", ())),
        tenant_id=actor_scope.tenant_id,
        assets=[(str(asset.id), asset.node_id) for asset in assets],
        permissions=permissions,
        nodes_by_id=nodes,
    )
    return [asset for asset in assets if str(asset.id) in allowed]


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
    db: AsyncSession, user: dict[str, Any], assets: list[Asset], *, account_id: str | None = None
) -> dict[int, list[str]]:
    if not assets:
        return {}
    try:
        result = await db.execute(select(Platform).order_by(Platform.id))
        platforms = {item.id: item for item in result.scalars().all()}
        from app.policy.repository import build_tenant_policy_service

        policy = await build_tenant_policy_service(db, actor_scope_from_user(user))
    except Exception:
        return {}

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
        mapped[asset.id] = allowed
    return mapped

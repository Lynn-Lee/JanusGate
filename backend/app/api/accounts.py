"""Phase 4 account custody API routes (+ #t73 template / verify)."""
import asyncio
from datetime import UTC, datetime
from typing import Any

import asyncssh
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.account_schemas import (
    TOKEN_TTL_DEFAULT,
    AccountBackupJobResponse,
    AccountBackupListResponse,
    AccountBackupResponse,
    AccountBackupRestoreResponse,
    AccountCreate,
    AccountCredentialInput,
    AccountGatewayVerifyJobResponse,
    AccountListResponse,
    AccountPushJobResponse,
    AccountResponse,
    AccountUpdate,
    AccountVerifyJobResponse,
    CredentialRotationCreate,
    CredentialRotationListResponse,
    CredentialRotationResponse,
    VaultCapabilities,
)
from app.api.audits.reason import audit_access_change, audit_body_reason, audit_reason
from app.api.audits.typed import record_operate_after_commit
from app.core.config import settings
from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, current_user, get_redis
from app.models.account import Account, AccountBackup, AccountTemplate, CredentialRotation
from app.models.asset import Asset
from app.models.tenancy import Organization, Project, Team
from app.models.zone import ZoneGateway
from app.rbac.permissions import require_permission_or_403
from app.services.account_backup import restore_account_backup
from app.services.account_gateway_verify import GATEWAY_STATUS_VERIFYING
from app.services.account_verify import VERIFY_STATUS_VERIFYING
from app.services.automation_worker import (
    AutomationJobQueue,
    AutomationQueueUnavailableError,
    RedisStreamClient,
)
from app.services.windows_account import (
    WINDOWS_PROTOCOLS,
    WindowsAccountError,
    split_windows_account,
)
from app.tenancy.scope import actor_scope_from_user, scoped_select
from app.vault.provider import (
    AsyncEnvelopeEncryptedSecretProvider,
    SqlAlchemySecretRecordStore,
    VaultHttpSecretUnwrapper,
    configured_kms,
)

router = APIRouter(prefix="/accounts", tags=["账号托管"])


async def _commit_status_then_enqueue(
    db: AsyncSession,
    account: Account,
    *,
    status_attr: str,
    verifying_value: str,
    enqueue: Any,
) -> str:
    """先提交 verifying。入队失败时把状态改回提交前的值，再把 503 抛回去。"""

    previous = getattr(account, status_attr)
    setattr(account, status_attr, verifying_value)
    await db.commit()
    try:
        message_id = await enqueue()
    except AutomationQueueUnavailableError:
        setattr(account, status_attr, previous)
        await db.commit()
        raise
    return str(message_id)


def get_automation_job_queue(
    redis: RedisStreamClient = Depends(get_redis),
) -> AutomationJobQueue:
    return AutomationJobQueue(redis=redis)


@router.get("/", response_model=AccountListResponse)
async def list_accounts(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> AccountListResponse:
    _require_account_permission(user, "accounts:read")
    result = await db.execute(scoped_select(Account, actor_scope_from_user(user)))
    accounts = result.scalars().all()
    items = [_account_response(account) for account in accounts]
    return AccountListResponse(items=items, total=len(items))


@router.get("/vault-capabilities")
async def vault_capabilities(user: dict[str, Any] = Depends(current_user)) -> VaultCapabilities:
    _require_account_permission(user, "accounts:read")
    return VaultCapabilities(
        vault_provider=settings.VAULT_PROVIDER,
        supports_inline_secret=settings.VAULT_PROVIDER == "local"
        or bool(settings.VAULT_HTTP_ADDR and settings.VAULT_TOKEN),
    )


async def _credential_reference(
    db: AsyncSession, data: AccountCredentialInput, tenant_id: str, protocol: str
) -> str:
    if data.secret_id is not None:
        return data.secret_id
    if data.password is not None:
        plaintext = data.password.get_secret_value()
    elif data.private_key is not None and protocol.lower() == "ssh":
        plaintext = data.private_key.get_secret_value()
        try:
            key = await asyncio.to_thread(
                asyncssh.import_private_key, plaintext,
                passphrase=data.passphrase.get_secret_value() if data.passphrase else None,
            )
            # 连接器和作业都读取单个密钥字符串，口令仅在导入时使用。
            if data.passphrase:
                plaintext = key.export_private_key("openssh").decode()
        except (ValueError, asyncssh.KeyImportError, asyncssh.KeyEncryptionError):
            raise HTTPException(status_code=422, detail="INVALID_SSH_KEY_OR_PASSPHRASE") from None
    else:
        raise HTTPException(status_code=422, detail="SSH_PRIVATE_KEY_REQUIRES_SSH")

    # 旧引用可能由其他账号共享，替换凭据时始终新建引用。
    try:
        if settings.VAULT_PROVIDER == "http":
            vault = VaultHttpSecretUnwrapper(
                address=settings.VAULT_HTTP_ADDR, token=settings.VAULT_TOKEN,
                mount=settings.VAULT_KV_MOUNT, path_prefix=settings.VAULT_KV_PATH_PREFIX,
                timeout_seconds=settings.VAULT_HTTP_TIMEOUT_SECONDS,
            )
            return await vault.create_secret(plaintext, tenant_id=tenant_id)
        provider = AsyncEnvelopeEncryptedSecretProvider(
            configured_kms(settings), SqlAlchemySecretRecordStore(db)
        )
        record = await provider.create_secret("account", plaintext, tenant_id=tenant_id)
        return record.id
    except Exception:
        raise HTTPException(status_code=503, detail="VAULT_SECRET_UNAVAILABLE") from None


@router.post("/", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
async def create_account(
    data: AccountCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountResponse:
    _require_account_permission(user, "accounts:write")
    tenant_id = str(user.get("tenant_id") or "default")

    asset = await db.get(Asset, data.asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="ASSET_NOT_FOUND")

    await _assert_tenant_scope(
        db=db,
        tenant_id=tenant_id,
        organization_id=data.organization_id,
        team_id=data.team_id,
        project_id=data.project_id,
    )
    if asset.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="ASSET_NOT_FOUND")
    template_id = await _validate_template_id(
        db=db, tenant_id=tenant_id, template_id=data.template_id
    )

    domain = _checked_domain(data.protocol, data.username, data.domain)
    account = Account(
        domain=domain,
        tenant_id=tenant_id,
        asset_id=data.asset_id,
        username=data.username,
        protocol=data.protocol,
        secret_id=await _credential_reference(db, data, tenant_id, data.protocol),
        organization_id=data.organization_id,
        team_id=data.team_id,
        project_id=data.project_id,
        status=data.status,
        rotation_policy=data.rotation_policy,
        use_token_request=bool(data.use_token_request),
        token_ttl_seconds=int(data.token_ttl_seconds),
        template_id=template_id,
        credential_type=data.credential_type,
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    await record_operate_after_commit(
        actor=user,
        action="account.create",
        resource_type="account",
        resource_id=str(account.id),
        message=f"创建账号 {account.username}",
        metadata={
            "resource_name": account.username,
            "protocol": account.protocol,
            "asset_id": account.asset_id,
        },
    )
    return _account_response(account)



@router.patch(
    "/{account_id}",
    response_model=AccountResponse,
    dependencies=[Depends(
        audit_access_change(set(AccountCredentialInput.model_fields) | {"status", "use_token_request"}),
        scope="function",
    )],
)
async def update_account(
    account_id: int,
    data: AccountUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountResponse:
    _require_account_permission(user, "accounts:write")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    if data.credential_type and data.credential_type != account.credential_type and not (
        data.password or data.private_key or (data.secret_id and data.secret_id != account.secret_id)
    ):
        raise HTTPException(422, "CREDENTIAL_REPLACEMENT_REQUIRED")
    payload = data.model_dump(exclude_unset=True)
    if "domain" in payload or "username" in payload:
        domain = _checked_domain(
            account.protocol,
            payload.get("username") or account.username,
            payload.get("domain", account.domain),
        )
        if "domain" in payload:
            payload["domain"] = domain
    if "organization_id" in payload or "team_id" in payload or "project_id" in payload:
        await _assert_tenant_scope(
            db=db,
            tenant_id=account.tenant_id,
            organization_id=payload.get("organization_id", account.organization_id),
            team_id=payload.get("team_id", account.team_id),
            project_id=payload.get("project_id", account.project_id),
        )
    if "template_id" in payload:
        payload["template_id"] = await _validate_template_id(
            db=db, tenant_id=account.tenant_id, template_id=payload.get("template_id")
        )
    if data.password is not None or data.private_key is not None:
        payload["secret_id"] = await _credential_reference(db, data, account.tenant_id, account.protocol)
    changed_fields: list[str] = []
    for field in (
        "secret_id",
        "credential_type",
        "status",
        "rotation_policy",
        "organization_id",
        "team_id",
        "project_id",
        "use_token_request",
        "token_ttl_seconds",
        "template_id",
        "username",
        "domain",
    ):
        if field in payload:
            setattr(account, field, payload[field])
            changed_fields.append(field)
    await db.commit()
    await db.refresh(account)
    await record_operate_after_commit(
        actor=user,
        action="account.update",
        resource_type="account",
        resource_id=str(account.id),
        message="更新账号",
        metadata={"resource_name": account.username, "changed_fields": changed_fields},
    )
    return _account_response(account)


@router.post(
    "/{account_id}/verify",
    response_model=AccountVerifyJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_account_verify(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountVerifyJobResponse:
    """手动触发 account.verify（仅 SSH）；载荷不含凭据。"""

    _require_account_permission(user, "accounts:write")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="仅支持 SSH 账号校验")

    job_id = await _commit_status_then_enqueue(
        db,
        account,
        status_attr="verify_status",
        verifying_value=VERIFY_STATUS_VERIFYING,
        enqueue=lambda: queue.enqueue(
            tenant_id=account.tenant_id,
            requested_by=str(user.get("id") or ""),
            job_type="account.verify",
            payload={"account_id": account.id},
        ),
    )
    account.last_verify_message_id = job_id
    await db.commit()
    await db.refresh(account)
    return AccountVerifyJobResponse(
        job_id=job_id,
        job_type="account.verify",
        status="queued",
        account_id=account.id,
        verify_status=account.verify_status,
    )


@router.post(
    "/{account_id}/push",
    response_model=AccountPushJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_account_push(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountPushJobResponse:
    """手动触发 account.push（仅 key-type SSH）；载荷不含凭据。"""

    _require_account_permission(user, "accounts:write")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="无法推送")
    if str(getattr(account, "credential_type", "") or "").lower() == "password":
        raise HTTPException(status_code=400, detail="无法推送")

    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user.get("id") or ""),
        job_type="account.push",
        payload={"account_id": account.id},
    )
    return AccountPushJobResponse(
        job_id=job_id,
        job_type="account.push",
        status="queued",
        account_id=account.id,
    )


@router.post(
    "/{account_id}/verify-gateway",
    response_model=AccountGatewayVerifyJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_account_gateway_verify(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountGatewayVerifyJobResponse:
    """手动触发 account.verify_gateway。载荷只含 account_id。"""

    _require_account_permission(user, "accounts:write")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="仅支持 SSH 网关账号校验")
    if not await _asset_is_zone_gateway(db, tenant_id=account.tenant_id, asset_id=account.asset_id):
        raise HTTPException(status_code=400, detail="该账号不是网关账号")

    job_id = await _commit_status_then_enqueue(
        db,
        account,
        status_attr="gateway_verify_status",
        verifying_value=GATEWAY_STATUS_VERIFYING,
        enqueue=lambda: queue.enqueue(
            tenant_id=account.tenant_id,
            requested_by=str(user.get("id") or ""),
            job_type="account.verify_gateway",
            payload={"account_id": account.id},
        ),
    )
    account.last_gateway_verify_message_id = job_id
    await db.commit()
    await db.refresh(account)
    return AccountGatewayVerifyJobResponse(
        job_id=job_id,
        job_type="account.verify_gateway",
        status="queued",
        account_id=account.id,
        gateway_verify_status=account.gateway_verify_status,
    )


@router.post(
    "/{account_id}/backups",
    response_model=AccountBackupJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_account_backup(
    account_id: int,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountBackupJobResponse:
    """手动触发 account.backup。响应不包含密文或明文。"""

    _require_account_permission(user, "accounts:write")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    if account.status != "active":
        raise HTTPException(status_code=400, detail="ACCOUNT_NOT_ACTIVE")
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user.get("id") or ""),
        job_type="account.backup",
        payload={"account_id": account.id},
    )
    return AccountBackupJobResponse(
        job_id=job_id,
        job_type="account.backup",
        status="queued",
        account_id=account.id,
    )


@router.get("/{account_id}/backups", response_model=AccountBackupListResponse)
async def list_account_backups(
    account_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> AccountBackupListResponse:
    """列出封存备份的元数据。不返回 nonce 或 ciphertext。"""

    _require_account_permission(user, "accounts:read")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    result = await db.execute(
        select(AccountBackup)
        .where(AccountBackup.tenant_id == account.tenant_id)
        .where(AccountBackup.account_id == account.id)
        .order_by(AccountBackup.id.desc())
    )
    items = [
        AccountBackupResponse(
            id=backup.id,
            account_id=backup.account_id,
            message_id=backup.message_id,
            secret_id=backup.secret_id,
            created_at=_as_utc(backup.created_at) or datetime.now(UTC),
        )
        for backup in result.scalars().all()
    ]
    return AccountBackupListResponse(items=items, total=len(items))


@router.post(
    "/{account_id}/backups/{backup_id}/restore",
    response_model=AccountBackupRestoreResponse,
    dependencies=[Depends(audit_reason, scope="function")],
)
async def restore_account_backup_route(
    account_id: int,
    backup_id: int,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> AccountBackupRestoreResponse:
    """把封存备份写回 Vault。响应只有新的 secret_id。"""

    _require_account_permission(user, "accounts:write")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    try:
        secret_id = await restore_account_backup(
            db,
            tenant_id=account.tenant_id,
            account_id=account.id,
            backup_id=backup_id,
        )
    except ValueError as exc:
        if str(exc) == "BACKUP_NOT_FOUND":
            raise HTTPException(status_code=404, detail="BACKUP_NOT_FOUND") from exc
        raise HTTPException(status_code=400, detail="账号备份恢复失败") from exc
    return AccountBackupRestoreResponse(account_id=account.id, backup_id=backup_id, secret_id=secret_id)


@router.get("/{account_id}/rotations", response_model=CredentialRotationListResponse)
async def list_credential_rotations(
    account_id: int,
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> CredentialRotationListResponse:
    _require_account_permission(user, "accounts:read")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    result = await db.execute(
        scoped_select(CredentialRotation, actor_scope_from_user(user))
        .where(CredentialRotation.account_id == account.id)
        .order_by(CredentialRotation.id)
    )
    rotations = result.scalars().all()
    items = [_rotation_response(rotation) for rotation in rotations]
    return CredentialRotationListResponse(items=items, total=len(items))


@router.post(
    "/{account_id}/rotations",
    response_model=CredentialRotationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(audit_body_reason, scope="function")],
)
async def schedule_credential_rotation(
    account_id: int,
    data: CredentialRotationCreate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> CredentialRotationResponse:
    _require_account_permission(user, "accounts:rotate")
    account = await _get_scoped_account(db=db, user=user, account_id=account_id)
    rotation = CredentialRotation(
        tenant_id=account.tenant_id,
        account_id=account.id,
        status="scheduled",
        reason=data.reason,
        requested_by=str(user.get("id") or ""),
        scheduled_at=data.scheduled_at,
    )
    db.add(rotation)
    await db.commit()
    await db.refresh(rotation)
    await record_operate_after_commit(
        actor=user,
        action="account.rotation.schedule",
        resource_type="account",
        resource_id=str(account.id),
        message="发起凭据轮换",
        metadata={
            "resource_name": account.username,
            "rotation_id": rotation.id,
            "protocol": account.protocol,
        },
    )
    return _rotation_response(rotation)


async def _assert_tenant_scope(
    *,
    db: AsyncSession,
    tenant_id: str,
    organization_id: str | None,
    team_id: str | None,
    project_id: str | None,
) -> None:
    if organization_id is not None:
        organization = await db.get(Organization, organization_id)
        if organization is not None and organization.tenant_id != tenant_id:
            raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
        if organization is None:
            raise HTTPException(status_code=404, detail="ORGANIZATION_NOT_FOUND")

    if team_id is not None:
        team = await db.get(Team, team_id)
        if team is not None and (
            team.tenant_id != tenant_id
            or (organization_id is not None and team.organization_id != organization_id)
        ):
            raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
        if team is None:
            raise HTTPException(status_code=404, detail="TEAM_NOT_FOUND")

    if project_id is not None:
        project = await db.get(Project, project_id)
        if project is not None and (
            project.tenant_id != tenant_id
            or (organization_id is not None and project.organization_id != organization_id)
            or (team_id is not None and project.team_id != team_id)
        ):
            raise HTTPException(status_code=403, detail="TENANT_SCOPE_VIOLATION")
        if project is None:
            raise HTTPException(status_code=404, detail="PROJECT_NOT_FOUND")


async def _validate_template_id(
    *, db: AsyncSession, tenant_id: str, template_id: int | None
) -> int | None:
    if template_id is None:
        return None
    template = await db.get(AccountTemplate, template_id)
    if template is None or template.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="ACCOUNT_TEMPLATE_NOT_FOUND")
    return template.id


def _require_account_permission(user: dict[str, Any], permission: str) -> None:
    require_permission_or_403(user, permission)


async def _asset_is_zone_gateway(db: AsyncSession, *, tenant_id: str, asset_id: int) -> bool:
    result = await db.execute(
        select(ZoneGateway.id)
        .where(ZoneGateway.tenant_id == tenant_id)
        .where(ZoneGateway.asset_id == asset_id)
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


async def _get_scoped_account(
    *, db: AsyncSession, user: dict[str, Any], account_id: int
) -> Account:
    result = await db.execute(
        scoped_select(Account, actor_scope_from_user(user)).where(Account.id == account_id)
    )
    account = result.scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=404, detail="ACCOUNT_NOT_FOUND")
    return account


def _account_response(account: Account) -> AccountResponse:
    return AccountResponse(
        id=account.id,
        tenant_id=account.tenant_id,
        asset_id=account.asset_id,
        username=account.username,
        protocol=account.protocol,
        domain=account.domain,
        secret_id=account.secret_id,
        organization_id=account.organization_id,
        team_id=account.team_id,
        project_id=account.project_id,
        status=account.status,
        rotation_policy=account.rotation_policy,
        use_token_request=bool(getattr(account, "use_token_request", False)),
        token_ttl_seconds=int(
            getattr(account, "token_ttl_seconds", None) or TOKEN_TTL_DEFAULT
        ),
        template_id=getattr(account, "template_id", None),
        verify_status=str(getattr(account, "verify_status", None) or "unverified"),
        last_gateway_verify_message_id=account.last_gateway_verify_message_id,
        last_verify_message_id=getattr(account, "last_verify_message_id", None),
        credential_type=getattr(account, "credential_type", None),
        gateway_verify_status=str(getattr(account, "gateway_verify_status", None) or "unverified"),
    )


def _checked_domain(protocol: str, username: str, domain: str | None) -> str | None:
    value = (domain or "").strip() or None
    if protocol.lower() not in WINDOWS_PROTOCOLS:
        if value:
            raise HTTPException(422, "ACCOUNT_DOMAIN_UNSUPPORTED")
        return None
    try:
        split_windows_account(username, value)
    except WindowsAccountError as exc:
        raise HTTPException(422, exc.code) from exc
    return value


def _rotation_response(rotation: CredentialRotation) -> CredentialRotationResponse:
    return CredentialRotationResponse(
        id=rotation.id,
        tenant_id=rotation.tenant_id,
        account_id=rotation.account_id,
        status=rotation.status,
        reason=rotation.reason,
        requested_by=rotation.requested_by,
        scheduled_at=_as_utc(rotation.scheduled_at),
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)

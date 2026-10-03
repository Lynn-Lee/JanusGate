"""Phase 4 automation job scheduling API routes."""
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, get_read_db
from app.core.deps import current_user, get_redis
from app.models.account import Account
from app.models.asset import Asset
from app.models.automation import AutomationJobRun
from app.models.zone import ZoneGateway
from app.services.automation_worker import AutomationJobQueue, JsonValue, RedisStreamClient
from app.tenancy.scope import actor_scope_from_user, scoped_select

router = APIRouter(prefix="/automation/jobs", tags=["Automation Jobs"])


class AssetScanJobCreate(BaseModel):
    asset_id: int = Field(gt=0)
    scan_profile: str = Field(min_length=1, max_length=128)


class CredentialRotationJobCreate(BaseModel):
    account_id: int = Field(gt=0)
    reason: str | None = Field(default=None, max_length=240)


class PlaybookJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    playbook_name: str = Field(min_length=1, max_length=128)
    target_asset_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1, max_length=200)
    check_mode: bool = False


class AutomationJobResponse(BaseModel):
    job_id: str
    job_type: str
    status: str


class AccountVerifyJobCreate(BaseModel):
    account_id: int = Field(gt=0)


class AccountPushJobCreate(BaseModel):
    account_id: int = Field(gt=0)


class AccountCheckJobCreate(BaseModel):
    account_id: int = Field(gt=0)


class AccountRemoveJobCreate(BaseModel):
    account_id: int = Field(gt=0)


class AccountGatherJobCreate(BaseModel):
    asset_id: int = Field(gt=0)


class AccountGatewayVerifyJobCreate(BaseModel):
    account_id: int = Field(gt=0)


class AccountBackupJobCreate(BaseModel):
    account_id: int = Field(gt=0)


class AutomationJobRunResponse(BaseModel):
    message_id: str
    job_type: str
    status: str
    requested_by: str
    playbook_name: str | None
    check_mode: bool | None
    target_count: int | None
    error_code: str | None
    reason: str | None = None


class AutomationJobRunListResponse(BaseModel):
    items: list[AutomationJobRunResponse]
    total: int


def get_automation_job_queue(
    redis: RedisStreamClient = Depends(get_redis),
) -> AutomationJobQueue:
    return AutomationJobQueue(redis=redis)


@router.get("/runs", response_model=AutomationJobRunListResponse)
async def list_automation_job_runs(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobRunListResponse:
    _require_automation_permission(user, "automation:read")
    tenant_id = str(user.get("tenant_id") or "default")
    total_result = await db.execute(
        select(func.count()).select_from(AutomationJobRun).where(
            AutomationJobRun.tenant_id == tenant_id
        )
    )
    result = await db.execute(
        select(AutomationJobRun)
        .where(AutomationJobRun.tenant_id == tenant_id)
        .order_by(AutomationJobRun.created_at.desc(), AutomationJobRun.message_id.desc())
        .limit(100)
    )
    runs = result.scalars().all()
    return AutomationJobRunListResponse(
        items=[
            AutomationJobRunResponse(
                message_id=run.message_id,
                job_type=run.job_type,
                status=run.status,
                requested_by=run.requested_by,
                playbook_name=run.playbook_name,
                check_mode=run.check_mode,
                target_count=run.target_count,
                error_code=run.error_code,
                reason=getattr(run, "reason", None),
            )
            for run in runs
        ],
        total=total_result.scalar_one(),
    )


@router.post(
    "/asset-scans",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_asset_scan_job(
    data: AssetScanJobCreate,
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    _require_automation_permission(user, "automation:write")
    job_id = await queue.enqueue(
        tenant_id=str(user.get("tenant_id") or "default"),
        requested_by=str(user["id"]),
        job_type="asset.scan",
        payload={
            "asset_id": data.asset_id,
            "scan_profile": data.scan_profile,
        },
    )
    return AutomationJobResponse(job_id=job_id, job_type="asset.scan", status="queued")


@router.post(
    "/credential-rotations",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_credential_rotation_job(
    data: CredentialRotationJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    payload: dict[str, int | str] = {"account_id": account.id}
    if data.reason is not None:
        payload["reason"] = data.reason
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="credential.rotate",
        payload=payload,
    )
    return AutomationJobResponse(job_id=job_id, job_type="credential.rotate", status="queued")


@router.post(
    "/account-change-secrets",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_change_secret_job(
    data: CredentialRotationJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """以 #t73 `account.change_secret` 语义复用既有安全轮换执行器。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    payload: dict[str, int | str] = {"account_id": account.id}
    if data.reason is not None:
        payload["reason"] = data.reason
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.change_secret",
        payload=payload,
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.change_secret", status="queued")



@router.post(
    "/account-verifies",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_verify_job(
    data: AccountVerifyJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.verify；权限 automation:write；载荷仅 account_id。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="仅支持 SSH 账号校验")
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.verify",
        payload={"account_id": account.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.verify", status="queued")


@router.post(
    "/account-pushes",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_push_job(
    data: AccountPushJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.push；权限 automation:write；载荷仅 account_id。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="无法推送")
    if str(getattr(account, "credential_type", "") or "").lower() == "password":
        raise HTTPException(status_code=400, detail="无法推送")
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.push",
        payload={"account_id": account.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.push", status="queued")


@router.post(
    "/account-checks",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_check_job(
    data: AccountCheckJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.check；载荷仅 account_id，不读取或传递凭据。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.check",
        payload={"account_id": account.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.check", status="queued")


@router.post(
    "/account-removes",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_remove_job(
    data: AccountRemoveJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.remove；仅 SSH active account，载荷只含 account_id。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    if account.status != "active":
        raise HTTPException(status_code=400, detail="ACCOUNT_NOT_ACTIVE")
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="仅支持 SSH 账号移除")
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.remove",
        payload={"account_id": account.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.remove", status="queued")


@router.post(
    "/account-gathers",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_gather_job(
    data: AccountGatherJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.gather；载荷只包含 asset_id。"""

    _require_automation_permission(user, "automation:write")
    result = await db.execute(
        scoped_select(Asset, actor_scope_from_user(user))
        .where(Asset.id == data.asset_id)
        .where(Asset.is_active.is_(True))
    )
    asset = result.scalar_one_or_none()
    if asset is None:
        raise HTTPException(status_code=404, detail="ASSET_NOT_FOUND")
    job_id = await queue.enqueue(
        tenant_id=asset.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.gather",
        payload={"asset_id": asset.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.gather", status="queued")


@router.post(
    "/account-gateway-verifies",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_gateway_verify_job(
    data: AccountGatewayVerifyJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.verify_gateway。非网关资产直接拒绝，载荷仅 account_id。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    if account.protocol.lower() != "ssh":
        raise HTTPException(status_code=400, detail="仅支持 SSH 网关账号校验")
    membership = await db.execute(
        select(ZoneGateway.id)
        .where(ZoneGateway.tenant_id == account.tenant_id)
        .where(ZoneGateway.asset_id == account.asset_id)
        .limit(1)
    )
    if membership.scalar_one_or_none() is None:
        raise HTTPException(status_code=400, detail="该账号不是网关账号")
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.verify_gateway",
        payload={"account_id": account.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.verify_gateway", status="queued")


@router.post(
    "/account-backups",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_account_backup_job(
    data: AccountBackupJobCreate,
    db: AsyncSession = Depends(get_db),
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    """手动触发 account.backup。载荷仅 account_id，响应不含密文。"""

    _require_automation_permission(user, "automation:write")
    account = await _get_scoped_account(db=db, user=user, account_id=data.account_id)
    if account.status != "active":
        raise HTTPException(status_code=400, detail="ACCOUNT_NOT_ACTIVE")
    job_id = await queue.enqueue(
        tenant_id=account.tenant_id,
        requested_by=str(user["id"]),
        job_type="account.backup",
        payload={"account_id": account.id},
    )
    return AutomationJobResponse(job_id=job_id, job_type="account.backup", status="queued")


@router.post(
    "/playbooks",
    response_model=AutomationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_playbook_job(
    data: PlaybookJobCreate,
    queue: AutomationJobQueue = Depends(get_automation_job_queue),
    user: dict[str, Any] = Depends(current_user),
) -> AutomationJobResponse:
    _require_automation_permission(user, "automation:write")
    target_asset_ids = cast(list[JsonValue], list(data.target_asset_ids))
    payload: dict[str, JsonValue] = {
        "playbook_name": data.playbook_name,
        "target_asset_ids": target_asset_ids,
        "check_mode": data.check_mode,
    }
    job_id = await queue.enqueue(
        tenant_id=str(user.get("tenant_id") or "default"),
        requested_by=str(user["id"]),
        job_type="ansible.playbook",
        payload=payload,
    )
    return AutomationJobResponse(job_id=job_id, job_type="ansible.playbook", status="queued")


def _require_automation_permission(user: dict[str, Any], permission: str) -> None:
    permissions = user.get("permissions", [])
    if "admin" in permissions or permission in permissions:
        return
    raise HTTPException(status_code=403, detail=f"缺少权限: {permission}")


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

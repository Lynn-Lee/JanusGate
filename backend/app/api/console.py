"""控制台首次引导：四步完成状态与当前用户的关闭标记。"""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import ColumnElement, exists, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db, get_read_db
from app.core.deps import current_login_user, require_permission
from app.models.account import Account
from app.models.acl import LoginAssetAclModel
from app.models.asset import Asset
from app.models.asset_tree import AssetPermissionModel
from app.models.governance import UserPreference
from app.models.session import SessionModel
from app.tenancy.scope import ActorScope, actor_scope_from_user, scoped_select

router = APIRouter(prefix="/console/onboarding", tags=["控制台"])

# 存在 user_preferences 表里，但不属于偏好接口的白名单键。
_DISMISSED_KEY = "onboarding_dismissed"


class OnboardingStep(BaseModel):
    key: str
    completed: bool


class OnboardingStatus(BaseModel):
    has_asset: bool
    has_account: bool
    has_permission_or_acl: bool
    has_session: bool
    steps: list[OnboardingStep]
    completed_count: int
    total_steps: int
    dismissed: bool


class OnboardingUpdate(BaseModel):
    dismissed: bool


@router.get("/status")
async def onboarding_status(
    db: AsyncSession = Depends(get_read_db),
    user: dict[str, Any] = Depends(require_permission("assets:read")),
) -> OnboardingStatus:
    return await _status(db, actor_scope_from_user(user))


@router.patch("/status", dependencies=[Depends(require_permission("assets:read"))])
async def update_onboarding_status(
    data: OnboardingUpdate,
    db: AsyncSession = Depends(get_db),
    user: dict[str, Any] = Depends(current_login_user),
) -> OnboardingStatus:
    scope = actor_scope_from_user(user)
    row = await db.scalar(_preference(scope))
    value = "true" if data.dismissed else "false"
    if row is None:
        db.add(UserPreference(
            tenant_id=scope.tenant_id, user_id=scope.user_id,
            key=_DISMISSED_KEY, value_json=value,
        ))
    else:
        row.value_json = value
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if row is not None:
            raise
        # 另一请求先创建了同一用户的引导偏好。
        row = await db.scalar(_preference(scope))
        if row is None:
            raise
        row.value_json = value
        await db.commit()
    return await _status(db, scope)


def _preference(scope: ActorScope) -> Any:
    return select(UserPreference).where(
        UserPreference.tenant_id == scope.tenant_id,
        UserPreference.user_id == scope.user_id,
        UserPreference.key == _DISMISSED_KEY,
    )


async def _status(db: AsyncSession, scope: ActorScope) -> OnboardingStatus:
    async def has(model: type[Any], *conditions: ColumnElement[bool]) -> bool:
        query = scoped_select(model, scope).where(*conditions)
        return bool(await db.scalar(select(exists(query))))

    flags = {
        "has_asset": await has(Asset),
        "has_account": await has(Account),
        "has_permission_or_acl": (
            await has(AssetPermissionModel)
            or await has(LoginAssetAclModel)
            or await has(Account, Account.verify_status == "success")
        ),
        "has_session": await has(SessionModel),
    }
    row = await db.scalar(_preference(scope))
    return OnboardingStatus(
        **flags,
        steps=[OnboardingStep(key=key, completed=done) for key, done in flags.items()],
        completed_count=sum(flags.values()),
        total_steps=len(flags),
        dismissed=row is not None and row.value_json == "true",
    )

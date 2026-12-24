"""Self-service login session management."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits.reason import audit_reason
from app.api.audits.routes import login_session_page, revoke_session
from app.api.audits.schemas import LoginSessionList
from app.core.config import settings
from app.core.database import get_read_db
from app.core.deps import current_login_user, get_redis
from app.services.tenant_settings import password_min_length_for_tenant

router = APIRouter(prefix="/auth", tags=["个人安全"])


class AuthCapabilities(BaseModel):
    passkey_enabled: bool


@router.get("/capabilities")
async def auth_capabilities() -> AuthCapabilities:
    return AuthCapabilities(
        passkey_enabled=bool(settings.WEBAUTHN_RP_ID.strip() and settings.WEBAUTHN_ORIGIN.strip())
    )


@router.get("/password/policy")
async def password_policy(
    user: dict[str, Any] = Depends(current_login_user), db: AsyncSession = Depends(get_read_db)
) -> dict[str, int]:
    return {"min_length": await password_min_length_for_tenant(db, str(user["tenant_id"]))}


@router.get("/sessions")
async def personal_sessions(
    user: dict[str, Any] = Depends(current_login_user),
    redis: Redis = Depends(get_redis),
    limit: Annotated[int, Query(ge=1, le=200)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LoginSessionList:
    return await login_session_page(user, redis, limit, offset, personal=True)


@router.post("/sessions/{sid}/revoke", status_code=204, dependencies=[Depends(audit_reason, scope="function")])
async def revoke_personal_session(
    sid: str, user: dict[str, Any] = Depends(current_login_user), redis: Redis = Depends(get_redis)
) -> None:
    await revoke_session(sid, user, redis, personal=True)

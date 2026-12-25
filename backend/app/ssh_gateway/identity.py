"""原生 SSH 登录：与 Web 口令登录同一套认证源、限流、登录 ACL、MFA 与审计。

仓库没有用户 SSH 公钥模型，所以只接受口令（本地 / LDAP / RADIUS），TOTP 走
keyboard-interactive。安全密钥、短信、邮件二次验证无法在此完成，一律拒绝。
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request

from app.api import auth as auth_api
from app.core.config import settings
from app.core.deps import resolve_principal
from app.models.user import User
from app.schemas.auth import LoginRequest
from app.services.auth import AuthService
from app.services.login_rate_limit import (
    LoginRateLimitError,
    consume_login_attempt,
    note_username_failure,
    password_verification_slot,
)
from app.services.login_sessions import (
    LoginSessionUnavailableError,
    consume_totp_replay,
    record_login_failed,
    record_login_succeeded,
)
from app.services.mfa_method import TOTP, effective_mfa_method
from app.ssh_gateway.target import LoginTarget

METHOD = "ssh_password"


class AuthRejectedError(Exception):
    """``message`` 为空时不向客户端透露任何原因。"""

    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message


class Authenticator:
    def __init__(
        self,
        factory: async_sessionmaker[AsyncSession],
        redis: Redis,
        *,
        client_ip: str,
        client_port: int,
        client_version: str,
    ) -> None:
        self.factory = factory
        self.redis = redis
        self.ip = client_ip
        self.client_version = client_version
        # 限流与登录 ACL 按 HTTP Request 取对端地址；原生连接只有对端地址。
        self.request = Request(
            {"type": "http", "headers": [], "client": (client_ip, client_port)}
        )

    async def _failed(self, login: LoginTarget) -> None:
        async with self.factory() as db:
            owner = await db.scalar(select(User.tenant_id).where(User.username == login.username))
        # 审计链只按库里的归属选择，客户端声明的租户只作记录。
        await record_login_failed(
            username=login.username,
            method=METHOD,
            ip=self.ip,
            tenant_id=owner or "default",
            claimed_tenant_id=login.tenant_id,
        )

    async def password(self, login: LoginTarget, password: str) -> tuple[User, bool]:
        """返回 ``(用户, 是否还需要 TOTP)``。"""

        try:
            await consume_login_attempt(
                self.redis, self.request, method=METHOD, username=login.username
            )
            async with (
                password_verification_slot(self.redis, login.username),
                self.factory() as db,
            ):
                user = await self._verify(db, login, password)
        except LoginRateLimitError:
            raise AuthRejectedError("Too many login attempts or rate limiter unavailable.") from None
        except (HTTPException, ValidationError) as exc:
            try:
                await note_username_failure(self.redis, login.username)
            finally:
                await self._failed(login)
            status = getattr(exc, "status_code", 401)
            raise AuthRejectedError("" if status == 401 else "Login denied by policy.") from None
        method = effective_mfa_method(user)
        if method not in (None, TOTP):
            await self._failed(login)
            raise AuthRejectedError(f"MFA method '{method}' is not supported over SSH; use the web console.")
        return user, method == TOTP

    async def _verify(self, db: AsyncSession, login: LoginTarget, password: str) -> User:
        owner = await db.scalar(select(User.tenant_id).where(User.username == login.username))
        fallback = settings.LDAP_TENANT_ID if settings.LDAP_ENABLED else "default"
        user = await auth_api._tenant_login_user(
            db,
            LoginRequest(
                tenant_id=login.tenant_id or owner or fallback,
                username=login.username,
                password=password,
            ),
        )
        review = await auth_api._enforce_login_acl(db, user, self.request)
        if review is not None:
            await auth_api._raise_or_bypass_login_review(db, user, review)
        return user

    async def totp(self, login: LoginTarget, user_id: int, code: str) -> None:
        try:
            await consume_login_attempt(
                self.redis, self.request, method=METHOD, username=login.username
            )
            async with self.factory() as db:
                valid = await AuthService.verify_totp(db, user_id, code)
            if valid and await consume_totp_replay(self.redis, user_id=user_id, code=code):
                return
            await note_username_failure(self.redis, login.username)
        except (LoginRateLimitError, LoginSessionUnavailableError, RedisError):
            raise AuthRejectedError("Login temporarily unavailable.") from None
        await self._failed(login)
        raise AuthRejectedError()

    async def malformed(self, login: LoginTarget) -> None:
        """应答个数不对：与凭据错误一样限流、记失败、写审计，然后拒绝。"""

        try:
            await consume_login_attempt(
                self.redis, self.request, method=METHOD, username=login.username
            )
            try:
                await note_username_failure(self.redis, login.username)
            finally:
                await self._failed(login)
        except LoginRateLimitError:
            raise AuthRejectedError("Too many login attempts or rate limiter unavailable.") from None
        raise AuthRejectedError()

    async def principal(self, user_id: int) -> dict[str, Any]:
        """认证完成：解析权限快照并记登录成功审计。"""

        async with self.factory() as db:
            user = await db.get(User, user_id)
            if user is None or not user.is_active:
                raise AuthRejectedError()
            principal = await resolve_principal(db, user)
            await db.commit()
            await record_login_succeeded(
                user=user,
                method=METHOD,
                sid=uuid4().hex,
                ip=self.ip,
                user_agent=self.client_version[:200],
            )
        return principal

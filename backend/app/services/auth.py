"""认证服务：登录、MFA、API Key 管理。"""
import hashlib
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

import pyotp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import (
    decrypt_field,
    encrypt_field,
    hash_password,
    password_policy_violations,
    verify_password,
)
from app.models.user import ApiKey, User
from app.services.auth_type_norm import normalize_auth_type
from app.services.leak_passwords import reject_if_leaked
from app.services.password_history import (
    enqueue_password_history,
    has_usable_local_password,
    reject_if_password_reused,
)
from app.services.tenant_settings import password_min_length_for_tenant

# #t76-A：LDAP 来源用户的密码由目录管理；即使遗留了本地 bcrypt hash 也不允许本地改密/重置。
_DIRECTORY_MANAGED_AUTH_TYPES = frozenset({"ldap"})
DIRECTORY_MANAGED_MESSAGE = "LDAP 来源用户的密码由目录管理，不能在本地修改或重置"


def _is_directory_managed(user: User) -> bool:
    return normalize_auth_type(user.auth_type) in _DIRECTORY_MANAGED_AUTH_TYPES


def _reject_directory_managed_password(user: User) -> None:
    if _is_directory_managed(user):
        raise ValueError(DIRECTORY_MANAGED_MESSAGE)


class AuthService:

    @staticmethod
    async def authenticate(db: AsyncSession, username: str, password: str) -> User | None:
        result = await db.execute(select(User).where(User.username == username))
        user = result.scalar_one_or_none()
        if not user or not user.is_active:
            return None
        if _is_directory_managed(user):
            # LDAP 来源用户只能走目录认证；遗留的本地 hash 不再可用。
            return None
        if not verify_password(password, user.password_hash):
            return None
        return user

    @staticmethod
    async def create_user(
        db: AsyncSession,
        username: str,
        password: str,
        email: str = "",
        tenant_id: str = "default",
    ) -> User:
        violations = password_policy_violations(password)
        if violations:
            raise ValueError("; ".join(violations))
        min_length = await password_min_length_for_tenant(db, tenant_id)
        if len(password) < min_length:
            raise ValueError(f"密码长度不能少于 {min_length} 位")
        await reject_if_leaked(db, tenant_id=tenant_id, password=password)
        user = User(
            username=username,
            display_name=username,
            email=email,
            tenant_id=tenant_id,
            password_hash=hash_password(password),
            password_changed_at=datetime.now(UTC),
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        return user

    @staticmethod
    async def change_password(
        db: AsyncSession, user_id: int, old_password: str, new_password: str
    ) -> None:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        _reject_directory_managed_password(user)
        if not has_usable_local_password(user):
            raise ValueError("当前账号未设置本地密码")
        if not verify_password(old_password, user.password_hash):
            raise ValueError("当前密码错误")
        violations = password_policy_violations(new_password)
        if violations:
            raise ValueError("; ".join(violations))
        min_length = await password_min_length_for_tenant(db, user.tenant_id)
        if len(new_password) < min_length:
            raise ValueError(f"密码长度不能少于 {min_length} 位")
        await reject_if_leaked(db, tenant_id=user.tenant_id, password=new_password)
        await reject_if_password_reused(db, user=user, new_password=new_password)
        old_hash = user.password_hash
        await enqueue_password_history(db, user=user, old_password_hash=old_hash)
        user.password_hash = hash_password(new_password)
        user.password_changed_at = datetime.now(UTC)
        await db.commit()

    @staticmethod
    async def reset_local_password(
        db: AsyncSession, user_id: int, new_password: str
    ) -> None:
        """管理员重置本地影子口令：有本地 hash 时入队历史；纯 IdP 无本地 hash 仅写入新影子。"""

        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        _reject_directory_managed_password(user)
        violations = password_policy_violations(new_password)
        if violations:
            raise ValueError("; ".join(violations))
        min_length = await password_min_length_for_tenant(db, user.tenant_id)
        if len(new_password) < min_length:
            raise ValueError(f"密码长度不能少于 {min_length} 位")
        await reject_if_leaked(db, tenant_id=user.tenant_id, password=new_password)
        await reject_if_password_reused(db, user=user, new_password=new_password)
        if has_usable_local_password(user):
            await enqueue_password_history(db, user=user, old_password_hash=user.password_hash)
        user.password_hash = hash_password(new_password)
        user.password_changed_at = datetime.now(UTC)
        await db.commit()

    @staticmethod
    async def setup_totp(db: AsyncSession, user_id: int) -> dict[str, str]:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        secret = pyotp.random_base32()
        user.totp_secret = encrypt_field(secret)
        await db.commit()
        totp = pyotp.TOTP(secret)
        return {
            "secret": secret,
            "provisioning_uri": totp.provisioning_uri(
                name=user.username, issuer_name="JanusGate"
            ),
        }

    @staticmethod
    async def verify_totp(db: AsyncSession, user_id: int, code: str) -> bool:
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user or not user.totp_secret:
            return False
        secret = decrypt_field(user.totp_secret)
        return pyotp.TOTP(secret).verify(code, valid_window=1)

    @staticmethod
    async def enable_totp(db: AsyncSession, user_id: int, code: str) -> None:
        if not await AuthService.verify_totp(db, user_id, code):
            raise ValueError("TOTP 验证码错误")
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        user.totp_enabled = True
        await db.commit()

    @staticmethod
    async def disable_totp(db: AsyncSession, user_id: int, code: str) -> None:
        if not await AuthService.verify_totp(db, user_id, code):
            raise ValueError("TOTP 验证码错误")
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        user.totp_enabled = False
        user.totp_secret = None
        await db.commit()

    @staticmethod
    async def create_api_key(db: AsyncSession, user_id: int, name: str) -> dict[str, Any]:
        key_id = uuid.uuid4().hex
        secret = secrets.token_hex(24)
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        api_key = ApiKey(key_id=key_id, secret_hash=secret_hash, name=name, user_id=user_id)
        db.add(api_key)
        await db.commit()
        await db.refresh(api_key)
        return {"key_id": key_id, "secret": secret, "name": name, "created_at": api_key.created_at.isoformat()}

    @staticmethod
    async def verify_api_key(db: AsyncSession, key_id: str, secret: str) -> User | None:
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        result = await db.execute(
            select(ApiKey).where(
                ApiKey.key_id == key_id,
                ApiKey.secret_hash == secret_hash,
                ApiKey.is_active.is_(True),
            )
        )
        api_key = result.scalar_one_or_none()
        if not api_key:
            return None
        api_key.last_used_at = datetime.now(UTC)
        await db.commit()
        return api_key.user

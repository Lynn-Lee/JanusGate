"""认证服务：登录、MFA、API Key 管理。"""
import asyncio
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pyotp
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.field_encryption import FieldDecryptionError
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
from app.services.login_sessions import consume_totp_replay
from app.services.password_history import (
    enqueue_password_history,
    has_usable_local_password,
    reject_if_password_reused,
)
from app.services.tenant_settings import password_min_length_for_tenant

logger = logging.getLogger(__name__)

# #t76-A：LDAP 来源用户的密码由目录管理；即使遗留了本地 bcrypt hash 也不允许本地改密/重置。
_DIRECTORY_MANAGED_AUTH_TYPES = frozenset({"ldap"})
DIRECTORY_MANAGED_MESSAGE = "LDAP 来源用户的密码由目录管理，不能在本地修改或重置"

# API Key 每次认证都写 last_used_at 会让读路由产生写事务。仅当距上次更新超过该窗口
# （或从未用过）才落库，降低高频脚本调用的写放大；精度损失对「最近使用」展示可接受。
API_KEY_LAST_USED_THROTTLE_SECONDS = 60


def _is_directory_managed(user: User) -> bool:
    return normalize_auth_type(user.auth_type) in _DIRECTORY_MANAGED_AUTH_TYPES


def _reject_directory_managed_password(user: User) -> None:
    if _is_directory_managed(user):
        raise ValueError(DIRECTORY_MANAGED_MESSAGE)


class AuthService:

    @staticmethod
    async def authenticate(db: AsyncSession, username: str, password: str, tenant_id: str = "default") -> User | None:
        result = await db.execute(select(User).where(User.username == username, User.tenant_id == tenant_id))
        user = result.scalar_one_or_none()
        if not user or not user.is_active:
            return None
        if _is_directory_managed(user):
            # LDAP 来源用户只能走目录认证；遗留的本地 hash 不再可用。
            return None
        if not await asyncio.to_thread(verify_password, password, user.password_hash):
            return None
        return user

    @staticmethod
    async def create_user(
        db: AsyncSession,
        username: str,
        password: str,
        email: str = "",
        tenant_id: str = "default",
        *,
        display_name: str | None = None,
        is_active: bool = True,
    ) -> User:
        violations = password_policy_violations(password)
        if violations:
            raise ValueError("; ".join(violations))
        min_length = await password_min_length_for_tenant(db, tenant_id)
        if len(password) < min_length:
            raise ValueError(f"密码长度不能少于 {min_length} 位")
        await reject_if_leaked(db, tenant_id=tenant_id, password=password)
        password_hash = await asyncio.to_thread(hash_password, password)
        user = User(
            username=username,
            display_name=display_name or username,
            is_active=is_active,
            email=email,
            tenant_id=tenant_id,
            password_hash=password_hash,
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
        if not await asyncio.to_thread(verify_password, old_password, user.password_hash):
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
        user.password_hash = await asyncio.to_thread(hash_password, new_password)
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
        user.password_hash = await asyncio.to_thread(hash_password, new_password)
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
        """校验 TOTP 动态码。

        存量密文无法解密（密钥缺失/被篡改/legacy 已禁用）时按验证失败返回 False，
        只记稳定码日志，绝不把密文当秘密继续校验。
        """

        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user or not user.totp_secret:
            return False
        try:
            secret = decrypt_field(user.totp_secret)
        except FieldDecryptionError as exc:
            logger.error("totp secret undecryptable user_id=%s code=%s", user_id, exc.code)
            return False
        return pyotp.TOTP(secret).verify(code, valid_window=1)

    @staticmethod
    async def enable_totp(
        db: AsyncSession, user_id: int, code: str, *, redis: Redis | None = None
    ) -> None:
        if not await AuthService.verify_totp(db, user_id, code):
            raise ValueError("TOTP 验证码错误")
        await AuthService._consume_totp_replay_if_configured(redis, user_id, code)
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        user.totp_enabled = True
        await db.commit()

    @staticmethod
    async def disable_totp(
        db: AsyncSession, user_id: int, code: str, *, redis: Redis | None = None
    ) -> None:
        if not await AuthService.verify_totp(db, user_id, code):
            raise ValueError("TOTP 验证码错误")
        await AuthService._consume_totp_replay_if_configured(redis, user_id, code)
        result = await db.execute(select(User).where(User.id == user_id))
        user = result.scalar_one_or_none()
        if not user:
            raise ValueError("用户不存在")
        user.totp_enabled = False
        user.totp_secret = None
        await db.commit()

    @staticmethod
    async def _consume_totp_replay_if_configured(
        redis: Redis | None, user_id: int, code: str
    ) -> None:
        """启用/禁用与登录共用 TOTP 全局防重放（C-8）。真实路由均传入 Redis；
        服务层直调（单元测试）未传 Redis 时不做防重放。重放按验证码错误拒绝，
        Redis 不可用抛 ``LoginSessionUnavailableError`` 由路由 fail-closed。"""

        if redis is None:
            return
        if not await consume_totp_replay(redis, user_id=user_id, code=code):
            raise ValueError("TOTP 验证码错误")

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
        """校验 API Key。只按 key_id 取行，secret 哈希用恒定时间比较。

        吊销（``is_active=False``）与停用用户都拒绝。成功时更新 ``last_used_at``。
        响应与日志不得包含 secret 或其哈希。
        """

        result = await db.execute(
            select(ApiKey)
            .options(selectinload(ApiKey.user))
            .where(
                ApiKey.key_id == key_id,
                ApiKey.is_active.is_(True),
            )
        )
        api_key = result.scalar_one_or_none()
        if not api_key:
            return None
        secret_hash = hashlib.sha256(secret.encode()).hexdigest()
        if not hmac.compare_digest(api_key.secret_hash, secret_hash):
            return None
        user = api_key.user
        if user is None or not user.is_active:
            return None
        now = datetime.now(UTC)
        last_used = api_key.last_used_at
        if last_used is not None and last_used.tzinfo is None:
            last_used = last_used.replace(tzinfo=UTC)
        if last_used is None or (now - last_used) >= timedelta(
            seconds=API_KEY_LAST_USED_THROTTLE_SECONDS
        ):
            api_key.last_used_at = now
            await db.commit()
        return user

    @staticmethod
    async def list_api_keys(db: AsyncSession, user_id: int) -> list[dict[str, Any]]:
        """只列当前用户自己的 key。永不返回 secret 或其哈希。"""

        result = await db.execute(
            select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.id)
        )
        return [
            {
                "id": key.id,
                "key_id": key.key_id,
                "name": key.name,
                "is_active": key.is_active,
                "last_used_at": key.last_used_at.isoformat() if key.last_used_at else None,
                "created_at": key.created_at.isoformat(),
            }
            for key in result.scalars().all()
        ]

    @staticmethod
    async def revoke_api_key(db: AsyncSession, user_id: int, key_id: str) -> bool:
        """吊销当前用户自己的 key。找不到（含他人 key）返回 False，不改动。"""

        result = await db.execute(
            select(ApiKey).where(
                ApiKey.key_id == key_id,
                ApiKey.user_id == user_id,
            )
        )
        api_key = result.scalar_one_or_none()
        if api_key is None:
            return False
        api_key.is_active = False
        await db.commit()
        return True

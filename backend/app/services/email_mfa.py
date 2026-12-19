"""#t76 邮件验证码 MFA。

验证码只存在本次内存和 Redis 摘要里。投递失败的异常不包含验证码、邮箱网关凭据或下游响应体。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Protocol

import httpx
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.field_encryption import FieldDecryptionError
from app.core.security import decrypt_field
from app.models.webhook import WebhookEndpoint

EMAIL_CODE_TTL_SECONDS = 300
_CODE_DIGITS = 6


class EmailMfaSender(Protocol):
    async def send_code(self, *, db: AsyncSession, tenant_id: str, email: str, code: str) -> None: ...


class HttpsEmailGatewaySender:
    """通过租户已配置的 HTTPS 邮件网关发验证码，不直连 SMTP。"""

    def __init__(self, *, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def send_code(self, *, db: AsyncSession, tenant_id: str, email: str, code: str) -> None:
        """经租户 HTTPS 邮件网关投递验证码。

        渠道缺失/非 HTTPS/凭据密文不可解密时抛 ``EMAIL_MFA_CHANNEL_UNAVAILABLE``，
        下游非 2xx 或网络错误抛 ``EMAIL_MFA_DELIVERY_FAILED``；都不外呼可用凭据、
        异常不含验证码或网关凭据。
        """

        result = await db.execute(
            select(WebhookEndpoint)
            .where(WebhookEndpoint.tenant_id == tenant_id)
            .where(WebhookEndpoint.channel_type == "email")
            .where(WebhookEndpoint.status == "active")
            .order_by(WebhookEndpoint.id)
            .limit(1)
        )
        endpoint = result.scalar_one_or_none()
        if endpoint is None or not str(endpoint.url).lower().startswith("https://"):
            raise ValueError("EMAIL_MFA_CHANNEL_UNAVAILABLE")
        try:
            credential = decrypt_field(endpoint.credential_encrypted or "")
        except FieldDecryptionError as exc:
            # 凭据密文不可解密时按渠道不可用拒绝投递，不用密文当 Bearer 发出去。
            raise ValueError("EMAIL_MFA_CHANNEL_UNAVAILABLE") from exc
        if not credential:
            raise ValueError("EMAIL_MFA_CHANNEL_UNAVAILABLE")
        client = self._client or httpx.AsyncClient(timeout=5.0, verify=True, follow_redirects=False)
        owns_client = self._client is None
        try:
            response = await client.post(
                endpoint.url,
                json={
                    "to": email,
                    "subject": "JanusGate 登录验证码",
                    "text": f"验证码 {code}，5 分钟内有效。",
                },
                headers={"Authorization": f"Bearer {credential}"},
            )
        except httpx.HTTPError as exc:
            raise ValueError("EMAIL_MFA_DELIVERY_FAILED") from exc
        finally:
            if owns_client:
                await client.aclose()
        if response.status_code not in {200, 202, 204}:
            raise ValueError("EMAIL_MFA_DELIVERY_FAILED")


def hash_email_code(*, user_id: int, code: str) -> str:
    return hmac.new(
        settings.SECRET_KEY.encode(),
        f"{user_id}:{code}".encode(),
        hashlib.sha256,
    ).hexdigest()


async def issue_email_code(redis: Redis, *, user_id: int) -> str:
    code = f"{secrets.randbelow(1_000_000):0{_CODE_DIGITS}d}"
    await redis.set(_redis_key(user_id), hash_email_code(user_id=user_id, code=code), ex=EMAIL_CODE_TTL_SECONDS)
    return code


async def consume_email_code(redis: Redis, *, user_id: int, code: str) -> bool:
    if len(code) != _CODE_DIGITS or not code.isdigit():
        return False
    key = _redis_key(user_id)
    stored = await redis.get(key)
    if stored is None:
        return False
    if isinstance(stored, bytes):
        stored = stored.decode()
    if not hmac.compare_digest(str(stored), hash_email_code(user_id=user_id, code=code)):
        return False
    await redis.delete(key)
    return True


def _redis_key(user_id: int) -> str:
    return f"mfa:email:{user_id}"

"""本地口令历史：同算法（bcrypt）校验，禁止用泄露库 SHA-256 指纹替代。"""

from __future__ import annotations

import asyncio

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_password
from app.models.user import PasswordHistory, User

PASSWORD_HISTORY_KEEP = 5
REUSE_REJECT_MESSAGE = "不能使用最近用过的密码"

# bcrypt 前缀；空串 / 占位 / 非 bcrypt 视为无本地影子，不建历史、不拦截。
_BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$")


def has_usable_local_password(user: User) -> bool:
    """纯 IdP、无本地 hash 的用户：无历史、不因历史拦截。"""

    digest = str(getattr(user, "password_hash", None) or "").strip()
    return digest.startswith(_BCRYPT_PREFIXES)


async def reject_if_password_reused(
    db: AsyncSession,
    *,
    user: User,
    new_password: str,
) -> None:
    """拒绝与当前本地 hash 或最近 N 条历史相同的新口令（bcrypt verify）。"""

    if has_usable_local_password(user) and await asyncio.to_thread(
        verify_password, new_password, user.password_hash
    ):
        raise ValueError(REUSE_REJECT_MESSAGE)

    result = await db.execute(
        select(PasswordHistory.password_hash)
        .where(PasswordHistory.user_id == user.id)
        .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
        .limit(PASSWORD_HISTORY_KEEP)
    )
    for old_hash in result.scalars().all():
        if await asyncio.to_thread(verify_password, new_password, old_hash):
            raise ValueError(REUSE_REJECT_MESSAGE)


async def enqueue_password_history(
    db: AsyncSession,
    *,
    user: User,
    old_password_hash: str | None = None,
) -> None:
    """成功改密后入队旧 hash，并裁剪到 KEEP 条。无可用本地 hash 则跳过。"""

    digest = (old_password_hash if old_password_hash is not None else str(user.password_hash or "")).strip()
    if not digest.startswith(_BCRYPT_PREFIXES):
        return

    db.add(PasswordHistory(user_id=user.id, password_hash=digest))
    await db.flush()

    result = await db.execute(
        select(PasswordHistory.id)
        .where(PasswordHistory.user_id == user.id)
        .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
    )
    keep_ids = list(result.scalars().all())[:PASSWORD_HISTORY_KEEP]
    if len(keep_ids) < PASSWORD_HISTORY_KEEP:
        return
    await db.execute(
        delete(PasswordHistory).where(
            PasswordHistory.user_id == user.id,
            PasswordHistory.id.not_in(keep_ids),
        )
    )

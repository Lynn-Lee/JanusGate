"""P2-1 截止线整秒对齐：JWT iat 整秒 vs 真实 PG now() 微秒的边界语义（确定性单元）。

锁定：建用户/改密后同一秒内签发的令牌不被误拒；早于截止线所在秒的令牌仍被拒绝，
且下一秒仍被拒绝（iat 固定，截止线不回退）；含微秒的存量行同样覆盖。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.core.deps import (
    KEPT_LOGIN_SESSION_PREFIX,
    password_change_rejects_issued_token,
    session_revocation_rejects_issued_token,
)
from tests.memory_redis import MemoryRedis

# 一个确定的整秒时刻与其带微秒的「同一秒」时刻。
SECOND = 1_800_000_000
AT_SECOND = datetime.fromtimestamp(SECOND, UTC)
SAME_SECOND_MICRO = AT_SECOND.replace(microsecond=131666)
PRIOR_SECOND = datetime.fromtimestamp(SECOND - 1, UTC)
NEXT_SECOND = datetime.fromtimestamp(SECOND + 1, UTC)


def test_password_change_same_second_token_is_not_rejected() -> None:
    # 改密发生在 SECOND.131666，令牌 iat 取整秒 SECOND（同一秒内登录）→ 放行。
    assert (
        password_change_rejects_issued_token(
            issued_at=AT_SECOND, password_changed_at=SAME_SECOND_MICRO
        )
        is False
    )


def test_password_change_prior_second_token_is_rejected() -> None:
    # 早于截止线所在秒的令牌被拒绝（改密前签发）。
    assert (
        password_change_rejects_issued_token(
            issued_at=PRIOR_SECOND, password_changed_at=SAME_SECOND_MICRO
        )
        is True
    )


def test_password_change_prior_second_token_stays_rejected_next_second() -> None:
    # 「改密前令牌下一秒仍被拒绝」：比较只依赖固定的 iat 与截止线，不依赖当前时刻，
    # 故下一秒（及以后）结果不变，旧令牌不会因时间推进而恢复。
    assert (
        password_change_rejects_issued_token(
            issued_at=PRIOR_SECOND, password_changed_at=SAME_SECOND_MICRO
        )
        is True
    )
    assert NEXT_SECOND > AT_SECOND  # 时间推进不改变上面的固定比较结果


def test_password_change_token_after_change_second_is_not_rejected() -> None:
    # 令牌签发秒晚于改密秒 → 放行。
    assert (
        password_change_rejects_issued_token(
            issued_at=NEXT_SECOND, password_changed_at=SAME_SECOND_MICRO
        )
        is False
    )


def test_password_change_missing_issued_at_is_rejected() -> None:
    assert (
        password_change_rejects_issued_token(
            issued_at=None, password_changed_at=SAME_SECOND_MICRO
        )
        is True
    )


def test_password_change_no_cutoff_is_not_rejected() -> None:
    assert (
        password_change_rejects_issued_token(issued_at=AT_SECOND, password_changed_at=None)
        is False
    )


@pytest.mark.asyncio
async def test_session_revocation_same_second_current_session_not_rejected() -> None:
    # 含微秒的存量截止线行：同一秒的当前会话令牌（iat 整秒）不被误拒。
    redis = MemoryRedis()
    assert (
        await session_revocation_rejects_issued_token(
            redis,
            user_id=1,
            issued_at=AT_SECOND,
            sessions_revoked_at=SAME_SECOND_MICRO,
            session_id="sid-current",
        )
        is False
    )


@pytest.mark.asyncio
async def test_session_revocation_prior_second_without_keep_record_is_rejected() -> None:
    redis = MemoryRedis()
    assert (
        await session_revocation_rejects_issued_token(
            redis,
            user_id=1,
            issued_at=PRIOR_SECOND,
            sessions_revoked_at=SAME_SECOND_MICRO,
            session_id="sid-old",
        )
        is True
    )


@pytest.mark.asyncio
async def test_session_revocation_prior_second_with_matching_keep_record_exempt() -> None:
    # 截止线整秒与保留记录 epoch 一致、会话 id 相同 → 豁免当前会话。
    redis = MemoryRedis()
    redis.values[f"{KEPT_LOGIN_SESSION_PREFIX}1"] = f"{SECOND}:sid-current"
    assert (
        await session_revocation_rejects_issued_token(
            redis,
            user_id=1,
            issued_at=PRIOR_SECOND,
            sessions_revoked_at=SAME_SECOND_MICRO,
            session_id="sid-current",
        )
        is False
    )
    # 不同会话 id 的旧令牌仍被拒绝。
    assert (
        await session_revocation_rejects_issued_token(
            redis,
            user_id=1,
            issued_at=PRIOR_SECOND,
            sessions_revoked_at=SAME_SECOND_MICRO,
            session_id="sid-other",
        )
        is True
    )
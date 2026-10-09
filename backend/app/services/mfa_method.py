"""第二因子优先级：安全密钥 > TOTP > 短信 > 邮件。

没有安全密钥时，调用方保持原有分支，不改变未登记用户的登录链。
"""

from __future__ import annotations

from app.core.security import create_mfa_token
from app.models.user import User

SECURITY_KEY = "security_key"


def security_key_required(user: object) -> bool:
    return bool(getattr(user, "security_key_mfa_enabled", False))


def other_mfa_configured(user: object) -> bool:
    """安全密钥之外是否还配置了 TOTP、短信或邮件。"""

    return bool(
        getattr(user, "totp_enabled", False)
        or getattr(user, "sms_mfa_enabled", False)
        or getattr(user, "email_mfa_enabled", False)
    )


def mfa_token_for(user: User, method: str) -> str:
    return create_mfa_token(
        {"sub": str(user.id), "username": user.username, "mfa_method": method}
    )

"""第二因子优先级：安全密钥 > TOTP > 短信 > 邮件。

没有安全密钥时，调用方保持原有分支，不改变未登记用户的登录链。
密码登录的选择仍写在 ``api/auth.py``；这里的两个函数与它对齐，列表只读它们。
"""

from __future__ import annotations

from typing import Literal

from app.core.security import create_mfa_token
from app.models.user import User

SECURITY_KEY: Literal["security_key"] = "security_key"
TOTP: Literal["totp"] = "totp"
SMS: Literal["sms"] = "sms"
EMAIL: Literal["email"] = "email"

MfaMethodName = Literal["security_key", "totp", "sms", "email"]


def security_key_required(user: object) -> bool:
    return bool(getattr(user, "security_key_mfa_enabled", False))


def mfa_method_after_security_key_clear(user: object) -> MfaMethodName | None:
    """清除全部安全密钥后，密码登录会落到的方式。

    不再看安全密钥。剩下按 TOTP、短信、邮件，与 ``_login_with_password`` 在没有
    安全密钥时的顺序相同。都没有时返回 None。只读标志，不发验证码，也不抛异常。
    """

    if getattr(user, "totp_enabled", False):
        return TOTP
    if getattr(user, "sms_mfa_enabled", False):
        return SMS
    if getattr(user, "email_mfa_enabled", False):
        return EMAIL
    return None


def effective_mfa_method(user: object) -> MfaMethodName | None:
    """密码登录当前会要求的二次验证方式。

    先用 ``security_key_required``，再按 TOTP、短信、邮件。都没有时返回 None。
    只读标志，不发验证码，也不抛异常。OIDC / OAuth2 登录不会走到短信或邮件。
    """

    if security_key_required(user):
        return SECURITY_KEY
    return mfa_method_after_security_key_clear(user)


def other_mfa_configured(user: object) -> bool:
    """安全密钥之外是否还配置了 TOTP、短信或邮件。"""

    return mfa_method_after_security_key_clear(user) is not None


def mfa_token_for(user: User, method: str) -> str:
    return create_mfa_token(
        {"sub": str(user.id), "username": user.username, "mfa_method": method}
    )

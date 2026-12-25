"""Windows 域账号格式：``DOMAIN\\user``、``user@domain.fqdn`` 或账号名加独立域。"""

from __future__ import annotations

import re

WINDOWS_PROTOCOLS = frozenset({"rdp", "winrm"})
_ILLEGAL = re.compile(r'[/\[\]:*?"<>|,;=+]')


class WindowsAccountError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def split_windows_account(username: str, domain: str | None = None) -> tuple[str, str]:
    """返回传给目标端的 ``(username, domain)``。

    ``DOMAIN\\user`` 拆成两段；UPN 原样作为用户名、域留空；其余沿用独立域字段。
    """

    name, extra = username.strip(), (domain or "").strip()
    if (
        not name
        or _ILLEGAL.search(name)
        or _ILLEGAL.search(extra)
        or "\\" in extra
        or "@" in extra
    ):
        raise WindowsAccountError("ACCOUNT_DOMAIN_INVALID")
    slashes, ats = name.count("\\"), name.count("@")
    if slashes + ats > 1:
        raise WindowsAccountError("ACCOUNT_DOMAIN_INVALID")
    if slashes:
        prefix, user = name.split("\\")
        if not prefix or not user:
            raise WindowsAccountError("ACCOUNT_DOMAIN_INVALID")
        if extra and extra.casefold() != prefix.casefold():
            raise WindowsAccountError("ACCOUNT_DOMAIN_CONFLICT")
        return user, prefix
    if ats:
        user, suffix = name.split("@")
        if not user or "." not in suffix or not all(suffix.split(".")):
            raise WindowsAccountError("ACCOUNT_DOMAIN_INVALID")
        if extra and extra.casefold() != suffix.casefold():
            raise WindowsAccountError("ACCOUNT_DOMAIN_CONFLICT")
        return name, ""
    return name, extra

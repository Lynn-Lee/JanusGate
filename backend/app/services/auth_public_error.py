"""SAML / OIDC / OAuth2 / CAS 可以对外返回的精确错误文本。

每一项都有真实的 ``raise`` 或赋值来源。不在这里的异常只保留类名。
不写入 ``persisted_error_code.PERSISTED_ERROR_CODES``，避免和作业错误码那一刀重叠。
"""

from __future__ import annotations

from app.services.safe_exception import public_exception_code

# 来源：oidc / oauth2 / saml_auth / cas_auth 里的 ValueError，以及设置接口已有的配置码。
# 含中文的项是设置接口现在就返回给控制台的句子，必须原样保留。
AUTH_PUBLIC_ERROR_CODES: frozenset[str] = frozenset(
    {
        "CAS_AUTH_FAILED",
        "CAS_CONFIGURATION_INCOMPLETE",
        "CAS_RESPONSE_INVALID",
        "CAS_SERVER_MUST_BE_HTTPS",
        "CAS_SERVICE_MISSING",
        "CAS_TICKET_INVALID",
        "CAS_VALIDATE_FAILED",
        "Client ID 不能为空",
        "Client Secret 不能为空",
        "Issuer URL 不能为空",
        "Issuer 必须是 HTTPS",
        "OIDC discovery 响应无效",
        "OIDC discovery 缺少 authorization_endpoint",
        "OIDC discovery 缺少 token_endpoint",
        "OIDC 端点必须是 HTTPS",
        "OIDC_CLIENT_SECRET_UNDECRYPTABLE",
        "OAUTH2_AUTHORIZATION_ARGUMENT_MISSING",
        "OAUTH2_CLIENT_CREDENTIALS_REQUIRED",
        "OAUTH2_CLIENT_SECRET_UNDECRYPTABLE",
        "OAUTH2_EMAIL_MISSING",
        "OAUTH2_ENDPOINT_MUST_BE_HTTPS",
        "OAUTH2_TOKEN_ARGUMENT_MISSING",
        "OAUTH2_TOKEN_EXCHANGE_FAILED",
        "OAUTH2_TOKEN_RESPONSE_INVALID",
        "OAUTH2_USERINFO_FAILED",
        "OAUTH2_USERINFO_RESPONSE_INVALID",
        "OAuth2 配置不完整",
        "SAML_ASSERTION_EXPIRED",
        "SAML_AUDIENCE_INVALID",
        "SAML_CERTIFICATE_INVALID",
        "SAML_CONDITIONS_INVALID",
        "SAML_CONFIGURATION_INCOMPLETE",
        "SAML_EXTERNAL_REFERENCE",
        "SAML_ISSUER_INVALID",
        "SAML_NAME_ID_INVALID",
        "SAML_RECIPIENT_INVALID",
        "SAML_RESPONSE_INVALID",
        "SAML_RESPONSE_MISMATCH",
        "SAML_SIGNATURE_INVALID",
        "SAML_SSO_MUST_BE_HTTPS",
        "SAML_STATUS_FAILED",
        "token 响应无效",
        "无法登录",
        "缺少邮箱",
        "显示名称不能为空",
    }
)


def auth_public_error(exc: BaseException) -> str:
    """把鉴权异常收成可返回的错误文本。

    与白名单完全一致时原样返回（设置页看到的句子不变）。否则只返回异常类名。
    读取异常文本失败时同样回落到类名，不把读取过程中的错误再抛出去。
    """

    return public_exception_code(exc, AUTH_PUBLIC_ERROR_CODES)

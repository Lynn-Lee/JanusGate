# 通行密钥（#t76）

通行密钥登录只保存 ES256 公钥。私钥留在认证器里。登记必须先登录；登录挑战码使用一次。

## 行为

- `WEBAUTHN_RP_ID` 与 `WEBAUTHN_ORIGIN` 必须和浏览器断言一致。来源不匹配、用户未在场、签名错误或签名计数回退都拒绝。
- 登录选项无论用户名是否存在都返回挑战，避免用响应区分账号。
- 断言失败统一返回「无法登录」，响应不包含签名或公钥。
- 已登记安全密钥时，通行密钥通过后只进入安全密钥二次验证。没有安全密钥时，已开启的 TOTP、短信或邮件验证码仍会接着要求。
- 本切片不校验 attestation。只有已登录用户能登记新密钥。

## 工作台

在 `/workspace/profile?tab=keys` 管理本人通行密钥。浏览器须支持 WebAuthn。通行密钥登记要求可发现凭据和用户验证。删除后该密钥不能再登录，请保留其他可用的登录方式。

## 接口

- `GET /api/v1/auth/capabilities` 无需登录，仅声明 passkey_enabled，不查询账号是否拥有密钥。
- `DELETE /api/v1/auth/passkeys/{key_id}` 使用登录会话删除自己的登记。成功返回 204，非本人或其他租户返回 404。

- `GET /api/v1/auth/passkeys/`
- `POST /api/v1/auth/passkeys/register/options`
- `POST /api/v1/auth/passkeys/register`
- `POST /api/v1/auth/passkeys/login/options`
- `POST /api/v1/auth/passkeys/login`

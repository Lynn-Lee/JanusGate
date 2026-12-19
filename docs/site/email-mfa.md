# 邮件验证码（#t76）

邮件 MFA 是 TOTP 之外的第二因素。用户开启后，本地口令（或 RADIUS / LDAP）通过时不会直接发会话令牌，而是向用户邮箱发送 6 位验证码。

## 行为

- 验证码 5 分钟有效，Redis 只存 HMAC-SHA256 摘要，校验成功后立即删除。
- 登录票据先验码后消费（B-5）：验证码错误返回 400，不删除已发验证码、也不消费 2FA 票据，票据有效期内可重试（仍受登录限流）；验码成功后验证码与票据都一次性消费，同一票据重放统一 401。详见 [API 文档](api.md)「2FA 挑战票据：先验码后消费（B-5）」。
- 投递走租户已有的 HTTPS 邮件网关，使用 `Authorization: Bearer`，不直连 SMTP。
- 登录响应、错误详情和异常都不包含验证码。投递失败时删除尚未使用的摘要，并返回「暂时无法发送验证码」。
- 已开启 TOTP 的用户仍走认证器，不改用邮件。
- `POST /api/v1/auth/email-mfa/challenge` 给当前用户发启用或关闭用的验证码，响应只有 `{"status":"sent"}`。

## 接口

- `POST /api/v1/auth/email-mfa/challenge`
- `POST /api/v1/auth/email-mfa/enable`
- `POST /api/v1/auth/email-mfa/disable`
- 登录二次验证仍是 `POST /api/v1/auth/login/2fa`。`mfa_method=email` 时 `totp_code` 字段填写邮件验证码。

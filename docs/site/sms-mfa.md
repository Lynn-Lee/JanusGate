# 短信验证码（#t76）

短信 MFA 与邮件验证码并列。没有安全密钥时，优先级是认证器、短信、邮件：已开启 TOTP 时不发短信；同时开启短信和邮件时走短信。已登记安全密钥后，登录二次验证只用安全密钥，不再发送短信或邮件验证码。

## 行为

- 验证码 5 分钟有效。Redis 键为 `mfa:sms:{user_id}`，只存带 `sms:` 前缀的 HMAC-SHA256 摘要，校验成功后删除。
- 登录票据先验码后消费（B-5）：验证码错误返回 400，不删除已发验证码、也不消费 2FA 票据，票据有效期内可重试（仍受登录限流）；验码成功后验证码与票据都一次性消费，同一票据重放统一 401。详见 [API 文档](api.md)「2FA 挑战票据：先验码后消费（B-5）」。
- 投递走租户已有的 HTTPS 短信网关，`Authorization: Bearer`，不直连运营商。
- 登录响应和错误详情不包含验证码，也不回显手机号。投递失败时删除摘要，并返回「暂时无法发送验证码」。
- 用户必须已有手机号，否则返回 `SMS_MFA_PHONE_MISSING`，不发送。

## 接口

- `POST /api/v1/auth/sms-mfa/challenge`
- `POST /api/v1/auth/sms-mfa/enable`
- `POST /api/v1/auth/sms-mfa/disable`
- 登录二次验证仍是 `POST /api/v1/auth/login/2fa`。`mfa_method=sms` 时 `totp_code` 填写短信验证码。

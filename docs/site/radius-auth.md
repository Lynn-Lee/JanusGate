# RADIUS 认证源（#t76）

RADIUS 是本地口令失败后的回退认证，只绑定已经存在的本地用户，不自动创建账号。

## 行为

- 每个租户一条配置：服务器、端口、超时、NAS Identifier、共享密钥。
- 共享密钥用 AES-256-GCM 落库。`GET/PUT /api/v1/auth/radius/settings` 只返回 `secret_configured`，不返回密钥明文。
- Access-Request 按 RFC 2865 隐藏 User-Password。响应必须带正确的 Response Authenticator，否则拒绝。
- 拒绝、超时和未配置都返回与普通登录相同的「用户名或密码错误」，不暴露 RADIUS 是否启用。
- 用户已开启 TOTP 时，RADIUS 通过后仍要完成原有二次验证。

## 权限

设置接口需要 `admin`。登录接口本身不需要预先登录。

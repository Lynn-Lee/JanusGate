# SAML2 登录（#t76）

SAML2 使用 HTTP-Redirect 发起登录、HTTP-POST 接收断言。每个租户配置一条 HTTPS SSO 地址和 IdP 公钥证书。

## 行为

- SSO 地址必须是 HTTPS，不能带账号信息或查询串。
- 证书字段拒绝私钥。设置接口只返回 `certificate_configured`，不把证书当密钥回显到错误详情。
- 断言必须带 XML 签名，并且只能用租户配置的证书校验。摘要限 SHA-256，签名限 RSA-SHA256 或 ECDSA-SHA256。
- 响应里的 DOCTYPE / ENTITY、外部引用、过期、受众不匹配、`InResponseTo` 不匹配都拒绝。
- `RelayState` 是服务端随机值，不直接放 `next`。`next` 只接受站内相对路径。
- 只绑定用户名相同的已有用户。失败跳转只带「无法登录」，不带回 SAMLResponse。

## 接口

- `GET/PUT /api/v1/auth/saml/settings`
- `GET /api/v1/auth/saml/login-options`
- `GET /api/v1/auth/saml/start`
- `POST /api/v1/auth/saml/acs`
- `POST /api/v1/auth/saml/exchange`

依赖方实体 ID 由 `SAML_SP_ENTITY_ID` 控制，默认 `janusgate`。

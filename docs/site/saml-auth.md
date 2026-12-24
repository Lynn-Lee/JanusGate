# SAML2 登录（#t76）

SAML2 使用 HTTP-Redirect 发起登录、HTTP-POST 接收断言。每个租户配置 HTTPS SSO 地址、IdP Entity ID 和 IdP 公钥证书。升级后必须补填 `idp_entity_id`，与 IdP 元数据的 entityID 完全一致。没有配置时登录入口不可用。

## 行为

- SSO 地址必须是 HTTPS，不能带账号信息或查询串。
- 证书字段拒绝私钥。设置接口只返回 `certificate_configured`，不把证书当密钥回显到错误详情。
- 断言必须带 XML 签名，并且只能用租户配置的证书校验。摘要限 SHA-256，签名限 RSA-SHA256 或 ECDSA-SHA256。
- 响应里的 DOCTYPE / ENTITY、外部引用、过期、受众不匹配、`InResponseTo` 不匹配都拒绝。
- `RelayState` 是服务端随机值，不直接放 `next`。`next` 只接受站内相对路径。
- Response 中只接受一个直接子断言。`Destination` 必须与发起登录时记录的 ACS 地址完全一致。若 Response 带有 Issuer，也须与 IdP Entity ID 一致。
- 用户名来自验签结果的 `Subject/NameID`。NameID 只允许纯文本，含注释或子元素时拒绝登录。仅绑定同租户、同名且启用的用户。失败跳转只带「无法登录」。
- 签名断言的 Issuer 必须与 IdP Entity ID 一致。bearer 确认数据须包含 ACS 地址、请求 ID 与到期时间。每个 AudienceRestriction 均须允许本服务。有效期校验允许 60 秒时钟偏差。
- Redis 原子消费 RelayState 和交换票据，并在包含时钟偏差的接受窗口内对断言 ID 去重。

## 接口

- `GET/PUT /api/v1/auth/saml/settings`
- `GET /api/v1/auth/saml/login-options`
- `GET /api/v1/auth/saml/start`
- `POST /api/v1/auth/saml/acs`
- `POST /api/v1/auth/saml/exchange`

依赖方实体 ID 由 `SAML_SP_ENTITY_ID` 控制，默认 `janusgate`。

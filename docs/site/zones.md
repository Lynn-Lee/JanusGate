# 网域与网关

#t67 用已有主机类资产做网关，不新增资产类型。资产通过 `zone_id` 属于一个网域。删除网域会清空资产上的所属关系，不级联删除资产。

## 行为

- 设置页「网域」维护 `Zone` 与 `ZoneGateway`。网关候选来自 `GET /api/v1/zones/gateway-candidates/`，范围限制在当前租户。
- 建连时 `AssetVaultSessionConnectionResolver` 只选择活跃网关：主机类资产、SSH 账号、已批准主机密钥。多个网关时随机选取。
- 网关和目标的凭据都从 Vault 在内存中解开。SSH exec、交互会话、SFTP 和会话运行时经 ProxyJump。
- 没有可用网关时返回 `ZONE_GATEWAY_UNAVAILABLE`，用户看到「无法连接」。未批准的主机密钥不会被探测，也不会在首次见到时自动信任。

## API

- `GET /api/v1/zones/`
- `POST /api/v1/zones/`
- `PATCH /api/v1/zones/{zone_id}`
- `DELETE /api/v1/zones/{zone_id}`
- `GET /api/v1/zones/gateway-candidates/`

# Connector API v2

当前实现在 `backend/app/connectors/registry.py` 和 `backend/app/api/connectors.py`。每个连接器有独立 enrollment token，不使用共享 `BOOTSTRAP_TOKEN`。

## 注册与 token

管理端签发一次性 enrollment token，服务端只存摘要。连接器提交名称、环境、能力列表和公钥指纹。可选绑定 mTLS 证书指纹和 attestation nonce/digest。缺失或不匹配时拒绝注册。

connection token 签发前要求连接器为 `active`，心跳未过期，策略允许，并且 presented 证书指纹与绑定值一致。token 前缀是 `jgt_`。策略拒绝时不签发。

公钥轮换记录 previous/current fingerprint。inactive 或 revoked 的连接器不能轮换。管理 API 不返回 enrollment token、attestation digest 或私钥。

## 会话通道

生产 HTTP 装配使用 `AssetVaultSessionConnectionResolver`。网关只传租户、用户、资产、账号和协议。口令和私钥在 resolver 解开后留在内存。

已接通的协议：

- SSH exec、交互 PTY、SFTP。主机密钥必须预先批准，不信任第一次见到的密钥。
- Kubernetes exec。需要 HTTPS、预置 CA 和单一 namespace。
- PostgreSQL Simple Query 与 MySQL `COM_QUERY`。配置了 `server_ca` 时强制 TLS。
- RDP/VNC 图形租约。浏览器不提交目标口令。真实 Windows RDP 还没有目标环境验收。

`ConnectorSdkClient` 覆盖创建、心跳和轮换密钥。SDK 异常不带 bearer token。

# Connector API v2

当前实现在 `backend/app/connectors/registry.py`（内存领域模型）和 `backend/app/api/connectors.py`（持久化 API）。每个连接器有独立 enrollment token，不使用共享 `BOOTSTRAP_TOKEN`。

## 注册与 token

C-6 起 enrollment token 持久化到 `connector_enrollment_tokens`（迁移 `c6v1a2b3c4d5`，当前唯一 head），只存 SHA-256 摘要，永不存明文。管理端 `POST /api/v1/connectors/enrollment-tokens`（`connectors:write`/admin，按调用者租户）签发一次性 token（前缀 `jge_`，明文仅此一次返回），可选绑定 name/environment/公钥指纹/mTLS 证书指纹/attestation nonce/digest，TTL 默认 900s（60–86400）。

连接器 `POST /api/v1/connectors/enroll` 凭 enrollment token 注册，**不需要管理 JWT**，租户取自 token 记录。提交名称、环境、能力列表和公钥指纹，以及 token 绑定的 mTLS/attestation 字段。绑定字段缺失或不匹配拒绝；attestation 绑定时 nonce/digest 必须同时匹配；token 未绑定 mTLS/attestation 时自报这些字段也拒绝。注册经条件 UPDATE（`used_at IS NULL`）原子消费，同一 token 并发只放行一个，校验/写库失败回滚不消耗。旧 `POST /api/v1/connectors/` 免 token 直建路径已移除。

稳定错误码：`INVALID_ENROLLMENT_TOKEN`/`ENROLLMENT_TOKEN_EXPIRED`（401）、`ENROLLMENT_TOKEN_ALREADY_USED`（409）、`ENROLLMENT_TOKEN_BINDING_MISMATCH`/`CONNECTOR_ATTESTATION_MISMATCH`（403）、`CONNECTOR_ATTESTATION_REQUIRED`/`INVALID_CONNECTOR_FINGERPRINT`/`INVALID_CONNECTOR_MTLS_FINGERPRINT`（400）。错误与日志不回显 token/秘密。

connection token 签发前要求连接器为 `active`，心跳未过期，策略允许，并且 presented 证书指纹与绑定值一致。token 前缀是 `jgt_`。策略拒绝时不签发。该签发路径仍走内存 registry 领域语义，未在 C-6 改造。

公钥轮换记录 previous/current fingerprint。inactive 或 revoked 的连接器不能轮换。管理 API（列表/心跳/轮换）按 `connectors:read`/`connectors:write` + 租户作用域，不返回 enrollment token、attestation digest 或私钥。

## 会话通道

生产 HTTP 装配使用 `AssetVaultSessionConnectionResolver`。网关只传租户、用户、资产、账号和协议。口令和私钥在 resolver 解开后留在内存。

已接通的协议：

- SSH exec、交互 PTY、SFTP。主机密钥必须预先批准，不信任第一次见到的密钥。
- Kubernetes exec。需要 HTTPS、预置 CA 和单一 namespace。
- PostgreSQL Simple Query 与 MySQL `COM_QUERY`。配置了 `server_ca` 时强制 TLS。
- RDP/VNC 图形租约。浏览器不提交目标口令。真实 Windows RDP 还没有目标环境验收。

`ConnectorSdkClient` 覆盖签发 enrollment token（管理 token）、enroll 注册（凭 token，不发送管理 bearer）、心跳和轮换密钥（管理 token）。SDK 异常不带 bearer token 或 enrollment token。

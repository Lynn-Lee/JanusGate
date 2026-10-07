# Credential Vault

业务表只保存 `secret_id`。明文不进数据库、队列、日志或 HTTP 响应。

## 当前 provider

`backend/app/vault/provider.py` 提供：

- 本地 AES-256-GCM。32 字节主密钥，12 字节随机 nonce，`secret_id` 作为 AAD。篡改密文会解密失败。
- Envelope。每条 secret 有独立 DEK。DEK 只以 wrapped 形式保存。`LocalKmsEnvelopeKeyProvider` 用 `VAULT_LOCAL_KMS_MASTER_KEY` 包装 DEK。
- `SqlAlchemySecretRecordStore` 把 envelope 记录写入数据库，记录里没有明文。
- `VAULT_PROVIDER=http` 的 Vault KV v2 HTTPS 解包，已接到生产 resolver。`scripts/phase4-vault-http-smoke.sh` 用固定版本的 Vault dev TLS 做过读写。
- 外部 HTTPS KMS/HSM gateway 的 wrap/unwrap adapter。
- `unwrap_after_approval`。审批必须仍然有效，并且绑定目标 secret。
- `BreakGlassAccessService`。短 TTL、审批绑定、单次消费，并写两条审计事件。

账号轮换会记录旧的和新的 `secret_id`。完成的轮换可以回滚。账号备份用 AES-256-GCM 封存，恢复时写回新的 `secret_id`，失败记 `restore_failed`。

## 尚未在目标环境验收

真实云厂商 KMS/HSM，以及非 dev 模式的 Vault 现场联调。代码里的 HTTPS adapter 不能代替那一次现场验收。

# Credential Vault

业务表只保存 `secret_id`。明文不进数据库、队列、日志或 HTTP 响应。

## 当前 provider

`backend/app/vault/provider.py` 提供：

- 本地 AES-256-GCM。32 字节主密钥，12 字节随机 nonce，`secret_id` 作为 AAD。篡改密文会解密失败。
- Envelope。每条 secret 有独立 DEK。DEK 只以 wrapped 形式保存。
- `LocalKmsEnvelopeKeyProvider`：用 `VAULT_LOCAL_KMS_MASTER_KEY` 包装 DEK，**仅开发/测试**。本地 AES **不满足** #t50 云 KMS 要求。
- `AwsKmsEnvelopeKeyProvider`（`KMS_PROVIDER=aws-kms`）：薄 boto3 适配器，用真实 AWS KMS CMK `Encrypt`/`Decrypt` 包装 DEK（同账号）。凭证走标准 AWS 解析链；失败只抛稳定错误码，不把明文 DEK 或 AWS 响应体写入异常/日志。
- `ExternalHttpKmsKeyProvider`：HTTPS gateway 的 wrap/unwrap；可背后接真实云 CMK gateway，但不得用本地 AES 伪装。
- `SqlAlchemySecretRecordStore` 把 envelope 记录写入数据库，记录里没有明文。
- `VAULT_PROVIDER=http` 的 Vault KV v2 HTTPS 解包，已接到生产 resolver。`scripts/phase4-vault-http-smoke.sh` 用固定版本的 Vault dev TLS 做过读写。
- `unwrap_after_approval`。审批必须仍然有效，并且绑定目标 secret。
- `BreakGlassAccessService`。短 TTL、审批绑定、单次消费，并写两条审计事件。

账号轮换会记录旧的和新的 `secret_id`。完成的轮换可以回滚。账号备份用 AES-256-GCM 封存，恢复时写回新的 `secret_id`，失败记 `restore_failed`。

## 生产装配（#t50）

| 变量 | 说明 |
|------|------|
| `KMS_PROVIDER=aws-kms` | 正式云路径（默认厂商 AWS） |
| `KMS_KEY_ID` | CMK ARN 或 alias（可 redact） |
| `KMS_AWS_REGION` | 区域 |
| `KMS_AWS_ENDPOINT_URL` | 可选 HTTPS endpoint（例如私有 VPC endpoint） |

后续若接阿里云/腾讯云 KMS，In/证据形态不变，文档改写厂商名即可。

## 尚未在目标环境验收

- 真实 AWS CMK wrap/unwrap + 否定用例（不可达 / 拒绝 / 错 key）需现场凭证；当前环境无 CMK 权限时标为 **field blocker**。
- 非 dev 模式 Vault 现场 HTTPS 联调；仅有 `phase4-vault-http-smoke.sh`（dev-TLS）时，非 dev 仍是 **blocker**。

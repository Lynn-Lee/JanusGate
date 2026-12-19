# 账号自动化（#t73）

Phase 6 #t73 在 JSON-only 自动化队列上补齐 JumpServer 八类账号作业。控制台入口为 `/accounts`。队列 payload 只带账号或资产 ID，不带密码、私钥或 token。

## 作业

| 作业 | 行为 |
| --- | --- |
| `account.verify` | Vault 解开后做 SSH 连通性探测 |
| `account.push` | 仅私钥账号，经已批准主机密钥写入 `authorized_keys` |
| `account.check` | 只检查配置引用，不读 Vault，不建连 |
| `account.change_secret` | 复用凭据轮换执行器。失败时 `error_code` 只存白名单中的精确错误码或异常类名，不存口令、私钥或伪造码 |
| `account.remove` | 已批准主机密钥上的显式远端移除，成功后才标记本地 `removed` |
| `account.gather` | 用已批准 bootstrap 账号发现用户名，写入无凭据 `discovered` 记录 |
| `account.verify_gateway` | 账号资产必须是同租户网域网关；主机密钥未批准则不探测、不信任首次见到的密钥 |
| `account.backup` | 内存中解开 Vault 后立刻用 AES-256-GCM 封存；API 只返回 `secret_id` 引用 |

失败写入 `AccountRisk`：`verify_failed`、`push_failed`、`check_failed`、`remove_failed`、`gather_failed`、`gateway_verify_failed`、`backup_failed`、`restore_failed`。用户可见原因是固定中文文案，不包含堆栈或凭据。

账号作业、凭据轮换、playbook 和 adhoc 写入 `automation_job_runs.error_code`（轮换同时写入 `credential_rotations.error_code`）时使用同一精确白名单（`backend/app/services/persisted_error_code.py`）。不在白名单里的异常只记类名，截断到 120。白名单是精确匹配，不含前缀或正则。DBAPI 的 `[parameters: ...]` 和 URL userinfo 同样只留下异常类名，作业审计 metadata 里的 `error_code` 用同一个值。其中包含仍在抛出的 SSH 稳定码（`SSH_COMMAND_FAILED`、`SSH_COMMAND_TIMEOUT`、`SSH_HOST_KEY_SCAN_FAILED`、`SSH_HOST_KEY_SCAN_TIMEOUT`、`SSH_INTERACTIVE_OPEN_FAILED`、`SSH_INTERACTIVE_IO_FAILED`、`SSH_INTERACTIVE_READ_TIMEOUT`、`SSH_SFTP_UPLOAD_FAILED`、`SSH_SFTP_DOWNLOAD_FAILED`、`SSH_SFTP_TIMEOUT`、`SSH_CLOSE_FAILED`），以及作业级超时码（`AUTOMATION_SCAN_TIMED_OUT`、`AUTOMATION_ROTATION_TIMED_OUT`、`AUTOMATION_CHANGE_SECRET_TIMED_OUT`、`AUTOMATION_BACKUP_TIMED_OUT`、`AUTOMATION_PUSH_TIMED_OUT`、`AUTOMATION_VERIFY_TIMED_OUT`、`AUTOMATION_CHECK_TIMED_OUT`、`AUTOMATION_GATHER_TIMED_OUT`、`AUTOMATION_REMOVE_TIMED_OUT`、`AUTOMATION_GATEWAY_VERIFY_TIMED_OUT`）、KMS wrap（`KMS_WRAP_FAILED`、`KMS_WRAP_RESPONSE_INVALID`）、备份（`BACKUP_NOT_FOUND`、`ACCOUNT_BACKUP_RESTORE_FAILED`），以及外层 `ACCOUNT_*_FAILED`（`ACCOUNT_BACKUP_FAILED`、`ACCOUNT_GATHER_FAILED`、`ACCOUNT_GATEWAY_VERIFY_FAILED`、`ACCOUNT_PUSH_FAILED`、`ACCOUNT_REMOVE_FAILED`、`ACCOUNT_VERIFY_FAILED`）。C-8 起 `account.check` 确定性失败已提交终态后正常返回让 worker ack，不再抛 `ACCOUNT_CHECK_FAILED`，该码移出白名单。完整名单以代码常量为准，清洗 SQL 与它逐项相同。`VAULT_PROVIDER=local` 时 worker 拒绝轮换和 `account.change_secret`，错误码 `LOCAL_VAULT_ROTATION_REFUSED`。HTTP Vault 没有主机侧改密执行器时使用已有的 `CONNECTOR_ROTATION_FAILED`。`GET /api/v1/automation/jobs/runs` 返回这个字段。历史值清洗见[管理员手册](admin.md)和[操作 Runbook](runbooks.md)，不加迁移。

## API

- `POST /api/v1/accounts/{account_id}/verify-gateway`
- `POST /api/v1/automation/jobs/account-gateway-verifies`
- `POST /api/v1/accounts/{account_id}/backups`
- `GET /api/v1/accounts/{account_id}/backups`
- `POST /api/v1/automation/jobs/account-backups`

权限：账号路由使用 `accounts:write` / `accounts:read`；自动化路由使用 `automation:write`。非网关资产调用网关校验返回 `400`，文案为「该账号不是网关账号」。

## 备份边界

备份密文的附加认证数据绑定租户、账号和作业 ID。列表响应不包含 `nonce` 或 `ciphertext`。`POST /api/v1/accounts/{account_id}/backups/{backup_id}/restore` 把明文写回信封加密的 Vault，并只返回新的 `secret_id`。解密失败记 `restore_failed`，不改原来的引用。

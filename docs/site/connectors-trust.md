# 连接器信任模型（C-6）

C-6 把连接器 enrollment token / mTLS 证书指纹 / attestation 绑定从内存领域模型
（`backend/app/connectors/registry.py`）接入持久化 API 强制。受信任连接器**只能凭
一次性 enrollment token 注册**，管理端不再能无 token 直建。

## 角色与流程

1. **管理端签发**：`POST /api/v1/connectors/enrollment-tokens`（权限 `connectors:write`
   或 `admin`，按调用者租户隔离）。请求可带可选绑定 `connector_name` / `environment` /
   `public_key_fingerprint` / `mtls_certificate_fingerprint` / `attestation_nonce` /
   `attestation_digest` 与 `ttl_seconds`（默认 900，范围 60–86400）。响应**一次性**返回
   明文 enrollment token（前缀 `jge_`）与元数据（id / expires_at / created_at / ttl /
   绑定布尔）。此后任何管理接口都不再返回明文。
2. **连接器注册**：`POST /api/v1/connectors/enroll`，以 `enrollment_token` 为凭证，
   **不需要管理 JWT**。租户取自 token 记录而非请求体。提交 name / environment /
   public_key_fingerprint / capabilities，以及 token 绑定的 mTLS / attestation 字段。
3. **管理端运维**：列表 `GET /api/v1/connectors/`（`connectors:read`）、心跳
   `POST /api/v1/connectors/{id}/heartbeat`、轮换 `POST /api/v1/connectors/{id}/rotate-key`
   （`connectors:write`），均按调用者租户作用域；inactive/revoked 心跳/轮换拒绝，跨租户 404。

旧的 `POST /api/v1/connectors/` 免 token 直建路径**已移除**（405/404），OpenAPI 只暴露
上述安全路径。

## 存储与一次性

- 新表 `connector_enrollment_tokens`（迁移 `c6v1a2b3c4d5`，接在 `c3v1a2b3c4d5` 后，
  当前唯一 head）。**只存 SHA-256 摘要**（`token_digest`，唯一约束），永不存明文 token。
- 注册经条件 UPDATE（`WHERE id=… AND used_at IS NULL AND expires_at > now`）原子消费，
  校验 rowcount：同一 token 并发注册只放行一个，其余 `ENROLLMENT_TOKEN_ALREADY_USED`。
- 校验失败或写库异常**回滚不消耗** token：绑定不匹配后原 token 仍可用于正确请求。
- 成功注册回填 `used_at` 与 `used_by_connector_id`，创建 `Connector`（tenant 来自 token，
  status 恒为 active）。

## 绑定强制

注册请求提交的字段始终与 token 绑定规则比对，不能仅靠客户端自报绑定：

- token 绑定了某字段（name / environment / 公钥指纹 / mTLS 指纹 / attestation），注册
  请求必须提供且**完全一致**，否则拒绝。
- token 绑定 attestation 时，`attestation_nonce` 与 `attestation_digest` 必须**同时**
  出现且都匹配，不得只验一侧。
- token **未绑定** mTLS / attestation 时，注册请求若自报这些字段一律拒绝
  （`ENROLLMENT_TOKEN_BINDING_MISMATCH`），避免绕过绑定语义。
- 公钥 / mTLS 指纹必须带 `sha256:` 前缀。

## 稳定错误码

| 码 | HTTP | 含义 |
|----|------|------|
| `INVALID_ENROLLMENT_TOKEN` | 401 | token 不存在 |
| `ENROLLMENT_TOKEN_EXPIRED` | 401 | token 已过期 |
| `ENROLLMENT_TOKEN_ALREADY_USED` | 409 | token 已消费（含并发落败方） |
| `ENROLLMENT_TOKEN_BINDING_MISMATCH` | 403 | 绑定字段缺失/不匹配，或未绑定却自报绑定 |
| `CONNECTOR_ATTESTATION_REQUIRED` | 400 | token 绑定 attestation 但注册缺失 claims |
| `CONNECTOR_ATTESTATION_MISMATCH` | 403 | attestation nonce/digest 不匹配 |
| `INVALID_CONNECTOR_FINGERPRINT` | 400 | 公钥指纹格式非法 |
| `INVALID_CONNECTOR_MTLS_FINGERPRINT` | 400 | mTLS 指纹格式非法 |
| `INVALID_CONNECTOR_ATTESTATION_BINDING` | 400 | 签发时 attestation nonce/digest 未成对 |
| `CONNECTOR_ALREADY_EXISTS` | 409 | 同租户同名连接器已存在 |

错误响应与日志**不回显** enrollment token 明文、摘要之外的秘密或私钥。注册响应保持
`ConnectorResponse` 口径，只含 `mtls_bound` / `attestation_bound` 布尔，不含
enrollment token、attestation digest、私钥。

## 审计

签发成功 best-effort 写 `connector.enrollment_token.issued`（category `connector`），
metadata 只含租户、到期时间与绑定布尔，**不含 token/摘要**；审计写入失败只记异常类名，
不回滚签发。

## SDK

`ConnectorSdkClient`（`backend/app/connectors/sdk.py`）：

- `issue_enrollment_token(...)`：用管理 access_token 签发，返回明文一次。
- `enroll(enrollment_token=..., ...)`：凭 token 注册，**不向该路径发送管理 bearer**。
- `heartbeat` / `rotate_key`：保持管理 token 认证。
- SDK 异常只携带状态码与稳定错误码，不回显 enrollment token 或管理 token。

## 边界（如实声明）

- attestation 是**注册期的 nonce/digest 绑定**，不是硬件远程证明（无 TPM/TEE 验证链）。
- 传输层 mTLS 终止与客户端证书指纹透传由部署/网关承担；本 API 校验注册期提交的指纹
  与 token 绑定一致，运行时 connection token 签发仍按 registry 的 presented 指纹比对。
- 会话 connection token 签发路径（`issue_connection_token`）未在本切片改造，仍走内存
  registry 领域语义；持久化 API 与之共享错误码/绑定校验逻辑。
- enrollment token 过期/已用行清理已由 E-2a worker 保留循环落地：按 `COALESCE(used_at, expires_at)` 超窗分批删除（默认 7 天 `CONNECTOR_ENROLLMENT_TOKEN_RETENTION_SECONDS=604800`，`0`=禁用），多副本幂等、不在启动时扫表；未到期且未用的 token 保留。见[操作 Runbook](runbooks.md)「数据保留与容量（E-2a）」。
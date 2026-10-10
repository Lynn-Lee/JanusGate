# JanusGate 管理员手册

本手册记录当前管理后台和运维侧可依赖的能力边界。更细的 API 字段以 `docs/api-contract.md` 和 OpenAPI 为准。

配套截图证据见 `admin-screenshots.md`，用于确认管理员手册中的 License / Edition、审计报表、会话回放、Tenancy、账号轮换和 SSH CA 说明都能对应到真实控制台状态与回归测试。

## 登录与权限

- 所有受保护 API 默认使用 Bearer access token。
- 管理接口要求当前用户具备对应权限或 `admin`。
- 普通用户不能审批自己的 JIT 申请，也不能读取他人的申请、grant、会话或审计详情。

### 登录限流

- `RATE_LIMIT_LOGIN_PER_MINUTE`：同一用户名每分钟最多失败次数，默认 `5`。只统计校验失败。用户名先做 Unicode NFKC、去首尾空白、大小写折叠；用户不存在也计数。成功登录不加这一维。
- `RATE_LIMIT_LOGIN_IP_PER_MINUTE`：同一 IP 每分钟全部登录尝试，默认 `30`。口令登录、登录申请、二次验证、安全密钥断言、通行密钥和 SSO 回调都计入。
- 超限返回 `429`，`Retry-After` 固定为 `60`。登录页和「申请登录」只显示「尝试过于频繁，请稍后再试」，不读 `Retry-After`，没有倒计时，也不禁用登录按钮。
- `TRUSTED_PROXY_CIDRS`：逗号分隔的受信代理 CIDR，默认空。空时登录限流、活动日志和登录会话都用连接对端地址，忽略 `X-Forwarded-For`。填了之后，只有对端落在这些网段内，才从 `X-Forwarded-For` 自右向左取第一个不属于受信网段的地址。非法 CIDR 会导致进程启动失败。
- 反向代理后面如果这项仍是空的，所有人共用代理 IP，IP 限额会误伤其他人。生产环境必须配置 `TRUSTED_PROXY_CIDRS`。
- 会话连接和会话共享的 IP 仍用连接对端，不读这项。Helm 对应 `config.rateLimitLoginPerMinute`、`config.rateLimitLoginIpPerMinute`、`config.trustedProxyCidrs`。

### 认证源

- OIDC 和通用 OAuth2 配置只允许 `admin` 访问；Client Secret 只以密文保存，设置接口和页面不回显明文。
- OAuth2 使用 authorization-code + PKCE；授权状态和登录 ticket 通过 Redis 一次性消费，回调只按当前租户的既有用户邮箱绑定，不自动创建用户。
- OIDC、OAuth2、SAML 和 CAS 的设置接口校验失败时，只返回下面这些原文或异常类名。start 和回调失败仍跳回登录页，错误仍是「无法登录」。口令、PEM、token、断言和伪造码只进脱敏后的服务端日志。

- `CAS_AUTH_FAILED`
- `CAS_CONFIGURATION_INCOMPLETE`
- `CAS_RESPONSE_INVALID`
- `CAS_SERVER_MUST_BE_HTTPS`
- `CAS_SERVICE_MISSING`
- `CAS_TICKET_INVALID`
- `CAS_VALIDATE_FAILED`
- `Client ID 不能为空`
- `Client Secret 不能为空`
- `Issuer URL 不能为空`
- `Issuer 必须是 HTTPS`
- `OIDC discovery 响应无效`
- `OIDC discovery 缺少 authorization_endpoint`
- `OIDC discovery 缺少 token_endpoint`
- `OIDC 端点必须是 HTTPS`
- `OAUTH2_AUTHORIZATION_ARGUMENT_MISSING`
- `OAUTH2_CLIENT_CREDENTIALS_REQUIRED`
- `OAUTH2_EMAIL_MISSING`
- `OAUTH2_ENDPOINT_MUST_BE_HTTPS`
- `OAUTH2_TOKEN_ARGUMENT_MISSING`
- `OAUTH2_TOKEN_EXCHANGE_FAILED`
- `OAUTH2_TOKEN_RESPONSE_INVALID`
- `OAUTH2_USERINFO_FAILED`
- `OAUTH2_USERINFO_RESPONSE_INVALID`
- `OAuth2 配置不完整`
- `SAML_ASSERTION_EXPIRED`
- `SAML_AUDIENCE_INVALID`
- `SAML_CERTIFICATE_INVALID`
- `SAML_CONDITIONS_INVALID`
- `SAML_CONFIGURATION_INCOMPLETE`
- `SAML_EXTERNAL_REFERENCE`
- `SAML_NAME_ID_INVALID`
- `SAML_RECIPIENT_INVALID`
- `SAML_RESPONSE_INVALID`
- `SAML_RESPONSE_MISMATCH`
- `SAML_SIGNATURE_INVALID`
- `SAML_SSO_MUST_BE_HTTPS`
- `SAML_STATUS_FAILED`
- `token 响应无效`
- `缺少邮箱`
- `无法登录`
- `显示名称不能为空`
- 双因素设置、启用、关闭，以及本地改密返回 400 时，`detail` 与 `message` 只保留固定提示或异常类名。固定提示包括「当前密码错误」「TOTP 验证码错误」「当前账号未设置本地密码」「用户不存在」「LDAP 来源用户的密码由目录管理，不能在本地修改或重置」「密码出现在泄露密码库中，请更换」「不能使用最近用过的密码」，以及密码策略里的长度句（N 为 8–128）和「必须包含至少 1 个大写字母 / 小写字母 / 数字 / 特殊字符」。夹带其它片段时整句改成异常类名。
- 未捕获的 `ValueError` 仍是 400，`code` 保持 `VALIDATION_ERROR`，`message` 与 `detail` 使用同一套白名单或类名。作业中心创建、变量和入队原来就返回的稳定码（例如 `RUNAS_ACCOUNT_NOT_FOUND`、`AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET`、`ANSIBLE_PLAYBOOK_NOT_ALLOWED`、`ADHOC_MODULE_NOT_ALLOWED`）仍原样出现在 `detail` 里；码后面再拼其它文本时整段改成 `ValueError`。
- 工作流、RBAC、治理设置、资产协议、RADIUS、通行密钥登记、SSH 证书签发和命令检索的 400/403/404/503 `detail` 同样只留白名单或类名。工单进行中仍是「有进行中的工单」，不支持的审批流类型仍是「不支持的审批流类型」。
- 安全密钥 step-up、登记和登录失败的审计 metadata `reason` 使用同一规则。接口正文仍是「验证失败」等固定句。`JSONDecodeError` 记类名；不是 `ValueError` 的解码失败仍记 `PASSKEY_PAYLOAD_INVALID`。
- SSH 与 K8s 通道把底层库异常放进 `SshChannelError` / `K8sChannelError` 的 detail 时只写异常类名。连接超时、复制被拒绝和 HTTP 状态句保持原句。会话响应仍优先读 `.code`。
- 口令、PEM、token、数据库 `[parameters: ...]` 和 URL 里的 `user:secret@host` 只进脱敏日志。登录限流的 401/429/503 正文不变。
- LDAP 登录仅在显式启用 LDAPS 配置后作为本地密码认证失败时的 fallback，服务账号搜索和用户 bind 均有超时。
- **升级说明（开关关闭路径）**：升级后 LDAP 登录只绑定本租户 `auth_type=ldap` 且 active 的用户，用户名或非空邮箱任一匹配。空邮箱不再参与匹配（避免目录无 `mail`、本地用户 email 也为空时撞上超管）。同名或同邮箱的本地用户（`auth_type=local`）不会再被目录账号接管；若该人本来就是目录人员，管理员须先把其 `auth_type` 改为 `ldap`（目前没有修改入口，只能直接改数据库，例如 `UPDATE users SET auth_type = 'ldap' WHERE tenant_id = '<LDAP_TENANT_ID>' AND username = '<用户名>' AND auth_type = 'local';`。系统设置「用户」只展示归一后的来源，不能在页面或 API 里修改）。比较 `auth_type` 时忽略大小写，并去掉首尾的空格、制表符、回车和换行（`LDAP`、前后带空格的 `ldap`，以及带制表符、换行或回车的 `ldap` 都按 `ldap` 处理）。不换行空格和垂直制表符仍保留。升级迁移 `t76n1a2b3c4d5` 先去掉首尾半角空格并转小写，`t76w1a2b3c4d5` 再去掉首尾制表符、回车和换行；建议仍写 `ldap`。不要把唯一的本地超管改成 `ldap`。`auth_type=ldap` 的用户也不能再用本地密码登录，即使库里还留着旧的 bcrypt hash。
  - LDAP 关闭（`LDAP_ENABLED=false`）或目录不可用时，`auth_type=ldap` 的用户完全无法登录；建议始终保留至少一个 `auth_type=local` 的应急超管。
- LDAP 首登自动开户由环境变量 `LDAP_AUTO_PROVISION` 控制，默认 `false`（行为不变：只绑定 `LDAP_TENANT_ID` 下已有 active 用户，目录里有但本地没有的人登录失败）。无设置页入口、无状态行，登录页不变。
- Helm 用 `config.ldapAutoProvision`，Docker Compose 用同名环境变量开启。
- 开关为 `true` 时，LDAP bind 成功且本地无同名用户，会在 `LDAP_TENANT_ID` 下创建 active 用户：来源 `auth_type=ldap`（`GET /api/v1/auth/me` 与用户目录 `GET /api/v1/users/` 返回该字段）、无本地口令（不能用本地密码登录）、非超管。邮箱取目录 `mail`（缺失或超长则留空），显示名取 `displayName`/`cn`。
- 开关为 `true` 时用户名先做 Unicode NFKC 归一、去首尾空格、转小写，归一后只允许小写 ASCII 字母、数字和 `.` `_` `@` `-`，长度 1–30（与用户表 `username` 列宽、登录接口上限一致）；不符合的一律按「用户名或密码错误」拒绝（审计 `username_invalid`），例如 `älice`、含西里尔字母的 `аdmin`、带空格或 `+` 的名字。查找和建号都用归一后的值，所以全角 `ａｌｉｃｅ`、`ＡＬＩＣＥ` 与 `alice` 是同一个人：不会另建账号，也不能借此绕过停用或冒充本地 `admin`。新建用户的用户名一律存为归一后的小写形式。
- 开关为 `true` 时只按用户名匹配本地用户，不再按邮箱匹配。开关关闭时靠邮箱绑上的本地用户（用户名与目录登录名不同、邮箱与目录 `mail` 相同），打开开关后按用户名找不到它，再查邮箱时发现已被占用，登录被拒绝（审计 `email_conflict`），不会自动改绑或另建账号；需要管理员先把本地用户名改成目录登录名并把 `auth_type` 设为 `ldap`。
- LDAP 来源用户的密码由目录管理，本地改密/重置会被拒绝：`auth_type=ldap` 的用户调用 `POST /api/v1/auth/password/change` 返回 `400`「LDAP 来源用户的密码由目录管理，不能在本地修改或重置」；服务层管理员重置（`reset_local_password`，目前没有对外路由）同样拒绝。判断依据是来源 `auth_type`，不看是否有本地 hash，遗留了本地 bcrypt hash 的 LDAP 账号也不能改。
- 开关为 `true` 时的四条确认行为：
  1. **严格模式，不接管本地同名用户**：只复用来源为 LDAP 的同名用户（用户名大小写不敏感）。管理员预建的同名本地用户不会被 LDAP 接管，该用户的 LDAP 登录被拒绝；要交给 LDAP 管理，管理员须先把该用户的 `auth_type` 改为 `ldap`。同名 LDAP 用户已停用或在其他租户、目录邮箱已被本租户其他用户占用、用户名不符合上面的字符/长度规则，同样拒绝。以上一律返回「用户名或密码错误」，且不修改既有用户。
  2. **冲突不回落 RADIUS**：LDAP 认证成功但开户冲突时直接登录失败，不再尝试 RADIUS。
  3. **只有内置「普通用户」角色基线**：开户本身不绑定任何角色、用户组或资产授权；登录链对所有非超管用户照常补内置「普通用户」角色（`assets:read`、`sessions:connect`，不含 `admin`），这只是调用接口的能力，不包含任何资产授权。资产页显示「没有可连接的资产」和「请联系管理员授权」，由管理员按需授权。
  4. **MFA 按用户生效，没有租户级强制**：新用户默认未启用 MFA；该用户启用 TOTP/短信/邮件后，下次登录照常要求二次验证。LoginACL（reject / review）同样对新用户生效。
- 审计写 `user.provisioned`（开户）和 `user.provision_denied`（冲突拒绝，`metadata.reason` 为 `username_conflict` / `user_disabled` / `email_conflict` / `username_invalid`）；审计不记录口令、DN、邮箱或目录原始属性。
- 开关为 `false` 时，LDAP 密码校验通过但本地绑定被拒，写 `ldap.login_denied`（`metadata.reason` 为 `ambiguous_match`（匹配到多个账号）/ `no_local_ldap_user`（没有对应的本地账号），另记用户输入的用户名和租户）；登录接口仍返回与密码错误相同的 401。LDAP 密码错误不写这条审计（与本地密码、RADIUS 登录失败一致，都不写审计）。`ldap.login_denied` 只表示 LDAP 路径没有绑定到本地用户，登录随后仍可能经 RADIUS 成功，不含同邮箱歧义的情况（ambiguous 和开户冲突直接 401，不进 RADIUS），登录结果以会话或登录成功事件为准。
- OAuth2/OIDC 登录完成后，已登记安全密钥则进入安全密钥二次验证，否则仍只进入 TOTP challenge，不会回落到短信或邮件。未完成配置或回调校验失败时 fail-closed 返回登录错误。管理端用户列表里的「当前二次验证」按密码登录链计算（安全密钥 > TOTP > 短信 > 邮件），与 OIDC/OAuth2 这条更短的链不是同一条。

### 用户列表与清除安全密钥

系统设置里有「用户」，排在「用户组」前面。只有管理员能打开。列表按用户名排序，服务端分页，可搜索用户名、显示名或邮箱。列是用户名、显示名、邮箱、来源、状态、二次验证、操作。本地来源显示「本地」；LDAP 等外部来源是灰色标签。来源先走与登录相同的 `normalize_auth_type`：只去掉首尾空格、制表符、回车和换行再小写，空值按 local。不换行空格会留下来，页面不会把它显示成 LDAP，登录也不会把它当成 `ldap`。状态是「启用中」或「已停用」。显示名或邮箱为空时显示「—」。管理员自己那一行的用户名后有灰字「（你）」。

二次验证只显示当前实际生效的一种，由 `GET /api/v1/admin/users/` 返回，页面不自己重算。优先级与密码登录相同：安全密钥 > TOTP > 短信 > 邮件。没有则显示「—」。安全密钥显示为「安全密钥 ×N」。

丢失 UKey 时，用户联系管理员。管理员在系统设置「用户」里找到对方，点「清除安全密钥」。这个按钮只在对方至少有一把密钥、且不是管理员自己那一行时出现。自己的密钥去个人设置删除。确认框第一句是「将清除 <用户名> 的 N 把安全密钥。」第二句使用接口返回的清除后方式：有其它方式时写「清除后，该用户登录将改用 TOTP 验证。」（方式名换成实际会用的 TOTP、短信或邮件）；没有其它方式时写「清除后该用户将没有二次验证。」下面一行灰字是「请先确认对方身份。」确认按钮是「清除」。成功提示「已清除」，并刷新这一行的二次验证。本页没有任何重置密码的入口，也不写「密码由 LDAP 目录管理」。

清除调用已有的 `POST /api/v1/admin/users/{user_id}/security-keys/clear`，请求体必须是 `{"confirm": true}`。清除不撤销该用户已有的登录会话和 refresh token。审计事件是 `security_key.admin_cleared`。列表查询不写审计。接口不返回、也不能导出公钥、口令哈希或 TOTP 秘钥。本切片不校验 attestation，因此不能证明插入的是指定硬件。PKCS#11 / 证书型 UKey 不做。清除前不再做一次技术因子，身份核对就是确认框里的那句灰字。

### 安全密钥（#t76-B）

丢失 UKey 时，用户联系管理员。管理员在系统设置「用户」里核对身份后，调用 `POST /api/v1/admin/users/{user_id}/security-keys/clear`，请求体必须是 `{"confirm": true}`。确认文案见上面的「用户列表与清除安全密钥」。清除后该用户用剩余的 TOTP、短信或邮件登录；都没有则只验证第一因子，然后在个人设置重新登记。清除不撤销该用户已有的登录会话和 refresh token。全程写审计。管理员不能从该接口清除自己的密钥，只能在个人设置删除，删最后一把使用同样的警告。个人设置删除会对用户行 `SELECT ... FOR UPDATE`，避免两把密钥同时被删掉后标志仍为启用。接口不返回、也不能导出公钥。本切片不校验 attestation，因此不能证明插入的是指定硬件。PKCS#11 / 证书型 UKey 不做。登记、登录第二步和个人设置里的删除仍见 `security-key.md`。

## 资产、账号与会话

- 资产页面用于查看平台、资产和 JIT 申请入口。`/assets` 的「连接」视图在每一行最左边放星标：未收藏是灰色空心，已收藏是琥珀色实心。点星标只切换收藏，不发起连接。「管理」视图没有星标。工具栏开关「只看收藏」把状态写进 `?favorite=1`。没有可连接资产时仍显示「没有可连接的资产」；有可连接资产但没有收藏时显示「还没有收藏的资产」和「在资产行点星标即可收藏」。收藏不授予连接权，授权收回后该资产从收藏列表消失。
- 资产连通性探测的 `error` 没有独立数据列，由 `POST /api/v1/assets/test-connection` 返回。私网地址返回白名单句 `SSRF protection: private/internal IP blocked`，其它失败只返回异常类名。因此没有连通性错误列的清洗 SQL。
- 账号托管页面只展示 Vault `secret_id` 引用，不展示凭据明文。
- 凭据轮换、账号作业（push / verify / backup / gather / remove / gateway verify）以及 playbook、adhoc 失败时，`credential_rotations.error_code` 和 `automation_job_runs.error_code` 只保存白名单中的精确错误码；不在白名单里的异常只保存异常类名，并截断到 120，与 `varchar(120)` 一致。不用正则，也不用 `isupper()`。全大写口令、带前缀的伪造码（例如 `ACCOUNT_SUP3RS3CRET`）、私钥片段和自定义 `__str__` 都不会原样落库。同一次 `credential.rotate` / `account.change_secret` 写入两列时使用同一个值。`GET /api/v1/automation/jobs/runs` 返回作业运行上的这个字段。本修复之前的历史行仍可能含有原始异常文本。可选清理示例见[操作 Runbook](runbooks.md) 的「错误码历史值」；不随版本做数据库迁移。下面的语句只改不在白名单里的值，`CONNECTOR_ROTATION_FAILED` 这类枚举会保留。语句幂等：白名单值不会被改写；已经写成 `LEGACY_ROTATION_ERROR` 的行再次执行仍是同一个值。

  ```sql
  UPDATE credential_rotations
  SET error_code = 'LEGACY_ROTATION_ERROR'
  WHERE error_code IS NOT NULL
    AND created_at < TIMESTAMPTZ '2026-10-09 00:00:00+00'
    AND error_code NOT IN (
      'ACCOUNT_BACKUP_FAILED',
      'ACCOUNT_BACKUP_RESTORE_FAILED',
      'ACCOUNT_CHECK_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
      'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
      'ACCOUNT_GATHER_FAILED',
      'ACCOUNT_INACTIVE',
      'ACCOUNT_NOT_FOUND',
      'ACCOUNT_NOT_ZONE_GATEWAY',
      'ACCOUNT_PROTOCOL_MISSING',
      'ACCOUNT_PUSH_FAILED',
      'ACCOUNT_PUSH_KEY_ONLY',
      'ACCOUNT_PUSH_SSH_ONLY',
      'ACCOUNT_REMOVE_FAILED',
      'ACCOUNT_REMOVE_SSH_ONLY',
      'ACCOUNT_SECRET_REFERENCE_MISSING',
      'ACCOUNT_USERNAME_MISSING',
      'ACCOUNT_VERIFY_FAILED',
      'ACCOUNT_VERIFY_SSH_ONLY',
      'ADHOC_ARGS_NOT_ALLOWED',
      'ADHOC_ARGS_REQUIRED',
      'ADHOC_ARGS_TOO_LONG',
      'ADHOC_MODULE_NOT_ALLOWED',
      'ANSIBLE_ADHOC_FAILED',
      'ANSIBLE_ADHOC_TIMED_OUT',
      'ANSIBLE_PLAYBOOK_FAILED',
      'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
      'ANSIBLE_PLAYBOOK_TIMED_OUT',
      'ASSET_INACTIVE',
      'AUTOMATION_BACKUP_TIMED_OUT',
      'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
      'AUTOMATION_CHECK_TIMED_OUT',
      'AUTOMATION_DELIVERY_EXHAUSTED',
      'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
      'AUTOMATION_GATHER_TIMED_OUT',
      'AUTOMATION_POISON_PRIMARY_KEY',
      'AUTOMATION_PUSH_TIMED_OUT',
      'AUTOMATION_REMOVE_TIMED_OUT',
      'AUTOMATION_ROTATION_TIMED_OUT',
      'AUTOMATION_SCAN_TIMED_OUT',
      'AUTOMATION_VERIFY_TIMED_OUT',
      'BACKUP_KEY_UNAVAILABLE',
      'BACKUP_NOT_FOUND',
      'CONNECTOR_ROTATION_FAILED',
      'GATEWAY_VERIFY_PROBE_FAILED',
      'HOST_KEY_UNAPPROVED',
      'KMS_AWS_SDK_UNAVAILABLE',
      'KMS_UNWRAP_DENIED',
      'KMS_UNWRAP_RESPONSE_INVALID',
      'KMS_WRAP_FAILED',
      'KMS_WRAP_RESPONSE_INVALID',
      'LOCAL_VAULT_ROTATION_REFUSED',
      'SECRET_DATA_KEY_INVALID',
      'SECRET_DATA_KEY_MISSING',
      'SECRET_DECRYPT_FAILED',
      'SECRET_NOT_FOUND',
      'SECRET_REVOKED',
      'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
      'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
      'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
      'SSH_ALGORITHM_NEGOTIATION_FAILED',
      'SSH_AUTH_FAILED',
      'SSH_CLOSE_FAILED',
      'SSH_COMMAND_FAILED',
      'SSH_COMMAND_TIMEOUT',
      'SSH_CONNECT_FAILED',
      'SSH_CONNECT_TIMEOUT',
      'SSH_CREDENTIAL_MISSING',
      'SSH_HOST_KEY_REJECTED',
      'SSH_HOST_KEY_SCAN_FAILED',
      'SSH_HOST_KEY_SCAN_TIMEOUT',
      'SSH_INTERACTIVE_IO_FAILED',
      'SSH_INTERACTIVE_OPEN_FAILED',
      'SSH_INTERACTIVE_READ_TIMEOUT',
      'SSH_PRIVATE_KEY_INVALID',
      'SSH_PUBLIC_KEY_DERIVE_FAILED',
      'SSH_PUBLIC_KEY_INVALID',
      'SSH_PUSH_FAILED',
      'SSH_SFTP_DOWNLOAD_FAILED',
      'SSH_SFTP_OPEN_FAILED',
      'SSH_SFTP_TIMEOUT',
      'SSH_SFTP_UPLOAD_FAILED',
      'SSH_TRUSTED_HOST_KEY_MISSING',
      'SSH_VERIFY_PROBE_FAILED',
      'UNSUPPORTED_KMS_WRAPPED_KEY',
      'VAULT_SECRET_ID_INVALID',
      'VAULT_SECRET_RESPONSE_INVALID',
      'VAULT_SECRET_UNAVAILABLE'
);

  UPDATE automation_job_runs
  SET error_code = 'LEGACY_ROTATION_ERROR'
  WHERE job_type IN (
      'credential.rotate',
      'account.change_secret',
      'account.verify',
      'account.push',
      'account.remove',
      'account.gather',
      'account.verify_gateway',
      'account.backup',
      'ansible.playbook',
      'job.adhoc'
    )
    AND error_code IS NOT NULL
    AND created_at < TIMESTAMPTZ '2026-10-09 00:00:00+00'
    AND error_code NOT IN (
      'ACCOUNT_BACKUP_FAILED',
      'ACCOUNT_BACKUP_RESTORE_FAILED',
      'ACCOUNT_CHECK_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
      'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
      'ACCOUNT_GATHER_FAILED',
      'ACCOUNT_INACTIVE',
      'ACCOUNT_NOT_FOUND',
      'ACCOUNT_NOT_ZONE_GATEWAY',
      'ACCOUNT_PROTOCOL_MISSING',
      'ACCOUNT_PUSH_FAILED',
      'ACCOUNT_PUSH_KEY_ONLY',
      'ACCOUNT_PUSH_SSH_ONLY',
      'ACCOUNT_REMOVE_FAILED',
      'ACCOUNT_REMOVE_SSH_ONLY',
      'ACCOUNT_SECRET_REFERENCE_MISSING',
      'ACCOUNT_USERNAME_MISSING',
      'ACCOUNT_VERIFY_FAILED',
      'ACCOUNT_VERIFY_SSH_ONLY',
      'ADHOC_ARGS_NOT_ALLOWED',
      'ADHOC_ARGS_REQUIRED',
      'ADHOC_ARGS_TOO_LONG',
      'ADHOC_MODULE_NOT_ALLOWED',
      'ANSIBLE_ADHOC_FAILED',
      'ANSIBLE_ADHOC_TIMED_OUT',
      'ANSIBLE_PLAYBOOK_FAILED',
      'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
      'ANSIBLE_PLAYBOOK_TIMED_OUT',
      'ASSET_INACTIVE',
      'AUTOMATION_BACKUP_TIMED_OUT',
      'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
      'AUTOMATION_CHECK_TIMED_OUT',
      'AUTOMATION_DELIVERY_EXHAUSTED',
      'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
      'AUTOMATION_GATHER_TIMED_OUT',
      'AUTOMATION_POISON_PRIMARY_KEY',
      'AUTOMATION_PUSH_TIMED_OUT',
      'AUTOMATION_REMOVE_TIMED_OUT',
      'AUTOMATION_ROTATION_TIMED_OUT',
      'AUTOMATION_SCAN_TIMED_OUT',
      'AUTOMATION_VERIFY_TIMED_OUT',
      'BACKUP_KEY_UNAVAILABLE',
      'BACKUP_NOT_FOUND',
      'CONNECTOR_ROTATION_FAILED',
      'GATEWAY_VERIFY_PROBE_FAILED',
      'HOST_KEY_UNAPPROVED',
      'KMS_AWS_SDK_UNAVAILABLE',
      'KMS_UNWRAP_DENIED',
      'KMS_UNWRAP_RESPONSE_INVALID',
      'KMS_WRAP_FAILED',
      'KMS_WRAP_RESPONSE_INVALID',
      'LOCAL_VAULT_ROTATION_REFUSED',
      'SECRET_DATA_KEY_INVALID',
      'SECRET_DATA_KEY_MISSING',
      'SECRET_DECRYPT_FAILED',
      'SECRET_NOT_FOUND',
      'SECRET_REVOKED',
      'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
      'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
      'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
      'SSH_ALGORITHM_NEGOTIATION_FAILED',
      'SSH_AUTH_FAILED',
      'SSH_CLOSE_FAILED',
      'SSH_COMMAND_FAILED',
      'SSH_COMMAND_TIMEOUT',
      'SSH_CONNECT_FAILED',
      'SSH_CONNECT_TIMEOUT',
      'SSH_CREDENTIAL_MISSING',
      'SSH_HOST_KEY_REJECTED',
      'SSH_HOST_KEY_SCAN_FAILED',
      'SSH_HOST_KEY_SCAN_TIMEOUT',
      'SSH_INTERACTIVE_IO_FAILED',
      'SSH_INTERACTIVE_OPEN_FAILED',
      'SSH_INTERACTIVE_READ_TIMEOUT',
      'SSH_PRIVATE_KEY_INVALID',
      'SSH_PUBLIC_KEY_DERIVE_FAILED',
      'SSH_PUBLIC_KEY_INVALID',
      'SSH_PUSH_FAILED',
      'SSH_SFTP_DOWNLOAD_FAILED',
      'SSH_SFTP_OPEN_FAILED',
      'SSH_SFTP_TIMEOUT',
      'SSH_SFTP_UPLOAD_FAILED',
      'SSH_TRUSTED_HOST_KEY_MISSING',
      'SSH_VERIFY_PROBE_FAILED',
      'UNSUPPORTED_KMS_WRAPPED_KEY',
      'VAULT_SECRET_ID_INVALID',
      'VAULT_SECRET_RESPONSE_INVALID',
      'VAULT_SECRET_UNAVAILABLE'
);
  ```

- 会话 `failure_reason` 以及连接失败响应、对应审计的 `reason_code` 只保存白名单错误码或异常类名。`JIT_GRANT_NOT_ACTIVE` 只接受 `active`、`used`、`expired`、`revoked`。图形租约和录像的失败原因不在这条语句里，见下面的图形清理。本修复之前的历史行仍可能含有原始异常文本。下面的语句不是迁移，执行前备份并把时间换成实际上线时刻。它幂等：白名单中的值（含作业错误码里已经允许的精确码）不会被改写；已经写成 `LEGACY_SESSION_FAILURE` 的行再次执行仍是同一个值。不改 `audit_events`。

  ```sql
  UPDATE sessions
  SET failure_reason = 'LEGACY_SESSION_FAILURE'
  WHERE failure_reason <> ''
    AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
    AND failure_reason NOT IN (
      'ACCOUNT_BACKUP_FAILED',
      'ACCOUNT_BACKUP_RESTORE_FAILED',
      'ACCOUNT_CHECK_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
      'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
      'ACCOUNT_GATHER_FAILED',
      'ACCOUNT_INACTIVE',
      'ACCOUNT_NOT_FOUND',
      'ACCOUNT_NOT_ZONE_GATEWAY',
      'ACCOUNT_PROTOCOL_MISSING',
      'ACCOUNT_PUSH_FAILED',
      'ACCOUNT_PUSH_KEY_ONLY',
      'ACCOUNT_PUSH_SSH_ONLY',
      'ACCOUNT_REMOVE_FAILED',
      'ACCOUNT_REMOVE_SSH_ONLY',
      'ACCOUNT_SECRET_REFERENCE_MISSING',
      'ACCOUNT_USERNAME_MISSING',
      'ACCOUNT_VERIFY_FAILED',
      'ACCOUNT_VERIFY_SSH_ONLY',
      'ADHOC_ARGS_NOT_ALLOWED',
      'ADHOC_ARGS_REQUIRED',
      'ADHOC_ARGS_TOO_LONG',
      'ADHOC_MODULE_NOT_ALLOWED',
      'ANSIBLE_ADHOC_FAILED',
      'ANSIBLE_ADHOC_TIMED_OUT',
      'ANSIBLE_PLAYBOOK_FAILED',
      'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
      'ANSIBLE_PLAYBOOK_TIMED_OUT',
      'APPROVAL_CONSTRAINT_MISMATCH',
      'APPROVAL_EXPIRED',
      'APPROVAL_GRANT_REQUIRED',
      'APPROVAL_REQUIRED',
      'ASSET_INACTIVE',
      'ASSET_PERMISSION_DENIED',
      'AUTOMATION_BACKUP_TIMED_OUT',
      'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
      'AUTOMATION_CHECK_TIMED_OUT',
      'AUTOMATION_DELIVERY_EXHAUSTED',
      'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
      'AUTOMATION_GATHER_TIMED_OUT',
      'AUTOMATION_POISON_PRIMARY_KEY',
      'AUTOMATION_PUSH_TIMED_OUT',
      'AUTOMATION_REMOVE_TIMED_OUT',
      'AUTOMATION_ROTATION_TIMED_OUT',
      'AUTOMATION_SCAN_TIMED_OUT',
      'AUTOMATION_VERIFY_TIMED_OUT',
      'BACKUP_KEY_UNAVAILABLE',
      'BACKUP_NOT_FOUND',
      'CONNECTION_TOKEN_ACCOUNT_MISMATCH',
      'CONNECTION_TOKEN_ACTION_MISMATCH',
      'CONNECTION_TOKEN_ASSET_MISMATCH',
      'CONNECTION_TOKEN_COLLISION',
      'CONNECTION_TOKEN_CONNECTOR_MISSING',
      'CONNECTION_TOKEN_EXPIRED',
      'CONNECTION_TOKEN_JIT_GRANT_MISMATCH',
      'CONNECTION_TOKEN_NOT_FOUND',
      'CONNECTION_TOKEN_PROTOCOL_MISMATCH',
      'CONNECTION_TOKEN_STORE_NOT_CONFIGURED',
      'CONNECTION_TOKEN_SUBJECT_MISMATCH',
      'CONNECTION_TOKEN_TENANT_MISMATCH',
      'CONNECTOR_NOT_TRUSTED',
      'CONNECTOR_PROTOCOL_UNSUPPORTED',
      'CONNECTOR_ROTATION_FAILED',
      'CONNECTOR_TARGET_UNRESOLVED',
      'CONNECT_METHOD_ACL_REJECTED',
      'ENDPOINT_ROUTE_UNAVAILABLE',
      'GATEWAY_VERIFY_PROBE_FAILED',
      'HOST_KEY_CHANGED',
      'HOST_KEY_REJECTED',
      'HOST_KEY_UNAPPROVED',
      'JIT_GRANT_ACCOUNT_MISMATCH',
      'JIT_GRANT_ACTION_MISMATCH',
      'JIT_GRANT_ASSET_MISMATCH',
      'JIT_GRANT_CLIENT_NOT_CONFIGURED',
      'JIT_GRANT_EXPIRED',
      'JIT_GRANT_NOT_ACTIVE:active',
      'JIT_GRANT_NOT_ACTIVE:expired',
      'JIT_GRANT_NOT_ACTIVE:revoked',
      'JIT_GRANT_NOT_ACTIVE:used',
      'JIT_GRANT_NOT_FOUND',
      'JIT_GRANT_PROTOCOL_MISMATCH',
      'JIT_GRANT_RESERVATION_CONFLICT',
      'JIT_GRANT_SUBJECT_MISMATCH',
      'JIT_GRANT_USAGE_EXHAUSTED',
      'K8S_COMMAND_DENIED',
      'K8S_CONNECT_FAILED',
      'K8S_CONNECT_TIMEOUT',
      'K8S_CONTAINER_FORBIDDEN',
      'K8S_CREDENTIAL_MISSING',
      'K8S_EXEC_REJECTED',
      'K8S_HTTPS_CA_REQUIRED',
      'K8S_INSECURE_TRANSPORT',
      'K8S_NAMESPACE_FORBIDDEN',
      'K8S_NAMESPACE_MISSING',
      'K8S_NAMESPACE_OVERREACH',
      'K8S_POD_REQUIRED',
      'K8S_TARGET_INCOMPLETE',
      'K8S_TLS_CA_INVALID',
      'K8S_TLS_CA_MISSING',
      'K8S_TLS_HANDSHAKE_FAILED',
      'K8S_TOKEN_REQUEST_FAILED',
      'KMS_AWS_SDK_UNAVAILABLE',
      'KMS_UNWRAP_DENIED',
      'KMS_UNWRAP_RESPONSE_INVALID',
      'KMS_WRAP_FAILED',
      'KMS_WRAP_RESPONSE_INVALID',
      'LOCAL_VAULT_ROTATION_REFUSED',
      'LOGIN_ACL_REJECTED',
      'LOGIN_ACL_REVIEW_REQUIRED',
      'LOGIN_ASSET_ACL_REJECTED',
      'LOGIN_ASSET_ACL_REVIEW_REQUIRED',
      'MFA_REQUIRED',
      'MISSING_ACTION',
      'NO_MATCHING_POLICY',
      'POLICY_CLIENT_NOT_CONFIGURED',
      'POLICY_DENY',
      'POLICY_EVALUATE_FAILED',
      'SECRET_DATA_KEY_INVALID',
      'SECRET_DATA_KEY_MISSING',
      'SECRET_DECRYPT_FAILED',
      'SECRET_NOT_FOUND',
      'SECRET_REVOKED',
      'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
      'SESSION_NOT_CLOSABLE',
      'SESSION_NOT_FOUND',
      'SESSION_OWNER_MISMATCH',
      'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
      'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
      'SSH_ALGORITHM_NEGOTIATION_FAILED',
      'SSH_AUTH_FAILED',
      'SSH_CLOSE_FAILED',
      'SSH_COMMAND_FAILED',
      'SSH_COMMAND_TIMEOUT',
      'SSH_CONNECT_FAILED',
      'SSH_CONNECT_TIMEOUT',
      'SSH_CREDENTIAL_MISSING',
      'SSH_HOST_KEY_REJECTED',
      'SSH_HOST_KEY_SCAN_FAILED',
      'SSH_HOST_KEY_SCAN_TIMEOUT',
      'SSH_INTERACTIVE_IO_FAILED',
      'SSH_INTERACTIVE_OPEN_FAILED',
      'SSH_INTERACTIVE_READ_TIMEOUT',
      'SSH_PRIVATE_KEY_INVALID',
      'SSH_PUBLIC_KEY_DERIVE_FAILED',
      'SSH_PUBLIC_KEY_INVALID',
      'SSH_PUSH_FAILED',
      'SSH_SFTP_DOWNLOAD_FAILED',
      'SSH_SFTP_OPEN_FAILED',
      'SSH_SFTP_TIMEOUT',
      'SSH_SFTP_UPLOAD_FAILED',
      'SSH_TRUSTED_HOST_KEY_MISSING',
      'SSH_VERIFY_PROBE_FAILED',
      'TENANT_MISMATCH',
      'UNKNOWN_RESOURCE',
      'UNKNOWN_SUBJECT',
      'UNSUPPORTED_KMS_WRAPPED_KEY',
      'VAULT_SECRET_ID_INVALID',
      'VAULT_SECRET_RESPONSE_INVALID',
      'VAULT_SECRET_UNAVAILABLE',
      'ZONE_GATEWAY_UNAVAILABLE'
    )
  ```
- 图形租约 `graphical_session_leases.failure_reason` 和录像 `session_recordings.failure_reason` 只保存图形码、会话码、JIT 四态或作业白名单中的精确值，或带小写字母的异常类名。全大写口令、带前缀的伪造码、PEM、URL userinfo、DBAPI 参数和超长文本改成 `GRAPHICAL_GATEWAY_FAILED`。下面的语句不是迁移，执行前备份并把时间换成实际上线时刻。它幂等：白名单中的值不会被改写；已经写成 `LEGACY_GRAPHICAL_FAILURE` 的行再次执行仍是同一个值。截止时间之前的异常类名也会被改成这个固定值；之后新写入的类名不会被碰到。

  ```sql
  UPDATE graphical_session_leases
  SET failure_reason = 'LEGACY_GRAPHICAL_FAILURE'
  WHERE failure_reason <> ''
    AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
    AND failure_reason NOT IN (
      'ACCOUNT_BACKUP_FAILED',
      'ACCOUNT_BACKUP_RESTORE_FAILED',
      'ACCOUNT_CHECK_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
      'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
      'ACCOUNT_GATHER_FAILED',
      'ACCOUNT_INACTIVE',
      'ACCOUNT_NOT_FOUND',
      'ACCOUNT_NOT_ZONE_GATEWAY',
      'ACCOUNT_PROTOCOL_MISSING',
      'ACCOUNT_PUSH_FAILED',
      'ACCOUNT_PUSH_KEY_ONLY',
      'ACCOUNT_PUSH_SSH_ONLY',
      'ACCOUNT_REMOVE_FAILED',
      'ACCOUNT_REMOVE_SSH_ONLY',
      'ACCOUNT_SECRET_REFERENCE_MISSING',
      'ACCOUNT_USERNAME_MISSING',
      'ACCOUNT_VERIFY_FAILED',
      'ACCOUNT_VERIFY_SSH_ONLY',
      'ADHOC_ARGS_NOT_ALLOWED',
      'ADHOC_ARGS_REQUIRED',
      'ADHOC_ARGS_TOO_LONG',
      'ADHOC_MODULE_NOT_ALLOWED',
      'ANSIBLE_ADHOC_FAILED',
      'ANSIBLE_ADHOC_TIMED_OUT',
      'ANSIBLE_PLAYBOOK_FAILED',
      'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
      'ANSIBLE_PLAYBOOK_TIMED_OUT',
      'APPROVAL_CONSTRAINT_MISMATCH',
      'APPROVAL_EXPIRED',
      'APPROVAL_GRANT_REQUIRED',
      'APPROVAL_REQUIRED',
      'ASSET_INACTIVE',
      'ASSET_PERMISSION_DENIED',
      'AUTOMATION_BACKUP_TIMED_OUT',
      'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
      'AUTOMATION_CHECK_TIMED_OUT',
      'AUTOMATION_DELIVERY_EXHAUSTED',
      'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
      'AUTOMATION_GATHER_TIMED_OUT',
      'AUTOMATION_POISON_PRIMARY_KEY',
      'AUTOMATION_PUSH_TIMED_OUT',
      'AUTOMATION_REMOVE_TIMED_OUT',
      'AUTOMATION_ROTATION_TIMED_OUT',
      'AUTOMATION_SCAN_TIMED_OUT',
      'AUTOMATION_VERIFY_TIMED_OUT',
      'BACKUP_KEY_UNAVAILABLE',
      'BACKUP_NOT_FOUND',
      'CONNECTION_TOKEN_ACCOUNT_MISMATCH',
      'CONNECTION_TOKEN_ACTION_MISMATCH',
      'CONNECTION_TOKEN_ASSET_MISMATCH',
      'CONNECTION_TOKEN_COLLISION',
      'CONNECTION_TOKEN_CONNECTOR_MISSING',
      'CONNECTION_TOKEN_EXPIRED',
      'CONNECTION_TOKEN_JIT_GRANT_MISMATCH',
      'CONNECTION_TOKEN_NOT_FOUND',
      'CONNECTION_TOKEN_PROTOCOL_MISMATCH',
      'CONNECTION_TOKEN_STORE_NOT_CONFIGURED',
      'CONNECTION_TOKEN_SUBJECT_MISMATCH',
      'CONNECTION_TOKEN_TENANT_MISMATCH',
      'CONNECTOR_NOT_TRUSTED',
      'CONNECTOR_PROTOCOL_UNSUPPORTED',
      'CONNECTOR_ROTATION_FAILED',
      'CONNECTOR_TARGET_UNRESOLVED',
      'CONNECT_METHOD_ACL_REJECTED',
      'ENDPOINT_ROUTE_UNAVAILABLE',
      'GATEWAY_VERIFY_PROBE_FAILED',
      'GRAPHICAL_CLIENT_DISCONNECTED',
      'GRAPHICAL_GATEWAY_DISABLED',
      'GRAPHICAL_GATEWAY_FAILED',
      'GRAPHICAL_GATEWAY_NOT_READY',
      'GRAPHICAL_GATEWAY_PROTOCOL_ERROR',
      'GRAPHICAL_GATEWAY_REJECTED',
      'GRAPHICAL_GATEWAY_SESSION_REQUIRED',
      'GRAPHICAL_GATEWAY_TIMEOUT',
      'GRAPHICAL_GATEWAY_UNAVAILABLE',
      'GRAPHICAL_LEASE_NOT_FOUND',
      'GRAPHICAL_LEASE_SCOPE_MISMATCH',
      'GRAPHICAL_LEASE_STATE_INVALID',
      'GRAPHICAL_OBJECT_STORAGE_GET_AUTH_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_GET_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_GET_UNREACHABLE',
      'GRAPHICAL_OBJECT_STORAGE_PUT_AUTH_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_PUT_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_PUT_UNREACHABLE',
      'GRAPHICAL_PROTOCOL_ERROR',
      'GRAPHICAL_PROTOCOL_MISMATCH',
      'GRAPHICAL_PROTOCOL_UNSUPPORTED',
      'GRAPHICAL_RDP_INSECURE_SECURITY',
      'GRAPHICAL_RDP_INSECURE_TLS',
      'GRAPHICAL_RECORDING_DATA_INVALID',
      'GRAPHICAL_RECORDING_EXISTS',
      'GRAPHICAL_RECORDING_FINALIZED',
      'GRAPHICAL_RECORDING_ID_INVALID',
      'GRAPHICAL_RECORDING_INTEGRITY_ERROR',
      'GRAPHICAL_RECORDING_IN_PROGRESS',
      'GRAPHICAL_RECORDING_MANIFEST_INVALID',
      'GRAPHICAL_RECORDING_NOT_FOUND',
      'GRAPHICAL_RECORDING_NOT_READY',
      'GRAPHICAL_RECORDING_SCOPE_MISMATCH',
      'GRAPHICAL_RECORDING_STATE_INVALID',
      'GRAPHICAL_RECORDING_STORAGE_URI_MISMATCH',
      'GRAPHICAL_TENANT_INVALID',
      'GRAPHICAL_TICKET_ALREADY_CONSUMED',
      'GRAPHICAL_TICKET_EXPIRED',
      'GRAPHICAL_TICKET_INVALID',
      'GRAPHICAL_TICKET_SCOPE_MISMATCH',
      'GRAPHICAL_TTL_INVALID',
      'HOST_KEY_CHANGED',
      'HOST_KEY_REJECTED',
      'HOST_KEY_UNAPPROVED',
      'JIT_GRANT_ACCOUNT_MISMATCH',
      'JIT_GRANT_ACTION_MISMATCH',
      'JIT_GRANT_ASSET_MISMATCH',
      'JIT_GRANT_CLIENT_NOT_CONFIGURED',
      'JIT_GRANT_EXPIRED',
      'JIT_GRANT_NOT_ACTIVE:active',
      'JIT_GRANT_NOT_ACTIVE:expired',
      'JIT_GRANT_NOT_ACTIVE:revoked',
      'JIT_GRANT_NOT_ACTIVE:used',
      'JIT_GRANT_NOT_FOUND',
      'JIT_GRANT_PROTOCOL_MISMATCH',
      'JIT_GRANT_RESERVATION_CONFLICT',
      'JIT_GRANT_SUBJECT_MISMATCH',
      'JIT_GRANT_USAGE_EXHAUSTED',
      'K8S_COMMAND_DENIED',
      'K8S_CONNECT_FAILED',
      'K8S_CONNECT_TIMEOUT',
      'K8S_CONTAINER_FORBIDDEN',
      'K8S_CREDENTIAL_MISSING',
      'K8S_EXEC_REJECTED',
      'K8S_HTTPS_CA_REQUIRED',
      'K8S_INSECURE_TRANSPORT',
      'K8S_NAMESPACE_FORBIDDEN',
      'K8S_NAMESPACE_MISSING',
      'K8S_NAMESPACE_OVERREACH',
      'K8S_POD_REQUIRED',
      'K8S_TARGET_INCOMPLETE',
      'K8S_TLS_CA_INVALID',
      'K8S_TLS_CA_MISSING',
      'K8S_TLS_HANDSHAKE_FAILED',
      'K8S_TOKEN_REQUEST_FAILED',
      'KMS_AWS_SDK_UNAVAILABLE',
      'KMS_UNWRAP_DENIED',
      'KMS_UNWRAP_RESPONSE_INVALID',
      'KMS_WRAP_FAILED',
      'KMS_WRAP_RESPONSE_INVALID',
      'LOCAL_VAULT_ROTATION_REFUSED',
      'LOGIN_ACL_REJECTED',
      'LOGIN_ACL_REVIEW_REQUIRED',
      'LOGIN_ASSET_ACL_REJECTED',
      'LOGIN_ASSET_ACL_REVIEW_REQUIRED',
      'MFA_REQUIRED',
      'MISSING_ACTION',
      'NO_MATCHING_POLICY',
      'POLICY_CLIENT_NOT_CONFIGURED',
      'POLICY_DENY',
      'POLICY_EVALUATE_FAILED',
      'SECRET_DATA_KEY_INVALID',
      'SECRET_DATA_KEY_MISSING',
      'SECRET_DECRYPT_FAILED',
      'SECRET_NOT_FOUND',
      'SECRET_REVOKED',
      'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
      'SESSION_NOT_CLOSABLE',
      'SESSION_NOT_FOUND',
      'SESSION_OWNER_MISMATCH',
      'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
      'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
      'SSH_ALGORITHM_NEGOTIATION_FAILED',
      'SSH_AUTH_FAILED',
      'SSH_CLOSE_FAILED',
      'SSH_COMMAND_FAILED',
      'SSH_COMMAND_TIMEOUT',
      'SSH_CONNECT_FAILED',
      'SSH_CONNECT_TIMEOUT',
      'SSH_CREDENTIAL_MISSING',
      'SSH_HOST_KEY_REJECTED',
      'SSH_HOST_KEY_SCAN_FAILED',
      'SSH_HOST_KEY_SCAN_TIMEOUT',
      'SSH_INTERACTIVE_IO_FAILED',
      'SSH_INTERACTIVE_OPEN_FAILED',
      'SSH_INTERACTIVE_READ_TIMEOUT',
      'SSH_PRIVATE_KEY_INVALID',
      'SSH_PUBLIC_KEY_DERIVE_FAILED',
      'SSH_PUBLIC_KEY_INVALID',
      'SSH_PUSH_FAILED',
      'SSH_SFTP_DOWNLOAD_FAILED',
      'SSH_SFTP_OPEN_FAILED',
      'SSH_SFTP_TIMEOUT',
      'SSH_SFTP_UPLOAD_FAILED',
      'SSH_TRUSTED_HOST_KEY_MISSING',
      'SSH_VERIFY_PROBE_FAILED',
      'TENANT_MISMATCH',
      'UNKNOWN_RESOURCE',
      'UNKNOWN_SUBJECT',
      'UNSUPPORTED_KMS_WRAPPED_KEY',
      'VAULT_SECRET_ID_INVALID',
      'VAULT_SECRET_RESPONSE_INVALID',
      'VAULT_SECRET_UNAVAILABLE',
      'ZONE_GATEWAY_UNAVAILABLE'
    )
  ```

  ```sql
  UPDATE session_recordings
  SET failure_reason = 'LEGACY_GRAPHICAL_FAILURE'
  WHERE failure_reason <> ''
    AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
    AND failure_reason NOT IN (
      'ACCOUNT_BACKUP_FAILED',
      'ACCOUNT_BACKUP_RESTORE_FAILED',
      'ACCOUNT_CHECK_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_FAILED',
      'ACCOUNT_GATEWAY_VERIFY_SSH_ONLY',
      'ACCOUNT_GATHER_BOOTSTRAP_NOT_FOUND',
      'ACCOUNT_GATHER_FAILED',
      'ACCOUNT_INACTIVE',
      'ACCOUNT_NOT_FOUND',
      'ACCOUNT_NOT_ZONE_GATEWAY',
      'ACCOUNT_PROTOCOL_MISSING',
      'ACCOUNT_PUSH_FAILED',
      'ACCOUNT_PUSH_KEY_ONLY',
      'ACCOUNT_PUSH_SSH_ONLY',
      'ACCOUNT_REMOVE_FAILED',
      'ACCOUNT_REMOVE_SSH_ONLY',
      'ACCOUNT_SECRET_REFERENCE_MISSING',
      'ACCOUNT_USERNAME_MISSING',
      'ACCOUNT_VERIFY_FAILED',
      'ACCOUNT_VERIFY_SSH_ONLY',
      'ADHOC_ARGS_NOT_ALLOWED',
      'ADHOC_ARGS_REQUIRED',
      'ADHOC_ARGS_TOO_LONG',
      'ADHOC_MODULE_NOT_ALLOWED',
      'ANSIBLE_ADHOC_FAILED',
      'ANSIBLE_ADHOC_TIMED_OUT',
      'ANSIBLE_PLAYBOOK_FAILED',
      'ANSIBLE_PLAYBOOK_NOT_ALLOWED',
      'ANSIBLE_PLAYBOOK_TIMED_OUT',
      'APPROVAL_CONSTRAINT_MISMATCH',
      'APPROVAL_EXPIRED',
      'APPROVAL_GRANT_REQUIRED',
      'APPROVAL_REQUIRED',
      'ASSET_INACTIVE',
      'ASSET_PERMISSION_DENIED',
      'AUTOMATION_BACKUP_TIMED_OUT',
      'AUTOMATION_CHANGE_SECRET_TIMED_OUT',
      'AUTOMATION_CHECK_TIMED_OUT',
      'AUTOMATION_DELIVERY_EXHAUSTED',
      'AUTOMATION_GATEWAY_VERIFY_TIMED_OUT',
      'AUTOMATION_GATHER_TIMED_OUT',
      'AUTOMATION_POISON_PRIMARY_KEY',
      'AUTOMATION_PUSH_TIMED_OUT',
      'AUTOMATION_REMOVE_TIMED_OUT',
      'AUTOMATION_ROTATION_TIMED_OUT',
      'AUTOMATION_SCAN_TIMED_OUT',
      'AUTOMATION_VERIFY_TIMED_OUT',
      'BACKUP_KEY_UNAVAILABLE',
      'BACKUP_NOT_FOUND',
      'CONNECTION_TOKEN_ACCOUNT_MISMATCH',
      'CONNECTION_TOKEN_ACTION_MISMATCH',
      'CONNECTION_TOKEN_ASSET_MISMATCH',
      'CONNECTION_TOKEN_COLLISION',
      'CONNECTION_TOKEN_CONNECTOR_MISSING',
      'CONNECTION_TOKEN_EXPIRED',
      'CONNECTION_TOKEN_JIT_GRANT_MISMATCH',
      'CONNECTION_TOKEN_NOT_FOUND',
      'CONNECTION_TOKEN_PROTOCOL_MISMATCH',
      'CONNECTION_TOKEN_STORE_NOT_CONFIGURED',
      'CONNECTION_TOKEN_SUBJECT_MISMATCH',
      'CONNECTION_TOKEN_TENANT_MISMATCH',
      'CONNECTOR_NOT_TRUSTED',
      'CONNECTOR_PROTOCOL_UNSUPPORTED',
      'CONNECTOR_ROTATION_FAILED',
      'CONNECTOR_TARGET_UNRESOLVED',
      'CONNECT_METHOD_ACL_REJECTED',
      'ENDPOINT_ROUTE_UNAVAILABLE',
      'GATEWAY_VERIFY_PROBE_FAILED',
      'GRAPHICAL_CLIENT_DISCONNECTED',
      'GRAPHICAL_GATEWAY_DISABLED',
      'GRAPHICAL_GATEWAY_FAILED',
      'GRAPHICAL_GATEWAY_NOT_READY',
      'GRAPHICAL_GATEWAY_PROTOCOL_ERROR',
      'GRAPHICAL_GATEWAY_REJECTED',
      'GRAPHICAL_GATEWAY_SESSION_REQUIRED',
      'GRAPHICAL_GATEWAY_TIMEOUT',
      'GRAPHICAL_GATEWAY_UNAVAILABLE',
      'GRAPHICAL_LEASE_NOT_FOUND',
      'GRAPHICAL_LEASE_SCOPE_MISMATCH',
      'GRAPHICAL_LEASE_STATE_INVALID',
      'GRAPHICAL_OBJECT_STORAGE_GET_AUTH_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_GET_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_GET_UNREACHABLE',
      'GRAPHICAL_OBJECT_STORAGE_PUT_AUTH_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_PUT_FAILED',
      'GRAPHICAL_OBJECT_STORAGE_PUT_UNREACHABLE',
      'GRAPHICAL_PROTOCOL_ERROR',
      'GRAPHICAL_PROTOCOL_MISMATCH',
      'GRAPHICAL_PROTOCOL_UNSUPPORTED',
      'GRAPHICAL_RDP_INSECURE_SECURITY',
      'GRAPHICAL_RDP_INSECURE_TLS',
      'GRAPHICAL_RECORDING_DATA_INVALID',
      'GRAPHICAL_RECORDING_EXISTS',
      'GRAPHICAL_RECORDING_FINALIZED',
      'GRAPHICAL_RECORDING_ID_INVALID',
      'GRAPHICAL_RECORDING_INTEGRITY_ERROR',
      'GRAPHICAL_RECORDING_IN_PROGRESS',
      'GRAPHICAL_RECORDING_MANIFEST_INVALID',
      'GRAPHICAL_RECORDING_NOT_FOUND',
      'GRAPHICAL_RECORDING_NOT_READY',
      'GRAPHICAL_RECORDING_SCOPE_MISMATCH',
      'GRAPHICAL_RECORDING_STATE_INVALID',
      'GRAPHICAL_RECORDING_STORAGE_URI_MISMATCH',
      'GRAPHICAL_TENANT_INVALID',
      'GRAPHICAL_TICKET_ALREADY_CONSUMED',
      'GRAPHICAL_TICKET_EXPIRED',
      'GRAPHICAL_TICKET_INVALID',
      'GRAPHICAL_TICKET_SCOPE_MISMATCH',
      'GRAPHICAL_TTL_INVALID',
      'HOST_KEY_CHANGED',
      'HOST_KEY_REJECTED',
      'HOST_KEY_UNAPPROVED',
      'JIT_GRANT_ACCOUNT_MISMATCH',
      'JIT_GRANT_ACTION_MISMATCH',
      'JIT_GRANT_ASSET_MISMATCH',
      'JIT_GRANT_CLIENT_NOT_CONFIGURED',
      'JIT_GRANT_EXPIRED',
      'JIT_GRANT_NOT_ACTIVE:active',
      'JIT_GRANT_NOT_ACTIVE:expired',
      'JIT_GRANT_NOT_ACTIVE:revoked',
      'JIT_GRANT_NOT_ACTIVE:used',
      'JIT_GRANT_NOT_FOUND',
      'JIT_GRANT_PROTOCOL_MISMATCH',
      'JIT_GRANT_RESERVATION_CONFLICT',
      'JIT_GRANT_SUBJECT_MISMATCH',
      'JIT_GRANT_USAGE_EXHAUSTED',
      'K8S_COMMAND_DENIED',
      'K8S_CONNECT_FAILED',
      'K8S_CONNECT_TIMEOUT',
      'K8S_CONTAINER_FORBIDDEN',
      'K8S_CREDENTIAL_MISSING',
      'K8S_EXEC_REJECTED',
      'K8S_HTTPS_CA_REQUIRED',
      'K8S_INSECURE_TRANSPORT',
      'K8S_NAMESPACE_FORBIDDEN',
      'K8S_NAMESPACE_MISSING',
      'K8S_NAMESPACE_OVERREACH',
      'K8S_POD_REQUIRED',
      'K8S_TARGET_INCOMPLETE',
      'K8S_TLS_CA_INVALID',
      'K8S_TLS_CA_MISSING',
      'K8S_TLS_HANDSHAKE_FAILED',
      'K8S_TOKEN_REQUEST_FAILED',
      'KMS_AWS_SDK_UNAVAILABLE',
      'KMS_UNWRAP_DENIED',
      'KMS_UNWRAP_RESPONSE_INVALID',
      'KMS_WRAP_FAILED',
      'KMS_WRAP_RESPONSE_INVALID',
      'LOCAL_VAULT_ROTATION_REFUSED',
      'LOGIN_ACL_REJECTED',
      'LOGIN_ACL_REVIEW_REQUIRED',
      'LOGIN_ASSET_ACL_REJECTED',
      'LOGIN_ASSET_ACL_REVIEW_REQUIRED',
      'MFA_REQUIRED',
      'MISSING_ACTION',
      'NO_MATCHING_POLICY',
      'POLICY_CLIENT_NOT_CONFIGURED',
      'POLICY_DENY',
      'POLICY_EVALUATE_FAILED',
      'SECRET_DATA_KEY_INVALID',
      'SECRET_DATA_KEY_MISSING',
      'SECRET_DECRYPT_FAILED',
      'SECRET_NOT_FOUND',
      'SECRET_REVOKED',
      'SECRET_UNWRAP_APPROVAL_IDENTITY_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_REQUIRED',
      'SECRET_UNWRAP_APPROVAL_SCOPE_MISMATCH',
      'SESSION_NOT_CLOSABLE',
      'SESSION_NOT_FOUND',
      'SESSION_OWNER_MISMATCH',
      'SSH_ACCOUNT_GATHER_EXECUTOR_NOT_CONFIGURED',
      'SSH_ACCOUNT_REMOVE_EXECUTOR_NOT_CONFIGURED',
      'SSH_ALGORITHM_NEGOTIATION_FAILED',
      'SSH_AUTH_FAILED',
      'SSH_CLOSE_FAILED',
      'SSH_COMMAND_FAILED',
      'SSH_COMMAND_TIMEOUT',
      'SSH_CONNECT_FAILED',
      'SSH_CONNECT_TIMEOUT',
      'SSH_CREDENTIAL_MISSING',
      'SSH_HOST_KEY_REJECTED',
      'SSH_HOST_KEY_SCAN_FAILED',
      'SSH_HOST_KEY_SCAN_TIMEOUT',
      'SSH_INTERACTIVE_IO_FAILED',
      'SSH_INTERACTIVE_OPEN_FAILED',
      'SSH_INTERACTIVE_READ_TIMEOUT',
      'SSH_PRIVATE_KEY_INVALID',
      'SSH_PUBLIC_KEY_DERIVE_FAILED',
      'SSH_PUBLIC_KEY_INVALID',
      'SSH_PUSH_FAILED',
      'SSH_SFTP_DOWNLOAD_FAILED',
      'SSH_SFTP_OPEN_FAILED',
      'SSH_SFTP_TIMEOUT',
      'SSH_SFTP_UPLOAD_FAILED',
      'SSH_TRUSTED_HOST_KEY_MISSING',
      'SSH_VERIFY_PROBE_FAILED',
      'TENANT_MISMATCH',
      'UNKNOWN_RESOURCE',
      'UNKNOWN_SUBJECT',
      'UNSUPPORTED_KMS_WRAPPED_KEY',
      'VAULT_SECRET_ID_INVALID',
      'VAULT_SECRET_RESPONSE_INVALID',
      'VAULT_SECRET_UNAVAILABLE',
      'ZONE_GATEWAY_UNAVAILABLE'
    )
  ```
- 会话页面展示当前用户可见会话，并支持读取指定录制 ID 的命令时间线。
- 会话录制命令摘要会脱敏 token、password、secret、credential 等赋值文本。

## 通知渠道

设置页提供「通知渠道」「系统消息订阅」「站内信」三块。渠道管理需要 `webhooks:read` / `webhooks:write` 或 admin；订阅需要 `notifications:read` / `notifications:write` 或 admin；站内信只返回当前登录用户自己的消息。

- IM（钉钉 / 飞书 / Lark / 企微 / Slack）只允许官方 host；机器人凭据从 URL 剥离后加密保存，响应与页面不回显。
- 邮件 / 短信只走 HTTPS 网关 Bearer，不直连 SMTP。
- 通知规则不能绑定站内信渠道；站内信通过系统消息订阅并必须指定接收人。
- 投递失败进入 #t47 已有的重试 / dead-letter；错误不泄露 payload、token 或下游响应体。
- `notification_deliveries.last_error` 只保存 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED` 或异常类名。HTTP 状态码、下游正文、URL userinfo 和口令不写入该列，`GET /api/v1/notification-deliveries/` 返回这个字段。下面的语句不是迁移，执行前备份并把时间换成实际上线时刻。它幂等：白名单中的值不会被改写；已经写成 `LEGACY_DELIVERY_ERROR` 的行再次执行仍是同一个值。

  ```sql
  UPDATE notification_deliveries
  SET last_error = 'LEGACY_DELIVERY_ERROR'
  WHERE last_error IS NOT NULL
    AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
    AND last_error NOT IN (
      'WEBHOOK_DELIVERY_HTTP_FAILED',
      'WEBHOOK_DELIVERY_TRANSPORT_FAILED'
    )
  ```

配套 API 与错误码见 `docs/api-contract.md` 与 [通知渠道](notification-channels.md)。

## License / Edition

`GET /api/v1/admin/license-summary` 只允许 `admin` 读取当前 configured/effective edition、license status、启用能力和禁用能力。若已通过 `POST /api/v1/admin/license-config` 写入持久化配置，摘要优先读取 DB 中的激活配置；否则回退环境变量。

前端 Settings 页已提供最小 License lifecycle 表单，可选择 `community` / `enterprise`，以及 `hmac` / `ed25519` / `external-http` verifier，并提交 license key、signing secret 或公钥到 `POST /api/v1/admin/license-config`。`external-http` 模式只通过页面提交 opaque license key；HTTPS validation endpoint 和 service token 仍从环境读取，不通过页面提交或写入 DB。提交后页面只刷新脱敏 `LicenseSummary`，不会展示请求中的 license key、signing secret、公钥或原始 payload。

External license service evidence 固定在 `docs/site/fixtures/license-operations-evidence.json`。该 manifest 只要求记录 external validation endpoint owner、SLA / support window、timeout budget、fail-closed drill、key custody owner、rotation cadence 和 revocation process；不得记录 license key、signing secret、validation token、私钥或原始授权 payload。

每次成功写入 license 配置都会追加 `admin.license_config.updated` 审计事件，记录 configured/effective edition、license status、verifier、license key / signing material / public key 是否已配置以及启用 feature 列表。审计 metadata 不保存 license key、signing secret、公钥或原始 payload。

版本验签支持两种本地可审计模式和一种外部授权服务模式：

- `JANUSGATE_LICENSE_VERIFIER=hmac`：使用 `JANUSGATE_LICENSE_SIGNING_SECRET` 校验 HMAC-SHA256 license。
- `JANUSGATE_LICENSE_VERIFIER=ed25519`：使用 `JANUSGATE_LICENSE_PUBLIC_KEY` 校验离线 Ed25519 license，适合不在部署环境保存签名私钥的交付模式。
- `JANUSGATE_LICENSE_VERIFIER=external-http`：使用 `JANUSGATE_LICENSE_VALIDATION_URL` 调用外部 HTTPS 授权服务，只发送 opaque license key；`JANUSGATE_LICENSE_VALIDATION_TOKEN` 必须通过环境密钥注入，服务不可用或响应无效时 fail-closed 回退 community。

安全边界：

- 响应不返回 license key。
- 响应不返回 signing secret。
- 响应不返回 license public key。
- 响应不返回外部 validation token。
- 响应不返回原始 license payload。
- `JANUSGATE_EDITION=enterprise` 但 license 缺失、过期或签名无效时，effective edition fail-closed 回退到 `community`。
- `POST /api/v1/admin/license-config` 只返回脱敏 `LicenseSummary`，不回显请求中的 license key、signing secret、公钥或原始 payload。
- `admin.license_config.updated` 审计事件只记录脱敏布尔/状态摘要，不写入商业授权密钥材料。

## 审计与报表

- `audit_events.siem_delivery_error` 只保存 `SIEM_DELIVERY_FAILED` 或异常类名。hash chain 排除 `siem_delivery_*`，只改这一列不破坏 hash。下面的语句不是迁移，执行前备份并把时间换成实际上线时刻。它幂等：白名单中的值不会被改写；已经写成 `LEGACY_SIEM_DELIVERY_ERROR` 的行再次执行仍是同一个值。

  ```sql
  UPDATE audit_events
  SET siem_delivery_error = 'LEGACY_SIEM_DELIVERY_ERROR'
  WHERE siem_delivery_error IS NOT NULL
    AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
    AND siem_delivery_error NOT IN (
      'SIEM_DELIVERY_FAILED'
    )
  ```
- 审计日志页展示当前租户事件列表和报表摘要。操作日志、改密日志、作业日志仍是原来的三个标签，新到旧排列，空态为「还没有记录」。操作日志的资源显示为「资产 · 名称」或「账号 · 名称」（名称在写入时保存）；改密日志里，轮换的账号显示为「账号名 @ 资产名」，自助改密显示「登录密码」，方式是自助改密或轮换；作业日志的 Playbook 带名称，检查模式追加「（检查模式）」，临时命令显示「临时命令」。这三个标签没有过滤、导出或详情抽屉。
- 活动日志列出登录、登出和强制下线，按时间倒序分页，第一页是最新记录。登录失败的用户名后有灰字「（尝试）」，不是链接。结果列区分成功和失败，不显示失败原因，也不显示浏览器标识。
- 「登录会话」只列出本次进程在 Redis 里登记的登录，按签发时间倒序分页。页头说明会话缓存重启后列表会清空，历史要看活动日志。刷新会把同一 `sid` 的会话记录和租户索引续到新 refresh 的寿命。记录已经不在时，按这次刷新的用户和租户补上；没有 `sid` 的旧 refresh 第一次刷新也会补上。Redis 写失败时这次刷新不签发新令牌。管理员可以强制下线，包括自己的当前会话；下线后该 `sid` 的访问令牌和 refresh 立即失效。踢自己会回到登录页。非管理员看不到操作列。Redis 不可用时不能登录、不能列出或踢下线。Redis 丢数据后，已踢下线的标记也会消失，对方在令牌过期前可能恢复访问；这时以活动日志为准，必要时让用户重新登录并再次下线。经反向代理时，列表里的 IP 是代理地址。
- 「在线 PAM 会话」是资产连接会话，不是登录会话。接口仍是 `GET /api/v1/audits/online-sessions`。
- 资产创建、更新、删除，账号创建、更新，以及发起凭据轮换，会在业务提交成功后写入操作日志。账号更新只记录改了哪些字段，不记录字段值。审计写失败不会让已经成功的操作返回 500。
- 审计页「报表中心」可运行 `audit-summary` / `soc2-access` 模板，结果不含 metadata / message / resource_id / session_id。
- SOC2 合规报表导出只返回事件 ID、hash chain 边界、签名和 WORM 归档元数据，不返回原始 metadata、message、resource_id 或 session_id 明细。
- 正式 #t54 云签章配置 `COMPLIANCE_REPORT_SIGNER_PROVIDER=aws-kms`（AWS KMS MAC）。`external-hmac` / `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 仅开发边界，**不算**云 KMS 签章。篡改报表摘要后 `verify` 必须失败。
- 设置页提供用户偏好、资源标签、白名单系统配置和泄露密码库（只展示 SHA-256）。
- 本地密码历史：自助改密与管理员重置本地影子时拒绝复用当前或近 5 条；错误文案「不能使用最近用过的密码」；响应不回显 hash。

## 运维门禁

- 本地快速检查优先运行 `git diff --check`。
- 后端改动运行 `ruff check .`、`mypy app` 和 `pytest -q`。
- 前端改动运行 `npm run lint`、`npm run typecheck`、`npm test -- --run` 和 `npm run build`。
- 部署/Helm 改动运行 `docker compose config`、`helm lint deploy/helm/janusgate` 和相关 Phase 5 smoke 脚本。

## 截图证据

- Settings - License / Edition：确认 configured/effective edition、license status 和 feature 列表可见，且不泄露 license key。
- Settings - License lifecycle：确认保存 License 配置后只展示脱敏摘要，不回显 license key、signing secret 或公钥。
- Audits - SOC2 report export：确认报表摘要、下载动作和签名摘要可见，且不展示原始审计 metadata。
- Sessions - recording command timeline：确认录制命令时间线和脱敏输出可见，且不展示原始 secret。
- Tenancy - organization inventory：确认 Organization、Team、Project 和租户边界可见，且不出现跨租户或真实客户域名。
- Accounts - credential rotation custody：确认 Vault secret 引用、轮换记录和调度动作可见，且不出现凭据明文。
- SSH CA - trust bundle and certificates：确认 SSH CA、公钥 trust bundle 和 issued certificate 可见，且不出现 CA 私钥或 Vault 私钥引用。


## 登录申请与资产登录复核

控制台「审批流」可配置类型「登录申请」「资产登录复核」（同类型最多一启用，只绑用户）。登录 ACL / 资产登录 ACL 动作可选「复核」。登录页命中复核显示「登录待复核」并可「申请登录」；资产连接拦截显示「资产登录待复核」并可「申请资产登录复核」。通过后需在 8 小时内自行重新登录/重新连接（不代登代连）。「申请登录」与口令登录共用用户名和 IP 限额；被限流时显示「尝试过于频繁，请稍后再试」。

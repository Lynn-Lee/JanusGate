# 平台治理（#t79）

`#t79` 在现有审计报表之上补齐 JumpServer 平台治理的五个入口：资源标签、动态系统配置、用户偏好、泄露密码库、报表目录。全部查询走当前租户 `scoped_select()`，密钥类字段不得进入动态配置。

## 资源标签

- `GET/POST /api/v1/governance/labels/`
- `PATCH/DELETE /api/v1/governance/labels/{label_id}`
- `PUT /api/v1/governance/labels/{label_id}/assets`（资产绑定，旧接口，契约不变）
- `PUT /api/v1/governance/labels/{label_id}/bindings/{resource_type}`（E-5c 通用绑定）

权限：`assets:read` 可列表，`assets:write` 可创建/修改/删除/绑定。标签管理权限沿用 `assets:*`，不新增权限名、不改变受限角色与 `SYSTEM_ADMIN_PERMISSIONS`；绑定只授予「打标签」能力，**不改变对资源本身的操作权限**。

### 支持资源类型矩阵（E-5c）

| `resource_type` | 资源 | ID 类型 | 作用域校验 | 不存在/越界稳定码 |
|----|----|----|----|----|
| `asset` | 资产 | 整型 | 当前租户（`scoped_select(Asset)`） | `404 ASSET_NOT_FOUND` |
| `account` | 账号 | 整型 | 当前租户 + 组织/团队/项目作用域（`scoped_select(Account)`） | `404 ACCOUNT_NOT_FOUND` |
| `session` | 会话 | 字符串 | 当前租户（`scoped_select(SessionModel)`） | `404 SESSION_NOT_FOUND` |

`resource_type` 为固定白名单，未知类型一律 `400 LABEL_RESOURCE_TYPE_UNSUPPORTED`。非法 ID（asset/account 非数字、session 空/纯空白）`400 LABEL_RESOURCE_ID_INVALID`。跨租户、越界作用域与不存在统一同码 404，不泄露存在性。

### 绑定语义与响应

- 通用接口请求体 `{ "resource_ids": ["..."] }`，**按类型整体替换**该标签在该资源类型上的绑定集合：幂等、去重、稳定排序；空集合清空该类型绑定，不影响其它类型。asset/account 的 ID 规范化为十进制整数字符串，session 保留字符串（去首尾空白）。
- 每个资源须经 `scoped_select` 校验属于当前租户且对调用者作用域可见；混合合法与越界 ID 时整体 404，不落库部分绑定。
- `LabelResponse` 在保留 `asset_ids`（含义不变，仅资产整型 ID 升序）基础上新增统一 `bindings` 列表，元素为 `{ "resource_type", "resource_id" }`，按 `(resource_type, resource_id)` 稳定排序，覆盖全部已绑定类型。列表/创建/更新/绑定接口均返回该结构，前端/客户端可读。
- 旧 `PUT /labels/{label_id}/assets`（`{ "asset_ids": [int] }`）契约与行为保持不变，仅替换资产绑定；跨租户资产仍 `404 ASSET_NOT_FOUND`。
- 删除标签会一并清理**全部类型**的绑定（级联清理语义保持）。

**未做项**：不是全资源类型（仅 asset/account/session，见上表）；不做标签批量导入导出；绑定不写审计事件（与既有治理端点一致）。

## 动态系统配置

- `GET/PUT /api/v1/governance/settings`
- `GET /api/v1/governance/settings/revisions`

仅 `admin` 可读写。白名单键：

| 键 | 类型 | 默认 |
|----|------|------|
| `session_idle_timeout_minutes` | int 1–1440 | 30 |
| `password_min_length` | int 8–128 | 8 |
| `weak_password_check_enabled` | bool | true |
| `ui_timezone` | str | Asia/Singapore |

未知键与密钥类字段名（含 `secret` / `token` / `private` / `credential`）一律 `SETTING_KEY_NOT_ALLOWED`。变更写入 `tenant_setting_revisions`，只保存新旧 JSON 值。

`password_min_length` 是 overlay：只能把全局下限抬高，不能低于 `PASSWORD_MIN_LENGTH`。

## 用户偏好

- `GET/PUT /api/v1/governance/preferences`

登录用户只能读写自己的 `locale` / `page_size` / `theme` / `density` / `timezone`。同租户其他用户看不到。密度值为 `default` 或 `compact`，时区使用 IANA 标识。进入 `/workspace/profile?tab=preferences` 时加载个人偏好，变更同步到浏览器缓存和服务端。

## 泄露密码库

- `GET/POST /api/v1/governance/leak-passwords`
- `POST /api/v1/governance/leak-passwords/check`

只存 SHA-256，响应永不回显明文。内置 5 条常见复杂度口令哈希。创建用户与改密走 `AuthService`，命中内置或租户库时拒绝。`weak_password_check_enabled=false` 时跳过库比对，复杂度策略仍生效。

## 报表目录

- `GET/POST /api/v1/governance/reports`
- `POST /api/v1/governance/reports/run`

内置模板 `audit-summary` 与 `soc2-access`，复用 #t49 / #t54 汇总与合规导出。运行结果去掉 `metadata` / `message` / `resource_id` / `session_id`。内置模板与保存模板行为保持不变；自定义 SQL 报表见下节（E-5b）。

## 自定义 SQL 报表（E-5b）

租户级自定义只读 SQL 报表的定义/运行，安全边界是核心。权限沿用 `audit:read`（列表/运行）与 `audit:write`（创建/修改/删除），受限角色不扩权；全部经 `scoped_select` 租户隔离，跨租户/不存在统一 404 `REPORT_NOT_FOUND`。

- `GET /api/v1/governance/reports`：列表含内置模板、保存模板与自定义 SQL 报表（`template_key=custom-sql`，附 `sql_text`/`created_by`/`created_at`）。
- `POST /api/v1/governance/reports/sql`：创建（`audit:write`），名称租户唯一，重名 409 `SQL_REPORT_NAME_CONFLICT`。
- `PATCH /api/v1/governance/reports/{report_id}`：部分更新（`audit:write`），改 SQL 复校验；非 SQL 报表 400 `REPORT_NOT_SQL`。
- `DELETE /api/v1/governance/reports/{report_id}`：删除（`audit:write`）；非 SQL 报表 400 `REPORT_NOT_SQL`。
- `POST /api/v1/governance/reports/run`：以 `report_id` 运行；SQL 报表运行期复校验 stored SQL，结果 `{columns, rows, row_count, truncated}`。`template_key=custom-sql` 不能直接运行（400 `REPORT_TEMPLATE_UNKNOWN`）。

**保守只读 SQL 子集（v1，创建与运行两处校验，防绕过）**：仅允许单条只读 `SELECT [DISTINCT] 列 FROM 单表 [别名] [WHERE ...] [GROUP BY ...] [HAVING ...] [ORDER BY ...] [LIMIT n [OFFSET m]]`。**拒绝裸 `*` 与 `别名.*`/`表.*`**（会绕过逐表列白名单返回敏感列），仅 `COUNT(*)` 允许；输出列别名不得与敏感列同名。禁止 WITH/CTE、JOIN、子查询、UNION/INTERSECT/EXCEPT、多语句/分号、注释（`--`/`/* */`）、引号标识符、`SELECT INTO`、`FOR UPDATE/SHARE` 锁子句、DML/DDL/COPY/CALL/DO/EXPLAIN、事务与会话 SET。函数仅白名单聚合 `COUNT`/`SUM`/`MIN`/`MAX`/`AVG`（`COUNT(*)` 允许），其余函数调用一律拒绝；不支持 `COALESCE`/`LIKE`/`BETWEEN`/`OR`。字符串字面量内的冒号经转义处理，不会被当作绑定参数（唯一绑定参数为 `:tenant_id`）。

**白名单租户业务表与列**（全部带 `tenant_id`，逐表显式列白名单；敏感列与系统目录禁止）：

- `assets`：`id, tenant_id, name, address, asset_type, node_id, zone_id, platform_id, port, is_active, description, namespace, created_at, updated_at`（排除 `username/credential/server_ca/trusted_ssh_ca_id`）。
- `accounts`：`id, tenant_id, asset_id, protocol, organization_id, team_id, project_id, status, rotation_policy, use_token_request, token_ttl_seconds, template_id, verify_status, last_verify_at, credential_type, gateway_verify_status, last_gateway_verify_at, created_at, updated_at`（排除 `username/secret_id/last_verify_message_id/last_gateway_verify_message_id`）。
- `sessions`：`id, tenant_id, subject_id, asset_id, account_id, connector_id, protocol, status, client_ip, client_ip_source, created_at, updated_at, closed_at`（排除 `connection_token_id/connector_session_id/connection_url/workflow_request_id/jit_grant_id/failure_reason/audit_event_ids`）。
- `audit_events`：`id, tenant_id, actor_id, actor_username, event_type, category, action, resource_type, resource_id, session_id, severity, sequence_number, hash_algorithm, siem_delivery_status, siem_delivery_attempts, siem_next_retry_at, created_at`（排除 `message/event_metadata/previous_event_hash/event_hash/siem_delivery_error`）。

禁止 `pg_*`/`information_schema`/`sqlite_master` 等系统目录与任何未列出的表/列/标识符。

**租户强制**：WHERE 必须是顶层 AND 合取且包含显式 `tenant_id = :tenant_id`（列在左、绑定参数在右，表别名等价写法允许）。拒绝 OR 绕过、字面量覆盖（`tenant_id = 'x'`）、跨列比较、子查询；对 `tenant_id` 的任何非守卫谓词一律拒绝。参数经 DB API 绑定（`text(...).bindparams(tenant_id=...)`），禁止字符串拼接租户值。解析通过后从 AST 重新渲染规范化 SQL 再执行（纵深防御）。

**执行安全**：SQL 长度上限 4000 字符、选择列数上限 30、结果行数上限 1000（超出截断并置 `truncated=true`，`LIMIT` 字面量须在 1..1000）。PG 在只读事务中执行（`SET LOCAL transaction_read_only = on`）并设 `SET LOCAL statement_timeout = 5000`；sqlite 测试路径同样受校验与行数限制。执行错误只回稳定码，不回显 SQL 原文/DB 异常细节/业务数据：`SQL_REPORT_INVALID`（语法/白名单/长度，400）、`SQL_REPORT_FORBIDDEN`（租户强制失败/危险语句，400）、`SQL_REPORT_TIMEOUT`（statement_timeout 取消，504）、`SQL_REPORT_FAILED`（其余执行失败，400）。

**v1 限制（未做项）**：不支持多表 JOIN/复杂 CTE/UNION/子查询；无 DB 级 RLS（见[租户隔离 RLS 评估](tenant-isolation-rls.md)）；未做真实 PG 大表性能验收。迁移 `e5b1a2b3c4d5` 为 `report_definitions` 增可空 `sql_text` 列（不新增表）。

## 控制台

- 设置页提供资源标签（按资源类型查看/维护 asset/account/session 绑定，标签创建/编辑/删除）、系统配置、泄露密码库
- 审计页：报表中心、自定义 SQL 报表管理（按 `audit:read`/`audit:write` 显隐）

## 本地密码历史

本地口令（自助改密、管理员重置本地影子、创建用户时写入的 secret）保留最近 **5** 条 bcrypt 哈希。新口令不得与当前或历史命中（同算法 `verify_password`，**禁止**用泄露库 SHA-256 指纹替代）。命中时错误文案固定为「不能使用最近用过的密码」。API / UI / 导出永不回显历史或当前 `password_hash`。纯 IdP、无可用本地 hash 的账号不建历史、不因历史拦截；一旦 JanusGate 写入/重置本地影子则纳入。

不提供历史列表或可配置 N 的界面；不改默认最小长度；不覆盖 IdP 远端改密、强制过期或登录工单。

## 不做

更广资源类型标注已由 E-5c 落地（asset/account/session，见「资源标签」支持矩阵）；其余资源类型与标签批量导入导出仍不做。自定义 SQL 报表已由 E-5b 落地（保守只读子集，见上节）。

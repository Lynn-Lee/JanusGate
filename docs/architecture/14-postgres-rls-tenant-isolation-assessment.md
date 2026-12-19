# ADR-14：PostgreSQL RLS 租户隔离评估（E-4c）

- 状态：评估完成（Accepted as assessment；**本期不实施任何运行时/迁移改动**）
- 日期：2026-12-18
- 对齐基线：`dev` `f0845171e`（评估基线 `e4c0276d0` + 已提交整改改动 A-1~A-5、B-1~B-7、C-1~C-9、E-1、E-2a~E-2c、E-3a/E-3b、E-4a、E-4b）
- 来源：评估整改台账 E-4c（基线 Q-04/多租户，E-4 拆分）；roadmap §3.7
- 范围：仅评估与文档。不改代码语义、不新增迁移、不改 OpenAPI 契约。文中 SQL 均为**策略草案示例，不在仓库执行**。
- 配套文档站条目：`docs/site/tenant-isolation-rls.md`

## 1. 背景与问题

JanusGate 是多租户 PAM 平台。当前租户隔离完全依赖**应用层过滤**：查询构造时显式附加
`tenant_id` 谓词（`scoped_select` 或手写 `.where(...)`）。数据库层没有任何行级强制——
任何一处漏写过滤、任何一条绕过服务层的新查询路径，都会直接造成跨租户读写。
PostgreSQL Row-Level Security（RLS）可以把租户边界下沉到数据库，作为应用层过滤的
纵深防御兜底。本 ADR 盘点现状、给出策略草案与落地路线，并明确本期不实施。

## 2. 现状盘点（应用层租户隔离）

### 2.1 核心机制与证据

| 机制 | 实现 | 证据（文件:行号） |
|------|------|-------------------|
| `ActorScope` 作用域对象 | `user_id`/`tenant_id`/org/team/project ids/permissions 冻结 dataclass | `backend/app/tenancy/scope.py:20-27` |
| `actor_scope_from_user` | 从认证用户 dict 构造；`tenant_id` 缺失时回退 `"default"` | `backend/app/tenancy/scope.py:30-38`（回退在 33 行） |
| `scoped_select` | 单模型 SELECT 强制 `tenant_id == actor.tenant_id`；无 `tenant_id` 列的模型直接 `ValueError`（fail-closed） | `backend/app/tenancy/scope.py:41-74`（43-44、46 行） |
| `scope:tenant-wide` 显式权限（E-4b） | 持有该权限只跳过 org/team/project 维度过滤，**租户过滤仍然保留** | `backend/app/tenancy/scope.py:47-48`；`backend/app/rbac/permissions.py:18` |
| RBAC 维度豁免 | `RoleModel`/`RoleBindingModel`/`RoleObjectPermissionModel` 的 org/team/project 列是绑定 scope 不是行归属，豁免维度过滤（租户过滤仍在） | `backend/app/tenancy/scope.py:10-17、49-50` |
| 集中权限判定（E-4b） | `SYSTEM_ADMIN_PERMISSIONS` 46 项显式权限（含 `scope:tenant-wide`）；`admin` 仅作兼容标记 | `backend/app/rbac/permissions.py:22-71` |
| B-7 密钥租户隔离 | `secret_records.tenant_id`（NOT NULL、索引、默认 `default`）；`_require_tenant_id` 拒绝空租户；`unwrap` 强制 `tenant_id` 关键字参数；跨租户写入拒绝 | `backend/app/models/vault.py:14`；`backend/app/vault/provider.py:41-46、255-262、420-428` |
| Break-glass 租户核对 | 消费时核对 `record.tenant_id` 与 actor 租户（同样有 `or "default"` 回退） | `backend/app/vault/break_glass.py:152、188` |
| 审计链 per-tenant | `UNIQUE(tenant_id, sequence_number)` 数据库层防重；链查询按租户过滤 | `backend/app/models/audit.py:54`；`backend/app/api/audits/service_repository.py:55、60、71` |
| 会话存储手写过滤 | `SessionModel.tenant_id == tenant_id` 显式谓词（未走 `scoped_select`） | `backend/app/api/sessions/service_session_store.py:81` |
| 连接令牌（Redis/内存） | 令牌对象携带 `tenant_id` 字段，单次消费；**不在 PG 内，RLS 无法覆盖** | `backend/app/api/sessions/service_token_store.py:36、100` |
| 通知投递跨表 join | join 条件显式带 `tenant_id` 相等谓词 | `backend/app/services/notification_delivery_worker.py:163-172` |

使用面统计（当前工作区实测）：

- `scoped_select` 引用：24 个文件、117 处（`grep -rn "scoped_select" backend/app --include='*.py'`）。
- 手写 `tenant_id ==` 过滤：184 行（`grep -rn "tenant_id ==" backend/app --include='*.py' | wc -l`）。
  两套口径并存，过滤是否附加完全依赖每个查询作者自觉。
- 运行时原始 SQL 仅健康检查 `SELECT 1`（`backend/app/main.py:169`）与部分索引的方言
  `text()` 片段（`backend/app/models/asset_tree.py:31-32`）；无绕过 ORM 的业务裸 SQL。

### 2.2 数据库表清单（模型元数据实测）

以 `app.core.database.Base.metadata` 实测（锁定环境导入全部模型枚举）：
**共 81 张表；73 张带 `tenant_id`，8 张不带**（E-4c 评估时实测 80/72/8；E-5a 新增
`notification_templates` 后为 81/73/8，本清单已同步）。73 张带 `tenant_id` 的表全部为
`String(64) NOT NULL` 且带索引（无 nullable、无缺索引者，脚本实测）。
迁移链与模型一致性由 `scripts/check-migrations.sh` 门禁保证（sqlite 默认路径 +
可选真实 PG 路径），唯一 head `e5a1a2b3c4d5`、48 versions（E-4c 评估时为
`c6v1a2b3c4d5`/47 versions；E-5a 模板迁移接在 c6v1 后）。

**带 `tenant_id` 的 73 张表**（按字母序）：

```
account_backups, account_risks, account_templates, accounts,
approval_policies, approval_rules, asset_favorites, asset_host_keys,
asset_nodes, asset_permissions, assets, audit_chain_anchors, audit_events,
automation_job_runs, cas_providers, command_filter_acls, command_groups,
connect_method_acls, connector_enrollment_tokens, connectors,
credential_rotations, data_masking_rules, endpoint_rules, endpoints,
graphical_session_leases, in_app_messages, jit_grants, job_executions,
job_playbooks, job_variables, jobs, leak_passwords, login_acls,
login_asset_acls, notification_deliveries, notification_rules,
notification_templates, oauth2_providers, oidc_providers, organizations, passkey_credentials,
projects, radius_providers, report_definitions, resource_label_bindings,
resource_labels, role_bindings, role_object_permissions, roles,
saml_providers, secret_records, security_key_credentials,
session_command_events, session_join_records, session_recordings,
session_shares, sessions, ssh_certificate_authorities, ssh_certificates,
system_message_subscriptions, teams, tenant_setting_revisions,
tenant_settings, ticket_flows, ticket_steps, user_group_memberships,
user_groups, user_preferences, users, webhook_endpoints,
workflow_requests, zone_gateways, zones
```

**不带 `tenant_id` 的 8 张表**（逐张分类与证据）：

| 表 | 分类 | 处理方式 | 证据 |
|----|------|----------|------|
| `platforms` | 全局共享目录（连接平台定义） | 跨租户只读共享，无行归属 | `backend/app/models/asset.py:14` |
| `protocols` | 全局共享目录（协议定义） | 同上 | `backend/app/models/protocol.py:16` |
| `platform_protocols` | 全局共享关联（平台↔协议） | 同上 | `backend/app/models/protocol.py:34` |
| `license_configurations` | 全局部署配置（License） | 部署级单例，平台管理员维护 | `backend/app/models/admin.py:11` |
| `tenants` | 租户目录本身 | `id` 即 tenant_id 字符串，是隔离的根 | `backend/app/models/tenancy.py:80` |
| `api_keys` | 用户子表 | 经 `user_id` FK 归属 `users`（users 带 tenant_id），租户边界间接传递 | `backend/app/models/user.py:56`（FK 在 62 行） |
| `password_history` | 用户子表 | 同上，`user_id` FK CASCADE | `backend/app/models/user.py:75`（FK 在 79 行） |
| `automation_job_audit_keys` | worker 旁路去重键 | `UNIQUE(message_id, status)` 全局去重，无租户语义 | `backend/app/models/automation.py:39` |

另有 Alembic 自维护的 `alembic_version`（不在模型元数据内）。

### 2.3 应用层隔离的短板（RLS 的动机）

1. **过滤是 opt-in 的**：`scoped_select` 只覆盖构造它的查询；184 处手写过滤口径不一，
   新增查询漏写过滤即跨租户泄露，数据库不兜底。
2. **只保护 SELECT，不保护写**：`scoped_select` 是 SELECT 构造器；INSERT/UPDATE/DELETE
   的租户归属完全靠服务层代码，没有 `WITH CHECK` 等价物。
3. **后台 worker/CLI 天然跨租户**：worker 直接用 `AsyncSessionLocal`
   （`backend/app/worker/assembly.py:14、108`），无租户上下文；
   `automation_worker` 按 `message_id` 查 `JobExecution` 不带租户谓词
   （`backend/app/services/automation_worker.py:658、1182`）；
   SIEM outbox worker 跨租户扫描 `AuditEventModel`
   （`backend/app/services/audit_siem_delivery_worker.py:95`）。
   这些是**设计上的跨租户路径**，RLS 落地时必须显式授权（见 §3.2、§4.6）。
4. **`"default"` 租户回退是 fail-open 隐患**：`actor_scope_from_user` 与 break-glass
   在 actor 缺租户时回退 `"default"`（`scope.py:33`、`break_glass.py:152、188`），
   配置/数据异常时可能把请求归入默认租户而非拒绝。
5. **Redis/内存态不在 PG 边界内**：连接令牌、登录会话、限流计数在 Redis
   （`service_token_store.py`），RLS 不覆盖，需另行评审。
6. **join/子查询不自动带租户**：`scoped_select` 是单模型构造器；跨表 join 需手写
   租户相等谓词（通知投递做对了，但无机制保证其他 join 也做对）。
7. **全局表与用户子表无列级边界**：§2.2 的 8 张表要么共享、要么靠 FK 间接归属，
   应用层没有统一强制点。

## 3. PostgreSQL RLS 对照与策略草案

以下机制事实核对 PostgreSQL 16 官方文档（`sql-createpolicy`、`ddl-rowsecurity`、
`sql-altertable`、`role-attributes`、`functions-admin`、`runtime-config-custom`）。
项目 CI/Compose 钉扎 `postgres:16-alpine`（`.github/workflows/ci.yml:36`、
`deploy/README.md:87`），满足 RLS 全部特性要求（RLS 自 PG 9.5 引入）。

### 3.1 机制对照

| RLS 机制 | 语义 | 对本项目的意义 |
|----------|------|----------------|
| `ALTER TABLE … ENABLE ROW LEVEL SECURITY` | 开启后策略对普通角色生效 | 73 张租户表逐表开启 |
| `ALTER TABLE … FORCE ROW LEVEL SECURITY` | 表 owner 默认绕过 RLS；FORCE 后 owner 也受策略约束 | 若应用与迁移共用同一 DB 角色（当前 `DATABASE_URL` 单角色，`backend/app/core/config.py:49`），必须 FORCE 或拆角色，否则 RLS 形同虚设 |
| `USING (expr)` | 对已存在行的可见性谓词（SELECT/UPDATE/DELETE） | `tenant_id = current_setting('janusgate.tenant_id')` |
| `WITH CHECK (expr)` | 新写入/更新后行的合法性谓词（INSERT/UPDATE） | 补齐应用层缺失的写侧边界 |
| `AS PERMISSIVE / RESTRICTIVE` | permissive 策略间 OR，restrictive 与所有策略 AND | 租户边界建议 RESTRICTIVE，防未来误加 permissive 策略放大可见面 |
| `FOR SELECT/INSERT/UPDATE/DELETE/ALL`、`TO role` | 按命令与角色细分 | worker 专用角色可单独授策略 |
| superuser / `BYPASSRLS` 角色 | 永远绕过 RLS | 应用 DB 角色**不得**是 superuser/BYPASSRLS；运维旁路角色显式授予并审计 |
| 表 owner | 默认绕过（除非 FORCE） | 迁移角色与应用角色分离时天然形成「迁移 bypass、应用受限」 |
| `pg_dump` | 默认 `row_security=off` 导出全量；权限不足报错 | 备份/合规导出需用 owner/superuser/BYPASSRLS 角色（与 E-2b 备份演练衔接） |

### 3.2 连接上下文设计（事务边界与 fail-closed）

**会话变量**：自定义两段式 GUC `janusgate.tenant_id`（PG 接受任意两段式参数名作为
placeholder，无需扩展）。设置方式：

```sql
-- 事务内设置（is_local=true 等价 SET LOCAL，事务结束自动复位）
SELECT set_config('janusgate.tenant_id', :tenant_id, true);
```

**fail-closed 语义**：策略谓词用 `current_setting('janusgate.tenant_id')`
**不带 `missing_ok`**——未设置时抛错（拒绝查询），而不是 `missing_ok=true` 返回 NULL
静默空集。错误比静默空集更可观测；两者都不会泄露他租户行，但前者能在测试/灰期
暴露「忘记设置上下文」的路径。**禁止**给 GUC 设数据库级/角色级默认值
（`ALTER ROLE … SET`），否则缺失上下文会静默落到默认租户，重演 §2.3-4 的 fail-open。

**请求路径（AsyncSession）**：当前 `get_db`（`backend/app/core/database.py:74-80`）
只开会话不设租户。落地时需要在认证完成后、同一事务内注入：

- SQLAlchemy `AsyncSession` 是 autobegin：首条 SQL 才真正 BEGIN。`set_config(…, true)`
  必须与业务查询处于**同一事务**——在 session 事件钩子（如 `after_begin`）或请求
  中间件拿到已认证 actor 后执行；commit/rollback 后 GUC 复位，下一个事务必须重设。
- 读副本引擎（`ReadAsyncSessionLocal`，`database.py:61-66`）同样要注入；
  `pool_pre_ping`（`database.py:38`）的探活连接不携带租户上下文，探活 SQL 必须
  不触 RLS 表（现状 `SELECT 1` 满足）。
- 一个请求内多次 commit（如审计写入独立事务）意味着每次新事务都要重设 GUC，
  注入点必须挂在事务开始而非请求开始。

**worker/CLI/迁移/维护连接**：

| 路径 | 现状证据 | 落地草案 |
|------|----------|----------|
| automation worker | `worker/assembly.py:14、108` 直接用 `AsyncSessionLocal`；按 message_id 跨租户查（`automation_worker.py:658、1182`） | 作业消息已携带 `tenant_id`（`automation_worker.py:284、522`）：逐作业 `set_config` 进事务；确需跨租户的扫描用专用 bypass 角色 |
| SIEM outbox worker | 跨租户扫描审计事件（`audit_siem_delivery_worker.py:95`） | 专用 `janusgate_siem` BYPASSRLS 角色（最小表权限），或按租户分批 set_config |
| 通知投递 worker | join 已带租户谓词（`notification_delivery_worker.py:163-172`） | 逐投递 set_config 即可受 RLS 保护 |
| 保留清理 worker | `worker/retention_cleanup.py` 按表扫描 | 按租户迭代或 bypass 角色（E-2a 清理语义不变） |
| CLI `verify-audit-chain` | 已带 `--tenant-id`（`backend/app/cli/chain_verify.py:3、18-22`） | 直接映射为 set_config |
| CLI `create-admin` | `ensure_tenant` + 显式 tenant（`backend/app/cli/bootstrap.py:31、80`） | 同上 |
| CLI 字段轮换 | `backend/app/cli/field_rotation.py` | 按租户迭代 |
| Alembic 迁移 | 与运行时共用 `DATABASE_URL` | 迁移角色保留 owner（默认 bypass）或 FORCE 下用 `row_security=off` + superuser；DDL 本身不受行策略影响 |
| 备份/恢复 | E-2b `scripts/backup-restore-drill.sh` | `pg_dump` 用 owner/BYPASSRLS 角色（§3.1） |

### 3.3 每类表的策略草案（仅文档示例，不在仓库执行）

**A 类：直接 `tenant_id` 的 73 张表**（以 `assets` 为例，其余同构）：

```sql
ALTER TABLE assets ENABLE ROW LEVEL SECURITY;
ALTER TABLE assets FORCE ROW LEVEL SECURITY;  -- 若应用角色是 owner；拆角色后可省

CREATE POLICY tenant_isolation ON assets
    AS RESTRICTIVE
    FOR ALL
    TO janusgate_app
    USING (tenant_id = current_setting('janusgate.tenant_id'))
    WITH CHECK (tenant_id = current_setting('janusgate.tenant_id'));

COMMENT ON POLICY tenant_isolation ON assets IS
    'E-4c RLS：行租户必须等于事务 GUC janusgate.tenant_id；缺失即抛错（fail-closed）';
```

`USING` 与 `WITH CHECK` 同式，覆盖读与写。`secret_records`、`audit_events`、
`sessions` 等敏感表优先。审计链的 `UNIQUE(tenant_id, sequence_number)`
（`models/audit.py:54`）与 RLS 谓词兼容：唯一性本就按租户隔离。

**B 类：全局共享目录/配置（`platforms`、`protocols`、`platform_protocols`、
`license_configurations`）**：无行归属。两个选项：
（a）不开 RLS，维持全局只读共享 + 写权限收敛到平台管理员（现状语义，推荐起步）；
（b）开 RLS + `FOR SELECT USING (true)`、写策略 `TO janusgate_admin`，把「全局可见、
仅平台可写」也下沉数据库。`automation_job_audit_keys` 是 worker 去重键，
只对 bypass 角色开放，不进入应用角色可见面。

**C 类：用户子表（`api_keys`、`password_history`）**：无 `tenant_id` 列。两个选项：
（a）EXISTS 子查询策略（不改表结构、不新增迁移列）：

```sql
CREATE POLICY tenant_isolation ON api_keys
    AS RESTRICTIVE FOR ALL TO janusgate_app
    USING (EXISTS (SELECT 1 FROM users u
                   WHERE u.id = api_keys.user_id
                     AND u.tenant_id = current_setting('janusgate.tenant_id')))
    WITH CHECK (EXISTS (SELECT 1 FROM users u
                        WHERE u.id = api_keys.user_id
                          AND u.tenant_id = current_setting('janusgate.tenant_id')));
```

注意 `users` 自身受 RLS 约束时子查询会二次过滤（语义一致但执行计划需验证）；
（b）补 `tenant_id` 列 + 回填迁移（与 B-7 `secret_records` 同模式）——**需要新迁移，
留待决策**（§6）。`password_history` 同构。

**D 类：`tenants` 目录表**：`id` 即租户键：

```sql
CREATE POLICY tenant_self ON tenants
    AS RESTRICTIVE FOR SELECT TO janusgate_app
    USING (id = current_setting('janusgate.tenant_id'));
-- 创建/改名租户走 tenancy:write 管理路径，用 bypass 角色或专用策略
```

### 3.4 命名与注释规范（草案）

- 策略名统一 `tenant_isolation`（子表/特例用语义后缀，如 `tenant_self`）。
- GUC 统一前缀 `janusgate.`；租户变量 `janusgate.tenant_id`。
- 角色命名：`janusgate_app`（NOBYPASSRLS、非 owner）、`janusgate_migrate`（owner）、
  `janusgate_worker`（按表最小权限 + 视决策授予 BYPASSRLS）。
- 每条策略带 `COMMENT ON POLICY`，写明语义与 fail-closed 约定。
- 迁移文件内 RLS DDL 用方言守卫（PG-only），与 GIN 索引守卫同模式（§4.1）。

## 4. 兼容与落地风险

### 4.1 迁移链与 sqlite 测试兼容

- 当前唯一 head `e5a1a2b3c4d5`、48 versions（实测 `alembic heads` 与
  `ls backend/alembic/versions | wc -l`；E-4c 评估时为 `c6v1a2b3c4d5`/47）。
  **E-4c 本期不新增迁移**；E-5a 已新增模板迁移 `e5a1a2b3c4d5`（非 RLS 实施）。
  实施期 RLS DDL 需要新 revision，届时唯一 head 与所有 head/版本数断言、
  `scripts/check-migrations.sh` 须同步更新。
- SQLite 无 RLS。现有迁移链已有方言守卫先例：PG 专有 GIN 表达式索引
  `ix_session_command_events_search_vector` 在 `backend/alembic/env.py:37-72` 按
  `dialect.name == "postgresql"` 守卫，sqlite 路径不创建、比对不受影响。RLS DDL
  沿用同模式：`if context.get_bind().dialect.name == "postgresql": op.execute(...)`。
- 测试策略：应用层隔离测试继续跑 sqlite（RLS 不存在，验证的是应用过滤不回归）；
  RLS 本身的测试矩阵必须是 PG-only——复用 C-2 真库门禁通道
  （`JANUSGATE_PG_MIGRATION_URL`/`JANUSGATE_REQUIRE_REAL_SERVICES`，
  `scripts/check-migrations.sh`），新增「设置/缺失 GUC × 读/写 × 各角色」用例，
  sqlite 下按方言标记 skip 而非静默通过。
- `alembic check` 的 autogenerate 比对不感知 policy（RLS 策略不是表结构），
  模型侧无需声明；但 downgrade 必须 `DROP POLICY` + `NO FORCE` + `DISABLE RLS`
  完整可逆，纳入迁移门禁的 downgrade base 校验。

### 4.2 PG 版本与连接池 / PgBouncer

- PG16 钉扎（`ci.yml:36`）满足全部所需特性；RLS 最低 9.5，`current_setting`
  `missing_ok` 参数 9.6+（本草案不用 missing_ok，无额外版本要求）。
- 当前 SQLAlchemy 内建池：`pool_size=20`、`max_overflow=10`、`pool_pre_ping=True`
  （`config.py:51-52`、`database.py:38`）。`SET LOCAL`/`set_config(…, true)` 事务结束
  自动复位，连接归还池后无残留——**这是比会话级 `SET` 安全的根本原因**。
- 若引入 PgBouncer **transaction pooling**：会话级 `SET`（is_local=false）会跨客户端
  串租户，绝对禁止；`SET LOCAL` 在事务内安全，但要求「设置 GUC 与业务 SQL 同一事务」
  的注入点设计（§3.2）在 transaction pooling 下依然成立。session pooling 无此风险但
  连接复用率低。是否引入 PgBouncer 本身是待决策项（§6）。
- 读副本：RLS 策略随 WAL 物理复制到副本，副本上 GUC 注入逻辑必须与主库一致；
  逻辑复制/订阅场景需另行评估（当前无逻辑复制）。

### 4.3 迁移 / 备份恢复 / 只读副本 / 运维排障

- 迁移角色若与应用角色分离，迁移天然 bypass（owner）；若共用角色 + FORCE，
  迁移 DDL 不受行策略影响，但迁移中的数据回填 DML 需要设置 GUC 或临时
  `SET row_security = off`（仅 superuser/表 owner 可用）。
- `pg_dump` 默认 `row_security=off`：备份角色权限不足会直接报错（fail-closed，
  可接受）；E-2b 备份恢复演练脚本需登记所用角色。恢复后策略随 schema 一起恢复，
  恢复验证清单应加「RLS 策略存在性 + 缺失 GUC 拒绝」两项。
- 运维排障：psql 直连查数据必须显式 `SET janusgate.tenant_id` 或用 bypass 角色；
  runbook 需写明，否则「查不到行」会成为高频误报。`row_security` GUC 与
  `pg_policies` 视图是排障入口。

### 4.4 性能与索引影响

- 73 张租户表的 `tenant_id` 全部已有索引（§2.2 实测），策略谓词
  `tenant_id = current_setting(…)` 可走既有索引，无需新增索引。
- `current_setting` 是 stable 函数，规划器按常量折叠处理，但自定义 GUC 的选择率
  估计缺省——大表上可能出现计划偏差；实施期需对核心查询（会话列表、审计分页、
  账号列表）做 `EXPLAIN` 基线对比。
- C 类 EXISTS 子查询策略在 `api_keys`/`password_history` 上引入对 `users` 的
  半连接，`users.id` 主键可支撑；仍需实测。
- 租户级分区（E-2a 已列遗留的 PG 分区迁移）与 RLS 正交但相互影响：分区表策略
  需逐分区或父表统一，留待分区决策时一并评审，本期不承诺。
- 每事务一次 `set_config` 往返：可与首条业务 SQL 合并（`SELECT set_config(…)`
  与查询同批）或挂在 `after_begin` 事件，额外开销一次 round-trip/事务，
  高 QPS 场景需压测确认（Phase 5 压测脚本可复用）。

### 4.5 回滚与灰度

- **PG RLS 没有原生「只记录不阻断」模式**。可行的影子/灰度路径：
  1. **影子角色验证**：策略上线但应用角色暂授 BYPASSRLS（或暂不 FORCE），
     用无 bypass 的影子角色/影子连接池跑同一流量回放与测试矩阵，验证策略
     语义与计划；生产流量不受影响。
  2. **按表灰度**：先对低危表（如 `user_preferences`、`resource_labels`）启用
     强制，再核心表（`secret_records`、`sessions`、`audit_events`），最后全量。
  3. **紧急回滚**：`ALTER TABLE … DISABLE ROW LEVEL SECURITY`（策略保留，
     秒级生效）或 `ALTER ROLE janusgate_app BYPASSRLS`（全局旁路，需审计）；
     完整回滚走迁移 downgrade（DROP POLICY）。
- 灰度开关不引入应用配置项（避免双口径漂移）：以 DB 角色属性/表级开关为准，
  应用代码不感知 RLS 是否生效。

### 4.6 与 Superuser / system_admin / scope:tenant-wide 的映射

- 应用层 `is_superuser`/`system_admin`（E-4b 显式 46 权限集合，
  `rbac/permissions.py:22-71`）是**应用语义**，与 PG superuser/BYPASSRLS 无关。
  应用 DB 角色必须 NOBYPASSRLS 且非 superuser；平台管理员的跨租户能力
  （如租户管理）走专用管理角色或按租户迭代，不映射为 DB 旁路。
- `scope:tenant-wide`（E-4b）语义是「本租户内跳过 org/team/project 维度」，
  **不是跨租户**（`scope.py:46-48` 租户过滤恒在）。RLS 与之完全对齐：
  GUC 只有一个租户值，tenant-wide 权限不改变 GUC。
- 真正跨租户的路径只有后台 worker/CLI/合规导出/备份（§3.2 表），逐一显式授权。

### 4.7 与审计链 / 合规导出 / worker 后台任务的交互

- 审计链 per-tenant 序号 + HMAC（C-3）不受 RLS 影响：链校验 CLI 已按
  `--tenant-id` 运行（`cli/chain_verify.py:3`），设置 GUC 后语义不变。
- SIEM outbox 跨租户扫描（`audit_siem_delivery_worker.py:95`）：bypass 角色
  或按租户分批；投递状态机（C-3/C-5）语义不变。
- 合规导出（C-5 生产护栏 aws-kms 签章）跨租户汇总：用 bypass 角色，
  导出范围由应用层权限决定，RLS 不放大也不缩小其授权。
- worker 的 `automation_job_audit_keys` 去重（`models/automation.py:39`）：
  全局表，仅 worker 角色可写，应用角色不可见（§3.3 B 类）。

## 5. 工作量估算与分阶段路线（估算，非承诺）

| 阶段 | 内容 | 估算 | 出口准则 |
|------|------|------|----------|
| P0 盘点门禁与连接上下文 | 表清单/过滤口径静态门禁（本 ADR 已起步）；GUC 注入点设计评审；请求/worker/CLI 事务边界盘点落文档；`"default"` 回退收敛决策 | 3~5 人日 | 注入点清单评审通过；fail-closed 语义定稿 |
| P1 核心租户表影子策略 | 新迁移（PG-only 方言守卫）：核心表 ENABLE + RESTRICTIVE 策略；影子角色/影子池验证；EXPLAIN 基线；downgrade 可逆 | 5~8 人日 | 影子矩阵全过；迁移门禁 sqlite+PG 双路径过；计划无显著回归 |
| P2 强制 RLS 与测试矩阵 | 应用角色 NOBYPASSRLS（或 FORCE）；73 表全量 + B/C/D 类策略；PG-only「GUC×命令×角色」测试矩阵接入 CI 真库门禁；worker/CLI 逐路径授权 | 8~12 人日 | 全量测试 + 真库 RLS 矩阵过；跨租户渗透用例（漏过滤/漏 GUC/写侧）全部被 DB 拒绝 |
| P3 运维与多租户现场验收 | runbook（psql 排障/备份角色/恢复验证）；PgBouncer 决策落地；压测；真实多租户现场灰度与回滚演练 | 5~8 人日 + 现场基础设施 | 现场灰度→强制→回滚演练通过；性能基线达标 |

合计约 21~33 人日（不含现场基础设施等待）。P0 可与后续 E 切片并行；
P1 起需要新迁移与 head 断言同步，属独立实施任务，**不在本期 E-4c 范围**。

## 6. 待决策事项清单（本期不做运行时/迁移改动）

1. **DB 角色拆分方案**：应用非 owner NOBYPASSRLS 角色 + 迁移 owner 角色，
   还是单角色 + FORCE？影响部署清单、Helm Secret、连接串与迁移门禁。
2. **GUC 缺失语义**：抛错（推荐）vs `missing_ok` NULL 空集；是否允许任何
   数据库级默认值（推荐禁止）。
3. **worker/CLI 跨租户授权**：专用 BYPASSRLS 角色（最小表权限）vs 按租户迭代
   set_config；SIEM/保留清理/合规导出逐一定口径。
4. **`api_keys`/`password_history` 边界**：EXISTS 子查询策略（零迁移）vs
   补 `tenant_id` 列 + 回填迁移（B-7 模式，需新 revision）。
5. **全局表是否开 RLS**（§3.3 B 类 a/b 选项）。
6. **PgBouncer 引入与 pooling 模式**（transaction pooling 下禁会话级 SET）。
7. **影子验证环境**：影子角色/影子池/流量回放的搭建方式与验收数据来源。
8. **灰度与紧急回滚开关**：表级 DISABLE vs 角色级 BYPASSRLS 的审批与审计流程。
9. **性能基线与分区联动**：EXPLAIN 基线范围；与 E-2a 遗留 PG 分区迁移的先后。
10. **实施期迁移 head 变更**：新 revision 编号、版本数断言（E-5a 已 47→48）与
    `check-migrations.sh` 同步、downgrade 可逆校验。
11. **`"default"` 租户回退收敛**：`scope.py:33`/`break_glass.py:152、188` 的
    fail-open 回退是否在 P0 改为显式拒绝（属运行时改动，需独立任务）。

## 7. 结论

- 应用层隔离已相当完整（`scoped_select` + 184 处手写过滤 + B-7 密钥强制 +
  审计链 per-tenant 唯一约束），但**无数据库层兜底**，写侧与 worker/CLI 路径
  依赖自觉，`"default"` 回退存在 fail-open 隐患。
- 81 张表中 73 张已具备 RLS 所需的 `tenant_id NOT NULL + 索引` 列条件，
  8 张无列表可按共享/子查询/租户根三类分别处理；**RLS 落地的数据模型障碍小**。
- 主要成本在连接上下文注入（事务边界、worker/CLI 授权）、sqlite/PG 双轨测试、
  灰度与运维配套；推荐 P0→P3 分阶段，影子验证先行、强制后置、秒级回滚兜底。
- **本期（E-4c）仅产出本评估与文档站条目、结构化门禁；不实施运行时/迁移改动。**
  实施与真实 PG 多租户现场验收留后续独立任务（§5、§6）。

## 8. 证据索引（复核命令）

- 表清单：锁定环境导入 `app.models` 后枚举 `Base.metadata.tables`（81/73/8，
  tenant_id 全 NOT NULL 全索引）；模型定义见 §2.2 各文件:行号。
- 迁移：`cd backend && alembic heads` → `e5a1a2b3c4d5 (head)`；
  `ls backend/alembic/versions/*.py | wc -l` → 48。
- 过滤口径：`grep -rn "scoped_select" backend/app --include='*.py'`（24 文件 117 处）；
  `grep -rn "tenant_id ==" backend/app --include='*.py' | wc -l`（184）。
- PG 机制：PostgreSQL 16 官方文档 `sql-createpolicy`/`ddl-rowsecurity`/
  `sql-altertable`/`role-attributes`/`functions-admin`/`runtime-config-custom`。
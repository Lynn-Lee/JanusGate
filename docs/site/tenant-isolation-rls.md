# 租户隔离与 PostgreSQL RLS 评估

本页面向运维与集成读者，摘要 E-4c 的 PostgreSQL Row-Level Security（RLS）评估结论。
完整评估/ADR（表清单、策略草案、风险与路线）见仓库
`docs/architecture/14-postgres-rls-tenant-isolation-assessment.md`。

**当前状态：仅评估，未实施。** JanusGate 的租户隔离目前由应用层过滤强制
（`scoped_select` 与显式 `tenant_id` 谓词），数据库层尚未启用 RLS；
E-4c 本身不新增迁移、不改 OpenAPI 契约（E-5a 的通知模板迁移属产品功能，不是 RLS 实施）。

## 现状要点

- 81 张模型表中 73 张带 `tenant_id`（全部 NOT NULL 且带索引），8 张不带
  （E-4c 评估时 80/72；E-5a 新增 `notification_templates` 后同步为 81/73）：
  全局共享目录（`platforms`、`protocols`、`platform_protocols`）、
  部署级 License 配置（`license_configurations`）、租户目录本身（`tenants`）、
  用户子表（`api_keys`、`password_history`，经 `user_id` 间接归属）、
  worker 去重键（`automation_job_audit_keys`）。
- 查询隔离入口是 `backend/app/tenancy/scope.py` 的 `scoped_select`：
  租户过滤恒在；E-4b 的显式权限 `scope:tenant-wide` 只跳过租户内的
  org/team/project 维度过滤，**不是跨租户**。
- 密钥（B-7）：`secret_records` 创建/读取/解包/轮换强制同租户，
  跨租户按 `SECRET_NOT_FOUND` 处理。
- 后台 worker/CLI 是设计上的跨租户路径（SIEM 投递、保留清理、审计链校验等），
  RLS 实施时需要逐路径显式授权。

## RLS 评估结论（摘要）

- 数据模型障碍小：73 张租户表已具备 RLS 谓词所需的列与索引；
  策略草案为 `USING`/`WITH CHECK` 同式
  `tenant_id = current_setting('janusgate.tenant_id')`（RESTRICTIVE）。
- 连接上下文用事务级 `set_config('janusgate.tenant_id', …, true)`
  （等价 `SET LOCAL`），事务结束自动复位，连接池归还无残留；
  缺失设置时抛错拒绝（fail-closed），禁止数据库级默认值。
- 应用 DB 角色不得是 superuser/BYPASSRLS；表 owner 默认绕过 RLS，
  需角色拆分或 `FORCE ROW LEVEL SECURITY`。
- SQLite 无 RLS：应用层测试继续 sqlite，RLS 测试矩阵走 PG-only 真库门禁；
  迁移 DDL 用方言守卫（与 GIN 索引同模式）。
- PgBouncer transaction pooling 下禁止会话级 `SET`，只允许事务内 `SET LOCAL`。
- PG RLS 无原生「只记录不阻断」模式：灰度用影子角色/按表启用，
  紧急回滚 `DISABLE ROW LEVEL SECURITY` 秒级生效。
- 分阶段路线 P0（盘点门禁与连接上下文）→ P1（核心表影子策略）→
  P2（强制 RLS 与测试矩阵）→ P3（运维与多租户现场验收），
  估算合计约 21~33 人日；实施需新迁移，属后续独立任务。

## 运维注意事项（评估期即适用）

- 应用层隔离依赖每个查询显式带租户过滤；新增查询/后台任务必须复用
  `scoped_select` 或显式 `tenant_id` 谓词，评审时按此检查。
- actor 缺租户时当前回退 `"default"` 租户（评估已标记为 fail-open 隐患，
  收敛属后续运行时任务）；排查「数据落到 default 租户」问题时先查认证快照。
- Redis 中的连接令牌/登录会话不在 PG 边界内，RLS 不覆盖；
  其租户字段随令牌对象传递（见 `docs/site/auth-security.md`）。
- 备份/导出角色与排障直连的 RLS 约定将在实施期 runbook 落地；
  当前备份恢复演练见 [操作 Runbook](runbooks.md)「备份与恢复演练（E-2b）」。

## 相关文档

- [RBAC 角色与权限](rbac.md)：E-4b admin 通配符收敛与 `scope:tenant-wide` 语义。
- [操作 Runbook](runbooks.md)：备份恢复演练与密钥处理。
- [认证安全](auth-security.md)：令牌存储与租户字段传递。
- ADR 全文：`docs/architecture/14-postgres-rls-tenant-isolation-assessment.md`
  （待决策事项清单见其第 6 节）。
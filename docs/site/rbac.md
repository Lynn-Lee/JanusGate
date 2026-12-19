# RBAC 角色与权限（#t63）

`#t63` 提供角色、绑定和对象级权限，查询按租户隔离。E-4b 起授权判定收敛为**显式权限名 + 集中判定**（`app/rbac/permissions.py`）：`admin` 不再是任何路由守卫的通配符，仅作为遗留角色与前端菜单的兼容标记保留。用户组目录见 `/api/v1/user-groups/`。`user_group` 绑定的有效 `group_ids` 由成员表解析（仅启用组）；JWT 中的 `group_ids` 声明不授予额外权限。控制台「设置 · 用户组」已接入；嵌套组与 LDAP 同步不做。

## 数据模型

- `roles`：角色定义，含 `scope_type`（`system` / `organization`）、全局权限 JSON 与菜单权限 JSON。
- `role_bindings`：将角色绑定到 `user` 或 `user_group` 主体，可带组织 scope。
- `role_object_permissions`：对象级权限，限定角色对特定 `organization` / `team` / `project` 资源的动作。

每个租户首次访问时自动种子四个内置角色：

| builtin_key | 名称 | 说明 |
|-------------|------|------|
| `system_admin` | 系统管理员 | 显式完整权限集合（覆盖全部受保护路由与作用域判定），另保留 `admin` 兼容标记 |
| `org_admin` | 组织管理员 | 组织范围内资产、账号、工单管理 |
| `auditor` | 审计员 | 审计只读 |
| `user` | 普通用户 | 默认 `assets:read` + `sessions:connect` |

内置角色不可修改或删除。

## 权限解析

`RbacResolver.resolve()` 合并用户与用户组绑定的角色权限：

- `system` scope 绑定全局生效。
- `organization` scope 绑定仅在用户组织上下文匹配时生效。
- 对象级权限按资源类型与当前用户的 org/team/project 上下文过滤。
- 无绑定时回退到普通用户默认权限。
- `is_superuser` 用户登录时自动绑定 `system_admin` 角色，承接历史超级用户迁移路径。

登录与 refresh token 签发时调用解析器，将 `permissions`、`menu_permissions`、`role_ids` 与权限版本 `perm_ver` 写入 JWT。

### admin 通配符收敛（E-4b）

- **集中判定**：所有端点/服务守卫改用 `app/rbac/permissions.py` 的 `has_permission` / `has_any_permission` / `require_permission_or_403` / `require_any_permission_or_403`，只认显式权限名（`domain:action`），错误口径仍为 `403 缺少权限: <perm>`。`core/deps.py:require_permission` 委托同一实现。
- **显式完整集合**：`SYSTEM_ADMIN_PERMISSIONS` 枚举 system_admin 的全部显式权限，覆盖所有受保护路由与作用域判定；内置 `system_admin` 角色按该集合种子。原仅 `admin` 可访问的路由改用专属显式权限（`governance:manage`、`users:manage`、`sessions:revoke`、`sessions:manage`、`security-keys:manage`、`auth-providers:manage`、`vault:break-glass`、`tenancy:write` 等），受限角色不持有这些权限。`license:manage` 已随 E-6b 商业授权下线从集合中移除。
- **兼容展开（仅边界）**：存量含 `admin` 的角色（含既有租户 `system_admin` 旧行与自定义角色）在 resolver 边界经 `expand_legacy_admin_permissions` 展开为显式完整集合并保留 `admin` 标记；历史 JWT 快照仅含 `admin` 且 `perm_ver` 一致时，在认证边界（`_jwt_user`）同样展开，旧令牌管理员不失权。`is_superuser` 语义保持全量能力。展开不新增迁移。
- **作用域**：`scoped_select` 改用显式 `scope:tenant-wide` 权限跳过 organization/team/project 维度过滤；system_admin 与 legacy 展开后含该权限，全租户作用域能力不变，受限角色仍按维度过滤。
- **受限角色不扩张**：`org_admin` / `auditor` / `user` 的权限集合收敛前后逐项一致，兼容展开只在含 `admin` 时命中，受限角色不获得任何额外权限。
- **前端兼容**：有效权限保留 `admin` 仅作 UI/兼容标记（前端菜单 `permissions.includes('admin')` 口径不变），后端任何授权判定都不再以其作通配。
- **门禁**：`tests/rbac/test_admin_wildcard_convergence.py` 做 AST 静态扫描（app 内除集中常量定义外无裸 `admin` 字面量）、system_admin 集合覆盖全部守卫权限、受限角色非扩张、legacy 展开与路由矩阵；`test_docs_site.py` / `test_ci_deploy_gates.py` 增结构化门禁并反向注入验证。

C-7 起 `GET /api/v1/auth/me` 也返回 `menu_permissions`（与 JWT 同口径：版本一致用快照，不一致或缺菜单声明实时重解析；API Key 路径同样返回）。控制台按菜单键过滤导航并守卫路由，映射与边界见[认证安全](auth-security.md)「菜单权限收敛」。菜单隐藏不是 API 安全边界，接口仍按权限强制校验。

### 权限即时生效（B-3）

- 每用户权限版本存 `users.permissions_version`（迁移 `b3v1a2b3c4d5`，存量行从 0 开始）。角色绑定增删、角色权限/菜单变更、对象权限新增、用户组成员/启用/角色/删除变更，以及补挂内置角色绑定，都在同一事务内为受影响用户原子递增版本；事务回滚时一起回滚。
- JWT 认证时比对 `perm_ver` 与用户行版本：一致沿用签发快照；不一致（含缺失声明的旧令牌）服务端实时重解析，授予/收回下一次请求即生效，不返回 401、不触发前端刷新。
- 不依赖 Redis 缓存；多副本一致性由数据库保证，只读副本场景受复制延迟约束。直接改数据库须手动递增受影响用户的版本（SQL 见[管理员手册](admin.md)「权限即时生效」）。

### 组织切换（E-5d）

E-5d 在既有轻量归属模型上支持**当前租户内**组织切换，不新增成员表，不改既有资产授权与租户隔离语义。

- **可访问组织集合**：仅当前租户内 `status=active` 的组织。普通用户可访问集合 = 用户归属 `users.organization_id`（同租户、存在且 active）∪ 适用组织范围角色绑定（`role_bindings.scope_type='organization'` 且 `organization_id` 非空，主体为本人或**启用**用户组，角色存在于当前租户）对应的 active 组织。`is_superuser` 或内置 `system_admin` 角色的系统范围有效绑定（含启用用户组）→ 当前租户**全部** active 组织。跨租户组织永不可见；禁用/不存在组织不出现；不用 legacy `admin` 通配或其它角色推定全组织可见。
- **有效激活组织**：新增 `users.active_organization_id`（nullable `String(64)`，迁移 `e5d1a2b3c4d5`）。解析顺序：存储值（仍可访问且 active）→ 用户归属组织（可访问）→ `null`。存储值失效（绑定撤销、组织停用等）必须回退到仍可访问的归属组织或 `null`，不得沿用旧组织上下文/权限。写入（切换）时校验目标属当前租户、active 且可访问。
- **权限解析接入激活组织**：登录/refresh 的 `_token_data_for_user`、`_jwt_user` 的 B-3 重解析、`_api_key_user`、`GET /rbac/effective` 统一传入激活组织上下文（`organization_ids=(X,)` 与过滤后的 team/project）。组织范围角色绑定仅匹配激活组织时生效；对象权限按激活组织/团队/项目过滤；切换不获得超出用户在该组织的权限。E-4b 显式权限集合与受限角色不扩张，不引入 admin 通配。
- **数据作用域**：激活组织=X 时请求作用域 `organization_id=X`；用户 `team_id/project_id` 仅保留属于 X 且同租户的记录，否则丢弃防跨组织泄漏。数据作用域仅覆盖含 `organization_id/team_id/project_id` 列的数据模型（如 `Account`）；`Asset` 等无组织列模型维持租户级。无任何可访问组织且无激活组织的用户保持既有作用域行为（本切片不收紧）。
- **超级管理员租户级语义**：`scope:tenant-wide` 显式权限（superuser/system_admin，E-4b）保持租户级数据可见性不变，不因切换收窄；但组织范围角色绑定与对象权限仍按激活组织过滤。
- **JWT 与 API Key 语义**：不信任 JWT 中的组织声明，每次认证从 DB 读取有效激活组织。切换在同一事务递增 `users.permissions_version`（复用 `bump_permissions_version`），旧 JWT 下一次请求实时重解析新组织权限（不 401、不沿用旧快照）；refresh 重签新上下文。存在激活组织时认证边界总是按当前组织上下文重解析；此外 JWT 携带签发时的组织快照标记 `org_ctx`（**仅作一致性比较，绝不作为授权依据**），认证边界比对 `org_ctx` 与 DB 有效激活组织，缺声明（升级前旧令牌）或不一致（含组织停用/绑定撤销使激活组织回退 `null`）即强制重解析，确保未必递增 `perm_ver` 的变更也不沿用旧组织权限。伪造/携带 JWT 组织声明（如 `organization_id`）不被采纳，权限与数据作用域仍按 DB 解析。API Key 每次请求实时解析并按当前激活组织生效，但**不能**调用切换接口（`current_login_user` 拒绝，403）。
- **轻量模型边界**：不做任意组织成员邀请/退出/成员管理；不支持跨租户组织切换。组织归属/绑定变更实时性依赖 DB 与 B-3 版本（只读副本复制延迟不变）。
- **接口**：`GET /tenancy/organizations/accessible`（任意已认证用户，读库）、`POST /tenancy/active-organization`（仅 JWT 登录会话，写库）；`GET /auth/me` 增 `active_organization_id` 与 `organizations`。契约与错误码见 [API 文档](api.md) 与 `docs/api-contract.md`。

## API

所有路径前缀 `/api/v1`：

- `GET /rbac/effective`：当前用户有效权限（任意登录用户可读，按激活组织解析）。
- `GET/POST/PATCH/DELETE /roles/`：角色管理（`rbac:read` / `rbac:manage`）。
- `GET/POST/DELETE /role-bindings/`：角色绑定管理。
- `POST /roles/{role_id}/object-permissions`：为自定义角色添加对象级权限。
- `GET /tenancy/organizations/accessible`：当前用户可访问组织与有效激活组织（E-5d，任意已认证用户）。
- `POST /tenancy/active-organization`：切换当前激活组织（E-5d，仅 JWT 登录会话）。

跨租户访问统一返回 404。授权按显式权限名判定，`admin` 仅作兼容标记，不再作为全局通配符（见上「admin 通配符收敛」）。

## 与资产授权的关系

`#t64` 的 `AssetPermission` 负责会话级资产连接授权；`#t63` RBAC 负责平台管理面与菜单可见性。二者独立判定，admin 不绕过资产授权。

## 验证

- 单元测试覆盖内置角色种子、组织 scope、用户组绑定、对象级权限解析。
- API 测试覆盖 CRUD、内置角色不可变、跨租户 404。
- 登录集成测试验证 JWT 中 RBAC 权限字段。
- B-3 测试（`tests/test_permission_version.py`）覆盖版本签发、授予/收回即时生效、用户组各变更路径、refresh 携带新版本、旧令牌/非法版本重解析、Redis 故障 fail-closed、API Key 实时解析回归与同事务原子性。
- E-5d 测试（`tests/test_e5d_organization_switch.py`）覆盖可访问集合（归属/组织绑定/启用与停用组/system_admin 与 superuser 全组织/跨租户不可见/禁用排除/普通角色不越权）、切换统一 404、激活组织持久化与失效回退、perm_ver 递增与旧 JWT 即时重解析、refresh 新上下文、API Key 实时激活组织且不能切换、组织绑定与对象权限仅激活组织生效、team/project 跨组织过滤、无激活组织兼容、审计稳定类型与无敏感 metadata、`/auth/me` 与 `/rbac/effective`、数据查询按激活组织过滤。

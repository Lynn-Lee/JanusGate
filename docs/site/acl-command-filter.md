# 命令过滤 ACL（#t65）

#t65 落地 ACL 访问控制体系的首个派生类型——**命令过滤 ACL**，以及其引用的**命令组**。判定统一由 `backend/app/policy/decision.py` 的 `PolicyDecisionService.evaluate_command` 承担，**不在连接器或路由旁路**（#t65 约束）。本切片同时确立所有 ACL 共享的 BaseACL 语义（优先级 + 动作 + 复核人）；数据脱敏规则与登录 / 资产登录 / 连接方式 overlay ACL 已复用同一判定入口。

## 数据模型（`backend/app/models/acl.py`）

- **`CommandGroupModel`（`command_groups` 表）**：一组字面命令或正则。
  - `match_type`：`command`（按**词边界**匹配字面命令名，B-4 起不区分大小写）或 `regex`（按正则 `search` 部分匹配）。
  - `patterns_json`：JSON 字符串数组，存字面命令或正则模式。
- **`CommandFilterAclModel`（`command_filter_acls` 表）**：BaseACL + 选择器 + 命令组引用。
  - `priority`：**1-100，小者优先**（BaseACL 语义）；判定按其升序取首个命中者。
  - `action`：`reject` / `accept` / `review` / `warning` / `notice` / `notify_and_warn`（`face_verify`/`face_online` 不做；`change_secret` 属账号类 ACL，不在命令过滤范围）。
  - `reviewer_subject_ids_json`：`review` 动作的复核人主体 ID。
  - `subject_ids_json` / `asset_ids_json` / `account_ids_json`：作用对象选择器，`"*"` 通配。
  - `command_group_ids_json`：本 ACL 关联的命令组 ID。

迁移：`backend/alembic/versions/20260724_2346-b75f09654bda_add_command_filter_acl.py`（down_revision=`4b6380add4e5`），过 sqlite 一致性门禁（`scripts/check-migrations.sh`）。

## 定位：纵深防御，不是强安全边界（B-4 澄清）

命令过滤是叠加在**已授权会话**之上的**纵深防御**层，用于拦下常见高危误操作与明显恶意命令，**不是强安全边界**。交互式 shell 无法穷尽：别名、函数、脚本文件、编码（base64/hex/rot13）、动态构造（变量拼接、`eval` 间接层）、同形 Unicode 字符、编辑器内 `:!` 逃逸、交互式程序（vim/python REPL）内的二次执行等都可能绕过字符串级判定。真正的管控必须依赖：

- **资产授权与最小权限**（AssetPermission deny-by-default、账号最小权限、sudo 白名单在目标机配置）；
- **会话录制与审计**（命令时间线、图形录像、拒绝审计 `session.command.rejected`）；
- **审批与复核**（`command_review` 工单、JIT 授权、登录/资产登录复核）。

不要把「配置了命令过滤 ACL」当成「用户无法执行未列出的命令」的承诺。B-4 及两轮复审已修复字符串级判定的多类具体绕过（大小写/空白/引号转义/路径与赋值前缀/命令串联/子 shell 与花括号组管道上下文（含多段组逐段继承）/行续接/ANSI-C 引用（含 `sh -c` 内层）/`sh -c` 与 `eval`/base64 管道执行/通配符与动态命令名/DB 客户端内联多语句 SQL 与元命令（`\!`/`\i`/`--system`/`-f`）/块设备重定向不全/systemctl 子命令不一致/SQL 注释与 dollar-quoting 误拒/SQL 首词启发式误路由（已移除启发式，仅显式协议路由）），但上述别名、函数、脚本、编码、动态构造、同形 Unicode、编辑器逃逸、REPL 二次执行等残留绕过面依然存在——基线 S-03 属**部分收口**，不是完全收口。

## 判定语义（`evaluate_command`，B-4 加固）

命令过滤叠加在已授权会话之上（会话本身已由 `evaluate` 走 deny-by-default 授权）。B-4（基线 S-03）起判定分三步：

1. **规范化与逐段拆分**（`backend/app/policy/command_normalization.py`）：
   - NFKC 归一（全角→半角）、剔除零宽与控制字符、删除反斜杠续接对（`\`+换行，含 `\`+CRLF 与双引号内续接）；
   - 引号感知拆分 `;`、换行、`&&`、`||`、`|`、`&`，抽出子 shell `$()`、反引号、`(...)`、花括号组 `{ …; }`、进程替换 `<(...)` 的内容逐段判定；子 shell / 花括号组**继承外层管道上下文**（`cat x | (sh)`、`cat x | { sh; }` 的 `sh` 按管道接收输入判定）；`>&` / `&>` 是重定向不是分隔符；
   - ANSI-C 引用 `$'…'` 先解码（`\n` `\xNN` `\NNN` `\uNNNN` 等）再分词（`$'\x72\x6d'` 与 `rm` 同样识别），`$"…"` 按双引号处理；
   - 每段去引号/转义分词（含 `sh -c`/`eval` 内层脚本的 ANSI-C 引用解码），剥掉路径前缀（`/bin/rm`→`rm`）、环境变量赋值前缀（`FOO=bar rm`）、包装命令（`sudo`/`env`/`xargs`/`nohup`/`timeout`/`busybox` 等），`sh -c`/`bash -c`/`eval` 的脚本参数递归拆段；数据库客户端内联 SQL（`psql -c/--command`、`mysql -e/--execute`（含 `--execute='…'` 与附着短选项）、`sqlcmd -Q`、`sqlite3` 位置参数）**按 SQL 语句逐段判定多语句**；另拒绝 `psql` 元命令 `\!`（shell 转义，余下部分按 shell 判定）、`\i`/`\ir`/`\copy … program`、`mysql --system`（直接执行 shell）、`source`/`\.` 文件包含，以及 `psql -f/--file`、`sqlcmd -i`（执行内容未知的 SQL 文件，默认拒绝，白名单可解）；
   - **SQL 分支（仅显式协议路由）**：`context.protocol` 或 `resource.type` 为 postgresql/mysql/mariadb/sqlserver/oracle（含 `db_*` 会话模式）时，改按 SQL 语义拆分多语句——豁免行/块注释（含嵌套）、单双引号（含 `\'` 转义与 `''` 双写）、反引号标识符、dollar-quoting（`$$…$$`/`$tag$…$tag$`），不套 shell 引号规则，合法只读 SQL 不误拒；SQL 分支内首词非 SQL 关键词的混合语句仍按 shell 口径判定。**不做 SQL 首关键词启发式**：SSH/K8s 等 shell 路径始终走完整 shell 规范化与逐段判定，`select x | rm -rf /` 这类首词伪装不会绕过管道/替换/重定向分析；shell 路径上 SQL 样式的未闭合引号按解析失败 fail-closed；
   - **fail-closed**：空命令（`COMMAND_EMPTY`）、超长 >8192（`COMMAND_TOO_LONG`）、引号/括号/花括号/dollar-quoting/注释不配对、NUL、分词失败（`COMMAND_PARSE_FAILED`）、段数 >128 或嵌套 >8 层（含 `sh -c` 内层，`COMMAND_COMPLEXITY_LIMIT`）一律拒绝，不放行。这些 `reason_code` 会作为入库路径 403 的 `code` 返回，属对外契约，变更需同步文档与测试。
2. **逐段 ACL 判定**（原有语义保留）：按 `priority` 升序取**首个**「选择器匹配且该段命中其任一命令组」的 ACL：
   - `reject` → `deny`
   - `review` → `review`（响应带 `reviewer_subject_ids`；#t74 `command_review` 会开或复用复核工单，审批后的一次性放行 grant 优先于内置拒绝）
   - `accept` / `warning` / `notice` / `notify_and_warn` → `allow`，并带 `warn` / `notify` obligation
   - 字面命令组按词边界、**不区分大小写**匹配（`rm` 命中 `sudo RM -rf`，不误伤 `charmander`）；正则组对段的原始文本与去引号规范化文本做 `search`（大小写由配置者用 `(?i)` 控制）；非法正则安全跳过。
3. **高危默认拒绝**：**没有任何 ACL 命中的段**若属高危类别，默认拒绝（`COMMAND_HIGH_RISK_DEFAULT_DENY`）。高危类别（`command_normalization.py` 枚举）：删除/格式化/磁盘（`rm` `mkfs*` `dd` `fdisk` `mount` 等）、权限与账号凭据修改（`chmod` `chown` `passwd` `userdel` `visudo` 等）、关机重启（`shutdown` `reboot` `init 0/6` 等）、进程杀除（`kill` `killall` `pkill`）、远程下载/外联/横向移动（`curl` `wget` `nc` `socat` `ssh` `scp` 等）、提权（`sudo` `su` `pkexec` `chroot` `nsenter`）、包管理（`apt` `yum` `pip` `npm` 等）、防火墙（`iptables` `nft` `ufw` 等）、内核模块（`insmod` `modprobe` `kexec`）、动态执行（`eval`、解释器 `-c`/管道接收输入/脚本文件、`awk system()`、`tar --to-command`、动态命令名 `$(…)`/`${VAR}`/通配符命令）、凭据文件读取（`/etc/shadow`、`~/.ssh/id_*` 私钥、`.aws/credentials`、`.kube/config` 等）、参数敏感命令（`systemctl stop/restart/reload/reload-or-restart/try-restart/kill/enable/edit/disable/mask` 等、`service … stop/restart/force-reload`、`sysctl -w`、`crontab -r`、`ip link set`、`setenforce 0`、`history -c` 等）、SQL 高危（`DROP`/`TRUNCATE`/`DELETE`/`GRANT`/`REVOKE`/`KILL`/无 `WHERE` 的 `UPDATE`/`EXPLAIN ANALYZE` 包危险语句/`COPY … PROGRAM`/`xp_cmdshell`/`pg_read_file` 等）、fork bomb 与重定向写块设备（`>`/`>>`/`>&`/`&>` 到 `/dev/sd*`、`nvme`、`hd*`、`vd*`、`xvd`、`disk*`、`mem`、`kmem`、`kcore`、`loop*`、`dm-*`、`md*`、`mapper/*`、`rdisk*`、`sr*`、`nbd*`、`zram*`）。
   - **白名单出口**：显式 `accept` ACL（或审批 grant）覆盖内置拒绝；`warning`/`notice` 等也是显式策略放行。其余非高危命令无 ACL 命中仍默认放行（`COMMAND_ACCEPTED_BY_DEFAULT`），保持可运维。
   - **段间聚合**：任一段 deny 即整体 deny；其次任一段 review 即 review；否则 allow（合并各段 `warn`/`notify` obligation）。`ls; rm -rf /` 不会因为 `ls` 被 accept ACL 命中而放行 `rm` 段。
- 选择器不匹配或命令不在其命令组内的 ACL 让位给下一优先级。
- `subject.tenant_id` 与 `resource.tenant_id` 不一致直接 `deny`（`TENANT_MISMATCH`）。
- 每次判定产出 `explain_trace`（逐段、逐 ACL 记录 matched / selector_not_matched / command_not_in_groups / high_risk_default_deny），随判定响应返回供调用方排查；**不落审计**——拒绝审计只存 `command_sha256`、`reason_code`、`effect`、`policy_audit_event_id` 等元数据，不含明文命令与 explain_trace。

## 输入 / 输出契约（`backend/app/policy/schemas.py`）

- 输入 `CommandDecisionRequest`：`subject`、`resource`（资产）、`account_id`、`command`、`context`。
- 输出 `CommandDecisionResponse`：`effect`（`allow`/`deny`/`review`）、`action`（命中 ACL 原始动作，无命中为 `accept`）、`reason_code`、`matched_acl_id`、`matched_command_group_id`、`reviewer_subject_ids`、`obligations`、`explain_trace`、`audit_event_id`。

## 持久化加载（租户 scope）

`backend/app/policy/repository.py` 的 `AclRepository` 把命令过滤 ACL、命令组、数据脱敏规则从数据库按租户加载，`build_tenant_policy_service(session, actor_scope)` 装配出一个已加载对应租户规则、可直接 `evaluate_command` / `mask` 的 `PolicyDecisionService`。

- **强制走 scope helper**：所有加载查询经 `app/tenancy/scope.py` 的 `scoped_select`（落实 #t64「授权查询强制走 scope helper」、关闭 P2#9）。ACL 模型只带 `tenant_id`、不带 org/team/project 列，故 `scoped_select` 对其只施加租户过滤——正是「装载某租户全量 ACL 供判定」所需，不会被调用者的 org/team 子范围误缩小。
- 仅加载 `is_active` 记录；失活 ACL / 命令组不参与判定。

## 已知边界

- 管理 CRUD：命令过滤 ACL 与数据脱敏规则见本页与[数据脱敏规则](acl-data-masking.md)；登录 / 资产登录 / 连接方式 overlay ACL 的 CRUD 已落地（跨租户 get/update/delete 一律 404 fail-closed）。`GET/POST/PATCH/DELETE /api/v1/command-filter-acls/`（命令组作为 ACL 内嵌写入面一并持久化）。
- 执行前守卫：SSH exec、SSH PTY、K8s exec 以及 #t71 PostgreSQL Simple Query / MySQL `COM_QUERY` / SQL Server SQL Batch / Oracle TNS QUERY 落到远端之前走 `CommandPolicyGuard` → `PolicyDecisionService.evaluate_command`（同一规范化 / 逐段 / 高危默认拒绝 / fail-closed 语义）。`DENY` 与 `REVIEW` 不落远程。生产组装按会话租户经 `AclRepository` / `build_tenant_policy_service` 加载规则；**非高危**命令无 ACL 命中仍 overlay 放行，高危命令无 ACL 命中默认拒绝。库连不上 fail-closed（`COMMAND_POLICY_STORE_UNAVAILABLE`），拒绝写 #t61，命令不落远端。SFTP 文件传输不走命令判定（协议无命令粒度），由文件传输审计覆盖。
- 入库：`session_recordings` 落库前同样 `evaluate_command` + `mask`。`DENY` / `REVIEW` / evaluate 失败 → 403、#t61（只存 `command_sha256`，不落明文），不持久化命令事件。
- 命令复核工单已由 #t74 `command_review` 接线。命令过滤只作用于**语句/命令**粒度；#t71 已对整段 SQL 结果做 #t65 累计打码，列级 AST 脱敏仍不做。

# 作业中心

Phase 6 #t77 作业中心在 #t52 JSON-only Automation Worker 之上提供 Playbook 目录、作业变量、作业定义、临时命令（Ansible `command` 模块）与执行记录。控制台入口为 `/console/jobs`，兼容旧书签 `/jobs`。通过 `?tab=jobs|executions|playbooks|variables` 选择视图。

## 能力边界

- **Playbook 目录**：租户内保存相对 `.yml`/`.yaml` 文件名与 YAML 内容；禁止绝对路径和 `..`。
- **作业变量**：JSON extra vars，创建与入队时拒绝 `password` / `token` / `secret` 等敏感键。
- **作业**：`playbook` 或 `adhoc`；可指定目标资产、变量名、`runas_account_id`、可选 `interval_seconds` 周期。
- **临时命令**：只允许 Ansible `command` 模块，拒绝 `|` `;` `&` `` ` `` `$()` 等 shell 元字符，不使用 `shell=True`。
- **执行身份**：队列只带 `runas_account_id`，inventory 最多写 `ansible_user`，不写密码或 `secret_id`。
- **周期任务**：`POST /api/v1/job-center/scheduler/tick` 拾取 `next_run_at <= now` 的启用作业并入队，再把 `next_run_at` 推到下一窗口。
- **队列契约**：沿用 #t52。`job.adhoc` 加入 `ALLOWED_JOB_TYPES`。`payload_format=json`，**禁止 pickle**（对应关闭 JumpServer P0#10 Celery pickle RCE，本任务不得回退）。

## API

- `GET/POST /api/v1/job-center/playbooks/`
- `GET/POST /api/v1/job-center/variables/`
- `GET/POST /api/v1/job-center/jobs/`
- `POST /api/v1/job-center/jobs/{job_id}/run`
- `GET /api/v1/job-center/executions/` 返回最新 100 条执行摘要，按入队时间倒序排列。
- `GET /api/v1/job-center/executions/{execution_id}` 返回执行详情。使用执行记录的数字 id 查询，message_id 仅用于关联队列消息。
- `PATCH/DELETE /api/v1/job-center/jobs/{job_id}` 支持编辑、启停和归档。停用会停止后续调度并拒绝新手动执行，不撤销已入队的任务。
- `PATCH/DELETE /api/v1/job-center/playbooks/{key}` 和 `PATCH/DELETE /api/v1/job-center/variables/{key}` 维护目录。被作业引用的条目不能删除，已引用变量集不能改名。
- `POST /api/v1/job-center/scheduler/tick`

权限：`automation:read` / `automation:write` 或 `admin`。租户由当前登录用户决定，不接受客户端传入 `tenant_id`。写入、手动执行及手动调度需要 JWT 登录会话。

校验失败仍返回 400，`code` 为 `VALIDATION_ERROR`，`detail` 与 `message` 是稳定码（`RUNAS_ACCOUNT_NOT_FOUND`、`JOB_TARGETS_REQUIRED`、`JOB_VARIABLE_INVALID`、`ANSIBLE_PLAYBOOK_NOT_ALLOWED`、`ADHOC_MODULE_NOT_ALLOWED`、`AUTOMATION_JOB_PAYLOAD_CONTAINS_SECRET` 等）。这些码必须整段匹配；异常原文不会出现在响应里。

## 安全语义

- 队列消息字段均为字符串，payload 只经 `json.dumps` 写入 `payload_json`。
- extra vars 与队列 payload 递归拒绝敏感键。
- Playbook 执行可把目录 YAML 写到 runtime 临时目录（basename），不把内容以外的路径交给 `ansible-playbook`。
- `AutomationJobRun` 和终态审计只保存状态元数据。Wave 3 的本地 Ansible runner 对 stdout 和 stderr 分别保留最多 64 KiB 的输入，遮盖常见凭据及密钥文本，写入 `JobExecution`。截断处标记为 `[truncated]`，历史记录及未执行的任务可能没有输出。
- 持有 `automation:read` 的用户可在租户内查看、复制和下载日志。脱敏无法识别任意业务秘密，请勿在任务中打印秘密。执行详情与归档定义不随下述 `automation_job_runs` 清理，需单独规划保留与容量。
- playbook 与 adhoc 进入 `completed` 或 `failed` 后各写一条 `job` 审计，不写 `running`，也不在 `sync_job_execution` 再写一遍。同一 `message_id` 的同一 status 只写一次，去重表是 `automation_job_audit_keys`。消费进程入口是 `python -m app.worker`，见[安装手册](install.md)。持有 Redis 单例锁时，这个进程会调用周期 tick 和到期轮换。
- 作业记录保留清理（E-2a）：worker 保留循环只删**终态** `completed/failed` 且 `updated_at` 超窗的 `automation_job_runs`（默认 90 天 `AUTOMATION_JOB_RUN_RETENTION_SECONDS=7776000`，`0`=禁用），**绝不删** `running/queued` 等非终态行；分批、多副本幂等、不在启动时扫表。去重键 `automation_job_audit_keys` 的清理仍由 C-8 `AUTOMATION_JOB_AUDIT_KEY_*` 独立循环负责。见[操作 Runbook](runbooks.md)「数据保留与容量（E-2a）」。

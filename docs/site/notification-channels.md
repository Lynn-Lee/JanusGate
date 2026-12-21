# 通知渠道扩展

#t75 在 #t47 WebHook / 通知规则 / 投递队列之上扩展多渠道投递：钉钉、飞书、Lark、企业微信、Slack、SMS、邮件与站内信，并补系统消息订阅。约束与 #t47 相同——payload 入库前脱敏，错误与响应不回显 payload、机器人 token 或下游响应体；失败走重试与 dead-letter。

## 渠道类型

`WebhookEndpoint.channel_type` 取值：

| 类型 | 投递方式 | URL 约束 |
|------|----------|----------|
| `webhook` | HTTPS JSON `POST` | 默认仅允许公网，保留业务 query，禁止 userinfo 和重定向 |
| `dingtalk` | 官方文本机器人 | 仅 `oapi.dingtalk.com` |
| `feishu` | 官方文本机器人 | 仅 `open.feishu.cn` |
| `lark` | 官方文本机器人 | 仅 `open.larksuite.com` |
| `wecom` | 官方文本机器人 | 仅 `qyapi.weixin.qq.com` |
| `slack` | Incoming Webhook | 仅 `hooks.slack.com` |
| `sms` / `email` | HTTPS 网关 `Authorization: Bearer` | HTTPS-only，不直连 SMTP |
| `inbox` | 写入当前租户 `InAppMessage` | 不外呼；公开 URL 为空 |

非官方 IM host 返回 `CHANNEL_HOST_NOT_ALLOWED`。明文 HTTP 或带 userinfo 返回 `INVALID_WEBHOOK_URL`。IM / 网关缺少可剥离凭据返回 `CHANNEL_CREDENTIAL_REQUIRED`。

通用 WebHook 在创建、修改目标、启用和每次投递前校验 IP 或域名的全部 A/AAAA 结果。解析失败或任一地址不合规时不会发送。worker 只连接本次校验通过的 IP，保留原始 Host 和 TLS 主机名校验。默认拒绝私网、回环、链路本地、共享地址、未指定地址、多播和保留地址，包括对应的 IPv4 映射 IPv6 地址。自托管环境可按[安装手册](install.md)开启 `NOTIFICATION_WEBHOOK_ALLOW_PRIVATE_NETWORKS`，仅额外允许 RFC 1918 和 IPv6 ULA，仍拦截回环和链路本地元数据地址。

## 凭据处理

创建渠道时，机器人 token 从 URL query（钉钉 `access_token`、企微 `key` 等）或 path（飞书/Lark 末段、Slack `/services/` 之后）剥离，经 AES-256-GCM 写入 `credential_encrypted`。响应与列表只返回不含凭据的公开 URL，以及 `credential_configured` 布尔值，不返回密文、明文或 digest。

投递时 worker 仅在内存中重建目标 URL 或附加 Bearer，不把凭据写入响应、审计或 `last_error`。`last_error` 只保存 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED` 或异常类名；下游正文、HTTP 状态码和 URL userinfo 不落库。`GET /api/v1/notification-deliveries/` 返回这个字段。历史值清洗见[管理员手册](admin.md)和[操作 Runbook](runbooks.md)，不加迁移。

## 规则、订阅与站内信

- 通知规则仍绑定 active 渠道，但 **禁止绑定 `inbox`**，错误码 `INBOX_CHANNEL_REQUIRES_SUBSCRIPTION`。
- 系统消息订阅 `POST /api/v1/notification-subscriptions/` 按事件类型扇出；inbox 必须带 `recipient_user_id`，否则 `INBOX_RECIPIENT_REQUIRED`。
- `POST /api/v1/notification-events/` 同时匹配当前租户 active 规则与订阅，写入 #t47 投递队列；响应只返回 `created` 与 `delivery_ids`，不回显 payload。
- `GET /api/v1/in-app-messages/` 只返回当前用户在当前租户的站内信，不要求 `notifications:*` 权限。

## 消息模板（E-5a）

租户级通知消息模板 `notification_templates`（迁移 `e5a1a2b3c4d5`，接在 `c6v1a2b3c4d5` 后）：

- **管理接口**：`GET/POST /api/v1/notification-templates/`、`GET/PATCH/DELETE /api/v1/notification-templates/{template_id}`、`POST /api/v1/notification-templates/preview`（不落库渲染预览）。权限复用 `notifications:read` / `notifications:write`；租户隔离经 `scoped_select`，跨租户/不存在统一 404 `NOTIFICATION_TEMPLATE_NOT_FOUND`。
- **字段**：名称（租户内唯一，重名 409 `NOTIFICATION_TEMPLATE_NAME_CONFLICT`）、描述（≤240）、事件类型列表（`*` 通配）、适用渠道列表（`*` 通配或合法 `channel_type`，非法 400 `NOTIFICATION_TEMPLATE_INVALID_CHANNEL_TYPE`）、标题模板（≤240）、正文模板（≤4000）、启用状态（`active`/`disabled`，PATCH 启停）。
- **受限变量白名单渲染**：只允许 `{{ event_type }}`、`{{ tenant_id }}`、`{{ resource_name }}`、`{{ resource_id }}`、`{{ actor_username }}` 五个占位符；变量取值来自事件元数据与已脱敏 payload 的同名键，缺失变量渲染为空串。**不是模板引擎**：不执行任何表达式/代码，非白名单占位（含 `{{ password }}` 等密钥类字段）、属性访问/调用语法、`{% %}`/`{# #}` 定界符、未闭合/嵌套花括号一律 400 `NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER`。渲染输出再经一次脱敏并截断到标题 240/正文 4000。
- **匹配与投递接入**：事件扇出（`POST /api/v1/notification-events/`）与规则直接入队（`POST /api/v1/notification-rules/{rule_id}/deliveries`）按目标渠道匹配当前租户 active 模板（事件类型与渠道都命中，多个命中取 id 最小）。命中时渲染结果以 `notification_template` 保留键随已脱敏 payload 落库：IM 机器人文本改用渲染正文，站内信标题改用渲染标题，通用 WebHook/网关 body 的 `payload` 携带渲染结果。**未命中或渲染失败（含被绕过写入的非法占位）保持既有 payload/渠道行为零回归**，不阻断投递。删除模板不影响已入队投递。
- 模板内容禁止密钥/凭据类变量；白名单外的任何占位符在写入与预览期都被拒绝。

## 投递报表（E-5a）

`GET /api/v1/notification-deliveries/report`（`notifications:read`，租户隔离）提供统计与筛选分页：

- **筛选参数**：`status`（pending/delivered/failed/dead_letter）、`channel_type`、`event_type`（≤120）、`rule_id`（≥1）、`created_from`/`created_to`（ISO 时间，颠倒 400 `NOTIFICATION_REPORT_INVALID_TIME_WINDOW`）、`limit`（默认 50，1..200）、`offset`（≥0）。非法枚举/越界 422。
- **响应**：`total`/`limit`/`offset`、`status_counts`（四态计数，**不受 `status` 筛选影响**，供页签展示）、`failed_count`/`dead_letter_count`、`attempts_distribution`（0/1/2/3+ 桶）、`recent_failures`（最近 5 条失败/死信：id/事件/状态/尝试次数/稳定错误码/更新时间，**不含 payload、凭据或收件人**）、`items`（按 id 降序分页，字段与旧列表一致）。
- 聚合走 SQL `GROUP BY`；`(tenant_id, created_at)` 复合索引（同迁移）支撑时间窗口筛选。
- **旧契约保持**：`GET /api/v1/notification-deliveries/` 仍按 id 升序返回租户全部 `{items,total}`，字段与行为不变。

## 管理面

进入 `/console/settings?section=notifications`，按权限选择以下标签页。编辑、删除和测试需要登录会话。

- **通知渠道**需要 `webhooks:read` / `webhooks:write` 或 admin / 超管。编辑时留空凭据且不改目标会沿用原配置。点「测试投递」会向选中渠道排入一条真实的测试消息，202 表示入队成功。同一租户的同一渠道每 30 秒可测试一次，超限返回 429。
- **停用渠道会终止待处理消息**。启用中的渠道有待投递或待重试消息时，不能直接换目标或删除。停用会把这些消息转为 `dead_letter`，重新启用不会补发。旧版已停用渠道的积压也会在编辑、重新启用或删除时转为死信。删除前仍需解除规则和订阅引用。
- **系统消息订阅**：`notifications:read` / `notifications:write` 或 admin / 超管。可在行操作中启停和删除。
- **通知消息模板**（E-5a）：`notifications:read` 可见，`notifications:write` 可创建/编辑/启停/删除；表单内置白名单变量提示与不落库渲染预览
- **通知投递报表**（E-5a）：`notifications:read` 可见；状态/渠道/事件/规则/时间窗口筛选、状态计数、尝试次数分布、最近失败与分页列表
- **站内信**：登录用户即可查看自己的消息

页面不展示机器人 token、signing secret 或下游响应体。

## 投递 worker

投递队列由 worker 进程（`python -m app.worker`）内的通知投递定时循环消费，与自动化作业消费循环并行运行：

- 循环默认启用（`NOTIFICATION_DELIVERY_ENABLED=true`），但只在 worker 进程里运行。Helm `worker.enabled` 默认 false、Compose 服务在 `worker` profile 下，未启用 worker 时 `notification_deliveries` 保持 pending，不外呼。
- 只有持有 Redis 单例锁（`janusgate:notification-delivery:scheduler-lock`，与自动化调度锁分开）的副本投递，多副本安全。默认每 `NOTIFICATION_DELIVERY_INTERVAL_SECONDS`（30 秒）一轮，每轮最多 `NOTIFICATION_DELIVERY_BATCH_SIZE`（20）条，单条 HTTP 超时 `NOTIFICATION_DELIVERY_TIMEOUT_SECONDS`（5 秒）。锁 TTL（`NOTIFICATION_DELIVERY_LOCK_TTL_MS`，默认 120000）必须大于一批的最坏耗时（batch × timeout），配置校验强制这一点。
- 投递按 `channel_type` 分发：WebHook / 官方 IM / HTTPS 网关 / 站内信，凭据仅在内存重建。失败重试 `NOTIFICATION_DELIVERY_MAX_ATTEMPTS`（3）次、间隔 `NOTIFICATION_DELIVERY_RETRY_DELAY_SECONDS`（300 秒），超限转 `dead_letter`。单轮异常只记异常类名，不终止循环。
- 投递是 at-least-once：发出后、提交前进程退出时，同一 `delivery_id` 会在重启后重投，接收方按 `delivery_id` 去重。SIGTERM 时循环随消费循环一起停止，未提交的投递保持 pending。
- 通知循环不占用消费循环的心跳 slice，`WORKER_HEARTBEAT_FILE` / `WORKER_READY_FILE` 探针语义不变。

## 相关 API

详见 `docs/api-contract.md` 的 #t47 / #t75 段与导出的 `openapi.json`。

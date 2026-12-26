# JanusGate 管理员手册

本手册记录当前管理后台和运维侧可依赖的能力边界。更细的 API 字段以 `docs/api-contract.md` 和 OpenAPI 为准。

配套截图证据见 `admin-screenshots.md`，用于确认管理员手册中的审计报表、会话回放、Tenancy、账号轮换和 SSH CA 说明都能对应到真实控制台状态与回归测试。

## 首日接入与常用操作

具备资产读权限，且有资产或账号写权限的管理员可以在控制台总览查看首日接入清单。依次添加资产、录入托管账号、配置访问授权，再测试连接并从工作台发起会话。授权进度以服务端返回的状态为准。缺少汇总接口时，页面分别查询资产、账号和会话，此时可在核实授权后手动勾选「已配置」。关闭清单后，可在个人偏好中选择「重置首日引导」。服务端按租户和用户保存关闭和重置操作，接口返回 404 或 501 时仅在本机保存。折叠和手动勾选保存在本机。

- 在资产管理中勾选多行，可以选择目标节点后移动、测试连接或删除。在线监控支持批量强终，待审批列表支持批量通过或驳回。每批最多处理 100 个可执行项，超过上限请减少勾选。先核对影响范围并填写理由，删除 10 项及以上还需输入 `DELETE`。批量接口返回 404 或 405 时最多同时执行 4 个单项请求，成功项不会回滚。部分失败时可查看失败明细，核实状态后再处理保留勾选的项目。
- 选择范围以当前筛选条件下已加载的列表为准。前端分页可跨页勾选，服务端分页只保留本页数据中的选择。筛选或刷新后，消失的行会取消勾选。切到历史会话或已处理审批时会清空选择。
- 在工作台或控制台点顶栏搜索按钮，或按 `⌘K` / `Ctrl+K`。搜索资产后按回车进入工作台的资产筛选结果。也可以搜索有权访问的页面或快捷操作。方向键切换，回车执行，Esc 关闭。输入框和终端保留原有快捷键。弹窗或抽屉打开时，快捷键不会调出命令面板。
- 在 SSH 或 Kubernetes Web 终端点「+」或按 `Ctrl+Shift+K` / `⌘⇧K`，选择其他在线会话或通过资产连接抽屉新建连接。最多保留 8 个标签。分屏按钮依次切换左右、上下和单栏，拖动分隔线可调整大小。顶栏工具和授权倒计时跟随焦点。手机使用单栏，横滑标签切换会话。关闭标签会断开该标签的连接，需结束会话时请使用「断开」并确认。

## Wave 3 控制台和工作台

- 系统设置支持书签，例如 `/console/settings?section=sso`。安全与认证包含常规策略、运行状态和五类单点登录配置。访问与网络提供网域、端点路由和三类 ACL。审批与模板提供审批流、账号模板和标签。通知与报表提供渠道、订阅、模板、投递报表、站内信和 SQL 报表。用户和用户组统一在 `/console/users` 管理。
- 在通知渠道点「测试投递」会向该渠道发出一条真实测试消息，每个渠道每 30 秒可测试一次。接受请求只表示消息已入队，请在投递报表确认结果。站内信测试发给当前登录用户。停用渠道会将待投递和待重试的消息转为死信，重新启用不会补发。内网目标配置见[通知渠道](notification-channels.md)。
- 在 `/console/jobs` 选择作业、执行记录、Playbook 库或变量集。确认执行前核对资产和演练模式。手动触发到期调度位于更多操作中。执行记录可按作业和状态筛选，开启自动刷新后每 15 秒更新列表。展开详情可复制或下载输出。历史记录可能没有日志。每条流最多读取前 64 KiB 作为展示内容，常见凭据字段会被遮盖。超长单行保留脱敏后的开头并追加 `[truncated]`。避免在任务输出中打印敏感数据，下载的日志按内部文件管理。
- `/workspace/profile` 管理外观、显示时区、本地密码、TOTP、短信和邮件验证、安全密钥、通行密钥、个人 API 密钥和登录设备。新密钥仅展示一次。外部身份源账号请到对应身份提供商修改密码。
- 在 `/console/tenancy` 查看组织、团队和项目，有写权限时可创建。当前不提供更名或删除。在 `/console/ssh-ca` 创建 CA 时填写私钥引用，签发时选择受信资产和对应账号。停用 CA 须输入名称，撤销证书须说明理由。
- 登录后直接打开未知路径会看到 404，访问没有权限的功能会看到 403，可返回工作台。旧地址继续按权限和用户上次空间跳转。

## 不同屏幕宽度

宽度不小于 1280px 时列表显示全部列。1024px 至 1279px 隐藏次要列，768px 至 1023px 只保留关键列和操作。不超过 767px 时列表改为卡片，审批和在线监控可直接在卡片上通过、驳回或强制断开。主题色值以 `frontend/src/theme/tokens.ts` 为唯一来源，修改后运行 `npm run theme:sync`。

## 会话协作

会话发起人可在终端顶栏「协作分享」中指定同租户用户、有效时长（5/15/30/60 分钟）和权限。链接中的令牌位于 `#token=`，只能兑换一次。只读为默认权限；协同控制只能由发起人本人在原始终端（PTY）会话中授予，协作者的输入进入同一录像和命令索引，首次输入与被拒输入分别记审计 `session.share.input`、`session.share.input_rejected`。撤销后对方连接断开。观察者积压过多或 10 秒内读不走数据时单独断开（关闭码 1013），不影响发起人会话。RDP/VNC 不支持实时旁观。多副本部署须设置 `SESSION_OBSERVATION_BROKER=redis`。

## 终端水印

SSH、K8s、RDP、VNC 和回放页面默认显示用户名、会话号和时间水印。具备 `governance:manage` 的管理员可在「系统设置」关闭（`terminal_watermark_enabled`），变更须填写理由（API 用 `reason` 请求头），记审计 `governance.setting.updated`，新开或刷新页面后生效。水印用于追溯，不能阻止截屏，也不能防住有意修改浏览器的用户。

## 界面主题与版式

未设置过偏好时使用浅色主题，可在顶栏或个人中心切换浅色、深色、跟随系统。主题由 `theme-init.js` 在页面脚本加载前应用，避免刷新时闪烁，符合 `script-src 'self'`。宽屏下内容区最大 1600px 并居中。

## 审计筛选与录像定位

审计日志支持最近 1 小时、24 小时、7 天、30 天快捷范围，筛选条件写入地址栏。已启用的条件以标签显示，可逐个移除或全部清除。没有记录与筛选无结果分别提示。

回放进度条上方按风险显示事件标记：红色三角为已拦截，琥珀色菱形为非零退出或告警，蓝色圆点为普通事件与审计标记。没有命令内容的旧图形标记显示为「降级」。顶栏可复制当前时间点链接。链接参数 `?t=` 的单位为秒，超出录像时长时停在边界。此前按毫秒生成的书签链接需要重新复制。

## 资产移动与分享链接

移动资产时先选择目标节点，查看将失去访问的授权，填写审计理由后一次提交。预览只列出失去访问的授权，当前接口不返回新增访问。

未登录用户打开分享链接时，令牌暂存在当前标签页的 `sessionStorage`，不会出现在登录页的 `next` 参数中，回到分享页后立即删除。

## Windows 账号与连接安全

- RDP/WinRM 账号支持 `DOMAIN\\user`、`user@domain.fqdn`，或账号名加单独的 AD 域。两处域名冲突时拒绝保存。目前只有 RDP 建连使用域信息。
- 资产编辑页可探测、固定和重置 SSH 主机指纹。固定时服务端重新扫描，只接受与目标当前出示一致的指纹。指纹变化时拒绝连接，记审计 `asset.host_key.mismatch`，须填写理由重新固定。
- RDP 证书校验默认严格。可固定 `SHA256:` 指纹（手工录入），或跳过校验（不推荐）。
- 剪贴板策略按资产设置：双向、仅远端到本地、仅本地到远端、禁用。RDP/VNC 由 guacd 执行；SSH/K8s 终端只在浏览器端拦截。修改这三项安全设置须填写理由。

## 登录与权限

- 默认租户可直接登录。其他租户可使用 `/login?tenant=blue` 或 `/login?tenant_id=blue`，也可在登录页填写租户 ID。手工输入优先，其次是 `tenant_id`、`tenant`、子域名。示例 `blue.example.org` 使用 `blue`。裸域名、IP、本机和常用入口 `www`、`login`、`console`、`app`、`janusgate` 默认使用 `default`。共享入口若有其他主机名前缀，可在链接中显式指定租户。租户 ID 只用来选择认证范围。用户仍须在该租户完成认证。

- 所有受保护 API 默认使用 Bearer access token。
- 管理接口要求当前用户具备对应**显式权限名**（E-4b 起 `admin` 不再是通配符，仅作兼容标记；system_admin 持显式完整权限集合，存量含 `admin` 角色在 resolver/认证边界兼容展开，见 [RBAC](rbac.md)「admin 通配符收敛」）。
- 普通用户不能审批自己的 JIT 申请，也不能读取他人的申请、grant、会话或审计详情。

### 令牌存储、安全头与菜单收敛（C-7）

- **令牌存储**：浏览器 access token 只存内存，refresh token 由 HttpOnly cookie（`janusgate_refresh`，SameSite=Strict，Path=/api/v1/auth，生产 Secure）承载，不落 localStorage/sessionStorage。页面刷新经 cookie 静默恢复会话；登出或刷新失败时服务端清 cookie。非浏览器 API 客户端仍可用 JSON body `refresh_token` 刷新。评审与残余风险见[认证安全](auth-security.md)。
- **部署要求**：生产必须 HTTPS（Secure cookie + HSTS）；前端与 API 需同站部署（nginx/Ingress 同域代理），跨站 cookie 不生效。跨源开发需目标源在 `CORS_ORIGINS` 白名单且允许 credentials。
- **安全响应头**：后端统一下发 nosniff、X-Frame-Options DENY、Referrer-Policy、保守 CSP（API `default-src 'none'`）；生产加 HSTS；auth 响应 `Cache-Control: no-store`。开发态 Swagger UI 豁免 CSP，生产无 docs 路由。
- **菜单收敛**：`/auth/me` 返回 `menu_permissions`。导航和路由共用权限判断，后端接口仍强制校验。没有业务菜单的账号可进入个人安全与偏好或退出登录。

### 工作台与控制台（UI Wave 2A）

登录后默认进入 `/workspace/home`。双空间账号会记住上次选择的空间，返回控制台时进入 `/console/overview`。合法的应用内 `next` 链接优先。旧书签 `/home` 和 `/dashboard` 也遵循空间偏好。

- 首页列出至多 8 个收藏或最近使用的资产，以及最近 5 条会话、待审批申请或有效授权。最近访问从会话和当前可见资产合并，缺少会话时仅从本机按租户、用户隔离的记录读取资产编号和时间。
- 在「我的资产」用目录、关键词、协议、标签和收藏筛选，选择表格或卡片。连接时选择协议和可用账号。没有匹配授权时填写理由及 30 分钟、2 小时或 8 小时有效期。Kubernetes 需 HTTPS、CA、命名空间及 Pod。连接受阻时在抽屉内查看原因，Pod 加载失败可重试。提示登录复核时，提交复核并等待审批。临时访问申请提交后自动刷新授权，也可在抽屉内手动刷新。
- 有有效授权时可创建会话。SSH 和 Kubernetes 支持打开 Web 终端，RDP 和 VNC 支持打开远程桌面。新标签页根据会话编号换取一次性票据。会话备注仅用于本地确认，关闭抽屉后丢弃。
- 控制台概览按权限显示在线 PAM 会话、待审批工单、高危与严重告警、纳管资产和登录会话。可手动刷新或启用 30 秒自动刷新。单项不可用时按该项提示重试，排查时提供请求 ID。两路告警同时失败时可一次重试两路。「去审批」打开审批中心，不直接批准工单。
- 在「资产管理」查看租户资产、目录归属、连接授权和托管账号。新建时选择类型、平台和网域，可同时挂入所选子节点。编辑时不能更改资产类型和平台，CA 留空保留原证书。删除前核对影响并输入资产名称和审计理由。
- `/console/platforms` 展示全局共享平台。只有具备 `assets:write` 的启用中超级管理员可新建、编辑或删除。任一租户有启用资产引用时，不能停用平台或变更协议列表及顺序。首个协议为主协议。删除前须解除全部引用，包括停用的资产。平台停用后不可用于新建或重新启用资产。
- 在 `/console/users` 搜索用户、新建本地用户、编辑档案、启停和删除账号。写入和重置要求使用登录会话，API Key 不能执行这些操作。不能停用或删除自己及租户最后一名启用的超级管理员。重置本地密码仍校验复杂度、泄露库和历史口令。重置 MFA 会清除 TOTP、短信和邮件验证，保留安全密钥。已启用邮件验证时先重置绑定再修改邮箱。
- 「用户组」可维护成员和角色。「角色与绑定」可创建系统级或组织级角色，勾选业务权限与菜单，再分配给用户或组。内置角色只读，删除自定义角色前须撤销所有绑定。旧入口 `/users`、`/platforms` 指向相应控制台页面。

- 工作台提供我的资产、我的申请、我的会话和个人安全与偏好。旧书签 `/assets`、`/workflow`、`/sessions` 分别转到 `/workspace/assets`、`/workspace/requests`、`/workspace/sessions`，保留查询参数与应用内传入的申请信息。
- 有管理、审批或审计权限时，可在侧栏切换控制台。资产管理和平台模板需资产菜单及资产写权限。工单审批入口为 `/console/approvals`，会话监控展示租户在线会话。原 `/accounts`、`/ssh-ca`、`/jobs`、`/audits`、`/tenancy`、`/settings` 保留，转到同名 `/console/*` 路径。无控制台权限时，旧入口退回工作台首页。
- 顶栏可切换中英文和主题（浅色、深色、跟随系统）。在用户菜单或表格工具栏切换默认或紧凑密度。个人中心修改的偏好会同步到服务端，浏览器缓存外观、侧栏折叠和上次空间。首次使用按浏览器语言选择中英文。界面翻译保留资源名称、命令和审计原文。业务时间按选定时区显示，未指定时使用本地时区，日期时间默认精确到秒。窄屏点左上角菜单切换组织和空间，可在会话表内横向滑动查看操作和回放时间线各列。
- 审计日志、各分类日志和登录会话按服务端分页，每页 50 条。「全部事件」支持按会话编号、操作人、起止时间、分类、严重程度、结果和关键词组合查询，先筛选再分页。翻页保留 URL 中的条件，修改条件后回到第一页。
- 删除资源、修改角色或 ACL、授予或撤销权限、强制终止、审批决定、吊销证书和调度凭据轮换等操作需要理由。可在审计事件的 metadata.reason 中核对。立即执行作业和触发调度只需确认。删除节点和管理员清除安全密钥还需输入目标名称。请求失败时可复制请求 ID 排查。
- 当前服务没有向前端声明启用通行密钥登录，入口默认隐藏。即使声明启用，也需要浏览器支持 WebAuthn。硬件安全密钥二次验证仍可使用。

### 浏览器会话与访问审批（UI Wave 2B）

- 在「我的会话」进入终端，或打开会话详情查看命令、分享和审计记录。在 SSH 和 Kubernetes 命令通道按回车后，连接器校验整行命令并返回脱敏输出摘要。支持窗口调整、搜索和多行粘贴确认。用 Ctrl/Cmd+Shift+F 搜索，用 Alt+Shift+T 聚焦工具栏。开发模拟通道有明确标识，输入不会在主机上执行。
- 终端意外断开最多自动重连五次，每次重新申请票据。多副本网关依赖共享 Redis 租约进行互斥。图形断线后可点「重新连接」换票。原租约已消费时，系统会用原临时授权重新申请图形会话，授权失效需从资产页重新申请。代理应保留请求 Host 和端口，并在访问日志中隐藏 WebSocket 查询参数。
- 分享旁观仅在邀请和加入记录均有效且会话仍在线时保持连接。一次邀请只能兑换一次观察票据。刷新或断开后须索取新邀请，浏览器不会持久保存该凭证。撤销分享、到期、离开或关闭会话后，服务器在下次事件转发前或空闲轮询时断开旁观连接，轮询间隔为 1 秒。
- 「会话监控」可查看在线及历史记录。具备会话管理权限的人员可以只读旁观字符会话的脱敏命令。强制终止需要填写原因，系统停止会话并记录高危事件。控制台的「登录会话」只处理平台登录，不能替代 PAM 会话终止。
- 录像从详情或会话行打开。字符回放按命令事件时间展示命令和输出摘要，不含逐键输入。图形回放使用已完成且通过完整性验证的 Guacamole 录像。可搜索时间轴、调整速度或拖动进度，小屏可在底部打开时间轴。
- 在「我的申请」选择资产、账号、协议和时长。创建成功后若提交失败，在抽屉内重试将沿用原草稿。申请人可以撤回待审批工单。已批准的授权由审批或管理人员撤销。审批中心按当前审批级过滤，不能自审。查看主机指纹变化后再填写意见。
- 在「资产管理」的「谁能连」中添加授权，依次确认主体、目标范围、权限与有效期、预计条数。节点授权会继承到下级资产。批量提交任一条无效将整批回滚。重复提交会跳过已有有效授权，不会延长有效期。账号详情默认隐藏凭据引用，显示后 30 秒重新隐藏。复制仅涉及引用，浏览器可能禁止后台清理剪贴板，请手动核实。
- 在「合规报表」查看最近 30 个 UTC 日的事件与高危分布。可下载签名 JSON 和审计 CSV。CSV 只包含事件索引字段，不含消息、命令和详细元数据。

### 权限即时生效（B-3）

角色与用户组变更不再等 JWT 快照过期（默认 30 分钟）才生效：

- 每个用户有权限版本 `users.permissions_version`；登录与 refresh 签发的令牌携带 `perm_ver`。角色绑定增删、角色权限/菜单变更、角色对象权限新增、用户组成员增删/替换、启用/停用、组角色替换、删除用户组，以及补挂内置角色绑定，都在同一事务内为受影响用户原子递增版本。
- 每次 JWT 认证比对版本：不一致（含升级前没有 `perm_ver` 的旧令牌）时服务端实时重解析当前权限，授予与收回下一次请求即生效；一致时沿用签发快照。版本不一致不返回 401，不会触发前端自动刷新或登出；权限被收回表现为受保护接口 403。
- 不引入新的 Redis 键；Redis 不可用时仍是既有黑名单检查的 fail-closed 401。多副本无缓存一致性问题；配置只读副本（`DATABASE_READ_REPLICA_URL`）时即时性受复制延迟约束，与用户停用检查同口径。
- 用户停用/启用由每请求的 `is_active` 检查即时拒绝，不依赖版本。API Key 权限仍实时解析。
- **直接改数据库必须同步递增版本**：绕过 API 修改 `roles` / `role_bindings` / `role_object_permissions` / `user_group_memberships` / `user_groups.enabled` 或 `users.is_superuser` 时，旧令牌快照不会自动失效。改完后对受影响用户执行：

  ```sql
  UPDATE users SET permissions_version = permissions_version + 1
  WHERE tenant_id = '<租户>' AND id IN (<受影响用户 id>);
  ```

  不确定影响范围时可整租户递增（代价只是这些用户下一次请求多一次权限解析）。迁移 `b3v1a2b3c4d5` 为存量用户补 `permissions_version=0`。

### 租户与接口权限修复（B-7）

- **连接测试**：`POST /api/v1/assets/test-connection?asset_id=` 只在调用者租户作用域内解析资产，管理员也不能跨租户探测；跨租户/不存在/停用统一 404「资产不存在」，不发起探测。显式 `address` + allowlist 与 SSRF 私网拦截语义不变。
- **用户目录**：`GET /api/v1/users/` 不再对默认 `assets:read` 开放。可访问权限：`acl:read`、`rbac:read`、`rbac:manage`、`workflow:admin`、`webhooks:read`、`webhooks:write`、`notifications:read`、`notifications:write`、`assets:write`（分别对应 LoginACL、用户组、工单、通知订阅、资产授权等确需用户目录的管理面板；system_admin 经显式完整权限集合命中，legacy `admin` 已在边界展开）。未授权 404 `USERS_NOT_FOUND`。分页 `limit` 默认 50（1..200）、`offset` ≥0，响应含 `items`/`total`/`limit`/`offset`，按用户名再按 id 排序，仅本租户活跃用户。控制台选择器逐页拉全目录，不漏用户。
- **secret_records 租户列与迁移**：迁移 `b7v1a2b3c4d5`（接在 `b3v1a2b3c4d5` 后，唯一 head 改为 `b7v1a2b3c4d5`）为 `secret_records` 增加 `tenant_id`（String(64) NOT NULL 带索引）。存量行按已知拥有者回填：`accounts.secret_id`（当前引用，优先）→ `account_backups.secret_id` → `credential_rotations.previous_secret_id` / `new_secret_id` → `ssh_certificate_authorities.private_key_secret_id`；同一 secret 被多租户引用时按该优先级取第一个拥有者，无法推导的孤儿行回退 `default`，不丢数据。升级后请抽查回填结果（例如 `SELECT id, tenant_id FROM secret_records;`），发现归属错误时在启用相关作业前手工修正。downgrade 删除索引与列，不删除 secret 行。
- **存储层强制隔离**：secret 的创建/读取/解包/轮换/撤销只在同租户内命中；跨租户按 `SECRET_NOT_FOUND` 拒绝，覆盖/更新同样拒绝；缺租户上下文 fail-closed（`SECRET_TENANT_REQUIRED`）。会话建连、账号作业 worker、备份恢复、SSH CA 签名均已传入所属租户。外部 Vault HTTP 路径的 secret 命名不变，租户隔离由部署侧 Vault mount/path 前缀与令牌策略承担。

### 登录限流

- `RATE_LIMIT_LOGIN_PER_MINUTE`：同一用户名每分钟最多失败次数，默认 `5`。只统计校验失败。用户名先做 Unicode NFKC、去首尾空白、大小写折叠；用户不存在也计数。成功登录不加这一维。
- `RATE_LIMIT_LOGIN_IP_PER_MINUTE`：同一 IP 每分钟全部登录尝试，默认 `30`。口令登录、登录申请、二次验证、安全密钥断言、通行密钥和 SSO 回调都计入。
- 超限返回 `429`，`Retry-After` 固定为 `60`。登录页和「申请登录」只显示「尝试过于频繁，请稍后再试」，不读 `Retry-After`，没有倒计时，也不禁用登录按钮。
- `TRUSTED_PROXY_CIDRS`：逗号分隔的受信代理 CIDR，默认空。空时登录限流、活动日志和登录会话都用连接对端地址，忽略 `X-Forwarded-For`。填了之后，只有对端落在这些网段内，才从 `X-Forwarded-For` 自右向左取第一个不属于受信网段的地址。非法 CIDR 会导致进程启动失败。
- 反向代理后面如果这项仍是空的，所有人共用代理 IP，IP 限额会误伤其他人。生产环境必须配置 `TRUSTED_PROXY_CIDRS`。
- 会话连接和会话共享的 IP 仍用连接对端，不读这项。Helm 对应 `config.rateLimitLoginPerMinute`、`config.rateLimitLoginIpPerMinute`、`config.trustedProxyCidrs`。

### 2FA 挑战票据（B-5）

二次验证票据（`two_fa_token`）自 B-5 起**先验码、验码成功后才原子消费**，运维与 helpdesk 注意：

- 用户输错 TOTP/短信/邮件验证码不再使票据失效：票据 5 分钟有效期内可用同一票据重试，无需重新输入口令。验证码错误仍计入用户名失败限流（默认 5 次/分钟），连续输错会触发 429，等 60 秒窗口过去即可。
- 票据一次性：验码成功即消费，同一票据不能换第二次令牌；重放/并发提交返回统一 401「2FA 凭证无效或已过期」。邮件/短信验证码本身也是一次性的，验码成功即作废；TOTP 码按时间窗校验，同一码配新票据（重新口令登录）仍可用，TOTP 全局防重放属后续 backlog。
- 验码成功后票据即消费：随后的登录 ACL 拒绝（403）或会话登记失败（503）不会退还票据，用户需重新口令登录。Redis 故障时票据预检/消费 fail-closed 拒绝，不签发令牌。
- 已登记安全密钥的用户只能走安全密钥断言登录，`/auth/login/2fa` 对其一律 401「无法登录」；短信/邮件验证码只存 HMAC 摘要，投递失败不留下可用验证码。
- 无新配置项、无数据库迁移；Redis 键沿用 `mfa:challenge:consumed:{jti}`（TTL 300 秒）。接口契约与审计事件不变，详见 [API 文档](api.md)「2FA 挑战票据：先验码后消费（B-5）」。

### 认证源

- OIDC 和通用 OAuth2 配置只允许 `auth-providers:manage` 权限访问（仅 system_admin 持有）；Client Secret 只以密文保存，设置接口和页面不回显明文。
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
- `SAML_ISSUER_INVALID` 表示签名断言的 Issuer 与该租户的 IdP Entity ID 不匹配。升级后先在 SAML 设置中填写 IdP 元数据里的实体 ID，缺失时无法登录。SSO URL 是登录端点，两者可不同。IdP 需签署唯一的断言，使用 Subject/NameID 和 bearer 确认，在确认数据中返回请求 ID、ACS 地址和截止时间。每组受众限制均须包含 SP 实体 ID。Redis 在断言可接受期间阻止重复使用。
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

### API Key

每个登录用户可为自己创建 API Key，用于脚本/CI 以本人身份调用 API：

- `POST /api/v1/auth/apikeys`（body `{"name": "ci"}`）创建。响应一次性返回 `key_id` 与 `secret`，服务端只存 `secret` 的 SHA-256 哈希，之后任何接口不再回显明文。
- `GET /api/v1/auth/apikeys` 只列当前用户自己的 key（`key_id`、`name`、`is_active`、`last_used_at`、`created_at`），不含 secret 或哈希。
- `DELETE /api/v1/auth/apikeys/{key_id}` 吊销自己的 key；他人或不存在的 key 返回 404。吊销立即生效，下一次请求即 401。

认证方式为请求头 `X-API-Key: <key_id>:<secret>`。认证成功后按 key 属主加载用户/租户上下文，权限实时按 RBAC 解析（与登录同一套解析器，角色变更即时生效；B-3 起 JWT 登录会话也通过权限版本即时生效，见「权限即时生效」）。API Key 不受登录 ACL、JWT 黑名单、口令变更与安全密钥登记截止线影响；停用用户（`is_active=false`）的 key 立即不可用。当前模型没有过期时间字段，key 长期有效直到吊销；泄露时立即吊销并重建。只要请求带了 `Authorization` 头（哪怕 Basic/空/畸形）就只走 JWT 鉴权，绝不回退 API Key。secret 与哈希不出现在日志、响应或审计中。

**能力边界**：API Key 用于普通业务 API（资产、会话、`/auth/me` 等），**不能管理登录凭据**。创建/列表/吊销 API Key、TOTP（`/auth/2fa/*`）、短信/邮件 MFA、安全密钥（`/auth/security-keys/*`）、通行密钥管理（`/auth/passkeys/register*`）与改密（`/auth/password/change`）这些自服务路由仅接受 JWT 登录会话，API Key 访问返回 403。因此管理 API Key 本身（创建/吊销）必须在浏览器登录会话里操作；泄露的 API Key 无法铸造新 key、启用攻击者自有第二因子或登记/删除安全密钥来持久化接管账号。`last_used_at` 按 60 秒窗口节流写入；API Key 认证暂无独立失败限流，应用当前也没有全局限流兜底（C-9 已移除未接线的全局限流死配置），失败限流列入后续任务。详见 [API 文档](api.md)。

## 资产、账号与会话

- 工作台「我的资产」用于查看资产和申请临时访问。`/workspace/assets`在每一行最左边放星标：未收藏是灰色空心，已收藏是琥珀色实心。点星标只切换收藏，不发起连接。控制台「资产管理」没有星标。工具栏开关「只看收藏」把状态写进 `?favorite=1`。没有可连接资产时仍显示「没有可连接的资产」；有可连接资产但没有收藏时显示「还没有收藏的资产」和「在资产行点星标即可收藏」。收藏不授予连接权，授权收回后该资产从收藏列表消失。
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

设置页提供「通知渠道」「系统消息订阅」「站内信」三块。渠道管理需要 `webhooks:read` / `webhooks:write`；订阅需要 `notifications:read` / `notifications:write`；站内信只返回当前登录用户自己的消息。

- IM（钉钉 / 飞书 / Lark / 企微 / Slack）只允许官方 host；机器人凭据从 URL 剥离后加密保存，响应与页面不回显。
- 邮件 / 短信只走 HTTPS 网关 Bearer，不直连 SMTP。
- 通知规则不能绑定站内信渠道；站内信通过系统消息订阅并必须指定接收人。
- 投递失败进入 #t47 已有的重试 / dead-letter；错误不泄露 payload、token 或下游响应体。
- 投递由 worker 进程（`python -m app.worker`）内的通知投递定时循环执行，默认随 worker 启用（`NOTIFICATION_DELIVERY_ENABLED=true`）。Helm `worker.enabled` 默认 false、Compose 在 `worker` profile 下，未启用 worker 时投递队列保持 pending，不会外呼。启用顺序与限制见[安装手册](install.md)「自动化 worker」。
- `notification_deliveries.last_error` 只保存 `WEBHOOK_DELIVERY_HTTP_FAILED`、`WEBHOOK_DELIVERY_TRANSPORT_FAILED`、`CHANNEL_CREDENTIAL_UNDECRYPTABLE`（C-4：渠道凭据密文不可解密，fail-closed 不外呼）或异常类名。HTTP 状态码、下游正文、URL userinfo 和口令不写入该列，`GET /api/v1/notification-deliveries/` 返回这个字段。下面的语句不是迁移，执行前备份并把时间换成实际上线时刻。它幂等：白名单中的值不会被改写；已经写成 `LEGACY_DELIVERY_ERROR` 的行再次执行仍是同一个值。

  ```sql
  UPDATE notification_deliveries
  SET last_error = 'LEGACY_DELIVERY_ERROR'
  WHERE last_error IS NOT NULL
    AND created_at < TIMESTAMPTZ '2026-10-10 00:00:00+00'
    AND last_error NOT IN (
      'WEBHOOK_DELIVERY_HTTP_FAILED',
      'WEBHOOK_DELIVERY_TRANSPORT_FAILED',
      'CHANNEL_CREDENTIAL_UNDECRYPTABLE'
    )
  ```

配套 API 与错误码见 `docs/api-contract.md` 与 [通知渠道](notification-channels.md)。

## 通知模板与投递报表（E-5a）

设置页「通知订阅」分区新增「通知消息模板」「通知投递报表」两块，均按 `notifications:read` / `notifications:write` 显隐（写操作仅 write）：

- **通知消息模板**：租户级 CRUD/启停（名称租户内唯一），按事件类型与适用渠道匹配（`*` 通配，多个命中取最早创建）。内容只允许白名单变量 `{{ event_type }}` / `{{ tenant_id }}` / `{{ resource_name }}` / `{{ resource_id }}` / `{{ actor_username }}`，缺失变量渲染为空串；非白名单占位、密钥类字段、表达式/模板引擎语法一律拒绝（400 `NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER`），不做任何代码执行。表单提供不落库渲染预览（`POST /api/v1/notification-templates/preview`）。命中模板时 IM 文本用渲染正文、站内信标题用渲染标题、WebHook/网关 payload 携带渲染结果；未命中保持既有内容零回归。标题 ≤240、正文 ≤4000，渲染输出脱敏并截断。
- **通知投递报表**：`GET /api/v1/notification-deliveries/report` 按状态/渠道/事件类型/规则/时间窗口筛选，返回四态计数（不受状态筛选影响）、失败/死信数、尝试次数分布（0/1/2/3+）、最近 5 条失败（仅稳定错误码，不含 payload/凭据/收件人）与分页列表（limit 1..200）。旧投递列表 `GET /api/v1/notification-deliveries/` 契约不变。
- 迁移 `e5a1a2b3c4d5`（接在 `c6v1a2b3c4d5` 后）新建 `notification_templates` 并为投递表补 `(tenant_id, created_at)` 复合索引。模板/报表不新增权限名，受限角色不扩权。
- **未做项**：模板仅受限变量替换，不是完整模板语言（无条件/循环/过滤器）；真实渠道外呼渲染效果与多副本锁现场未验收。

详见 [通知渠道](notification-channels.md)「消息模板（E-5a）」「投递报表（E-5a）」。

## 自定义 SQL 报表（E-5b）

审计页「报表中心」下方新增「自定义 SQL 报表」管理面板，按 `audit:read`（列表/运行）与 `audit:write`（创建/编辑/删除）显隐，受限角色不扩权：

- **管理**：租户级创建/编辑/删除/运行自定义只读 SQL 报表（名称租户内唯一，重名 409 `SQL_REPORT_NAME_CONFLICT`）。列表/运行结果以表格展示，错误以稳定码提示。面板明确展示「只读 SELECT、白名单表列、必须 `tenant_id = :tenant_id`、行数上限 1000」限制提示。
- **安全边界**：v1 仅允许单条只读 SELECT（禁 JOIN/CTE/子查询/UNION/多语句/注释/锁子句/DML/DDL/会话 SET）；仅白名单租户业务表 `assets`/`accounts`/`sessions`/`audit_events` 与逐表显式列白名单，禁敏感列（凭据/密钥/口令哈希/payload/metadata 等）与 `pg_*`/`information_schema` 系统目录；函数仅 `COUNT/SUM/MIN/MAX/AVG`。WHERE 必须含顶层 AND 的 `tenant_id = :tenant_id` 绑定谓词，拒绝 OR 绕过/字面量覆盖/跨列比较。创建与运行两处校验，运行期复校验 stored SQL 防绕过写入。
- **执行**：SQL ≤4000 字符、列 ≤30、行 ≤1000（超出截断 `truncated=true`）；PG 只读事务 `SET LOCAL transaction_read_only = on` + `statement_timeout = 5000`。错误只回稳定码 `SQL_REPORT_INVALID`/`SQL_REPORT_FORBIDDEN`/`SQL_REPORT_TIMEOUT`/`SQL_REPORT_FAILED`，不回显 SQL 原文/DB 细节/业务数据。跨租户/不存在 404 `REPORT_NOT_FOUND`。
- 迁移 `e5b1a2b3c4d5`（接在 `e5a1a2b3c4d5` 后）为 `report_definitions` 增可空 `sql_text` 列，不新增表、不新增权限名。内置模板与保存模板行为零回归。
- **未做项**：不支持多表 JOIN/复杂 CTE/UNION/子查询；无 DB 级 RLS；真实 PG 大表性能现场未验收。

详见 [平台治理](platform-governance.md)「自定义 SQL 报表（E-5b）」与 `docs/api-contract.md`。

## 资源标签多资源类型（E-5c）

设置页「资源标签」面板在既有资产标签基础上扩展按资源类型查看与维护绑定，按 `assets:read`（列表）与 `assets:write`（创建/编辑/删除/绑定）显隐，受限角色不扩权：

- **支持矩阵**：`asset`（资产，整型 ID）、`account`（账号，整型 ID，受组织/团队/项目作用域约束）、`session`（会话，字符串 ID）。列表按类型展示资产数/账号数/会话数。
- **维护绑定**：每行「绑定」打开弹层，选择资源类型后以标签式输入维护 ID 集合，**按类型整体替换**（幂等、去重、空集合清空该类型，不影响其它类型）。资产走旧 `PUT /labels/{id}/assets`，账号/会话走通用 `PUT /labels/{id}/bindings/{resource_type}`。标签创建/编辑（名称/颜色）/删除保持既有行为，删除一并清理全部类型绑定。
- **安全边界**：标签管理权限沿用 `assets:*`，不新增权限名、不改 `SYSTEM_ADMIN_PERMISSIONS`/受限角色；绑定不改变对资源本身的操作权限。每个资源经 `scoped_select` 校验当前租户与作用域可见，跨租户/越界/不存在统一同码 404（`ASSET_NOT_FOUND`/`ACCOUNT_NOT_FOUND`/`SESSION_NOT_FOUND`）不泄露存在性；未知类型 400 `LABEL_RESOURCE_TYPE_UNSUPPORTED`、非法 ID 400 `LABEL_RESOURCE_ID_INVALID`。
- **迁移**：不新增迁移（`resource_label_bindings` 已支持任意 `resource_type`/`resource_id`），唯一 head 与版本数不变、不新增表、不新增权限名、不新增运行时依赖。
- **未做项**：不是全资源类型（仅 asset/account/session）；不做标签批量导入导出；绑定不写审计事件。

详见 [平台治理](platform-governance.md)「资源标签」与 `docs/api-contract.md`「E-5c 资源标签多资源类型 API」。

## 组织切换（E-5d）

桌面端在顶栏、窄屏在侧栏抽屉中提供「切换当前组织」。只能在**当前租户内**切换激活组织。沿用轻量归属模型，不新增成员表，不支持任意邀请成员或退出组织。

- 切换器列出当前租户内可访问且 `status=active` 的组织。仅有一个可选组织且已激活时禁用切换，尚未激活时仍可选择。没有可选组织时隐藏切换器。选择后调用 `POST /api/v1/tenancy/active-organization`，成功后刷新 `/api/v1/auth/me` 更新权限、菜单与当前组织。页面按激活组织重新挂载并加载数据。加载态使用 `role="status"`，错误使用 `role="alert"`。
- **可访问集合**：用户归属组织 ∪ 组织范围角色绑定（本人或启用用户组）对应的 active 组织；superuser 或内置 `system_admin` 系统范围有效绑定（含启用用户组）可见当前租户全部 active 组织。跨租户永不可见，禁用组织不出现。
- **权限与数据**：组织范围角色绑定与对象权限仅匹配激活组织时生效；含组织/团队/项目列的数据模型（如账号）按激活组织过滤，团队/项目仅保留属于激活组织且同租户的记录。superuser/system_admin 的 `scope:tenant-wide` 租户级数据可见性不因切换收窄。
- **审计**：每次实际切换写 `tenancy.organization.switched` 审计事件（资源类型 `organization`、资源 ID 为目标组织），metadata 仅 `from_organization_id`/`to_organization_id`，不含权限/凭据等敏感内容；同当前激活组织重复切换幂等，不重复递增版本/写审计。
- **直接改库注意**：切换在同一事务递增 `users.permissions_version`，旧 JWT 下一次请求实时重解析。若直接改库变更 `users.active_organization_id` 或组织归属/绑定，须手动递增受影响用户的 `permissions_version`（SQL 见下「权限即时生效」），否则旧令牌可能沿用旧组织权限快照。直接写入的 `active_organization_id` 若失效（组织停用/绑定撤销），认证边界自动回退归属组织或 `null`。
- **迁移**：新增 `users.active_organization_id`（nullable `String(64)`，迁移 `e5d1a2b3c4d5`），不新增表，存量无需回填。升级与回滚见[安装手册](install.md)「E-5d 升级说明」。

详见 [RBAC](rbac.md)「组织切换（E-5d）」与 `docs/api-contract.md`「E-5d 组织切换 API」。

## License / Edition（已下线，E-6b）

按产品负责人书面决策（2026-12-18），项目直接开源（Apache-2.0），不走商业版/双许可，`#t58` Edition/License 商业授权功能已整体下线：

- `GET /api/v1/admin/license-summary` 与 `POST /api/v1/admin/license-config` 已移除（访问返回 404）；`license:manage` 权限与 `admin.license_config.updated` 审计事件一并收敛。
- `JANUSGATE_EDITION` 与全部 `JANUSGATE_LICENSE_*` 配置项已移除，部署不再需要注入任何 license 环境变量。
- 前端 Settings 页不再渲染 License / Edition 摘要卡与激活表单。
- `license_configurations` 表经迁移 `e6b1a2b3c4d5` 删除；升级说明见[安装手册](install.md)「E-6b 升级说明」。

所有功能统一按开源版提供，不再有 community/enterprise 功能开关。许可口径与未完成法务事项见[许可合规与待决策事项](license-compliance.md)。

## 审计与报表

- 通用审计写接口已移除（B-6）：`POST /api/v1/audits/events`、`POST /api/v1/audits/operate-logs`、`POST /api/v1/audits/activity-logs` 不再存在（405/404），审计事件仅由服务端内部钩子写入；`audit:write` 不再对应任意审计事件写入，仍用于报表目录创建等既有语义。连接器文件传输入库（`POST /api/v1/connectors/{connector_id}/file-transfers`）保持可用，metadata 全部由服务端构造。
- SIEM 投递边界仍是桩（B-6 明确声明，S-07）：默认未配置时当前事件不会离开本系统。未配置真实投递时事件状态为 `not_configured`（未投递/未配置），`siem_delivery_error` 为 null、不写重试时间、投递尝试为 0。原 `force_siem_failure` 测试钩子已移除，metadata 不再影响投递行为。C-3 起投递经 outbox 异步解耦：注入已配置客户端时创建只落库 `pending`，worker 循环投递成功才 `delivered`、失败才 `failed`、超限进 `dead_letter`（见下方「审计账本加固」）。真实远端 SIEM 端点尚未实现与验收（后续独立任务，不在 C-5 实现；C-5 已落地生产配置护栏与 outbox 事务外投递）。审计页「SIEM failed」卡片只统计 `failed`，`not_configured` 时显示 0 不代表投递健康。
- `audit_events.siem_delivery_error` 只保存 `SIEM_DELIVERY_FAILED` 或异常类名。hash chain 排除 `siem_delivery_*`，只改这一列不破坏 hash。下面的语句不是迁移，执行前备份并把时间换成实际上线时刻。它幂等：白名单中的值不会被改写；已经写成 `LEGACY_SIEM_DELIVERY_ERROR` 的行再次执行仍是同一个值。该清洗仅约束落库错误值，不代表已有真实 SIEM 投递。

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
- 「登录会话」只列出本次进程在 Redis 里登记的登录，按签发时间倒序分页。页头说明会话缓存重启后列表会清空，历史要看活动日志。刷新接口 `POST /api/v1/auth/token/refresh` 接受 JSON body 里的 `refresh_token`（非浏览器客户端）或登录时写入的 HttpOnly cookie（浏览器，C-7）；query 传参不是有效凭据，不签发。刷新成功会轮换签发新的一对 access/refresh：同一 `sid` 的会话记录和租户索引续到新 refresh 的寿命，旧 refresh 立即拉黑失效。记录已经不在时，按这次刷新的用户和租户补上；没有 `sid` 的旧 refresh 第一次刷新也会补上。Redis 写失败时这次刷新不签发新令牌。已轮换/已拉黑的旧 refresh 再次使用按重用处理：统一 401，该 `sid` 的所有 access 和 refresh 一并吊销，活动日志写 `auth.refresh.reused`（不含令牌原文）。登出 `POST /api/v1/auth/logout` 允许已过期的 access token（仍校验签名与会话归属），access 过期的用户也能吊销自己的会话；控制台已接入自动刷新：业务请求 401 时 single-flight 刷新并重试一次，刷新失败清理本地会话回到登录页，详见 [API 文档](api.md)。管理员可以强制下线，包括自己的当前会话；下线后该 `sid` 的访问令牌和 refresh（含轮换后新签发的）立即失效。踢自己会回到登录页。非管理员看不到操作列。Redis 不可用时不能登录、不能列出或踢下线。Redis 丢数据后，已踢下线的标记也会消失，对方在令牌过期前可能恢复访问；这时以活动日志为准，必要时让用户重新登录并再次下线。经反向代理时，列表里的 IP 是代理地址。
- 「在线 PAM 会话」是资产连接会话，不是登录会话。接口仍是 `GET /api/v1/audits/online-sessions`。
- 资产创建、更新、删除，账号创建、更新，以及发起凭据轮换，会在业务提交成功后写入操作日志。账号更新只记录改了哪些字段，不记录字段值。审计写失败不会让已经成功的操作返回 500。
- 审计页「报表中心」可运行 `audit-summary` / `soc2-access` 模板，结果不含 metadata / message / resource_id / session_id。
- SOC2 合规报表导出只返回事件 ID、hash chain 边界、签名和 WORM 归档元数据，不返回原始 metadata、message、resource_id 或 session_id 明细。
- 正式 #t54 云签章配置 `COMPLIANCE_REPORT_SIGNER_PROVIDER=aws-kms`（AWS KMS MAC）。`external-hmac` / `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 仅开发边界，**不算**云 KMS 签章；C-5 起生产（`APP_ENV=production`）强制 `aws-kms`，配置 `local-hmac`/`external-hmac` 启动即失败。篡改报表摘要后 `verify` 必须失败。
- 个人偏好移至工作台，设置页提供资源标签、白名单系统配置和泄露密码库（只展示 SHA-256）。
- 本地密码历史：自助改密与管理员重置本地影子时拒绝复用当前或近 5 条；错误文案「不能使用最近用过的密码」；响应不回显 hash。

### 审计账本加固（C-3）

- **配置**：`AUDIT_CHAIN_HMAC_SECRET` 为审计链专用 HMAC 密钥，独立于 `SECRET_KEY`。生产（`APP_ENV=production`）必须显式设置且 ≥32 字符、不同于 `SECRET_KEY`，缺省/弱值/复用都会启动失败；开发/测试留空时用代码内公开的确定性常量。Helm 经 `secret.auditChainHmacSecret`（或 `existingSecret` 的 `AUDIT_CHAIN_HMAC_SECRET` 键）注入。`AUDIT_CHAIN_ANCHOR_EVERY_N_EVENTS`（默认 1，最小 1）控制每 N 条事件同事务锚定一次，首条必锚定。`AUDIT_SIEM_DELIVERY_*` 控制 outbox 循环（`AUDIT_SIEM_DELIVERY_ENABLED` 默认 true、interval 30s、batch 20、timeout 5s、max_attempts 3、retry 300s、锁 TTL 120000ms，锁 TTL 必须大于 batch×timeout×1000）。
- **迁移**：`c3v1a2b3c4d5`（接在 `b7v1a2b3c4d5` 后，C-6 前为唯一 head）为 `audit_events` 增加 `hash_algorithm`（存量行 server_default `sha256`，新事件 `hmac-sha256`），并新建 `audit_chain_anchors` 锚定表（`UNIQUE(tenant_id, sequence_number)`）。downgrade 删锚定表与算法列，不删事件行；回滚后新链校验与锚定随之失效，回滚前评估。
- **运维校验**：`python -m app.cli verify-audit-chain --tenant-id <id>` 只读校验整条租户链（序号连续、哈希衔接、按算法重算、锚定一致）。输出只含计数、稳定问题码、序号与事件/锚定 ID；一致退出码 0，异常退出码 1。纯 legacy 链（C-3 前写入、无锚定）不报 `ANCHOR_MISSING`。
- **排障**：`AUDIT_CHAIN_EVENT_HASH_MISMATCH` 表示某行内容被改或密钥不匹配（换密钥后旧 HMAC 行无法用新密钥重算，见 runbooks 密钥轮换）；`AUDIT_CHAIN_TAIL_TRUNCATED`/`AUDIT_CHAIN_ANCHOR_EVENT_MISMATCH` 表示尾部事件被删或回滚；`AUDIT_CHAIN_APPEND_CONFLICT` 表示并发首写重试耗尽（未写入、链未破坏，调用方按审计失败语义记日志）。`dead_letter` 事件不再自动重试，需人工核查下游后处置。

### 字段加密密钥与 fail-closed（C-4）

- **配置**：`FIELD_ENCRYPTION_KEYS` 是字段加密专用密钥环（`key_id=密钥材料` 逗号分隔），独立于 `SECRET_KEY`，覆盖 `users.totp_secret`、`oidc_providers.client_secret_encrypted`、`oauth2_providers.client_secret_encrypted`、`radius_providers.secret_encrypted`、`webhook_endpoints.credential_encrypted`。key_id 限 `[A-Za-z0-9_-]{1,32}`（`legacy` 保留）；密钥材料必须是 32 字节（64 位 hex 或 base64/base64url）。生产必须显式设置：缺失、弱值（可枚举字节）、与 `SECRET_KEY` 相同或同源（`sha256(SECRET_KEY)`）都启动失败；开发/测试留空时用代码内公开的确定性常量，不静默降级为 `SECRET_KEY` 派生或无密钥。`FIELD_ENCRYPTION_ACTIVE_KEY_ID` 指定新密文使用的 key（单密钥可留空，多密钥必填）。Helm 密钥只进 Secret（`secret.fieldEncryptionKeys`），key_id 与 legacy 开关进 ConfigMap。启动校验失败只输出稳定码与配置项名（`Settings` 已设 `hide_input_in_errors`），不把密钥材料或 `SECRET_KEY` 回显进异常文本与 stderr。
- **密文格式**：新写入固定 `v1:<key_id>:<base64url(nonce||ciphertext)>`，AES-256-GCM AEAD、随机 12 字节 nonce；解密按密文自带 key_id 在密钥环中选密钥。空字符串/NULL 语义不变（原样返回，不算错误）。
- **存量兼容**：无前缀 legacy 密文（`base64url(nonce||ct)`，密钥 `sha256(SECRET_KEY)`）在 `FIELD_ENCRYPTION_LEGACY_ENABLED=true`（默认）时仍可读，升级不会让既有 TOTP/OIDC/OAuth2/RADIUS/通知凭据失效。`FIELD_ENCRYPTION_LEGACY_KEY` 可显式指定 legacy 密钥材料。**废除条件**：`rotate-field-encryption --dry-run` 报告 `rotated=0` 且 `failed=0`（即无 legacy/旧 key 存量）后，才可移除旧 key 或把开关设为 `false`；此后 legacy 密文按解密失败拒绝。
- **fail-closed 语义**：`decrypt_field` 失败不再静默返回密文，而是抛 `FieldDecryptionError`，消息只有稳定码（`FIELD_CIPHERTEXT_MALFORMED`/`FIELD_KEY_UNKNOWN`/`FIELD_DECRYPTION_FAILED`/`FIELD_LEGACY_DECRYPTION_DISABLED`），不含密钥、明文或原始密文。各调用点对外口径：TOTP 校验按验证码错误拒绝（`verify_totp` 返回 False，启用/停用 TOTP 报「TOTP 验证码错误」）；RADIUS 回落按「用户名或密码错误」401 且不向 RADIUS 服务器发包；OIDC 回调失败重定向并在服务端记 `OIDC_CLIENT_SECRET_UNDECRYPTABLE`；OAuth2 start/callback 失败重定向并记 `OAUTH2_CLIENT_SECRET_UNDECRYPTABLE`；邮件/短信 MFA 网关报 `EMAIL_MFA_CHANNEL_UNAVAILABLE`/`SMS_MFA_CHANNEL_UNAVAILABLE` 且不外呼；通知渠道投递报 `CHANNEL_CREDENTIAL_UNDECRYPTABLE`，按既有重试/死信处置，`notification_deliveries.last_error` 只留该稳定码。任何路径都不会把密文当秘密继续认证或连接。
- **迁移与列宽**：C-4 不新增迁移（C-4 当时唯一 head 为 `c3v1a2b3c4d5`，C-6 起为 `c6v1a2b3c4d5`）。已验证 `users.totp_secret` 的 `String(200)` 足够：TOTP 种子固定 32 字符，最长 key_id（32 字符）下密文约 116 字符；其余加密列都是 `Text`。
- **轮换与重加密**：`python -m app.cli rotate-field-encryption [--dry-run] [--batch-size N]`（默认 200）按主键分批扫描上述五列，把 legacy/旧 key 密文用 active key 重加密；已是 active key 的跳过，重复执行无副作用。同 key 密文会做**只验不改**的 AEAD 校验：解不开的损坏行计入 `failed` 与稳定码（不算 `current`，dry-run 同样识别），因此「dry-run `rotated=0` 且 `failed=0`」不会被损坏密文骗过。单行解密失败只计数并保留原值，批内成功行照常提交；扫描后值被并发改写时乐观守卫不命中、不覆盖。输出只含表名/列名、计数与稳定码，不含密文、明文、密钥材料或 key_id；存在失败行退出码 1。完整步骤与旧密钥废除前置条件见 [runbooks](runbooks.md)「字段加密密钥轮换与存量重加密（C-4）」。
- **边界**：其它仍由 `SECRET_KEY` 派生的用途不在 C-4 范围内（SSH CA master key、账号备份封存、邮件/短信验证码 HMAC、本地 KMS fallback、`session_runtime`/worker 装配传参），语义未改，保留为后续独立密钥化任务（各有存量数据/签名兼容约束）；清单与归属结论见任务书第 4 节第 50 条。合规报表 `local-hmac` 签章的生产使用已由 C-5 禁止（见下节），开发/测试边界保留。

### 合规报表生产护栏（C-5）

- **生产强制**：`APP_ENV=production` 时 `COMPLIANCE_REPORT_SIGNER_PROVIDER` 必须 `aws-kms`（拒绝 `local-hmac`/`external-hmac`），`COMPLIANCE_REPORT_WORM_ARCHIVE_PROVIDER` 必须 `external-http`（拒绝 `memory`）。`external-http` 启动即校验 `COMPLIANCE_REPORT_WORM_ARCHIVE_URL` 为 `https://`、`COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 非空、`COMPLIANCE_REPORT_WORM_ARCHIVE_TIMEOUT_SECONDS > 0`；`aws-kms` 必填 key_id/region（可回落 `KMS_KEY_ID`/`KMS_AWS_REGION`）、endpoint 设置时 HTTPS、MAC 算法非空。任一不满足启动 fail-fast，报错只含配置项名与稳定说明，不回显密钥材料。开发/测试维持 `local-hmac` + `memory` 默认。**Compose 生产部署必须在 `.env` 显式设置 `APP_ENV=production`**（compose 不内置该默认，`.env.example` 为本地开发示例；未显式设置则护栏不生效、仍是开发默认），见 [install.md](install.md)「合规报表生产护栏（C-5）」。
- **Helm 分流**：非敏感配置经 `config.complianceReport*` 进 ConfigMap；`COMPLIANCE_REPORT_WORM_ARCHIVE_TOKEN` 与 `COMPLIANCE_REPORT_EXTERNAL_HMAC_SECRET` 只经 `secret.complianceReportWormArchiveToken`/`secret.complianceReportExternalHmacSecret`（或 `existingSecret` 同名键）进 Secret。chart 默认生产安全形态（signer `aws-kms`、WORM `external-http`），必填运维值未填写时启动（含 migrate hook Job）fail-fast。配置表见 [install.md](install.md)「合规报表生产护栏（C-5）」。
- **SIEM outbox 事务边界**：worker 按「短事务 claim+commit → 事务外投递 → 短事务更新」处理（C-3 审核 P2-1 修复）：claim 递增 `siem_delivery_attempts` 并写可见性窗口后提交释放行锁，外部投递期间不持有数据库行/表锁，同租户审计追加不被慢外呼阻塞；更新只写 `siem_delivery_*` 列不改链字段。at-least-once 保持：投递后写回前崩溃的行在可见性窗口到期后重投（接收方按事件 id 去重）；尝试预算耗尽的崩溃残留行在 claim 阶段直接进 `dead_letter`。真实远端 SIEM HTTP/syslog/Kafka 端点仍是后续独立任务（不在 C-5 实现），内置桩 `not_configured` 诚实语义不变。
- **剩余边界**：其它 `SECRET_KEY` 派生用途（SSH CA master key、账号备份封存、邮件/短信验证码 HMAC、本地 KMS fallback、装配传参）保留为后续独立密钥化任务，语义未改（任务书第 4 节第 50 条）；历史存量 `delivered` 行（旧 no-op 桩虚报）未清洗；WORM 外部归档与云签章的现场 CMK/端点证据未验收。

### 连接器信任模型与 enrollment token（C-6）

- **强制注册**：受信任连接器只能凭一次性 enrollment token 注册。管理端 `POST /api/v1/connectors/enrollment-tokens`（`connectors:write`，按调用者租户）签发，连接器 `POST /api/v1/connectors/enroll` 凭 token 注册（无需管理 JWT，租户来自 token）。旧 `POST /api/v1/connectors/` 免 token 直建路径已移除（405/404），管理端不能再无 token 直建受信任连接器。完整流程与错误码见[连接器信任模型](connectors-trust.md)。
- **摘要存储与一次性**：新表 `connector_enrollment_tokens`（迁移 `c6v1a2b3c4d5`，当前唯一 head，接在 `c3v1a2b3c4d5` 后）只存 SHA-256 摘要（`token_digest` 唯一约束），永不存明文。明文 token（前缀 `jge_`）仅在签发响应返回一次。注册经条件 UPDATE（`used_at IS NULL`）原子消费，同一 token 并发只放行一个；校验/写库失败回滚不消耗。downgrade 删该表，不删已注册连接器。
- **绑定强制**：token 可绑定 name/environment/公钥指纹/mTLS 证书指纹/attestation nonce/digest；注册请求必须提供且完全匹配。attestation 绑定时 nonce 与 digest 必须同时出现且都匹配。token 未绑定 mTLS/attestation 时注册请求自报这些字段一律拒绝。公钥/mTLS 指纹须带 `sha256:` 前缀。稳定码：`INVALID_ENROLLMENT_TOKEN`/`ENROLLMENT_TOKEN_EXPIRED`（401）、`ENROLLMENT_TOKEN_ALREADY_USED`（409）、`ENROLLMENT_TOKEN_BINDING_MISMATCH`/`CONNECTOR_ATTESTATION_MISMATCH`（403）、`CONNECTOR_ATTESTATION_REQUIRED`/`INVALID_CONNECTOR_FINGERPRINT`/`INVALID_CONNECTOR_MTLS_FINGERPRINT`（400）。错误与日志不回显 token 明文或私钥；注册响应只含 `mtls_bound`/`attestation_bound` 布尔。
- **审计与 SDK**：签发 best-effort 写 `connector.enrollment_token.issued`（只记租户/到期/绑定布尔，不含 token/摘要），审计失败不阻断签发。`ConnectorSdkClient.issue_enrollment_token` 用管理 token 签发，`enroll` 凭 token 注册且不发送管理 bearer，`heartbeat`/`rotate_key` 保持管理 token；SDK 异常不回显 token。
- **边界**：attestation 是注册期 nonce/digest 绑定，非硬件远程证明；传输层 mTLS 终止与指纹透传由部署/网关承担；会话 connection token 签发路径未在本切片改造；过期 token 定时清理未做。

## 控制台页面模块结构与路由按需加载（E-3a）

E-3a（评估基线 Q-04/Q-05 前端部分）把两个巨型页面拆为子模块，并在路由级做 code-splitting。**行为、接口调用、权限判断、DOM 文案与可访问名称零变化**；本节只描述代码组织与构建产物口径。

- 模块布局：
  - `frontend/src/pages/SettingsPage.tsx` 只保留页面组合、顶栏与权限判定（各面板显隐仍按 `is_superuser`/权限字符串判定，辅助函数在 `pages/settings/permissions.ts`）。子模块位于 `frontend/src/pages/settings/`：`RuntimeSummaryCards.tsx`（运行时/安全/部署摘要卡）、`EndpointRoutingPanel.tsx`、`AccountTemplatePanels.tsx`、`ZonePanels.tsx`、`OverlayAclPanels.tsx`（三类 overlay ACL）、`overlayAclShared.ts`（ACL 类型/选项/文案辅助），以及既有的 OIDC/OAuth2/RADIUS/安全密钥/治理/通知/审批流/用户/用户组面板。
  - `frontend/src/pages/AssetsPage.tsx` 按空间路由组合管理或连接面板，管理权限由 `components/shell/navConfig.ts` 与 `AppShell` 判定，并继续具名导出 `WIRED_CONNECT_PROTOCOLS`、`isWiredConnectProtocol`、`connectProtocolsForPlatform`、`connectProtocolsForAsset`、`k8sConnectBlockedCopy`（自 `pages/assets/connectProtocols.ts` re-export，兼容既有引用）。子模块位于 `frontend/src/pages/assets/`：`AssetConnectPanel.tsx`（连接视图/收藏/K8s 建连弹层）、`AssetManagePanel.tsx`（树与工作区组合）、`NodeWorkspace.tsx`、`DirectAssetsTab.tsx`、`WhoCanConnectTab.tsx`、`AddGrantModal.tsx`、`CreateNodeButton.tsx`、`connectProtocols.ts`、`treeUtils.ts`（`buildTree`/`impactCopy`）。
- 路由按需加载：`frontend/src/App.tsx` 对受保护的业务页面与个人偏好页用 `React.lazy` + 每路由独立 `Suspense` 边界懒加载，fallback 为 `role="status"` 的可访问加载态（「页面加载中…」），懒加载期间保留 AppShell 导航不整页闪烁。**登录页保留在入口 chunk 同步加载**（未认证首屏即登录页，避免再等一次动态加载）。
- 构建 chunk 口径：`npm run build` 后入口 JS 约 24 kB（gzip 约 8 kB），各路由页面为独立 chunk（如 `AssetsPage-*.js`、`SettingsPage-*.js`）；vendor 经 `vite.config.ts` `manualChunks` 拆为 `vendor-react`（react/react-dom/router）、`vendor-antd`（antd 及其 rc-*/dayjs 等依赖）、`vendor-guacamole`（图形回放）。`chunkSizeWarningLimit` 按实测最大 vendor chunk 留少量余量设定（当前 1200 kB），不用超大阈值掩盖单 chunk 过大。CSP `script-src 'self'` 下动态 chunk 同源加载，E2E `route-chunks.spec.ts` 断言未访问路由的 chunk 不提前加载、访问后同源 200。
- 未做项：不做视觉回归/截图基线、不做移动端响应式重设计、不做 vendor 以外精细打包调优；真实生产 nginx/HTTP2/弱网下动态 chunk 首屏与缓存未现场验收。无障碍基线与管理界面分区体验属 E-3b。

## 无障碍基线与管理界面分区（E-3b）

E-3b（评估基线 Q-05）在 E-3a 拆分后的模块结构上补齐控制台无障碍基线与管理界面分区体验。**不改后端接口与权限语义**；菜单收敛（C-7）、登录令牌模型与 refresh 行为（B-2）保持不变。

- `Sidebar` 提供「主导航」，当前链接带 `aria-current="page"`。`AppShell` 的「跳到主要内容」链接（`.jg-skip-link`）在键盘聚焦时可见，回车把焦点移入 `<main id="jg-main-content" tabindex="-1">`。全局 `:focus-visible` 提供可见焦点环。路由加载时使用 `role="status"`，会话恢复时用 `aria-live="polite"` 播报「正在恢复登录状态…」。可访问名称随界面语言切换。
- 收藏星标按钮带 `aria-label`（收藏/取消收藏），账号托管和 SSH CA 等操作按钮带 `aria-label` 或可见文字。装饰性图标与菜单图标使用 `aria-hidden`，避免读屏重复播报。资产视图切换由侧栏「切换空间」单选组提供，工作台用于连接，控制台用于管理。侧栏折叠时，切换按钮读出目标空间。
- 表单与反馈：登录页表单 label 由 antd Form 正确关联，错误提示 `role="alert"`，提交期间有 `role="status"` 可读状态；加载/空态 `role="status"`（`DataState`），错误态 `role="alert"`。所有经 `useApiMessage` 的保存/操作 toast（SSO 保存、通知渠道等）同步播报到全局 `aria-live="polite"` 区（`components/LiveRegion.tsx`），视觉提示不丢失。弹窗/抽屉均有可访问名称；图形重放弹层用隐藏标题头（`title="图形会话重放窗口"` + `styles.header display:none`）给 `role="dialog"` 命名，外观不变。
- Wave 3 设置分区导航按权限显示，`?section=` 标记当前分区。桌面使用上下方向键和 Enter 操作菜单，`aria-controls` 指向当前内容区，选中项标注 `aria-current`。小屏使用分组下拉框。
- 已知未做项：Wave 3 检查渲染文本的对比度，尚未做全站 WCAG 逐条审计或 axe 全规则扫描；屏幕阅读器（NVDA/VoiceOver）真实设备、高对比模式、移动端触控/响应式未现场验收；未做动态对比度/全页面人工无障碍走查。测试口径见 [测试指南](testing.md)「无障碍基线与管理界面分区（E-3b）」。

## 运维门禁

- 本地快速检查优先运行 `git diff --check`。
- 后端改动在 `uv sync --frozen --extra dev` 重建的锁定环境里运行 `ruff check .`、`mypy app` 和 `pytest -q`；依赖或 dev 工具版本变更后须 `uv lock` 刷新并通过 `uv lock --check`（C-1，见 [安装手册](install.md)「本地开发与依赖锁定」）。
- 前端改动运行 `npm run lint`、`npm run typecheck`、`npm test -- --run` 和 `npm run build`。
- 部署/Helm 改动运行 `docker compose config`、`helm lint deploy/helm/janusgate` 和相关 Phase 5 smoke 脚本。
- 迁移与真库门禁（C-2）：`scripts/check-migrations.sh` 默认走临时 sqlite；设 `JANUSGATE_PG_MIGRATION_URL` 时对真实 PG16 执行 upgrade head → alembic check → downgrade base 并校验 GIN 表达式索引/租户列真实建/删。CI backend-quality 带 PG16+Redis7 service，pytest 设 `JANUSGATE_REQUIRE_REAL_SERVICES=1` 强制 `tests/test_real_services_integration.py` 真实执行（无服务即失败，非 skip）；本地无服务时优雅跳过。详见 [安装手册](install.md)「真实 PG/Redis 集成测试（C-2）」与 [runbooks](runbooks.md)「真实 PG/Redis 门禁与集成测试（C-2）」。

## 截图证据

- Audits - SOC2 report export：确认报表摘要、下载动作和签名摘要可见，且不展示原始审计 metadata。
- Sessions - recording command timeline：确认录制命令时间线和脱敏输出可见，且不展示原始 secret。
- Tenancy - organization inventory：确认 Organization、Team、Project 和租户边界可见，且不出现跨租户或真实客户域名。
- Accounts - credential rotation custody：确认 Vault secret 引用、轮换记录和调度动作可见，且不出现凭据明文。
- SSH CA - trust bundle and certificates：确认 SSH CA、公钥 trust bundle 和 issued certificate 可见，且不出现 CA 私钥或 Vault 私钥引用。


## 登录申请与资产登录复核

控制台「审批流」可配置「登录申请」和「资产登录复核」，同一类型最多启用一条，只绑定用户。登录或资产登录 ACL 可选择「复核」。登录页提示「当前登录需要管理员复核」时，可提交登录复核申请。前端不在复核状态中保存密码。服务端返回短期 `review_token` 时仅提交令牌，现有服务要求重新输入密码。已有待审申请时显示已提交状态。资产连接受限时可填写理由申请资产登录复核。通过后需在 8 小时内自行重新登录或连接。申请和口令登录共用用户名与 IP 限额。

## 终端授权与凭据

创建账号时可直接输入登录密码，SSH 还支持粘贴多行私钥或通过「从本地文件读取」按钮选择不超过 64 KB 的文件。加密私钥可填写导入口令。保存后不回显明文。编辑默认保留原凭据，引用摘要仅在 ID 超过 4 个字符时显示末 4 位。选择替换或变更类型时需录入新值并确认。外部 Vault 默认使用引用 ID，写入能力以服务端返回值为准。

连接抽屉显示剩余次数和授权到期时间。多次授权仅剩一次时显示「最后 1 次」，距到期不超过 15 分钟时优先显示「即将失效」。这两种情况下均可提前申请。上次授权已耗尽或已过期时，原因单独显示在申请表上方。

高危资产需要命令拒绝或复核时，请使用[按行受控策略](connectors-ssh.md)。原始终端和回放从本站加载 JetBrains Mono 400、600 子集，中文使用系统回退字体。字形来自 JetBrains Mono v2.304，发行包中的 `fonts/JetBrainsMono-OFL.txt` 随字体一同提供。

本地终端与图形录像使用专用目录。服务新建的录像根目录、租户目录和协议目录权限为 `0700`，临时文件、封存文件和清单为 `0600`。预先挂载的卷根目录和历史文件请由管理员核查权限。原始终端流或录像失败时，服务关闭会话，错误日志仅记录异常类型，避免输出敏感内容。

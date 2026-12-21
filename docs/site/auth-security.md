# 认证安全：令牌存储、Cookie、安全响应头与菜单权限（C-7）

本页覆盖基线 S-08（令牌存 localStorage、后端无 CSP/安全响应头）与 Q-05（无权限菜单收敛、过时 Phase 3 MVP 标识）的整改结论、实现与残余风险。对齐 B-1/B-2/B-3/B-5/C-2 的既有语义，不回退。

## 1. 令牌存储评审结论

### 方案对比

| 方案 | 说明 | 结论 |
|------|------|------|
| 维持 localStorage 双令牌 | 实现最简单，但任何 XSS 都能直接读走 access 与 refresh，refresh 寿命 7 天，泄露即可长期续期 | 拒绝（基线 S-08） |
| sessionStorage | 仅缩短存活窗口，XSS 同样可读，且刷新页签即丢会话 | 拒绝 |
| access 内存 + refresh HttpOnly Cookie（选定） | access 只存 React state/ref，页面刷新即失；refresh 由后端 HttpOnly Cookie 承载，JS 不可读，XSS 无法直接窃取 refresh；刷新页签经 cookie 静默恢复会话 | 采纳 |
| 全 Cookie（access 也走 Cookie） | 需要全面改造 Authorization 头与 CSRF 防护，API 客户端兼容成本高 | 本期不做 |
| BFF 代理会话 | 服务端持有令牌，浏览器只有会话 cookie；需要新增会话存储与代理层 | 超出本期范围 |

### 选定方案的语义

- **access token 仅内存**：`frontend/src/auth/AuthContext.tsx` 用 state + ref 保存，`ApiClient` 经 `getToken()` 读取。全仓库不再把 `janusgate-access-token` / `janusgate-refresh-token` 写入 localStorage 或 sessionStorage（测试以 `Storage.prototype.setItem` 监听断言）。页面偏好、DEV 截图 fixture 等非令牌存储保留。
- **refresh token 走 HttpOnly Cookie**：后端在真正交付令牌对的响应上写 cookie；前端刷新请求 `credentials: 'include'`、空 JSON body（`{}`），不读取也不保存 refresh token。
- **会话恢复**：`AuthProvider` 挂载时尝试一次 cookie 刷新（`restoring` 状态），成功后拉 `/auth/me`；期间路由守卫不跳登录页。失败则回到未登录态。
- **透明刷新（B-2 语义保持）**：业务请求 401 → single-flight cookie 刷新 → 重试一次；刷新失败清理内存会话并登出（吊销 sid），不递归刷新。登录/2FA/SSO 换票/安全密钥/通行密钥登录/refresh/logout 自身的 401 不触发刷新。
- **登出**：携带内存 access（允许过期）调用 `/auth/logout` 吊销 sid；无论成功、失败还是网络异常都清理内存态。后端无论成功还是异常都在响应上清 cookie。

### 兼容策略

- `TokenResponse` 仍返回 `refresh_token` JSON 字段，**非浏览器 API 客户端**可继续用 body `refresh_token` 刷新（B-1 契约不回退）。浏览器前端忽略该字段，不持久化。
- `/auth/token/refresh` 请求体可选：body 带 `refresh_token` 走 body 路径；body 缺省或缺字段时读 cookie。两条路径共用轮换/拉黑/重用检测/吊销 sid/Redis 失败不签发语义。
- **query 传参仍不是有效凭据**：query 里的 `refresh_token` 永不参与认证；无 body 凭据也无 cookie 时返回 401。

## 2. Refresh Cookie 属性与 CSRF

| 属性 | 值 | 说明 |
|------|----|------|
| 名称 | `janusgate_refresh` | 值为 refresh JWT 本体 |
| HttpOnly | 是 | JS 不可读，XSS 无法直接窃取 |
| SameSite | Strict | 跨站请求不携带 cookie |
| Path | `/api/v1/auth` | 覆盖 refresh 与 logout 的最小路径，其它 API 不带 cookie |
| Secure | `APP_ENV=production` 时是 | 开发/测试 http 可用；生产必须 HTTPS |
| Max-Age | `REFRESH_TOKEN_EXPIRE_DAYS × 86400`（默认 7 天） | 与 refresh 有效期一致；每次刷新重写 |

- **写入点**：`/auth/login`、`/auth/login/2fa`、`/auth/token/refresh`（成功）、`/auth/oidc|oauth2|cas|saml/exchange`（kind=tokens）、通行密钥登录、安全密钥登录。SSO 回调把令牌存进一次性票据，cookie 在 exchange 交付响应上写。**2FA 中间挑战（requires_2fa）不写 cookie**。
- **清除点**：refresh 任何 ≥400 响应（含依赖层 401 与 body 校验 422）、logout 的所有响应（204/401/503），由 `AuthCookieHygieneMiddleware` 在响应出口统一以相同属性清除（Max-Age=0）。
- **CSRF 防护**：主防线是 SameSite=Strict——跨站请求根本不携带 cookie。辅助防线：cookie 路径拒绝**携带**非 JSON Content-Type 的请求（跨站表单与带 body 的 no-cors fetch 只能发 form/text 类型）；注意无 body 的 no-cors POST 不带 Content-Type，服务端会放行该请求形态，其跨站拦截仍完全依赖 SameSite=Strict。跨站 JSON fetch 触发 CORS 预检，被 `CORS_ORIGINS` 白名单拦截。refresh/logout 不接受 GET（OPTIONS 预检与 GET 405 不清 cookie）。
- **不回显**：cookie 内容不出现在任何响应 body 或日志；错误响应统一文案。

## 3. 后端统一安全响应头

`backend/app/core/security_headers.py` 的纯 ASGI 中间件覆盖 API、`/health`、`/health/ready`、已处理错误响应（401/403/404/422/503）与 CORS 预检，全部 setdefault 不覆盖已有头：

- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`（API 不渲染 HTML 的保守值）
- `Strict-Transport-Security: max-age=31536000; includeSubDomains`——仅 `APP_ENV=production`（HTTPS 由网关/Ingress 终止）。未加 preload。
- `Cache-Control: no-store`——仅 `/api/v1/auth` 前缀响应。

未处理异常由该中间件在响应开始前兜底：发出统一 ErrorResponse 形状的 500（`INTERNAL_ERROR`，响应不回显异常原文/堆栈；服务端日志以 `exc_info=True` 保留完整 traceback 供生产定位），带齐安全头；外层 cookie 清理中间件能看到该 500，refresh/logout 的未处理异常同样清 cookie。响应已开始后的异常无法再补头，原样上抛。开发态 Swagger UI（`/docs`、`/redoc`、`/openapi.json`）豁免 CSP（否则 UI 资源被阻断），其余头照常；生产这些路由本就关闭（`docs_url/redoc_url=None`），不豁免。前端静态资源的安全头仍由 `frontend/security-headers.conf` 提供（antd 需要 `style-src 'unsafe-inline'` 的既有取舍不变）；HSTS 经后端 API 响应下发后浏览器对整个主机生效。

## 4. 菜单权限收敛（Q-05）

- `/auth/me` 新增 `menu_permissions`（`UserMeResponse`），与 JWT `menu_permissions` 同口径：来自当前有效 RBAC 解析（B-3 版本一致用快照，版本不一致或缺菜单声明实时重解析）。API Key 路径同样返回。既有 `permissions` 字段不变。
- `components/shell/navConfig.ts` 根据菜单键和权限生成导航，`AppShell.tsx` 用同一份结果检查直达链接与旧书签。后端接口独立校验权限。

| 菜单键 | 工作台 | 控制台 |
|--------|--------|--------|
| 首页（不依赖 dashboard 菜单） | `/workspace/home` | `/console/overview` 需有控制台访问权 |
| assets | `/workspace/assets` | `/console/assets`、`/console/platforms` 还需超管、`admin` 或 `assets:write` |
| accounts | — | `/console/accounts` |
| sessions | `/workspace/sessions` | `/console/sessions` 还需超管、`admin`、`audits` 菜单或 `audit:read` 权限之一 |
| workflows | `/workspace/requests` | `/console/approvals`、`/console/jobs`（作业另需 `automation:read`，兼容管理员权限） |
| tenancy | — | `/console/tenancy` |
| audits | — | `/console/audits` |
| settings | — | `/console/settings`、`/console/ssh-ca` |
| rbac | — | `/console/settings`、`/console/users` |

- 超管、`admin`、持有 `users:manage` 或拥有上述控制台菜单之一的用户可以切换空间。`/console/users` 对超管、`admin` 和拥有 `users:manage` 的用户也可见。页内用户写操作需要 `users:manage`，角色读取和变更分别需要 `rbac:read`、`rbac:manage`。
- `/auth/me` 加载期间显示等待态。直接访问未授权的已知页面显示 403，未知地址显示 404。旧书签仍跳转到匹配的新地址或可用的首页。没有业务菜单时显示「没有可访问的功能」，仍可访问 `/workspace/profile` 或退出登录。
- system_admin 拥有全菜单。org_admin 有 rbac 菜单，可达 `/console/settings`，无 settings 菜单时不可达 `/console/ssh-ca`。auditor 的菜单为 dashboard/audits/sessions，普通用户为 dashboard/assets/sessions。
- 移除过时的「Phase 3 MVP」标识（AppShell Tag）与登录页文案。

## 5. 部署要求与已知边界

- **同站部署**：生产经 nginx/Ingress 把前端与 `/api` 挂同一站点（推荐）。cookie 的 SameSite=Strict 要求前端与 API 同站（same-site）；跨站部署 cookie 不生效，会话恢复失败。
- **跨源开发**：`VITE_API_BASE_URL` 指向不同源时，需该源在 `CORS_ORIGINS` 白名单且允许 credentials；localhost 不同端口属同站，cookie 可用。不同站点的跨源部署本期不支持 cookie 会话。
- **HTTPS**：生产必须 HTTPS（Secure cookie + HSTS）。开发/测试 http 下 cookie 无 Secure 属性，文档与测试明确该边界。
- **残余风险**：
  - 浏览器登录/刷新响应 JSON 仍含 `refresh_token`（API 兼容策略）。内存中的瞬时副本可被同页 XSS 读取；HttpOnly cookie 保证 XSS 无法**持久**窃取 refresh，但 XSS 仍可在会话存活期内冒用 access。CSP/输入净化是配套防线。
  - access token 存内存，刷新页签依赖 cookie 恢复；cookie 被清除（登出/失败）后需重新登录。
  - refresh 失败响应统一清 cookie：携带无效 body 凭据的请求也会清掉同浏览器有效 cookie（fail-safe 取舍，宁可重新登录）。未处理异常兜底 500 同样带安全头并清 cookie。
  - **多标签页竞态**：多个标签页同时挂载会各自发起一次 cookie refresh；由于每次刷新都轮换 refresh，窄窗口内后到请求可能携带已被轮换的旧 cookie 命中重用检测，吊销该 sid 令牌族导致两个标签页都登出。C-7 每次页面加载都轮换 refresh，提高了该窗口的暴露频率；后续可考虑短宽限窗口（旧 refresh 轮换后数秒内只拒绝不吊销）缓解，本期未实现。
  - 未做动态渗透测试；CSRF 防护依赖 SameSite=Strict 与 CORS 白名单，未引入额外 CSRF token。
  - 菜单收敛只影响导航与路由守卫，不是授权边界；越权 API 调用仍由后端权限判定拒绝。

## 6. 验证入口

- 后端：`tests/test_c7_refresh_cookie_and_security_headers.py`（cookie 全入口/属性/CSRF/清理/安全头）、`tests/test_c7_me_menu_permissions.py`（/me 菜单与 B-3 即时性）。
- 前端：`AuthContext.test.tsx`、`client.refresh.test.ts`、`App.test.tsx`（菜单收敛/路由守卫/无权限态/存储负向断言）。
- 契约：`docs/site/openapi.json`（`UserMeResponse.menu_permissions`、refresh 请求体可选）。

## 7. C-8 认证与连接器安全加固（S-12/S-13）

- **bcrypt 移出事件循环（S-13）**：`AuthService.authenticate`/`create_user`/`change_password`/`reset_local_password` 与口令历史校验的 async 调用点经 `asyncio.to_thread` 在线程池跑 bcrypt，阻塞哈希期间事件循环仍可调度其它请求。同步 `hash_password`/`verify_password` 保留供 CLI（`python -m app.cli create-admin`）与测试，口令/哈希语义不变。
- **单机 Redis socket_timeout（S-13）**：`create_redis_client` 的 `single` 模式补 `socket_timeout=REDIS_SOCKET_TIMEOUT_SECONDS`，与 sentinel/cluster 一致，避免单机连接无超时挂起。
- **TOTP 全局防重放（S-12 第 43 条剩余）**：TOTP 数学校验通过后，以 `SET NX EX` 原子标记「用户 ID + 验证码摘要」（键 `totp:used:{user_id}:{sha256}`，不存明文码，TTL 90 秒覆盖 ±1 时间窗）。同一码在窗口内重放/并发只放行一次，跨票据也共享。策略统一适用于登录 `/api/v1/auth/login/2fa` 的 totp、安全密钥 `/api/v1/auth/security-keys/step-up` 的 totp，以及启用/禁用 TOTP（`/2fa/verify`、`/2fa/disable`，真实路由均传 Redis）。失败码不标记（可重试）；Redis 不可用 fail-closed（登录 503「暂时无法登录」，step-up/启用/禁用 400），不签发/不放行、不泄露内部细节。票据一次性（B-5）语义保持：同票据重放仍在票据消费处拒 401。
- **登录限流原子化与并发预占（S-12 第 35 条）**：用户名/IP/审计去重键的 `INCR`+`EXPIRE` 合并为单条 Lua 原子完成（首次命中即设 TTL，不留无 TTL 键）。`RATE_LIMIT_LOGIN_PER_MINUTE`/`RATE_LIMIT_LOGIN_IP_PER_MINUTE` 设为 0 或负数时启动拒绝（错误只含配置项名）。口令/LDAP/RADIUS 校验前对用户名做原子并发预占（独立键 `login-rl:inflight:*`，短 TTL，finally 释放），同一用户名并发口令校验数不超过用户名限额，消除并发 bcrypt 超限；失败桶「只计失败、成功不加」语义不变，成功释放预占、失败仍计入失败桶。JSON `/login`、`/login-requests`、`/login/2fa` 的 429/503/401 状态码、正文与 `Retry-After` 口径不变，Redis 不可用 fail-closed。
- **passkey/安全密钥 sign_count 回退拒绝（S-12 第 16 条）**：已保存计数非 0 时拒绝新计数 0（不得把非 0 成功计数写回 0）；已保存 0 时仍接受 0；非 0 且 <= 已保存仍拒绝。passkey 与安全密钥登录/step-up 共享 `_binding` 路径。**有理由遗留**：`sign_count` 列 INTEGER→BigInteger 迁移（第 18 条）本期不做（uint32 > 2^31-1 真实硬件极罕见，避免本期引入新迁移）。
- **安全密钥登记清理残留会话（S-12 第 30 条）**：登记安全密钥撤销其它会话时，除推进 `sessions_revoked_at` 截止线并保留当前会话外，清理该用户其它 `login-session:{sid}` 键并从租户索引移除，避免会话列表残留。只在 DB 提交成功后清理；不误删其它用户/租户；清理失败只记异常类名，不破坏截止线与登记成功语义。
- **CAS XML forbid_dtd（S-12 第 12 条）**：`parse_cas_username` 改用 `DefusedET.fromstring(text, forbid_dtd=True)`，无实体 DOCTYPE 也拒绝（保持禁实体/外部引用）。
- **SQL Server TDS 解析（S-12 第 11 条）**：ERROR/INFO 令牌边界改为最小体 6 字节（`idx+6`），畸形 4–5 字节体不越界；LOGINACK/ENVCHANGE/DONE* 截断或长度越界显式抛 `SQLSERVER_PROTOCOL_INVALID`，不再静默停止；支持 ORDER 令牌（0xA9），含 `ORDER BY` 的查询正常返回。
- **验证入口**：`tests/test_c8_bcrypt_offloop.py`、`tests/test_c8_totp_replay.py`、`tests/test_c8_worker.py`、`tests/test_login_rate_limit_t29.py`（零/负限额、并发预占）、`tests/test_passkey_auth.py`（sign_count）、`tests/test_cas_auth.py`、`tests/connectors/test_sqlserver_proxy_parsing.py`、`tests/connectors/test_ssh_sftp.py`、`tests/test_security_key_mfa.py`（会话清理）、`tests/test_real_services_integration.py`（真实 Redis Lua/DELCONSUMER/TOTP 并发）。

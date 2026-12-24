# 测试指南（E2E 与覆盖率门禁）

E-1（评估基线 Q-03）落地：前端 Playwright E2E、前端整体与管理端覆盖率门槛、后端管理端/协作模块独立覆盖率门禁。本页说明命令、阈值、排除项与 CI wiring。任务状态以 `docs/architecture/10-master-evaluation-and-roadmap.md` 第 3.5 节 E-1 行为准。

## 前端 Playwright E2E

- 依赖：`@playwright/test`（devDependency，随 `package-lock.json` 锁定）。首次运行需下载浏览器：`npx playwright install chromium`（CI 用 `npx playwright install --with-deps chromium`）。
- 命令：在 `frontend/` 下 `npm run test:e2e`。
- 配置：`frontend/playwright.config.ts`。`testDir` 为 `frontend/e2e/`；chromium、headless、单 worker（`workers: 1`）、禁重试（`retries: 0`），保证确定性。
- 承载方式：`webServer` 先 `npm run build` 再以 `vite preview` 承载生产构建，固定临时端口 **8417**（AGENTS.md 8000-9000 规则）。preview 响应头镜像 `frontend/security-headers.conf` 的生产 nginx 安全头/CSP（见 `vite.config.ts` `preview.headers`），因此 E2E 真实验证构建产物在 CSP 下可加载。
- API 夹具：`frontend/e2e/fixtures.ts` 用 `page.route` 拦截全部 `/api` 与 `/health` 请求，按后端契约（ErrorResponse、列表 `{items,total}`、HttpOnly refresh cookie）应答，维护登录/刷新/登出会话状态机。**不依赖真实后端/PG/Redis/外网**，也不允许用 localStorage 注入令牌绕过登录（沿用 C-7 内存 access + HttpOnly refresh cookie 模型）。夹具字段逐一对齐后端真实 schema（P2-1）：资产用 `AssetResponse` 的 `platform_id`/`asset_type`/`username`/`description`/`created_at` 等、节点用 `NodeResponse` 的 `tenant_id`/`ancestor_ids`（id 为字符串）、渠道用 `WebhookEndpointResponse` 的 `tenant_id`/`signing_secret_configured`/`created_at`/`updated_at`、审计分页列表补 `limit`/`offset`；`permissions.spec.ts` 断言资产行名称/地址与平台列（由 `platform_id` 映射 platforms 夹具 name），契约漂移会被捕获。
- 用例覆盖（`frontend/e2e/*.spec.ts`）：
  - `auth.spec.ts`：未登录重定向、口令登录进入资产页、access 仅在内存（Web Storage 无令牌键、JS 读不到 refresh cookie）、错误口令契约错误、刷新页面经 cookie 恢复会话、登出吊销会话清 cookie。
  - `permissions.spec.ts`：菜单按 `menu_permissions` 收敛、未授权路由重定向到首个获授菜单、无菜单权限态与退出、获授菜单切换、资产行字段断言（名称/地址/平台列来自 `platform_id`）。
  - `settings.spec.ts`：超级管理员可见用户列表与通知渠道（数据来自管理接口契约）、受限用户看不到管理面板且管理接口不被调用。
  - `security-headers.spec.ts`：文档响应携带安全头/CSP、无 CSP 拦截与致命控制台错误、构建脚本/样式同源加载成功。
  - `wave-one.spec.ts` 通过 `jg.locale` 与 `jg.theme` 初始化浏览器偏好，验证双语、主题、审计分页、会话布局和错误重试。登录态由 API 夹具提供，禁止向 Web Storage 写入令牌。
- 产物：`frontend/test-results/`、`frontend/playwright-report/`、`frontend/blob-report/` 均已进 `.gitignore`，不提交。

## 前端覆盖率（整体 + 管理端）

- 依赖：`@vitest/coverage-v8`（与锁定 vitest 版本匹配）。命令：`npm run test:coverage`（`vitest run --coverage`）。
- 配置：`vite.config.ts` `test.coverage`。provider `v8`，`include` 为 `src/**/*.{ts,tsx}`。
- Vitest 在 jsdom 中运行真实主题计算和组件交互，关闭 Ant Design 的 CSS 变量模式，避免整页反复挂载时遍历样式节点。生产构建保留 CSS 变量，由 Playwright 在 Chromium 中验证主题、密度和响应式布局。
- 排除项：测试自身（`src/**/*.test.{ts,tsx}`）、测试基建（`src/test/**`）、入口 bootstrap（`src/main.tsx`）、纯类型声明（`src/types/**`、`src/pages/types.ts`、`src/**/*.d.ts`）。vitest 运行本身另排除 `e2e/**`（由 Playwright 承载，避免默认 include 误收 `*.spec.ts`）。
- 管理端范围：`src/pages/settings/**` 加管理导航/面板共用组件 `src/components/AppShell.tsx`、`UserSelect.tsx`、`StatusView.tsx`。`GraphicalReplayView` 属会话回放，不在管理端口径。
- 阈值（`coverage.thresholds`，按 2026-12-17 实测基线留小余量，防今后降级）：

| 范围 | statements | branches | functions | lines |
|------|-----------|----------|-----------|-------|
| 整体 | 75 | 81 | 70 | 75 |
| 管理端（各 glob 独立） | 90 | 81 | 83 | 90 |

- 实测（补管理端测试后）：整体 76.23 / 83.07 / 72.29 / 76.23，`src/pages/settings` 目录 91.97 / 83.8 / 85.81 / 91.97（statements / branches / functions / lines）。管理端测试补齐了用户组、通知渠道/订阅/站内信、审批流、治理面板、OIDC 设置卡、用户选择器、导航守卫与状态视图。

## 控制台页面模块结构与路由按需加载（E-3a）

E-3a 把 `SettingsPage.tsx`/`AssetsPage.tsx` 拆为 `pages/settings/*`、`pages/assets/*` 子模块（模块布局与无行为变化边界见 [管理员手册](admin.md)「控制台页面模块结构与路由按需加载（E-3a）」），测试与构建口径如下：

- 路由懒加载组件测试：`src/App.lazy.test.tsx` 用受控 Promise 替换页面模块，确定性断言 `Suspense` fallback 为 `role="status"` 可读加载态、未访问路由不触发模块加载、解析后渲染目标页面且导航壳保持；登录页保留入口同步加载不出现 fallback。
- 拆分面板不回归：新增 `src/pages/settings/permissions.test.ts`、`overlayAclShared.test.ts`、`SummaryCards.test.tsx`、`EndpointRoutingPanel.test.tsx`、`AccountTemplatePanels.test.tsx`、`ZonePanels.test.tsx`、`OverlayAclPanels.test.tsx` 与 `src/pages/assets/assetsUtils.test.ts`、`AssetManagePanels.test.tsx`，覆盖权限辅助、摘要卡、端点路由、账号模板、网域、三类 overlay ACL 的增删改与校验分支，以及资产树/挂载/移出/授权面板；`OAuth2SettingsCard.test.tsx` 扩展保存/复制/失败路径。既有 `mvp-pages.test.tsx` 等经 `App` 路由的覆盖保持不变。
- 覆盖率口径变化：Settings 面板代码自 `pages/SettingsPage.tsx` 移入 `src/pages/settings/**` 后纳入管理端 90/81/83/90 阈值口径（此前只受整体阈值约束）。阈值不降；补齐面板测试后实测 settings 目录 96.01/88.03/90.08/96.01、整体 87.37/85.58/84.96/87.37（statements/branches/functions/lines），均高于阈值。
- E2E：`e2e/route-chunks.spec.ts` 在镜像 nginx 的 CSP 下断言按路由动态 chunk 增量加载（未访问路由 chunk 不提前加载）、全部同源 200、无 CSP 拦截，深链 `/settings` 经 cookie 恢复后正常渲染。
- 构建 chunk 口径：`npm run build` 输出入口与各路由/vendor chunk 清单；入口 JS 由拆分前单文件约 1536 kB 降至约 24 kB，最大 chunk 为 `vendor-antd`（约 1069 kB），`chunkSizeWarningLimit` 按实测留余量（1200 kB）。vendor 拆分见 `vite.config.ts` `manualChunks`。

## Wave 3 UI 一致性门禁

在 `frontend` 目录运行以下检查。CI 沿用 `frontend-quality` 作业和现有覆盖率阈值。

- G-01 运行 `npm run lint`，页面使用 DataTable，确认弹窗走 useConfirm 或 ConfirmAction。
- G-02 和 G-03 运行 `npm run check:ui-guardrails`。检查颜色、废弃样式、原生控件、静态样式和条件卸载。仅图表高度、时间轴位置和标签数据色允许标注 `jg-dynamic-style`。
- G-04 和 G-05 运行 `npm run test:coverage`，检查中英文词典、插值参数、权限、深链和状态页。
- G-06 至 G-08 运行 `npm run test:e2e`。Playwright 在 8417 端口预览生产构建，使用接口夹具。分别检查 1440、1024 和 390 像素视口下双主题双语页面的溢出、异常、文字对比度，并检查抽屉退出动画。浏览器用例不验证真实 SSH、邮件、短信或 WebAuthn 硬件。

## 无障碍基线与管理界面分区（E-3b）

E-3b 的无障碍基线与管理界面分区体验（口径与已知未做项见 [管理员手册](admin.md)「无障碍基线与管理界面分区（E-3b）」），测试与门禁如下：

- 组件测试（不新增依赖，用 Testing Library accessible role 断言，不引入 axe）：
  - `src/components/AppShell.a11y.test.tsx`：主导航/main landmark、skip link 键盘 Tab 聚焦与 Enter 跳转焦点、`aria-current="page"`、用户加载态 `aria-live` 可读文案、无菜单权限态可访问。
  - `src/components/LiveRegion.test.tsx`：全局 polite 播报区、`useApiMessage` 成功/失败反馈同步播报、卸载后不再接收。
  - `src/components/StatusView.test.tsx` 扩展：加载/空态 `role="status"`、错误态 `role="alert"`。
  - `src/pages/LoginPage.a11y.test.tsx`：label 关联输入框、登录错误 `role="alert"`、提交状态 `role="status"` 出现与移除、标题层级。
  - `src/pages/SettingsPage.sections.test.tsx` 检查权限过滤、分区深链、单面板加载和按钮名称。键盘激活和方向键回归由 `e2e/a11y.spec.ts` 覆盖。
  - `src/pages/AssetsPage.a11y.test.tsx`：Segmented 可访问名称与 `aria-checked` 当前态、资产页 button 均有可访问名称。
- E2E：`e2e/a11y.spec.ts` 新增 5 条基础 a11y smoke（landmark 存在、skip link 键盘聚焦可见并跳转、9 个核心路由无未命名 button、Settings 分区导航键盘可用且 `aria-controls` 有效、受限用户分区显隐、登录错误 `role="alert"`），E2E 14→19 条，既有 14 条保持通过，CSP 下正常。
- 覆盖率：阈值不降（整体 75/81/70/75，管理端 `src/pages/settings/**`+AppShell/UserSelect/StatusView 90/81/83/90）。E-3b 后实测整体 87.57/85.58/85.11/87.57、settings 目录 96.01/88.03/90.08/96.01（statements/branches/functions/lines），均高于阈值。
- 后端结构化门禁：`backend/tests/test_ci_deploy_gates.py::test_e3b_accessibility_baseline_wired` 与 `backend/tests/test_docs_site.py::test_e3b_accessibility_docs_are_wired` 锁定 AppShell landmark/skip-link/aria-current、focus-visible 与 skip-link 样式、Settings 分区导航结构、关键 aria-live/role=alert、LiveRegion 接线、E2E/组件测试 wiring 与文档章节；反向注入漏项可失败。
- 已知未做项：全站 WCAG 2.1 AA 逐条审计与 axe 自动扫描、屏幕阅读器/高对比/移动端现场验收、动态对比度/全页面人工走查均未做（列后续）。

## 后端服务模块结构（E-4a）

E-4a（评估基线 Q-04 后端部分）把三个巨型后端服务文件按职责拆为同目录内聚子模块，**主文件与任一子模块 ≤500 行**；函数/方法签名、pydantic 模型字段、数据库访问语义（事务/锁/顺序）、审计链 HMAC/锚定/哈希计算与校验（C-3/C-5）、稳定错误码与权限判定零变化，不新增运行时依赖、无新迁移、OpenAPI 契约不变。

- 模块布局与职责（`backend/app/api/` 下）：
  - `workflows/service.py`（门面）+ `service_models.py`（状态枚举/迁移表/pydantic 记录）、`service_protocols.py`（store/audit sink/session revoker 协议与空实现）、`service_store.py`（内存 store 与 grant 校验/消费辅助）、`service_store_sql.py`（SQLAlchemy 持久化 store）、`service_core.py`（构造/创建/提交/查询/审计发布）、`service_approval.py`（审批/拒绝/撤销、多级审批与 grant 签发）、`service_review.py`（命令复核/登录申请/资产登录复核 overlay 工单）。
  - `sessions/service.py`（门面）+ `service_models.py`（状态枚举/迁移表/记录与 `PolicyDeniedError`）、`service_protocols.py`（策略/令牌/连接器/审计/JIT 协议与空实现）、`service_helpers.py`（脱敏失败码/时间比较/令牌 TTL）、`service_policy_client.py`（`PolicyDecisionService` 适配器）、`service_token_store.py`（内存/Redis 单次消费连接令牌 store）、`service_session_store.py`（内存/SQLAlchemy 会话 store）、`service_core.py`（会话生命周期与审计）、`service_authorization.py`（连接令牌签发与图形会话授权）。
  - `audits/service.py`（门面 + 核心 `AuditService` 与单例）+ `service_compliance.py`（合规签章器与 WORM 归档）、`service_hashing.py`（链哈希/锚定计算与校验）、`service_redaction.py`（metadata 脱敏）、`service_repository.py`（append-only 事件仓库与 Schema/ORM 映射）。
- 分层边界：models 不依赖 store/service；protocols 只依赖 models；store/helpers 依赖 models/protocols；core/approval/review/authorization 按线性继承组合（`WorkflowService(WorkflowReviewMixin)`、`SessionGatewayService(SessionAuthorizationMixin)`），mixin 不反向依赖门面；audits 单例 `repository`/`siem_client`/`audit_service` 仍在 `audits/service.py` 定义，既有 `monkeypatch.setattr(audit_module, "audit_service", ...)` 与惰性导入语义不变。
- 公开导出兼容：既有 `from app.api.workflows.service import ...`、`from app.api.sessions.service import ...`、`from app.api.audits.service import ...` 全部继续可用——原 `service.py` 以 re-export + `__all__` 暴露拆分前的全部公开符号与测试引用的内部辅助（如 `_to_audit_event`、`_is_sensitive_key`、`_validate_grant_for_session`），调用方与测试导入路径无需改动。
- 结构化门禁：`backend/tests/test_ci_deploy_gates.py::test_e4a_backend_service_split_wired` 锁定三服务模块布局、主/子模块 ≤500 行、re-export 契约（含对象同一性）、分层边界与不新增第三方依赖；`backend/tests/test_docs_site.py::test_e4a_backend_service_structure_docs_are_wired` 锁定本节与任务书 E-4a 行同步。反向注入漏项（删子模块/回退巨型/断 re-export）可失败。
- 未做项：`api/auth.py`、`policy/decision.py`、`policy/command_normalization.py`、`services/automation_worker.py`、`api/acl.py`、`api/security_keys.py` 等其余巨型文件列后续结构拆分切片（避免与 E-4b 授权收敛/安全语义改动混做）；本切片仅代码结构与可维护性改进，不承诺性能/运行时行为变化。
- 现场未验收：无现场部署/压测验收；真库回归以临时 PG16/Redis7 容器在隔离锁定环境执行（端口记录见 roadmap §3.5 E-4a 行），生产现场验收仍属阶段 D。

## 后端管理端/协作模块覆盖率门禁

全局覆盖率门槛仍为 80%（CI `pytest --cov-fail-under=80`）。在此之外，E-1 对基线 Q-03 点名的低覆盖管理/协作模块设**独立行覆盖率门槛**，防止「全局达标、管理端空心」。

- 脚本：`scripts/check-admin-coverage.sh`。
  - `scripts/check-admin-coverage.sh <coverage.json>`：校验既有 `pytest --cov=app --cov-report=json:<file>` 输出（CI 复用全量 Pytest 步骤的 `coverage.json`，不重复跑全量）。
  - `scripts/check-admin-coverage.sh`（无参）：自行在 `backend/` 跑全量 pytest 生成覆盖率再校验；需锁定 venv 的 `pytest` 在 PATH，并按 CI 设置 `DATABASE_URL`/`REDIS_URL` 等环境变量（真库变量可选，未设时真库用例 skip）。
- 模块组与最低行覆盖率（阈值 70%）：`notification_fanout`、`session_sharing`、`rbac`（`app/rbac/` + `app/api/rbac.py`）、`admin_users`、`user_groups`、`governance`、`notification_channels`（`app/services/notification_channels.py` + `app/api/webhook_endpoints.py`）、`notification_rules`、`notification_subscriptions`。
- 余量口径（P3-1）：`rbac` 组实测约 70.3%，仅高于 70% 阈值约 0.3pp，属**贴线达标**——后续若 rbac 代码增行而测试未跟上，可能跌破阈值触发门禁，属预期约束而非误报；其余模块组余量充足（85%~100%）。如需更大余量可再补 rbac  resolver/repository 分支测试。
- 实测与补测试情况见任务书第 3.5 节 E-1 行（含各模块提升前后行覆盖率）。

## CI wiring

- `frontend-quality` job：保留 ESLint / typecheck / Vitest / build，新增 `npm run test:coverage`（覆盖率门槛）、`npx playwright install --with-deps chromium` 与 `npm run test:e2e`。`e2e/` 与 `playwright.config.ts` 已纳入 `tsconfig.json` include 与 `npm run lint` 目标（P3-2），不再是 typecheck/lint 盲区；fixtures 用浏览器 `btoa` 而非 Node `Buffer`，可在 DOM lib 下通过 typecheck。
- `backend-quality` job：全量 `pytest` 增加 `--cov-report=json:coverage.json`，随后 `scripts/check-admin-coverage.sh backend/coverage.json` 校验管理端模块门槛。
- 结构化门禁：`backend/tests/test_ci_deploy_gates.py::test_e1_playwright_e2e_and_coverage_gates_wired` 锁定上述依赖/脚本/配置/CI 步骤/产物忽略；`backend/tests/test_docs_site.py::test_e1_testing_docs_are_wired` 锁定本页进文档站 manifest 与导航。

## Wave 4 真实目标

CI 的 `real-target-integration` 通过独立 Compose profile `real-targets` 启动 Debian OpenSSH 和 HTTPS Keycloak。SSH 只绑定回环 8222，IdP 只绑定回环 8443。使用一次性账号口令和临时 ed25519 密钥，私钥不进入镜像，测试通过 Vault 写入凭据并核对容器公钥。重现步骤见 `.github/workflows/ci.yml` 的同名任务。请使用隔离的测试库和全新的 Compose 项目。

- `JANUSGATE_REQUIRE_REAL_SSH=1` 启用 F2-01 至 F2-08。标准 bash、dash、多行 MOTD、彩色提示符与命令归属的建连限时 15 秒。第六项覆盖 Tab、Ctrl-C、窗口尺寸、中文、vi、top、sudo 和录像完整性。最后两项验证不可达与认证失败、错误脱敏、次数与资源回收。
- `JANUSGATE_REQUIRE_REAL_IDP=1` 启用真实签名登录和票据兑换。测试专用 TLS 证书与一次性密码仅用于导入的 QA realm。
- `scripts/ci-real-targets-gate.py` 读取 JUnit 和 pytest 日志，要求八个命名 SSH 用例、真实 IdP 冒烟、至少 24 个 SAML 用例与 12 个授权用例，禁止跳过或失败。缺少目标、证书或密钥时作业失败。

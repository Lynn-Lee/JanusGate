# JanusGate 文档入口

JanusGate 后续研发推进以 [`architecture/10-master-evaluation-and-roadmap.md`](architecture/10-master-evaluation-and-roadmap.md) 为唯一权威方案。

保留的其他文档只作为 API 契约、历史评估或核心专项设计参考，不承载研发路线图、任务状态或推进顺序。如果任何文档与 `10-master-evaluation-and-roadmap.md` 冲突，以 `10-master-evaluation-and-roadmap.md` 为准。

Phase 5 #t59 文档站 foundation 从 [`docs/site/index.md`](site/index.md) 开始，覆盖安装手册、管理员手册、管理员脱敏截图证据资产、截图测试数据夹具、真实截图归档合约、API 文档入口、操作 runbook、操作证据 manifest、license operations evidence manifest 和 runtime alert evidence manifest；OpenAPI JSON 通过 `scripts/export-openapi-json.sh` 自动生成。静态发布包可通过 `scripts/build-docs-site.sh dist/docs-site` 生成，CI 会执行该 smoke，确保文档入口、runbook、截图证据资产、截图 fixture、截图 archive manifest、操作 runbook evidence manifest、license operations evidence manifest、runtime alert evidence manifest 和 OpenAPI schema 可一起交付。截图证据已覆盖 License / Edition、审计报表、会话回放、Tenancy、账号轮换和 SSH CA。截图 capture 模式已支持 fixture-driven 前端 mock：浏览器注入脱敏 API 响应、按 evidence 执行页面操作，并在截图前校验 must_show/must_not_show 合约；真实浏览器 PNG 已完成刷新，产物位于 `docs/site/assets/screenshots/live-screenshots/*.png`，现有 SVG 继续作为静态发布包脱敏基线证据；`docs/site/fixtures/admin-screenshot-archive.json` 固定真实运行环境截图归档时的 route、静态 SVG artifact、live PNG artifact、回归来源和 `JANUSGATE_FRONTEND_BASE_URL` 捕获入口。

Phase 5 #t55 性能证据归档合约位于 [`performance/phase5-load-test-evidence-template.json`](performance/phase5-load-test-evidence-template.json)，用于真实 endpoint mix 压测后记录目标环境、runner 配置、聚合结果、容量模型结果和 artifact manifest；`scripts/phase5-load-test-evidence-smoke.sh` 会校验必填字段、`field_acceptance` 与敏感字段名边界；无真实压测 URL 时保持 FIELD BLOCKER /「代码已合入，现场未验收」。

Phase 5 #t57 发布演练证据契约位于 [`site/fixtures/release-drill-evidence.json`](site/fixtures/release-drill-evidence.json)，覆盖版本门禁、helm upgrade/rollback、破坏性迁移边界与 `studio_redacted_drill`；现场演练脚本为 `scripts/phase5-release-upgrade-rollback-drill.sh`。

Phase 6 专项文档以 [`site/index.md`](site/index.md) 的导航为完整清单，并随 `scripts/build-docs-site.sh` 拷贝进 `manifest.json`。其中包括 SSH / K8s / 数据库 / 图形通道、网域、ACL、资产树、RBAC、资产类型与协议、审计类型、作业中心、通知渠道、平台治理、账号自动化，以及 RADIUS、邮件验证码、短信验证码、CAS、通行密钥和 SAML2。`architecture/00-final-evaluation.md` 保留 JumpServer 问题清单，并写明 JanusGate 当前代码如何处理这些问题。`02`、`03`、`04`、`06`、`08`、`11`、`12` 描述当前实现。图形通道还没在真实 Windows 上验收的部分见 `architecture/13-phase6-t70-integration.md`。

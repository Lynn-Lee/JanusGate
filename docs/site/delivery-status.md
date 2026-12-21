# 交付状态看板（E-6a/E-6b）

> 本页是**人工可读快照**，权威状态仍以研发任务书 `docs/architecture/10-master-evaluation-and-roadmap.md`（§1 统计 / §3.5 切片状态 / §5 功能等价）为准；刷新以 roadmap §1 最终工作区实测为准。许可口径见 [许可合规与待决策事项](license-compliance.md)（Apache-2.0 开源决策与未完成法务事项），本页不把代码落地写成「已交付 / 已验收」。

## 双口径说明

- **代码侧完成度**：下列整改切片的代码与测试已落地并通过独立审核，已提交 `dev` `f0845171e`（基线 `dev` `e4c0276d0`）。代码侧完成 ≠ 可交付。
- **可交付 / 现场验收完成度**：阶段 D 现场验收（D-1~D-9 / R-D / T-D 等）**仍为 todo**。未经现场环境验证与人工签字，任何切片不得写成「已交付 / 已验收」；本看板如实区分两个口径。

## 切片状态汇总（代码侧）

| 切片 | 主题 | 代码侧状态 | 现场验收 |
|------|------|------------|----------|
| A-1~A-5 | 部署迁移/就绪、bootstrap CLI、前端部署产物、API Key 等 | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| B-1~B-7 | refresh 轮换、权限即时性、命令过滤加固、2FA 原子消费、审计收口、租户修复 | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| C-1~C-9 | 锁定门禁、真库 PG/Redis、审计账本、字段加密、合规护栏、连接器信任、令牌存储、S-12/S-13、死依赖清理 | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| E-1 | Playwright E2E 与覆盖率门禁 | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| E-2a~E-2c | 保留清理、备份恢复演练、结构化日志/OTel | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| E-3a/E-3b | 前端拆分/路由懒加载、无障碍基线 | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| E-4a~E-4c | 后端结构拆分、admin 通配符收敛、RLS 评估（E-4c 仅评估/ADR 文档与门禁，不实施） | 完成，已通过独立审核（已提交 dev `f0845171e`） | todo |
| E-5a~E-5d | 通知模板/投递报表、自定义 SQL 报表、资源标签扩展、组织切换 | 完成，已通过独立审核（已提交 dev `f0845171e`；E-5b/E-5d 首轮 FAIL 修复后复审通过） | todo |
| E-6a | 许可事实统一与交付状态看板（本页 + 许可合规页 + docs/ci 门禁，纯文档不改运行时） | 文档与门禁已落地（已提交 dev `f0845171e`） | 不适用（纯文档切片） |
| E-6b | Apache-2.0 开源口径落地与 #t58 商业授权下线 | 代码、测试与文档已落地在工作区（独立审核 PASS；已提交 dev `65135833b`） | 不适用（许可/功能下线切片） |
| 阶段 D（D-1~D-9 / R-D / T-D） | 现场部署与验收 | 未开始 | **todo** |

## 功能域等价口径

**0 个功能域等价、19 个部分实现**（引用 roadmap §5；纳入目标的 19 个功能域都有可运行实现，没有一个达到等价）。缺口列仍有纳入范围内的剩余项时，功能域保持部分实现，不标等价。

## 验证快照（最终工作区实测与可复现命令）

E-6b 为许可口径落地与商业授权下线切片：删除 license 模块/路由/模型/前端卡片，新增删表迁移 `e6b1a2b3c4d5`，OpenAPI 重新导出。下表「本切片复核」为 E-6b 收尾在 uv 锁定临时环境（`UV_PROJECT_ENVIRONMENT=/tmp/janusgate-e6b-venv uv sync --frozen --extra dev`，122 包；本机 backend/.venv 失效缺依赖，未使用）的实测；「最近全量」引用 E-5d 收口全量复测（真 PG16/Redis7、`JANUSGATE_REQUIRE_REAL_SERVICES=1`，记录见任务台账 E-5d 行），E-6b 全量结果见下表与任务书。

| 项 | 数值 | 口径 / 可复现命令 |
|----|------|--------------------|
| 后端测试收集 | 2717 collected（E-6b 净减 13 条：删 license 契约测试 11 + rbac 参数化 2） | 本切片复核：`backend/` 下 `python -m pytest --collect-only -q -p no:cacheprovider` |
| 后端全量通过率 / 覆盖率 | 2696 passed / 1 failed（既有 flaky `test_concurrent_last_key_deletes_lock_the_user_row`，单跑复测 3 连过）/ 20 skipped（真库集成，本机无 PG/Redis）/ 覆盖率 85.27%（E-6b 本机锁定环境实测） | 本切片复核：`pytest --cov=app --cov-report=json -q -p no:cacheprovider`（uv 锁定环境）；flaky 见「已知边界」 |
| 管理端覆盖率门禁 | 9 个模块组阈值 70% 通过（最低 rbac 72.00%） | 本切片复核：`scripts/check-admin-coverage.sh /tmp/janusgate-e6b-coverage.json`（消费本切片全量 coverage.json） |
| 前端单测 / 覆盖率 / E2E | 284 条单测（E-6b 移除 6 条 License 用例）；整体覆盖率 88.24/85.3/85.71/88.24、settings 管理端目录 96.00/86.76/90.23/96.00（审核复算口径，阈值不降）；E2E 21 条（Playwright chromium，契约夹具） | 本切片复核：`npm --prefix frontend run test:coverage` / `run test:e2e` |
| 迁移 | E-6b 时唯一 head `e6b1a2b3c4d5`，51 versions。Wave 3 工作区为 `w3a1a2b3c4d5`，52 versions | 本切片复核：`scripts/check-migrations.sh`（sqlite 链路） |
| OpenAPI | `docs/site/openapi.json` 216 路径 / 293 操作，sha256 `5f4eaea85aa39cd353cc8ce760a9dae66f6f6e53d04e9b39a5cb420dbb9e8d5f` | 本切片复核：`scripts/export-openapi-json.sh` 两次导出 sha256 一致（E-6b 移除 license 两路径与 LicenseSummary/LicenseConfigRequest schema） |
| 后端依赖锁定 | uv lock 122 包 | 本切片复核：`backend/` 下 `uv lock --check` |
| 文档站 | 35 页（manifest==实际 md，死链 0） | 本切片复核：`scripts/build-docs-site.sh <输出目录>` |
| docs/ci 门禁 | `test_docs_site.py` + `test_ci_deploy_gates.py` 81 条全部通过（E-6a 两条门禁原位改写为 E-6b 口径，含反向注入自证） | 本切片复核：`python -m pytest tests/test_docs_site.py tests/test_ci_deploy_gates.py -p no:cacheprovider` |

## 已知边界与现场未验收项

- **worker**：`worker.enabled` 默认 false，现场未验收；不要在生产设为 true 直到现场验收通过。worker `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`），现场抓取未验收。
- **SIEM**：真实远端外投端点（HTTP/syslog/Kafka）未实现未验收；未配置真实投递的事件标 `not_configured`，事件不会离开本系统（outbox 解耦已由 C-3 落地）。
- **RLS**：E-4c 仅评估/ADR，未实施任何运行时/迁移 RLS 改动；实施与真实 PG 验收留后续独立任务。
- **SQL 报表**：E-5b v1 仅保守只读单表 SELECT 子集（白名单表列/聚合、强制 `tenant_id` 绑定、行数上限 1000），不做多表 JOIN/CTE/UNION/子查询，无 DB 级 RLS；真实 PG 大表性能现场未验收。
- **组织切换**：E-5d 轻量归属模型——不做任意组织成员邀请/退出/成员管理、不支持跨租户切换、无组织列模型（Asset 等）保持租户级、不收紧既有无组织用户租户级行为；真实多租户现场未验收。
- **现场验收未做**：真实 IdP（OIDC/SAML/LDAP/RADIUS/CAS）、真实 FIDO2 硬件、真实 Windows RDP、S3/可写对象存储、真实 AWS CMK、真实 K8s 多副本、Alertmanager 现场通知演练、真实压测证据包等均未现场验收。
- **CI**：真实远端 CI run 未在本环境联网验证（wiring 与本地门禁已通过）。
- **E2E**：Playwright E2E 用契约夹具（`page.route` 拦截），非真实后端端到端；现场浏览器/真实 IdP 未验收。
- **既有 flaky 测试**：`test_concurrent_last_key_deletes_lock_the_user_row`（单跑分布波动）与 `tests/test_security_key_mfa.py` 审计链刷新竞态（既有问题，非整改切片回归）。
- **许可**：项目按 Apache-2.0 直接开源（E-6b，产品负责人 2026-12-18 书面决策），#t58 商业授权功能已下线；第三方依赖许可合规与 SBOM 法务审查、JumpServer 历史资产/商标/版权归属等法务事项未完成，见 [许可合规与待决策事项](license-compliance.md)。

## 相关链接

- 研发任务书（权威状态与统计）：`docs/architecture/10-master-evaluation-and-roadmap.md`
- 整改任务台账：`docs/qa/remediation-task-plan.md`
- [许可合规与待决策事项](license-compliance.md)
- [测试指南](testing.md)
- [文档站导航](index.md)

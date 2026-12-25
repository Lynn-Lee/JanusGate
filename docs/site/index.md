# JanusGate 文档站

Phase 5 #t59 文档站 foundation 面向安装、运维和 API 集成读者，当前以仓库内 Markdown 作为单一来源，后续可接入静态站点生成器。

## 导航

- [安装手册](install.md)：本地 Docker Compose、Helm 安装、密钥和回滚入口。
- [管理员手册](admin.md)：登录后常用管理面、审计和运行门禁。
- [管理员截图证据](admin-screenshots.md)：管理控制台关键截图点、脱敏截图文件、脱敏要求、真实截图归档合约和回归测试来源，当前覆盖审计报表、会话回放、Tenancy、账号轮换和 SSH CA。
- [API 文档](api.md)：稳定 API 分组、OpenAPI 导出和前端/集成方消费方式。
- [认证安全](auth-security.md)：C-7 令牌存储评审（access 内存 + refresh HttpOnly Cookie）、Cookie 属性与 CSRF、后端 CSP/安全响应头、菜单权限收敛与路由守卫、部署要求与残余风险。
- [操作 Runbook](runbooks.md)：发布、多副本 smoke、回滚、密钥处理和运行时告警演练清单；配套 `fixtures/operation-runbook-evidence.json` 与 `fixtures/runtime-alert-evidence.json` 固定操作证据归档字段。
- [SSH 连接器通道](connectors-ssh.md)：#t69 已合入的 SSH / SFTP / PTY 通道、安全约束（P0#7/15/16/17）和命令事件入库端点。
- [原生 SSH 代理网关](native-ssh-gateway.md)：W6-01，用 `ssh` / `scp` / `sftp` 直连，复用授权、JIT、录像与审计。
- [连接器信任模型](connectors-trust.md)：C-6 一次性 enrollment token 签发/注册强制、摘要存储与原子消费、mTLS 指纹与 attestation 绑定、稳定错误码与 SDK 用法。
- [K8s 连接器通道](connectors-k8s.md)：#t72 `exec` / 交互 PTY / `attach`（WebSocket `v4.channel.k8s.io`）的 namespace 与容器建连前强制、TLS 强校验、凭据仅内存、会话级审计摘要。
- [数据库协议代理](connectors-db.md)：#t71 PostgreSQL / MySQL / MariaDB / SQL Server / Oracle 代理、SQL 语句级命令事件、#t65 过滤/脱敏联动与 TLS 强校验。
- [图形通道](connectors-graphical.md)：#t70 的 RDP/VNC 一次性 ticket、guacd 代理、本地录像与尚未验收的真实 Windows 目标。
- [网域与网关](zones.md)：#t67 的网域、主机类网关和 ProxyJump。
- [命令过滤 ACL](acl-command-filter.md)：#t65 ACL 体系首个派生类型——命令过滤 ACL + 命令组的数据模型、优先级/动作/复核人语义，以及统一进 `PolicyDecisionService.evaluate_command` 的判定（B-4：规范化逐段判定、高危默认拒绝、fail-closed；定位为纵深防御而非强安全边界）。
- [数据脱敏规则](acl-data-masking.md)：#t65 数据脱敏规则的数据模型、full/partial 打码方式，以及统一进 `PolicyDecisionService.mask` 的累计应用语义（#t71 DB 代理联动的前置）。
- [资产树与 AssetPermission](asset-tree-authorization.md)：#t64 的节点树、资产挂载、用户/用户组授权、账号/协议/动作/有效期/来源工单选择器，以及会话授权 explain 链路。连接视图可收藏已授权资产；收藏不授予访问权。
- [RBAC 角色与权限](rbac.md)：#t63 的 Role / RoleBinding / 对象级 Permission、system+org 双 scope、内置角色、菜单权限与登录 token 签发接入。
- [资产类型与协议](asset-types-protocols.md)：#t66 的声明式协议目录、Platform 协议约束、8 种资产类型与 19+1 协议种子。
- [审计类型](audit-types.md)：#t78 的操作/活动/文件传输/改密/作业/登录会话/在线 PAM 会话。资产与账号操作、自助改密和自动轮换、playbook/adhoc 终态已落账。登录成功/失败、登出和强制下线写入活动日志，活动日志和登录会话都按时间倒序分页，登录会话可按 `sid` 吊销。`python -m app.worker` 能消费这些作业；部署清单默认关闭。不要在生产把 `worker.enabled` 设为 true，直到现场验收通过。PR2 已作为 #65 合入。handler 在 45 秒宽限后仍 pending 时 `os._exit(1)`，由 Compose `unless-stopped` 或 Kubernetes `restartPolicy: Always` 重启。worker 进程的 `/metrics` 默认关闭（`WORKER_METRICS_PORT=0`，C-8），显式配置端口后才提供 `GET/HEAD /metrics`；现场抓取未验收。现场未验收。
- [作业中心](job-center.md)：#t77 的 Playbook / AdHoc / 变量 / 周期任务与执行身份策略，复用 JSON-only 队列。
- [通知渠道](notification-channels.md)：#t75 在 #t47 投递队列上扩展钉钉 / 飞书 / Lark / 企微 / Slack / SMS / 邮件 / 站内信，以及系统消息订阅与凭据剥离。
- [平台治理](platform-governance.md)：#t79 的资源标签、动态系统配置、用户偏好、泄露密码库、报表目录与本地密码历史。
- [账号自动化](account-automation.md)：#t73 的八类账号作业，含网关账号校验与 AES-256-GCM 封存备份。
- [RADIUS 认证源](radius-auth.md)：#t76 的 RADIUS 口令回退，共享密钥加密保存，只绑定已有用户。
- [邮件验证码](email-mfa.md)：#t76 的邮件 MFA，验证码只发到邮箱，接口不回显。
- [短信验证码](sms-mfa.md)：#t76 的短信 MFA，走 HTTPS 短信网关，摘要单次消费。
- [CAS 登录](cas-auth.md)：#t76 的 CAS service ticket 登录，只绑定已有用户，服务器必须 HTTPS。
- [通行密钥](passkey-auth.md)：#t76 的 ES256 通行密钥，只存公钥，挑战码只用一次。
- [安全密钥](security-key.md)：#t76-B 的 FIDO2 安全密钥，只作为登录第二因子。
- [SAML2 登录](saml-auth.md)：#t76 的 SAML2 断言验签，IdP 必须 HTTPS，只绑定已有用户。
- [测试指南](testing.md)：E-1 的 Playwright E2E（契约夹具、CSP 下加载）、前端整体与管理端覆盖率门槛、后端管理端模块覆盖率脚本与 CI wiring。
- [可观测性](observability.md)：E-2c 的结构化 JSON 日志（LOG_FORMAT/trace 关联）、OpenTelemetry 追踪（OTLP HTTP、默认关闭、低敏属性）、Loki/Promtail 样例与标签/保留/脱敏约定、与 Prometheus 指标的关系。
- [租户隔离与 RLS 评估](tenant-isolation-rls.md)：E-4c 的应用层租户隔离现状盘点（80 表/73 带 tenant_id，E-6b 删 license_configurations 后）、PostgreSQL RLS 策略草案与连接上下文、sqlite/迁移兼容、灰度回滚与分阶段路线；仅评估未实施，完整 ADR 见 `docs/architecture/14-postgres-rls-tenant-isolation-assessment.md`。
- [交付状态看板](delivery-status.md)：E-6a 的人工可读快照——代码侧完成度与可交付/现场验收完成度双口径、切片状态汇总、功能域等价口径、验证快照与可复现命令、已知边界与现场未验收项；权威状态仍以研发任务书为准。
- [许可合规与待决策事项](license-compliance.md)：E-6b 的产品负责人书面决策（2026-12-18，直接开源、Apache-2.0、下线 #t58 商业授权）、许可落地事实清单（LICENSE/NOTICE/包元数据/删表迁移）与未完成法务事项（依赖许可审查、JumpServer 历史/商标/版权归属）；不构成法律意见。

## 版本边界

- 研发路线图仍以 `docs/architecture/10-master-evaluation-and-roadmap.md` 为唯一权威来源。
- API 契约仍以 `docs/api-contract.md` 为稳定契约来源。
- OpenAPI JSON 由 `scripts/export-openapi-json.sh` 从 FastAPI 应用导出，避免手写 schema 漂移。
- 静态站点发布包由 `scripts/build-docs-site.sh dist/docs-site` 生成，包含本目录 Markdown、管理员截图资产、截图 fixture、真实截图归档合约、操作 runbook evidence manifest、runtime alert evidence manifest、`openapi.json` 和 `manifest.json`。
- 管理员截图证据由 `scripts/phase5-docs-browser-screenshots-smoke.sh` 做 CI wiring smoke；显式设置 `JANUSGATE_CAPTURE_DOC_SCREENSHOTS=1` 后可在具备 Playwright 的前端环境注入 fixture、执行页面操作、校验截图合约并捕获真实浏览器 PNG 截图到 `docs/site/assets/screenshots/live-screenshots/`。

# 许可合规与待决策事项（E-6a）

> **免责声明**：本页仅整理仓库事实与待决策事项，**不构成法律意见，也不构成正式许可定案**。最终许可口径（维持 GPLv3 / 商业授权 / 双许可 / 其他）由法务与产品书面决策（E-6b，当前 blocked）。许可模式与商业授权是否成立，均以该书面决策为准；任何个人、文档或代码功能都不构成定案或授权依据。

本页是 E-6a「许可事实统一与交付状态看板」的许可事实清单。权威任务状态见研发任务书 `docs/architecture/10-master-evaluation-and-roadmap.md` 与整改任务台账 `docs/qa/remediation-task-plan.md`「E-6 切片拆解」；交付双口径见 [交付状态看板](delivery-status.md)。

## 许可现状事实清单

以下事实以仓库证据为准，逐条标注文件/历史依据；git 提交号仅为只读证据，不据此臆测法律结论。

| # | 事实 | 证据（文件 / git 只读历史） |
|---|------|------------------------------|
| 1 | 仓库根 `LICENSE` 为 GNU General Public License v3.0（GPLv3）完整文本（「GNU GENERAL PUBLIC LICENSE / Version 3, 29 June 2007」，含条款与附录）。仓库保留 JumpServer 历史许可证提交史：`0b2a77fce`（Init project add LICENSE file）、`c92d36391`（chore: change license）、`6b4bc1bdb`（chore: 升级 License 到 GPLv3）、`fe2f54fcf`（chore: upgrade GPL to v3）。 | 根 `LICENSE`；`git log --follow -- LICENSE`（只读） |
| 2 | 当前代码树为独立重写：自 `0c2e833d2`（feat: JanusGate 项目脚手架 — FastAPI 基础设施）起为 JanusGate 代码；但仓库保留 JumpServer 完整 git 历史（含早期提交如 `cd7675bcc` init the project）。历史保留与资产披露义务属待决策事项，本页不下法律结论。 | `git log`（只读）；`README.md` 项目说明 |
| 3 | `README.md`「License」节为现状事实陈述：仓库现状 GPLv3（沿用 JumpServer 历史），商业授权 / 双许可最终口径待法务与产品定案，该节不构成许可定案。 | `README.md`「## License」 |
| 4 | `#t58` Edition/License 技术能力是**软件功能与授权校验实现**：`JANUSGATE_EDITION`（默认 `community`）、`GET /api/v1/admin/license-summary` 与 `POST /api/v1/admin/license-config`（需 `license:manage` 权限，仅内置 system_admin 持有）、HMAC-SHA256 / 离线 Ed25519 公钥验签 / `external-http` 外部授权服务校验；enterprise 配置验签失败或过期时 fail-closed 回退 `community`；响应与审计（`admin.license_config.updated`）脱敏，不回显 license key、签名 secret、公钥、validation token 或原始 payload。**这些能力不等于开源许可变更，也不等于商业授权已授予**；许可模式定案属 E-6b。 | `backend/app/core/config.py`（`JANUSGATE_EDITION`）、`backend/app/core/license.py`（校验与 fail-closed）、`backend/app/api/admin.py`（端点与审计）；`docs/site/admin.md` License / Edition 小节 |
| 5 | 包元数据缺口（如实记录，E-6a 不擅自补齐）：`backend/pyproject.toml`、`frontend/package.json`、`deploy/helm/janusgate/Chart.yaml` 均未声明 license 字段；仓库未加入 NOTICE 文件；源码未加 SPDX-License-Identifier 文件头。是否补齐、如何补齐待许可模式定案后决策。 | `backend/pyproject.toml`、`frontend/package.json`、`deploy/helm/janusgate/Chart.yaml`（只读核对） |
| 6 | 第三方依赖许可兼容性与 SBOM/法务审查**未完成**：Python（`uv.lock` 锁定 122 包）、npm、容器基础镜像、Helm chart 的依赖许可兼容性未做法务审查。CI 已有 SPDX SBOM / Cosign 签名 / Trivy 漏洞扫描 wiring（#t56 supply-chain），但那是供应链安全扫描，不是许可合规法务审查；两者不可互相替代。如实列为待办，不虚构已完成。 | `backend/uv.lock`、`frontend/package-lock.json`、`.github/workflows/ci.yml`（#t56 wiring） |

## 待决策事项清单

每项均为**待定**状态，不下结论；决策前任何文档/代码不得宣称许可已定案。

| # | 待决策问题 | 所需输入 | 责任方 | 当前状态 |
|---|------------|----------|--------|----------|
| 1 | 对外许可模式：维持 GPLv3 / 商业授权或双许可 / 其他？是否需要 CLA/DCO 与版权归属确认？ | 版权归属与贡献者盘点、JumpServer 历史资产分析、法务意见 | 法务 / 产品 | 待定 |
| 2 | 商业授权条款、交付边界与 Enterprise 技术 edition（`#t58`）的关系如何界定？ | 产品定价与交付范围、enterprise feature 清单、授权条款草案 | 产品 / 法务 / 工程 | 待定 |
| 3 | JumpServer 历史 / 名称 / 商标与资产披露义务如何处理？ | git 历史资产盘点、商标检索、上游许可义务分析 | 法务 | 待定 |
| 4 | 第三方依赖（Python/npm/容器/Helm）许可兼容性与 SBOM 法务审查如何开展？ | 全量 SBOM、依赖许可证清单、兼容性矩阵 | 法务 / 工程 | 待定 |
| 5 | 包元数据 license 字段 / NOTICE / SPDX 文件头是否统一补齐、按何种口径？ | 第 1 项许可模式定案结论 | 工程（法务定案后执行） | 待定 |
| 6 | 容器镜像分发 / 文档站 / 云端服务的 GPL 触发面如何评估？ | 分发与服务形态盘点（镜像分发、SaaS/托管边界、源码提供义务） | 法务 / 工程 | 待定 |
| 7 | 法务/产品签字人、决策日期、变更流程与对外文案流程如何固定？ | 决策流程与责任人指定、对外文案审核流程 | 产品 / 法务 | 待定 |

## 与 E-6b 的关系

- **E-6b（许可商业/双许可定案）当前 blocked**：待法务与产品书面决策（决策人、日期、选项与对外口径），开发团队不得擅自做法律定案。
- 解除条件：法务/产品书面确认许可模式与上述全部待决策项后，另立实现/文档变更（更新 LICENSE/元数据/NOTICE/README/docs 与门禁）并独立审核。
- 在定案前：根 `LICENSE` 保持 GPLv3 完整文本不改；包元数据不擅自填写 license 字段；不新增法律声明 / NOTICE / SPDX 头；README 仅陈述仓库现状与待定事实。

## 相关链接

- 研发任务书（权威状态）：`docs/architecture/10-master-evaluation-and-roadmap.md`
- 整改任务台账「E-6 切片拆解」：`docs/qa/remediation-task-plan.md`
- [交付状态看板](delivery-status.md)
- [管理员手册 License / Edition 小节](admin.md)
- [文档站导航](index.md)
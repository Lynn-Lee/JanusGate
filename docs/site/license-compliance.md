# 许可合规与待决策事项（E-6b）

> **免责声明**：本页记录产品负责人书面决策与仓库事实，**不构成法律意见**。第三方依赖许可合规与 SBOM 法务审查、JumpServer 历史资产/商标/版权归属、CLA/DCO 与对外披露义务等法务事项**仍未完成**，相关结论以后续法务意见为准；本页不虚构任何法务结论。

本页是 E-6b「许可口径落地与商业授权下线」的许可事实清单。权威任务状态见研发任务书 `docs/architecture/10-master-evaluation-and-roadmap.md` 与整改任务台账 `docs/qa/remediation-task-plan.md`「E-6 切片拆解」；交付双口径见 [交付状态看板](delivery-status.md)。

## 产品负责人书面决策（2026-12-18）

| # | 决策 | 内容 |
|---|------|------|
| 1 | 开源模式 | 项目**直接开源**，不走商业版/双许可。 |
| 2 | 开源许可证 | 改用 **Apache License 2.0**：仓库根 `LICENSE` 已替换为 Apache-2.0 完整标准文本（与 apache.org 官方 `LICENSE-2.0.txt` 逐字节一致）。 |
| 3 | 商业授权功能下线 | **下线 `#t58` Edition/License 商业授权功能**：移除 `JANUSGATE_EDITION`、`JANUSGATE_LICENSE_*` 配置与 enterprise 验签、`GET /api/v1/admin/license-summary`、`POST /api/v1/admin/license-config`、前端 License / Edition 卡片与激活表单；所有功能统一按开源版提供。 |

决策人：产品负责人；决策日期：2026-12-18；执行切片：E-6b（本变更）。E-6a 整理的「待法务/产品决策」中，许可模式与商业授权取舍两项已由本决策关闭；其余法务事项仍待办（见下）。

## 许可落地事实清单（E-6b）

以下事实以仓库证据为准，逐条标注文件依据。

| # | 事实 | 证据（文件） |
|---|------|--------------|
| 1 | 根 `LICENSE` 为 Apache License 2.0 完整标准文本（标题/版本日期/条款 1-9/附录齐全）。历史 GPLv3 文本保留在 git 历史中（`0b2a77fce`、`c92d36391`、`6b4bc1bdb`、`fe2f54fcf` 等提交，只读证据）。 | 根 `LICENSE`；`git log --follow -- LICENSE`（只读） |
| 2 | 新增根 `NOTICE`（Apache-2.0 标准实践）：项目名、版权行与 JumpServer 历史来源说明。版权行当前为「Copyright 2026 JanusGate contributors」占位口径，**最终版权归属措辞待法务确认**。 | 根 `NOTICE` |
| 3 | 包元数据 license 字段已补齐并与仓库一致：`backend/pyproject.toml` `license = "Apache-2.0"`（PEP 639 SPDX 表达式）、`frontend/package.json` `"license": "Apache-2.0"`；Helm `Chart.yaml` 无标准 license 字段，按惯例以 `annotations.license: Apache-2.0` 声明。 | `backend/pyproject.toml`、`frontend/package.json`、`deploy/helm/janusgate/Chart.yaml` |
| 4 | SPDX-License-Identifier 文件头**未做全仓补齐**（最小必要原则，不在 E-6b 做全仓大扫除）；是否统一补齐留后续独立任务。 | 源码树（只读核对） |
| 5 | 商业授权后端能力已移除：`backend/app/core/license.py`、`backend/app/api/admin.py`（license-summary/license-config 路由与 `admin.license_config.updated` 审计）、`backend/app/models/admin.py`（`LicenseConfigurationModel`）删除；`JANUSGATE_EDITION` 与全部 `JANUSGATE_LICENSE_*` 配置项从 `backend/app/core/config.py` 与 `.env.example` 移除；`license:manage` 权限从 `SYSTEM_ADMIN_PERMISSIONS` 收敛（无其他功能使用）。 | `backend/app/core/config.py`、`backend/app/rbac/permissions.py`、`.env.example` |
| 6 | `license_configurations` 表经迁移 `e6b1a2b3c4d5` 删除（接在 `e5d1a2b3c4d5` 后，E-6b 当时为 51 versions）；downgrade 按 baseline 重建空表，不恢复历史授权数据。 | `backend/alembic/versions/20261218_1800-e6b1a2b3c4d5_drop_license_configurations.py` |
| 7 | 前端 License / Edition 摘要卡与激活表单已移除：`frontend/src/pages/settings/LicenseSummaryCard.tsx` 删除，Settings 页不再渲染该卡片；相关单测/e2e fixture 同步清理。 | `frontend/src/pages/SettingsPage.tsx`、`frontend/e2e/fixtures.ts` |
| 8 | `docs/site/openapi.json` 已重新导出，不再含 license-summary/license-config 路径与 LicenseSummary/LicenseConfigRequest schema；`docs/api-contract.md` 与各产品文档同步。 | `docs/site/openapi.json`、`docs/api-contract.md` |
| 9 | 部署侧不再需要任何 license 环境变量：Helm values/configmap/secret 原本未暴露 `JANUSGATE_LICENSE_*`（只读核对），`deploy/README.md` 的 enterprise 验签配置段落已改为下线说明。 | `deploy/README.md`、`deploy/helm/janusgate/` |

## 历史事实（保留，只读证据）

- 当前代码树为独立重写：自 `0c2e833d2`（feat: JanusGate 项目脚手架 — FastAPI 基础设施）起为 JanusGate 代码；仓库保留 JumpServer 完整 git 历史（含早期提交如 `cd7675bcc` init the project）。
- 仓库历史 `LICENSE` 曾为 GPLv3（沿用 JumpServer 历史）；E-6b 起根 `LICENSE` 为 Apache-2.0。**历史保留与资产披露义务属法务待办**，本页不下法律结论：历史提交中的 GPLv3 代码与当前 Apache-2.0 树之间的义务边界（含重新许可的版权基础）需法务确认。

## 未完成法务/合规事项（如实列出，不虚构已完成）

| # | 事项 | 所需输入 | 责任方 | 当前状态 |
|---|------|----------|--------|----------|
| 1 | 第三方依赖（Python `uv.lock` / npm / 容器基础镜像 / Helm）许可兼容性与 SBOM 法务审查 | 全量 SBOM、依赖许可证清单、与 Apache-2.0 的兼容性矩阵 | 法务 / 工程 | **未完成**。CI 已有 SPDX SBOM / Cosign / Trivy wiring（#t56 supply-chain），但那是供应链安全扫描，不是许可合规法务审查，两者不可互相替代 |
| 2 | JumpServer 历史 / 名称 / 商标与资产披露义务 | git 历史资产盘点、商标检索、上游许可义务分析 | 法务 | **未完成** |
| 3 | 版权归属与贡献者盘点、CLA/DCO 是否需要、`NOTICE` 版权行最终措辞 | 贡献者盘点、法务意见 | 法务 / 产品 | **未完成**（NOTICE 当前为占位口径） |
| 4 | 历史 GPLv3 代码重新许可为 Apache-2.0 的版权基础与 GPL 触发面评估（镜像分发 / 文档站 / 云端服务） | 版权链条确认、分发与服务形态盘点 | 法务 / 工程 | **未完成** |
| 5 | SPDX 文件头是否全仓统一补齐 | 法务口径确认 | 工程（法务确认后执行） | 待定 |
| 6 | 对外文案与贡献指南（LICENSE/NOTICE 之外的对外声明流程） | 对外文案审核流程 | 产品 / 法务 | 待定 |

## 相关链接

- 研发任务书（权威状态）：`docs/architecture/10-master-evaluation-and-roadmap.md`
- 整改任务台账「E-6 切片拆解」：`docs/qa/remediation-task-plan.md`
- [交付状态看板](delivery-status.md)
- [管理员手册](admin.md)
- [文档站导航](index.md)

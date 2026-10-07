# Phase 6 #t70 图形会话控制面基础实施计划

> **2026-10-07 阅读说明**：本文件是当时的实施计划。计划里「不包含」的 guacd、WebSocket 代理和本地录像，后来已经合入，见 [`13-phase6-t70-integration.md`](13-phase6-t70-integration.md)。真实 Windows RDP 仍未验收。
>
> 状态：本计划当时只覆盖可回滚的控制面基础。
>
> 设计基线：[`11-phase6-t70-rdp-vnc-technical-design.md`](11-phase6-t70-rdp-vnc-technical-design.md)

## Goal

建立 RDP/VNC 图形会话的持久化租约与一次性 ticket 控制面，为后续 `guacd` gateway 和录像适配器提供稳定、可测试、可回滚的服务端契约。

## Scope

包含：

- `GraphicalSessionLease` 数据模型与 Alembic migration；
- `issued -> connecting -> active -> closed/failed/expired` 状态机；
- ticket 只存 SHA-256 摘要，签发明文只返回一次；
- ticket 单次 claim、租户/用户/资产/账号/协议绑定、过期和幂等关闭；
- 录像关联字段与脱敏响应模型；
- 纯后端单测和 SQLite migration gate。

不包含：

- guacd/FreeRDP/VNC 外部进程；
- WebSocket 代理；
- 真实 RDP/VNC 目标；
- 前端入口；
- S3/OSS 上传和真实录像播放；
- 生产部署或 Helm/Compose 默认开关变更。

## Plan review constraints

1. 新能力默认没有生产路由暴露；没有 gateway adapter 时不允许声称连接成功。
2. 票据 claim 必须在数据库事务内锁定并改变状态，避免并发双消费。
3. 跨租户、跨用户、跨资产、跨账号、跨协议和过期票据统一 fail-closed。
4. `gateway_session_id`、`recording_id` 在数据库内只保存关联标识，不保存凭据、Guacamole 参数或原始 ticket。
5. migration 必须支持 `upgrade head -> alembic check -> downgrade base`；回滚只删除图形租约表，不影响既有 session/recording 表。

## Implementation tasks

### Task 1: Define model and migration

Files:

- Create `backend/app/models/graphical.py`
- Modify `backend/app/models/__init__.py`
- Create `backend/alembic/versions/<revision>_add_graphical_session_leases.py`
- Test `backend/tests/test_graphical_lease.py`

Acceptance:

- 表包含 tenant/subject/session/asset/account/protocol 绑定、ticket digest、状态、过期时间、gateway session、recording 关联和时间字段；
- ticket digest 唯一索引、租户状态/过期查询索引存在；
- `protocol` 只允许 `rdp` / `vnc` 的服务端校验；
- `scripts/check-migrations.sh` 通过且可完整降级。

### Task 2: Implement lease service

Files:

- Create `backend/app/graphical/__init__.py`
- Create `backend/app/graphical/lease.py`
- Test `backend/tests/test_graphical_lease.py`

Acceptance:

- `issue()` 生成只返回一次的随机 ticket，并只保存 digest；
- `claim()` 在一次事务中校验绑定关系、状态和 TTL，然后从 `issued` 转为 `connecting`；
- 重复 claim、跨租户、跨用户、跨资产、跨账号、跨协议和过期 ticket 都失败且不改变原状态；
- `activate()` 只能由 `connecting` 转换，并记录 `gateway_session_id`；
- `close()` / `fail()` / `expire()` 只允许合法状态转换，重复关闭幂等；
- 任何异常路径都不把 ticket 或凭据写入日志/错误详情。

### Task 3: Add recording association contract

Files:

- Modify `backend/app/api/session_recordings.py` only if a shared response helper is required
- Modify `backend/app/models/session_recording.py` only for an explicitly required nullable graphical association field
- Test `backend/tests/test_graphical_lease.py`

Acceptance:

- 图形租约可关联现有 `SessionRecording`，但不复用命令事件字段承载图形帧；
- 未实现 gateway/recording adapter 时不创建“已完成”录像；
- 录像关联只返回 ID、状态、时间和脱敏 storage metadata。

### Task 4: Verify and reconcile contracts

Commands:

```bash
cd backend
./.venv/bin/python -m pytest -q tests/test_graphical_lease.py
./.venv/bin/ruff check .
./.venv/bin/mypy app
cd ..
scripts/check-migrations.sh
git diff --check
```

Full gate after the slice:

```bash
cd backend
./.venv/bin/python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=80
```

Failure handling:

- test or migration failure stops the slice; do not weaken constraints to make it pass;
- if the existing `SessionRecording` schema cannot support a nullable graphical association without affecting command playback, keep the association in the new lease table and record the deviation in the design document;
- no commit, push, deployment, or external gateway start is part of this plan.

## Exit criteria

- All Task 1–3 acceptance checks pass;
- backend full gate remains green;
- migration upgrade/check/downgrade passes;
- `guacd` is still not claimed as integrated;
- next valid task is a separate gateway adapter POC with fixed image/version and fake protocol contract tests.

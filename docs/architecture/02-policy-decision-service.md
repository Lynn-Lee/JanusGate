# PolicyDecisionService

当前实现在 `backend/app/policy/decision.py`。会话创建、连接 token、命令执行、登录和资产连接都通过这一处决策。会话级默认是 deny-by-default：没有匹配策略就拒绝。命令过滤和登录 overlay 是另一套语义，见下文。

## 请求与响应

请求包含主体、动作、资源、上下文、风险信号、MFA、审批状态和连接器是否可信。响应包含 `allow` 或 `deny`、`reason_code`、`explain_trace`、`obligations` 和 TTL。

未知主体、未知资源、缺少动作、租户不一致或连接器不可信时拒绝。需要 MFA 但未完成 MFA 时拒绝。需要审批但审批缺失、过期、撤销或拒绝时拒绝。

## 已接入的判定

- 资产连接在 AssetPermission 之后还可以叠登录 ACL、资产登录 ACL 和连接方式 ACL。这三层是 deny-overlay：没有命中则放行，命中 `reject` 则拒绝。时段按租户时区计算，默认 `Asia/Singapore`。
- 命令过滤 ACL 用 `evaluate_command`。没有命中时放行，避免每条命令都要显式 accept。优先级 1–100，小的优先。动作包括 reject、accept、review、warning、notice、notify_and_warn。`review` 会交给 #t74 命令复核工单。非法正则跳过，不中断会话。
- 数据脱敏用 `mask`，命中的规则全部应用，不是只取第一条。
- SSH exec、SSH PTY、K8s exec 和数据库 SQL 在落到远端之前调用命令守卫。库不可用时 fail-closed，不把命令发到远端。
- 审批策略模板、灰度、版本和回滚由 `ApprovalPolicyModel` 接入同一决策服务。

人脸核验不在范围内。全局密码最小长度默认仍是 8，租户可以把 `password_min_length` 调到不低于 12，并使用泄露密码库。

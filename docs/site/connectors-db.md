# 数据库协议代理通道

#t71 在 Connector 进程内实现 PostgreSQL Simple Query 与 MySQL / MariaDB `COM_QUERY` 代理（`backend/app/connectors/postgres_proxy.py`、`mysql_proxy.py`），把每一条 SQL 映射为对齐 #t46 命令事件管线的 `CommandEvent`，并与 SSH / K8s 通道复用同一条命令过滤与脱敏管线。实现为纯 Python `asyncio` 线协议子集，不 fork `psql` / `mysql` 客户端，也不依赖 `psycopg` / `PyMySQL`。

本刀已补齐现代默认认证：**PostgreSQL SCRAM-SHA-256**（auth_type 10）与 **MySQL `caching_sha2_password`**（握手声明与 Auth Switch）。Oracle / SQL Server 仍另刀。

## 语义要点

- **PostgreSQL**：前端/后端协议的 Simple Query（`Q` 消息）+ `AuthenticationCleartextPassword`（type 3）+ **SCRAM-SHA-256**（SASL type 10/11/12）。每条 SQL 独立建连、执行、关闭。
- **MySQL / MariaDB**：4.1+ 握手 + `mysql_native_password` + **`caching_sha2_password`**（含 Auth Switch、fast auth `0x03`、full auth `0x04`）+ `COM_QUERY`（`0x03`）。MariaDB 资产协议映射到同一条 MySQL 通道。
- **命令事件**：字段与 SSH / K8s 同构：`sequence`、`command`（SQL 原文）、`exit_code`（服务端错误为 `1`）、`output_excerpt`（截断至 4096 字符，已走 #t65 `mask`）。
- **执行前策略**：`CommandPolicyGuard.authorize` 在**打开远端连接之前**判定。`DENY` / `REVIEW` 抛 `PG_COMMAND_DENIED` / `MYSQL_COMMAND_DENIED`，假 server 收不到任何查询；控制台用户文案「无法连接」。

## 安全约束

以下约束由 `backend/tests/connectors/test_postgres_proxy.py` 与 `test_mysql_proxy.py` 证明关闭。

- **TLS 强校验（对标 P0#17）**：`require_tls=True` 时必须预置 CA（PEM）。PostgreSQL 先发 SSLRequest，收到 `S` 后再 `start_tls`；MySQL 在握手后发带 `CLIENT_SSL` 的 SSLRequest 再升级。`check_hostname` + `CERT_REQUIRED`，缺 CA 拒绝（`PG_TLS_CA_MISSING` / `MYSQL_TLS_CA_MISSING`，用户文案「无法连接（需要 CA）」），绝不 TOFU，也没有关闭校验的开关。服务端拒绝 SSL 时 PostgreSQL 报 `PG_TLS_NOT_AVAILABLE`，不回退明文。
- **凭据仅内存（对标 P0#15 / P0#16）**：密码由 Vault unwrap 后仅存在 `PostgresCredential` / `MysqlCredential`，`repr` 屏蔽；不经 URL、argv 或磁盘临时文件。
- **结果脱敏**：查询输出经 `PolicyDecisionService.mask`（累计应用全部命中规则），不得旁路。
- **Auth fail-closed**：未实现的认证（PG MD5/GSSAPI、其它 MySQL Auth 插件）稳定抛 `PG_AUTH_UNSUPPORTED` / `MYSQL_AUTH_PLUGIN_UNSUPPORTED`，无半开连接；用户文案「无法连接」。

## `caching_sha2_password` full auth 边界

- **已 TLS**：口令以 NUL 结尾明文发送（由 TLS 保护）。
- **非 TLS**：向服务端索取 RSA 公钥（`0x02`），口令 XOR nonce 后 PKCS#1 v1.5 加密。非 TLS full-auth 依赖服务端可下发公钥；公钥交换失败则 fail-closed。每条 SQL 新建连可能放大 full-auth 成本（缓存未命中时）。

## 生产接线

`AssetVaultSessionConnectionResolver` 在 `protocol=postgresql|mysql|mariadb` 时：

- 从资产读取地址、端口；`namespace` 复用为默认库名（空则 PostgreSQL 用 `postgres`、MySQL 用 `mysql`）。
- 从 Vault 解开账号密码（仅内存）。
- 资产上预置了 `server_ca` 则强制 TLS；未预置 CA 时允许内网明文（文档化边界，与 K8s 的 HTTPS-only 不同）。
- 不扫描 SSH 主机密钥。

`ConnectorSessionRuntime` 增加 `db_postgresql` / `db_mysql` 模式，打开对应查询通道。连接列表沿用平台 `connect_protocols`（数据库资产展示 postgresql / mysql / mariadb），无新页面。

**协议目录种子 ≠ 已接线通道**：资产类型 / 协议目录里可能出现 Oracle、SQL Server 等条目，但本通道**不可**经 `PostgresQueryChannel` / `MysqlQueryChannel` 执行其 SQL；Oracle / SQL Server 代理另刀。

## 用户可见建连文案（Design）

| 场景 | 错误码（日志/QA） | 控制台文案 |
|------|-------------------|------------|
| Auth 不支持 / 认证失败 | `PG_AUTH_UNSUPPORTED` / `MYSQL_AUTH_PLUGIN_UNSUPPORTED` / `*_AUTH_FAILED` | 无法连接 |
| DENY / REVIEW（建连前） | `PG_COMMAND_DENIED` / `MYSQL_COMMAND_DENIED` | 无法连接 |
| 缺 CA / CA 无效 | `PG_TLS_CA_MISSING` / `MYSQL_TLS_CA_MISSING` 等 | 无法连接（需要 CA） |

入口仍是资产连接协议 → `/workflow`；无新审批 UI、无新 DB 控制台页。

## 已知边界

- 无 extended query / prepared statement、无交互式 REPL、无 Oracle / SQL Server 协议代理。
- `mysql_native_password` 的 SHA-1 与 `caching_sha2_password` 的 SHA-256 是线协议强制算法，不是本地口令哈希。
- PostgreSQL 已支持 Cleartext（type 3）与 SCRAM-SHA-256；**未**实现 MD5（type 5）、GSSAPI、cert、SCRAM-SHA-256-PLUS（channel binding）。
- MySQL **未**实现 `mysql_clear_password`、PAM、其它 Auth 插件。
- 列级结构化脱敏仍不解析 SQL AST；本切片对整段文本结果做 #t65 累计打码。

# 数据库协议代理通道

#t71 在 Connector 进程内实现 PostgreSQL Simple Query、MySQL / MariaDB `COM_QUERY`、**SQL Server TDS SQL Batch** 与 **Oracle TNS/Net 查询子集** 代理（`backend/app/connectors/postgres_proxy.py`、`mysql_proxy.py`、`sqlserver_proxy.py`、`oracle_proxy.py`），把每一条 SQL 映射为对齐 #t46 命令事件管线的 `CommandEvent`，并与 SSH / K8s 通道复用同一条命令过滤与脱敏管线。实现为纯 Python `asyncio` 线协议子集，不 fork `psql` / `mysql` / `sqlcmd` / `sqlplus` 客户端，也不依赖 `psycopg` / `PyMySQL` / `pyodbc` / `oracledb`。

本刀（#t71 余项 Oracle 瘦刀）已接线 **Oracle**（TNS CONNECT/ACCEPT/DATA + JanusGate AUTH/QUERY 子集）。前序已覆盖 PostgreSQL SCRAM-SHA-256、MySQL `caching_sha2_password`、SQL Server TDS SQL Batch。**§4 第 6 项 DB 深化（SCRAM / caching_sha2 / SQL Server / Oracle）代码侧收口**；目录种子 ≠ 通道仅余本刀未宣称的其它协议（如 DB2、MongoDB 等）。

## 语义要点

- **PostgreSQL**：前端/后端协议的 Simple Query（`Q` 消息）+ `AuthenticationCleartextPassword`（type 3）+ **SCRAM-SHA-256**（SASL type 10/11/12）。每条 SQL 独立建连、执行、关闭。
- **MySQL / MariaDB**：4.1+ 握手 + `mysql_native_password` + **`caching_sha2_password`**（含 Auth Switch、fast auth `0x03`、full auth `0x04`）+ `COM_QUERY`（`0x03`）。MariaDB 资产协议映射到同一条 MySQL 通道。
- **SQL Server**：TDS 7.4 子集 — Prelogin（VERSION / ENCRYPTION）+ Login7（SQL 认证）+ SQL Batch（一条查询）+ LOGINACK / COLMETADATA / ROW / DONE / ERROR。每条 SQL 独立建连、执行、关闭。
- **Oracle**：TNS/Net 子集 — CONNECT / ACCEPT / REFUSE / DATA；Accept 后可选 TLS；DATA 内 JanusGate AUTH + 一条 QUERY。每条 SQL 独立建连、执行、关闭。
- **命令事件**：字段与 SSH / K8s 同构：`sequence`、`command`（SQL 原文）、`exit_code`（服务端错误为 `1`）、`output_excerpt`（截断至 4096 字符，已走 #t65 `mask`）。
- **执行前策略**：`CommandPolicyGuard.authorize` 在**打开远端连接之前**判定。`DENY` / `REVIEW` 抛 `PG_COMMAND_DENIED` / `MYSQL_COMMAND_DENIED` / `SQLSERVER_COMMAND_DENIED` / `ORACLE_COMMAND_DENIED`，假 server 收不到任何查询；控制台用户文案「无法连接」。

## 安全约束

以下约束由 `backend/tests/connectors/test_postgres_proxy.py`、`test_mysql_proxy.py`、`test_sqlserver_proxy.py` 与 `test_oracle_proxy.py` 证明关闭。

- **TLS 强校验（对标 P0#17）**：`require_tls=True` 时必须预置 CA（PEM）。PostgreSQL 先发 SSLRequest，收到 `S` 后再 `start_tls`；MySQL 在握手后发带 `CLIENT_SSL` 的 SSLRequest 再升级；SQL Server 在 Prelogin 协商 ENCRYPTION 后 `start_tls`；Oracle 在 Accept 协商 TLS 标志后 `start_tls`。`check_hostname` + `CERT_REQUIRED`，缺 CA 拒绝（`*_TLS_CA_MISSING`，用户文案「无法连接（需要 CA）」），绝不 TOFU，也没有关闭校验的开关。服务端拒绝加密时分别报 `PG_TLS_NOT_AVAILABLE` / `SQLSERVER_TLS_NOT_AVAILABLE` / `ORACLE_TLS_NOT_AVAILABLE`，不回退明文。
- **凭据仅内存（对标 P0#15 / P0#16）**：密码由 Vault unwrap 后仅存在 `PostgresCredential` / `MysqlCredential` / `SqlServerCredential` / `OracleCredential`，`repr` 屏蔽；不经 URL、argv 或磁盘临时文件。
- **结果脱敏**：查询输出经 `PolicyDecisionService.mask`（累计应用全部命中规则），不得旁路。
- **Auth fail-closed**：未实现的认证（PG MD5/GSSAPI、其它 MySQL Auth 插件、SQL Server SSPI/NTLM、真 Oracle 完整 TTC/OAUTH）稳定抛 `*_AUTH_UNSUPPORTED` / `*_AUTH_FAILED`，无半开连接；用户文案「无法连接」。

## `caching_sha2_password` full auth 边界

- **已 TLS**：口令以 NUL 结尾明文发送（由 TLS 保护）。
- **非 TLS**：向服务端索取 RSA 公钥（`0x02`），口令 XOR nonce 后 PKCS#1 v1.5 加密。非 TLS full-auth 依赖服务端可下发公钥；公钥交换失败则 fail-closed。每条 SQL 新建连可能放大 full-auth 成本（缓存未命中时）。

## 生产接线

`AssetVaultSessionConnectionResolver` 在 `protocol=postgresql|mysql|mariadb|sqlserver|oracle` 时：

- 从资产读取地址、端口；`namespace` 复用为默认库名 / 服务名（空则 PostgreSQL 用 `postgres`、MySQL 用 `mysql`、SQL Server 用 `master`、Oracle 用 `ORCL`）。
- 从 Vault 解开账号密码（仅内存）。
- 资产上预置了 `server_ca` 则强制 TLS；未预置 CA 时允许内网明文（文档化边界，与 K8s 的 HTTPS-only 不同）。
- 不扫描 SSH 主机密钥。

`ConnectorSessionRuntime` 增加 `db_postgresql` / `db_mysql` / `db_sqlserver` / `db_oracle` 模式，打开对应查询通道。连接列表沿用平台 `connect_protocols`（数据库资产展示 postgresql / mysql / mariadb / sqlserver / oracle），无新页面；入口仍是 `/workflow`。

**协议目录种子 ≠ 已接线通道**：资产类型 / 协议目录里可能出现 DB2、MongoDB 等条目，但本通道**不可**经已接线 DB 代理执行其 SQL。Platform / 资产连接列表里未接线协议**灰显不可点**，文案「尚未支持」；API 对未接线协议仍返回「无法连接」（`CONNECTOR_PROTOCOL_UNSUPPORTED`）。已接线集合见 `WIRED_CONNECT_PROTOCOLS`（含本刀后的 `oracle`）。

## 用户可见建连文案（Design）

| 场景 | 错误码（日志/QA） | 控制台文案 |
|------|-------------------|------------|
| Auth 不支持 / 认证失败 | `PG_AUTH_UNSUPPORTED` / `MYSQL_AUTH_PLUGIN_UNSUPPORTED` / `SQLSERVER_AUTH_FAILED` / `ORACLE_AUTH_FAILED` 等 | 无法连接 |
| DENY / REVIEW（建连前） | `*_COMMAND_DENIED` | 无法连接 |
| 缺 CA / CA 无效 | `*_TLS_CA_MISSING` 等 | 无法连接（需要 CA） |
| 未接线协议（如 DB2、MongoDB） | `CONNECTOR_PROTOCOL_UNSUPPORTED` | 无法连接（UI 灰显「尚未支持」） |

入口仍是资产连接协议 → `/workflow`；无新审批 UI、无新 DB 控制台页、无 chen 类 Web IDE。

## 已知边界

- 无 extended query / prepared statement、无交互式 REPL。
- SQL Server 列类型：COLMETADATA 按 MS-TDS TYPE_INFO 长度类（FIXEDLEN / BYTELEN / USHORTLEN + COLLATION / PRECISION·SCALE / SCALE）跳过；列名 ColName 按 B_VARCHAR（1 字节字符数）解析，缺失或越界报 `SQLSERVER_PROTOCOL_INVALID`（仅以按规范手工构造的字节与假 server 验证）；结果值仅解码 `tinyint` / `smallint` / `int` / `bigint`、`bit`、`real` / `float`（含可空列与 NULL）及非 `(max)` 的 `char` / `varchar` / `nchar` / `nvarchar`。`uniqueidentifier`、`decimal` / `numeric`、`money`、`datetime` / `date` / `time` / `datetime2` / `datetimeoffset`、`binary` / `varbinary`、`(max)` 类型、`text` / `ntext` / `image`、`xml`、`sql_variant`、UDT / JSON 等**显式**报 `SQLSERVER_TYPE_UNSUPPORTED`（控制台「无法连接」）；列类型解析在截断或不支持时会显式报错。可在 SQL 中 `CAST(... AS nvarchar(n))` 规避。真实例中含 NULL 的行常走 NBCROW，当前会报 `SQLSERVER_PROTOCOL_INVALID`；代码已合入，现场未验收。
- SQL Server 令牌：**未**处理 ORDER 令牌（0xA9），服务器为含 `ORDER BY` 的查询返回该令牌时显式报 `SQLSERVER_PROTOCOL_INVALID`；RETURNSTATUS（0x79）、FEATUREEXTACK（0xAE）、SESSIONSTATE（0xE4）等未处理令牌同 NBCROW 一样显式报 `SQLSERVER_PROTOCOL_INVALID`。LOGINACK / ENVCHANGE / DONE 令牌被截断时仍静默停止解析（尚未改为显式报错）。
- SQL Server：**未**实现 SSPI/NTLM、MARS、RPC、Bulk、NBCROW、PLP；TLS 握手为 Prelogin 协商后的裸 `start_tls`（假 server 门；真实例若要求 TDS 包封装握手另记环境约束，对标 #t72）。
- Oracle：**未**实现完整 TTC / OAUTH / Redirect / 游标；内层 AUTH/QUERY 为 JanusGate 子集（假 server 门；真 Oracle 现场证据另补，对标 #t72 / SQL Server 刀）。
- `mysql_native_password` 的 SHA-1 与 `caching_sha2_password` 的 SHA-256 是线协议强制算法，不是本地口令哈希。
- PostgreSQL 已支持 Cleartext（type 3）与 SCRAM-SHA-256；**未**实现 MD5（type 5）、GSSAPI、cert、SCRAM-SHA-256-PLUS（channel binding）。
- MySQL **未**实现 `mysql_clear_password`、PAM、其它 Auth 插件。
- 列级结构化脱敏仍不解析 SQL AST；本切片对整段文本结果做 #t65 累计打码。

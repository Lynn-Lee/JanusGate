# 可观测性：结构化日志与 OpenTelemetry/Loki（E-2c）

本页覆盖 E-2c（基线 Q-06/§4 第 8 项）：结构化 JSON 日志、OpenTelemetry 追踪（OTLP HTTP）、Loki/Promtail 日志采集样例，以及与既有 Prometheus 指标的关系。**全部默认关闭/兼容**：`LOG_FORMAT=text` 保持人类可读输出；`OTEL_EXPORTER_OTLP_ENDPOINT` 留空时不创建 exporter/provider、不外发、不因缺少 collector 报错。

## 结构化 JSON 日志

- `LOG_FORMAT=text|json`（默认 `text`）。app 与 worker 启动时配置根日志（幂等：重复配置只更新既有 handler，不叠加、不移除其它 handler）。
- `LOG_LEVEL` 启动校验，合法值 `DEBUG/INFO/WARNING/ERROR/CRITICAL`（大小写不敏感）；非法值启动失败，报错只含配置项名。
- `json` 模式每行一个 JSON 对象，固定字段：

| 字段 | 说明 |
|------|------|
| `timestamp` | UTC ISO-8601，毫秒精度，`Z` 后缀 |
| `level` | 日志级别（INFO/WARNING/…） |
| `logger` | logger 名（如 `app.worker`） |
| `message` | 日志消息 |
| `service` | `janusgate-backend` 或 `janusgate-worker` |
| `environment` | `APP_ENV`（development/production） |
| `trace_id` / `span_id` | 仅当存在活跃 OTel span 时输出；32/16 位十六进制，与导出 span 一致 |
| `exception` | 仅有异常堆栈时输出 |

- **敏感信息边界**：日志只格式化调用方写入的内容；应用不记录请求体、查询串、Authorization/Cookie 等敏感头、令牌、密钥或明文秘密（错误日志沿用白名单码/异常类名口径）。第三方 `httpx` 的 INFO 请求日志会带完整出站 URL（可能含查询串），配置根日志时统一压到 WARNING（与接通前的有效语义一致）。`text` 模式行为兼容，输出人类可读行。
- **uvicorn 访问日志**：uvicorn/uvicorn.error/uvicorn.access 自带 handler 且 `propagate=False`，会绕过根日志。配置根日志时把这三个 logger 接入根日志（清自带 handler、`propagate=True`），`LOG_FORMAT=json` 下访问/启动日志同样输出 JSON。访问日志请求行的 `full_path` 含查询串（凭据可能经 `?token=`/`share_token=`/`ticket=` 传入），经 handler filter 在格式化前剥离，stdout 不含查询串。**lifespan 启动前**的 uvicorn 启动横幅（"Started server process"/"Waiting for application startup"）与导入期 Python warning 走 **stderr**（纯文本），不属 stdout JSON 流；Promtail 丢弃 stderr，故只采集应用 JSON 行。
- trace 关联：启用追踪后，请求处理期间产生的日志自动带 `trace_id`/`span_id`，可在 Loki 里按 trace_id 检索同一请求的全部日志行，再跳到 Tempo/Jaeger 看 span。

## OpenTelemetry 追踪

配置快照（Helm `config.*`、Compose 共享 environment 锚点、`.env.example` 同步）：

| 配置项 | 默认 | 校验 |
|--------|------|------|
| `OTEL_EXPORTER_OTLP_ENDPOINT` | 空（**关闭**） | 设置时必须 `http://` 或 `https://`；生产（`APP_ENV=production`）必须 `https://`。报错只含配置项名，不回显值 |
| `OTEL_SERVICE_NAME` | `janusgate` | 非空 |
| `OTEL_TRACES_SAMPLER_RATIO` | `1.0` | 0..1（TraceIdRatioBased，ParentBased 包裹，尊重上游采样决定） |
| `OTEL_TRACES_EXPORT_TIMEOUT_SECONDS` | `10` | >0 |

- **启用方式**：把 `OTEL_EXPORTER_OTLP_ENDPOINT` 指向 OTLP HTTP collector 基地址（如 `http://otel-collector:4318`），导出路径自动追加 `/v1/traces`。留空即完全关闭：不创建 exporter/provider、不挂中间件、不外发。
- **低敏属性**：span 保留路由模板（`http.route`，如 `/api/v1/assets/{asset_id}`）、方法、状态码、scheme/host/port，以及网络元数据 `net.peer.ip`/`net.peer.port`（客户端地址）与 `http.server_name`（Host 头）等低敏字段。查询串（`http.url`/`http.target`/`url.full` 的 `?` 后内容）、`url.query`、User-Agent、任何请求/响应头属性在 **span 结束前**（`_on_ending` 处理器，此时 span 仍可写）统一脱敏为 `[REDACTED]` 或去除——请求属性与响应头/异常事件分阶段写入，结束前单一钩子才能全覆盖（响应头 `set-cookie` 等若被运维开启捕获也会被脱敏）。异常事件只保留 `exception.type`（异常类名），丢弃 `exception.message`/`exception.stacktrace`，避免异常文本里的秘密被导出（与「错误只记异常类名」口径一致）。不采集请求体与用户输入。头捕获列表保持默认关闭。OTel 依赖精确 pin（见下），保证镜像与 CI 的脱敏时序一致。
- **低噪声**：`/health`、`/health/ready`、`/metrics` 排除，不产生 span；不产生 receive/send 内部 span。
- **导出失败语义**：BatchSpanProcessor 异步批处理导出，collector 不可达/导出失败只影响遥测（OTel 内部记日志），**不影响业务请求**（实测 endpoint 不可达时请求仍 200）。停机时 lifespan 优雅 `shutdown()` provider，flush 剩余 span。
- **生产更严**：与 S3/ES/Vault 等既有风格一致，生产环境设置 endpoint 时必须 HTTPS；开发/测试允许 http（collector 常为内网 http）。
- **依赖精确 pin**：OTel 四依赖（api/sdk/exporter-otlp-proto-http/instrumentation-fastapi）精确 pin 到锁定版本。runtime/worker 镜像 `pip install .` 不读 `uv.lock`，区间约束会让镜像解析到时序不同的 instrumentation 版本、脱敏时序可能静默失效；pin 保证镜像与 CI 锁定环境一致。升级走 `uv lock` 流程并重跑门禁。
- endpoint 是地址不是凭据，进 ConfigMap/environment；当前 scope 不需要认证头。**未来若 collector 需要 token/认证头，只放 Secret（Helm）或环境注入，不进 ConfigMap/文档样例**。

### worker 覆盖边界

worker 进程（`python -m app.worker`）启动时配置同一套结构化日志（`service=janusgate-worker`），JSON 模式可用。**本期 worker 不接 OTel span**：消费循环、通知/SIEM 投递、保留清理等后台作业不产生 trace；worker 内日志在无活跃 span 时不带 trace_id。worker 全链路 span 列后续。依赖随 runtime 镜像进入 worker 镜像（worker stage `FROM runtime`），镜像依赖完整。

## Loki/Promtail 样例

样例配置在 `deploy/monitoring/`（现场起步用，生产需换对象存储/认证/TLS）：

- `deploy/monitoring/loki.yaml`：单进程文件系统存储，`retention_period: 168h`（7 天）+ compactor 保留；查询条数/时长护栏。
- `deploy/monitoring/promtail.yaml`：`docker_sd_configs` 发现 JanusGate 容器，**只采集 stdout 的应用 JSON 行**。docker stage 解包后 `stream` 标签为 stdout/stderr：`{stream="stderr"}` match 丢弃 stderr 行（启动横幅等）；json stage 解析应用 JSON 行（解析失败不会自动丢行），timestamp stage 用日志内 UTC 时间，labels 提升 service/environment/level 后再以 `{service=""}` match 丢弃非 JSON/缺 service 的行。真实 promtail 3.5.1 实测：stdout JSON 行被采集且标签正确，stderr 横幅/stderr JSON/stdout 非 JSON 行均被丢弃。

标签与脱敏约定：

- **低基数标签只有 `service`/`environment`/`level`**（另附 `compose_service` 便于定位容器）。`trace_id`/`span_id` 是高基数值，**绝不做标签**，只留在日志行里供查询时解析（`| json | trace_id="…"`）。
- 应用侧日志本就不含请求体/查询串/敏感头/令牌/密钥，Loki 侧不做二次脱敏；现场若接入其它来源日志，须先脱敏再采集。
- 保留窗口按合规要求调整 `retention_period`；审计事件合规留存走数据库/外部归档（见 runbooks「数据保留与容量（E-2a）」），不依赖 Loki。

用法（样例）：backend/worker 设 `LOG_FORMAT=json`，按样例挂载 docker.sock（只读）与容器日志目录起 Promtail，Loki 查询 `{service="janusgate-backend", level="ERROR"}` 或 `{service="janusgate-worker"} | json | trace_id="<id>"`。Grafana 里 Loki（日志）+ Prometheus（指标）+ Tempo/Jaeger（trace）三数据源按 trace_id 互跳。

## 与 Prometheus 指标的关系

- 追踪与日志不替代指标：API 进程 `GET /metrics`（请求耗时直方图、审计写入失败、登录限流等）与 worker `/metrics`（`WORKER_METRICS_PORT>0` 时，默认关闭）仍是 Prometheus 抓取入口，见 `deploy/monitoring/phase5-prometheus.yaml` 与 runbooks。
- E-2a 保留清理指标 `janusgate_retention_cleanup_deleted_total`/`janusgate_retention_cleanup_failures_total` 只在 worker 进程递增（API 渲染同名序列但恒为 0）。
- 分工：指标看趋势/告警（Alertmanager），日志看单事件上下文（Loki），trace 看单请求跨服务路径（OTel collector → Tempo/Jaeger）。三者经 `trace_id` 关联。

## 部署同步与默认值

- Helm：`config.logFormat=text`、`config.otelServiceName=janusgate`、`config.otelExporterOtlpEndpoint=""`、`config.otelTracesSamplerRatio="1.0"`、`config.otelTracesExportTimeoutSeconds="10"`，经 ConfigMap 注入 backend/worker/migrate。
- Compose：backend/worker 共享 environment 锚点含同名键，默认值与代码一致；`LOG_LEVEL` 经 `.env` 注入。
- `.env.example` 含全部键与默认值。默认 text/关闭，升级不改变既有行为。

## 现场未验收项

- 真实 OTel Collector/Tempo/Jaeger、Loki/Grafana 现场联调、日志留存与采样比例调优未验收（本机为确定性单元/集成测试与配置门禁）。
- 前端浏览器追踪（RUM）不在本期范围。
- worker 全链路 span 未纳入（覆盖边界见上）。
- 新增 OTel 依赖后的镜像构建与现场部署未验收（依赖已入 `pyproject.toml`/`uv.lock`，runtime/worker 镜像经 `pip install .` 继承）。

交叉入口：[安装手册](install.md)（配置快照与启用步骤）、[操作 Runbook](runbooks.md)（「可观测性（E-2c）」运维入口、「数据保留与容量（E-2a）」）。
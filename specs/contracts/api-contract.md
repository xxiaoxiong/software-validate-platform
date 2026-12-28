# API 契约与权限矩阵（V4.1）

前缀：业务 API `/api/v1`；OpenAPI `/api/openapi.json`；健康 `/healthz`（liveness）、`/readyz`（readiness，检查 DB/迁移表/存储可写）、`/version`（构建与契约版本指纹）。

## 1. 通用约定
- 时间：存储与传输 UTC ISO-8601（带 `Z` 或偏移）；查询区间一律半开 `[from, to)`，非法（`from >= to`、跨度超上限）返回 `422 INVALID_TIME_RANGE`。UI 显示本地时区并明确标注。
- 分页：既有列表保持 `page/page_size` + `total`；诊断事件流使用不透明 `cursor`（base64url JSON `{t, id}`，排序 `occurred_at DESC, event_id DESC`），返回 `{items, next_cursor, coverage}`，等时戳不丢不重。默认 `limit=50`（1–200）。
- 幂等：创建/动作类接口接受 `request_key` 或 `Idempotency-Key`（8–64 字符），相同键返回原结果并带 `duplicate`（或 `Idempotent-Replay: true` 头）。
- 错误体：`{error_code, message, details, request_id}`；前端错误卡展示 `request_id` 并提供「复制诊断 ID」。响应头 `X-Request-ID` 返回服务端可信 ID。
- 错误码（稳定集合，沿用既有命名并新增）：`INVALID_TIME_RANGE`、`INVALID_REQUEST`、`VALIDATION_ERROR`、`UNAUTHORIZED`、`ACCESS_DENIED`、`FORBIDDEN`、`NOT_FOUND`、`ATTEMPT_RUNNING`、`STALE_STATE_REVISION`、`STALE_DRAFT`、`NOTHING_TO_RESUME`、`RERUN_INSTALL_REQUIRES_NEW_ATTEMPT`、`ACKNOWLEDGE_RECOVERY_REQUIRED`、`ACCEPTANCE_SIGNED`、`SIGNOFF_NEEDS_REVIEW`、`GENERATION_MISMATCH`、`EXPORT_TOO_LARGE`、`EXPORT_QUOTA_EXCEEDED`、`INSUFFICIENT_STORAGE`、`INSUFFICIENT_GUEST_SPACE`、`LOG_EXPIRED`、`LOG_SOURCE_UNAVAILABLE`、`EVIDENCE_INCOMPLETE`、`EXPORT_EXPIRED`、`UPSTREAM_TLS_UNTRUSTED`、`UPSTREAM_UNREACHABLE`。

## 2. 权限与能力矩阵（代码权威 `app/deps.py`）
新增项目能力并固化默认表：
| capability | viewer | delivery | engineer | admin(项目角色) |
|---|:---:|:---:|:---:|:---:|
| `project.read` | ✓ | ✓ | ✓ | ✓ |
| `validation.run` / `deployment.execute` / `acceptance.record` / `acceptance.sign` / `report.publish` |  | ✓ | ✓ | ✓ |
| `asset.manage` / `sandbox.manage` / `project.members` |  |  | ✓ | ✓ |
| `project.quota` / `infrastructure.manage` |  |  |  | ✓ |
| `endpoint.access`（为自己开启本人应用访问会话） | ✓ | ✓ | ✓ | ✓ |
| `diagnostic.read`（统一诊断/时间线查询；无 `audit.read` 时审计子集仅限本人或任务业务摘要且隐藏 IP/敏感属性，运行原始日志受限） | ✓（仅任务时间线/业务摘要，不含运行原始日志与审计详情） | ✓ | ✓ | ✓ |
| `diagnostic.export`（导出脱敏诊断包） |  | ✓ | ✓ | ✓ |
| `audit.read`（项目完整操作审计与详细诊断字段、IP） |  |  | ✓ | ✓ |

系统能力（**不**放进 `PROJECT_CAPABILITIES`，仅 `user.role == 'admin'` 平台管理员）：
- `audit.read_system`、`diagnostic.read_system`、`diagnostic.export_system`、`retention.manage`。
- 全局/系统接口：路径 `/api/v1/system/diagnostics/...` 或 `/api/v1/system/audit-policy`，普通项目接口即使传 `project_id` 参数也不得越权切到全局。

访问判定顺序（防存在性泄露 + 防权限撤销后旧链接有效）：
1. 先校验认证用户有效（每次请求实时查 `User.is_active`）；无令牌/禁用 → 401。
2. 跨项目访问（目标对象 `project_id` 不属于当前用户可访问项目，或非成员猜 ID）→ HTTP 404，`error_code="ACCESS_DENIED"`，独立事务写 `security.access_denied` 审计（`outcome=DENIED`）。
3. 属于项目但能力不足（例如 viewer 调导出）→ HTTP 403，`error_code="ACCESS_DENIED"`，独立事务写 `security.access_denied` 审计。
4. 导出列表/详情/下载、后台导出 Job 运行前与完成下载前都必须重新校验请求者当前权限；导出包绑定创建时 `project_id`/`scope`，若创建后被移出项目或角色降权，下载返回 `ACCESS_DENIED` 并记录审计。审计/导出接口响应 `Cache-Control: no-store`。

## 3. 任务、上传、端点与签验新增/变更端点
- `GET /projects/{pid}/validation-tasks/{tid}/workspace`：原字段 + `state`（状态契约 v1 对象），`available_actions` 与 `state.allowed_actions` 一致。
- `GET /projects/{pid}/validation-tasks/{tid}/state`：返回 `state`（支持 `If-None-Match` 携带 state_revision 提示，响应含 `server_time`、`state_revision`）。
- `POST /projects/{pid}/validation-tasks/{tid}/actions`：见 `state-contract.md` 第 6 节。
- `POST /projects/{pid}/validation-tasks/{tid}/orchestrate`：保持；`POST .../orchestrate/resume`：保持路径，委托 `resume` 动作（支持 `acknowledge_recovery`）。
- 上传异步 finalize：
  - `POST /projects/{pid}/artifacts/upload-sessions/{sid}/complete`：HTTP **202**（幂等重复完成且已入队也返回当前状态 202/200，带 `upload_id`、`state`、`finalize_job_id`、`artifact_id`（未完成可已预分配或完成后填）、`phases`），不再在请求内做 SHA256/analyze。当 `upload` 已完成时返回 `200` 与完整 artifact 字段并保留 `upload_id`。
  - `GET /projects/{pid}/artifacts/upload-sessions/{sid}`：返回 `upload_status` 扩展：`state`（`UPLOADING`/`FINALIZING`/`COMPLETED`/`ABORTED`/`EXPIRED`/`FAILED`/`MISSING`）、`artifact_id`、`finalize_job_id`、`sha256_actual`、`phases: {upload:{status,percent}, hash:{status,percent}, verify:{status}, analysis:{status}}`、`error`。
  - Worker handler：`artifact.finalize`，后台完成哈希→校验→原子链接→流式安全分析，崩溃后重试幂等；`Artifact.state` 完成后才为 `READY`/`ANALYZED_WITH_WARNINGS`（失败 `FAILED`）。
- 应用入口：
  - `ApplicationEndpoint` 输出扩展：`entry_kind`（`web`/`non_web`）、`required`、`expect_status`、`health_path`、`last_probe_at`、`entry_ready`、`can_access`、`access.url`（稳定非秘密 origin URL 或空）、`access.launch_url`（仅 `POST .../access` 或 `POST .../session-ticket` 返回一次性跳转 URL；**列表/详情不返回一次性 ticket 或 bearer token**）。
  - `POST /projects/{pid}/application-endpoints/{eid}/access`：开启访问并对当前用户签发会话，返回 `{url (稳定 origin), launch_url (一次性 ticket 跳转), app_host, mode, expires_at (会话到期), session_expires_at, origin_stable: true, warnings, ...}`。无独立域时回退受限 path 预览并在 `warnings` 明示。
  - `GET /projects/{pid}/application-endpoints/{eid}/access`（或列表内 `access`）：返回稳定 `url` 与当前用户授权态（`authorized`, `session_expires_at`），不返回长期秘密；无有效会话但 origin 可用时 `url` 仍可用于已登录浏览器自动跳转授权或展示「需打开授权」。
  - `DELETE /projects/{pid}/application-endpoints/{eid}/access`：撤销访问（默认撤销该端点所有用户会话与分享；`?scope=mine` 只注销本人会话），所有已建立 WS/SSE 在 ≤2s 内断开。
  - 应用源内票据兑换（Nginx 8090 将请求直接代理至后端 `app_proxy` 或保留 auth_request）：`GET http://<origin_key>.<domain>/__vvp_session?ticket=...` → 校验票据（单次、未过期、Host 匹配）→ `Set-Cookie: vvp_app_session=<sid>.<secret>; HttpOnly; SameSite=Lax; Path=/` → 302 到干净路径。无会话访问 HTML 页面 → 302 到工作台 `/app-auth?endpoint_id=...&return=...`（登录用户自动换取一次性 ticket 跳回，匿名用户在控制面登录后再跳回）。
  - 分享：`POST /projects/{pid}/application-endpoints/{eid}/shares`（`delivery` 及以上，`{ttl_seconds (60..604800), label, max_uses}`）返回显式分享 URL（含短期可撤销 share token，审计记录）；`GET .../shares` 列出未过期分享元数据（不含明文 token）；`DELETE .../shares/{share_id}` 撤销指定分享及其会话。
- 签验代次：
  - `POST /projects/{pid}/deployment-runs/{rid}/checks`：行锁下递增 `run.check_generation`，`CheckRun.generation` 关联新代次；若之前已签，当前 `signoff_state` 转为 `NEEDS_REVIEW`（原签名快照移入 `acceptance_signoffs` 且 `invalidated_at` 记录，历史报告不变）。完成后同步当前 attempt `checks` StageOperation。
  - 改变入口配置（增删改入口、`PATCH` 入口）递增 `entry_config_revision` 并把当前未复检结果标 `NEEDS_REVIEW` 或触发入口复检（入口变更至少使当前签验进入 `NEEDS_REVIEW`）。
  - `POST /projects/{pid}/deployment-runs/{rid}/acceptance`：`sign=true` 要求当前 `run.state == 'SUCCEEDED'`、非诊断/TCG、当前 `check_generation` 的检查全部通过、当前代次检查指纹与入口配置版本未漂移、验收必测项覆盖；已签当前代次返回 `409 ACCEPTANCE_SIGNED`；存在被新代次取代的签验时只有重新满足条件并显式确认才能对**新代次**签新记录（写新 `AcceptanceSignoff` 行，不改旧行）。签验写入 `signed_check_generation`、`signoff_state='SIGNED'`、`acceptance_signed_at/by` 并绑定 `evidence_fingerprint`。

## 4. 诊断与审计 API（冻结路径）
项目范围（`/api/v1/projects/{project_id}`，所有参数均需与服务端 ACL 联合）：
- `GET /audit-logs`：向后兼容原响应 `{items, total, page, page_size}`，`minimum` 保持 `delivery`；**只返回该项目记录**（修复混入 `project_id IS NULL` 全局记录的问题）；新增可选过滤参数向后兼容扩展，委托统一查询服务。
- `GET /diagnostics/events`：参数 `category`（`all|audit|timeline|runtime`）、`from`、`to`、`task_id`、`attempt_id`、`job_id`、`job_attempt_no`、`stage`、`severity`、`outcome`、`actor_id`/`user_id`、`source`、`error_code`、`trace_id`、`request_id`、`operation_id`、`sandbox_id`、`deployment_run_id`、`endpoint_id`、`node_id`、`q`（限长 ≤120，仅搜已脱敏 `message`/`event_type`/`error_code` 受控前缀，禁止无界 JSONB 任意搜索）、`cursor`、`limit`。返回 `{items, next_cursor, coverage: {sources, missing, sampled, timezone, from, to, high_watermark}}`。
- `GET /diagnostics/events/{event_id}`：完整脱敏详情与关联证据引用；跨项目返回 404 `ACCESS_DENIED`。
- `GET /diagnostics/summary`：同过滤范围；返回 `window`、`denominators`（`event_count`、`distinct_task_ids`、`distinct_attempt_ids`、明确任务成功/失败分母仅来自任务/尝试终态事实而非事件条数）、`by_severity`、`by_outcome`、`by_source`、`top_error_codes`、`failed_stages`、`buckets`（按时间桶计数，桶大小随窗口自适应并返回 `bucket_seconds`）、`duration_ms`（基于有真实起止的配对事件）、`sampled: false`（若超限截断统计则标 `truncated: true` 与范围）、`coverage`。
- `GET /validation-tasks/{task_id}/diagnostics`：任务诊断聚合视图，支持 `attempt_id`（默认当前尝试，另返回 `attempts` 供切换全部尝试）、阶段时间线、上游/下游 trace/因果关联、步骤日志引用与 `source_coverage`。
- `GET /diagnostics/logs/{log_id}`：`LogFile` 索引授权读取；参数 `offset`、`limit_bytes`（默认 65536，上限 262144）或 `tail=true`；仅按索引记录的受控对象键读取并校验 `path` 在受管日志根内，**绝不接受客户端传文件路径**；过期/缺失返回 `410 LOG_EXPIRED` 或 `503 LOG_SOURCE_UNAVAILABLE`；返回 `{text, offset, next_offset, total_bytes, truncated, sha256, log}`。
- `GET /diagnostics/stream`：SSE（`text/event-stream`），参数同 events + `follow_token`/`cursor`；每轮按 `observed_at` 增量游标拉取并以 `event_id` 去重，每 1.5s 轮询、15s `: keepalive`，每轮重新校验用户与项目权限，客户端断开即退出；不重放超出权限历史。
- `POST /diagnostics/exports`：异步创建导出，`202` 返回 `{export_id, job_id, state: "QUEUED", expires_at, estimated_bytes, scope, high_watermark}`；Body `{mode: "time"|"task", from?, to?, timezone?, task_id?, attempt_ids?, categories?, levels?, sources?, formats? (默认 ["zip"]), detail? ("compact"|"standard"|"detailed"), q?, severity?, outcome?, error_code?, idempotency_key?}`。时间默认最近 24h、最长 30 天（任务范围不受 30 天截断但受大小/权限/保留限制）；单包默认上限 512 MiB、单次时间导出或过滤超限显式 `EXPORT_TOO_LARGE` 或引导 `compact`。
- `GET /diagnostics/exports`、`GET /diagnostics/exports/{export_id}`、`GET /diagnostics/exports/{export_id}/download`（再次鉴权、`Content-Disposition` 固定安全文件名、`Cache-Control: private, no-store`、写 `diagnostic.export_download` 审计；过期 `410 EXPORT_EXPIRED`、权限失效 `403/404 ACCESS_DENIED`）、`POST /diagnostics/exports/{export_id}/cancel`（取消并清理临时文件、审计）。

系统范围（仅平台管理员 `user.role == 'admin'`，独立系统 ACL）：
- `GET /system/diagnostics/events`、`GET /system/diagnostics/summary`、`GET /system/diagnostics/self-check`（G21 自诊断：各来源最近事件时间、索引延迟、未关联/legacy 比例、spool 待重放数与 dropped 计数、保留与配额、导出积压、Agent/Worker 在线、版本/时区/模块可用性）、`POST /system/diagnostics/exports`（`scope='system'`）。
- `GET/PUT /system/audit-policy`：查看/修改保留天数（`audit_days` 30–3650 默认 180、`timeline_days` 7–365 默认 90、`runtime_days` 1–90 默认 30、`debug_days` 1–30 默认 14、`export_ttl_days` 1–30 默认 7）、配额（`export_max_bytes` 默认 536870912、`export_max_concurrent` 默认 2、`export_project_daily_quota` 默认 10 GiB）、`pseudonymize_ip`、`audit_fail_closed`；修改写 `retention.policy_change` 审计（前后值脱敏）；禁止通过修改策略绕过法律/证据保护（已锁定签验证据不受 GC）。

## 5. OpenAPI 与类型契约
- `npm --prefix frontend run gen:api` 从运行中/导出的 OpenAPI JSON 生成 `src/api/openapi-types.ts`（无运行时依赖的本地 Python/Node 生成器 `scripts/dev/generate_openapi_types.py` 或 Node 脚本，离线可运行）；typed client 放 `src/api/client.ts`，领域适配放 `src/api/*.ts`。`any` 仅允许在未迁移 legacy adapter 边界并通过 eslint 例外注释登记到期日。

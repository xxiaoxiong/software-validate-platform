# 诊断事件与审计数据契约（`schema_version = "1.0"`）

JSON Schema：`shared/schemas/diagnostic-event.schema.json`；导出 manifest：`shared/schemas/diagnostic-export-manifest.schema.json`。

## 1. 统一关联上下文与生命周期
- `request_id`（64 字符内）：服务端中间件生成的 UUID hex，**不信任**外部头直接作为主 ID；外部 `X-Request-ID` 校验 `^[A-Za-z0-9_-]{1,64}$` 后存入 `attributes.client_request_id`。响应头 `X-Request-ID` 返回服务端 ID。
- `trace_id`（32 hex 小写，W3C 兼容）：一次因果链。优先从合法 `traceparent`（`00-<32hex>-<16hex>-<2hex>`，且非全 0）解析，其次合法 `X-Trace-ID`（32 hex），否则新生成。长任务跨天重试不强行共用一个 trace：首次/每次动作生成新 trace，并持久化 `root_trace_id`（写入 `job.context.root_trace_id`）以 link 因果链。
- `span_id`（16 hex）：每次请求/Job 执行生成，跨线程/任务用 token 保存并 `reset`，`finally` 强制恢复，严禁跨项目残留。
- 持久化传播：`enqueue()` 将 `{trace_id, root_trace_id, request_id, task_id, attempt_id, initiator_user_id, stage, operation_id}` 写入 `jobs.context` JSONB；Worker `claim` 后从 DB `job.context` 恢复并交叉验证 `task_id/attempt_id` 确属 `job.project_id`（不一致则置空拒绝关联并在事件中记 `UNLINKED`），在 `finally` 清空全部上下文。
- Host Agent：调用 `HostAgentClient` 时自动附带 `operation_id`（已存在 RPC 字段/头，未显式传时从上下文生成稳定 `op-...`）与 `X-Trace-ID`（Agent 忽略额外头不影响既有鉴权）；平台侧写 RPC 请求/结果摘要诊断事件并关联 `node_id` 与 `operation_id`（Agent 原有 stdout JSON 日志轮转保留）。
- 未知/不适用的关联键一律为 `null`（或在非空字符串列中存 `""` 并在 JSON Schema 序列化映射为 `null`），**禁止按时间接近或名字猜测关联**；历史迁移数据 `scope='legacy'`、`event_type` 保留原 `action`、缺失关联显示 `legacy`/`UNLINKED`，不伪造 `request_id`/`attempt_id`。

## 2. 标准事件字段（对外 JSON）
| 字段 | 类型 | 长度/枚举 | null 条件与语义 |
|---|---|---|---|
| `schema_version` | string | `"1.0"` | 非空 |
| `event_id` | string (uuid/ULID 兼容字符串) | 36 字符 UUID 或等价稳定 ID | 非空；幂等去重键（审计/JobEvent 投影用 uuid5 确定性生成） |
| `category` | enum | `audit` / `timeline` / `runtime` | 非空，内部存储与查询维度 |
| `source` | string | `api`/`worker`/`host-agent`/`gateway`/`guest`/`audit`/`orchestrator` | 非空，事件来源组件 |
| `source_seq` | integer | ≥0 | 单调序号（JobEvent.seq 或每源序号），未知为 0 |
| `occurred_at` | string (UTC ISO8601) | — | 事件发生时间（UTC 存储） |
| `observed_at` | string (UTC ISO8601) | — | 平台接收/入库时间；跨机因果不依赖二者相等，时钟偏差 >5s 在 coverage 标记 |
| `project_id` | integer\|null | >0 | 系统范围事件为 null |
| `scope` | enum | `project` / `system` / `legacy` / `legacy_project` | 非空；`legacy` 为历史 project_id=NULL 记录，**绝不**混入普通 system 或任意项目查询 |
| `actor_type` | enum | `user` / `service` / `anonymous` / `share` | 非空 |
| `actor_id` | string\|null | ≤64 | 用户 ID 字符串或 worker/service ID |
| `initiator_user_id` | integer\|null | — | 触发用户（后台 Worker 行为追溯发起人） |
| `username` | string | ≤64 | 非秘密账号名；未知为 `""` |
| `task_id` / `attempt_id` | integer\|null | >0 | 已交叉验证归属后填写 |
| `job_id` / `job_attempt_no` | integer\|null | >0 | Job 与领取尝试号（`jobs.attempts`） |
| `sandbox_id` / `deployment_run_id` / `check_run_id` / `endpoint_id` / `node_id` | integer\|null | >0 | 对应实体存在且项目一致时填写 |
| `trace_id` / `request_id` / `span_id` / `operation_id` | string\|null | trace 32hex、span 16hex | 上下文中有则填，否则 null |
| `stage` | string | ≤48 | `precheck/plan/sandbox/repro/deploy/checks/endpoints/acceptance/upload/export/...` |
| `event_type` | string | ≤96 | 点分事件名；审计类同时映射 `action` 字段（响应中 `action` 与 `event_type` 并存） |
| `severity` | enum | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL` | 严重程度，**不等于** outcome |
| `outcome` | enum | `STARTED`/`SUCCEEDED`/`FAILED`/`DENIED`/`CANCELLED`/`BLOCKED`/`SKIPPED`/`UNKNOWN` | 操作结果；业务报告结论 `PASS_IN_SCOPE/CONDITIONAL/INCOMPLETE` 原样放 `attributes.verdict` 或 `outcome` 扩展保留（业务结论字段单列 `verdict` 优先，见下） |
| `error_code` | string\|null | ≤96 | 失败/拒绝时尽量填写；脱敏不得删除 |
| `message` | string | ≤2000 | 已脱敏摘要（中文人话事件名/结果说明） |
| `duration_ms` | integer\|null | ≥0 | 仅有真实起止测量时填写，不虚构 |
| `object_type` / `object_id` | string | ≤64 | 审计对象类型与 ID（字符串） |
| `attributes` | object | ≤32KB（受控白名单键，键名 `^[A-Za-z_][A-Za-z0-9_.-]{0,63}$`，≤64 键） | 深度脱敏、截断后的安全属性；删除项目时归属快照放 `project_scope_key` 不暴露秘密 |
| `evidence_refs` | array[string] | 每项 ≤160，≤50 项 | 例如 `log:123`、`step:456`、`report:78`、`artifact:9`、`sha256:...` |
| `redaction_version` | string | `"1"` | 脱敏策略版本 |
| `integrity_status` | enum | `VERIFIED` / `LEGACY` / `UNVERIFIED` / `REDACTION_FLAGGED` | 哈希链/来源完整性状态；历史迁移审计为 `LEGACY` |

序列化时内部空串 `""` 的关联字段（trace_id/request_id/error_code/stage 等可空字段）在 API/导出 JSONL 中规范化为 `null`（字符串可空的内部 DB 默认值减少索引膨胀），确保机器消费者判断一致。

## 3. 事件覆盖目录（与状态机/动作同一字典）
权威代码字典：`app/diagnostics/catalog.py`（`EVENT_CATALOG: dict[str, EventSpec]`，含中文标题、默认 severity、域、是否安全审计、必需字段、是否采样）。所有动作前缀映射与最小覆盖：
- **身份与安全**（全为 `audit`，禁止采样）：`auth.login`(SUCCEEDED)、`auth.login_failed`(DENIED/FAILED)、`auth.account_disabled`(DENIED)、`auth.logout`、`auth.password_change`、`security.access_denied`(DENIED)、`project.member_change` / `project.member_role` / `project.member_remove`（沿用现有 action 并映射规范 event_type，保留原 action 兼容）、`user.role_change`、`auth.password_reset`、`endpoint.access_issue`、`endpoint.access_revoke`、`endpoint.share_create`、`endpoint.share_revoke`、`access.session_create` / `access.session_revoke`、`diagnostic.view`、`diagnostic.export_create` / `diagnostic.export_download` / `diagnostic.export_cancel` / `diagnostic.export_failed`、`retention.policy_change` / `retention.cleanup`。
- **环境与匹配**（业务动作写 audit，过程进 timeline）：`environment.import` / `environment.snapshot_import`（含 snapshot 哈希、缺失必备字段计数）、`environment.delete`（沿用现有 action）、`template.recommend`（timeline 聚合）、`compatibility.run` / `compatibility.run_create`（现有 action 兼容）、`contract.publish`、`plan.confirm`、`risk.acknowledged`。
- **交付与存储**：`artifact.upload_init`、`artifact.upload_abort`（现有动作覆盖/补齐）、`artifact.upload_complete`（finalize 真正完成后才记 SUCCEEDED，入队只记 `artifact.upload_finalizing` 事件 outcome=STARTED，**不得提前记上传成功事实**）、`artifact.finalize_failed`(FAILED)、`artifact.analyze`、分片不写逐片 audit（仅运行级指标）、`bundle.create` / `bundle.publish` / `bundle.update` / `bundle.freeze`（沿用现有 bundle action）、`capacity.estimate`、`capacity.enospc`。
- **任务编排**（timeline + 关键动作 audit）：`validation.draft_save`（audit 关键保存/草稿关键变化，不每键入一次记录）、`validation.orchestrate`、`validation.orchestrate_resume`、`task.action`（含具体子动作属性）、`attempt.created`、`stage.transition`（`job.stage` / `orchestrator.mark` 权威迁移点发 timeline，`event_type=stage.transition`，`outcome` 映射阶段状态，`SUCCEEDED` 阶段完成与 `FAILED` 区分；`state_revision` 写入 attributes 去重）、`job.queued` / `job.claimed` / `job.heartbeat_lost` / `job.retry` / `job.timeout` / `job.cancel` / `job.lease_recovered` / `worker.recovery` / `lock.conflict` / `idempotency.replay`（后两者聚合采样低频即可）。
- **节点与 Guest**（timeline + 节点生命周期关键 audit）：`node.register` / `node.selfcheck` / `image.verify` / `image.validate` / `sandbox.create.*` / `sandbox.start` / `sandbox.stop` / `sandbox.reset` / `sandbox.delete`（沿用现有 action + timeline `sandbox.state.changed`）、`sandbox.qemu_mode`（`backend=kvm` 或 `tcg`，CPU/ABI 差异摘要）、`transfer.file`（文件元数据：相对路径、字节、SHA256、覆盖策略，不含内容；批量聚合）、`disk.watermark` / `network.failed`、自动回收 `sandbox.reap`。
- **部署与检查**：`deployment.create`、`deployment.step.started` / `deployment.step.finished`（`exit_code`、`duration_ms`、`evidence_refs` 指向 `step-log`，`outcome` 区分成功失败）、`deployment.finished`（`attributes.run_state` 原始结论）、`checks.rerun_started` / `checks.rerun_finished`（`attributes.generation`、`passed/failed` 计数）、`manual.session_start` / `manual.session_verify` / `manual.session_convert` / `manual.session_update`（手工探索与正式区分 `attributes.scope_note` / `exploratory=true`）、`drift.detected`。
- **访问与验收**：`endpoint.declare` / `endpoint.update` / `endpoint.delete` / `endpoint.probe`（timeline `endpoint.probe.finished` 带 `probe_status`、`http_status`、失败层）、`endpoint.access_issue` / `endpoint.access_revoke`（**绝不包含 URL token/cookie/ticket**，只含 `preview_id`、`mode`、`expires_at`、`scope`）、`gateway.request`（运行/网关摘要：endpoint_id、协议、status、duration_ms、request_id、失败类型，无 query/header secret）、`acceptance.submit`（每项结果计数）、`acceptance.signed`（签验代次 `generation`、指纹）、`report.generate`、`report.download`（审计 + timeline 元数据）。
- **交互与平台**：`terminal.open`、`terminal.connect`、`terminal.close`（显式关闭）、`terminal.exit`（自然结束 / WS 断开 / 取消 / 异常，含 `duration_seconds`、`close_reason`，**不含按键/输出内容**）、文件上传/下载/覆盖元数据（沿用 `api/sandbox.py` 现有文件 audit action 并补元数据关联）、`api.error`（运行日志 ERROR/WARNING，5xx 或显式业务异常）、`service.started` / `service.error`、`audit.spool_replayed` / `audit.spool_gap` / `diagnostics.dropped`。

## 4. 现有 92 处 `record_audit` 调用点复核基线（2026-12-28 实测 AST）
基线 HEAD `a52c8e3` AST 精确统计：`record_audit` 调用表达式 **92 处**（定义 1 处另计），**0 处**显式传 `request_id`，**0 处**显式传 `ip`。按文件分布：
`api/sandbox.py` 16、`api/products.py` 11、`api/workbench.py` 10、`api/compatibility.py` 7、`api/environment.py` 7、`api/deployment.py` 6、`workbench/orchestrator.py` 6、`api/admin.py` 4、`api/auth.py` 4、`api/projects.py` 4、`api/knowledge.py` 3、`api/validation.py` 3、`workbench/manual.py` 3、`api/guest_uploads.py` 2、`sandbox/image_probe.py` 2、`workbench/endpoints.py` 2、`api/jobs.py` 1、`api/read_tickets.py` 1。
统一改造策略：**不逐个删改破坏既有 action 名**，由重写后的 `app.audit.record_audit` / `AuditWriter` 在保持 `action` 原值（`event_type` 同步映射规范名，`action` 原样兼容返回）的同时自动注入上下文（actor/initiator/request/trace/task/attempt/job/stage/ip）、统一脱敏 `detail`、设置 `severity`/`outcome`/`error_code`/`scope`/`project_scope_key`、写哈希链并同事务投影到 `diagnostic_events`。显式失败/拒绝审计走 `record_audit_independent`（独立事务 + 本地脱敏 spool）。

## 5. 日志来源 Map
| 来源 | 原始/权威位置 | 入 `diagnostic_events` 策略 | 导出方式 |
|---|---|---|---|
| 操作审计 | `audit_logs`（append-only） | 同事务/独立事务投影 `category='audit'`，带 `audit_id` | 按高水位 `audit.id <= H` 查询导出 `audit.jsonl` / `audit.csv` |
| Job 过程事件 | `job_events`（job 内 `seq`） | `queue.append_event` 同事务投影 `category='timeline'`，`origin='job_event'`、`source_seq=seq`、确定性 `event_id=uuid5(job_event)` | 按 `diag.id <= H_diag` 且 project/task 可信关系导出 `timeline.jsonl` |
| 阶段/端点/节点迁移 | `StageOperation` / `Sandbox` / `ApplicationEndpoint` / `CheckRun` / `Report` 表 | 在状态迁移事务调用 `emit_event()` 发 `timeline`（`event_id` 可传业务幂等键派生值防重） | 同上；历史重建工具 `rebuild_projection()` 可重放 |
| 后端/Worker 运行日志 | stdout JSON + `storage/logs/runtime/{service}/*.jsonl`（旋转段） | WARNING+ 与显式任务关联事件经有界队列异步入 `runtime`（队列满丢低优先级并累计 dropped 计数，安全/终态不丢） | `LogFile(kind='runtime_segment')` / 段索引按时间窗与字节边界流式读取，输出 `logs/api.jsonl` / `worker.jsonl` |
| Host Agent | Agent stdout JSON 请求摘要（`operation_id`）+ 平台 RPC 侧封装事件 | 平台 RPC client 记录发起/完成/失败摘要（带 `operation_id`、`node_id`）到 timeline；Agent 自身应用事件通过受限端点回传时校验节点身份与 task/sandbox 关系 | 从平台持久化事件与已索引的受控日志段导出 `host-agent.jsonl`；不开放任意 journalctl |
| 网关/应用代理 | `app_proxy` 结构化日志 `logger="app.gateway"` + 旋转 JSONL | 生成 `gateway.request` 摘要（去 token/query/敏感 header）入 `runtime` | 导出 `gateway.jsonl`（过滤后摘要，不是原始含 token access log） |
| 步骤/检查日志 | 既有 `logs/p{pid}/deployment/...` 与 `LogFile` | 不逐行灌 DB；通过 `LogFile` 索引（填齐 job/sandbox/run/attempt/project）和 `DeploymentStep.log_path` 引用关联 | 二次脱敏后流式写入 `logs/deployment/run{R}-step{S}.log`，记录 SHA256；超限/缺失写入 `missing_ranges` |

## 6. 排序、时钟与一致性
- 列表排序：`occurred_at DESC, event_id DESC`，keyset 游标 `(occurred_at, event_id)`，等时戳严格不丢不重；因果分析辅以 `parent_event_id` / `caused_by_event_id`（存 `attributes`）、`source_seq`、`trace_id` 链。
- 导出高水位：创建导出任务时冻结 `cutoff_observed_at = now_db() - 2s`（安全余量规避在途事务乱序提交）、`H_diag = max(diagnostic_events.id)`（整数自增内部列，比字符串 event_id 更适合范围高水位：`diagnostic_events` 内部另有自增 `seq BigInteger` 唯一列用于高水位 `seq <= H`）、`H_audit = max(audit_logs.id)`、`H_job_event = max(job_events.id)`。导出**只**读取 `<= H` 的记录，之后产生的事件（包括导出动作本身的审计）绝不混入；跨源非单一事务快照在 ADR-0003 与 manifest `consistency_note` 中明确说明。

# ADR-0003 审计事实、统一读投影、JSONL 段与导出高水位快照

- 状态：`Accepted`（V4.1）

## 决策
1. **不另起平行业务事实表**，采用「权威事实 + 单一可重建读投影」：
   - `audit_logs` 是安全/操作审计唯一事实源（追加写，哈希链）。
   - `job_events`（Job 内 `seq`）与 `StageOperation`/`DeploymentRun` 等领域状态表是过程事实源。
   - `diagnostic_events` 是唯一统一查询读索引/投影（`category ∈ {audit, timeline, runtime}`），含内部自增主键 `id` 与业务 `event_id`（唯一，支持幂等去重）。审计与 JobEvent 使用确定性 `event_id`（uuid5）并在写入源表**同一数据库事务**插入投影；非事务来源（独立失败审计、Agent/Gateway/Runtime）使用全局唯一 `event_id` 插入并用 PostgreSQL `INSERT ... ON CONFLICT (event_id) DO NOTHING` 幂等去重。
   - 投影指针 `audit_id`/`job_event_id` 为普通整数软引用（不加 CASCADE 外键，防止删 Job 级联抹掉审计时间线投影或反序 flush 问题）；保留清理与 `rebuild_projection()` 负责一致性维护。删除业务对象（Guest/Job）**不删除**审计与已记录的关键过程事件投影。
   - 提供 `rebuild_projection(from_id, to_id, batch_size)` 从存活的 `audit_logs` 与 `job_events` 分批重建缺失投影（`ON CONFLICT DO NOTHING`），进程崩溃导致投影丢失时可补齐；审计行本身若在提交前崩溃则业务事务一同回滚，绝不出现“业务已提交但成功审计被回滚”的分裂。
2. **事务与失败审计可靠性**：
   - 成功业务变更：`record_audit(session, ...)` 只使用调用方 session，随业务事务提交/回滚。
   - 失败/拒绝安全审计：调用方先 `session.rollback()`（或本来就不写业务行），调用 `record_audit_independent(...)`：先将**已脱敏**的审计 JSON 追加到本地 spool 文件 `storage/audit-spool/pending-<date>-<pid>.jsonl` 并 `flush()+os.fsync()`；再开新 `SessionLocal()`（设 `lock_timeout='3s'`）插入 `audit_logs` 与投影并提交；成功后把 spool 行标记为已同步（重写/合并 compact 到 `done` 偏移或按文件记录已同步 `event_id` 索引并在重启重放时靠 `event_id` 唯一约束幂等跳过）。DB 不可用时记录保留在本地脱敏 spool，后台 Worker 每周期调用 `replay_audit_spool()` 重放（上限与退避控制），`/metrics` 与自诊断接口暴露 `vvp_audit_spool_pending` 与 `vvp_diag_dropped_total`。spool 磁盘用量设上限（默认 128 MiB），满时保留安全审计并触发告警事件。
3. **运行 JSONL 段与 LogFile 索引**：
   - `setup_logging()` 为 `api`（默认进程）与 `worker`（环境 `VVP_SERVICE_NAME=worker`）配置 `RotatingFileHandler` 或自管大小轮转（单段 32 MiB，备份 8 段，总量受配额控制）写 `storage/logs/runtime/<service>/<service>-<yyyymmdd>-<seq>.jsonl`，格式化器复用脱敏后的 `JsonFormatter`（UTC 时间、上下文全字段、`error_code`）。
   - 关闭/轮转的段与活动段快照由 Worker 定期索引器登记到 `LogFile`（`kind='runtime_segment'`, `source='api'|'worker'`, `size_bytes`, `sha256` 对封存段计算，`started_at/ended_at`, `state='AVAILABLE'`），当前正在写的段记录 `byte_end` 高水位；部署/检查日志 `_record_logs` 写 `LogFile` 时填齐 `job_id, sandbox_id, deployment_run_id, attempt_id, task_id` 并通过查询接口统一读取（`LogFile` 软删/对象删除后文件保留策略按 `retention_class` 与 `protected` 标志管理）。
4. **导出快照与高水位（非跨源强事务快照）**：
   - `POST /diagnostics/exports` 在**短事务**内完成权限校验、配额与并发检查、冻结 filters、读取 DB 高水位：`H_diag = COALESCE(MAX(diagnostic_events.id), 0)`、`H_audit = COALESCE(MAX(audit_logs.id), 0)`、`H_job_event = COALESCE(MAX(job_events.id), 0)`，以及 `observed_cutoff = now_db() - interval '2 seconds'`（时间导出同时冻结 `to = min(requested_to, cutoff_observed_at)`，响应与 manifest 明示有效 `to` 与调用者请求边界）、每个相关 runtime 段的 `byte_end`/`sha256` 快照。随即写入 `diagnostic_exports` 行并入队 Job `diagnostic.export`（短事务 <100ms，返回 202）。Web 请求绝不扫描日志或压缩文件。
   - Worker 执行 `handle_diagnostic_export`：先检查行存在、`state` 非 CANCELLED、`expires_at > now`、**重新校验 `requested_by` 当前权限**（权限已被撤销则置 FAILED/拒绝并清理临时文件，写独立审计），然后按冻结高水位和可信关系查询：
     - `mode='task'`：以 `project_id` + `task_id` 为硬边界，只关联 `attempt_ids`（空则该 task 全部 attempt）及这些 attempt 关联的 `job_id`（从 `Job.context` 可信 `task_id/attempt_id` 或 `StageOperation.job_id`/`ValidationAttempt` 字段取，绝不单靠时间窗扩展）和 `deployment_run_id`/`sandbox_id`/`endpoint_id`（均验证属于本 task/attempt）；无 `task_id` 关联的共享基础设施事件只有在与已关联 `sandbox_id`/`node_id` 通过已验证映射匹配且请求者有相应权限时才包含，否则不混入。
     - `mode='time'`：硬边界 `project_id == 导出 project_id`（或 `scope='system'` 时 `scope='system'` 的系统事件，绝不把其他项目 `project_id` 事件混入系统时间导出，系统导出明确只针对无项目基础设施/平台范围或显式管理员选择的多项目聚合——契约冻结为：系统时间导出只含 `scope='system'` 平台事件，防止误打包其他客户项目数据；若管理员需要某项目日志用项目导出），且 `[from, effective_to)`，满足各源高水位与过滤器。
   - 导出审计 `diagnostic.export_create` 发生在入队前（其 `id` 若 `> H_audit` 自然被高水位排除；即便 `<= H_audit` 也只有导出请求审计不含导出结果，导出完成审计在导出结束后写入，自然不被递归打包）。
   - 临时目录 `storage/diagnostics/exports/tmp-<export_id>/`，使用 Python `zipfile` 以**固定安全相对路径**写入（拒绝 `..`、绝对路径、符号链接），边写边算 SHA-256；CSV 以 UTF-8 BOM 写出且所有字符串单元格若以 `= + - @`（含前导空白/tab/CR 后）开头前缀 `'` 防公式注入；JSONL 一行一事件 UTF-8 无 BOM；`manifest.json` 最后写入（其自身 SHA256 写入外部数据库 `diagnostic_exports.file_sha256` 与下载响应头，不在 manifest 内自引用死循环）。`manifest.json` 列出**除 manifest.json 自身外**每个文件的 `path, size_bytes, sha256, record_count`（另附 `manifest_sha256` 存库与响应头供核验），离线验证工具 `scripts/ci/verify_diagnostic_export.py` 校验 ZIP 内每个成员路径安全、哈希、计数、schema 与 DB 记录的外置 manifest 哈希（若提供）。
   - 明细版本：`compact`（仅 FAILED/DENIED/BLOCKED/ERROR/WARNING 事件 + 每个失败点前后各 N=30 条同 trace 或同 attempt 上下文事件 + 完整任务/结果摘要，**绝不静默删除关键错误**）；`standard`（全部已授权选中类别索引事件 + 受配额约束的日志尾部/片段）；`detailed`（更高日志字节预算）。达到 `export_max_bytes`（默认 512 MiB 压缩后，且未压缩字节预算 `max_uncompressed_bytes` 默认 2 GiB 防 zip bomb）前主动截断并在 `truncated=true` 与 `missing_ranges` 中写明截断范围与字节数，绝不静默丢数据；磁盘剩余低于安全阈值（`disk_alert_free_bytes`）时拒绝创建返回 `INSUFFICIENT_STORAGE`。
   - 取消：Job 处理循环定期重读 `diagnostic_exports.cancel_requested`（或 Job.cancel_requested）及租约有效性，命中即停止、关闭流、删除临时目录并标记 `CANCELLED`。过期由保留任务标记 `EXPIRED` 并删除对象文件；下载时若 `state != SUCCEEDED` 或 `expires_at <= now` 或文件不存在拒绝（`410 EXPORT_EXPIRED`）。

## 后果
- 零新增外部中间件（无 Kafka/ELK/Redis），完全离线、内网可跑，沿用 PostgreSQL 与本地存储。
- 跨源不宣称单一数据库事务快照，manifest 明确给出每源高水位、cutoff、覆盖率、缺失与截断列表（诚实可验证）。

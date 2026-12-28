# 状态与幂等契约 v1（`state_contract_version = 1`）

## 1. 实体与权威存储
| 实体 | 权威表 | 状态字段 | 补充状态/版本 |
|---|---|---|---|
| VerificationTask | `validation_tasks` | 聚合态由当前 `revision` 对应 Attempt 推导 | `revision`（尝试号）、`draft_revision`（草稿乐观锁） |
| Attempt | `validation_attempts` | `aggregate_state`（持久投影） | `state_revision`（每次状态相关变更 +1）、`current_stage`、`run_generation`（执行代次） |
| Stage | `stage_operations` | `state` | `revision`（行内状态版本）、`job_id`、`progress`、`error`、`recovery_hint`、`started_at/finished_at` |
| Job | `jobs` | `status`: QUEUED/CLAIMED/RUNNING/WAITING_USER/CANCEL_REQUESTED/SUCCEEDED/FAILED/TIMED_OUT/CANCELLED/NEEDS_MANUAL_RECOVERY | `lease_owner/lease_expires_at/heartbeat_at/fencing_token/attempts/context` |
| Sandbox | `sandboxes` | `state`: CREATING/RUNNING/STOPPED/ERROR/DELETING/DELETED | `repro_status`、`cleanup_status` |
| DeploymentRun | `deployment_runs` | `state`: CREATED/QUEUED/RUNNING/SUCCEEDED/CHECKS_FAILED/FAILED/CANCELLED/UNKNOWN | `check_generation`、`signed_check_generation`、`signoff_state`、`entry_config_revision` |
| CheckRun | `check_runs` | `state`: RUNNING/SUCCEEDED/FAILED/UNKNOWN | `generation`（对应 `check_generation`）、`summary` |
| Endpoint | `application_endpoints` | `probe_status` + `access_state` | `probe_detail`（分层明细）、`entry_kind`(web/non_web)、`required`、`origin_key` |
| Acceptance | `acceptance_records` + `acceptance_signoffs` | 每项 PASS/FAIL/BLOCKED/NOT_TESTED；签验代次不可变 | `AcceptanceSignoff` 按 `(deployment_run_id, generation)` 唯一，复检后旧代次标记 `invalidated_at` 留痕 |
| Report | `reports` | `verdict`: PASS_IN_SCOPE / CONDITIONAL / FAILED / INCOMPLETE | `(deployment_run_id, version)` 递增新版本，历史行与 HTML 不可改 |

## 2. 阶段合法迁移（`STAGE_TRANSITIONS`）
- `PENDING` → `RUNNING`, `SKIPPED`, `BLOCKED`, `CANCELLED`
- `RUNNING` → `SUCCEEDED`, `FAILED`, `BLOCKED`, `CANCELLED`, `NEEDS_MANUAL_RECOVERY`, `WAITING_MANUAL`, `SKIPPED`
- `WAITING_MANUAL` → `RUNNING`, `SUCCEEDED`, `FAILED`, `CANCELLED`（复检或明确动作触发）
- `FAILED` / `BLOCKED` → `RUNNING`, `PENDING`（**仅**经显式 `resume` / `retry-*` 动作，任务行锁内完成）
- `NEEDS_MANUAL_RECOVERY` → `RUNNING`（**仅**显式动作且 `acknowledge_recovery=true`；非幂等部署不得盲目重放）
- `CANCELLED` → ∅（须 `new-attempt` 创建新尝试）
- `SUCCEEDED` → `RUNNING`（**仅**允许 `checks` 经 `retry-check` 或 `endpoints` 经 `retry-endpoint` 重验；`deploy` 完成后不允许在原脏环境直接重跑安装）
- `SKIPPED` → `RUNNING`（仅当前序恢复后进入执行）

## 3. 失败分类 `failure_class` 与恢复映射
枚举：`environment`（沙箱/镜像/复现门禁）、`capacity`（空间/配额不足，可清理恢复）、`transfer`（交付传输/校验）、`dependency`（客户/Guest 缺失依赖）、`install`（脚本/Compose 非零退出）、`health`（自动检查失败）、`endpoint`（监听/HTTP 健康失败）、`gateway`（中继/网关/SSH 通道）、`auth`（认证失败/会话过期）、`permission`（权限不足）、`storage`（平台存储/IO）、`platform`（Worker 租约/内部异常）、`business`（人工业务验收未通过）。
映射原则：错误码显式优先；无显式错误码时按阶段与消息归类；返回 `recoverable`（bool）与建议动作 ID。

## 4. 端点分层与聚合（A06/F03）
每个端点 `probe_detail.layers` 至少含：`sandbox`、`guest_listen`、`guest_http`、`health`、`relay`、`gateway`（浏览器层单独 `browser` 记录实际用户打开观察或 `UNVERIFIED`）。
- `guest_http`：仅表示“收到 HTTP 响应”（2xx/3xx/4xx/5xx 均记录 `http_status`；`000`/curl 非零为 `FAIL`）。**500/404 永不标健康**。
- `health`：
  - 若配置 `health_path`，单独请求健康路径判定 2xx；
  - 否则按 `expect_status`（显式数组，非空）匹配，默认 `200–299`；
  - 未显式声明时 401/403/301/302/307/308 → `health.state = 'AUTH_OR_REDIRECT'`，`probe_status='AUTH_OR_REDIRECT'`，`entry_ready=false`（提示用户确认入口协议或配置 `expect_status`，不能把跳转当健康）；
  - HTTP 500/404 等不满足健康条件 → `probe_status='HTTP_UNHEALTHY'`，`entry_ready=false`。
- `relay`：已签发/已开启访问的端点必须实测 TCP 可达；未开启中继时为 `PENDING` 而非 `PASS`，`issue_access` 成功并建立 relay 后再判 PASS；`issue_access` 失败则该端点 `access_ready=false`。
- 尝试级 `endpoints` 阶段与聚合：
  - `entry_policy = 'none'`（用户显式声明非 Web，或绑定 `non_web=true`）且无须暴露入口：阶段 `SUCCEEDED`，`counters.endpoint_outcome='NOT_APPLICABLE'`，`can_access=false`，`primary_action` 为验收或检查，不显示“可直接访问”。
  - 应有入口但 0 个入口：阶段 `BLOCKED`（`ENDPOINT_REQUIRED`），`can_access=false`。
  - 有入口：所有 `required=true` 入口均 `probe_status='REACHABLE'` 且 `access_ready=true`（访问签发成功）→ `SUCCEEDED`；任一 required 探测失败 → `FAILED`（`ENDPOINT_NOT_READY`）；required 就绪但 `issue_access` 失败 → `FAILED`（`ACCESS_ISSUE_FAILED`）；仅 optional 入口失败 → `SUCCEEDED` 并在 `counters.degraded_optional` 标出。手工探索复检 `verify_manual_session` 同样按此聚合更新 `checks` 与 `endpoints` 阶段（复检成功后 `endpoints` 从 `PENDING/FAILED` 正确推进，不遗留过期状态）。

## 5. 聚合状态与响应（`state` 字段，`GET /workspace` 与 `GET /state` 同源）
```json
{
  "schema_version": "1.0",
  "state_contract_version": 1,
  "task_id": 1, "attempt_id": 2, "state_revision": 14,
  "phase": "endpoint|deployment|checks|acceptance|report|...",
  "aggregate_state": "RUNNING|QUEUED|WAITING_MANUAL|BLOCKED|FAILED|NEEDS_MANUAL_RECOVERY|WAITING_ACCEPTANCE|NEEDS_REVIEW|SIGNED|COMPLETED|CANCELLED|DRAFT",
  "business_outcome": "RUNNING|WAITING_ACCEPTANCE|PASS|CONDITIONAL|INCOMPLETE|FAIL|BLOCKED|DRAFT",
  "state_label": "中文人话状态",
  "primary_action": {"id": "open_application|view_diagnostics|retry-check|retry-endpoint|resume|open_terminal|acceptance|sign|report|download_report|new-attempt|orchestrate|preflight", "label": "打开应用", "reason": ""},
  "allowed_actions": ["preflight", "..."],
  "endpoint_summary": {"policy": "required|optional|none", "total": 0, "required": 0, "ready": 0, "failed": 0, "no_web": false, "can_access": false},
  "signoff": {"state": "UNSIGNED|SIGNED|NEEDS_REVIEW", "check_generation": 1, "signed_check_generation": null},
  "failure": {"failure_class": "", "error_code": "", "stage": "", "recoverable": false, "message": ""} ,
  "server_time": "ISO-8601 UTC",
  "last_transition_at": "ISO-8601 UTC|null",
  "stale": false,
  "progress": {"percent": 80, "measurable": true, "note": ""}
}
```
`workspace.available_actions` 继续返回字符串数组并等于 `state.allowed_actions`，保证旧调用兼容。

## 6. 动作与幂等（A04/A05）
统一入口：`POST /api/v1/projects/{project_id}/validation-tasks/{task_id}/actions`
Body：`{action, request_key (8–64), draft_revision?, expected_state_revision?, acknowledge_risks?, acknowledge_recovery?, ttl_seconds?, endpoint_id?}`。
- `action ∈ {orchestrate, resume, retry-check, retry-endpoint, rerun-install, new-attempt, cancel}`。
- **所有动作在 `SELECT ... FOR UPDATE` 锁 `validation_tasks` 行后串行判定**；同 `(task_id, action, request_key)` 在 `task_action_records` 命中则返回已存响应（`duplicate=true`，不新建 Job）；不同 `request_key` 并发到达但已有活动 Job 或 `expected_state_revision` 落后 → `409`（`ATTEMPT_RUNNING` / `STALE_STATE_REVISION`），不产生第二个活动执行。
- 执行代次幂等键由服务端生成：`validation.orchestrate:{attempt_id}:g{run_generation}`、`deployment.checks:{run_id}:g{next_check_generation}`、`endpoint.retry:{attempt_id}:g{run_generation}`。用户 `request_key` 只映射到动作记录，避免“两个不同 key 生成两份同阶段 Job”。
- `orchestrate`：同 `request_key` 返回同 attempt/job；`new-attempt` 总是新建 revision 与独立 attempt（复用冻结 binding 对应草稿/交付，不修改旧 attempt 与历史报告）；旧 `orchestrate/resume` 路由委托同一动作服务。
- `rerun-install`：若已产生执行中的非幂等安装步骤或结果未知，返回 `409 RERUN_INSTALL_REQUIRES_NEW_ATTEMPT` 并指引 `new-attempt` 或人工恢复核验；只有尚未进入安装（如预检/建机前或纯传输准备且 Guest 标记干净）才允许重跑。
- Job 层：`enqueue()` 使用 SAVEPOINT（`session.begin_nested()`）处理唯一约束竞争，不再 `session.rollback()` 清空调用方事务；`idempotency_key` 冲突返回既有 `(job, False)`。

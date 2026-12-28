# ADR-0001 统一状态契约、任务行锁与动作幂等

- 状态：`Accepted`（V4.1）
- 背景：V3 同时由前端 `TaskWorkspace.vue`、列表 SQL `current_task_state()` 和 Worker `StageOperation` 各自拼装状态；`resume_orchestration` 条件互斥（要求同时有 RUNNING/PENDING 且全部 SUCCEEDED/SKIPPED/WAITING_MANUAL）；不同 `request_key` 可并发触发同阶段恢复；端点未就绪也标 `endpoints=SUCCEEDED`；旧 Stage 失败状态在复检后不回写。

## 决策
1. 新增 `app/workbench/state_contract.py` 作为唯一状态聚合器；数据库持久化 `StageOperation` 状态与 `ValidationAttempt.aggregate_state / state_revision / current_stage / run_generation`，每次合法状态迁移在同一事务递增版本并写 `stage.transition` 事件与审计（按类别）。
2. 合法迁移表（见 `specs/contracts/state-contract.md`）在 `_stage_row`/`OrchestrationContext.mark`/`update_stage` 强制检查；显式重试动作在 `SELECT ... FOR UPDATE` 锁 `validation_tasks` 行后先将目标 Stage 从 `FAILED/BLOCKED` 合法迁回 `PENDING/RUNNING`。
3. 动作幂等与并发控制：
   - 新表 `task_action_records`：唯一 `(task_id, action, request_key)` 保存动作响应 JSON；相同键直接重放响应（标 `duplicate=true`），不新建 Job。
   - 所有任务动作先锁 Task 行；检查活动 Job 集合（`attempt.sandbox_job_id/deployment_job_id` 及 `StageOperation.job_id` 关联 Job 且状态在 `QUEUED/CLAIMED/RUNNING/CANCEL_REQUESTED`）以及 Job 表内 `type='validation.orchestrate'` 且 `payload.attempt_id` 属于该 attempt 的活动 Job（防止漏关联网格）。若存在活动 Job 且非同键重放 → `409 ATTEMPT_RUNNING`（details 带 `active_job_ids`）。
   - 执行 Job 的幂等键绑定服务端 `run_generation` / `check_generation`，与用户请求键解耦；Worker 重复收到同 Job 只执行一次（队列状态机保证），租约过期回收沿用 fencing token。
4. `jobs.queue.enqueue` 用 `session.begin_nested()` 包住 flush；撞唯一约束只回滚 SAVEPOINT 后读取已有行，绝不回滚调用方外层事务。
5. 入口聚合、非 Web 策略、签验代次见 `state-contract.md` 与 `evidence-contract.md`；非幂等安装结果不确定时（`UNKNOWN`、`NEEDS_MANUAL_RECOVERY`、执行中租约失效）只允许核对现场后 `new-attempt` 或显式人工恢复接口，绝不自动重装。

## 后果
- 前端可删除本地拼装业务事实的分支（保留渲染映射），切换任务/断网只影响数据新鲜度，不改变事实。
- 多 Worker 或双击不同请求键并发安全，因为锁在数据库行级而非进程内。

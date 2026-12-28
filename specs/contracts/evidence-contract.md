# 证据与签验代次契约（V4.1）

## 1. 签验代次与证据指纹
一次部署的当前可签验代次由 `DeploymentRun.check_generation` 标识。证据指纹 `evidence_fingerprint = sha256(canonical_json(...))` 覆盖：
- `deployment_run_id`、`check_generation`、`entry_config_revision`；
- `artifact_sha256`、`bundle_manifest_sha256`；
- `contract_version_id`、`contract.content_sha256`；
- `recipe_id`、`recipe.version`、recipe `spec` canonical SHA256（注意配方冻结后不可静默改，仍做校验）；
- `checklist_id`、`checklist.content_sha256`；
- `snapshot_id`、`plan_id`、`sandbox.repro_status`；
- 当前 `check_generation` 最新自动 `CheckRun.id` 与全部 `CheckItem(name,status)` 摘要哈希。

规则：
1. `POST .../checks`（或任务动作 `retry-check`）在锁 `DeploymentRun` 行内将 `check_generation += 1` 并把目标代次放入 Job payload。新 `CheckRun.generation = 新代次`。若此前 `signoff_state == 'SIGNED'` 或 `acceptance_signed_at` 非空，立即：
   - 将当前签名写入/确保存在 `acceptance_signoffs`（`generation=旧 signed_check_generation`，`binding_fingerprint=旧指纹`），并设置 `invalidated_at=now`、`invalidation_reason='check_rerun_requested'`；
   - `run.acceptance_signed_at = None`（当前代次未签）、`run.signoff_state = 'NEEDS_REVIEW'`（保留 `signed_check_generation` 指向被取代代次供审计对比；也可清空并依靠 signoffs 表，契约统一：`signed_check_generation` 保留最近一次签名代次，`signoff_state` 决定是否当前有效）；
   - 写审计 `acceptance.signoff_invalidated`（`outcome='SUCCEEDED'`，`detail.reason` 与旧/新代次）。
2. 入口配置变更（新增/修改/删除入口或 endpoint `expect_status/path/protocol` 变更）在锁内递增 `entry_config_revision`；若已签，同样标记 `NEEDS_REVIEW` 并失效当前签名（`reason='entry_config_changed'`）。单纯探测不修改配置版本。
3. `rerun_checks` 完成后：
   - 校验 Job payload `generation` 与 `run.check_generation` 一致（不一致说明复检期间又发起了新复检，本次结果仅存档 CheckRun，`run.result.checks_summary` 不覆盖更新代次，并在 `run.result.superseded_check_runs` 追加该 ID）；
   - 更新 `CheckRun.generation` 与 `run.result.checks_summary` / `last_check_run_id`；
   - 若该 run 属于某当前或历史 `ValidationAttempt.deployment_run_id`，同步对应 `StageOperation(stage='checks')`（该 run 对应 attempt）：通过 → `SUCCEEDED`（`counters.checks_summary`、`check_run_id`、`generation`），失败 → `FAILED`（`error.error_code='CHECKS_FAILED'`）。并递增 `attempt.state_revision`、更新聚合状态（若 `NEEDS_REVIEW` 且原状态 FAILED 由检查引起则同步刷新）。同时更新 `endpoints` 复检（仅轻量 probe 状态已刷新时）不自动重发安装。
4. 签验 `submit_acceptance(sign=True)` 在同一行锁事务内：
   - 若 `run.signoff_state == 'SIGNED'` 且 `signed_check_generation == run.check_generation`（或旧库迁移 `acceptance_signed_at` 且未复检）：`409 ACCEPTANCE_SIGNED`（历史不可覆盖）。
   - 若当前代次检查未通过、检查 `generation != run.check_generation`、配置/契约/交付指纹漂移：拒绝（`409 SIGNOFF_NEEDS_REVIEW` 或 `GENERATION_MISMATCH`），必须先复检。
   - 成功后：写不可变 `AcceptanceSignoff`（`generation=run.check_generation`、指纹、绑定 `CheckRun.id`、签名人、时间，唯一约束防并发双签）、设置 `run.acceptance_signed_at/by`、`signed_check_generation=run.check_generation`、`signoff_state='SIGNED'`，写 `acceptance.signed` 审计。
   - 自动生成或用户生成的报告写入新 `Report` 行（`version = max(version)+1`），`content` 记录 `check_generation`、`evidence_fingerprint`、`signoff` 快照；verdict 计算使用当前代次 `CheckRun` 与当前签名状态：
     - `NEEDS_REVIEW` / 未签 / 代次不一致 → 绝不给 `PASS_IN_SCOPE`（已满足其他条件但未签的返回 `INCOMPLETE` 或已有语义明确的状态；若已有人工验收全 PASS 但未签，保持原 V3 语义与防线：`render.py` 要求签验/验收完成条件并明确 `acceptance_signed_at` 为当前有效签验）。
     - 历史已生成 `Report` 行与 HTML 文件不修改、不删除（除有权限的显式报告删除旧功能外，正式签验报告默认受保护——保留 V3 删除接口引用保护兼容，同时签验代次表独立存留证据指纹）。

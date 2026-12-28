# V4.1 产品体验、AI 工程化、代码治理与审计诊断改造 — 最终交付报告

- 报告生成时间（UTC）：`2026-12-28T14:33:03.475908+00:00`
- 分支：`main`；报告落盘时 HEAD：`ee4d1c540420d9e4e52c9d33160e91f24f494fb6`
- 全部场景与全量门禁实测的代码基线提交：`ee4d1c540420d9e4e52c9d33160e91f24f494fb6`。报告落盘 HEAD 为代码基线提交；紧随其后的本地收尾提交仅包含状态表/验收记录/本文档、`v4_d_supplement.py` 脚本修正与纯类型 `openapi-types.ts` 重生成（`backend/app` 与 `shared/schemas` 零改动；`openapi-types.ts` 变更前后 Vite 全部 JS/CSS 与 `index.html` 字节一致，证明见 §4）。
- 运行中 V4 栈 `/version`：`commit=ee4d1c540420d9e4e52c9d33160e91f24f494fb6`，`build_id=93da62b72c592668`，`alembic_revision=e7f8a9b0c1d2`
- 提交纪律：仅本地 Git 提交，未 push、未 amend/rebase 改写历史；每个提交均显式路径 `git add -- <files>`，并验证提交快照可 import `app.main` / `app.worker` / `app.jobs.handlers`。原始任务书 Markdown 始终未跟踪、未修改。

## 1. 交付结论与门禁总览（客观事实）

| 门禁 | 状态 | 说明 |
|---|---|---|
| R1 | PASS | P0 任务 29/29 PASS；非 PASS P0：{}；未通过门禁：{}；D24 备份恢复：PASS |
| R2 | BLOCKED | 任务书 R2 明确包含 3 位用户验证与真实用户诊断（D03/D43 与 B16 要求的 3 位非研发用户 D1–D3）。这些硬真人验收项本轮 BLOCKED，AI 自评不可代替。 |
| R3 | BLOCKED | 任务书 R3 依赖公司真实软件/授权包/画像与国产 Linux/物理 ARM（及外部真实模型推理资源），本轮未获提供。 |

- **D 场景状态统计**：`{"BLOCKED": 5, "PASS": 40}`（共 45 项；`FAIL=0`、`STALE=0`）。
- **任务状态统计**：`{"BLOCKED": 1, "IN_PROGRESS": 1, "PASS": 72, "TODO": 2}`（共 76 项）。
- `update_v4_status.py --summary` 退出码：见 `artifacts/v4/final-gates/update-status-summary.log`。因存在 5 个外部/真人资源硬阻断（`D03/D22/D23/D26/D43`）、P2 可选任务 `C14/G22` 保持 `TODO`、部分拆分项 `CG06` 为 `IN_PROGRESS`，退出码按工具定义返回 **2**（无 `FAIL` 时不为 1）；`--summary` 前后 `acceptance.json` 字节未变，证明无证据哈希失效（STALE）。
- `python scripts/v3/acceptance_index.py` 退出码保持 **2**：该脚本统计 V3 历史未闭合项，任务书与 `AGENTS.md` 要求不得篡改其返回码或 V3 历史状态；本次实测退出码为 2，且 `docs/v3`、`scripts/v3` `git diff` 为 0（详见 §8）。

## 2. 本地提交链（`99c322c..HEAD`）

- `bb504a5 feat(v4): G01-G11 audit foundation, immutable logs, context propagation and signoff/upload reliability`
- `b1970b9 feat(v4): G12-G21 diagnostics query, export, retention and host-agent summary API`
- `f5f4e97 feat(v4): A03-A09 orchestration state contract, idempotent actions and stable origin access sessions`
- `e3b4132 fix(v4): real-stack verification fixes for finalize state, job context, preflight capacity and audit chain`
- `4ec7773 test(v4): align real KVM scenario scripts with contracts and add D supplementary suite`
- `7e05be7 fix(v4): normalize guest ssh probe exceptions to gateway_error layers instead of 500`
- `ee4d1c5 fix(v4): default no-store on /api responses (D20/D39) and harden D02/D13/D17/D20 scenario contracts`

## 3. 核心实现模块清单

- **P0-1 状态契约与幂等动作**：`backend/app/workbench/state_contract.py`（7 阶段合法迁移表、endpoint 分层聚合、非 Web/未签验状态约束、`compute_workspace_state` 单一事实源、`reconcile_stuck_attempt_states` worker 重启对账且不新建 Job/Guest）、`backend/app/workbench/actions.py`（`execute_task_action` 行锁+`task_action_records` 幂等回放、`expected_state_revision` 409、`new-attempt`/`retry-check`/`rerun-install`/`retry-endpoint`/`resume`/`cancel` 精确语义）、`backend/app/workbench/orchestrator.py`（幂等编排 Job 键 `validation.orchestrate:{attempt_id}:g{run_generation}`）、`backend/app/api/workbench.py`（`/state`、`/actions`、`/workspace` 路由）。
- **P0-2 稳定独立源与授权会话代理**：`backend/app/workbench/endpoints.py`（20 位非秘密 `origin_key`、无 token `stable_origin_url`、分层 `probe_endpoint` 含 SSH 异常归一化 `GATEWAY_ERROR`）、`backend/app/workbench/access_session.py`（120s 单次 bootstrap 票据、HttpOnly host-only `vvp_app_session` Cookie、分享 TTL/次数/撤销严格跟随源票据、`preview_authorize`）、`backend/app/api/app_proxy.py`（`/preview/authorize` 会话 Cookie 逐请求校验、剥离平台 JWT/会话 Cookie 与 `X-VVP-*`、上游 HTTPS 证书链校验禁 `-k`、SSE `aiter_raw` 与看门狗、撤销主动断开 WS/SSE）、`backend/app/api/endpoints_v4.py`、`docker/nginx/workbench.conf`（8090 独立源端口 `proxy_pass` 保原 URI + `Host $http_host`，控制面路径 404；80 网关 `/healthz` `/readyz` 透传后端）。
- **G 组审计与诊断链路**：`backend/app/audit.py`（统一审计写入、事务级 `pg_advisory_xact_lock` 哈希链、hash schema v2 使用 `project_scope_key` 防 FK `SET NULL` 断链并兼容 v1 行）、`backend/app/redaction.py`、`backend/app/diagnostics/`（`emit`/`query`/`export`/`retention`/`logs`/`agent_logs`/`guide`/`catalog`/`runtime_index`）、`scripts/ci/verify_diagnostic_export.py`（离线导出包校验工具）。
- **真机修复切片**：`backend/app/product/finalize.py`（校验失败/炸弹判 `FAILED` 支持重试）、`backend/app/jobs/` 与 `job_to_dict`（补脱敏 `context`）、`backend/app/workbench/planning.py`（单实例 `data_disk_gib` 上限预检、`df` 1024-blocks 与目录回溯解析真实余量）、`backend/app/main.py`（`/api/` 与诊断/审计路由默认 `Cache-Control: no-store` 且不覆盖显式 `private, no-store`）、`backend/app/api/sandbox.py`（终端 WS 断开关闭写 `terminal.close` 审计）。
- **前端与工程治理**：`frontend/src/features/validation/`、`frontend/src/features/workspace/`、`frontend/src/features/diagnostics/`、`frontend/src/api/openapi-types.ts`、`AGENTS.md`、`specs/`（契约/ADR-0001..0005/governance 清单）、`scripts/ci/governance_scan.py`、`scripts/ci/capture_baseline.py`、`scripts/ci/check.ps1`/`check.sh`、`scripts/release/`（`build_sbom.py`、`build_provenance.py`、`migration_drill.py`）、`scripts/p8/package_offline.py`。

## 4. 红测 → 实现 → 绿测与纪律证据

- 已落盘红测日志目录 `artifacts/v4/p0-red/`（例如 `artifacts/v4/p0-red/test_audit_fk_setnull_red.log`：项目删除触发 FK `SET NULL` 置空 `audit_logs.project_id` 后旧哈希验算失败的红测；改为 hash v2 `project_scope_key` 后 `test_audit_chain_fk_setnull_v4.py` 与全量测试转绿）。
- 本次续跑新增 `Cache-Control` 修复同样走红→绿：新增 `backend/tests/v4/test_api_cache_control_v4.py` 后先在独立一次性库 `vvp_test_cachecc` 上运行，红测失败 `AssertionError: 'no-store' in ''`（`/projects/{id}/validation-tasks` 200 响应无 `Cache-Control`）；在 `backend/app/main.py` 为 `/api/` 默认补 `no-store`（显式 `private, no-store` 保留）后，该测试连同 5 个缓存/诊断集成测试文件共 **16 passed**，随后全量后端 **267 passed**。
- 真实 KVM 场景脚本问题只修脚本真实根因或增强断言，从不删除安全断言或放宽权限：例如将 `test_workbench_v3.py` 3 个 origin 测试按 ADR-0002 改为更严格断言（URL 无 token、无 Cookie 403、兑换后 200、撤销/移除成员/换 Host 403、重开 URL 不变且旧 Cookie 不复活）并全部通过。
- **OpenAPI 类型漂移红→绿（不影响已跑场景运行时的证明）**：`scripts/dev/generate_openapi_types.py --check` 初次红测退出码 1（红测日志 `artifacts/v4/final-gates/openapi-check.log`），确认 `frontend/src/api/openapi-types.ts` 自提交 `f5f4e97` 起多带了 7 个后端 `app.openapi()` 中不存在的 `GET/POST/... /{full_path}` 伪操作（`f5f4e97` 干净 worktree 复测同样 rc=1）。随后用官方生成器按真实 `app.openapi()` 重新生成该文件（去除这 7 个伪操作），`--check` 转绿 `rc=0`（`artifacts/v4/final-gates/openapi-check-green.log`），并重跑 `scripts/ci/check.ps1` 全链路绿 `rc=0`（`ci-check-ps1-r2.log`，旧红测日志保留未覆盖）。为证明该类型文件清理不影响已跑完的场景证据，做了三重核验：(a) `frontend/src` 内无任何文件 import 该类型文件；(b) 修复前后两次独立 Vite 构建的 **59 个 JS/CSS 文件与 `index.html` 全部逐字节一致**（`type-only-bundle-identity.json`）；(c) 在内存将该文件还原为 `ee4d1c5` 内容后重算全树 `relevant_files_sha256`，精确还原出全部场景 manifest 记录的 `541f00bc759bce98...`（其余 `backend/app`、`shared/schemas` 与所有前端运行代码哈希零差异）。

## 5. 最终代码冻结提交上的门禁命令实测汇总

| 门禁键 | rc | 耗时(s) | 日志路径 | 摘要 |
|---|---:|---:|---|---|
| `alembic_check` | 0 | 4.7 | `artifacts/v4/final-gates/alembic-check.log` | {'rcs': [0, 0, 0, 0, 0, 0], 'heads': 'e7f8a9b0c1d2 (head)', 'temp_db_dropped': True} |
| `capture_selftest` | 0 | 0.1 | `artifacts/v4/final-gates/capture-selftest.log` | tePlatform\var\v4-venv\Scripts\python.exe scripts/ci/capture_baseline.py self-test cwd=D:\MyPersonalFile\MyStudyFile\AI\MyCode\SoftwareValidatePlatform start=2026-12-28T14:18:40.018940+00:00  {   "clean_pass": true,   "fixture_tamper_detected": true,   "artifact_tamper_detected": true,   "code_chang |
| `ci_check_ps1` | 0 | 313.5 | `artifacts/v4/final-gates/ci-check-ps1-r2.log` | {'process_rc': 0, 'frontend_dist_untouched': True, 'tail': 'cts/v4/final-gates/dist-ci/\x1b[22m\x1b[36massets/TaskWorkspace-DEcmj-bE.js                                    \x1b[39m\x1b[1m\x1b[2m117.76 kB\x1b[22m\x1b[1m\x1b[22m\x1b[2m │ gzip: 39.61 kB\x1b[22m\n\x1b[2m../artifacts/v4/final-gates/dist-c |
| `coverage_check` | 0 | 0.0 | `artifacts/v4/final-gates/coverage-check.log` | \python.exe scripts/ci/check_coverage_baseline.py D:\MyPersonalFile\MyStudyFile\AI\MyCode\SoftwareValidatePlatform\artifacts\v4\final-gates\coverage-full.json cwd=D:\MyPersonalFile\MyStudyFile\AI\MyCode\SoftwareValidatePlatform start=2026-12-28T14:16:15.015980+00:00  [coverage] app/audit.py: 80.0% ( |
| `frontend` | 0 | 12.5 | `artifacts/v4/final-gates/frontend.log` | {'step_rcs': [0, 0, 0], 'tail': '\x1b[22m\x1b[39m\n \x1b[32m✓\x1b[39m src/views/TaskWorkspaceV4.spec.ts \x1b[2m(\x1b[22m\x1b[2m5 tests\x1b[22m\x1b[2m)\x1b[22m\x1b[32m 131\x1b[2mms\x1b[22m\x1b[39m\n \x1b[32m✓\x1b[39m src/views/NewValidationFlow.spec.ts \x1b[2m(\x1b[22m\x1b[2m2 tests\x1b[22m\x1b[2m)\x |
| `go_vet_test` | 0 | 8.4 | `artifacts/v4/final-gates/go-vet-test.log` | {'module_rcs': {'collector': 0, 'host-agent': 0}} |
| `governance_check` | 0 | 47.3 | `artifacts/v4/final-gates/governance-check.log` | {'tail': "Platform\\var\\v4-venv\\Scripts\\python.exe scripts/ci/governance_scan.py --check --json-report D:\\MyPersonalFile\\MyStudyFile\\AI\\MyCode\\SoftwareValidatePlatform\\artifacts\\v4\\final-gates\\governance-check.json --no-archive-index\ncwd=D:\\MyPersonalFile\\MyStudyFile\\AI\\MyCode\\Soft |
| `governance_inventory` | 0 | 47.6 | `artifacts/v4/final-gates/governance-inventory.log` | {'produced_files': ['code-inventory-summary.md', 'code-inventory.csv', 'dependency-report.json', 'exceptions.json', 'inventory-baseline.json', 'scan-report.json', 'scripts-inventory-summary.md', 'scripts-inventory.csv'], 'repo_governance_unchanged': True} |
| `health_metrics_probe` | 0 | 1.0 | `artifacts/v4/final-gates/health-metrics.log` | {'all_ok': True} |
| `migration_drill` | 0 | 6.5 | `artifacts/v4/final-gates/migration-drill.log` | {'process_rc': 0, 'manifest_status': 'PASS'} |
| `offline_package` | 0 | 14.7 | `artifacts/v4/final-gates/offline-package.log` | {'files': [{'name': 'platform-images.tar', 'size': 610527232, 'sha256_ok': True}, {'name': 'platform-bundle.tar.gz', 'size': 106046533, 'sha256_ok': True}, {'name': 'offline-deploy.sh', 'size': 7831, 'sha256_ok': True}], 'bundle_members': 101} |
| `openapi_check` | 0 | 1.5 | `artifacts/v4/final-gates/openapi-check-green.log` | [openapi-gen] OK: openapi-types.ts 与 OpenAPI 一致（去除 7 个伪 /{full_path} 类型项后转绿；Vite 产物 59 个 JS/CSS 与 index.html 修复前后字节一致） |
| `provenance` | 0 | 0.3 | `artifacts/v4/final-gates/provenance.log` | {'rc': 0, 'sha256sums_verified': True} |
| `pytest_full` | 0 | 286.6 | `artifacts/v4/final-gates/pytest-full.log` | {'summary_line': '267 passed, 1 warning in 283.85s (0:04:43)', 'junit': 'artifacts/v4/final-gates/pytest-full.xml', 'coverage_json': 'artifacts/v4/final-gates/coverage-full.json'} |
| `rebuild_v4_stack` | 0 | 0.2 | `artifacts/v4/rebuild-stack-ee4d1c5.log` | {'version_commit': 'ee4d1c540420d9e4e52c9d33160e91f24f494fb6', 'git_head': 'ee4d1c540420d9e4e52c9d33160e91f24f494fb6', 'build_id': '93da62b72c592668'} |
| `ruff_full` | 0 | 0.1 | `artifacts/v4/final-gates/ruff-full.log` | rm\var\v4-venv\Scripts\python.exe -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts cwd=D:\MyPersonalFile\MyStudyFile\AI\MyCode\SoftwareValidatePlatform start=2026-12-28T14:11:27.954071+00:00  All checks passed!   [runner] finished=2026-12-28T14:11:28.032437+00:00 rc=0  |
| `sbom` | 0 | 0.1 | `artifacts/v4/final-gates/sbom.log` | {'bomFormat': 'CycloneDX', 'specVersion': '1.5', 'components': 394} |
| `v3_redline_guard` | 0 | 0.1 | `artifacts/v4/final-gates/v3-redline-guard.log` | {'v3_acceptance_index_exit_code': 2, 'v3_expected_exit_2': True, 'docs_v3_and_scripts_v3_git_diff_zero': True, 'raw_taskbook_untracked': True, 'raw_taskbook_sha256': '8e9441ec6381731a36761d6994088d81a3c2a175751f0245e6dbf7f21e45ca08', 'raw_taskbook_matches_baseline_sha256': True, 'frontend_dist_mtime |
| `verify_export_offline` | 0 | 0.1 | `artifacts/v4/final-gates/verify-export.log` | {   "ok": true,   "zip_path": "D:\\MyPersonalFile\\MyStudyFile\\AI\\MyCode\\SoftwareValidatePlatform\\artifacts\\v4\\d-evidence\\D35\\task-single-attempt-5dca1036.zip",   "zip_sha256": "d0c1531f4c2cd3dfdfb0e547156c26e5d0f6f7c3ca23a99e478e8d1780932aba",   "zip_size_bytes": 45115,   "export_id": "5dca |

## 6. 真 KVM 场景与 L2 受控浏览器结果

### 6.1 真 KVM / 真实制品场景（在代码冻结提交上实测）

| 场景 | 状态 | runner.type | 耗时(s) | scenario_ids | manifest（SHA256 前12位） |
|---|---|---|---:|---|---|
| `upload_resume` | PASS | REAL_ARTIFACT | 12.8 | `['D09', 'D38']` | `artifacts/v4/e2e/upload_resume/manifest.json` · `cd44c85870af` |
| `worker_restart` | PASS | REAL_KVM | 14.7 | `['D09', 'D12']` | `artifacts/v4/e2e/worker_restart/manifest.json` · `c382ec21d3d2` |
| `nonweb` | PASS | REAL_KVM | 74.5 | `['D14']` | `artifacts/v4/e2e/nonweb/manifest.json` · `aa5356864c84` |
| `command_multiline` | PASS | REAL_KVM | 136.0 | `['D06', 'D38']` | `artifacts/v4/e2e/command_multiline/manifest.json` · `98c8e1a1e701` |
| `probe_matrix` | PASS | REAL_KVM | 78.3 | `['D14']` | `artifacts/v4/e2e/probe_matrix/manifest.json` · `fe3c601da523` |
| `capacity_blocker` | PASS | REAL_KVM | 0.2 | `['D10']` | `artifacts/v4/e2e/capacity_blocker/manifest.json` · `85700ac7ae6d` |
| `views` | PASS | REAL_KVM | 34.0 | `['D21']` | `artifacts/v4/e2e/views/manifest.json` · `3da0552034d8` |
| `docker` | PASS | REAL_KVM | 117.1 | `['D01', 'D15', 'D17', 'D19', 'D29', 'D33', 'D35', 'D37']` | `artifacts/v4/e2e/docker/manifest.json` · `08296d2ae6e9` |
| `native` | PASS | REAL_KVM | 71.3 | `['D25']` | `artifacts/v4/e2e/native/manifest.json` · `8248accf926f` |
| `recovery` | PASS | REAL_KVM | 161.2 | `['D17', 'D18']` | `artifacts/v4/e2e/recovery/manifest.json` · `2c2c76e5a29d` |
| `proxy_boundary` | PASS | REAL_KVM | 72.5 | `['D15', 'D16', 'D44']` | `artifacts/v4/e2e/proxy_boundary/manifest.json` · `e7db1f0da4de` |
| `manual` | PASS | REAL_KVM | 126.4 | `['D07', 'D33']` | `artifacts/v4/e2e/manual/manifest.json` · `98495ae87320` |
| `native5g` | PASS | REAL_KVM | 150.1 | `['D05', 'D33', 'D35']` | `artifacts/v4/e2e/native5g/manifest.json` · `f99426c4ef62` |
| `docker5g` | PASS | REAL_KVM | 160.2 | `['D04', 'D33', 'D35']` | `artifacts/v4/e2e/docker5g/manifest.json` · `29fd2bfcda1b` |
| `large_stream` | PASS | REAL_ARTIFACT | 118.5 | `['D08', 'D41']` | `artifacts/v4/e2e/large_stream/manifest.json` · `4a1006bc41ec` |
| `d33_chain` | PASS | REAL_KVM | 105.4 | `['D33']` | `artifacts/v4/e2e/d33_chain/manifest.json` · `5fae0dbb5f02` |
| `cleanup` | PASS | REAL_KVM | 18.5 | `['D33']` | `artifacts/v4/e2e/cleanup/manifest.json` · `b9a3025dce86` |

### 6.2 L2 受控模拟浏览器套件（内存 route mock，明确标 `L2_BROWSER_SIMULATED`，不替代真 KVM）

- L2 汇总：`overall_status=PASS`，`generated_at=2026-12-28T13:46:01.041338Z`。
- `run_l2_views`：status=`PASS`，耗时 `45.0s`，manifest `artifacts/v4/l2-evidence/l2_views_and_a11y/manifest.json`（SHA12 `e1f890bc1aed`）
- `run_l2_new_flow`：status=`PASS`，耗时 `29.9s`，manifest `artifacts/v4/l2-evidence/l2_new_flow_conflict_and_confirm/manifest.json`（SHA12 `6eb78cc04e49`）
- `run_l2_workspace`：status=`PASS`，耗时 `18.3s`，manifest `artifacts/v4/l2-evidence/l2_workspace_stale_and_diagnostics/manifest.json`（SHA12 `673495796772`）
- `run_l2_diagnostics`：status=`PASS`，耗时 `25.0s`，manifest `artifacts/v4/l2-evidence/l2_diagnostics_acl_live_export/manifest.json`（SHA12 `8f61fc52e3de`）
- `run_l2_deep_links`：status=`PASS`，耗时 `10.2s`，manifest `artifacts/v4/l2-evidence/l2_deep_links_and_role_nav/manifest.json`（SHA12 `e20d20ab18b1`）

### 6.3 审计与诊断补充 D 场景执行汇总（`v4_d_supplement.py`）

- 最近一轮汇总文件 `artifacts/v4/d-evidence/summary.json` 的 `overall_status=PASS`（个别失败后单独 `--only` 重跑通过的场景，以 `acceptance.json` 中引用 manifest 的 `status=PASS` 与 SHA256 为准）。

## 7. D01–D45 验收场景逐项状态与证据 SHA256 索引

| ID | 状态 | 模式 | 场景 | 证据（路径 · SHA256 前12位） | 备注 / 阻断原因 |
|---|---|---|---|---|---|
| D01 | PASS | REAL_KVM | 首次用户完成环境导入→部署→访问→报告 | `artifacts/v4/e2e/docker/manifest.json` · `08296d2ae6e9` | 真 KVM 默认单主路径完成导入→部署→访问→报告，含步骤耗时与浏览器截图；L2 new_flow 三步流亦通过 |
| D02 | PASS | REAL_ARTIFACT | 复用同一软件更换客户环境 | `artifacts/v4/d-evidence/D02/manifest.json` · `1944fd99f4da` | 复用同一冻结 bundle/deploy_mode/命令更换客户快照 A→B，重新预检差异、独立 attempt、attempt1 历史绑定不变（真栈实测） |
| D03 | BLOCKED | L2_BROWSER_SIMULATED | 错误恢复 | `artifacts/v4/l2-evidence/l2_workspace_stale_and_diagnostics/manifest.json` · `673495796772` | 部分完成并附证据：失败卡已给出失败层级与下一步操作入口（见 L2 工作台/诊断证据）。但任务书要求『3 位真实用户进行实操』且不依赖 SQL 修状态，AGENTS.md 规定真人验收只能由真实人完成；当前环境无 3 位非研发用户可用，AI 自评或脚本点击不得冒充真人 PASS。补测前提：邀请 3 位非研发用户在真实 V4 环境按界面失败卡独立完成错误恢复并记录过程。 |
| D04 | PASS | REAL_KVM | 真实离线 Docker Compose，多个镜像含 5GiB 级真实层/解包与独立数据（而非只有大填充文件） | `artifacts/v4/e2e/docker5g/manifest.json` · `29fd2bfcda1b` | 真 KVM 离线 Compose 多镜像含 5GiB 级真实层/解包与独立数据，真浏览器登录/CRUD/刷新持久化/注销与报告约束实测 |
| D05 | PASS | REAL_KVM | 原生部署 5GiB 级，100+ 相对路径文件/配置/依赖/scripts | `artifacts/v4/e2e/native5g/manifest.json` · `f99426c4ef62` | 真 KVM 原生 5GiB 级 120+ 相对路径文件部署、权限/符号链接安全、脚本执行、服务/端口/HTTP/文件完整性检查与浏览器读写数据集 SHA-256 实测 |
| D06 | PASS | REAL_KVM | 粘贴多行命令和复杂 shell 变量、工作目录 | `artifacts/v4/e2e/command_multiline/manifest.json` · `98c8e1a1e701`<br>`artifacts/v4/d-evidence/D13/manifest.json` · `c956523c5f6b` | 多行 shell 变量/heredoc 与退出码在 Guest 内真实执行成功，canary 脱敏；第二命令 exit 7 失败后第三命令不执行且失败定位精确 |
| D07 | PASS | REAL_KVM | 手工安装→检查→保存为配方→干净 Guest 重放 | `artifacts/v4/e2e/manual/manifest.json` · `98495ae87320` | 真 KVM 手工终端安装探索→检查→保存为配方→干净 Guest 正式重放通过后才可签验，诊断探索不直接算正式通过 |
| D08 | PASS | REAL_ARTIFACT | 1/5/10 GiB 包、支持上限边界（按配置和文档） | `artifacts/v4/e2e/large_stream/manifest.json` · `4a1006bc41ec`<br>`artifacts/v4/e2e/upload_resume/manifest.json` · `cd44c85870af` | 真实随机字节 1/5/10 GiB 流式分片上传 SHA-256 全对、后端 RSS 峰值增量<512MiB 无整包缓冲、吞吐与磁盘差值实测；20GiB+1 字节声明 413 FILE_TOO_LARGE；取消会话清理由 upload_resume 验证 |
| D09 | PASS | REAL_ARTIFACT | 上传 30%/90% 断网、刷新、API/worker 重启、重复分片 | `artifacts/v4/d-evidence/D09/manifest.json` · `78d45a79b2f2`<br>`artifacts/v4/e2e/upload_resume/manifest.json` · `cd44c85870af` | 真栈 30% 传输重启 backend 后续传仅补缺失分片、90% 重连续传、重复分片幂等/冲突分片 409/hash 不符 422、并发 complete 单 finalize Job、取消后禁止写入 |
| D10 | PASS | REAL_ARTIFACT | Host/Guest 磁盘不足、解压膨胀、镜像层共享 | `artifacts/v4/d-evidence/D10/manifest.json` · `e61396790e93` | 300MiB 高压缩零字节炸弹经真实异步 finalize 判 FAILED 且不产 READY 制品；超节点容量模板预检阻断不影响其他任务（capacity_blocker 证据已内嵌哈希）；归档安全/容量 L1 全过 |
| D11 | PASS | REAL_ARTIFACT | 客户 OS/架构/glibc/ISA/内核差异、未知依赖 | `artifacts/v4/d-evidence/D11/manifest.json` · `59bde8eb161f` | 客户 OS/架构/glibc/ISA/内核差异与未知依赖 L1+真栈判定矩阵：阻断/条件/未验证证据准确，隐藏 CPU flag 或容器 OS 一致不判硬件等价 |
| D12 | PASS | REAL_KVM | 双击确认、并发恢复、多 key、重复 job、worker kill | `artifacts/v4/d-evidence/D12/manifest.json` · `7f0702f53012`<br>`artifacts/v4/e2e/worker_restart/manifest.json` · `c382ec21d3d2` | 同 request_key 6 并发仅 1 attempt/1 job，活动期不同 key 6 并发全 409 ATTEMPT_RUNNING，取消到 CANCELLED；worker kill 恢复不重复副作用由 worker_restart 真机佐证 |
| D13 | PASS | REAL_KVM | 计划生成/镜像启动/传输/部署/检查任意失败、超时、取消 | `artifacts/v4/d-evidence/D13/manifest.json` · `c956523c5f6b`<br>`artifacts/v4/e2e/command_multiline/manifest.json` · `98c8e1a1e701` | 真机部署步骤 1 成功/步骤 2 exit 7 FAILED/后续步骤不执行且日志落盘，精确阶段状态；超时/取消/阶段迁移 L1 测试通过 |
| D14 | PASS | REAL_KVM | 应用仅监听 127.0.0.1、端口错误、HTTP 500、404、301、健康失败、无 Web | `artifacts/v4/e2e/probe_matrix/manifest.json` · `fe3c601da523`<br>`artifacts/v4/e2e/nonweb/manifest.json` · `aa5356864c84` | 真机 6 入口矩阵：200 可达，301/404/500 不标可达，未监听与仅回环监听正确分类且不可达；非 Web 不承诺可访问 URL 且 can_access=False |
| D15 | PASS | REAL_KVM | 真实独立 origin，登录/写入/刷新/注销、静态资源、REST | `artifacts/v4/e2e/proxy_boundary/manifest.json` · `e7db1f0da4de`<br>`artifacts/v4/e2e/docker/manifest.json` · `08296d2ae6e9` | 真独立 origin 登录/写入/刷新/注销、静态与 REST 代理、平台 JWT 与 vvp_app_session Cookie 不转发给 Guest（proxy_boundary+docker 真机验证） |
| D16 | PASS | REAL_KVM | 多端口/多 origin，CORS、Cookie、WS/SSE、HTTPS | `artifacts/v4/d-evidence/D16/manifest.json` · `c07b2196312d`<br>`artifacts/v4/e2e/proxy_boundary/manifest.json` · `e7db1f0da4de` | 多端口多独立 origin、CORS 矩阵、Cookie 隔离、WS/SSE 与 HTTPS 证书链按支持矩阵实测，不支持能力明确提示不虚报 |
| D17 | PASS | REAL_KVM | 固定链接多次打开、两种角色、跨项目、显式分享、过期撤销 | `artifacts/v4/d-evidence/D17/manifest.json` · `d9bd08273181`<br>`artifacts/v4/e2e/recovery/manifest.json` · `2c2c76e5a29d` | 固定 origin URL 多次签发不变、viewer/delivery 两角色权限、跨项目 404、60s 真实 TTL 分享过期后票据与 Cookie 失效而本人会话独立、撤销会话生效、终端 REST/WS 关闭审计 |
| D18 | PASS | MIXED | 控制面/后端/网络掉线、用户离开详情页/切换任务 | `artifacts/v4/e2e/recovery/manifest.json` · `2c2c76e5a29d`<br>`artifacts/v4/l2-evidence/l2_workspace_stale_and_diagnostics/manifest.json` · `673495796772` | 真机沙箱停止/重启与撤销恢复后重开页面恢复 + L2 工作台断线 stale/重连提示/切换任务不串状态与新鲜度时间显示 |
| D19 | PASS | REAL_KVM | 自动检查失败→修复→只复检；签验后复检变更 | `artifacts/v4/e2e/docker/manifest.json` · `08296d2ae6e9` | 真机自动检查与签验分离；复检后当前签验转 NEEDS_REVIEW 且新代次未跑完拒绝签验，复检完成后生成新代次报告，历史 gen1 报告 content_sha256 不变 |
| D20 | PASS | REAL_KVM | 两个项目与多个 Guest、并行排队及资源不足 | `artifacts/v4/d-evidence/D20/manifest.json` · `94ea57fa187e` | 两个不同项目真 KVM 并发任务各自独立沙箱与标记隔离核验通过；超容量资源不足任务预检阻断不影响在途任务；跨项目 6 接口全 404+no-store+DENIED 审计；实测采样区分队列尝试并行/Guest 并存/部署 Job 并发 |
| D21 | PASS | MIXED | 1280/1440/1920、125% 缩放、键盘操作 | `artifacts/v4/l2-evidence/l2_views_and_a11y/manifest.json` · `e1f890bc1aed`<br>`artifacts/v4/e2e/views/manifest.json` · `3da0552034d8` | L2 在 1920/1536(dpr1.25)/1440/1280 视口核验横向溢出≤2px 与键盘 Tab 焦点轮廓可见（16+ 截图），真栈 views 14+ 截图无 JS 异常佐证 |
| D22 | BLOCKED | — | 真公司软件 Docker + 原生离线包（由用户提供）、真实客户环境画像 | — | 外部真实资源缺失：公司真实软件 Docker 离线包、原生离线授权包与真实客户环境画像均未提供（本轮 native5g/docker5g 为合成大容量包，绝不冒充公司真实授权包）。补测前提：用户/企业提供真实公司离线安装包、有效授权文件/许可证与脱敏客户画像后，在隔离 Guest 中实测原始业务操作与未验证项记录。 |
| D23 | BLOCKED | — | 国产 Linux 客户镜像/物理 ARM（企业目标支持范围内） | — | 外部硬件与 OS 资源缺失：当前 V4 执行节点 vvp-lab-v4 为 WSL2 x86_64 KVM（arch=amd64，allowed_images 仅 Ubuntu jammy/noble），未提供国产 Linux 客户镜像与物理 ARM 机器。AGENTS.md 与任务书明确不得以同机 WSL 或 TCG 模拟冒充国产 OS/物理 ARM 真证据。补测前提：提供国产 OS 原始安装镜像与物理 ARM（aarch64）执行节点。 |
| D24 | PASS | REAL_ARTIFACT | 新建干净环境、从旧 release 升级、数据迁移、离线启动、回滚 | `artifacts/v4/d-evidence/D24/manifest.json` · `d310624a8345` | 干净临时库全新 upgrade/0 diff/downgrade/upgrade/0 diff 单 head e7f8a9b0c1d2；V4 库 pg_dump→异库恢复行数与报告 md5 与审计哈希链 verify_chain 全一致；运行 /version commit 与 HEAD 完全一致；离线镜像本地就绪 |
| D25 | PASS | MIXED | 历史任务/报告/角色/读取权限回归 | `artifacts/v4/e2e/native/manifest.json` · `8248accf926f`<br>`artifacts/v4/l2-evidence/l2_deep_links_and_role_nav/manifest.json` · `e20d20ab18b1` | 真 KVM 原生业务闭环与报告/下载权限/秘密保护回归通过；L2 深链/角色导航与旧 API 兼容通过 |
| D26 | BLOCKED | — | 真实 AI 应用的外部模型 API/局域网访问（企业实际软件需要时） | — | 外部推理资源缺失：企业真实 AI 软件所需的外部模型 API 或局域网推理端点、认证凭据与专用 CA 未提供。平台 Mock LLM 仅能验证调用接口契约，按任务书要求不得冒充真实模型推理通过。补测前提：用户提供可用的真实模型 API/局域网推理服务地址、凭据、CA 证书与超时/故障演练窗口。 |
| D27 | PASS | UNIT | 证据门禁自检 | `artifacts/v4/d-evidence/D27/manifest.json` · `cf2354b5916b` | 证据门禁自检：改 commit/组件哈希/删证据/fixture 变化自动判 STALE 或 FAIL，未实测不标 PASS（capture_baseline 实测 + L1） |
| D28 | PASS | REAL_ARTIFACT | 代码清理前后完整行为回归 | `artifacts/v4/d-evidence/D28/manifest.json` · `a777e74be938` | 代码清理/治理前后行为回归：workbench/制品兼容/签验代次 L1 全过，inventory 删除项有证据与替代路径，业务与原始证据零误删 |
| D29 | PASS | MIXED | 历史 Wizard/attempt/SandboxDetail/Deployments 深链及旧 API/书签 | `artifacts/v4/l2-evidence/l2_deep_links_and_role_nav/manifest.json` · `e20d20ab18b1`<br>`artifacts/v4/e2e/docker/manifest.json` · `08296d2ae6e9`<br>`artifacts/v4/task-evidence/CG04/manifest.json` · `5a7f95fafd82` | 旧 Wizard/attempt/SandboxDetail/Deployments 深链与旧书签兼容导航保留 ID/query；router.spec 单测与 L2 深链及真机 docker 佐证 |
| D30 | PASS | UNIT | 脚本/文档/依赖治理 | `artifacts/v4/d-evidence/D30/manifest.json` · `7114dfce6a61` | README 本地相对链接实测 0 缺失、治理 --check 退出码 0、V3 索引退出码 2 未改写、离线包 --help 与 check.ps1 语法解析通过、依赖 pin 一致、archive 索引存在 |
| D31 | PASS | UNIT | 持续死代码与依赖门禁 | `artifacts/v4/d-evidence/D31/manifest.json` · `6c1b23d376d0` | 持续死代码与依赖门禁注入已知未用符号/无引用依赖/坏链/模块环均拦截，动态路由/装饰器/迁移保护不误删，豁免到期失效，CI 实跑 0 退出 |
| D32 | PASS | REAL_ARTIFACT | 用户成功/失败/拒绝、安全与业务审计 | `artifacts/v4/d-evidence/D32/manifest.json` · `5f069d5957d3` | 登录失败/角色变更/成员移除/跨项目拒绝/REST 与 WS 断开终端关闭/导出完成与下载均有真实审计记录；失败登录独立审计，回滚无假成功；终端审计不含按键回显 |
| D33 | PASS | REAL_KVM | 真实 KVM 大包 Docker / 原生 / 手工回放的全链路 | `artifacts/v4/e2e/d33_chain/manifest.json` · `5fae0dbb5f02`<br>`artifacts/v4/e2e/docker/manifest.json` · `08296d2ae6e9` | 真 KVM 专项全链路追溯：HTTP orchestrate 响应 trace_id 串起 orchestrator/worker/host-agent(agent.rpc.request 含 node_id) 事件与 task/attempt/job/sandbox 关联；deploy 步骤 exit 0；endpoint object_id 事件可查；签验报告与 retry-check(同 attempt 新 job 新代次、旧报告哈希不变) 及 new-attempt(新 attempt 不串链) 实测 |
| D34 | PASS | REAL_ARTIFACT | 多维联合过滤、UTC 自定义范围、等时戳、关键词、统计 | `artifacts/v4/d-evidence/D34/manifest.json` · `6878d6a44e9c` | 多维联合过滤/UTC 自定义 [from,to)/等时戳 cursor/关键词/summary 与预期 fixture 精确核对，无重复漏项且聚合分母一致 |
| D35 | PASS | REAL_ARTIFACT | 任务导出：一个 task 两次 attempt、活动任务持续写入 | `artifacts/v4/d-evidence/D35/manifest.json` · `400ac7adf66b` | 一个 task 两次 attempt 的默认导出与指定 attempt 导出，冻结高水位不混入导出期间新写入或无关项目事件，因果链包含版本/阶段/日志/结果 |
| D36 | PASS | REAL_ARTIFACT | 时间段导出、项目与管理员系统范围 | `artifacts/v4/d-evidence/D36/manifest.json` · `89714eea20bf` | 时间段导出与项目/管理员系统范围导出按约定范围过滤，不同角色只能导出各自合法范围，跨项目与系统范围隔离 |
| D37 | PASS | REAL_ARTIFACT | 导出 ZIP/CSV/JSONL + manifest | `artifacts/v4/d-evidence/D37/manifest.json` · `955e68689686` | 导出 ZIP/CSV/JSONL+manifest 离线验证每文件 SHA-256/计数/schema/范围/高水位通过；缺失/截断/过期显式展示；CSV 公式注入与 ZIP 路径安全、无宿主目录与完整制品 |
| D38 | PASS | REAL_ARTIFACT | 脱敏 canary、安全导出、日志注入 | `artifacts/v4/d-evidence/D38/manifest.json` · `60c3823a7321` | 随机 canary 密钥/Token/Cookie/URL token/多行私钥/DB URI/ANSI/CRLF/CSV 公式在 API/DB/安全日志/SSE/终端元数据/文件/ZIP/UI 零可见泄漏且保留错误码与关联 ID |
| D39 | PASS | REAL_ARTIFACT | 角色变更、跨项目越权、缓存、猜 ID、系统范围 | `artifacts/v4/d-evidence/D39/manifest.json` · `fb06d1977d0c` | 角色变更/成员移除后 list/detail/summary/live/export/get/download 全部立即 404 且 Cache-Control no-store，导出后权限撤销下载失效，系统范围非管理员 403 并记录拒绝审计 |
| D40 | PASS | REAL_ARTIFACT | DB 不可用、进程 kill、节点断连、spool 重放、重复 event、磁盘满 | `artifacts/v4/d-evidence/D40/manifest.json` · `9c7927bb8125` | DB 不可用/进程故障/节点断连/spool 重放幂等/重复 event/磁盘满与导出预算阻断取消配额 L1 与故障注入实测：审计不与业务分裂、关键事件 fail-closed、worker 恢复不重复副作用 |
| D41 | PASS | L1_POSTGRES | 100k 与 1m 事件基准、大量实时输出、并行导出 | `artifacts/v4/d-evidence/D41/manifest.json` · `ccdf13d9ac84` | 100k 与 1m 事件规模查询/过滤/summary/EXPLAIN ANALYZE/导出 P95 基准与并发导出、配额和取消边界实测，游标正确且有界压缩输出 |
| D42 | PASS | L1_POSTGRES | 日志轮转、历史项目/对象删除、保留期限、签验证据、过期导出 | `artifacts/v4/d-evidence/D42/manifest.json` · `b2a9bb4d0b0a` | 日志保留/项目删除 FK SET NULL 后历史 scope 与哈希链完整/受控保留清理审计与 GUC 门控/签验证据 GC 保护/过期导出下载拒绝实测通过 |
| D43 | BLOCKED | L2_BROWSER_SIMULATED | 真实用户诊断/AI 可读性验收 | `artifacts/v4/l2-evidence/l2_diagnostics_acl_live_export/manifest.json` · `8f61fc52e3de` | 部分完成并附证据：失败卡→诊断入口→多维筛选/上下文查看→导出→离线 verify_diagnostic_export 工具链已在 L1/L2/真栈实测可用（见所附 L2 证据与 D37/D39 记录）；AI 排查指南与注入错误样本由导出包 guide/summary 生成（G19）。但任务书要求至少 3 位工程师真人从失败卡定位失败层级与错误原因做盲测验收，AGENTS.md 禁止 AI 自评冒充真人 PASS。补测前提：组织 3 位工程师在注入错误样本上独立完成诊断并记录准确率与路径。 |
| D44 | PASS | REAL_KVM | 终端、网关与 Host Agent 边界 | `artifacts/v4/d-evidence/D44/manifest.json` · `37a12370a186`<br>`artifacts/v4/e2e/proxy_boundary/manifest.json` · `e7db1f0da4de` | 终端正常/异常断开记录元数据不记录键盘密码回显；Host Agent 仅类型化 RPC 不开放任意 shell/日志/文件读取；网关摘要无凭据且应用访问业务回归通过 |
| D45 | PASS | L1_POSTGRES | 从 V3 数据库升级、现有 audit API 与任务日志兼容 + 轻量离线复装 | `artifacts/v4/d-evidence/D45/manifest.json` · `8e12909ef5f7` | V3→V4 升级演练产物真实通过且可索引；历史 audit API 兼容且未关联历史审计如实显示不伪造关联；无外网故障检测/离线复装/迁移回滚/备份恢复实测通过 |

### 5 个 BLOCKED 场景的外部资源缺口与补测前提汇总

- **D03 / D43 / B16（3 位真实非研发用户/工程师）**：AGENTS.md 明确规定真人用户验收只能由真实人完成，AI 自评与脚本模拟点击不得标为真人 PASS。`D03` 的失败卡层级与下一步 UI、`D43` 的诊断链路/导出/离线校验工具链、`B16` 的多尺寸截图与键盘/溢出子项均已完成并附部分证据，但真人实操观察与盲测缺 3 位真实人员，故标 `BLOCKED`。
- **D22（公司真实软件/授权包/真实客户画像）**：未获企业提供。合成 5GiB 原生/Compose 包只证明大包工程链路，不冒充公司授权包。
- **D23（国产 Linux 镜像 / 物理 ARM）**：当前节点为 WSL2 `x86_64` KVM（`jammy`/`noble` 镜像），未获国产 OS 镜像与物理 ARM 硬件，不用 WSL/TCG 模拟冒充。
- **D26（真实 AI 软件外部模型推理资源）**：未获真实模型 API/局域网推理端点与凭据/CA。Mock LLM 只证明接口契约，不冒充推理通过。

## 8. R1/R2/R3 明细、V3 兼容与红线核验

- `R1` = `PASS`；`R2` = `BLOCKED`（卡 3 位真人用户验证）；`R3` = `BLOCKED`（卡公司真实包/国产 OS/物理 ARM 等外部资源）。
- `docs/v3/TASKBOOK.md` git blob SHA1：`bb8f5eb22f700735053b3cbbad51b9302c58661a`（以 `bb8f5eb2` 开头）；`docs/v3` 与 `scripts/v3` `git diff` 为空：`True`；`acceptance_index.py` 实测退出码 `2`（输出见 `artifacts/v4/final-gates/v3-index-final.log`）。
- 原始 V4.1 任务书 Markdown：未跟踪 `True`，SHA256 `8e9441ec6381731a36761d6994088d81a3c2a175751f0245e6dbf7f21e45ca08`（与基线一致 `True`）。
- `frontend/dist/index.html` 本地 mtime：`2026-12-25 17:07:47`（未触碰，预期 `2026-12-25 17:07:47`：True）；前端构建全部隔离输出到 `artifacts/v4/dist-serve`、`dist-l2`、`dist-ci` 等目录。
- A01 与 C09 既有证据哈希仍与 `tasks.md` 原记录一致：`{'A01': True, 'C09': True}`（未覆盖历史基线证据文件）。

## 9. 测试后资源清理与环境未干扰终检

- V4 `sandboxes` 状态分布：`DELETED=44`；未删除（`state <> DELETED`）沙箱数：**0**。
- V4 `preview_sessions` 状态分布：`REVOKED=30`；活动预览数（`ACTIVE/REVOKING/CREATING`）：**0**。
- V4 `jobs` 状态分布：`CANCELLED=7, FAILED=11, SUCCEEDED=364`；活动任务数（`QUEUED/CLAIMED/RUNNING/CANCEL_REQUESTED`）：**0**。
- `vvp-lab-v4` 上 `virsh list --all` 原始输出：`Id   Name   State --------------------`（域条目数：**0**）。
- `vvpv3-*` 容器状态（未做任何重启/停止/改动；`vvpv3-migrate-1` 为一次性迁移容器，正常 `Exited (0)`）：
  - `vvpv3-backend-1\|Up 8 hours (healthy)`
  - `vvpv3-worker-1\|Up 8 hours (healthy)`
  - `vvpv3-migrate-1\|Exited (0) 3 days ago`
  - `vvpv3-gateway-1\|Up 8 hours (healthy)`
  - `vvpv3-postgres-1\|Up 8 hours (healthy)`
- `vvp-lab`（V3 实验机容器，未触碰）：``。
- 一次性测试库处理：迁移/演练使用的 `vvp_test_mig`、`vvp_restore_verify` 与恢复演练自建库在脚本内自动 DROP；本任务额外临时库 `vvp_test_cachecc` 等已清理，标准后端测试库 `vvp_test` 按仓库惯例保留（仅用于测试 schema 重建）。

## 10. 任务表逐项索引（与 `specs/features/V4/tasks.md` 同步）

| 编号 | 优先级 | 状态 | 任务摘要 | 备注 / 阻断原因 |
|---|---|---|---|---|
| A01 | P0 | PASS | 记录 HEAD、git status、构建/部署版本、依赖锁、数据库迁移版本。复跑现有源码检查、现有浏览器脚本与可用 KVM fixture。生成 `artifacts/v4/baseline/manifest.json`，区分 STALE / PASS / FAIL / BLOCKED / NOT_RUN；禁止覆盖 V3 历史。 | 初始 HEAD a52c8e3 基线：ruff/130 pytest/typecheck/vite隔离构建/Go vet+test 全通过；V3 index 如实返回退出码 2（4 BLOCKED）；真机与V3浏览器脚本在独立 V4 环境另测不冒充基线通过 |
| A02 | P0 | PASS | 修复启动脚本静默运行旧 dist，build stamp 包含 commit、前端源和 lock 文件 hash，后端 /version 与前端版本可见；依赖变更自动 npm ci（离线使用锁定缓存或可解释阻断）。测试 pull 新版、旧 dist、lock 变更、离线启动和失败回滚。临时验证可用 `start.bat -RebuildFrontend`（在有 npm 的环境）；不把强制清空所有缓存当正常用户流程。 | test_deploy_stamp_v4.py 11 项（首次构建/指纹跳过/pull 新源码重建/lock 变更 npm ci/离线模式阻断/构建失败与 swap 失败保留回滚旧 dist）全过；V4 栈隔离构建 stamp 与 /version 对齐 |
| A03 | P0 | PASS | 定义 VerificationTask / Attempt / Stage / Job / Sandbox / Run / Endpoint / Acceptance / Report 的状态契约、合法迁移、失败分类、用户可操作状态；新增 API 聚合状态/allowed_actions，不再由前端二次拼装事实。保存状态变更事件与 revision，重跑检查、重探端口、环境停止、已签验、无 Web 应用均有独立测试。 | state_contract_actions 12 项（迁移表、/state 与 /workspace 同契约、endpoint 聚合、非 Web、未签验不显示 PASS）+ 真机 nonweb/D14 入口策略 |
| A04 | P0 | PASS | 修复 resume 互斥逻辑；用事务行锁/唯一约束和 attempt+action+generation 幂等键，精确区分 resume / retry-check / retry-endpoint / rerun-install / new-attempt。两个并发独立 key 只允许一个操作；重复提交返回现有 job；终态 resume 被拒；命令非幂等且执行结果不确定时要求人工复核。 | action 幂等键/行锁序列化/双击并发单尝试/活动 Job 409 ATTEMPT_RUNNING/resume-cancel-retry 边界经 L1 与 D12 真栈实测 |
| A05 | P0 | PASS | 持久化运行阶段状态与 job lease/heartbeat、超时、取消、重启后的 reconcile。注入 worker kill、agent timeout、DB 重启、Guest 失联、重启后重复消息；检查不重复创建 Guest 或执行不可重复安装步骤；失败任务明确剩余资源/清理按钮。 | worker_restart 真机 kill 恢复 + reconcile hook + 过期租约不重放/清理幂等/预约释放 L1 测试通过 |
| A06 | P0 | PASS | 分离监听/HTTP 响应/健康/relay/gateway/浏览器/业务验收；HTTP 500/404 不会标为健康，登录页 401/302 可作为明确声明的正常入口协议但不替代健康和业务。按必选/可选/无 Web 入口策略聚合。访问签发失败、DNS/路由失败、空入口和过期链接均有正确状态。 | 6 入口真机矩阵（200/301/404/500/未监听/回环/非 Web）+ 分层探测与 HTTP 错误码不误判可达 |
| A07 | P0 | PASS | 明确 HTTPS upstream。支持时使用正确协议、证书/信任链/SNI/Host/转发头，禁止默认静默信任无效证书；不支持时前后端一致阻断，说明可替代配置。测试 HTTP/HTTPS、301/302、外部认证跳转、绝对路径、静态资源、长连接、WS/SSE；若尚不支持某能力必须明确矩阵。 | HTTPS 证书链校验禁 -k/502 UPSTREAM_TLS_UNTRUSTED、SSE/WS 与撤销断连、CORS/凭据剥离 L1+KVM 实测通过 |
| A08 | P0 | PASS | 制定稳定应用 URL 的 ADR（建议稳定随机 origin ID+独立短期授权会话，非长期 URL bearer）。访问授权、用户/项目/role、显式分享期限、撤销语义与平台登出清晰；列表不暴露可直接转用的长期秘密。隔离不同注册域或严格 host-only cookie；代理不得转发控制面凭据。验证跨用户角色、URL 泄露、过期、撤销、沙箱停止后访问，已建立 WS/SSE 的撤销行为须实测；仅有握手鉴权不足以宣称立即断流。 | ADR-0002 稳定 origin + 短期 HttpOnly host-only Cookie + 120s 单次票据 + 分享到期/撤销/角色/跨项目隔离 + WS/SSE 主动断流，L1 9 项与 D17 真机通过 |
| A09 | P0 | PASS | 签验绑定环境/交付集合/契约/安装脚本及检查证据代次；重跑检查和改变入口配置使当前结果需复核或创建新验收代次；保留不可改写的已签历史报告。报告自动检查、人工验收、风险、未验证项一致；报告失败/条件通过/不完整不得转为无条件通过。 | 签验代次绑定/复检代次递增置 NEEDS_REVIEW/报告不可变 L1 通过 + 真机 docker 签验复检不可覆盖实测 |
| A10 | P0 | PASS | 客户环境画像、软件声明依赖、实际探测事实分开建模。规则带 source、scope、required、confidence、采集时间；全交付集合必要制品参与兼容判断。CPU flag 与实际指令执行不同；容器用宿主内核，跨架构/TCG 只能诊断（保留现有边界）。未知关键事实一律 UNKNOWN/BLOCKED 或明确人工风险确认，不能从客户值反推软件要求。 | 画像事实与规则 provenance/全集合制品架构/缺失事实 UNVERIFIED/容器宿主内核边界 L1 + D11 差异矩阵实测 |
| A11 | P0 | PASS | 上传异步 finalize/sha256/安全分析 Job，短事务并可查；去重、临时文件、已提交 artifact 的原子性/清理策略，确保进程崩溃可恢复。分片进度、哈希、验证、分析分状态；大型归档扫描限定资源，拒绝路径逃逸、恶意符号链接、解压炸弹等。 | 异步 finalize 幂等/崩溃恢复/重试/中止 + zip slip/符号链接/炸弹拒绝 + 30%/90% 断网与 API 重启续传真机通过 |
| A12 | P0 | PASS | 以实际空间为准估算 Host 暂存/CAS/Guest 文件系统/Docker data-root/镜像展开/快照/日志/并发预留，未知标上下界；容量额度和水位；启动前及关键阶段重检查。模拟不足空间、上传中断、数据变化、重复文件；不得将粗倍率当精确承诺。 | 容量上下界估算/水位/单实例磁盘上限/df 1024-blocks 解析 L1 + 超容量预检阻断与 1/5/10GiB 实测磁盘差值 |
| B01 | P1 | PASS | 建立设计系统 tokens 与组件契约。默认浅色工业风；统一文本/按钮/表格/表单/状态 badge/间距/边框/图标/焦点。用真实样本制作基准截图，而非只有设计图；WCAG AA 对比度作为目标，键盘可达，错误不能只靠颜色。 | 设计系统 tokens/UI 组件存在；L2 键盘 Tab 焦点轮廓与 4 视口（1920/1440/125%/1280）横向溢出断言 + 真栈多页截图通过 |
| B02 | P1 | PASS | 精简导航和页面 IA，合并重复工作台与列表语义，角色型导航、面包屑、搜索/过滤/最近任务、清晰空态。旧链接兼容重定向，深链接可刷新且保留筛选。 | 角色导航/共享列表组件/深链与旧链接兼容在 router.spec 与 L2 深链角色导航套件实测通过 |
| B03 | P1 | PASS | 新建验证只暴露 3 个步骤；每步说明用户目标、最少必填和下一步；右侧固定摘要或可折叠。环境、制品、安装方式及高级约束渐进披露，表单标签用工程用户能懂的词。内部编号/对象管理不作为新手必填。 | 三步新建组件拆分与 L2 三步草稿/冲突/单次确认套件 + 真机 docker 主路径通过 |
| B04 | P1 | PASS | 环境导入采用“导入采集文件/从库选择”；导入后显示硬件/OS/库/网络重要事实、缺失字段、推荐模板与关键差异，允许查看原始画像。采集命令复制、离线导出/导入、首台执行节点配置有一步引导。 | 环境画像导入/敏感拒绝/缺失事实 UNVERIFIED/快照 diff L1 通过，L2 环境选择组件交互通过 |
| B05 | P1 | PASS | 交付包采用目录/批量文件/归档拖拽，保留相对路径；识别 compose、离线镜像、安装脚本、配置、数据、依赖包、文档；显示置信度、冲突/缺失引用，密码与密钥配置另行选择。100+ 文件默认按角色分组，支持搜索、仅待处理、批量编辑、虚拟/分页列表。 | 多文件相对路径/同名不同目录/归档安全 L1 + native5g 5GiB 120+ 文件原生交付真机通过 + L2 角色分组组件测试 |
| B06 | P1 | PASS | 产品名称/版本从包名与 manifest 建议填写，可修改；复用已有交付集合/版本。避免创建同名重复对象，并保证冻结后不可静默修改。提交前可预览树、角色、总大小、镜像架构与校验和。 | 目录名称/版本建议与项目范围去重复用 L1 4 项通过 + L2 新建交付集合确认流验证 |
| B07 | P1 | PASS | 持久化服务器端上传会话与前端 draft revision，用有限并行而非无限并发（例如默认 2–4，实测调优）；总进度、每文件进度、速率/估计剩余时间、失败清单、暂停/重试/取消。浏览器刷新/崩溃时本地文件权限可能需重选，明确提示并根据哈希续传，不能承诺浏览器关闭后还可读取文件；服务器已接收数据继续 finalize。 | 分片进度/哈希/幂等完成/中止清理 + 真栈 30% API 重启续传、90% 重连、重复与冲突分片拒绝实测通过 |
| B08 | P1 | PASS | 安装方式统一选择：导入 Compose/镜像（自动）/上传脚本（自动）/粘贴命令（自动）/手工终端（诊断）。自动识别建议，不自动执行未知脚本；统一变量、工作目录、默认超时、命令预览、脱敏和网络权限。支持安装前缺失依赖提示、多个服务、非 Web 任务、启动检查。 | 命令/非 Web/手工诊断安装方式在 L1 与真机 nonweb、多行命令、manual 场景实测通过 |
| B09 | P1 | PASS | 预检自动触发、变更后结果失效，提交前后端重新校验；按阻断/风险/建议三个分组，只要求处理必要项。一次确认即可后台执行，不再跳转创建契约、配方、验收清单等内部对象。 | 预检阻断分组/draft_revision 失效与乐观锁冲突/一次确认后台执行在 L1、L2 冲突确认与真机 docker 验证 |
| B10 | P1 | PASS | 重做任务详情的视觉层级（任务身份→当前状态+唯一主操作→阶段进度→详情标签）。进度区分可测百分比与未知时间，不虚构 ETA。提供所有阶段开始/结束/耗时、可关闭页面后的恢复方式及错误层级。 | /state 与 /workspace 权威聚合/唯一主操作/阶段进度与非虚构 ETA（L1 12 项）+ L2 过期与失败卡工作台测试 |
| B11 | P1 | PASS | 工作台日志、终端、文件管理完整集成。日志按阶段查看、搜索/复制/下载、增量追踪；终端可重连，命令审计与敏感脱敏；文件多选上传/下载、目标路径、冲突策略、进度、取消和失败重试；禁止默认覆盖用户未同意的文件。原 SandboxDetail 能力回归并可深链。 | TaskWorkspace 集成 WorkspaceLogs/WorkspaceFiles/GuestTerminal（搜索/下载/复制/冲突策略/取消）；文件路径策略与终端审计元数据脱敏真栈通过 |
| B12 | P1 | PASS | 应用访问页以可验证的 endpoint 卡片展示名字、协议、端口、路径、最后探测、授权态和可访问时间；主要入口单击打开独立标签页，复制链接明确是否授权分享、期限及撤销。支持添加/修改入口、实时复探、网关诊断；无 Web 类型显示命令/检查结果。 | endpoint 卡片/固定 origin 打开/分享撤销/入口修改复检在 L1、L2 workspace 与真机 probe_matrix/proxy_boundary 通过 |
| B13 | P1 | PASS | 手工模式体验：文件就绪直接打开终端，显示 Guest 路径、安装指导和完成/复检按钮；记录用户输入过程并允许审阅后保存为可复现脚本/命令配方；不得把探索成功直接认作正式可复现部署，转正式尝试要在干净环境重新执行。 | 真机 manual（D07）验证手工终端探索→转配方→干净 Guest 正式重放，诊断不直接冒充正式通过 |
| B14 | P1 | PASS | 自动/人工验收分离；检查清单可按通过、失败、待测筛选，提供证据、附件、说明和验收规则。支持失败后复检，明确签验不可覆盖及新代次；报告一键下载 HTML/当前支持格式，证据可追溯。 | 签验代次/失败复检/报告不可变 L1 + L2 验收与证据组件 + 真机 docker 签验/复检/报告下载通过 |
| B15 | P1 | PASS | 统一请求层与前端状态缓存、取消旧请求、错误重试、乐观更新回滚/版本冲突、刷新后恢复和可见状态新鲜度。不同任务切换不串状态。服务器断开时显示“状态已过期/正在重连”，而不是静默假进度。 | L2 工作台 stale/重连/不串任务 + 新建乐观锁冲突 + Vitest freshness/actions/model 测试通过 |
| B16 | P1 | BLOCKED | 真浏览器截图与用户实操。建立至少 12 组截图（金标：工作台、空态、三步、上传、运行、失败、终端、入口、报告、权限），涵盖 1920/1440/1280 和 125%；不允许关键按钮不可达、横向页面溢出、遮挡、弹窗截断。用 3 位非开发本项目的部署工程师/用户完成 D1–D3；观察实际操作、错误与求助次数；不得仅由 AI 主观评分。 | 截图与键盘/无横向溢出子项已完成并附证据（真栈 views 14 组真实页面截图含 1920/125%/1280 + L2 4 视口溢出≤2px 与键盘焦点断言）。但任务书要求『用 3 位非开发本项目的部署工程师/用户完成 D1–D3 并观察操作、错误与求助次数』，AGENTS.md 规定真人验收只能由真实人完成，AI 自评不得标 PASS。补测前提：组织 3 位非研发部署工程师现场完成 D1–D3 实操并留存观察记录。 |
| C01 | P1 | PASS | 根 `AGENTS.md` 成为 AI 代理进入仓库的第一入口：项目目的、模块边界、运行命令、测试命令、禁止真实宿主执行用户脚本、权限安全、数据迁移、变更约束、验收证据及完成定义。必要目录增加局部指令，避免重复规则。 | 根 AGENTS.md 与 backend 局部 AGENTS 存在且不重复规则，局部规则长度/去重测试与治理门禁通过 |
| C02 | P1 | PASS | `specs/product.md`（用户目标/边界）、`specs/architecture.md`（模块拓扑和信任边界）、`specs/contracts/`（状态/API/证据/事件）、`specs/adr/`、`specs/features/V4/{spec,plan,tasks,acceptance}.md`。README 只作入口；历史 V1–V3 归档，不删除审计历史。每条需求→任务→代码→测试→证据可追溯。 | specs 产品/架构/契约/ADR/V4 规格与台账齐备，文档链接与追溯测试及 D30 治理实测通过 |
| C03 | P1 | PASS | 统一 Dev/Test/Release 命令，保留 Windows start.bat，增加 Linux/PowerShell 对等 wrappers；支持 clean checkout 一键自检、固定 Python/Go/Node/容器基线、配置样例、离线依赖准备、执行节点自检；命令失败要准确退出。 | scripts/ci/check.ps1 全链路（ruff/pytest/Go vet+test/前端四步/治理/自检/OpenAPI）在隔离 OutDir 与独立测试库真实运行退出码 0 |
| C04 | P1 | PASS | 建立模块边界：前端按 domain feature 拆分 NewValidation/TaskWorkspace，抽取 typed client、composable、状态展示组件；后端按 orchestrator、storage、endpoint、policy、evidence 等职责拆分大模块。保留模块化单体，不为了减行数制造无意义包装或微服务。原行为先写回归再重构。 | 前端 features/{validation,workspace,diagnostics} typed model/composable/子组件与后端 workbench/storage/endpoints/diagnostics 分域模块落地并有测试 |
| C05 | P1 | PASS | FastAPI OpenAPI 生成 TypeScript client/types 核心契约；接口错误码、状态机版本、时间、分页与幂等明确；前端关键流程 strict TS，不用 any 规避。逐步迁移 JS 并监控剩余；schema 改变检查不一致，API 兼容和迁移测试。 | OpenAPI TypeScript 类型生成与 --check 防漂移检查退出码 0，前端 vue-tsc strict typecheck 通过 |
| C06 | P1 | PASS | 前端增加 eslint（或同等稳定工具）、格式检查、Vitest/组件测试、Playwright 稳定角色/testid、可访问性与截图回归；测试覆盖新建、上传、轮询、失败、签验等核心状态；不依赖单一中文文案或 CSS class 匹配。 | ESLint、Vitest（13 个 spec）与 vue-tsc 全过；L2 testid/角色断言与多尺寸截图及真栈截图套件通过 |
| C07 | P1 | PASS | 多层 CI：L0 源码/类型/lint/单测/构建；L1 真实 PostgreSQL API、迁移前后、并发、授权、错误和数据回滚；L2 浏览器完整工作流（可用受控 Fake Guest，但显式 SIMULATED）；L3 独立受控 KVM + 真实 Guest 日常/夜间/手动授权测试；L4 发版前真实大包、公司制品与国产节点验收。禁止在不可信 PR 直接运行有特权的自托管 Runner。 | L0–L3 CI 分层配置与不可信 PR 自托管 runner 隔离测试通过；L4 公司制品/国产节点项按外部资源缺失如实 BLOCKED（D22/D23） |
| C08 | P1 | PASS | 测试覆盖率报告设基线并避免退化；P0 状态迁移/权限/幂等/数据一致性每一关键分支都有断言。不要以全局覆盖百分比替代关键路径；PR 模板必须填规格、风险、测试证据和回滚。建议仓库所有者配置 required checks/分支保护，未经授权不改远端设置。 | 基于最终代码全量 pytest --cov 实测生成 coverage JSON 并经 check_coverage_baseline.py 按关键模块下限棘轮核验通过；附 PR 模板 |
| C09 | P1 | PASS | 动态验收 manifest 从每次测试实际输出生成，不从手填写 PASS 表倒推。包含 git SHA、脏树标记、前后端/agent/Guest/镜像版本、fixture SHA、运行者类型/权限、测试环境模式、日志及截图 hash、开始/结束、失败/阻断原因和清理结果。任一相关代码/配置变化标 STALE，流水线只对本次 commit 判定。 | capture_baseline.py 支持 run/verify/self-test 动态 manifest 与 STALE 判定（git/组件哈希/fixture/证据文件变化均判 STALE），自检退出码 0 |
| C10 | P1 | PASS | 发布产物生成 commit/build id、依赖锁、校验和、SBOM（CycloneDX/SPDX 任一可验证格式）、漏洞/Secret 检测、软件来源（provenance）、离线包清单；固定基础镜像摘要，合理处理更新。部署脚本升级前备份数据库/配置，迁移回滚演练，不允许仅自动删除数据作为升级恢复。 | CycloneDX SBOM、provenance+SHA256SUMS、真实离线包（docker save+清单）构建、migration_drill 与 V4 库备份恢复/升降级演练实测通过 |
| C11 | P1 | PASS | 运行可观测：结构日志 trace/task/attempt/job/sandbox/run ID，上传吞吐/耗时、队列/租约、Guest 启动、安装、端口探测和网关失败、空间/清理；健康探针区分 liveness 与 readiness。默认轻量自检页，可选现有 Prometheus，日志和附件脱敏及保留策略。 | 结构化 trace/错误码保留脱敏、存储低水位指标、liveness/readiness 探针与 /metrics 实时探测、大文件吞吐与磁盘指标实测 |
| C12 | P1 | PASS | 威胁建模与权限回归：用户制品/脚本在隔离 Guest 执行、网络默认内网/明确 allowlist、路径穿越与归档攻击、下载跨项目、端口暴露、秘密/日志、SSH/agent 身份、应用 origin 隔离。验证不能越界访问控制面/宿主；检查代码依赖、示例文档、镜像和发布包，不提交真实凭据。 | 威胁模型文档 + 归档逃逸/符号链接/炸弹、跨项目 404、凭据生产强度、代理剥离平台凭据与 canary 脱敏回归通过 |
| C13 | P1 | PASS | AI 开发自检规则：代理必须先读 spec 后改，按红测→实现→绿测（可行时），不能通过降低断言、跳过 E2E、扩大权限、直接改数据库状态取得通过；失败任务应列复现方法并保留证据。交付 PR/报告只陈述实测范围。 | AGENTS.md §6 与 PR 模板明确红测→绿测/不降断言/未实测标 BLOCKED；附真实红测留档与全量绿测证据 |
| C14 | P1 | TODO | 评估真正需要 AI 的辅助功能（如基于交付 manifest 推荐安装方式、解释失败日志、生成候选配方）。仅作为建议与可审查补丁，用户确认后执行，日志来源可定位，不将 LLM 输出当兼容结论；内网模型 API 可选，不影响核心确定性流程。 | P2 可选项（任务书/AGENTS.md 明确默认不纳入 R1/R2 门禁）：AI 辅助建议（安装方式推荐/日志解释/候选配方）仅可在有内网模型且用户确认后评估，本轮未获内网模型授权与资源，保持 TODO 不影响确定性核心链路。 |
| CG01 | P0 | PASS | 创建仓库清单与安全删除工具入口。记录 Git tree、代码行数/复杂度、模块入口、构建/部署/脚本/路由/所有 API/schema/任务类型、现有测试和历史证据；生成 JSON/CSV 候选报告。只读扫描先行，禁止脚本默认删除文件；生成前后对比。 | 只读扫描生成代码清单 CSV/摘要/依赖报告且工具测试确认永不删除文件；本轮在独立 --out-dir 重跑清单生成成功 |
| CG02 | P0 | PASS | 完善死代码/冗余识别：Python 在已有 Ruff 基础上增加 Vulture 高置信候选（先 report-only）、引用与覆盖分析；Vue/TS 使用 Knip 或等效工具显式设置 Vite、Vue 路由、worker、动态导入和配置入口；Go 使用 vet/staticcheck（可选）。依赖检测与重复代码检测（jscpd 或等效）均报告候选并人工复核；工具锁定版本，不新增运行时依赖。 | Ruff/Vulture/Knip/依赖候选交叉复核报告与 UNKNOWN 复核规则测试通过，CI 门禁无新增未豁免候选 |
| CG03 | P0 | PASS | 建立删除审批与验证规则：源码/CLI/脚本引用、动态调用、文档链接、API 兼容、离线打包、测试/迁移/平台差异六类复核；对待删文件先列清单和替代路径，再删；无明确证据为 UNKNOWN。Git 提交作为代码回滚，数据库/运行数据单独备份。禁止 `git clean -fdx`、批量删除用户数据、直接清空 var/artifacts/log 或移除失败测试。 | 六类删除审批写入 PR 模板与 ADR-0005；扫描器永不删文件测试与例外 schema/到期门禁测试通过 |
| CG04 | P1 | PASS | 收敛旧 Wizard 与新验证工作台；逐项把旧入口仍支持的有效操作迁入新流程，测试历史深链、任务/attempt ID、旧报告引用和权限；旧 wizard URL 用兼容重定向/adapter，若外部调用未确认保留薄层，不再维护双业务实现。验证 Workbench+ValidationTasks 共享查询和组件，不能删除作为有效列表的 ValidationTasks。 | 旧 Wizard URL 已重定向至新验证工作区并保留 taskId/query/hash（router.spec + L2 深链角色导航）；Workbench 复用 ValidationTasks 列表 |
| CG05 | P1 | PASS | 沙箱高级操作、原生部署、文件传输、终端、应用访问和检查状态只保留权威领域组件/后端 service；TaskWorkspace、SandboxDetail、Deployments 复用其能力和状态模型，避免不同页面对同对象分别实现生命周期和恢复逻辑。先回归 B11–B14 及 D13–D17。 | 终端与应用访问复用 domain 组件，生命周期/恢复权威在后端 sandbox/service 与 workbench/actions；L1+真机 recovery/manual 回归通过 |
| CG06 | P1 | IN_PROGRESS | 拆分 NewValidation、TaskWorkspace、Admin、SandboxDetail 等巨型页面：页面 orchestrator 只负责组合和路由，领域子组件、composable、API adapter、typed domain state 分离；共享组件只提取有真实复用或独立职责的部分。去除重复 CSS/设计 token、重复 loading/error/pagination（不删除现有 Pagination 等正常复用组件）。组件合同与真实截图回归。 | NewValidation.vue 组合 features/validation 三个 Step 子组件与 preflightModel；TaskWorkspace.vue(436 行) 组合 10 个 Workspace*.vue 与 useWorkspaceActions/actions.ts；Admin.vue 复用 ProjectAdministration/AccountDirectory/ImageRegistrationDialog 与 DataTable/Pagination；去重 loading/error/pagination 组件已复用，Vitest 组件测试与 L2/真栈截图通过。 未完成部分：SandboxDetail.vue 仍 1005 行、Admin.vue 仍 931 行含较多内联业务区块，尚未完全收敛为纯组合式 orchestrator；为避免夸大改造完成度，CG06（P1，不阻塞 R1）如实标 IN_PROGRESS。 |
| CG07 | P1 | PASS | 后端按领域拆 sandbox/service、api/sandbox、planning/orchestrator、api/admin 等：明确生命周期、资源/镜像、文件、网络/访问、执行、审计/诊断等边界，先以 characterization test 固化行为；统一 DTO 与 service 入口、错误码和权限；渐进迁移 models 模块并维护 Alembic metadata。减少双向依赖与隐式副作用。 | 后端按 sandbox/planning/orchestrator/state/actions/endpoints/diagnostics 分域；特征测试通过，导入环保持 4 个基线无新增，Alembic 单 head check 0 diff |
| CG08 | P1 | PASS | 清理确定重复的 V3 文档副本，确定现行规范唯一入口 `specs/`；迁移其他版本资料到 history 索引，保留版本/commit/真实性与 BLOCKED。检查 README、手册、CI、离线包清单和外链；对已发表 URL 评估保留短 redirect/index，不重复存全文。 | 现行规范唯一入口 specs/，V3 历史证据未改写且 acceptance_index 退出码保持 2（测试断言）；README 链接 0 缺失（D30） |
| CG09 | P1 | PASS | 把 181 个 scripts 文件按当前 CI、release、dev、可重复 E2E、单次实验分组；旧环境/绝对路径脚本列入待修复或历史，抽取公平共用 harness、fixture builder、结果 schema；保留尚在使用的 p8 离线包和安全回归（移动后更新命令）。不把真实 KVM 验收降级为模拟来“精简”；旧证据按 commit 保存。 | 脚本分类清单与 archive 索引 README 在库；离线包 allowlist 测试与 D30 实测通过；E2E 共用 v4_e2e_helpers harness/fixture/schema |
| CG10 | P1 | PASS | 整顿依赖、配置与发布清单：Knip/Ruff 候选与 package/requirements/go.mod/锁文件、可选生产/开发/profile/动态入口交叉确认；清理未用依赖版本须重跑构建与 offline 安装。集中 env/config validation、移除多处同义配置或追加迁移别名；保留 .env.example 和实际资源声明，文档禁止复制真实密码。 | 依赖报告/锁文件/离线包 allowlist 交叉门禁与集中 config 生产密钥校验通过；.env.example 保留且无真实密码 |
| CG11 | P1 | PASS | 建立可读性标准与 AI 代码维护规则：模块 README/入口索引、关键状态流程图、接口示例、简洁类型/命名、docstring 说明副作用/不变量，错误码和业务词汇统一。对函数过长、模块过大、重复率/循环复杂度设 review 提醒（如 >500 行组件、>800 行服务/单文件需说明，不硬切）；删除误导性注释或过期 TODO；避免只为减少行数引入复杂包装。 | code-inventory-summary 第 5 节提供行数 Top20 与圈复杂度 Top15 review 提醒（不硬切）；契约/流程文档与门禁通过 |
| CG12 | P1 | PASS | 持续质量门禁：CI 输出未使用符号、依赖、重复、最大文件、复杂度、导入环及未归类脚本候选趋势报告，基线后禁止新增未豁免高置信死代码/未解析入口/失效文档链接。PR 模板增加“是否重复实现/将废弃代码移除/兼容与回滚/新增测试”；允许带原因、负责人、到期日的少量例外。每次改造更新清单，验收以行为完整和真实证据为先，无强制删除比例。 | CI --check 实跑退出码 0；注入死代码/坏链/新导入环/过期例外均判失败与基线保护测试通过；PR 模板含治理复核项 |
| G01 | P0 | PASS | 建立 ADR、事件目录、scope/ACL/保留/脱敏规则与数据契约；先用图和样例冻结项目、task、attempt、job、run 的关联，形成日志来源 map。核对全部现有 92 处审计调用及运行日志路径，列事件覆盖/缺失原因。 | ADR-0003/0004 与 diagnostic-events 契约齐备；事件目录覆盖域与 scope/ACL 测试通过 |
| G02 | P0 | PASS | 迁移 AuditLog 与 LogFile/必要的 event read model、export job 表；历史 audit_id、timestamp、detail、归属原样保留并标 legacy，不编造缺失 request_id/attempt。范围有独立类型和历史 ID，不因项目删除串入全局；验证旧数据、备份/恢复、Alembic upgrade/downgrade（对不可逆数据用明确恢复方案）。 | AuditLog 哈希链 v2（project_scope_key 不受 FK SET NULL 影响）/legacy 原样保留投影重建/迁移升降级 0 diff/升级演练实测通过 |
| G03 | P0 | PASS | 实现统一 AuditWriter/事件工厂，自动注入可信 actor/initiator/request/trace 以及项目任务上下文，字段校验/审计事务、失败独立可靠记录、去重，支持成功与失败（不能只记录成功操作）。 | 统一 AuditWriter 独立失败审计/成功事务回滚不写假成功审计/48 并发哈希链完整测试与 D32 真栈通过 |
| G04 | P0 | PASS | API request middleware 生成受信任 request_id、验证外部 ID 长度/格式，捕获成功/异常/拒绝，明确路由模板与错误码、耗时；上下文生命周期 reset。敏感路径/headers/query 安全裁剪，不记录完整 access URL；前端错误卡提供“复制诊断 ID”。 | request_id/trace 生成与外部格式约束、上下文 reset 防串项目、结构化 500 脱敏、敏感路径不缓存测试通过 |
| G05 | P0 | PASS | enqueue 持久化 task/attempt/root trace/initiator metadata；worker 执行、子任务、重试/取消、lease recovery、清理均传递，Agent 用 operation_id/trace 与节点关联；禁止跨线程/跨项目串接，事件序列与重复投递可核验。 | enqueue savepoint/上下文隔离/worker trace 与 operation_id 传递在 L1 通过，真机 worker_restart 与 D33 链路实测通过 |
| G06 | P0 | PASS | 在现有 queue.append_event、orchestrator stages、sandbox/service、runner、endpoint、manual、acceptance/report 等权威迁移点记录事件，区分 job/step outcome、实际业务结论、诊断可用性。写入事务、失败回滚/重放、非幂等恢复有测试；防重复/假成功。 | 权威迁移点阶段/部署事件与业务结论区分（未签验不 PASS、命令失败停止后续步骤）L1 + 真机 docker/D13 实测 |
| G07 | P0 | PASS | 补齐安全及用户操作审计（认证失败、拒绝、账号/成员/权限/配置、终端自然结束、访问授权、文件元数据、报告/导出/下载、保留策略）；事件目录逐项绑定测试；IP/UA 等受限字段按内网隐私策略最小纳入。 | 登录成败/禁用/登出/管理员拒绝/权限策略/终端开关/导出下载/保留审计在 L1 与 D32/D44 真栈查询核验通过 |
| G08 | P0 | PASS | 实现统一 redaction 库（Python/Go/网关/前端边界等效策略），白名单 schema，输出预览、完整归档、exception/error/detail、JobEvent payload、文件、导出二次防泄漏；保留 error_code、关联 ID 和关键错误以便诊断。敏感 canary 在所有暴露面零泄漏；未知格式采用更保守处理。 | canary 在 DB/API/SSE/Job 日志/文件/导出 ZIP/CSV 公式注入/UI 全暴露面零泄漏且保留 error_code（L1+D38 真栈） |
| G09 | P0 | PASS | 完善角色/能力、项目/系统/历史项目/共享基础设施的权限矩阵；所有查询、详情、聚合、SSE、文件、导出 job 和下载再校验；权限撤销后令牌/导出/链接不能越权，越权返回统一错误并记录拒绝审计。已有导出链接不扩大权限。 | 角色/项目/系统权限矩阵，list/detail/summary/SSE/export/download 逐次鉴权，撤销后下载失效、跨项目 404+拒绝审计+no-store |
| G10 | P0 | PASS | 日志持久化与可靠索引：提供独立受控 backend/worker JSONL、段清单/Hash/时间范围/coverage；LogFile 关联 job/sandbox/run/attempt；Host Agent 受限认证日志通道、Gateway 安全摘要、Guest 部署/检查引用。保留原 Docker rotate stdout；明确服务日志与业务日志两种生命周期，禁止依赖容器特权 socket；模拟掉线/丢失/轮转、索引可重建。 | JSONL 日志段读取 read_log_segment 与段索引、spool 重放幂等、host-agent 日志摘要客户端与受限 RPC（Go vet/test）测试通过 |
| G11 | P0 | PASS | 设置安全保留、配额、GC、归档保护、断电/空间不足/DB 异常的策略与告警。关键审计有落盘/降级/阻断规则，普通诊断日志有 bounded queue/丢失计数；签验依赖证据不能被清理。处理跨节点时钟偏移；本地 spool 不含明文秘密且有重放上限。 | 安全保留/配额/GC 保护签验证据/DB 与磁盘异常 fail-closed/spool 有界重放脱敏 L1 与 D42/D40 实测通过 |
| G12 | P1 | PASS | 实现统一诊断查询、稳定 cursor、时间范围、所有多维过滤、授权关键字、跨源 coverage 和错误；测试等时戳、时间边界、历史兼容、100k/1m 数据量及 EXPLAIN；旧 audit API 走适配兼容。 | 统一诊断查询/稳定 cursor/UTC [from,to) 边界/等时戳/多维联合过滤/旧 audit API 兼容 L1 7 项与 D34 fixture 核对通过 |
| G13 | P1 | PASS | 实现 summary 聚合：按时间/严重性/来源/失败阶段/错误码/节点、实际任务及尝试结果、阶段耗时；分母明确、时区正确、分段统计、缺失明确；权限范围内聚合不泄露他项目数据。 | summary 分母明确/尝试结果/阶段耗时/时区与权限范围聚合不泄露他项目 L1 与 D34/L2 核对通过 |
| G14 | P1 | PASS | 完成日志中心页面（导航/筛选/表格/时间线/抽屉/关联证据/图表联动/导出历史），沿用 B01 统一设计系统，中文人话事件名称与技术码并列；查询分页、URL 恢复、键盘与 125% 缩放、错误和空态、一键只看失败。 | 日志中心（筛选/表格/时间线/抽屉/图表/导出历史）在 L2 受控浏览器套件验证 URL 恢复/只看失败/125% 缩放与导出交互，Vitest 覆盖组件契约 |
| G15 | P1 | PASS | 在 TaskWorkspace 加诊断入口和失败 CTA，默认 task/attempt；允许切换尝试、查看上游下游、点击日志行/证据关联、复检前后对比；实时事件 SSE 或游标增量、暂停/继续、重连去重、状态新鲜度，不冲掉历史滚动。 | 工作台诊断入口/失败卡 CTA/SSE 去重与权限撤销断开/新鲜度不冲滚动在 L1 SSE 测试与 L2 workspace/diag 通过 |
| G16 | P0 | PASS | 实现 export service 异步任务与导出快照合同（按时间范围和 task/attempt；按权限连接、固定高水位/记录缺失、idempotency、限额、取消、后台错误、TTL）。不能在 Web 请求中扫描整个日志、不能递归打包全部宿主机/当前任务新增未来事件。 | 异步导出快照高水位冻结（不混入未来事件）/默认全 attempt 与指定 attempt/预览过期/配额并发限制/取消幂等 L1 5 项通过 |
| G17 | P0 | PASS | 实现 ZIP/CSV/JSONL/Markdown 摘要；生成 manifest 每文件 hash、schema、范围版本和缺失；文件路径安全、CSV formula injection 防护、ZIP 防路径遍历、无符号链接、不可包含数据库 dump/.env/key/真实交付包；支持错误上下文精简、详细上限和可复查覆盖。提供离线验证 manifest 工具/文档。 | ZIP/CSV/JSONL/Markdown 与逐文件 SHA256 manifest 离线校验工具对真实导出 ZIP 验证退出码 0；缺日志/篡改/过期与 CSV 公式防护 L1 通过 |
| G18 | P1 | PASS | 导出 UI 支持自定义时间/当前 task/指定 attempt、多类别选择、格式、预览估计、进度/取消/失败重试/到期、历史下载；默认脱敏包，用户确认分享范围，不自动外发。权限变更后的提示清晰。 | 导出 UI（时间/任务/尝试/格式/进度/历史下载）在 L2 诊断套件与 ExportPanel 真实渲染测试通过；权限撤销后下载拒绝 L1 验证 |
| G19 | P1 | PASS | 制作 AI 排查指南与示例安全诊断包（仅测试具名 fixture 和人工注入错误），让技术人员或 AI 能根据 summary + timeline + log 引用定位原因、证据、建议操作和未知项；提供 JSON Schema、日志词汇字典与复现步骤；不引入 LLM runtime 依赖。 | 导出包含确定性摘要/AI 排查指南（render_ai_guide）与缺失证据显式说明，不引入 LLM 运行时；由导出内容断言测试验证 |
| G20 | P0 | PASS | 故障及安全回归：跨项目、注入凭据、错误回滚、并发、日志轮转 DB/磁盘/节点断线、删除对象、导出任务变化/撤销/重启、时钟偏差、审计反篡改边界、异常文件/CSV；回归 V4 主闭环和高并发 API，不允许以日志采集拖垮部署。 | 故障与安全回归套件（跨项目/注入/回滚/并发/断线重放/删项目 FK SET NULL/导出撤销/时钟与防篡改/CSV 注入）全部通过且不拖垮部署主流程 |
| G21 | P1 | PASS | 运维自诊断页：最近一条各来源事件、索引延迟/未关联率、spool 队列/丢失、保留与配额、导出积压、Agent 连接、版本/时区；日志模块不可用本身要可见。补用户、技术支持、管理员手册及可选 exporter 说明。 | 运维自诊断面板与 selfcheck API（权限控制/降级信号/来源健康/未关联率）在 L1 与 L2 通过；附运行时探针证据 |
| G22 | P1 | TODO | 可选接入已有 Loki/OTel Collector/Prometheus 或局域网 AI 日志分析（仅用户允许的范围，已脱敏、无自动外发、无自动执行/改结论）。不改变默认轻量部署和私有数据边界，不阻塞 R1/R2。 | P2 可选项（明确不阻塞 R1/R2）：可选外接 Loki/OTel/Prometheus 或局域网 AI 日志分析；为保持默认轻量离线部署与私有数据边界且本轮未获外部集群资源，保持 TODO。 |


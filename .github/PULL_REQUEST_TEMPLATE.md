<!-- V4.1 PR 模板（C08 / C13 / CG03 / CG12 / D28–D31）。请如实填写，未实测项写 BLOCKED/NOT_RUN，不得用历史 PASS 或 Mock 冒充真实验收。 -->

## 1. 规格与可追溯性
- 关联规格（`specs/` 相对路径，必填）：`specs/features/V4/spec.md` / `specs/contracts/...`
- 关联任务编号（如 A04 / C10 / CG08 / G12）与验收场景（Dxx）：
- ADR 是否涉及（若改变架构/兼容边界，附 `specs/adr/` 链接）：

## 2. 变更摘要与风险等级
- 变更内容概述（只陈述本 PR 实际改动）：
- 风险等级：`P0 阻断级` / `高` / `中` / `低`
- 外部兼容风险：API/旧 URL/深链/书签/CLI/离线包/平台差异（Windows PowerShell 5 vs Linux Bash、x86_64 vs arm64）：

## 3. 状态机 / 权限 / 幂等 / 数据迁移检查（按适用项勾选并附证据）
- [ ] 状态契约变更已同步 `specs/contracts/`、后端权威状态迁移点与前端展示（未在前端二次拼装事实）
- [ ] 权限/项目隔离已重新校验：跨项目访问返回不泄露存在性的 404 + `ACCESS_DENIED` 并记录拒绝审计
- [ ] 写操作幂等性：action+generation/请求键幂等、并发/重复提交/重试不产生重复副作用
- [ ] 数据库变更只通过新 Alembic revision（未改写历史迁移），迁移链保持单一 head
- [ ] 迁移升级与回滚已实测（或给出经评审的备份恢复方案）：命令与 manifest 路径
- [ ] 审计/诊断日志只走统一 `app.audit` / `app.diagnostics` 入口且默认脱敏

## 4. 代码治理与六类删除审批（CG03 / ADR-0005）
- [ ] **是否引入重复实现**？（是/否；若新增相似模块，说明为何不能复用现有组件/service/composable）
- [ ] **是否复用现有组件**？（列出复用的 `components/domain/*`、`components/ui/*`、`features/`、`app/*` 服务入口）
- [ ] **待废弃代码移除计划与兼容适配**：若标 `DEAD_CONFIRMED` 删除，必须在 `specs/governance/code-inventory.csv` 具备：六类复核（源码/CLI 脚本引用、动态字符串/装饰器调用、文档链接与外部 URL、API 与离线打包 allowlist、测试与迁移、平台差异）、替代路径、`review_status=approved`、`action_taken` 与回滚 commit。未满足一律 `UNKNOWN`，禁止盲删。
- 本次治理清单变更摘要（`code-inventory.csv` / `scripts-inventory.csv` / `exceptions.json` 是否更新）：
- 是否新增例外豁免？（若有，必须含 `id/category/target/reason/owner/expires_at`；到期 CI 必失败）：

## 5. 测试与当前 commit 证据
- 被测 commit SHA 与 dirty 状态：
- 实际运行命令（写明数据库为 `vvp_test*` 独立测试库）与结果（passed/failed 数字）：
  - `ruff` / `pytest` / `go vet & go test` / `typecheck` / `lint` / `vitest` / `build`：
  - `python scripts/ci/governance_scan.py --check` 结果：
  - `python scripts/ci/capture_baseline.py` manifest 路径与哈希（mode 注明 `UNIT` / `L1_POSTGRES` / `L2_BROWSER_SIMULATED` / `REAL_KVM` 等）：
- **新增测试是否覆盖失败路径**（错误码、权限拒绝、超时、回滚、断线/重试，而非只测 happy path）？列出测试文件与用例名：
- 真人/真实企业/国产节点验收状态（非 AI 可自评项未执行时填 `BLOCKED` 并写缺失资源）：

## 6. 诊断、脱敏与安全声明
- 诊断事件/错误码是否新增？若新增：是否同步 `specs/contracts/diagnostic-events.md` 与事件 schema？
- 脱敏影响：本 PR 是否触及凭据、JWT、预览会话、URL token、终端、导出 CSV/ZIP？canary 脱敏测试是否覆盖？
- 依赖/供应链变化：是否改动 `requirements*.txt`/`requirements-container.lock`/`package-lock.json`/`go.mod`？是否重新生成 SBOM 与 `pip-audit`/`npm audit`？（哈希锁文件不得手工改版本）
- **回滚方案**：代码回滚方式（revert commit）+ 数据库恢复路径（若含 schema 迁移，说明备份恢复或降级迁移实测结果）：

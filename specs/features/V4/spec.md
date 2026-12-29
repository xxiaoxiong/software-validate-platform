# Feature V4 — 产品体验、AI 工程化、代码治理与全链路审计诊断规格

## 1. 来源与优先级
- 需求来源：`docs/software-validate-platform_V4.1产品体验_AI工程化_代码治理与审计诊断改造任务书.md`（原始文件保持未跟踪、未修改，SHA-256 基线 `8E9441EC6381731A36761D6994088D81A3C2A175751F0245E6DBF7F21E45CA08`）。
- 实施任务共 76 项：A01–A12（12）、B01–B16（16）、C01–C14（14，含 P2 C14）、CG01–CG12（12）、G01–G22（22，含 P2 G22）。
- 验收场景 D01–D45（45 项）。`scripts/v3/acceptance_index.py` 与 `docs/v3/*` 属 V3 历史，不覆盖、不改写其 PASS/BLOCKED 或退出码 2 语义。

## 2. 范围冻结
- **必做核心（R1）**：全部 A 组 P0、CG 组 P0、G 组 P0，及支撑其可信运行的契约/迁移/脱敏/权限/导出快照与安全回归。
- **日常可用核心（R2）**：B01–B15、CG04–CG12、C01–C13、G12–G21 核心 P1；真 KVM 三模式/恢复/浏览器、性能与留存验证、双模式导出与 manifest 离线校验。
- **真人/企业门禁**：D03/D16 需 3 位非研发真人实操与 D43 真人诊断定位；D22 公司真实 Docker+原生授权包、D23 国产 OS/物理 ARM、D26 真实外部模型 API 需对应企业资源。当前环境未提供真人组织与企业授权包/国产 ARM 实机，因此对应项在未有真实证据前一律 `BLOCKED`（提供补测步骤与判定条件），绝不以 AI 或合成样例冒充。
- **P2 可选（S5，不阻塞 R1/R2）**：C14（AI 辅助建议，仅在明确授权且不影响确定性核心时做可审查建议生成器）与 G22（外部 Loki/OTel 连接器接口/文档占位评估，不改变默认轻量离线架构）。默认记录为 `TODO`（范围外 P2，未授权不实施）或在有真实实现时评估。

## 3. 可追溯链
每条任务/场景在 `tasks.md` 与 `acceptance.md` 记录：编号 → 规格/契约章节 → 代码模块 → 测试文件/场景 → 证据路径与 SHA256 → 实测 git SHA 与脏树标记 → 清理结果。动态 manifest 遵循 `shared/schemas/acceptance-manifest.schema.json`，任何关联源码/配置/fixture 哈希变化使旧证据自动标 `STALE`。

## 4. 需求 → 模块 → 测试映射索引
- A02 构建指纹：`deploy/start.ps1`、`deploy/start.sh`、`deploy/check_frontend_stamp.py`、`docker/docker-compose.yml`、`app/main.py` `/version` → `scripts/e2e/test_start_stamp.py` 或 `backend/tests/v4/test_start_stamp.py`。
- A03/A04/A05 状态与幂等恢复：`app/workbench/state_contract.py`、`orchestrator.py`、`jobs/queue.py`、`worker.py`、`sandbox/service.py` → `backend/tests/v4/test_state_and_idempotency.py`、`test_worker_recovery.py`。
- A06/A07/A08 入口、HTTPS、稳定 origin 会话：`app/workbench/endpoints.py`、`access_session.py`、`app/api/app_proxy.py`、`docker/nginx/workbench.conf` → `backend/tests/v4/test_endpoints_health_tls.py`、`test_origin_session_revocation.py` + 真网关/浏览器 E2E。
- A09 签验代次：`app/execution/recheck.py`、`runner.py`、`api/deployment.py`、`reports/render.py` → `backend/tests/v4/test_signoff_generation.py`。
- A10/A12 规则来源与容量：`app/workbench/planning.py` → `backend/tests/v4/test_planning_provenance_capacity.py`。
- A11 异步 finalize：`app/product/finalize.py`、`api/products.py`、`storage/uploads.py` → `backend/tests/v4/test_async_finalize.py`。
- G01–G11 审计/上下文/脱敏/权限/索引/保留：`app/audit.py`、`redaction.py`、`observability.py`、`deps.py`、`main.py`、`queue.py`、`worker.py`、`diagnostics/retention.py` → `backend/tests/v4/test_audit_*.py`、`test_redaction_canary.py`。
- G12–G21 查询/聚合/导出/日志中心/自诊断：`app/diagnostics/{query,logs,export,retention,catalog,emit}.py`、`app/api/diagnostics.py`、`frontend/src/views/Diagnostics*.vue`、`TaskWorkspace` 诊断标签 → `backend/tests/v4/test_diagnostics_*.py`、前端 Vitest 与 `scripts/e2e/` Playwright。
- B01–B15 与 CG04–CG06：前端设计系统 tokens、3 步新建、任务详情、共享领域组件、Wizard 兼容重定向 → `frontend/src/**/*.spec.ts` + `scripts/e2e/` Playwright 多尺寸截图与流程。
- CG01–CG12 与 C01–C13 工程化：治理扫描、CI 多层、SBOM/校验和/provenance、威胁模型 → `scripts/ci/` 自检测试 `scripts/ci/test_governance_and_evidence.py`。

## 5. 后续专项规格索引（独立台账，不覆盖本文件 §1–§4 与 `tasks.md` 的 V4.1 历史记录）
- 动效与交互体验深度升级专项（来源 `docs/software-validate-platform_Trae动效与交互体验深度升级任务书.md`）：
  - [Motion / Interaction 设计规范](motion-spec.md)（`specs/features/V4/motion-spec.md`）
  - [全站状态变化审查台账 A01](motion-inventory.md)（`specs/features/V4/motion-inventory.md`）
  - [专项任务状态追踪 MOTION_TASKS](motion-tasks.md)（`specs/features/V4/motion-tasks.md`）
  - [V01–V24 验收记录](motion-acceptance.md)（`specs/features/V4/motion-acceptance.md`）
  - [动效专项结项交付报告](motion-final-report.md)（`specs/features/V4/motion-final-report.md`）

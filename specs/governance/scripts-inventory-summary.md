# scripts 脚本资产治理摘要（CG09 / ADR-0005）

> 生成时间：`2026-12-28T08:24:49.096524Z`，扫描器版本 `1.0.0`，commit `2c919474e94effc8a49c517ef61be43366ca3d04`。

## 1. 数量与分类
- `scripts/` 下脚本文件总数（.py/.sh/.ps1/.js/.mjs）：**196**
- 按分类：`ARCHIVE`=149，`LEGACY_ACTIVE`=25，`LIVE`=22
- 按分组：`ci`=12，`dev`=4，`e2e`=11，`legacy_archive`=165，`release`=4

## 2. 分组口径
- `ci`：CI、自检、治理与证据门禁工具（`scripts/ci/`、验收索引等）；现行检查保留并纳入 CI。
- `release`：离线打包与发布相关（`scripts/p8/package_offline.py` 为 README 现行离线打包入口，标 `LIVE` 原路径保留；`scripts/release/` 为 V4 SBOM/provenance/迁移演练工具）。
- `dev`：开发者自检与启动 wrappers（`scripts/dev/`）。
- `e2e`：跨端浏览器/E2E 脚本（`scripts/e2e/` 及历史 browser/E2E 脚本）。
- `legacy_archive`：历史 `p0`–`p7`、`v2` 及未归类的早期实验脚本。

## 3. 为何默认原位标 ARCHIVE 而不物理搬移 181 个脚本
1. 外部已发表离线手册、历史交付报告、CI 运行链接与外部运维笔记可能引用原相对/绝对路径；物理移动会静默打断外链。
2. `scripts/p8/package_offline.py` 与 `scripts/v3/acceptance_index.py` 为活跃契约入口：前者被 README 离线命令引用，后者必须保持 26 PASS/4 BLOCKED → 退出码 2 语义，均保持原路径不动。
3. 历史脚本中许多绑定特定阶段临时容器名、端口、WSL 路径或一次性实验参数，直接放入 CI/离线包会导致误执行；按 ADR-0005 默认原位标 `ARCHIVE`，不进离线运行包（`package_offline.py` 仅按显式 allowlist 打包运行必需文件，不打包 `scripts/p0..p7`/`v2`）。
4. 完整 `ARCHIVE` 清单与重放前提索引见 `scripts/archive/README.md`（由本工具生成/同步）。

## 4. 被引用保留的 LEGACY_ACTIVE 与 LIVE 代表项

| 路径 | 分类 | 引用来源（部分） | 处理 |
|---|---|---|---|
| `scripts/ci/build.sh` | LIVE | .github/workflows/ci-v4.yml; README.md; docker/docker-compose.yml; docs/v3/DEPLOY.md; scri… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/capture_baseline.py` | LIVE | .github/PULL_REQUEST_TEMPLATE.md; .github/workflows/ci-v4.yml; AGENTS.md; scripts/ci/check… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/check.ps1` | LIVE | AGENTS.md; README.md; backend/tests/v4/test_deploy_stamp_v4.py | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/check.sh` | LIVE | .github/workflows/check.yml; .github/workflows/ci-v4.yml; AGENTS.md; README.md; backend/te… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/check_coverage_baseline.py` | LIVE | .github/workflows/ci-v4.yml; scripts/ci/check.ps1 | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/collector_manifest.py` | LIVE | scripts/ci/build.sh | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/governance_scan.py` | LIVE | .github/PULL_REQUEST_TEMPLATE.md; .github/workflows/ci-v4.yml; AGENTS.md; README.md; backe… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/linux_check.py` | LIVE |  | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/local.ps1` | LIVE | README.md; docs/v3/DEPLOY.md | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/update_v4_status.py` | LIVE | specs/features/V4/acceptance.md; specs/features/V4/tasks.md | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/ci/verify_diagnostic_export.py` | LIVE | AGENTS.md; backend/tests/v4/test_diag_benchmark_v4.py; backend/tests/v4/test_diagnostics_e… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/dev/generate_openapi_types.py` | LIVE | .github/workflows/ci-v4.yml; README.md; backend/tests/v4/test_governance_tools_v4.py; scri… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/dev/self-check.ps1` | LIVE | README.md; backend/tests/v4/test_deploy_stamp_v4.py | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/dev/self-check.sh` | LIVE | .github/workflows/ci-v4.yml; README.md; backend/tests/v4/test_deploy_stamp_v4.py | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/dev/start.sh` | LIVE | .github/workflows/ci-v4.yml; AGENTS.md; README.md; backend/tests/v4/test_deploy_stamp_v4.p… | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/e2e/v4_e2e_helpers.py` | LIVE |  | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/e2e/v4_real_kvm_suite.py` | LIVE |  | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/e2e/v4_seed_stack.py` | LIVE | scripts/e2e/v4_real_kvm_suite.py | 保留并纳入现行维护入口（KEEP_MAINTAINED） |
| `scripts/p0/agent_ctl.sh` | LEGACY_ACTIVE | scripts/ci/local.ps1 | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p0/guest_lifecycle.sh` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p0/isolated_tcg.sh` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p0/preflight_linux.sh` | LEGACY_ACTIVE | backend/tests/test_reproduction_gate.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p4/e2e_sandbox.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p4/reproduction_gate_evidence.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p4/tcg_platform.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p4/terminal_ws_evidence.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p5/deployment_evidence.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p6/browser_acceptance.py` | LEGACY_ACTIVE | scripts/p8/at08_native_fresh_guest.py; scripts/p8/at14_clean_guest_deploy.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p7/egress_check.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |
| `scripts/p7/local_validation.py` | LEGACY_ACTIVE | scripts/p8/acceptance_index.py | 原位保留标 LEGACY_ACTIVE（不删除） |

## 5. 引用扫描范围与盲区说明
- 引用搜索语料：`README.md`、`AGENTS.md`、`.github/`、`scripts/ci/`、`scripts/p8/`、`scripts/v3/`、`scripts/release/`、`scripts/dev/`、`scripts/e2e/`、`docker/`、`deploy/`、`backend/tests/`、`docs/v3/`、`specs/`（排除 `specs/governance/` 清单自身以防自证引用）。
- 通过 `subprocess`、字符串拼接或外部人类手册调用的脚本若未被上述文本命中会落入 `ARCHIVE`（原位保留，无文件丢失风险）；后续确认活跃可改回 `LEGACY_ACTIVE`。

# scripts/archive 索引（历史脚本原位保留清单与重放前提）

> 本目录索引由 `scripts/ci/governance_scan.py` 依据 ADR-0005 保守治理原则生成。
> 基线 commit：`2c919474e94effc8a49c517ef61be43366ca3d04`；扫描时间：`2026-12-28T08:24:49.096524Z`。

## 为什么归档脚本保留在原位（`scripts/p0`–`p7`、`scripts/v2`、`scripts/v3` 等）而不是物理移动到这里？

1. **零删除、防外链断裂**：脚本和文档 URL 一旦发表就可能被离线手册、历史验收报告或外部运维笔记引用；ADR-0005 明确允许“原位标 `ARCHIVE` 并带 `scripts/archive/README.md` 索引，不强制物理搬移”。
2. **零活引用证据已核验**：下表每个 `ARCHIVE` 项均经过仓库文本引用扫描（范围：`README.md`、`AGENTS.md`、`.github/`、现行 `scripts/ci`、`scripts/p8`、`scripts/v3`、`docker/`、`deploy/`、`backend/tests`、`docs/v3`、`specs/`），未发现活跃源码/测试/打包引用。
3. **不进离线运行包**：`scripts/p8/package_offline.py` 采用显式文件白名单（`docker/docker-compose.yml`、依赖锁文件、`deploy/host`、网关配置、`README.md`、部署/用户指南及构建二进制），**不会把 `scripts/p0..p7` 或历史实验脚本打入离线包**，原位保留不会污染交付运行环境。
4. **活跃入口原位保护**：`scripts/p8/package_offline.py`（离线打包命令）与 `scripts/v3/acceptance_index.py`（V3 26 PASS / 4 BLOCKED → 退出码 2）标为 `LIVE` / `LEGACY_ACTIVE`，绝不移动或修改退出语义。

## 重放前提与风险提示（重要）
- 历史脚本可能硬编码特定阶段的容器名（如旧的实验 VM/容器）、固定端口、WSL/绝对路径、历史管理员口令或 V2/V3 路由文案；**重放前必须阅读脚本源码并隔离到一次性测试环境**，严禁指向业务数据库或正在运行的用户栈（如 `vvpv3`）。
- 所有脚本对应的精确源码版本可通过基线 commit `git show <commit>:<path>` 追溯；当前工作区未改写其内容。
- 若未来某批次要物理迁入 `scripts/archive/<phase>/`，必须再次跑六类引用复核、迁移所有引用并小批次独立提交。

## ARCHIVE 原位保留清单（共 149 个）

### `scripts/p0/`（20 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p0/capacity_test.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/cleanup_agent.sh` | `p0` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/cleanup_all_domains.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/cpu_probe.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/create_guest.sh` | `p0` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/deploy_apps.sh` | `p0` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/diag_apt.sh` | `p0` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/fix_apt_mirror.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/install_docker_clean.sh` | `p0` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/install_docker_retry.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/install_docker_static.sh` | `p0` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/isolation_checks.sh` | `p0` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/kvm_lifecycle.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/network_isolation.sh` | `p0` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/node_probe.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/patch_isolation.sh` | `p0` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/rerun_isolation.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/tcg_inner.sh` | `p0` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/tcg_probe.sh` | `p0` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p0/verify_arm_probe.py` | `p0` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p1/`（1 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p1/reservation_sse_evidence.py` | `p1` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p2/`（1 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p2/collector_preview_evidence.py` | `p2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p3/`（2 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p3/knowledge_rules_evidence.py` | `p3` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p3/real_plan_evidence.py` | `p3` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p4/`（10 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p4/arm64_tcg_isolation_evidence.py` | `p4` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/arm64_tcg_lifecycle_evidence.py` | `p4` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/enable_agent_tcp.sh` | `p4` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/env_config_evidence.py` | `p4` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/image_backing_evidence.py` | `p4` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/node_state.sh` | `p4` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/reaper_auto_evidence.py` | `p4` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/reaper_reconcile_evidence.py` | `p4` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/relay_check.sh` | `p4` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p4/tcg_api_inner.py` | `p4` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p5/`（1 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p5/container_check_evidence.py` | `p5` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p6/`（2 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p6/knowledge_notes_evidence.py` | `p6` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p6/workbench_gateway_evidence.py` | `p6` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p7/`（10 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p7/backup_restore_drill.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/concurrency_capacity.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/isolation_evidence.py` | `p7` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/observability_evidence.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/recovery_checks.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/reliability_fault_injection.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/security_negative_evidence.py` | `p7` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/soak_evidence.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/supply_chain_evidence.py` | `p7` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p7/upgrade_rollback_evidence.py` | `p7` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/p8/`（2 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/p8/check_api_inventory.py` | `p8` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/p8/evidence_manifest.py` | `p8` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/v2/`（96 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/v2/browser_account_directory.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_admin.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_artifact_upload_recovery.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_asset_inventory.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_assets.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_automatic_checks.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_binding.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_clean_linux.py` | `v2` | Linux 绝对路径 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_collectors.py` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_compatibility_confirmation.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_compatibility_history.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_conditional_report.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_contract_versions.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_dashboard_states.py` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_deployment_live_output.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_deployment_search.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_egress_revocation.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_environment_profiles.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_evidence_views.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_guest.py` | `v2` | Linux 绝对路径、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_guest_file_workspace.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_guest_upload_resume.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_image.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_image_registration.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_initial_setup.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_interrupted_creation.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_interrupted_validation.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_job_center.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_knowledge_focus.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_knowledge_workspace.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_matrix_filters.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_node_admission.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_node_domain_drift.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_oci_analysis.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_password_change.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_precheck_evidence.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_preview_routes.py` | `v2` | Linux 绝对路径 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_product_history.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_profile_repair.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_read_tickets.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_recipe_drafts.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_recipe_execution.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_recipe_inputs.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_report_evidence.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_report_print.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_report_search.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_reproduction_revision.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_sandbox_creation_trace.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_sandbox_inventory.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_scheduled_reconciliation.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_snapshot_detail.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_snapshot_diff.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_task_continuity.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_tcg_image.py` | `v2` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_terminal_controls.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_transfer.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_transfer_cancellation.py` | `v2` | Linux 绝对路径 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_validation.py` | `v2` | Linux 绝对路径 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_validation_concurrency.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_validation_context.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_validation_filters.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_visual_density.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/browser_workbench.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/cpu_baselines.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/guest_egress_matrix.py` | `v2` | Windows 绝对盘符、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/guest_profile.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/guest_transfer.py` | `v2` | Linux 绝对路径 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/image_probe_invalidation.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/interrupted_creation_ttl.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/kvm_soak.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/managed_deployment.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/noble_guest_dependencies.py` | `v2` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/offline_guest_packages.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/plan-node-lab.ps1` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/planned_guest_profile.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/preview_expiry.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/project_policy_matrix.py` | `v2` | Linux 绝对路径 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/recovery-lab.ps1` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/recovery_cleanup.py` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/recovery_enospc.py` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/recovery_faults.py` | `v2` | Windows 绝对盘符、Linux 绝对路径、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/recovery_ssh.py` | `v2` | Linux 绝对路径、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/release_inventory.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/release_license_evidence.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/report_archive_audit.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/rocky_guest.py` | `v2` | Windows 绝对盘符 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/rocky_offline_package.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/template_report_regression.py` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/transfer_resource_peaks.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/upload-lab.ps1` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/upload_expiry.py` | `v2` | docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/upload_reliability.py` | `v2` | Windows 绝对盘符、固定本机端口、docker exec 指定容器 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/validation_recovery.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/verify_frontend_release.py` | `v2` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/windows_save_dialog.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |
| `scripts/v2/workflow_evidence.py` | `v2` | 未见明显硬编码盘符/固定端口（仍需核查参数） | 低（源码引用）/ 中（脚本内可能含历史机器路径、固定端口或一次性容器名） | `2c919474e94e` |

### `scripts/v3/`（4 个）

| 原路径 | 来源轮次/目录 | 是否绝对路径/特定机器绑定（快速文本提示） | 重放前提与风险 | 索引 commit |
|---|---|---|---|---|
| `scripts/v3/browser_authenticated_access.py` | `v3` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（可能依赖历史硬编码端口与容器名） | `2c919474e94e` |
| `scripts/v3/browser_docker_bundle.py` | `v3` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（可能依赖历史硬编码端口与容器名） | `2c919474e94e` |
| `scripts/v3/browser_manual_replay.py` | `v3` | Windows 绝对盘符、Linux 绝对路径、固定本机端口 | 低（源码引用）/ 中（可能依赖历史硬编码端口与容器名） | `2c919474e94e` |
| `scripts/v3/browser_native_script.py` | `v3` | Windows 绝对盘符、固定本机端口 | 低（源码引用）/ 中（可能依赖历史硬编码端口与容器名） | `2c919474e94e` |

## 原位保留的 LEGACY_ACTIVE / LIVE 历史脚本（不归档、索引备查）

- `scripts/p8/package_offline.py`：`LIVE`，离线打包入口（README 命令 `python scripts/p8/package_offline.py`）。
- `scripts/v3/acceptance_index.py`：`LEGACY_ACTIVE`，V3 验收索引，如实返回退出码 2。
- 其余被测试、CI、部署或 V3 文档引用的历史脚本：详见 `specs/governance/scripts-inventory.csv` 中 `category=LEGACY_ACTIVE` 行。

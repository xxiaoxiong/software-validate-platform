# 验证证据索引

> 状态口径：`PASS / FAIL / BLOCKED / IN_PROGRESS / TODO`。未真实运行的项不得标 PASS。
> 证据目录：`artifacts/test-evidence/<run-id>/`。本仓库为本地工程目录（无 `.git`），
> 代码提交号不可用，证据以“运行时间 + 脚本路径 + 命令 + 结果文件”定位。

## 1. 规范

- 每个证据目录至少包含：`result.json`（或等价结论文件）、`timeline.log`（执行时间线）、原始响应 JSON/截图。
- 结论文件必须给出逐项 checks、`summary.passed/total`、`status`，并保留失败与跳过项。
- 命令均在仓库根目录或 `backend/` 下执行；Windows 下后端命令为：
  `cd backend; $env:PYTHONPATH="."; ..\.venv\Scripts\python.exe <script>`。
- 测试机统一为：Windows 11 26100 开发机 + Docker Desktop/WSL2（嵌套虚拟化）+ `vvp-lab-node` 容器；
  节点 libvirt 8.0.0 / QEMU 6.2.0，KVM 可用，tcg 支持 amd64/arm64。

### 1.1 Linux 侧一致性（与目标服务器同源）

- 命令：`python scripts/ci/linux_check.py`；在交付镜像 `vvp/platform-backend:1.0.0`（Python 3.12.16）内、
  对 PostgreSQL 16 `vvp_test` 库运行同一套测试与 lint（仓库只读挂载）。
- 结果：pytest **60 passed**、ruff 0.8.4 `All checks passed`；内核 `6.6.87.2-microsoft-standard-WSL2`。
- 证据：`linux-ci-parity/{result.json,env.txt,pytest.log,ruff.log}`。
- 边界：镜像不含 Go/Node；Go 二进制由 CI 以 `GOOS=linux` 交叉编译，前端构建与平台无关。

## 2. 阶段任务索引

| 任务 | 结论 | 证据目录 | 关键实测值 |
|---|---|---|---|
| P0-01 环境预检 | PASS | `p0-probe/`、`p0-collector/` | KVM ioctl API 12；节点能力由 Agent `/v1/node` 实测 |
| P0-02 KVM Guest 生命周期（v3） | PASS | `p0-02-kvm-v3/` | 16s 获 IP、32s SSH、优雅关机/重启/删除，overlay 与网络清理 |
| P0-03 CPU v2 基线探针 | PASS | `p0-03-kvm-v2/` | avx2/fma SIGILL；aes 未声明可执行；avx512f 不可用 |
| P0-04 ARM64 TCG Guest | PASS | `p0-04-arm64-tcg/` | 90s 获 IP、154s SSH、91 facts、asimd/aes 探针、反汇编核对 |
| P0-05 Guest 内 Docker/原生部署 | PASS | `p0-05-deploy/` | nginx 原生 200；离线 docker load + nginx 容器 200 |
| P0-06 网络隔离与预览 | PASS | `p0-06-isolation/`、`p4-tcg-arm64/` | 出站/宿主管理端口/跨 Guest 阻断；relay 经节点 eth0 返回页面；**平台级 TCG 19/19**（vvpnet3、无宿主挂载、2vCPU/2GiB、跨 KVM Guest 阻断） |
| P0-07 troubleshoot 复用评估 | PASS | `docs/POC.md`、`docs/ADR.md` | 许可证 Apache-2.0；结论不引入为运行时依赖 |
| P0-08 发行版初始化差异 | PASS | `p0-08-ubuntu2204/`、`p0-08-ubuntu2404/` | 22.04/5.15 与 24.04/6.8 初始化差异 |
| P0-09 容量实测 | PASS | `p0-09-capacity/` | 3 并发各 21/22/22s；内存 +1485MiB；第 4 个 `CAPACITY_EXCEEDED` |
| P1-06 预留并发 / P1-07 SSE | PASS | `p1-06-reserve-sse/` | 2 成功 / 2 拒绝；预留 4vCPU/6000MiB；SSE seq 单调 |
| P2-02 采集器脱敏预览 | PASS | `p2-02-preview/` | 6/6；不输出事实值、无敏感标记、不落盘、普通采集正常 |
| P3-05/P3-07 能力与计划 | PASS | `p3-05-plan/` | v3 计划精确；v4 请求被降级阻断 |
| P3-08 组合规则知识库 | PASS | `p3-08-knowledge/` | 7/7；真实 nginx docker 制品 7 条 KB 规则求值，amd PASS / arm BLOCKED，kb_version 1.0 |
| P4-07 复现门禁 | PASS | `p4-07-gate/` | DEGRADED / BLOCKED / VERIFIED / ARCH_MISMATCH 409 |
| P4-09 终端 WebSocket | PASS | `p4-09-terminal-ws/` | Guest 内回显、close=1000、错误令牌握手 403 |
| P4-10 回收与对账 | PASS | `p4-10-reaper/`、`p4-reaper-auto/` | 到期回收释放域/overlay/端口/预留；外部删除识别 missing 并置 ERROR；**Worker 周期回收**（advisory lock）自动清理 `ERROR+PENDING` 并释放预留 6/6 |
| P4-03 镜像导入与 backing chain | PASS | `p4-03-image/` | 7/7；非法路径 400、外部 backing/symlink 任务 FAILED、Agent 升级后正常创建 |
| P4 E2E 沙箱 | PASS | `p4-e2e/` | 文件 200/403、终端 201、快照 200、删除 DELETED |
| AT-05 平台级 ARM64 TCG | PASS | `p4-tcg-arm64/`、`p4-tcg-lifecycle/` | 19/19：未验证镜像 409、`virt-6.2`+`qemu-system-aarch64`、无宿主挂载、2vCPU/2097152KiB、出站/宿主管理端口/跨 KVM Guest 全阻断、清理 DONE；**生命周期 7/7**：stop 64.4s、start 185.0s、reset 128.8s（均超旧 30s 上限）、删除 1.6s |
| P5 部署执行 | PASS | `p5-deployment/`（result.json 9/9）、`p5-05-container/` | native 5/5 检查 PASS、docker 4/4 PASS、容器状态/重启次数 4/4 PASS、CHECKS_FAILED/FAILED 定位；`p5-deployment-2/` 为修复前同一脚本的**失败留存**（4 次运行均 FAILED、报告 500，`passed=false`），不作为通过证据，修复 5 项缺陷后由 `p5-deployment/` 复跑通过 |
| P6 工作台 UI | PASS | `p6-workbench-ui/` | 9 页浏览器实测，无白屏/未捕获异常，9 张截图 |
| P6-12 常见问题与修复方案 | PASS | `p6-12-knowledge/` | 8/8；真实报告关联、标签/文本/报告反查、更新可检索、审计、浏览器页面实测 |
| P6 预览网关 | PASS | `p6-workbench-gateway/` | `/p/<token>/` 200、错误令牌 403、撤销 403 |
| P1-01 统一检查链路 | PASS | `p1-01-ci/`、`linux-ci-parity/` | Windows：ruff 0 问题、pytest 60 passed、collector/host-agent go vet+build、vite build，`ALL CHECKS PASSED`；Linux 容器：pytest 60 passed + ruff 通过（覆盖 `scripts/` 全目录） |
| P7-01 安全负向 | PASS | `p7-01-security/` | 94 项越权/IDOR/路径/注入/上传负向检查 |
| P7-02 隔离与最小权限 | PASS | `p7-02-isolation/`、`p4-tcg-arm64/` | 49/49；Guest 无宿主挂载/无 /dev/kvm；Agent CAP_NET_ADMIN；TCG 条款见 `p4-tcg-arm64/` 19/19 |
| P7-03 可靠性故障注入 | PASS | `p7-03-reliability/` | 42/42；Worker kill、Agent 重启、DB 停机、取消、磁盘超限 |
| P7-04 资源与并发 | PASS | `p7-04-concurrency/` | 1/2/4 并发耗时与内存峰值；第 5 个 2vCPU 配额拒绝；磁盘低水位指标与告警日志 |
| P7-05 可观测性 | PASS | `p7-05-observability/` | 17/17；14 指标族、trace_id、job 日志、失败指标 13→14；一次性 Worker（`--once`）退出注销心跳，`vvp_worker_up` 不再残留已退出 worker（单测 + 实机复核） |
| P7-06 部署包 | PASS | `p7-06-deploy/`、`at14-clean-guest/`、`p7-06-compose-windows/` | compose config、缺密钥失败、preflight 实跑；离线部署/备份恢复在干净 Guest 实跑；Windows Compose 交叉验证（网关 `/api/` 200、容器内经 API 导入报告 201/64 事实） |
| P7-07 备份与升级 | PASS | `p7-07-backup/`、`p7-07-upgrade-rollback/` | pg_dump/restore、9 表行数一致、downgrade/upgrade 往返、制品哈希抽样；**升级/回滚演练 14/14**：停 Worker（RUNNING/CLAIMED=0）→ 备份 360 项 → tag 1.0.1 → migrate+替换（21.0s）→ 数据与 head 保持 → 升级后写入成功 → 回滚恢复备份、回退 1.0.0（36.9s）、升级后数据消失、alembic 一致 |
| P7-08 测试与构建产物 | PASS | `p7-08-supply-chain/` | 10/10；requirements 固定 18 项；许可证 0 强 copyleft；产物 12 文件 |
| P7 稳定性观测（soak） | PASS | `p7-soak/` | 37 样本 / 9.5 分钟：healthz+readyz+projects+execution-nodes 全 200、p95 <2s、队列 0、DB 池 <20、存储充足、worker-a/b 心跳新鲜、3 个容器重启 0；≥24h 观测需在目标 Linux 用同脚本（`VVP_SOAK_SECONDS=86400`） |
| P8 验收核心 | PASS | `p8-acceptance/` | 10/10；两份真实报告导入、差异、ELF 分析、三组兼容性 |
| P8 验收补充 | PASS | `p8-acceptance/`（extras） | 8/8；缺事实 UNVERIFIED、报告下载哈希、模板重建、重复验证 |
| P8 AT-08 干净 Guest | PASS | `p8-at08-fresh-guest/` | 5/5；sandbox 88 与 docker sandbox 26 不同，native 部署 5 项检查 PASS |
| P8 AT-14 干净 Guest 平台部署 | PASS | `at14-clean-guest/` | 25/25；sandbox 117 新建 Ubuntu 22.04.5（无 Docker）→ 离线 bundle+镜像 → compose 5 服务 → 健康/直连登录/网关 `/api/` 转发/迁移/镜像依赖/备份恢复/**容器日志轮转**/**非默认端口部署**/**宿主重启恢复**/真实浏览器 Web E2E；`offline-deploy.sh` 幂等重跑亦通过 |
| P8 AT-14 第二宿主发行版 | PASS | `at14-ubuntu2404/` | 25/25；sandbox 116 新建 Ubuntu 24.04.5（内核 6.8.0-147，无 Docker，与 22.04 不同镜像）→ 同一离线 bundle/镜像 → 全部检查 PASS（含备份恢复、日志轮转、非默认端口、宿主重启恢复与真实浏览器 Web E2E）；镜像入库前先在节点实机启动/SSH/采集（98 facts）取证，见 `image-verify/` |
| P8 AT-14 附：Host Agent 原生安装 | PASS（运行态受限于 Guest 无 KVM） | `at14-agent-install/` | 24/24；在干净 Ubuntu 24.04 Guest 上真实执行 `install-agent.sh`：二进制/单元落地、`/etc/vvp` 0700、token 0600、TCP drop-in、`enabled`；Guest 无 `/dev/kvm` 时单元按 `ConditionPathExists` 不启动，脚本现在明确输出缺 KVM 原因（此前用 `VVP_AGENT_SOCKET` 作 `--help` 判据，在任何真实主机都会直接失败，已修复）。Agent 运行期能力（Socket/TCP/Bearer/沙箱编排）见 `p7-02-isolation/` 的 49 项检查 |

## 3. P8 端到端验收索引

统一索引文件：[acceptance-index.json](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p8-acceptance/acceptance-index.json)，
由 `scripts/p8/acceptance_index.py` 生成（逐条读取证据文件并断言内容）。

| 验收项 | 状态 | 主要证据 |
|---|---|---|
| AT-01 采集/导入/差异 | PASS | `p0-collector/report-amd64.json`、`p8-acceptance/{snapshots,diff}.json` |
| AT-02 制品识别/契约/预检 | PASS | `p8-acceptance/{artifacts,compatibility}.json` |
| AT-03 架构冲突/事实缺失 | PASS | `p8-acceptance/compatibility.json`、`missing-fact.json` |
| AT-04 x86 同架构 CPU 差异 | PASS | `p0-02-kvm-v3/`、`p0-03-kvm-v2/` |
| AT-05 ARM64 TCG Guest | PASS | `p0-04-arm64-tcg/`、`p4-tcg-arm64/result.json`（平台级 19/19）、`p4-tcg-lifecycle/result.json`（生命周期 7/7） |
| AT-06 环境复核与差异阻断 | PASS | `p4-07-gate/result.json` |
| AT-07 Docker Compose 部署 | PASS | `p5-deployment/docker-ok-run.json` |
| AT-08 原生部署（干净 Guest） | PASS | `p8-at08-fresh-guest/` |
| AT-09 失败路径 | PASS | `p5-deployment/native-{exit,bad-check}-run.json` |
| AT-10 文件/终端/预览/人工验收门禁 | PASS（人工验收待业务方） | `p4-e2e/`、`p4-09-terminal-ws/`、`p6-workbench-gateway/`、`p8-acceptance/report-detail.json` |
| AT-11 报告/模板/重复验证 | PASS | `p8-acceptance/{report-download.json,template-rebuild.json,repeat-validation.json}` |
| AT-12 Worker 恢复/取消/磁盘/清理 | PASS | `p7-03-reliability/result.json` |
| AT-13 隔离/越权/SSRF/注入 | PASS | `p7-01-security/result.json`、`p0-06-isolation/` |
| AT-14 干净 Linux Host 部署 | PASS（限制：虚拟化 Guest） | `at14-clean-guest/`（Ubuntu 22.04.5，25/25）、`at14-ubuntu2404/`（Ubuntu 24.04.5，25/25）：两个不同宿主发行版各新建干净 KVM Guest 按 README 离线部署，含备份恢复、日志轮转、非默认端口、宿主重启恢复与浏览器 Web E2E |

## 4. 复跑命令

```powershell
# 后端依赖与单测
cd backend
$env:PYTHONPATH="."
..\.venv\Scripts\python.exe -m pytest -q

# 平台进程（示例：本机联调）
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
..\.venv\Scripts\python.exe -m app.worker worker-a

# P7/P8 证据
..\.venv\Scripts\python.exe ..\scripts\p7\observability_evidence.py
..\.venv\Scripts\python.exe ..\scripts\p7\reliability_fault_injection.py
..\.venv\Scripts\python.exe ..\scripts\p8\acceptance_core.py
..\.venv\Scripts\python.exe ..\scripts\p8\acceptance_extras.py
..\.venv\Scripts\python.exe ..\scripts\p8\at08_native_fresh_guest.py
..\.venv\Scripts\python.exe ..\scripts\p8\at14_clean_guest_deploy.py
..\.venv\Scripts\python.exe ..\scripts\p8\acceptance_index.py

# 平台级 ARM64 TCG（AT-05 补充：隔离与资源限制）
..\.venv\Scripts\python.exe ..\scripts\p4\arm64_tcg_isolation_evidence.py

# 平台级 ARM64 TCG 生命周期（AT-05 补充：stop/start/reset/delete）
..\.venv\Scripts\python.exe ..\scripts\p4\arm64_tcg_lifecycle_evidence.py

# Worker 周期回收（失败沙箱自动释放预留）
..\.venv\Scripts\python.exe ..\scripts\p4\reaper_auto_evidence.py

# P7-07 升级/回滚演练（独立 Compose 栈，镜像 tag 切换 + 备份恢复）
..\.venv\Scripts\python.exe ..\scripts\p7\upgrade_rollback_evidence.py

# P7 稳定性观测（默认 10 分钟；目标服务器用 VVP_SOAK_SECONDS=86400 跑 24h）
..\.venv\Scripts\python.exe ..\scripts\p7\soak_evidence.py
```

> `arm64_tcg_isolation_evidence.py` 首次运行会登记 arm64 云镜像（未验证时先断言 409）、创建 `tcg` 模板，
> 随后真实创建 `qemu-system-aarch64` 沙箱并从 libvirt/Guest 两侧取证（约 3 分钟建域）；同时创建一个 KVM 对端沙箱
> 验证跨 Guest 阻断，结束后自动删除两者。要求节点能力含 `tcg_arches=arm64` 与 `arm64_firmware`。

> `at14_clean_guest_deploy.py` 会新建一个干净 KVM Guest、上传 `artifacts/offline/` 下的 bundle 与镜像 tar、
> 在 Guest 内安装 Docker 并 `docker compose up`，验证完成后自动删除 Guest；需要 API、Worker 与执行节点在线。
> 设置 `AT14_WEB=1` 时脚本会在备份/恢复后打开 SSH 隧道（127.0.0.1:18088 → Guest:8088），
> 等待人工/浏览器完成真实登录并把结论写入 `web-e2e-result.json`（缺该文件会超时判 FAIL，不会默认通过）。
> 切换到其它已登记发行版：`$env:VVP_TEMPLATE_ID=19; $env:AT14_EXPECT_OS="Ubuntu 24.04";
> $env:AT14_WEB_PORT=18089; ..\.venv\Scripts\python.exe ..\scripts\p8\at14_clean_guest_deploy.py ..\artifacts\test-evidence\at14-ubuntu2404`
> （镜像须先在节点实机启动/SSH/采集，再由 `POST /projects/{id}/os-images/{image_id}/verify` 标记验证后方可用于模板）。
> 脚本默认执行 `host_reboot_recovery`：最后阶段重启 Guest，验证 docker.service 处于 enabled/active、4 个容器按
> `restart: unless-stopped` 自动恢复、数据卷保留、healthz 与网关仍可用、alembic 仍在 head；`AT14_RESTART=0` 可跳过，
> 但 `acceptance_index.py` 要求该检查存在且通过。
> 默认还执行 `alternate_ports`：用 `VVP_API_PORT=18000 VVP_GATEWAY_PORT=9088 VVP_PG_PORT=55433` 重新 `up -d`，
> 验证健康/就绪/网关页面/网关 `/api/` 登录/数据库端口全部生效后，再 `down` + 默认端口 `up` 还原；
> `AT14_ALT_PORTS=0` 可跳过（同样被索引要求）。另有 `container_log_rotation` 用 `docker inspect` 实测
> json-file 的 `max-size:50m/max-file:5` 生效在 4 个常驻容器上。

## 5. 限制与未覆盖

1. AT-14：在新建干净 KVM Guest（Ubuntu 22.04.5 与 24.04.5、均无 Docker）内按 README 离线部署平台并通过 25/25 检查
   （`at14-clean-guest/`、`at14-ubuntu2404/`，含真实浏览器登录工作台、备份/恢复、非默认端口与**一次宿主重启恢复**）；但 Guest 为虚拟化实例（宿主 WSL2 嵌套 KVM），
   物理 Linux 服务器/客户硬件、在线拉取与长期运行稳定性仍需在目标环境复核。
2. 人工验收：无真实业务方验收记录，报告 verdict 固定 `INCOMPLETE`。
3. 制品：AT-07/AT-08 使用样例制品（nginx 镜像、演示脚本），不是公司真实交付包。
4. 环境：全部虚拟化证据来自 WSL2 嵌套 KVM/TCG，不冒充独立物理服务器。
5. 证据仓库无代码提交号（非 git 目录），以运行时间与脚本/结果文件定位。

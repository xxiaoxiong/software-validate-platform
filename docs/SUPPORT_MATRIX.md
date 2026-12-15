# 支持矩阵（仅记录已实测组合）

> 规则：未实测的组合一律不写入“支持”行。本文件只描述已经跑过、且有证据文件的组合；
> 样例制品与样例环境通过，不代表客户真实麒麟/统信/openEuler 环境通过。
> 证据目录统一位于 `artifacts/test-evidence/`，索引见 [TEST_EVIDENCE.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/TEST_EVIDENCE.md)。

## 1. 试验环境事实

| 项目 | 实际值 | 来源 |
|---|---|---|
| 开发机 | Windows 11 26100，i9-12900H（20 逻辑核），31.7GiB | PROGRESS 环境表 |
| 虚拟化宿主 | Docker Desktop 27.5.1，内核 6.6.87.2-microsoft-standard-WSL2（x86_64），**嵌套虚拟化** | 节点能力 `kernel/nested_kvm` |
| 执行节点容器 | `vvp/lab-node:1.0`（Ubuntu 22.04 + libvirt + QEMU + systemd，`--privileged --device /dev/kvm`） | `p7-02-isolation/environment.json` |
| libvirt / QEMU | libvirt 8.0.0 / QEMU 6.2.0 | `p3-05-plan/node-sync.json` |
| 节点资源上限 | 8 vCPU / 8192 MiB / 6 域 / 磁盘 60GiB，relay 端口 22000–22199 | 同上（`limits`） |
| 允许镜像 | ubuntu-22.04 amd64/arm64、ubuntu-24.04 amd64、内部 relay overlay | 同上（`allowed_images`） |
| 允许 CPU 基线 | x86-64-v2、x86-64-v3（v4 不可用） | 同上（`cpu_baselines_supported`） |

## 2. 已验证组合

| # | Host arch | 目标 arch | CPU model / 基线 | 目标 OS / 完整 kernel | 后端 | QEMU / libvirt | 部署方式 | 功能检查 | 实机 | 结果 | 证据 | 限制 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | x86_64 | x86_64 | `kvm64` custom + require v3 特性（avx2/fma/bmi2…），disable avx512 | Ubuntu 22.04 / `5.15.0-208-generic` | KVM | QEMU 6.2.0 / libvirt 8.0.0 | Docker Compose + Native | Guest 创建/SSH、九域采集、隔离网络、文件/终端、docker compose 部署、native systemd 部署、自动检查、漂移复核 | 是（WSL2 嵌套 KVM） | PASS | `p0-02-kvm-v3/`、`p0-06-isolation/`、`p4-e2e/`、`p5-deployment/`、`p8-at08-fresh-guest/` | 宿主为 WSL2 嵌套虚拟化，非独立物理服务器；不用于性能结论 |
| 2 | x86_64 | x86_64 | `kvm64` custom + require v2 特性（无 avx2/fma/bmi2/aes） | Ubuntu 22.04 / `5.15.0-208-generic` | KVM | QEMU 6.2.0 / libvirt 8.0.0 | Native（指令探针） | 指令探针：avx2/fma SIGILL；`aes` 未声明但可执行；可见 flag ≠ 禁止 | 是 | PASS（差异符合预期） | `p0-03-kvm-v2/` | 仅验证 CPU 特性差异，不做完整部署 |
| 3 | x86_64 | aarch64 | `cortex-a72`（TCG） | Ubuntu 22.04 / `5.15.0-208-generic` | TCG（`qemu-system-aarch64`） | QEMU 6.2.0 / libvirt 8.0.0 | Native（arm64 采集器 + 指令探针） | aarch64 Guest 启动、SSH、91 facts 采集、asimd/aes 探针、反汇编核对 | 是（TCG 软件模拟） | PASS（功能验证） | `p0-04-arm64-tcg/` | 无硬件加速；未验证 Docker-on-arm64；不代表性能与实机认证 |
| 4 | x86_64 | x86_64 | 默认（kvm64） | Ubuntu 24.04 / `6.8.0-147-generic` | KVM | QEMU 6.2.0 / libvirt 8.0.0 | Native | 发行版初始化差异（cloud-init、包管理、内核）与采集 | 是 | PASS | `p0-08-ubuntu2404/` | 仅初始化与采集，未做 docker 部署 |
| 5 | x86_64 | x86_64 | 请求 x86-64-v4 | Ubuntu 22.04 | KVM | QEMU 6.2.0 / libvirt 8.0.0 | — | 能力校验 | 是 | BLOCKED（节点不支持 v4，计划被降级并阻断精确结论） | `p3-05-plan/plan-v4.json`、`result.json` | 硬件/宿主不支持 v4，无法验证 |
| 6 | x86_64 | aarch64 | 请求 x86_64 镜像 | — | — | — | — | 架构不符拦截 | 是 | PASS（409 `ARCH_MISMATCH`） | `p4-07-gate/arch-create-response.json` | 仅验证拦截，无实际 Guest |
| 7 | x86_64（Guest 内） | x86_64 | Guest 默认（KVM Guest 内不再起虚拟化） | Ubuntu 22.04 / `5.15.0-208-generic`（新建干净 Guest，无 Docker） | KVM（平台自身部署在 Guest 内） | 平台容器：Docker 27.5.1 + compose 2.32.4 | 离线 bundle + 离线镜像 + Compose（postgres/migrate/backend/worker/gateway） | healthz/readyz/OpenAPI/直连登录/网关页面与 `/api/` 转发/metrics/容器状态与重启次数/迁移版本/镜像依赖/备份恢复/非默认端口部署/日志轮转 50m×5/宿主重启恢复（systemd enable、容器自动拉起、数据保留）/真实浏览器登录工作台 | 是（Guest 为 WSL2 嵌套 KVM） | PASS（25/25） | `at14-clean-guest/` | 虚拟化 Guest，非物理服务器；离线镜像，未验证在线拉取与长期运行 |
| 8 | x86_64（Guest 内） | x86_64 | Guest 默认 | Ubuntu 24.04.5 / `6.8.0-147-generic`（新建干净 Guest，无 Docker） | KVM（平台自身部署在 Guest 内） | 平台容器：Docker 27.5.1 + compose 2.32.4 | 离线 bundle + 离线镜像 + Compose（同 #7） | 同 #7 全部 25 项（另一发行版/内核/Python 3.12）；沙箱 id 116 与 #7 的 117 不同 | 是（Guest 为 WSL2 嵌套 KVM） | PASS（25/25） | `at14-ubuntu2404/`（镜像入库前实机验证见 `at14-ubuntu2404/image-verify/`） | 虚拟化 Guest，非物理服务器；同为离线镜像部署 |
| 9 | x86_64 | aarch64 | `cortex-a72`（Agent 默认，`cpu.mode=model`） | Ubuntu 22.04.5 arm64 cloud image / `5.15.0-208-generic` | TCG（`virt-6.2`、`qemu-system-aarch64`、UEFI） | 平台链路：API → Job/Worker → Host Agent → libvirt | 沙箱创建 / stop / start / reset / 删除（未做应用部署） | 未验证镜像 409；域 XML 2vCPU/2097152KiB/独立 `vvpnet3`/无宿主挂载；Guest `uname -m=aarch64`、无 `/dev/kvm`；出站/宿主管理端口/跨 KVM Guest 全阻断；完整生命周期 stop 64.4s、start 185.0s、reset 128.8s、删除后域释放 | 是（WSL2 嵌套虚拟化上的 TCG） | PASS（隔离/资源 19/19 + 生命周期 7/7） | `p4-tcg-arm64/`、`p4-tcg-lifecycle/` | 功能验证，非性能/硬件认证；TCG 仅用于可信企业制品，不承诺通用安全隔离 |

附加实测（不计入运行态支持行）：`infra/host/install-agent.sh` 在干净 Ubuntu 24.04.5 Guest（sandbox 123）
安装落地 24/24（`at14-agent-install/`）；该 Guest 无 `/dev/kvm`，Agent 运行态（Socket/TCP/Bearer/建域/SSH/采集）
由 `p7-02-isolation/`（49/49，真实 KVM）覆盖。

## 3. 明确未覆盖（不得当作已支持）

- 客户真实发行版：麒麟、统信 UOS、openEuler、RHEL/CentOS Stream（仅用 CentOS 目标快照验证过 BLOCKED 拦截，未运行真实 Guest）。
- aarch64 上的 KVM 加速（当前只有 TCG 软件模拟）。
- x86-64-v4 / AVX-512 实际执行（宿主不可用，仅验证了“不可用即阻断”）。
- arm64 Guest 内 Docker 部署、GPU/NPU、物理设备直通、固件与安全启动。
- 独立物理 Linux 服务器上的平台部署：AT-14 已在**新建干净 KVM Guest**（Ubuntu 22.04.5 与 24.04.5 两个发行版）上按 README 离线部署通过
  （各 25/25，见 `at14-clean-guest/`、`at14-ubuntu2404/`），但物理机/客户硬件与长期运行稳定性仍需在目标环境复核。
- 公司真实 Docker/原生交付包与真实客户人工验收（当前使用样例制品，最终状态为“工程闭环已验证（样例），真实业务验收待完成”）。

## 4. 结论口径

- 兼容性结论分为 `PASS / PASS_WITH_RISK / UNVERIFIED / BLOCKED`，仅代表 L1 静态预检，不等于部署通过。
- Guest 复现门禁分为 `VERIFIED / DEGRADED / BLOCKED / UNVERIFIED`，关键差异（如 `os.id`）直接阻断。
- 报告最终结论 `PASS_IN_SCOPE / CONDITIONAL / FAILED / INCOMPLETE`：无人工验收记录时固定 `INCOMPLETE`。
- CPU 可见 flag 与指令实际可执行性分别记录：隐藏 flag 不等于指令被禁止，必须以探针结果为准。

# POC：核心技术可行性预研报告（P0）

> 对应任务书 P0-01 ～ P0-09。所有结论只基于实际执行过的命令与保存的证据文件。
> 状态用词：`PASS / FAIL / BLOCKED / IN_PROGRESS / TODO`。未运行的项不得写 PASS。
> 证据根目录：`artifacts/test-evidence/`，每项证据含 `timeline.log`（真实时间戳）。

## 1. 环境与执行节点（P0-01）

| 项 | 实测值 | 判定 |
|---|---|---|
| 开发机 | Windows 11 26100，i9-12900H，20 逻辑核，31.7 GiB | PASS |
| 容器运行时 | Docker Desktop 27.5.1，Linux 内核 `6.6.87.2-microsoft-standard-WSL2` x86_64 | PASS |
| 虚拟化 | WSL2 已嵌套虚拟化，容器内 `/dev/kvm` 可用（`kvm_intel`，`nested=Y`） | PASS（受限环境） |
| 执行节点 | 容器 `vvp/lab-node:1.0`（Ubuntu 22.04 + systemd + libvirt 8.0.0 + QEMU 6.2.0） | PASS |
| Host Agent | `vvp-host-agent-linux-amd64`（Go，静态编译，仅 Unix Socket 类型化接口） | PASS |
| 镜像 | Ubuntu 22.04 cloudimg amd64 / arm64，Ubuntu 24.04 amd64（`artifacts/images/`） | PASS |
| 独立 Linux 服务器 | 未提供 | BLOCKED |
| KVM 嵌套性能 | WSL2 嵌套虚拟化的 CPU 性能不代表物理机，仅用于功能验证 | 限制已记录 |

预检脚本：[preflight_linux.sh](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p0/preflight_linux.sh)、[node_probe.sh](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p0/node_probe.sh)。

**为什么用容器承载执行节点**：任务书要求真实 Linux 内核 + libvirt + `/dev/kvm`。本机无独立 Linux 服务器，WSL2 发行版直连不稳定（`Wsl/Service/HCS_E_CONNECTION_TIMEOUT`），因此使用特权 Linux 容器承载 cabinet：
- 容器内是真实 Linux 内核与真实 libvirt/QEMU，不是用户态模拟；
- 通过 `--device /dev/kvm --privileged` 暴露硬件虚拟化；
- 证据中明确标注“WSL2 嵌套虚拟化”，不据此出具性能或硬件认证结论。

## 2. P0-02 KVM Guest 生命周期（PASS）

执行脚本：[guest_lifecycle.sh](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p0/guest_lifecycle.sh)（创建 → SSH → 采集/探针 → 优雅关机 → 重启 → 删除）。
证据：[artifacts/test-evidence/p0-02-kvm-v3](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-02-kvm-v3)。

实测时间线（`timeline.log`）：

| 阶段 | 时间 | 累计 |
|---|---|---|
| 提交创建（define + start + 等 DHCP） | 07:30:08 → 07:30:24 | 16 s |
| SSH 可用（cloud-init 完成） | 07:30:40 | 32 s |
| 采集 + 探针 + SFTP 回传 | 07:30:42 → 07:30:43 | 35 s |
| 优雅关机（ACPI shutdown 生效） | 07:30:43 → 07:31:04 | — |
| 重新启动 + 重新取 IP | 07:31:05 | — |
| 删除（destroy + undefine + overlay/seed/网络清理） | 07:31:06 | — |

Guest 实测（`guest-facts.txt`）：
- `uname -a`：`Linux sbx-0001 5.15.0-208-generic #218-Ubuntu SMP x86_64`
- `PRETTY_NAME="Ubuntu 22.04.5 LTS"`
- `nproc` = 2，内存 1963 MiB 可用 1625 MiB
- `/dev/vda1 20G`（overlay 已扩容），`vdb` 为 cloud-init seed（`DataSourceNoCloud [seed=/dev/vdb]`）
- CPU：`Common KVM processor`，基线 flags 见 P0-03

产物证据：
- domain XML：[domain-dumpxml.xml](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-02-kvm-v3/domain-dumpxml.xml)
- overlay 链：[overlay-info.txt](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-02-kvm-v3/overlay-info.txt)（`backing file: ubuntu-22.04-server-cloudimg-amd64.img`）
- 删除后校验：`domain-list-after-delete.txt`、`network-list-after-delete.txt`、`images-dir-after-delete.txt`

关键实现约束（已在代码中强制）：
- 调用方只能提交镜像**文件名**、CPU 基线名、端口池内端口；不存在“任意路径/任意 XML/任意命令”的参数面。
- 每个沙箱独立 overlay（`qemu-img create -b base -F qcow2 <name>-overlay.qcow2 <N>G`），基础镜像只读。
- cloud-init 由 Agent 依据类型化参数渲染 user-data（仅 SSH 公钥、固定 runcmd），调用方无法注入脚本。

## 3. P0-03 两种 CPU 能力配置 + 指令探针（PASS）

两套配置在同一 Host 上以不同 CPU feature 生成，Guest 内实测“可见能力 vs 实际执行”：

| 探针 | 指令 | x86-64-v3 `advertised` | x86-64-v3 `executed` | x86-64-v2 `advertised` | x86-64-v2 `executed` |
|---|---|---|---|---|---|
| sse2 | `movdqa` | true | true | true | true |
| popcnt | `popcnt` | true | true | true | true |
| avx2 | `vpxor ymm` | true | **true** | false | **SIGILL** |
| fma | `vfmadd132ps` | true | **true** | false | **SIGILL** |
| avx512f | `vpxord zmm` | false | **SIGILL** | false | **SIGILL** |
| aes | `aesenc` | false | **true** | false | **true** |
| bmi2 | `pdep` | true | true | false | **true** |

证据：[p0-02-kvm-v3/guest-probe-suite.json](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-02-kvm-v3/guest-probe-suite.json)、[p0-03-kvm-v2/guest-probe-suite.json](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-03-kvm-v2/guest-probe-suite.json)。

结论（不美化）：
1. `avx2`/`fma` 在 v2 Guest 中确实触发 `SIGILL`，说明 AVX 状态位（XCR0）未开启时 VEX 指令被禁止——基线配置真实生效。
2. `bmi2`/`aes` 在未声明时**仍可执行**。说明“隐藏 CPUID flag”不等于“指令被禁止”，与任务书“不要求隐藏 flag 后必然 SIGILL”一致。
3. `avx512f` 在本节点物理 CPU 上不可用，v4 基线不可配置（Agent `capabilities` 返回 `x86-64-v4: false`），已按“记录可用组合”处理。
4. 因此平台结论不能只看 `/proc/cpuinfo`：必须保留 Guest 内独立进程探针结果，并在报告中区分“可见能力/实际执行/硬件缺失”。

实现要点：本节点 QEMU 6.2/libvirt 8.0 不提供 `x86-64-vN` 具名 model，因此基线以 `mode=custom` + 显式 `require`/`disable` feature 生成；QEMU 的 feature 命名与 `/proc/cpuinfo` 不同（`sse3→pni`、`sse4_1→sse4.1`），已在 [cpu-capabilities.json](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/schemas/cpu-capabilities.json) 与 Agent 中固定。

## 4. P0-04 ARM64 TCG 系统启动（PASS）

在 x86_64 节点上用 `qemu-system-aarch64`（TCG，`domain type='qemu'`）启动 Ubuntu 22.04 ARM64 cloud 镜像：
- 固件：`/usr/share/AAVMF/AAVMF_CODE.fd`（pflash）+ `AAVMF_VARS.fd`（nvram），machine `virt`
- CPU model：`cortex-a72`（`mode=custom check='none'`，跨架构必须关闭兼容性检查）

实测（本轮共 3 次运行，第 3 次为有效探针版本）：
| 阶段 | 结果 |
|---|---|
| 创建（define + start + DHCP 拿到 IP） | 90 s |
| SSH 可用（cloud-init 完成） | 累计 154 s |
| Guest `uname -a` | `Linux sbx-arm64-03 5.15.0-208-generic ... aarch64 aarch64 aarch64` |
| Guest CPU Features | `fp asimd evtstrm aes pmull sha1 sha2 crc32 cpuid`（`CPU part 0xd08` = Cortex-A72） |
| 探针（Guest 内） | `asimd` executed=true；`aes` executed=true |
| 关机 / 重启 / 删除 | 全部成功，总耗时 246 s |

证据：[artifacts/test-evidence/p0-04-arm64-tcg](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-04-arm64-tcg)。

必须记录的失败与修复：
1. 首次尝试把 **amd64 采集器**上传到 arm64 Guest，报 `Exec format error`；说明制品架构校验必须前置（已在采集器分发处按架构选择二进制，平台侧由 `verify_image` 与镜像架构字段约束）。
2. 首版探针在 arm64 上 `executed=false` 且指令字节全为 0：arm64 写入可执行内存后 I-cache 与数据不一致，需在 EL0 执行 `dc cvau/ic ivau`。Go 汇编不便安全实现，改为把目标指令用 `WORD` 直接编译进二进制（`probe_arm64.s`），并用 `go tool objdump` 核对编码为 `VADD V0.B16` / `AESE V0.B16`（见 [probe-instruction-verification.txt](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-04-arm64-tcg/probe-instruction-verification.txt)）。
3. 首版 `<cpu mode='custom' check='partial'>` 在 TCG 下报 `unknown host CPU`；改为 `check='none'` 后启动成功（ADR-003）。

限制：TCG 仅用于功能验证，耗时明显高于 KVM（创建 90 s vs 16 s），不产出性能结论。

## 5. P0-05 Guest 内 Docker / 原生部署（原生 PASS / Docker 见下）

脚本：[deploy_apps.sh](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p0/deploy_apps.sh)。两个沙箱各自使用干净 overlay、独立子网。

原生部署（Ubuntu 22.04 + apt 安装 nginx）：
| 项 | 实测 |
|---|---|
| 沙箱创建 → SSH 就绪 | 22 s |
| `apt-get install nginx` | 112 s |
| 服务 | `systemctl enable --now nginx` → `active`，`0.0.0.0:80` LISTEN |
| Guest 内访问 | `http_code=200`，返回 `vvp native deploy ok` |
| 节点侧访问 | 返回同一页面内容 |

证据：[p0-05-deploy/native-curl-inside.txt](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-05-deploy/native-curl-inside.txt)、[native-curl-from-node.txt](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-05-deploy/native-curl-from-node.txt)。

Docker 部署（最终 PASS）：`apt-get install docker.io` 在本网络环境下多次失败（镜像站不可达、
锁冲突），最终改为**官方静态二进制离线安装**（`docker-27.5.1.tgz` + `docker load` 本地镜像 tar），
这条路径与平台设计一致（制品传入沙箱，Guest 不需要公网仓库）。

| 项 | 实测 |
|---|---|
| 引擎版本 | `Docker version 27.5.1, build 9f9e405` |
| `docker info` | `27.5.1 overlay2 2 Ubuntu 22.04.5 LTS`（cgroup v2） |
| 镜像载入 | `Loaded image: nginx:1.27-alpine`（48.2MB，来自本地 tar，无外网） |
| 容器 | `vvp-web nginx:1.27-alpine Up 0.0.0.0:8080->80/tcp` |
| 容器内访问 | `http_code=200`，返回 `vvp docker deploy ok` |
| 节点侧访问 Guest:8080 | 返回同一页面 |

证据：[p0-05-deploy/docker](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-05-deploy/docker)。

失败记录（不隐藏）：`apt` 路径在 469 s 后仍报
`Failed to fetch ... Connection failed [IP: 91.189.92.23 80]`；切阿里云源后出现 apt 锁残留
（`Could not get lock /var/lib/apt/lists/lock`）；`docker` 组权限导致 `permission denied while
trying to connect to the Docker daemon socket`，改用 `sudo` 后通过。

## 8. P0-08 发行版初始化差异（PASS，仅标记实测组合）

同等参数（2 vCPU / 2048 MiB / 20 GiB / x86-64-v3 基线 / 隔离网络）下实测两个发行版版本：

| 项 | Ubuntu 22.04.5 | Ubuntu 24.04.5 |
|---|---|---|
| 内核 | `5.15.0-208-generic` | `6.8.0-147-generic` |
| cloud-init | 26.1-0ubuntu1~22.04.2 | 26.1-0ubuntu1~24.04.1 |
| systemd | 249.11-0ubuntu3.23 | 255.4-1ubuntu8.18 |
| netplan | 0.107.1-3ubuntu0.22.04.5 | 1.1.2-8ubuntu1~24.04.3 |
| 网络渲染 | systemd-networkd active / NetworkManager inactive | 同左 |
| cloud-init 数据源 | `DataSourceNoCloud [seed=/dev/vdb]` | 同左 |
| AppArmor | 37 profiles，37 enforce | 117 profiles，23 enforce |
| ufw | inactive | inactive |
| 磁盘布局 | `/dev/vda1` 直接挂 `/` | 额外 `/dev/vda16` 挂 `/boot`（913M） |
| 创建 → SSH 就绪 | 16 s → 32 s | 16 s → 29 s |
| 生命周期总耗时 | 58 s | 65 s |

证据：[p0-08-ubuntu2204](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-08-ubuntu2204)、[p0-08-ubuntu2404](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-08-ubuntu2404)。

结论：两者都能用同一套 cloud-init NoCloud seed 完成初始化（同一 Agent 流程、同一镜像登记机制），
差异在于内核版本、systemd/netplan 版本、AppArmor 策略数量与磁盘分区布局。
**仅标记这两个组合为“已实测”**；麒麟、统信等未实测组合不得标记为支持。

## 6. P0-06 网络隔离与预览（PASS，relay 仅“节点内访问”通路验证）

两个隔离沙箱（A 有 relay 8080→22084，B 无 relay），策略 `network.mode=isolated`：

| 检查 | 命令 | 结果 | 判定 |
|---|---|---|---|
| A → 互联网 | `curl http://1.1.1.1` / `ping 8.8.8.8` | `timeout` / 100% loss | 已阻断 |
| A → 宿主 eth0 真实监听端口 | `curl http://192.168.122.1:9999`（节点已 `python3 -m http.server 9999`） | `timeout` | 已阻断 |
| A → 本沙箱网关管理端口 | `curl http://10.200.2.1:9999` | `timeout` | 已阻断（仅放行 53/67/68/icmp） |
| B → A 服务 | `curl http://10.200.2.98:8080` | `timeout` | 跨 Guest 已阻断 |
| B → A ICMP | `ping 10.200.2.98` | 100% loss | 跨 Guest 已阻断 |
| B → 互联网 | `curl http://1.1.1.1` | `timeout` | 已阻断 |
| 节点 → relay | `curl http://192.168.122.1:22084/` | 返回 `vvp preview ok` | 预览通路可用 |
| 节点 → relay（127.0.0.1） | `curl http://127.0.0.1:22084/` | `timeout` | 本机 loopback 经 DNAT 的已知限制，见下 |

证据：[p0-06-isolation](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-06-isolation)（含 `iptables-rules.txt`）。

实现要点与两次真实缺陷修复：
1. 初版只做 FORWARD 出站 DROP，Guest 仍可访问节点管理端口；已补每桥 INPUT 链（仅 53/67/68/icmp）。
2. 补 INPUT 链后 Guest 的**回包**被丢弃，导致平台 SSH 管理 Guest 超时；已补
   `-m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT`（这是必须保留的例外）。
3. relay 同时写 `PREROUTING` 与 `OUTPUT` DNAT；`127.0.0.1` 访问仍超时（loopback 路径），
   生产预览走 Nginx 网关 + 授权接口，不依赖 loopback DNAT。

## 7. P0-07 troubleshoot 复用性评估（ADR-004）

结论：`replicatedhq/troubleshoot` 为 Apache-2.0，具备 host 采集与 redactor 机制，但其 spec/analyzer
模型围绕 Kubernetes/Replicated 生态，`runCommand` 类 collector 与“禁止任意 shell”约束冲突，
且未覆盖麒麟/统信等国产发行版的官方验证。决定不 fork、不引入为运行时依赖，复用其分层思想自研采集器
（详见 [ADR.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/ADR.md#adr-004)）。

## 9. P0-09 容量实测（PASS）

脚本：[capacity_test.sh](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p0/capacity_test.sh)，3 个并发创建 → 记录 → 全部删除。
证据：[artifacts/test-evidence/p0-09-capacity](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p0-09-capacity)（`timeline.log`、`create-timings.txt`、`*-resources.txt`、`overlay-sizes.txt`）。

| 场景 | 实测值 |
|---|---|
| 3 并发创建（每个 2 vCPU / 2048 MiB / 20 GiB，x86-64-v3） | 21 s / 22 s / 22 s，整批 22 s 完成 |
| 节点内存（3 个 Guest 全部运行） | 834 MiB → 2319 MiB（**+1485 MiB**，含 qcow2 缓存） |
| 3 个 overlay 实际占用 | 11.4 / 16.8 / 15.7 MiB（稀疏，共享只读基础镜像） |
| 清理后 | 内存回到 838 MiB，3 个域与 overlay 全部删除 |
| 第 4 个并发创建（节点已有 6 个域时） | 被 Agent 拒绝：`CAPACITY_EXCEEDED`，`{"max_domains":6}` |

结论（用于试点容量参考，不作采购硬指标）：
1. 单节点在 8 核 / 16 GiB 规模下，**6 个 2 vCPU/2 GiB 沙箱**是 Agent 当前登记上限
   （`VVP_AGENT_MAX_DOMAINS=6`），实测 3 并发创建稳态耗时 22 s、内存增量约 0.5 GiB/实例；
   超过上限由 Agent 明确拒绝而不是排队，平台侧必须在准入阶段先做容量校验（P1-06）。
2. 并发创建是“并行 qemu-img + define + start”，瓶颈在 cloud-init 启动而非磁盘复制。
3. 该数据来自 WSL2 嵌套虚拟化容器，**不代表物理服务器性能**。

## 10. P4 relay 转发链路修复（真实缺陷，PASS）

现象：`curl http://127.0.0.1:22082/`（Windows 宿主 → Docker 发布端口 → 容器 → Guest）返回空响应/超时，
而节点内 `curl http://10.200.1.64:8080/` 直接访问 Guest 正常。

定位（逐步实测，非猜测）：
| 步骤 | 观测 | 结论 |
|---|---|---|
| `tcpdump -i eth0 port 22082` | `172.17.0.1.33060 > 172.17.0.2.22082 [S]`，仅 SYN | 报文已到达容器，但未被转发 |
| `iptables -t nat -L PREROUTING -v` | DNAT 规则计数 +1 | DNAT 生效 |
| `tcpdump -i vbp1 port 8080` | 0 包 | 报文在 FORWARD 中被丢弃 |
| `iptables -S FORWARD` | `-A FORWARD -j VVP-ISO` 之后是 libvirt 的 `LIBVIRT_FWI` | libvirt 规则 `-o vbp1 -j REJECT` 命中新建连接 |
| 补 `VVP-ISO: ctstate DNAT ACCEPT` 后 | SYN 出现于 vbp1，Guest 无 SYN-ACK | 第二个缺陷 |
| `tcpdump` 对比 | Guest 内 docker0 也是 `172.17.0.0/16` | 源 `172.17.0.1` 与 Guest 内网段冲突，SYN-ACK 被发往 Guest 自身 docker0 |
| 补 `POSTROUTING -o vbpN -m conntrack --ctstate DNAT -j MASQUERADE` | `22082` 返回 SSH banner | 修复 |

已落代码（[network.go](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/host-agent/network.go)）：
1. `VVP-ISO` 链首插入 `-m conntrack --ctstate DNAT -d <subnet>/16 -j ACCEPT`；
2. 有 relay 的沙箱在 `POSTROUTING` 插入 `-o vbpN -m conntrack --ctstate DNAT -j MASQUERADE`。

验证证据：[artifacts/test-evidence/p4-relay](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p4-relay)：
节点 eth0 读取到 `SSH-2.0-OpenSSH_8.9p1 Ubuntu-3ubuntu0.18`；Windows 宿主经 `127.0.0.1:22082` 读到同一 banner。
因此 P4-06 SSH 连接器与 P6 预览网关均可使用宿主 relay 端口，**不再需要“预览只能走节点内”的限制**。


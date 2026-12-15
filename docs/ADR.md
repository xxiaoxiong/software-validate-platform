# 架构决策记录（ADR）

> 每条决策记录：背景、候选方案、决策、后果与验证证据。证据路径相对 `artifacts/test-evidence/`。

## ADR-001 执行节点采用“容器内真实 Linux 内核 + /dev/kvm”作为受限实验节点

- 状态：已采纳（2026-12-14）
- 背景：任务书要求真实 Linux 节点 + libvirt + KVM/TCG。当前开发机为 Windows 11，无可用的独立 Linux 服务器；WSL2 发行版直连报 `Wsl/Service/HCS_E_CONNECTION_TIMEOUT`。
- 候选：
  1. 仅在 Windows 上做静态分析并标 BLOCKED；
  2. 用 QEMU 用户态模拟（TCG）冒充 KVM；
  3. 特权 Linux 容器（Ubuntu 22.04 + libvirt + QEMU + `/dev/kvm`）承载执行节点。
- 决策：选择 3。容器内是真实 Linux 内核（WSL2 `6.6.87.2-microsoft-standard-WSL2`）、真实 libvirt 8.0.0/QEMU 6.2.0，通过 `--privileged --device /dev/kvm` 使用硬件虚拟化；显式拒绝方案 2。
- 后果：功能链路可完整验证（见 POC 的 KVM/TCG 实测）；但 CPU 性能与嵌套虚拟化行为不代表物理服务器，报告中必须标注“WSL2 嵌套虚拟化”，不出具性能/硬件认证结论；`avx512f` 在本节点物理不可用，v4 基线标记不可配置。

## ADR-002 Host Agent 通过 `virsh` 调用 libvirt，领域 XML 由 Agent 生成

- 状态：已采纳
- 背景：任务书 P4-02 要求 Agent 提供类型化操作，禁止接收任意 shell / 绝对路径 / libvirt XML / QEMU 参数 / 设备直通；Web/API/Worker 不持有 libvirt 权限。
- 候选：
  1. 使用 `go-libvirt`（纯 Go RPC）直连 libvirtd；
  2. 使用 cgo libvirt 绑定；
  3. 调用 `virsh`（libvirt 官方 CLI）+ 参数完全由 Agent 生成。
- 决策：选择 3。理由：不引入 cgo/额外 RPC 生成的巨大接口面；`virsh` 仍是 libvirt 的唯一入口，语义等价；关键是**XML 与命令全部由 Agent 依据登记参数生成**，调用方无法注入。
- 后果：Agent 二进制为静态单文件（无 cgo 依赖），便于离线交付；需要自行保证 XML 正确性（已通过 6 次真实启停验证）；执行超时与退出码需显式映射为错误码（已实现）。

## ADR-003 x86-64-vN 基线用 custom feature 配置实现

- 状态：已采纳
- 背景：P0-03 要求同一 Host 至少两种可支持的 CPU 能力配置；P3-05 要求生成 libvirt CPU 配置。
- 事实：本节点 libvirt 8.0 / QEMU 6.2 的 `virsh cpu-models x86_64` 与 `qemu-system-x86_64 -cpu help` **均不提供** `x86-64-v2/v3/v4` 具名 model。
- 决策：基线以 `<cpu mode='custom' match='exact'>` + `kvm64` 基础模型 + 显式 `require` 目标基线特性 + 显式 `disable` 更高阶特性生成；feature 命名使用 QEMU 侧命名（`pni`、`sse4.1`、`sse4.2`）。
- 后果：Guest 可见能力可精确控制（实测 v2 无 AVX2/FMA，v3 有）；`qemu64` 因内含 `svm` 在 Intel 宿主上不可用，已改用 `kvm64`；TCG 跨架构时必须 `check='none'`，否则 libvirt 报 `unknown host CPU`。

## ADR-004 不 fork `replicatedhq/troubleshoot`，复用其设计思想并自研采集器（P0-07）

- 状态：已采纳（2026-12-14）
- 调研结论：
  - 许可证：Apache-2.0（`github.com/replicatedhq/troubleshoot`，v0.134.5，2026-12-02 发布）。允许商业使用与修改，但需保留声明与变更说明。
  - 能力：提供 support-bundle（采集）+ preflight/analyzer（检查）模型；具备 host 级采集（`hostCollector`：CPU/内存/磁盘/网络/TCP/HTTP/自定义命令）与 host bundle 生成能力，可在无 Kubernetes 时以 CLI 方式产出主机包；自带 redactor 机制用于脱敏。
  - 离线运行：以单二进制 + YAML spec 运行，理论上可离线；但 spec 语义、默认 collector 集合围绕 Kubernetes/Replicated 生态，host-only 场景需要裁剪 spec。
  - 发行版/架构覆盖：官方发布以 Linux amd64/arm64 为主，未见对麒麟、统信 UOS 等国产发行版的官方验证覆盖；需要平台自行回归。
  - 二次集成成本：若直接依赖，需要引入其 Go 模块或分发其二进制 + 维护 YAML spec；其结论模型（analyzer）与平台要求的“客户事实/契约/实测证据”分层不一致，需要额外映射；其 `runCommand` 类 collector 与“禁止任意 shell”的安全约束冲突，需要白名单化改造。
- 决策：不 fork 整个平台，也不把它作为运行时依赖；复用其“采集项 + analyzer + redactor”分层思想，自研 Go 采集器（`collector/`，单文件静态二进制、离线、只读为主、不自动提权、无网络依赖除授权探测），并在平台内实现脱敏与缺失状态语义。
- 后果：完全掌控脱敏与事实字典；避免引入 Kubernetes 语境与额外二进制分发；代价是需要自行维护采集项（已实现九域 97 条事实）。保留后续以“外部 collector 适配器”方式接入其 host spec 的扩展点，但不作为首期交付依赖。

## ADR-005 预览通路：每沙箱独立 libvirt NAT 网络 + iptables DNAT relay

- 状态：已采纳
- 背景：P0-06/P4-08 要求 Guest 与宿主管理网隔离、默认拒绝出站，同时允许授权预览访问。
- 决策：每沙箱创建独立 libvirt 网络（独立桥 + 独立 /24 子网 + 独立 DHCP），FORWARD 上挂 `VVP-ISO` 链按桥做默认 DROP；仅放行同子网与显式 allowlist；宿主管理地址、其他 Guest 子网、link-local、组播一律 DROP。预览通过登记端口（22000–22199 池）在 nat/PREROUTING 做 DNAT 到 Guest IP:端口，不开放 Guest 出站。
- 后果：跨沙箱与宿主机默认不可达（待 P0-06 实测数据确认）；预览仅暴露登记的单个端口；端口池与每沙箱 relay 数量有上限。

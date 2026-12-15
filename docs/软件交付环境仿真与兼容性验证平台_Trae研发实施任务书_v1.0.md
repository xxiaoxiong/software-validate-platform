# 软件交付环境仿真与兼容性验证平台 — Trae 研发实施任务书

> 版本：V1.0 | 日期：2026-12-14 | 用途：交给 Trae 执行的研发任务清单与验收基线
>
> 执行方式：将本文件放在目标仓库根目录（建议命名 `TASKS.md`），在 Trae 中打开仓库后要求其按本文件持续实施、测试、记录进度。本文不假设已有代码或已有可用虚拟化环境。

## 0. 给 Trae 的执行指令（必须遵守）

你的角色是本项目的技术负责人、全栈开发工程师、虚拟化工程师及测试工程师。目标不是输出方案、生成代码骨架或搭建演示页面，而是交付一套可在公司内部 Linux 服务器部署、可执行真实软件交付验证任务的产品。

1. 首先检查仓库现状、已有模块、依赖、测试、部署脚本和当前执行机器能力。若为空仓库，则按本文新建；若已有实现，则保留可用代码和数据，分析差距后改造，不盲目推倒重来。
2. 按 P0 → P8 的顺序实施，先验证关键技术可行性，再建设业务模块。各阶段完成后运行测试、记录证据、修复问题，再进入下一阶段；可并行处理无依赖的工作。
3. 在仓库维护 `docs/PROGRESS.md`（逐项状态、变更、命令、实际结果、问题）、`docs/ADR.md`（架构决策）、`docs/SUPPORT_MATRIX.md`（真实支持矩阵）和 `docs/TEST_EVIDENCE.md`（验证证据索引）。状态仅可为 `TODO / IN_PROGRESS / PASS / FAIL / BLOCKED`。未运行的测试不能标 PASS。
4. 禁止使用模拟 API、静态假数据、伪造日志、硬编码成功状态、仅检查 UI、仅生成空接口等方式代替真实实现。单元测试可用 mock，但不得将其作为真实虚拟机或真实部署验收证据。
5. 遇到缺少 `/dev/kvm`、Linux 宿主机、目标系统镜像、ARM64 执行能力、正式交付包、权限或网络等外部阻塞，记录准确原因、复现命令、影响范围及所需条件；继续推进不受阻塞的任务，禁止擅自降低验收标准、关闭安全机制或宣称完整交付。
6. 只在授权的开发/测试机器操作。不得擅自改动客户生产环境、防火墙、现有业务服务、系统安全策略，不得上传客户数据到公网；宿主机安装依赖、创建网络、开通权限和清理磁盘等高影响操作应有明确授权。测试清理只作用于平台创建的资源。
7. 每个阶段至少完成一次代码审查式自检（功能、异常、权限、状态一致性、数据泄露、资源泄漏）；将可执行测试和复现命令写入仓库。提交粒度按阶段或可验证任务划分，不覆盖用户已有未提交修改。
8. 本文件是后续实施基线，不得无依据替换核心架构。确有必要变更时写 ADR，说明替代方案、影响、测试依据及是否改变验收范围。

## 1. 项目目标与范围

### 1.1 产品定位

面向公司各类 B/S 软件（不限 AI 产品）的交付前环境仿真与兼容性验证平台。客户现场仅运行轻量 Linux 环境采集器；公司内部使用 Web 平台导入报告、分析实际交付包与部署要求、复现客户关键环境、执行 Docker 或原生部署、检查服务状态并提供浏览器人工验收入口。

最终降低现场试错、研发出差与重复排障成本，并沉淀环境模板、兼容性规则和验证证据。不是通用云管平台、完整物理机数字孪生或新的 CPU 模拟器。

### 1.2 需求基线与优先级

- 《软件交付环境仿真与兼容性验证平台——产品需求规格说明书 V1.0》：需求与验收范围。
- 《软件交付环境仿真与兼容性验证平台——详细设计说明书 V1.0》：技术架构与模块设计。
- 《市场机会与 CPU 指令集模拟方案说明》：补充市场定位与 CPU 能力建模。
- 如原文档未放入仓库，不得因此停工；本文件已归纳首期实施需要的范围。本文对 CPU 屏蔽、环境一致性、任务恢复、TCG 隔离、真实证据的约束优先于前序文档中可能产生误解的表达。

### 1.3 首期必须实现与明确排除

| 首期必做 | 首期不做 |
|---|---|
| Linux 端侧一次性离线采集；九类环境画像；字段证据与缺失状态 | Windows 客户机采集、常驻监控 Agent |
| 产品、版本、交付包、部署契约、规则匹配和复现计划 | 自动识别所有程序隐含依赖、复杂图数据库 |
| x86_64 同架构 KVM、CPU 特性配置；ARM64 系统级 TCG 功能验证路径 | 自研 ISA 模拟器、承诺覆盖全部国产 CPU 和固件 |
| Linux 基础镜像、独立 VM、文件操作、控制台/终端、受控预览 | 完整 P2V、客户业务数据复制 |
| Docker/Compose 与原生部署；自动基础检查和人工验收 | GPU/NPU 仿真、本地模型推理、全量自动化业务测试 |
| 环境复核、差异风险、报告、可复用模板、权限与审计、任务恢复 | K8s 集群交付、微服务集群、大规模分布式调度 |

ARM64 TCG 是首期技术路径的验证目标，不代表任意麒麟、统信、鲲鹏或飞腾系统均可运行。首批正式支持组合以实际镜像、执行后端及测试结果确定；LoongArch、SW64 等作为能力扩展点，不承诺首期实测覆盖。模型通过授权的局域网 API 调用，平台无 GPU 硬件要求。

## 2. 总体架构与技术基线

### 2.1 部署形态

公司 Linux 服务器运行平台与虚拟化资源，用户使用 Windows 或其他办公电脑浏览器访问。客户 Linux 主机运行一次性采集器，不需要安装平台。Trae 所在 Windows 开发环境可完成前后端与单元测试，但真正虚拟机验收必须使用符合条件的 Linux 执行节点（可通过授权 SSH 操作）。

```mermaid
flowchart TB
    C[客户 Linux 主机] -->|只读离线采集| R[环境报告]
    U[办公浏览器] --> WEB[Web 控制台 / API]
    R --> WEB
    WEB --> S[画像 / 契约 / 兼容性 / 验证计划]
    S --> DB[(PostgreSQL)]
    S --> Q[持久化任务队列]
    Q --> W[Worker]
    W --> H[受限 Host Executor Agent]
    H --> L[libvirt + QEMU]
    L --> K[KVM 同架构 Guest]
    L --> T[TCG 跨架构 Guest]
    W -->|SSH / SFTP| K
    W -->|SSH / SFTP| T
    K --> G[受控预览网关]
    T --> G
    G --> U
    W --> A[(本地制品 / 镜像 / 日志存储)]
    W --> DB
```

### 2.2 技术选型（建议固定为首期基线）

| 层次 | 技术 |
|---|---|
| Web | Vue 3 + TypeScript + Vite + Element Plus，采用清晰的工程化管理界面 |
| API / 业务 | Python 3.12 + FastAPI + Pydantic + SQLAlchemy 2 + Alembic |
| 客户采集器 | Go，优先 CGO_ENABLED=0 的 Linux amd64/arm64 单文件构建，检查实际最低内核兼容性；评估复用 Troubleshoot 的 host collector/analyzer |
| 执行代理 | Go Host Executor Agent + Unix Socket；libvirt 类型化操作，不把通用 shell 暴露给 API |
| VM | libvirt + QEMU system emulation，KVM / TCG；qcow2 基础镜像与独立 overlay |
| Guest 连接 | SSH/SFTP + cloud-init 或离线镜像初始化 + QEMU Guest Agent（辅助，可降级） |
| 数据/调度 | PostgreSQL 16，持久化 Job、事件、租约、资源预留；首期不强制 Redis |
| 制品 | 本地 NVMe 文件存储，流式/分片上传 + SHA-256；Storage 接口为后续 S3/MinIO 保留 |
| 网关 | Nginx + 受控应用预览代理，SSE 实时事件；终端需要独立授权的 WebSocket |
| 发布 | Docker Compose 部署 Web/API/Worker/DB；宿主机 systemd 部署 Agent、libvirt/QEMU |
| 测试 | pytest、Go test、Vitest、Playwright（仅用于平台 UI E2E，不是面向客户业务的自动化测试功能） |

所有依赖锁定实际验证过的版本，输出锁文件；不要凭空指定不存在的版本或依赖在线安装作为离线交付必需条件。优先模块化单体，不引入 Kubernetes、服务注册、图数据库、微服务或 LLM 作为首期关键链路。

### 2.3 建议目录

```text
repository/
  TASKS.md
  README.md
  collector/              # Go 客户采集器及测试
  host-agent/             # 受限宿主机执行代理
  backend/
    app/
      api/ core/          # API、鉴权、配置、错误处理
      environment/       # 画像、标准化、差异
      product/ contract/ # 产品、交付包、依赖契约
      compatibility/     # 规则、CPU画像、验证规划
      sandbox/           # 镜像、模板、实例、后端接口
      execution/         # Job、租约、Worker、Guest连接
      deployment/ checks/ acceptance/ reports/
      storage/ audit/
    migrations/
    tests/
  frontend/               # Vue 管理控制台
  schemas/                # JSON Schema、字段字典、规则版本
  fixtures/               # 脱敏画像、示例制品、可复现测试应用
  scripts/                # 预研、部署、验收、备份、清理脚本
  infra/                  # compose、Nginx、systemd、网络配置模板
  docs/                   # 进度、ADR、操作文档、支持矩阵、证据
  tests/e2e/
```

## 3. 需要统一的核心技术规则（不得简化掉）

### 3.1 客户事实、产品要求、仿真实际值必须分离

- `EnvironmentSnapshot`：客户在某时刻实际采集的事实，不可覆盖。
- `DeploymentContractVersion`：某个产品版本、具体架构制品、具体部署模式的依赖要求，不可原位修改已发布版本。
- `ReproductionPlan`：根据客户事实、产品要求、执行节点能力生成的复现与验证计划。
- `GuestSnapshot`：仿真 Guest 内实测的环境事实，与目标环境比较，不允许用计划配置代替实测。
- `ValidationReport`：绑定上述版本、真实制品哈希、执行后端、部署日志、检查与人工验收结果。

环境事实至少有 `fact_key, scope, subject_id, value, value_type, unit, status, source, collected_at, evidence_ref, sensitivity`。同一字段在 Host、Guest、容器、进程、外部服务及不同挂载路径上的值必须区分，不能相互覆盖。状态包含 `COLLECTED / NOT_PRESENT / NOT_SUPPORTED / NO_PERMISSION / ERROR / NOT_APPLICABLE / NOT_COLLECTED`，不存在与未采集不同。

### 3.2 环境因素分级与差异控制

| 复现级别 | 策略 | 门禁 |
|---|---|---|
| EXACT | 关键架构、版本、内核能力、运行库、实际生效的安全策略等按产品要求匹配目标 | 关键差异未解决，禁止标记目标环境合格 |
| EQUIVALENT | 普通虚拟网卡、磁盘、资源限制等，按应用所需功能做等效 | 必须有等效依据和行为探针 |
| CONTROLLED | 时区、Locale、DNS、目录、UID/GID、系统参数等按目标值或受控基线设置 | 必须记录差异、理由并复核 |
| EXCLUDED | 经论证不适用的硬件，或技术无法覆盖的特性 | 记录为不适用或未验证，二者不可混淆 |

级别与开发优先级 P0～P8 无关。不能事先断言所有非关键因素都无影响：未声明依赖、组合差异、缺少证据必须标风险/未验证；必要时提升复现等级或转真实硬件。部署前后都要重新采集关键事实，区分安装脚本的预期变更与意外环境漂移。

### 3.3 CPU 能力模型与验证路由

自研的是 CPU 能力描述、标准化、后端能力匹配及配置生成，不自研全量指令集执行引擎。

- 模型按 ISA 分域：`x86_64`、`aarch64`、`loongarch64` 等；架构别名归一化，保存原值。记录厂商、型号、CPU flags/HWCAP、基线、OS 扩展状态、拓扑、来源、后端可用 CPU model、machine type 与 QEMU 版本。
- x86-64-v2/v3/v4 是不同最低能力基线，不是任意一组 flags 的别名；能力依赖闭包由已验证规则维护。ARM64 不套用 x86 基线。
- 同架构优先 KVM，使用后端支持的具名 CPU model 或经过校验的 custom feature 配置；通过实际能力查询生成 libvirt XML，不允许静默 fallback 到 `host-passthrough` 或强行声明宿主机缺失的指令。
- **CPUID/HWCAP 特性隐藏主要控制 Guest 感知和代码分支，不保证每条被隐藏指令必然触发非法指令异常。** 必须将 `advertised_features`（报告能力）和 `instruction_probe_results`（实际执行行为）分别采集、判定；不能仅凭 `/proc/cpuinfo` 缺少某 flag 宣称指令已被强制禁止。
- 若验证目标要求实际禁止特定指令，需要隔离进程执行指令探针并记录结果；KVM 无法证明时转有验证证据的 TCG CPU 模型或真实低能力硬件。TCG 也必须用实测确认目标指令行为，不默认完美模拟。
- x86 → ARM64 使用 QEMU **System Emulation + TCG**，目标完整 Linux 内核与用户态必须在 Guest 中运行；QEMU user-mode、binfmt_misc、Docker Buildx 只能辅助构建或局部检查，不得充当完整环境验证。
- TCG 不用于真实性能、硬件认证或通用安全隔离保证。QEMU 官方明确不承诺非虚拟化用途的 Guest 隔离安全性；首期 TCG 只执行可信企业制品，放在独立隔离实验宿主机或经批准的外层隔离 VM 内，不暴露生产网、秘密及控制面权限。

验证决策引擎采用分层路由：

| 路由 | 用途 | 结论 |
|---|---|---|
| L1 静态预检 | 已知架构冲突、磁盘不足、运行库/版本不满足等 | 可提前阻断；静态通过不等于部署通过 |
| L2 同架构 VM | KVM + 目标 Linux，验证内核、运行时、安全、部署及功能 | 指明 CPU 能力屏蔽及虚拟设备限制 |
| L3 跨架构模拟 | TCG + 支持的目标 machine/CPU/OS | 功能性验证，不是实机认证 |
| L4 真实目标硬件 | 特殊硬件、固件、授权、驱动或严格指令行为验证 | 首期提供人工证据登记/升级路径，不强制自动管理远程物理机 |

不能在 L1 发现已知硬性冲突后自行替换交付包或放宽目标环境来制造成功。允许用户建立独立的整改实验任务；原客户目标结论保持不变。

## 4. P0 — 仓库审计与技术可行性预研（先做，作为开工门禁）

**目标：用真实环境证明关键技术链路，不先堆业务界面。**

- [ ] P0-01 检查仓库、开发 OS、CPU 架构、虚拟化能力、`/dev/kvm`、libvirt/QEMU 版本、磁盘/内存、可用目标镜像及授权。输出 `docs/POC.md` 与环境检测脚本。Windows/容器中不可用的功能明确 BLOCKED，并列 Linux 执行条件。
- [ ] P0-02 在获授权的 x86_64 Linux 实验节点，执行 KVM Guest 创建、启动、SSH、关机、删除；保存 domain XML、实际 Guest `uname`、CPU 信息与磁盘 overlay 证据。
- [ ] P0-03 同一 Host 创建至少两个可支持的 CPU 能力配置（优先 x86-64-v2/v3 或具名 model），运行 CPU feature 检测与独立子进程指令探针；分别保存可见能力、执行结果和异常，不要求隐藏 flag 后必然 SIGILL。若物理 CPU 能力不足则记录可用组合。
- [ ] P0-04 在隔离实验资源中验证 x86_64 Host 上 ARM64 TCG 系统启动：使用合法可获取的 ARM64 Linux 镜像，记录 QEMU machine/CPU/固件、Guest `uname -m`、SSH、包安装、应用运行及耗时。禁止通过用户态模拟替代。镜像不可得或 Guest 不启动则 BLOCKED/FAIL。
- [ ] P0-05 在 KVM Guest 内完成一套小型真实 HTTP B/S 应用的 Docker/Compose 部署和一套原生部署，分别从测试终端访问。使用实际安装包/镜像、实际进程、实际网络；两种方式用独立干净 overlay 验证。
- [ ] P0-06 验证 Guest 网络与宿主机管理网隔离、授权测试 API 访问及 Web 预览。TCG 外层隔离与资源限制单独证明。
- [ ] P0-07 研究 `replicatedhq/troubleshoot` 的当前许可证、host collector、preflight/analyzer、离线运行、国产 Linux/架构覆盖、脱敏和二次集成成本，给出复用/适配/自研 ADR；不直接 fork 整个平台，也不依赖 Kubernetes 才能采集主机。
- [ ] P0-08 验证同一架构下两种 Linux 发行版/版本的镜像初始化差异；记录 cloud-init、SSH、Guest Agent、包管理器与安全策略。仅标记已实测组合。
- [ ] P0-09 记录最小容量实测：KVM/TCG 启动、部署耗时、Guest 内存、磁盘增量和并发；结合真实产品几 GB 交付包估算 2TB NVMe、128GB 内存、24–32 逻辑核心参考试点宿主机是否合理。不是采购硬指标。

**门禁：** KVM、两种部署方式、预览至少在可用实验环境有真实证据；ARM64 TCG 独立门禁，不能因 x86 通过而标记 ARM64 支持。核心虚拟化受阻时可继续开发非阻塞模块，但整个项目不得标记完成。先实现验证路径后再抽象驱动，不要先写一套无法运行的万能模拟器。

## 5. P1 — 项目底座、制品与任务系统

- [ ] P1-01 初始化前后端、Go 工程、依赖锁、配置模板、数据库迁移、Compose、本地开发脚本、CI/lint/test。所有组件都有健康检查，README 提供启动说明。
- [ ] P1-02 实现用户登录、项目、RBAC、资源归属及审计。首期使用轻量本地账号体系，管理员/研发测试/交付/只读；不建设复杂租户、SSO 或权限平台。后端所有 ID 查询与操作验证项目归属。
- [ ] P1-03 建立 PostgreSQL 模型与迁移，至少覆盖 Customer/Project、EnvironmentProfile/Snapshot/Fact、Product/Version、Artifact/DeploymentRecipe、ContractVersion、CompatibilityRun/Item、ReproductionPlan/Item、OSImage/Template、ExecutionNode、Sandbox/Operation/Reservation、Job/Attempt/Event、DeploymentRun/Step、CheckRun/Item、AcceptanceRecord、Report、AuditLog。版本快照和证据引用不可变。
- [ ] P1-04 实现本地 Storage Adapter，制品流式/分片上传、断点恢复、大小限制、SHA-256 校验、受控下载、路径安全、临时文件回收；上传完成后才发布，支持多个文件组成一份制品清单；禁止把 GB 级文件一次性读入内存或写进数据库。
- [ ] P1-05 实现 Job 队列，使用短事务 `FOR UPDATE SKIP LOCKED`、lease/heartbeat/attempt/fencing token、幂等键、事件序号、取消与超时。租约建议 60 秒、心跳 15 秒，参数可配置。外部副作用不承诺 exactly-once；恢复先检查真实 VM/Guest 执行状态，不盲重试安装脚本。
- [ ] P1-06 实现资源预留（CPU、内存、磁盘、后端/架构、网络）及队列准入，事务或锁确保并发不超配。清理失败有独立 `cleanup_status` 和重试流程。
- [ ] P1-07 实现 SSE 事件、断线补取、分页和日志文件索引；状态与事件同事务持久化，日志脱敏、限长。Worker 异常退出后任务可恢复或明确进入人工恢复。

**验收：** 新环境可部署、迁移、登录；大文件可上传校验；重复创建请求不重复生成任务；Worker kill 后可检测过期租约；两项目间越权请求被拒绝；基础测试通过。

## 6. P2 — 轻量采集器与环境画像

- [ ] P2-01 建立 `schemas/environment-report.schema.json`、版本化 fact 字典、架构/单位/版本规范及敏感字段政策。Report ID、工具版本、采集时间、匿名主机别名、来源、权限与校验值必须存在；SHA-256 不充当数字签名。
- [ ] P2-02 按 P0 的 ADR 实现 Go 采集器，允许受控复用开源模块。无常驻服务、默认普通权限、只读、无网络依赖、无自动提权；按架构编译单文件。支持基础/授权深度模式、单项超时、错误隔离、脱敏预览及离线导出 JSON（可选脱敏诊断附件）。
- [ ] P2-03 实现下列九类信息域，优先读 `/proc`、`/sys`、标准配置和必要系统命令，缺少命令时明确标记或使用安全降级；主动探测只在授权目标范围内进行。

| 信息域 | 必需事实与证据 |
|---|---|
| CPU/硬件 | arch、vendor、model、flags/HWCAP、OS 可用扩展状态、拓扑、内存、特殊设备概况 |
| OS/内核 | os-release、完整 kernel release/build、包管理器、systemd、cgroup/namespace、关键内核能力与模块 |
| 系统运行库 | glibc/musl、libstdc++ 符号能力、OpenSSL ABI、语言运行时、动态链接器、关键软件包 |
| 容器运行时 | Docker Engine/API、Compose、containerd、runc、cgroup driver/mode、storage driver/root dir、关键安全设置 |
| 存储 | 指定路径的 FS 类型、挂载选项、剩余空间/inode、读写权限、Docker 数据目录、NFS 等 |
| 网络 | 脱敏接口、路由、DNS、MTU、端口、防火墙/代理概况、授权目标连通性 |
| 安全权限 | SELinux/AppArmor、UID/GID、权限、capabilities、seccomp、加固限制 |
| 系统参数 | 时区、Locale、时间同步、ulimit、白名单 sysctl、共享内存、临时目录 |
| 外部依赖 | 用户声明的数据库/缓存/SSO/API/模型 API/仓库别名、协议、版本或连通性证据 |

- [ ] P2-04 对敏感配置仅采集白名单键和必要元数据，默认不读取私钥、密码、全量环境变量、业务数据；上传前再次进行结构、大小和敏感字段检查，原始报告也必须先脱敏。
- [ ] P2-05 实现报告导入、校验、标准化、客户/项目/主机档案、不可变快照及幂等去重。保存原始脱敏报告及标准化事实；前端显示值、来源、采集失败状态、权限缺口。
- [ ] P2-06 支持任意两快照按 scope/subject/fact_key 差异对比，版本、集合、路径、单位使用结构化比较；未知不等于相同。
- [ ] P2-07 用多种脱敏 fixture 测试旧 Linux、缺命令、无权限、不同架构、异常输出、敏感内容；至少在真实 x86_64 Linux 运行采集器，并在 ARM64 Guest/实机资源可用时验证对应二进制。

**验收：** 客户侧无需预装 Python/Java/Node 或连接平台，能离线生成报告；导入后可见完整九域与缺失项；重复导入幂等；同一主机新快照可对比；无敏感凭据泄漏。采集器大小、耗时、资源占用记录实测值，不虚构指标。

## 7. P3 — 产品制品、依赖契约与兼容性引擎

- [ ] P3-01 产品/版本/制品/部署方式管理。支持 Docker archive、OCI 镜像、Compose、RPM/DEB、tar.gz、二进制、脚本、配置和离线依赖包；同一产品的不同架构与不同部署方式分别关联制品及契约。
- [ ] P3-02 实现制品辅助分析：镜像 manifest/config 与实际架构、Compose 解析（端口/卷/网络/权限/依赖）、ELF header/interpreter/NEEDED/符号版本、RPM/DEB 元数据；可选 Syft SBOM。分析过程不得运行未知程序、任意安装脚本或不可信 ldd；处理压缩炸弹、恶意路径和符号链接。
- [ ] P3-03 实现部署环境契约 JSON Schema、规则编辑表单、草稿/发布、版本冻结、人工确认。支持 scope、subject、operator、expected、required、severity、condition、missing_policy、fidelity、rationale、remediation、probe_ref。宿主机 glibc 与容器 glibc 必须分别判断。
- [ ] P3-04 规则比较器支持相等/集合/数值/版本范围/能力存在/条件/探针；Debian、RPM、SemVer、kernel release 按各自语义比较；发行版与补丁特性不得仅凭主版本号推断。无法解析返回 UNVERIFIED。
- [ ] P3-05 实现 CPU 能力字典、后端 CPU model 能力查询、ISA/扩展依赖与基线匹配、可见 flags 与实际探针区分、虚拟 CPU 配置生成及风险提示。利用 P0 证据作为规则来源，未验证特性不得作为已支持项。
- [ ] P3-06 实现 CompatibilityRun 和逐项结果 `PASS / FAIL / RISK / UNVERIFIED / NOT_APPLICABLE`，记录实际值、期望值、比较器版本、证据、严重级别和修复建议。BLOCKER 失败优先，关键未知必须待复核，建议项风险不应被通过项抵消；禁止用综合分数掩盖阻断。
- [ ] P3-07 实现 L1–L4 验证决策与复现计划，逐项生成目标配置、复现等级、探针、后端、镜像/软件包来源、不可复现项、预期变更及人工确认记录。关键不满足只能进入另行标注的诊断/整改任务，不能作为目标通过。
- [ ] P3-08 实现最小组合规则：Docker/cgroup/内核、XFS/overlay2、SELinux/挂载/UID、CPU ISA/镜像、磁盘路径/容量、DNS/外部 API。支持后续规则插件与版本化知识库，不必建设图数据库。

**验收：** AMD64-only 镜像与 ARM64 目标冲突能阻断；原生 ELF 库版本冲突可识别；相同 Docker 版本但 cgroup/存储/权限差异可提示；关键事实无权限不可通过；相同输入和规则版本产出可重复。静态通过只表示预检状态。

## 8. P4 — 仿真 Sandbox Runtime 与宿主机执行代理

- [ ] P4-01 定义 `ExecutionBackend` 接口：`capabilities`, `create`, `start`, `stop`, `inspect`, `reset`, `snapshot`, `delete`。实现 KVM 与 TCG 两种策略，使用 libvirt 管理，能力不足返回明确错误。保留真实硬件验证记录接口，不做虚构后端。
- [ ] P4-02 实现 Host Agent，使用本地 Unix Socket、调用方身份/权限校验、操作 ID、租约及类型化参数。操作只接受登记资源和允许的目录/模型/网络；禁止接收任意 shell、绝对路径、libvirt XML、QEMU 参数及宿主机设备直通。Web/API/Worker 不持有原始 libvirt 管理权限；Socket 仅给必要进程。
- [ ] P4-03 实现系统镜像库：官方/合法用户提供 ISO、qcow2/raw、已验证 golden image；记录来源、许可、架构、版本、校验值、启动方式、machine/firmware、初始化方式、后端验证结果。导入阶段拒绝外部 backing chain/非法路径等，格式检查在受限环境运行。镜像未实测不可显示已支持。
- [ ] P4-04 实现不可变基础镜像 + 每实例 qcow2 overlay；创建、开关机、重启、销毁、磁盘快照/重置、克隆和模板复用。每实例独立 UUID/MAC/SSH 密钥；模板与实例不可混用，避免被产品安装污染。保存镜像引用计数/保留规则，删除不误伤基础盘。
- [ ] P4-05 根据复现计划配置 CPU model/feature、vCPU、内存、磁盘、文件系统、网络、指定 OS/内核、运行库及安全策略。利用可用离线安装包、镜像模板、cloud-init/初始化脚本执行；客户原本没有 Docker 的场景需先复现“未安装”状态，再按正式部署步骤安装 Docker（如交付要求）。不得预装依赖使部署错误被掩盖。
- [ ] P4-06 实现 Guest Connector：按实例注入临时 SSH key、校验 Host key/实例网络身份，通过 SSH/SFTP 执行命令、传输文件；QEMU Guest Agent 仅辅助状态/IP 探测，无 Agent 时可使用受控替代。超时、断线及未知副作用有明确状态。
- [ ] P4-07 启动后在 Guest 内运行同一采集器并执行关键行为探针；比较目标与实际值。VM 生命周期 `RUNNING` 与复现门禁 `VERIFIED / DEGRADED / BLOCKED / UNVERIFIED` 独立，只有满足关键约束才允许正式部署；诊断模式例外需标记。不可将 CPU 配置 XML 当成真实指令执行证据。
- [ ] P4-08 实现每任务隔离网络、默认拒绝出站（必要控制通道例外）、授权依赖 allowlist、宿主机/管理网/其他 Guest 防护。不得仅依赖 libvirt 默认 NAT 就声称隔离。TCG 执行额外遵守第 3.3 节的外层隔离要求。
- [ ] P4-09 提供 Web 文件操作：目录查看、分片上传、下载、编辑文本文件；提供授权 Guest 终端/串口控制台（不得操作宿主机），终端会话绑定用户和沙箱、记录操作元数据并处理敏感输出；设置超时、撤销访问、路径策略。所有文件操作指向 Guest 或授权制品存储，而非任意宿主路径。
- [ ] P4-10 实现沙箱保留、资源预留/释放、清理 Reaper、孤儿资源扫描、Host Agent 重启后对账。删除前撤销预览和凭据；只回收归属本平台的 VM/overlay/网络。

**验收：** 从 Web 创建真实 Guest → 显示实际 OS/CPU/内核 → 文件上传/下载与终端 → 快照/重置 → 删除；KVM 实测、TCG 按支持矩阵实测；Guest 与客户关键差异阻断，非关键差异有证据；Guest 无权访问宿主机管理接口和其他项目资源；清理无孤儿 VM。

## 9. P5 — Docker 与原生部署执行、运行检查

- [ ] P5-01 定义版本化 `DeploymentRecipe`：部署模式、制品清单、参数类型、步骤、工作目录、权限、超时、成功条件、幂等性、预期环境变更、检查清单。允许人工提供安装脚本，不要求平台自动猜测任意软件安装方式。契约描述要求，Recipe 描述执行步骤，两者分离。
- [ ] P5-02 实现 `DeploymentExecutor` 适配器协议与 Docker/Native 两个真实实现。每次运行固定客户快照、契约、Recipe、制品哈希、复现计划及沙箱实例 ID。执行前复核关键环境和制品完整性。
- [ ] P5-03 Docker Adapter：Guest 内检查/安装目标允许版本 Docker/Compose、导入离线镜像或授权仓库拉取、检查 compose config、解析参数、检查端口/挂载/安全设置、实际 `docker compose up -d`，记录镜像 digest/架构、容器状态、退出码和日志。不访问宿主 Docker Socket，不自动启用架构翻译掩盖错误。
- [ ] P5-04 Native Adapter：Guest 内执行实际 RPM/DEB、tar.gz/二进制、安装脚本与 systemd 启动流程；支持离线软件源/依赖包及参数，记录步骤、退出码、日志、进程和服务状态。不得将原生部署偷偷转成 Docker。失败保留现场，重试默认新干净 overlay 或明确人工确认后继续。
- [ ] P5-05 实现自动检查器：容器状态/重启次数、进程、systemd、端口监听、HTTP(S) 预期响应、目录读写、磁盘空间、日志规则、授权外部依赖探测；定义观察窗口，避免服务瞬间启动后退出仍判通过。检查应在正确网络/用户/命名空间执行；报告区分 Guest 内与外部访问。
- [ ] P5-06 部署结束重新采集关键环境，识别预期/非预期漂移（内核、运行库、权限、Docker、网络、磁盘等）；关键漂移需重新评估，不得无提示继续给出通过结论。
- [ ] P5-07 实现步骤级日志、SSE、取消、超时、重试与失败诊断；脚本在 Guest 内运行，日志不泄露密码/Token，短期凭据任务结束销毁。对无法确认完成的副作用标 UNKNOWN/人工恢复，不盲目重跑。

**验收：** 使用正式真实制品完成 Docker 和原生两条独立链路；若尚无正式制品，先用仓库内可复现的最小真实 B/S 测试应用跑通并标记正式产品验收 BLOCKED。至少覆盖正常部署、镜像架构不匹配、原生依赖失败、端口冲突、服务退出、HTTP 检查失败和离线依赖缺失。

## 10. P6 — Web 工作台、人工验收、报告和资产库

### 10.1 界面要求

- [ ] P6-01 工作台：首页展示环境/产品/任务/沙箱数量、失败原因、资源余量、最近报告；数值来自真实接口，不展示虚假成功率。
- [ ] P6-02 客户环境页：报告导入、九域画像、字段搜索、快照差异、缺失和风险筛选。
- [ ] P6-03 产品与制品页：产品版本、架构/部署模式、上传进度、哈希、契约规则编辑/发布、Recipe 与检查清单。
- [ ] P6-04 验证向导：选择客户快照、产品/制品/部署模式 → 预检 → 展示差异和验证路由 → 复现计划确认 → 创建沙箱 → 复核门禁 → 执行部署 → 自动检查 → 人工验收 → 归档。失败和受阻有明确可操作说明，可跳转证据；刷新后恢复任务状态。
- [ ] P6-05 沙箱详情：真实生命周期、复现状态、目标与实际差异、CPU 模型/后端、资源、文件、终端、快照、日志、预览入口和清理操作。支持受控人工调试，不修改原始基线记录。
- [ ] P6-06 系统管理：镜像、环境模板、执行节点能力、配额、清理策略、用户和审计。
- [ ] P6-07 统一 UI 状态处理：loading、empty、error、权限不足、长任务、取消、重试；避免重复滚动条、无法操作的大表格和弹窗；主要页面可用桌面浏览器操作。

### 10.2 应用预览与人工验收

- [ ] P6-08 实现受控 Preview Gateway：只代理已登记 sandbox/service port，不接受任意 URL，授权与项目/任务绑定；优先独立预览 origin/子域，管理端 Cookie 不发送给被测应用，避免应用脚本影响平台控制面；兼容常见 B/S 路由、WebSocket、重定向和静态资源，必要时提供独立访问地址。停止/删除立即撤销路由。
- [ ] P6-09 用户可在浏览器实际操作 Guest 中运行的 B/S 应用；记录人工验收人、检查项、`PASS / FAIL / BLOCKED / NOT_TESTED`、备注、附件与时间。自动检查通过不代表业务验收完成。Trae 可做自动化 UI/应用 smoke 验证，但不得冒充人类签署验收。
- [ ] P6-10 生成 HTML 可下载验证报告（可选 PDF），至少包含客户与 Guest 快照、产品/制品/契约/Recipe、虚拟化后端、CPU 可见能力及指令探针、复现差异、部署步骤、日志/检查、人工结果、未验证范围和剩余实机测试建议。报告版本固定，不因后续模板变更而改变。
- [ ] P6-11 结论分开保存：预检结论、环境复现结论、部署执行结论、自动检查结论、人工验收结论、最终报告结论。最终 `PASS_IN_SCOPE / CONDITIONAL / FAILED / INCOMPLETE`；硬性不满足或必需检查失败不能签发通过；关键未知或人工未完成不能签发最终无条件通过。TCG 明确限定模拟功能验证，不出具真实硬件性能/认证结论。
- [ ] P6-12 支持环境模板复制/版本化、验证历史查询、兼容性矩阵、常见问题与修复方案记录（最小实现：结构化标签/检索和报告关联）。矩阵必须区分已验证、未验证、失败和条件通过，且按实际产品版本/制品/环境组合/后端显示。

**验收：** 操作人员不需要手敲 QEMU 命令即可从 Web 完成一次完整任务；浏览器能访问真实 Guest 应用；页面刷新/断线可恢复状态；报告可下载且与实际证据一致；不允许只提交截图或 UI demo。

## 11. P7 — 安全、可靠性、部署与工程质量

- [ ] P7-01 权限：所有 API、文件、SSE、终端与预览的项目隔离；验证 IDOR、任意路径、SSRF、命令注入、跨项目越权、密钥泄露和上传恶意归档等负向场景。验证失败不得靠关闭鉴权或网络限制处理。
- [ ] P7-02 隔离：KVM Guest 无宿主机敏感挂载/管理接口；Agent 最小权限；TCG 外层隔离、可信制品准入与资源限制；拒绝任意宿主机 Shell；配置、制品和镜像来源可追溯。
- [ ] P7-03 可靠性：Worker kill、Agent 重启、数据库暂时不可达、SSH 断线、Guest 崩溃、上传中断、磁盘不足、取消任务、重复创建、租约过期、清理失败和预览过期测试。通过 fencing/对账防止旧 Worker 写入新任务状态。
- [ ] P7-04 资源：限制并发 VM/TCG、vCPU、固定内存、磁盘实际占用与虚拟配额；任务 TTL、日志轮转、磁盘告警；验证 1/2/4 并发的实际耗时和资源占用（若机器不允许更高并发，记录真实上限）。
- [ ] P7-05 可观测性：结构化日志、trace_id/job_id/sandbox_id、任务阶段耗时、队列积压、Guest 启动失败、存储水位、Worker/Agent 健康；基础 `/metrics` 便于 Prometheus/Grafana 接入，不强制独立观测集群。
- [ ] P7-06 交付部署：Linux Host 前置检查脚本、依赖安装指南、Host Agent systemd 配置、Compose、`.env.example`、Nginx、数据库迁移、镜像导入、离线部署/升级/备份/恢复文档。不得包含默认弱密码、真实密钥或不必要的公网依赖。
- [ ] P7-07 备份与升级：数据库与必要制品/模板元数据一致性、镜像/制品校验、密钥独立管理、升级任务暂停、版本兼容、恢复演练。不要默认保存所有临时 VM RAM/磁盘快照。
- [ ] P7-08 完成单元、集成、E2E 测试，检查代码质量和依赖许可证；平台核心模块禁止 TODO 空实现、mock 路由或测试硬编码状态。输出构建产物（采集器、平台镜像/安装包、版本清单）及实际运行说明。

## 12. P8 — 端到端验收（最终强制门禁）

### 12.1 验收矩阵

| ID | 必须执行的场景 | 通过证据 |
|---|---|---|
| AT-01 | Linux 采集、离线导出、导入与两次快照比较 | 实际脱敏 JSON、字段状态、差异 API/UI、采集时间 |
| AT-02 | 产品制品识别、契约发布及兼容性预检 | 真实镜像/ELF 元数据；规则明细与版本 |
| AT-03 | AMD64 制品对 ARM64 目标的硬性冲突；关键事实缺失 | BLOCKED/UNVERIFIED 结果，不允许目标通过 |
| AT-04 | x86 同架构 KVM + 不同可用 CPU model/feature | 实际 domain 配置、Guest flags、指令探针分别记录；不能默认隐藏=禁止 |
| AT-05 | x86 Host → ARM64 TCG 完整 Guest | Guest ARM64 内核、目标架构应用实际运行、隔离和局限；不可用则 BLOCKED |
| AT-06 | OS/内核/文件系统/安全策略/容器环境复核 | Customer 与 Guest 快照、关键差异阻断及非关键差异证据 |
| AT-07 | 真实 Docker Compose 产品部署 | 制品哈希、Guest 内镜像/容器、实际 HTTP 响应、日志 |
| AT-08 | 真实原生产品部署（不同干净 Guest） | 安装包/脚本哈希、systemd/进程、HTTP、日志 |
| AT-09 | 失败路径：缺依赖、端口冲突、服务退出、健康检查失败 | 具体失败步骤/证据；修复后新 attempt 可追溯 |
| AT-10 | Guest 文件/终端/浏览器访问与人工验收 | 实际文件、终端会话、应用响应及人工记录；未人工验收则 INCOMPLETE |
| AT-11 | 报告、环境模板、重复验证 | 下载报告、完整引用/差异/限制、从模板重建新 Guest 的记录 |
| AT-12 | Worker 异常恢复、取消、磁盘不足与资源清理 | 状态转换/事件、孤儿 VM/overlay/端口检查 |
| AT-13 | 两项目隔离、Guest 越权、防止预览 SSRF 与宿主机注入 | 正负向测试结果，禁止访问的请求真实被拒绝 |
| AT-14 | 从干净 Linux Host 按 README 部署平台 | 安装命令、版本、健康状态、Web E2E 证据及备份恢复记录 |

### 12.2 首期支持矩阵要求

至少计划 x86_64 KVM 与 ARM64 TCG 两类验证路径，至少两种可合法获得的 Linux 发行版或版本组合。首期建议先用 Ubuntu/openEuler 等可获得镜像跑通工程链路，再验证客户实际麒麟、统信等版本。前者成功不能替代后者。支持矩阵逐行包含：Host arch、目标 arch、CPU model、OS/完整 kernel、后端、QEMU/libvirt 版本、Docker/native 方式、功能检查、实机与否、结果、证据、限制。

### 12.3 必须保留真实证据

- 以 `artifacts/test-evidence/<run-id>/` 或等效目录保存脱敏证据、JSON、日志、截图、命令与退出码、测试时间、代码提交号、制品哈希、环境版本。
- 统一证据索引记录每个 AT/阶段任务的实际执行机器、命令、结果与文件路径。测试失败、跳过及 BLOCKED 也要记录。
- 可提供自动化 smoke fixture（例如真实 HTTP 后端 + Web 前端 + 数据写入；离线 Docker Compose 和原生包/脚本两个版本），但仅证明平台链路，不等同公司正式产品验证。
- 正式验收需要至少一套公司真实 Docker 交付包、一套公司真实原生交付包，以及实际客户环境报告和人工验收。未提供时不得将样例测试替代，发布状态为“工程闭环已验证（样例），真实业务验收待完成”。

## 13. 核心接口、任务状态与数据约束

### 13.1 最小 REST API 目录

统一 `/api/v1`，长任务返回 HTTP 202 与 `job_id`，错误结构为 `error_code, message, details, request_id`，所有资源按项目授权。

| 方法/路径 | 职责 |
|---|---|
| POST `/environment-reports/import` | 导入并校验环境报告 |
| GET `/environment-profiles/{id}/snapshots` | 快照历史与详情 |
| POST `/environment-diffs` | 对比快照 |
| POST `/products`、`/products/{id}/versions` | 产品与版本 |
| POST `/artifacts/upload-sessions` | 创建上传会话；补充 chunk/status/complete/download 接口 |
| POST `/product-versions/{id}/contracts`、`/contracts/{id}/publish` | 契约与版本发布 |
| POST `/product-versions/{id}/recipes` | 部署配方 |
| POST `/compatibility-runs`、GET `/compatibility-runs/{id}` | 分析与证据 |
| GET `/reproduction-plans/{id}`、POST `/reproduction-plans/{id}/confirm` | 复现计划确认 |
| POST `/os-images`、`/sandbox-templates` | 镜像与模板 |
| POST `/sandboxes`、GET `/sandboxes/{id}` | 创建与查看沙箱 |
| POST `/sandboxes/{id}/start`、`/stop`、`/reset`、`/snapshots` | 生命周期与快照 |
| DELETE `/sandboxes/{id}` | 清理沙箱 |
| GET/POST `/sandboxes/{id}/files`、POST `/sandboxes/{id}/terminal-sessions` | 受控文件/终端 |
| POST `/sandboxes/{id}/preview-sessions` | 受控预览授权 |
| POST `/deployment-runs`、GET `/deployment-runs/{id}` | 部署与状态 |
| POST `/deployment-runs/{id}/checks`、`/acceptance`、`/reports` | 检查、人工验收、报告 |
| GET `/jobs/{id}`、`/jobs/{id}/events`、POST `/jobs/{id}/cancel` | 状态、SSE、取消 |
| GET `/reports/{id}`、`/reports/{id}/download` | 报告查看/下载 |
| GET `/execution-nodes`、`/resources`、`/audit-logs` | 节点能力、资源和审计 |

表中路径为接口目录简写；实现必须补齐 GET 列表/详情、必要编辑、状态机权限校验及分页。以实际 OpenAPI 为准并提供 API 测试。

### 13.2 状态机

```mermaid
flowchart LR
    A[准备] --> B[预检]
    B -->|硬性冲突| X[阻断/整改]
    B -->|可进入验证| C[复现计划]
    C --> D[创建 Guest]
    D --> E[环境复核]
    E -->|关键差异| X
    E -->|满足门禁| F[真实部署]
    F --> G[自动检查]
    G --> H[人工验收]
    H --> I[报告归档]
    D --> J[失败/人工恢复]
    F --> J
    G --> J
    X --> I
    J --> I
```

- Job 状态：`QUEUED / CLAIMED / RUNNING / WAITING_USER / CANCEL_REQUESTED / SUCCEEDED / FAILED / TIMED_OUT / CANCELLED / NEEDS_MANUAL_RECOVERY`，清理状态独立。等待人工时释放 Worker 租约但保留必要沙箱预留。
- VM 生命周期与环境复现门禁、业务验收状态独立。HTTP 200 或 Job SUCCEEDED 只表示动作成功，不表示软件兼容。
- 阶段状态更新与事件写入必须事务化；外部操作以 operation_id 关联，并在重启恢复时查询实际资源，避免数据库状态领先真实执行。

## 14. 最终交付物与 Trae 停止条件

- [ ] 可运行源码与锁定依赖；Go 采集器 Linux amd64/arm64 构建产物（区分已编译与实际运行验证）。
- [ ] Linux 平台部署包、Host Agent、Compose、配置模板、数据库迁移、安装与离线操作指南。
- [ ] 环境画像 Schema/字段字典、部署契约 Schema、兼容性规则、CPU capability 字典、复现计划 Schema、示例制品/Recipe。
- [ ] 完整 Web 管理界面、真实 KVM/TCG 执行路径、Docker 与原生适配器、应用预览、报告与模板。
- [ ] 可重复运行的自动化测试脚本、真实环境验收脚本、测试证据、支持矩阵、未覆盖项和资源容量测试。
- [ ] `docs/PROGRESS.md` 所有任务实际状态；`docs/ADR.md`、`docs/POC.md`、`docs/SUPPORT_MATRIX.md`、`docs/TEST_EVIDENCE.md`、用户手册、运维手册。
- [ ] `docs/FINAL_DELIVERY.md`：完成模块、运行方式、实测结果、架构/OS 支持组合、未完成/阻塞原因、已知缺陷、安全边界及后续验证事项。

**只有全部首期必需门禁通过、可在真实 Linux 环境重复部署并运行、端到端验收证据完整时，才能宣告首期完成。** 人工验收、客户真实制品、目标硬件或授权缺失则如实记录 BLOCKED/INCOMPLETE，并列出解除阻塞的具体条件；不得将技术 PoC、模拟器启动、样例部署或单元测试通过等同于正式产品交付成功。无需等待外部条件才能继续实施其他可行任务，但不得无限循环执行无意义任务。

## 15. 官方参考资料（预研时按实际版本核对）

- QEMU system emulation：https://www.qemu.org/docs/master/system/introduction.html
- QEMU/KVM CPU models：https://qemu-project.gitlab.io/qemu/system/qemu-cpu-models.html
- libvirt Domain XML / CPU model：https://libvirt.org/formatdomain.html#cpu-model-and-topology
- Linux KVM API：https://www.kernel.org/doc/html/latest/virt/kvm/api.html
- QEMU TCG translator internals：https://www.qemu.org/docs/master/devel/tcg.html
- QEMU security model（特别阅读非虚拟化/TCG 场景）：https://www.qemu.org/docs/master/system/security.html
- Troubleshoot host collectors/analyzers：https://www.troubleshoot.sh/docs/host-collect-analyze/overview/
- Troubleshoot 源码与许可证：https://github.com/replicatedhq/troubleshoot
- Docker multi-platform builds：https://docs.docker.com/build/building/multi-platform/
- OCI image specification：https://github.com/opencontainers/image-spec
- PostgreSQL SELECT locking / SKIP LOCKED：https://www.postgresql.org/docs/current/sql-select.html

---

**执行摘要：先用真实实验确认能做什么，再构建从客户环境画像到真实部署验证的完整产品。平台的价值不是虚拟机数量，而是可信的兼容性证据、可复用环境和更低的交付成本。**

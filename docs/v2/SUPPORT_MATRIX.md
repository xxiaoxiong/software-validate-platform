# 第二轮支持与证据范围

当前工程环境为 Windows 11、Docker Desktop/WSL2、PostgreSQL 16 以及授权的 libvirt/KVM 执行节点。三种桌面尺寸通过实际 Chrome 操作。源镜像、运行记录与下载摘要保存在项目的可审查证据目录。

|系统与后端|启动与复采|配置与执行|范围|
|---|---|---|---|
|Ubuntu 22.04.5，AMD64 KVM|核验镜像 SHA-256、启动、固定 SSH 身份、采集快照和清理，内核 5.15.0-208-generic|x86-64-v2/v3 CPU 指令实测。时区及 vm.swappiness 重启后保持。原生与 Docker 独立 Guest 样例|本机授权 KVM 节点。[镜像校验](../../artifacts/v2/test-evidence/browser-image.json) · [CPU](../../artifacts/v2/test-evidence/cpu-baselines.json)|
|Ubuntu 24.04.5，AMD64 KVM|真实启动及复采，内核 6.8.0-155-generic。干净控制面离线安装、重启和实际 Chrome 各阶段共 29 项通过|实测迁移头 e1b72af937c4、备份恢复、替代端口、十个入口、采集器下载、快照导入、OCI 分析与配方发布。样例应用的签验依赖 Ubuntu 22.04 链路|受控虚拟化 Linux。[本轮 Ubuntu 24.04 证据](../../artifacts/v2/test-evidence/clean-linux-e1-recipes-noble/result.json)|
|Ubuntu 22.04.5，ARM64 TCG|独立隔离容器及外层 KVM，内层实测 aarch64 和 5.15.0-208-generic，SSH、采集、启动、停止、重置与清理|受信 Python 样例 HTTP 和实际持久写入通过，始终标记 DEGRADED|功能诊断。物理 ARM、性能与硬件能力仍需独立实测。[隔离诊断](../../artifacts/v2/test-evidence/arm64-tcg/result.json)|
|Rocky Linux 9.9，AMD64 KVM|签名镜像启动、SSH、复采和清理通过，实测内核 5.14.0-741.22.1.el9_9.x86_64|官方 tree RPM 完成离线验签、安装、重启复查。SELinux Enforcing 与原生 HTTP 检查通过|工程样例。[启动证据](../../artifacts/v2/test-evidence/rocky-9.9-guest.json) · [RPM 证据](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json)|
|国产 Linux、物理 ARM、客户硬件|等待合法镜像、授权节点、CPU/内核与环境采集|等待实际包管理生态与交付适配实测|正式客户范围 BLOCKED|

|交付方式|运行与网络边界|实际签验|
|---|---|---|
|离线 Docker Compose|Ubuntu AMD64 KVM 通过离线 Docker 引擎和镜像加载，Nginx 样例的自动检查和受控预览访问通过|工程样例签验 PASS_IN_SCOPE。[报告证据](../../artifacts/v2/test-evidence/browser-docker.json)|
|原生 Python/SQLite|Ubuntu AMD64 KVM 独立部署，实际浏览器写入计数并刷新保留|工程样例签验 PASS_IN_SCOPE。[报告证据](../../artifacts/v2/test-evidence/browser-validation.json)|
|实际客户 Docker/原生包|待两类交付包、离线依赖、对应契约与脱敏报告；RPM 与公司多容器生产组合尚需实测|待指定验收人员和真实业务步骤，正式发布 BLOCKED|

干净 Ubuntu 22.04.5 Linux Guest 的控制面离线安装、备份恢复、改端口、重启和 Chrome 复测共 29 项通过。生产目标为独立物理 Linux 节点，部署与授权需独立验收。[清洁部署](../../artifacts/v2/test-evidence/clean-linux-e1-recipes-jammy/result.json) · [复测入口](TEST_EVIDENCE.md)

## 环境复现能力

|因素|程度|输入、实测和失败反馈|
|---|---|---|
|架构与 CPU 指令|可执行|节点提供 KVM、TCG 和基线允许表。真实 Guest 记录 CPU 特性可见性与指令结果。关键基线缺失时计划阻断，隔离跨架构维持诊断范围。[CPU 样本](../../artifacts/v2/test-evidence/cpu-baselines.json)|
|系统和内核|部分|系统镜像使用登记摘要，核验启动后的系统及内核。不同系统阻断，内核实际差异进入计划和部署门禁。核验由合法基础镜像提供，受控更换内核仍待完成。[镜像校验](../../artifacts/v2/test-evidence/browser-image.json) · [计划与实机结果](../../artifacts/v2/test-evidence/planned-profile.json)|
|时区与 sysctl|可执行|从快照形成版本化计划，Guest 执行并复测时区、`vm.swappiness`，记录请求、应用、测量和命令退出。失败为 BLOCKED，经启动复核实际值。经批准的非关键调整在报告中保留客户目标与 Guest 实测，关键参数调整被拒绝。[样本](../../artifacts/v2/test-evidence/guest-system-profile.json) · [失败门禁](../../artifacts/v2/test-evidence/planned-profile.json) · [双节点与归档实测](../../artifacts/v2/test-evidence/browser-reproduction-revision.json)|
|数据盘与挂载|部分|支持一块独立数据盘和一个挂载点。使用 `findmnt` 和 `lsblk` 记录设备、文件系统和容量；实际 XFS 在重启和重置后再次测量。多挂载和客户权限组合待验证。[ext4](../../artifacts/v2/test-evidence/planned-profile.json) · [5 GiB XFS](../../artifacts/v2/test-evidence/offline-deb-provisioning.json)|
|容器运行时及依赖|部分|隔离 Ubuntu KVM 实测固定摘要的 Docker 27.5.1 和 Compose，Ubuntu KVM 实测 22.04 与 24.04 AMD64 固定 DEB，Rocky KVM 实测 9.9 官方签名 RPM。ARM64 DEB 安装、公司签名资产和更多 Docker 版本仍待实测。[离线 Docker](../../artifacts/v2/test-evidence/browser-recipe-inputs.json) · [DEB](../../artifacts/v2/test-evidence/offline-deb-provisioning.json) · [RPM](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json)|
|系统库和语言运行时|只可观测|采集器和契约可读 glibc 等已采集事实，原生样例使用系统提供的 Python。未建立受控替换系统库和语言包的资产与回退机制。[原生样例](../../artifacts/v2/test-evidence/browser-validation.json)|
|SELinux、AppArmor 与权限|部分|Ubuntu 实测 AppArmor，Rocky 实测 SELinux Enforcing 及重启后的状态。客户策略资产、策略等效性和用户权限组合仍待现场验证。[AppArmor](../../artifacts/v2/test-evidence/planned-profile.json) · [SELinux](../../artifacts/v2/test-evidence/rocky-9.9-guest.json)|
|网络与外部设备|部分|实际节点建立独立网络并控制中继；未获授权的外部依赖保持阻断或未验证。物理设备直通及真实性能验证超出当前能力。[隔离诊断](../../artifacts/v2/test-evidence/arm64-tcg/result.json)|

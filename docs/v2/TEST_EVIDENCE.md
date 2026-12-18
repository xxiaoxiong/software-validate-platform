# 第二轮复测入口

本轮证据位于 artifacts/v2，控制面为现有 Windows Docker Desktop 专用项目 vvplocal，执行节点 vvp-lab。开发账户由 artifacts/work/run.env 的环境变量读入。勿记录密码、短时票据、预览 URL、原始客户证据。Python 助手依赖项目测试环境、httpx、Playwright 和真实 Chrome。数据库回归仅使用 vvp_test。

|检查|入口|可复核结果|
|---|---|---|
|旧版 UI 基线|scripts/p6/browser_acceptance.py|screenshots/before，十页与单独登录截图|
|三尺寸新工作台|scripts/v2/browser_workbench.py|test-evidence/browser-workbench.json，共 9 组检查、37 张截图；按最新日志确认|
|125% 等效工作区、长标题和长队列|scripts/v2/browser_visual_density.py|test-evidence/browser-visual-density.json，三尺寸 36 张基础图，十组文字色对及焦点恢复，实际队列 192 条中翻阅 60 条|
|真实资产准备|scripts/v2/browser_assets.py|test-evidence/browser-assets.json，真实采集报告、契约草稿编辑与发布摘要、版本及配方历史|
|系统镜像实测|scripts/v2/browser_image.py|test-evidence/browser-image.json，任务 134 在节点 1 校验实际镜像摘要、启动 Ubuntu KVM、实测快照 77 并清理|
|真实 KVM 沙箱工作区|scripts/v2/browser_guest.py|test-evidence/browser-guest.json，Guest 204 实际快照、PTY、重放拒绝、终端会话限额、文件 SHA-256、独立源预览与刷新、两轮停止与启动、重置后文件消失、实际删除及覆盖盘清理|
|验证证据界面|scripts/v2/browser_evidence_views.py|test-evidence/browser-evidence-views.json。实际矩阵单元格、未知组合，问题记录写入、编辑、复制和证据跳转|
|项目角色与配额|scripts/v2/browser_admin.py|test-evidence/browser-admin.json。管理员与三个不同项目角色通过 Chrome 实测，临时账号停用，项目沙箱 0 配额在实际 Worker 准入时拒绝并清理|
|大文件分片|scripts/v2/browser_transfer.py、scripts/v2/browser_transfer.py 5|test-evidence/browser-transfer.json、browser-transfer-5gib.json。1 GiB 与 5 GiB 随机数据暂停、刷新、续传及流式下载校验|
|Guest 文件往返|scripts/v2/guest_transfer.py|test-evidence/guest-transfer.json，1 GiB 从制品库复制入 Guest，再经 SFTP 流式下载。双方摘要一致；写入 7.42 秒，下载 225.06 秒，已清理 Guest|
|Guest 大文件读优化|scripts/v2/guest_transfer.py 5|test-evidence/guest-transfer-5gib.json。512 KiB 有界读取及最多 16 个并行块请求；5 GiB 写入 37.08 秒，下载 255.56 秒，摘要一致，Guest 已清理|
|Guest 配置实测|scripts/v2/guest_profile.py|test-evidence/guest-system-profile.json，目标/应用/测量/重启/清理|
|客户事实到实际配置及门禁|scripts/v2/planned_guest_profile.py|test-evidence/planned-profile.json。真实 Guest 快照导入后生成计划，复采验证时区与 sysctl 并完成原生部署；无法应用的时区实测退出，部署返回 409|
|同架构 CPU 基线|scripts/v2/cpu_baselines.py|test-evidence/cpu-baselines.json。V2 实际规划 v2/v3，执行 AVX2 与 AES，两个独立 Guest 中分别采集真实快照并清理|
|隔离跨架构诊断|scripts/p4/tcg_platform.py|test-evidence/arm64-tcg。实测独立隔离容器无默认路由、真实 ARM64 Guest 应用写入、生命周期与清理，维持 DEGRADED|
|真实诊断签验门禁|scripts/p4/tcg_platform.py 配合 scripts/p4/tcg_api_inner.py|test-evidence/arm64-tcg-report。实际 ARM64 样例只作诊断，唯一必测项根据真实 HTTP 与持久计数记录通过，签验仍返回 409，实际归档 INCOMPLETE，外层 KVM Guest 已清理|
|真实原生部署|scripts/v2/browser_validation.py|test-evidence/browser-validation.json，任务 15、Guest 177，真实预览错误项、单项通过、完整签验分别生成报告 9、10、11。浏览器写入后刷新保留，三版下载摘要及资源清理均通过|
|任务恢复与幂等|scripts/v2/browser_task_continuity.py、scripts/v2/workflow_evidence.py|同任务双击、重新登录、断网重试和项目切换在实际 Chrome 通过。两个实测任务的 Guest 复采各 104 项，核对了制品摘要与报告 ID|
|历史快照搜索与绑定隔离|scripts/v2/browser_binding.py|test-evidence/browser-binding.json。Chrome 通过编号找到不在首批结果的实际客户快照，修改绑定后当前计划清空，版本 1 的原计划仍保留。直接 API 拒绝旧尝试和错误快照|
|真实 Docker 部署|scripts/v2/browser_validation.py docker|test-evidence/browser-docker.json，任务 16、Guest 179，离线 Compose 启动、Chrome 访问 Nginx、必测签验、报告 12 的 HTML 下载摘要与清理均通过|
|部署日志、重查与详情|scripts/v2/browser_validation.py docker --verify-step-logs|[实测证据](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json)包含任务 68 的 Docker 运行 32，部署仍为 RUNNING 时已读取完成步骤日志，15 个步骤事件按序，复制摘要一致。运行 23 的失败日志保留实际退出码 5，另一项目读取返回 404。检查任务 481 形成两轮结果且原部署不变。Docker 准备探测保留退出码 3 并提醒关注，离线安装随后真实成功。报告 14 范围内通过并清理 Guest 210|
|真实检查的必需与可选|scripts/v2/browser_validation.py native --verify-check-types|[实测](../../artifacts/v2/test-evidence/browser-deployment-check-types.json)中原生 Guest 215 执行 5 项必需检查和 1 项可选文件检查，Chrome 与 API 对照发布配方。已清理的运行 32 禁止点击重查，直接 API 对已清理 Guest 返回 409。实际验收保留失败、未完成和通过三版报告|
|原生故障与重验|scripts/v2/validation_recovery.py|test-evidence/validation-recovery.json。任务 8 的第一个 Guest 服务真实退出并保留 FAILED 报告。第二个 Guest 使用相同摘要和修正配方实际部署成功，报告保持 INCOMPLETE，旧版本重放返回 409|
|真实安装、取消和超时|scripts/v2/managed_deployment.py|test-evidence/managed-deployment.json。隔离真实 KVM 的原生与 Docker 成功，取消和超时均确认停止对应 systemd 单元，任务 NEEDS_MANUAL_RECOVERY，部署 UNKNOWN，四台 Guest 全清理|
|Agent、Worker、数据库故障|scripts/v2/recovery_faults.py|test-evidence/recovery-faults.json。独立栈停止 Agent 后恢复，域保持运行；杀掉 Worker 后真实步骤未重放，尝试数为 1；停止数据库期间存活 200、就绪 503，数据库恢复后就绪 200，实际 Guest 清理|
|短时预览撤销与到期|scripts/v2/preview_expiry.py|test-evidence/preview-expiry.json。实际应用可访问。独立 Agent 停止期间，撤销返回 202 且旧链接立即 403，真实 TTL 到期后同样返回 403，保留原中继。Agent 恢复后实际端口释放并复用，新链接可访问，旧链接仍拒绝|
|真实应用预览路由|scripts/v2/browser_preview_routes.py，安装到隔离 Guest 的 fixtures/smoke/preview.py|[浏览器实测](../../artifacts/v2/test-evidence/browser-preview-routes.json)通过站内重定向、相对 CSS 和 JS，真实上传 96 KiB 并接收 WebSocket 摘要。页面刷新后从 Guest 文件重新读取相同摘要。浏览器和 Guest 的 Cookie 均未透传，预览源访问管理 API 为 404，撤销后 403|
|单次读取票据与事件断线恢复|scripts/v2/browser_read_tickets.py|test-evidence/browser-read-tickets.json。Chrome 用请求头票据读取真实快照原文、制品、归档报告和 Guest 文件，核对下载摘要。真实 KVM 任务断网后补齐完整事件。用错用途、撤销、自然到期及重放均拒绝|
|SSH 断连、覆盖盘删除故障和磁盘超限|scripts/v2/recovery_ssh.py、scripts/v2/recovery_cleanup.py、scripts/v2/recovery_enospc.py|test-evidence/recovery-ssh.json、recovery-cleanup.json、recovery-enospc.json。独立节点真实中断活动 SSH，退出结果缺失时任务进入人工恢复。覆盖盘删除故障后保留配额，重试释放。2 MiB 私有挂载真实耗尽空间，qemu-img 因 ENOSPC 启动失败，后续核对网络、转发规则、域及文件均恢复|
|源码检查|scripts/ci/local.ps1 的 Check、npm run typecheck|test-evidence/current-ci.log、current-typecheck.log、current-frontend-build.log|
|迁移与运行|Compose 专用栈上构建并重启 backend 与 worker|test-evidence/current-local-compose.log，数据库迁移增量已执行|
|真实升级回滚|scripts/p7/upgrade_rollback_evidence.py，环境参数 VVP_DRILL_EXPECTED_HEAD=f1a84ce30d7b|test-evidence/upgrade/result.json。独立栈由 d4e6f8a1b2c3 升至 f1a84ce30d7b，回退旧镜像并恢复升级前快照，14 项通过|
|本轮最新迁移升级回滚|scripts/p7/upgrade_rollback_evidence.py，环境参数 VVP_DRILL_EXPECTED_HEAD=b709a64fd812|test-evidence/upgrade-b709a64fd812/result.json，真实更换镜像和迁移头，14 项通过并清理独立资源|
|初始平台准备|scripts/v2/recovery-lab.ps1 Start 后执行 scripts/v2/browser_initial_setup.py|test-evidence/browser-initial-setup.json。独立空库中，Chrome 完成项目、节点登记同步、镜像登记与真实启动采集清理、环境模板。另存四张交互截图及独立资源清理日志|
|同一空项目到报告|独立空库完成准备后，用 `browser_assets.py --project 1 --native-delivery` 创建实测资产，再运行 `browser_validation.py native --record-video --sample`|test-evidence/browser-empty-native-delivery.json。按同一个项目实际写入环境快照、制品、契约与配方，预检 PASS、KVM 复现 VERIFIED、部署 SUCCEEDED。真实预览写入刷新后保留，签验后形成第三版 PASS_IN_SCOPE。三版 HTML、真实绑定与 SHA-256 保存在项目证据目录，两个页面录像以 1440×900 保存|
|账号密码管理|scripts/v2/browser_password_change.py，Chrome 登录临时查看者账号|test-evidence/browser-password-change.json。确认不一致、旧密码错误和校验响应脱敏均通过，实际修改后退出，旧密码 401，新密码 200，按 Escape 回到账号菜单。测试账号已停用|
|Ubuntu DEB 与 XFS|scripts/v2/offline_guest_packages.py，Windows Docker Desktop 的授权 AMD64 KVM 节点|test-evidence/offline-deb-provisioning.json。Guest #190 安装固定版本 tree，实测 `/data` 为 5 GiB XFS，重启、重置和实际原生 HTTP 检查通过。Guest #191 的 x11-utils 缺真实依赖，部署返回 REPRO_GATE_BLOCKED，两个 Guest 均完成清理|
|Ubuntu Noble DEB|scripts/v2/noble_guest_dependencies.py|test-evidence/offline-noble-deb.json，Guest #201 从实测 Noble 基础镜像启动。在无网络事务内安装 tree 2.1.1-2ubuntu3.24.04.2，复采版本与摘要匹配，暂存、域及覆盖盘已清理。签名 APT 来源及许可证见 offline-deb-noble-source.log 和 offline-dependencies/tree-noble-copyright.txt|
|GB 级传输峰值|独立 Docker/KVM 栈，scripts/v2/transfer_resource_peaks.py，Chrome、多段传输、实际 cgroup 与磁盘块计数|test-evidence/transfer-resource-peaks/result.json，四阶段共 508 个样本。5 GiB 浏览器阶段约 112.73 秒，Chrome 进程工作集合计峰值约 923 MiB，API 匿名内存约 111 MiB。5 GiB Guest 阶段约 374.86 秒，覆盖盘峰值约 5.10 GiB，最后清零。分别记录文件缓存和工作集，未用系统设置上限替代测量|
|Guest 目录、复制和下载取消|scripts/v2/browser_transfer_cancellation.py，真实 Chrome 和 KVM Guest|test-evidence/browser-transfer-cancellation.json，按路径导航切换目录，403 后当前传输目标保持。5 GiB 复制写入期间取消后确认最终文件与暂存均不存在，重试核对原摘要。Chrome 取消下载后重新读取并核对摘要，Guest #199 已清理|
|上传有效期和清理|独立 Worker，scripts/v2/upload_expiry.py，TTL 30 秒、周期 2 秒|test-evidence/upload-expiry.json，空闲 32.39 秒后观测过期与 `.part` 消失。近期分片保留会话，已发布制品拒绝取消且再次下载的摘要一致|
|实际出站及权限|scripts/v2/guest_egress_matrix.py、scripts/v2/project_policy_matrix.py|test-evidence/guest-egress-matrix.json 和 project-policy-matrix.json。按指定 IP 与端口放行的规则在真实 KVM 停启后保持。四角色按有效项目权限操作，跨项目制品与票据拒绝、成员撤销立即生效。独立环境两轮清理日志分别为 transfer-peaks-lab-stop.log 和 upload-expiry-lab-stop.log|
|DEB 来源校验|Ubuntu Jammy APT 签名索引、`apt-get download` 与 `sha256sum -c`，包版权置于 `artifacts/v2/offline-dependencies`|test-evidence/offline-deb-source.log、offline-deb-arm64-source.log、offline-deb-missing-source.log、offline-deb-xfs-source.log。错误 SHA-256、架构、发行版及不存在的制品均在模板创建时拒绝|
|干净 Ubuntu 离线部署|scripts/p8/at14_clean_guest_deploy.py 配合 scripts/v2/browser_clean_linux.py，顺次验证 `offline-b709-locked`|test-evidence/clean-linux-locked-jammy/result.json、clean-linux-locked-noble/result.json，两台独立 KVM Guest 在 b709a64fd812 迁移头均通过 29/29 项。重启后 Chrome 登录、十功能入口、真实快照导入均通过|
|节点并发|scripts/p7/concurrency_capacity.py|test-evidence/concurrency/result.json，1/2/4 沙箱约 36/62/129 秒。5 个 2 vCPU 沙箱提交时 4 个启动，第 5 个据 8 vCPU 配额拒绝。节点统计按任务结束取样|
|离线发行清单|scripts/p8/package_offline.py、scripts/v2/release_inventory.py 与 release_license_evidence.py|test-evidence/offline-inventory-b709-locked.json、offline-license-b709-locked.json。归档 manifest 校验 3 个镜像 ID、43 个 Python 运行包、30 个前端运行包、222 个系统包、Go 构建元数据、静态 Docker 版本及 3 个发行组件摘要。直接依赖、构建依赖和两个锁文件以归档内字节为准|
|Linux AMD64 从源码构建|scripts/ci/build.sh|test-evidence/linux-source-locked.log。独立 Linux 容器使用 Node 22、Go 1.24，从清洁源码构建两种采集器、Agent 和完整 Vite 前端并执行类型检查，记录三个二进制与首页摘要|
|验证任务组合筛选|scripts/v2/browser_validation_filters.py，1280×720 Chrome|test-evidence/browser-validation-filters.json。用同一真实任务按客户、产品、状态、阶段和日期筛选，刷新及详情返回保留筛选；旧失败报告未被当作当前状态。独立项目 21 条实际创建的草稿验证跨页、刷新和项目隔离，测试项目已归档|
|总览过滤跳转、配额及部署分页|scripts/v2/browser_dashboard_states.py，1280×720 Chrome|[实测](../../artifacts/v2/test-evidence/browser-dashboard-states.json)核对 4 个待签验和 1 个由实际 ARM64 快照与 AMD64 制品产生的阻断任务。空项目零预留与独立配额分别显示，已归档。真实部署列表第 2 页刷新保持，实际事件与已签验记录可从部署详情进入|
|下载采集器并导入实际采集|scripts/v2/browser_collectors.py 配合 scripts/ci/collector_manifest.py|[实测](../../artifacts/v2/test-evidence/browser-collector-release.json)中两种架构的 Linux ELF 和 SHA-256 均实际核对，摘要过期返回 409。断网 Linux 容器以下载的 AMD64 可执行文件输出 97 条事实，Chrome 上传生成快照 262。列表翻到第二页后刷新仍保持，能找到历史快照 3、查看客户与主机，并跨架构比较|
|部署工作区候选包离线复验|同一 `offline-b709-workspace` 依次启动两个干净 Guest|工作区与总览版本在 [22.04](../../artifacts/v2/test-evidence/clean-linux-workspace-jammy/result.json) 和 [24.04](../../artifacts/v2/test-evidence/clean-linux-workspace-noble/result.json) 各通过 29/29。备份恢复、替代端口、重启后 Chrome 和干净删除都有实际证据。22.04 重启期间首次 SSH 握手断开，探测重试后实际恢复。对应 [候选清单](../../artifacts/v2/test-evidence/offline-inventory-b709-workspace.json) 与 [许可](../../artifacts/v2/test-evidence/offline-license-b709-workspace.json)|
|客户环境候选包离线复验|同一 `offline-b709-environments` 依次启动两个干净 Guest|[22.04](../../artifacts/v2/test-evidence/clean-linux-environments-jammy/result.json) 和 [24.04](../../artifacts/v2/test-evidence/clean-linux-environments-noble/result.json) 各通过 29/29。重启后 Chrome 从实际打包的网关取得两架构采集器并核对摘要。[22.04 下载](../../artifacts/v2/test-evidence/clean-linux-environments-jammy/web-e2e-result.json) · [24.04 下载](../../artifacts/v2/test-evidence/clean-linux-environments-noble/web-e2e-result.json) · [清单](../../artifacts/v2/test-evidence/offline-inventory-b709-environments.json)|
|重复采集与快照差异|scripts/v2/browser_snapshot_diff.py，1280×720 Chrome|[实测](../../artifacts/v2/test-evidence/browser-snapshot-diff.json)包含快照 3 与 262 的 ARM64、AMD64 架构变化。独立 AMD64 快照 261 与 262 的两份实测报告显示 12 项变化、8 项无法判定、77 项一致。两侧 containerd 版本均为 NOT_PRESENT 时显示无法判定，已实测的 CPU 架构保留一致|
|签验证据和不可变归档|scripts/v2/browser_validation.py native --verify-acceptance-evidence，随后运行 scripts/v2/browser_report_print.py|[签验记录](../../artifacts/v2/test-evidence/browser-acceptance-evidence.json)为任务 94、KVM Guest 217、运行 35。截图制品 28 从真实预览取得并在下载后保持相同 SHA-256。缺证据和选测原因分别被拒绝，后续保留通过签验的审计与清单绑定。[审计](../../artifacts/v2/test-evidence/browser-acceptance-audit.json) · [归档和 A4 打印](../../artifacts/v2/test-evidence/browser-acceptance-archive/result.json)|
|Edge 工作台回归|VVP_BROWSER=msedge，scripts/v2/browser_workbench.py 和 scripts/v2/browser_visual_density.py|Edge 159 的三分辨率共 9 组基本检查、37 张常规截图及 36 张 125% 等效布局截图，页面错误为 0。实际队列前三页共 60 个不同任务。[常规](../../artifacts/v2/test-evidence/edge/browser-workbench.json) · [缩放](../../artifacts/v2/test-evidence/edge/browser-visual-density.json)|
|Rocky 9.9 真实启动与 SELinux|核对官方镜像的发布签名及 SHA-256，断网 QEMU 对照启动，scripts/v2/rocky_guest.py 执行正常镜像与沙箱流程|早期基线在有 VGA 的对照中明确报 glibc 缺 x86-64-v2 能力。补齐 CPU 特性后，断网对照确认 BIOS 启动还需要 VGA 设备。两项修正后平台镜像探测 3 完成启动、SSH、采集及清理，Guest 4 首次与停止再启动均实测 SELinux Enforcing 并已清理。[来源校验](../../artifacts/v2/test-evidence/rocky-9.9-verified-source.log) · [第一次启动](../../artifacts/v2/test-evidence/rocky-boot-proof/baseline.log) · [VGA 对照](../../artifacts/v2/test-evidence/rocky-headless-proof/vga.log) · [平台实测](../../artifacts/v2/test-evidence/rocky-9.9-guest.json) · [Rocky 官方镜像](https://download.rockylinux.org/pub/rocky/9.9/images/x86_64/) · [x86-64 psABI](https://gitlab.com/x86-psABIs/x86-64-ABI/-/blob/master/x86-64-ABI/low-level-sys-info.tex)|
|Rocky 9.9 离线 RPM|scripts/v2/rocky_offline_package.py，Chrome 创建模板及查看实际签名，独立隔离 KVM Guest|初轮实际返回 NOKEY，保留失败和清理结果。修正后只使用经过摘要核验的 Rocky 发行公钥，按项目制品摘要暂存，离线验证签名、试运行和安装，精确版本在重启后仍可测，原生服务的 HTTP 检查通过。错误架构、错误摘要和错误发行版返回 409。[NOKEY](../../artifacts/v2/test-evidence/rocky-9.9-rpm-no-key.json) · [实际通过](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json) · [Rocky 发行密钥](https://rockylinux.org/resources/gpg-key-info) · [官方 RPM 目录](https://download.rockylinux.org/pub/rocky/9/BaseOS/x86_64/os/Packages/t/)|
|Ubuntu DEB 暂存与历史 CPU 事实回归|scripts/v2/offline_guest_packages.py，主工作台与本机 KVM，重新使用实际镜像探测的快照|旧样本缺新基线所需的 CPU 标志，复现计划及原生部署明确阻断。用探测任务 506 采集的快照 278 建立目标后，DEB 与 5 GiB XFS 通过安装、重启、重置及实际 HTTP 检查。缺依赖样例仍阻断，相关 Guest 均清理。[历史计划](../../artifacts/v2/test-evidence/offline-deb-historical-cpu-plan.json) · [重新采集和实际回归](../../artifacts/v2/test-evidence/offline-deb-provisioning.json)|
|Git 历史敏感路径核查|`git log --all --name-only` 与 `git ls-files`|test-evidence/git-history-audit.json，仅含路径分类与配置项名。历史有一份环境配置、一枚沙箱 SSH 私钥、三份运行日志与环境报告，当前已全部移出跟踪范围|
|V1 采集及预检回归|scripts/p8/acceptance_core.py，VVP_REPORT_AMD64 与 VVP_REPORT_REPEAT 选择实际离线采集输入|test-evidence/v1-core-current/result.json，12 项通过，包括同一真实 Linux 两次独立采集、导入比较、两种 ELF 识别、契约发布、跨架构阻断、必测事实缺失时 UNVERIFIED|
|V1 Guest 配置、容器及部署失败回归|scripts/v2/planned_guest_profile.py 和 scripts/p5/deployment_evidence.py，独立 PostgreSQL、Worker 和 KVM 节点|[实际复现](../../artifacts/v2/test-evidence/planned-profile.json)记录内核、ext4 与 AppArmor 实测、OS 发行版阻断及内核近似差异。[部署结果](../../artifacts/v2/test-evidence/v1-deployment-regression/result.json) 13 项通过，含 Docker 版本、预期漂移、原生与 Docker 检查、缺依赖、端口冲突、服务退出、错误健康端点、缺离线包及修正后新运行。逐步输出见同目录的 `*-run.json`，两台 Guest 及独立测试栈均已清理|
|V1 同模板重建与报告关联|scripts/v2/template_report_regression.py|[重建与报告](../../artifacts/v2/test-evidence/template-report-regression.json)从模板 1 和同一制品核对出 Guest 96、97 与各自计划、清理及历史报告。报告 9、10、11 重新下载并核对摘要，最终报告回溯到任务、预检、复现计划、Guest、自动部署和两份实际快照|
|已清理沙箱的迟到动作|scripts/v2/template_report_regression.py --repair-historical-guest|[历史终态复测](../../artifacts/v2/test-evidence/historical-sandbox-state.json)根据实际 libvirt 域确认为已删除，启动、停止、重置及快照均返回 409。重复删除成功且原操作记录保持。对应 PostgreSQL 回归和完整源码检查共 95 个后端测试通过|
|强制验收索引|scripts/v2/acceptance_index.py|artifacts/v2/acceptance-index.json。0 全部通过，1 有失败，2 未完成或有明确阻塞。历史 AT 结果不计本轮回归通过|

## 发行依赖核对

- 发行包内实际运行输出核对 Docker CLI 和 Engine 27.5.1、Compose 2.32.4、containerd 1.7.25、runc 1.2.4 和 docker-init 的 Tini 0.19.0。安装包和镜像按 SHA-256 记录。解包清单保存子组件路径与文件长度。[实际版本](../../artifacts/v2/test-evidence/offline-static-versions-rerun.log) · [系统包与归档清单](../../artifacts/v2/test-evidence/offline-license-b709-current.json)
- Docker CLI、Moby、Compose、containerd 和 runc 的对应发布源码主许可证为 Apache-2.0。Tini 对应发布版本的许可证为 MIT。[CLI](https://github.com/docker/cli/blob/v27.5.1/LICENSE) · [Moby](https://github.com/moby/moby/blob/v27.5.1/LICENSE) · [Compose](https://github.com/docker/compose/blob/v2.32.4/LICENSE) · [containerd](https://github.com/containerd/containerd/blob/v1.7.25/LICENSE) · [runc](https://github.com/opencontainers/runc/blob/v1.2.4/LICENSE) · [Tini](https://github.com/krallin/tini/blob/v0.19.0/LICENSE)
- Python 和前端运行包均能读取发行许可声明。Debian 的 109 个系统包均有包内版权文件。Alpine PostgreSQL 镜像的 `.postgresql-rundeps` 安装组元数据未声明许可证，系统包清单保留该项。正式发放前复核子依赖声明与完整 Notice。[镜像内元数据](../../artifacts/v2/test-evidence/offline-license-b709-current.json)
- 初始镜像中的 pip 25.0.1 是 Python 依赖扫描唯一报告命中的包。镜像现以固定 SHA-256 的 pip 26.3.1 安装锁定 wheel，执行 `pip check` 后移除安装工具。针对重建镜像实际安装的 43 个 Python 包再次扫描，报告未发现已知漏洞。`npm audit` 对前端清单也返回零项。[构建实录](../../artifacts/v2/test-evidence/backend-locked-install.log) · [Python 复测](../../artifacts/v2/test-evidence/python-supply-chain-locked.json) · [前端审计](../../artifacts/v2/test-evidence/npm-supply-chain-baseline.json) · [pip 发行与来源证明](https://pypi.org/project/pip/26.3.1/)

## 保留的失败

- 沙箱页面首轮把计划分页对象当作数组，真实浏览器出现视图渲染错误。后续规范化分页响应，并补查控制台错误。
- PTY 首轮请求已返回真实 Guest 输出，测试直接匹配控制字符中的换行失败。校验改为按终端控制序列还原可见字符。
- 1 GiB 首轮收到全部分片，二进制分析把 NUL 字节写入 PostgreSQL JSONB，归档事务无法提交。修复后二进制不保留文本预览，文件入库前保留暂存链接，新轮按真实摘要复核。
- 验证工作区首次恢复时阶段切换过早可用，修复后恢复期间暂停阶段切换。两次尝试的虚机均清理，过程证据保留。
- 首轮干净部署执行时关闭了浏览器段，记录 27/28。下一轮现场转发真实网关并补跑浏览器，验收 29/29。[初轮](../../artifacts/v2/test-evidence/clean-linux/result.json) · [复测](../../artifacts/v2/test-evidence/clean-linux-browser/result.json)
- b709 早期测试使用未装 Playwright 的解释器，浏览器阶段未运行。改用正确解释器后，并行测试中的 22.04 浏览器隧道中断。最新版传输候选包在两台干净 Guest 顺次部署，分别完成 29 项并清理。[解释器失败](../../artifacts/v2/test-evidence/clean-linux-b709-jammy/result.json) · [隧道失败](../../artifacts/v2/test-evidence/clean-linux-b709-jammy-browser/result.json) · [新版复测](../../artifacts/v2/test-evidence/clean-linux-current-jammy/result.json)
- 依赖锁定后，部署配置测试的旧断言仍匹配此前的安装命令。断言更新为检查直接依赖与锁文件共同使用、校验哈希、检查依赖关系和移除 pip，完整本地检查恢复通过。首轮筛选回归发现下拉控件缺少明确的标签关联，改用显式标签后实际 Chrome 通过。[锁测试初轮](../../artifacts/v2/test-evidence/locked-candidate-ci.log) · [锁测试复测](../../artifacts/v2/test-evidence/validation-filter-ci.log) · [筛选初轮](../../artifacts/v2/test-evidence/browser-validation-filters-first.log) · [筛选复测](../../artifacts/v2/test-evidence/browser-validation-filters.json)
- 同模板回归首轮发现 Guest 97 的迟到启动任务将已清理记录覆盖为 ERROR。API 与 Worker 保护删除中的记录及清理终态，节点对账仅在实际域缺失时修复历史记录。[实际终态](../../artifacts/v2/test-evidence/historical-sandbox-state.json) · [源码检查](../../artifacts/v2/test-evidence/sandbox-lifecycle-ci.log)
- 步骤日志首轮在 Windows 剪贴板出现 CRLF，按文本行规范化后与真实归档一致。部署详情首轮轮次选择控件与分区标签匹配冲突，补明确标签并按精确控件重跑后通过。[日志首轮](../../artifacts/v2/test-evidence/browser-deployment-step-logs-first.log) · [详情首轮](../../artifacts/v2/test-evidence/browser-deployment-workspace-first.log) · [复测](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json)
- 两份报告曾因相同的未采集状态把事实归到一致。修复后对照同一批真实 ARM64、AMD64 输入，无法判定由 5 项变为 11 项，50 项实测变更保持。另用独立 AMD64 重复采集复核了同一状态的无实测值。[差异证据](../../artifacts/v2/test-evidence/browser-snapshot-diff.json) · [资产复测](../../artifacts/v2/test-evidence/browser-assets.json)
- 首轮真实取消已经停止 Guest 单元，但事务拒绝从取消中写入人工恢复状态，尝试列宽也不足。修复状态转换及数据库列后，实际取消和超时均写入恢复状态。数据库停止演练首次探测时限 3 秒，服务端约 3.8 秒返回 503；将探测窗口覆盖连接失败时间后实际取得 503/200。[取消首轮](../../artifacts/v2/test-evidence/managed-deployment-lease-expired.json) · [数据库首轮](../../artifacts/v2/test-evidence/recovery-faults-timeout.json)
- 新清理复核首次在注销网络前检查 libvirt 的防火墙规则，导致镜像实测清理返回失败。现在先注销指定网络，再验证 Guest 的隔离和转发规则。覆盘删除故障与干净重试随后经过实测。[首轮](../../artifacts/v2/test-evidence/recovery-cleanup-first.log) · [复测](../../artifacts/v2/test-evidence/recovery-cleanup.json)
- 清洁 Linux 构建首轮的输入复制漏掉 `schemas` 目录，前端契约编辑器无法解析 schema。用完整的受控源码目录重新构建后通过。[首轮](../../artifacts/v2/test-evidence/linux-source-build.log) · [复测](../../artifacts/v2/test-evidence/linux-source-build-retry.log)
- 初轮稳定性实验在十次成功循环后，因与其他授权实验共用 8192 MiB 节点配额，第十一次任务 #175 正确报 `CAPACITY_EXCEEDED`，清理任务 #176 成功。该批不计连续两小时通过。[时间线](../../artifacts/v2/test-evidence/kvm-soak.log)
- 初次读取实测 Ubuntu DEB 的 zstd 控制成员时，解压窗口限制小于该制品实际窗口。显式限制到 32 MiB 并限制解压输出后，使用来自签名索引的同一制品复测通过。[首次完整安装](../../artifacts/v2/test-evidence/offline-deb-first-install.json) · [XFS 扩展复测](../../artifacts/v2/test-evidence/offline-deb-provisioning.json)
- 独立项目复测持续 7233.44 秒，完成 76 个 Guest 的创建、复采、运行与删除，未发现项目预留、虚机域和覆盖盘残留。[结构化采样](../../artifacts/v2/test-evidence/v2-soak-1797406867126.json)

本文件中的浏览器通过范围具体到列出的场景。完整 V2-01～19 与 V1 回归状态以 [逐项进度](PROGRESS.md) 为准。

# 第二轮复测入口

本轮证据位于 artifacts/v2，控制面为现有 Windows Docker Desktop 专用项目 vvplocal，执行节点 vvp-lab。开发账户由 artifacts/work/run.env 的环境变量读入。勿记录密码、短时票据、预览 URL、原始客户证据。Python 助手依赖项目测试环境、httpx、Playwright 和真实 Chrome。数据库回归仅使用 vvp_test。

|检查|入口|可复核结果|
|---|---|---|
|旧版 UI 基线|scripts/p6/browser_acceptance.py|screenshots/before，十页与单独登录截图|
|三尺寸新工作台|scripts/v2/browser_workbench.py|test-evidence/browser-workbench.json，共 9 组检查、37 张截图；按最新日志确认|
|125% 等效工作区、长标题和长队列|scripts/v2/browser_visual_density.py|test-evidence/browser-visual-density.json，三尺寸 36 张基础图，十组文字色对及焦点恢复，实际队列 192 条中翻阅 60 条|
|真实资产准备|scripts/v2/browser_assets.py|test-evidence/browser-assets.json，真实采集报告、契约草稿编辑与发布摘要、版本及配方历史|
|系统镜像实测|scripts/v2/browser_image.py|test-evidence/browser-image.json，任务 134 在节点 1 校验实际镜像摘要、启动 Ubuntu KVM、实测快照 77 并清理|
|真实 KVM 沙箱工作区|scripts/v2/browser_guest.py|test-evidence/browser-guest.json，Guest 181 实际快照、PTY、重放拒绝、终端会话限额、文件 SHA-256、独立源预览与刷新、两轮停止与启动、重置后文件消失、实际删除及覆盖盘清理|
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
|原生故障与重验|scripts/v2/validation_recovery.py|test-evidence/validation-recovery.json。任务 8 的第一个 Guest 服务真实退出并保留 FAILED 报告。第二个 Guest 使用相同摘要和修正配方实际部署成功，报告保持 INCOMPLETE，旧版本重放返回 409|
|真实安装、取消和超时|scripts/v2/managed_deployment.py|test-evidence/managed-deployment.json。隔离真实 KVM 的原生与 Docker 成功，取消和超时均确认停止对应 systemd 单元，任务 NEEDS_MANUAL_RECOVERY，部署 UNKNOWN，四台 Guest 全清理|
|Agent、Worker、数据库故障|scripts/v2/recovery_faults.py|test-evidence/recovery-faults.json。独立栈停止 Agent 后恢复，域保持运行；杀掉 Worker 后真实步骤未重放，尝试数为 1；停止数据库期间存活 200、就绪 503，数据库恢复后就绪 200，实际 Guest 清理|
|短时预览撤销与到期|scripts/v2/preview_expiry.py|test-evidence/preview-expiry.json。实际应用可访问。独立 Agent 停止期间，撤销返回 202 且旧链接立即 403，真实 TTL 到期后同样返回 403，保留原中继。Agent 恢复后实际端口释放并复用，新链接可访问，旧链接仍拒绝|
|单次读取票据与事件断线恢复|scripts/v2/browser_read_tickets.py|test-evidence/browser-read-tickets.json。Chrome 用请求头票据读取真实快照原文、制品、归档报告和 Guest 文件，核对下载摘要。真实 KVM 任务断网后补齐完整事件。用错用途、撤销、自然到期及重放均拒绝|
|SSH 断连、覆盖盘删除故障和磁盘超限|scripts/v2/recovery_ssh.py、scripts/v2/recovery_cleanup.py、scripts/v2/recovery_enospc.py|test-evidence/recovery-ssh.json、recovery-cleanup.json、recovery-enospc.json。独立节点真实中断活动 SSH，退出结果缺失时任务进入人工恢复。覆盖盘删除故障后保留配额，重试释放。2 MiB 私有挂载真实耗尽空间，qemu-img 因 ENOSPC 启动失败，后续核对网络、转发规则、域及文件均恢复|
|源码检查|scripts/ci/local.ps1 的 Check、npm run typecheck|test-evidence/current-ci.log、current-typecheck.log、current-frontend-build.log|
|迁移与运行|Compose 专用栈上构建并重启 backend 与 worker|test-evidence/current-local-compose.log，数据库迁移增量已执行|
|真实升级回滚|scripts/p7/upgrade_rollback_evidence.py，环境参数 VVP_DRILL_EXPECTED_HEAD=f1a84ce30d7b|test-evidence/upgrade/result.json。独立栈由 d4e6f8a1b2c3 升至 f1a84ce30d7b，回退旧镜像并恢复升级前快照，14 项通过|
|本轮最新迁移升级回滚|scripts/p7/upgrade_rollback_evidence.py，环境参数 VVP_DRILL_EXPECTED_HEAD=b709a64fd812|test-evidence/upgrade-b709a64fd812/result.json，真实更换镜像和迁移头，14 项通过并清理独立资源|
|初始平台准备|scripts/v2/recovery-lab.ps1 Start 后执行 scripts/v2/browser_initial_setup.py|test-evidence/browser-initial-setup.json。独立空库中，Chrome 完成项目、节点登记同步、镜像登记与真实启动采集清理、环境模板。另存四张交互截图及独立资源清理日志|
|Ubuntu DEB 与 XFS|scripts/v2/offline_guest_packages.py，Windows Docker Desktop 的授权 AMD64 KVM 节点|test-evidence/offline-deb-provisioning.json。Guest #190 安装固定版本 tree，实测 `/data` 为 5 GiB XFS，重启、重置和实际原生 HTTP 检查通过。Guest #191 的 x11-utils 缺真实依赖，部署返回 REPRO_GATE_BLOCKED，两个 Guest 均完成清理|
|DEB 来源校验|Ubuntu Jammy APT 签名索引、`apt-get download` 与 `sha256sum -c`，包版权置于 `artifacts/v2/offline-dependencies`|test-evidence/offline-deb-source.log、offline-deb-arm64-source.log、offline-deb-missing-source.log、offline-deb-xfs-source.log。错误 SHA-256、架构、发行版及不存在的制品均在模板创建时拒绝|
|干净 Ubuntu 离线部署|scripts/p8/at14_clean_guest_deploy.py 配合 scripts/v2/browser_clean_linux.py|test-evidence/clean-linux-a61-jammy/result.json、clean-linux-a61-noble/result.json，两台独立 KVM Guest 在 a61fb2d539e4 迁移头均通过 29/29 项。复启后 Chrome 登录、十功能入口、真实快照导入均通过|
|节点并发|scripts/p7/concurrency_capacity.py|test-evidence/concurrency/result.json，1/2/4 沙箱约 36/62/129 秒。5 个 2 vCPU 沙箱提交时 4 个启动，第 5 个据 8 vCPU 配额拒绝。节点统计按任务结束取样|
|离线发行清单|scripts/p8/package_offline.py 与 scripts/v2/release_inventory.py|test-evidence/offline-inventory-a61-current.json。依据归档 manifest 校验 3 个镜像 ID、43 个 Python 运行包、30 个前端运行包、Go 二进制构建元数据及 3 个发行组件摘要|
|Linux AMD64 从源码构建|scripts/ci/build.sh|test-evidence/linux-source-build-retry.log。独立 Linux 容器使用 Node 22、Go 1.24，从清洁源码构建两种采集器、Agent 和完整 Vite 前端；记录三个二进制与首页摘要|
|Git 历史敏感路径核查|`git log --all --name-only` 与 `git ls-files`|test-evidence/git-history-audit.json，仅含路径分类与配置项名。历史有一份环境配置、一枚沙箱 SSH 私钥、三份运行日志与环境报告，当前已全部移出跟踪范围|
|V1 采集及预检回归|scripts/p8/acceptance_core.py，VVP_REPORT_AMD64 与 VVP_REPORT_REPEAT 选择实际离线采集输入|test-evidence/v1-core-current/result.json，12 项通过，包括同一真实 Linux 两次独立采集、导入比较、两种 ELF 识别、契约发布、跨架构阻断、必测事实缺失时 UNVERIFIED|
|强制验收索引|scripts/v2/acceptance_index.py|artifacts/v2/acceptance-index.json。0 全部通过，1 有失败，2 未完成或有明确阻塞。历史 AT 结果不计本轮回归通过|

## 保留的失败

- 沙箱页面首轮把计划分页对象当作数组，真实浏览器出现视图渲染错误。后续规范化分页响应，并补查控制台错误。
- PTY 首轮请求已返回真实 Guest 输出，测试直接匹配控制字符中的换行失败。校验改为按终端控制序列还原可见字符。
- 1 GiB 首轮收到全部分片，二进制分析把 NUL 字节写入 PostgreSQL JSONB，归档事务无法提交。修复后二进制不保留文本预览，文件入库前保留暂存链接，新轮按真实摘要复核。
- 验证工作区首次恢复时阶段切换过早可用，修复后恢复期间暂停阶段切换。两次尝试的虚机均清理，过程证据保留。
- 首轮干净部署执行时关闭了浏览器段，记录 27/28。下一轮现场转发真实网关并补跑浏览器，验收 29/29。[初轮](../../artifacts/v2/test-evidence/clean-linux/result.json) · [复测](../../artifacts/v2/test-evidence/clean-linux-browser/result.json)
- 首轮真实取消已经停止 Guest 单元，但事务拒绝从取消中写入人工恢复状态，尝试列宽也不足。修复状态转换及数据库列后，实际取消和超时均写入恢复状态。数据库停止演练首次探测时限 3 秒，服务端约 3.8 秒返回 503；将探测窗口覆盖连接失败时间后实际取得 503/200。[取消首轮](../../artifacts/v2/test-evidence/managed-deployment-lease-expired.json) · [数据库首轮](../../artifacts/v2/test-evidence/recovery-faults-timeout.json)
- 新清理复核首次在注销网络前检查 libvirt 的防火墙规则，导致镜像实测清理返回失败。现在先注销指定网络，再验证 Guest 的隔离和转发规则。覆盘删除故障与干净重试随后经过实测。[首轮](../../artifacts/v2/test-evidence/recovery-cleanup-first.log) · [复测](../../artifacts/v2/test-evidence/recovery-cleanup.json)
- 清洁 Linux 构建首轮的输入复制漏掉 `schemas` 目录，前端契约编辑器无法解析 schema。用完整的受控源码目录重新构建后通过。[首轮](../../artifacts/v2/test-evidence/linux-source-build.log) · [复测](../../artifacts/v2/test-evidence/linux-source-build-retry.log)
- 初轮稳定性实验在十次成功循环后，因与其他授权实验共用 8192 MiB 节点配额，第十一次任务 #175 正确报 `CAPACITY_EXCEEDED`，清理任务 #176 成功。该批不计连续两小时通过。[时间线](../../artifacts/v2/test-evidence/kvm-soak.log)
- 初次读取实测 Ubuntu DEB 的 zstd 控制成员时，解压窗口限制小于该制品实际窗口。显式限制到 32 MiB 并限制解压输出后，使用来自签名索引的同一制品复测通过。[首次完整安装](../../artifacts/v2/test-evidence/offline-deb-first-install.json) · [XFS 扩展复测](../../artifacts/v2/test-evidence/offline-deb-provisioning.json)
- 独立项目复测持续 7233.44 秒，完成 76 个 Guest 的创建、复采、运行与删除，未发现项目预留、虚机域和覆盖盘残留。[结构化采样](../../artifacts/v2/test-evidence/v2-soak-1797406867126.json)

本文件中的浏览器通过范围具体到列出的场景。完整 V2-01～19 与 V1 回归状态以 [逐项进度](PROGRESS.md) 为准。

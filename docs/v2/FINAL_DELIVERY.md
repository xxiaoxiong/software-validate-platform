# 第二轮改造交付记录

## 当前验收结论

|停止条件|状态|缺项|
|---|---|---|
|A 前端重构完成|IN_PROGRESS|统一工作台、十个入口和双样例闭环已实跑，三尺寸和 125% 等效布局已复核。其他业务分支和指定人员视觉评审仍需闭合|
|B 工程试点候选|IN_PROGRESS|两类样例、真实 KVM 和隔离 ARM64 诊断、断点传输及资源峰值、干净 Linux 部署和跨版本回滚已有证据。完整安全及故障矩阵与其余配置适配器仍需验证|
|C 正式业务发布|BLOCKED|缺客户正式报告、公司 Docker 和原生包及契约、合法国产镜像和目标硬件、指定签验人员及现场验收|

## 已交付能力

- 统一导航、局部表格滚动、真实任务中心、项目与详情深链接、语义状态组件、确认弹窗与分组设置。
- 总览可直接进入当前待签验与阻断验证列表。使用实际 ARM64 快照与 AMD64 制品复测阻断，通过独立项目核对真实配额和零预留，节点能力显示采样时间。[总览与筛选](../../artifacts/v2/test-evidence/browser-dashboard-states.json)
- Chrome 实测暂停节点准入后已有 Guest 继续可用，新建任务被拒绝，恢复后实际启动了新的 KVM Guest。审计即时刷新并从服务端分页。平台设置展示生效的存储、执行和访问配置，访问受管理员权限约束。[管理实测](../../artifacts/v2/test-evidence/browser-node-admission.json)
- 客户环境导入和筛选、产品版本与制品、可视化配方、发布契约及验收清单。浏览器操作由实际接口完成。
- Chrome 完成契约规则 JSON 下载和导入，比较已发布版本的新增、移除和字段变更。真实快照复测全部 21 个比较器，旧版发布摘要保持。[契约实测](../../artifacts/v2/test-evidence/browser-contract-versions.json)
- 原生配方已实测步骤执行身份、非敏感变量和预期退出码。当前步骤返回 17 时，按实际预期通过或停止后续步骤。运行记录保存身份、实际退出码和预期值。[配方运行证据](../../artifacts/v2/test-evidence/browser-recipe-execution.json)
- Chrome 已从配方编辑器发布、复制与排序 Docker 配方。在隔离 KVM Guest 安装固定摘要的 Docker 27.5.1 运行时并通过 HTTP 检查。项目凭据按步骤交付，真实回归核对了两种输出流的隐藏、暂存清理和跨项目拒绝。[离线配方实测](../../artifacts/v2/test-evidence/browser-recipe-inputs.json)
- 配方草稿可跨刷新继续编辑，过期编辑和未发布部署被拒绝。Chrome 发布修订、复制并核对来源审计，旧版本随后实际部署且 HTTP 检查通过。[草稿实测](../../artifacts/v2/test-evidence/browser-recipe-drafts.json)
- 制品分析从实际 OCI 索引、清单和配置提取镜像平台，逐平台呈现镜像层与详细证据。真实 AMD64 和 ARM64 采集器归档通过两个实采目标的内置架构项。配置摘要损坏时，界面显示风险，预检维持 `UNVERIFIED`。本项验证范围为静态分析及架构预检。[浏览器实测](../../artifacts/v2/test-evidence/browser-oci-analysis.json) · [OCI 索引规范](https://github.com/opencontainers/image-spec/blob/v1.1.1/image-index.md)
- 产品清单展示最近版本的架构、部署方式和实际验证阶段。按版本查询历史可打开固定尝试、独立部署及报告。Chrome 复核了同一任务更换版本后的两次绑定，旧版本关联记录保持，未签验报告仍为 `INCOMPLETE`。[产品版本实测](../../artifacts/v2/test-evidence/browser-product-history.json)
- Chrome 使用真实 47.4 MiB Docker 制品验证了拖放与刷新后续传。首次收到 8 MiB 后断线，重选同一文件只补五个缺失分片。独立 Docker 栈实测项目暂存配额、并发归档、摘要错误、PostgreSQL 拒绝写入、过期清理和真实磁盘写满。释放空间后原会话正常续传，文件摘要一致。[浏览器恢复](../../artifacts/v2/test-evidence/browser-artifact-upload-recovery.json) · [故障证据](../../artifacts/v2/test-evidence/upload-reliability.json)
- 两种架构的离线采集器可以从客户环境页下载，并核对实际 ELF 和 SHA-256。下载的 AMD64 版本已在断网 Linux 容器运行，97 条真实事实随后由 Chrome 导入。可在全量历史快照中搜索、分页及选取比较对象。[实测](../../artifacts/v2/test-evidence/browser-collector-release.json)
- 快照比较区分两份报告都有实测值且一致、确有变化、同一字段双侧未测。真实重复采集中，8 项双侧或单侧证据不足的事实归入无法判定。对比表可按领域和影响筛选，并展开采集来源。[差异实测](../../artifacts/v2/test-evidence/browser-snapshot-diff.json)
- 环境快照与主机档案共用系统摘要、九域事实和逐项采集证据。Chrome 与 Edge 核对原始 JSON 下载摘要及项目票据，服务端记录读取审计。[详情实测](../../artifacts/v2/test-evidence/browser-snapshot-detail.json)
- PostgreSQL 验证任务和历史尝试、资产与摘要绑定、任务 ID 联合事务保存。报告按版本归档，验收人来自登录身份，必测项与签名固定。
- 两个 Chrome 标签从同一验证任务同时准备新尝试。旧标签遇到修订冲突后载入当前尝试，首轮计划、实际 KVM 部署和报告仍可从历史打开。并发提交只创建一个沙箱和一次部署，测试后已清理。[多标签实测](../../artifacts/v2/test-evidence/browser-validation-concurrency.json)
- 预检优先呈现实测阻断、未验证及风险，逐条展开事实来源、判定和修复建议。关键未知要求人工复核，正式部署被拒绝。Chrome 进入诊断后，在真实 KVM Guest 完成 HTTP 验证，报告保持 `INCOMPLETE`。[预检工作区与门禁实测](../../artifacts/v2/test-evidence/browser-precheck-evidence.json)
- 从产品版本或历史尝试可以带入受项目约束的来源资产。Chrome 核对制品架构差异、缺资产反馈以及配方与发布契约选择，真实 ARM64 客户快照与 AMD64 制品组合触发预检阻断。[资产选择实测](../../artifacts/v2/test-evidence/browser-validation-context.json)
- Chrome 在两个独立 KVM 节点上核对镜像启动证据、模板配对和节点切换。申请 61 GiB 超过节点的 60 GiB 上限时被拒绝。客户目标保持 60，经确认的非关键参数在选定第二节点的 Guest 内实测为 27，原始快照摘要保持。关键参数和旧计划确认请求被拒绝。[复现计划与执行证据](../../artifacts/v2/test-evidence/browser-reproduction-revision.json)
- 实际 Guest PTY、一次性终端票据、分块浏览器 SHA-256、分片续传、Guest 配置与多节点的同节点能力匹配。Chrome 完成文件上传与下载、独立源预览、连续两次停止与启动、重置和删除。[沙箱工作区实测](../../artifacts/v2/test-evidence/browser-guest.json)
- 沙箱清单支持按名称、编号、运行状态和后端从服务端筛查。Chrome 验证历史沙箱回溯原任务、诊断创建、查看者菜单和真实 KVM 启停清理。[清单实测](../../artifacts/v2/test-evidence/browser-sandbox-inventory.json)
- 沙箱创建时间线来自 Worker 实际阶段事件。Chrome 在创建中刷新后继续读取原任务，节点暂停显示真实失败，覆盖盘启动时取消会清理 Guest 并释放预留。新尝试使用独立 Guest，任务中心取消结果与时间线一致。[创建与重试](../../artifacts/v2/test-evidence/browser-sandbox-creation-trace.json) · [资源记录](../../artifacts/v2/test-evidence/sandbox-creation-trace-resources.txt)
- Chrome 和 Edge 在实际 Guest 核对了全屏后的 PTY 尺寸、中文粘贴、选区复制、ANSI 与 Ctrl+C。终端断开后可建立新会话，切页关闭会话。[终端实测](../../artifacts/v2/test-evidence/browser-terminal-controls.json)
- 预览网关实测站内重定向、相对静态资源、真实上传与 WebSocket，页面刷新后读取到同一文件摘要。浏览器与 Guest 的 Cookie 隔离，撤销链接返回 403。依赖 Cookie 登录或固定根路径的应用需要独立授权的访问地址。[预览代理实测](../../artifacts/v2/test-evidence/browser-preview-routes.json)
- Chrome 在不同 KVM Guest 对原生和 Docker 离线样例完成实机部署、应用验证、固定清单签验和报告下载。两份报告为 `PASS_IN_SCOPE`。同一原生部署的三个版次依次保留实际预览失败、只完成一项必测、完整签验，历史摘要逐一核对。另一原生样例失败后用相同制品的新配方重新部署，保留先前失败版本。[测试证据](TEST_EVIDENCE.md)
- 验收可关联同项目制品。Chrome 从实际 Guest 取证，上传并关联截图，签验后重新下载核对摘要。报告和审计保留证据引用、操作者与选测跳过原因。第四版归档通过 Chrome A4 打印检查，前三版摘要保持。[签验实测](../../artifacts/v2/test-evidence/browser-acceptance-evidence.json) · [四版归档与打印](../../artifacts/v2/test-evidence/browser-acceptance-archive/result.json)
- 同一次 KVM 部署归档 22 版报告并实测组合筛选、切换版本和分页回退。首版 HTML 在后续归档完成后仍匹配原摘要。常见问题可打开报告所关联的固定历史尝试。[报告和知识实测](../../artifacts/v2/test-evidence/browser-product-history.json)
- KVM 执行节点以单次事务更新沙箱网络策略。真实 DNS 改址未扩大放行范围，Chrome 撤销后已有连接的请求与回包以及新连接都阻断。SSH、独立源应用预览和重启后隔离均通过实测。[网络实测](../../artifacts/v2/test-evidence/browser-egress-revocation.json) · [规则事务](https://man7.org/linux/man-pages/man8/iptables-restore.8.html) · [连接方向](https://man7.org/linux/man-pages/man8/iptables-extensions.8.html)
- 独立空项目在正常界面完成节点、镜像、模板、环境快照、产品资产、原生部署和报告。服务端核对最终任务仍引用了界面创建的同组资产。工程样例三版报告、操作录像和摘要保存在项目目录。[完整记录](../../artifacts/v2/test-evidence/browser-empty-native-delivery.json) · [样例报告](../../artifacts/v2/test-evidence/browser-empty-delivery-reports/report-3-v3.html)
- 1 GiB、5 GiB 实测浏览器断点续传、流式下载和 Guest SFTP 往返。SHA-256 一致，四阶段记录内存、缓存和磁盘峰值，浏览器取消和重试通过。并发 1、2、4 的 KVM 沙箱均实际启动并清理，节点按 8 vCPU 配额拒绝超额请求。[测试证据](TEST_EVIDENCE.md)
- Guest 文件页实测 Chrome 直传 1 GiB，刷新后按已获确认分片续传，不产生项目制品。实际 Guest 收据与分段下载摘要一致。下载在同一页面以 206 续接，源文件发生变化时返回 412。Guest 已清理。[直传与续接实测](../../artifacts/v2/test-evidence/browser-guest-download-resume.json)
- 同一文件页在 Chrome 批量传输三份文件，空文件可下载，文本覆盖需确认，拒绝二进制、超限及基于过期内容的写入。Edge 重新打开时读到 Guest 的最新内容，文件权限保持。该版已发布至本机工作台。[文件工作区实测](../../artifacts/v2/test-evidence/browser-guest-file-workspace.json)
- 真实 Agent 重启、Worker 强制退出、数据库断开、SSH 断连及测试盘空间耗尽均在独立栈复测。实际安装取消与超时均确认 Guest 进程已停止，并标记剩余副作用待人工恢复。覆盖盘清理失败时保留配额，成功重试再释放。连续两小时完成 76 次 KVM 创建、运行与清理循环。[故障与稳定性](TEST_EVIDENCE.md)
- 当前 99 项后端测试通过，Go 检查、Vue 类型检查和前端构建通过。报告等项目对象使用一次性读取票据，任务事件断网重连后保持序号连续。[本轮检查](../../artifacts/v2/test-evidence/reproduction-revision-final-ci.log) · [浏览器实测](../../artifacts/v2/test-evidence/browser-read-tickets.json) · [验收索引](../../artifacts/v2/acceptance-index.json)
- 独立 KVM 补跑 V1 的原生和离线 Docker、实际故障及恢复。两台新 Guest 的资源已清理。同一模板的历史重建及实际报告链接可复核，发现的已清理 Guest 终态被覆盖问题已修复。[部署回归](../../artifacts/v2/test-evidence/v1-deployment-regression/result.json) · [模板与完整报告](../../artifacts/v2/test-evidence/template-report-regression.json) · [历史状态修复](../../artifacts/v2/test-evidence/historical-sandbox-state.json)
- 部署详情提供步骤日志、自动检查、漂移、验收和事件。Chrome 在真实 Docker 部署仍运行时读取步骤日志，从已清理 Guest 的历史部署读到实际失败退出码，重新检查保留原部署记录。该轮生成样例报告 14 后清理 Guest。[运行证据](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json)
- 原生长步骤向 Chrome 推送实际标准输出和错误流。中断独立网关时，Guest 继续执行，重连后按序补取。跨输出块的测试值在实时事件和最终归档中均已脱敏。实际探测应用 HTTP 成功。[实时日志实测](../../artifacts/v2/test-evidence/browser-deployment-live-output.json)
- 部署阶段已呈现制品校验、SFTP 传输、安装及自动检查的真实结果。实验制品损坏时，运行在校验阶段失败，恢复后同一 Guest 完成传输和 HTTP 观察窗口复查。Chrome 复测了部署日志与真实失败定位。[完整阶段](../../artifacts/v2/test-evidence/browser-deployment-phase-output.json)
- Chrome 在同一 KVM Guest 验证了通过、失败、路径缺失跳过和权限未知。实测修复服务和权限后分别重跑，只追加检查轮次，原部署步骤与报告保留。报告的自动检查阶段按实测结果判定，实际时区漂移可展开查看。[三轮检查](../../artifacts/v2/test-evidence/browser-automatic-checks.json)
- 原生配方实测时区从 `Etc/UTC` 变为 `Etc/GMT+3`。归档网页与浏览器下载的 HTML 同时记录预期漂移和受控复现差异，下载摘要和服务端归档一致。原生服务真实 HTTP 检查通过，未签验报告为 `INCOMPLETE`。[报告实测](../../artifacts/v2/test-evidence/browser-reproduction-revision.json) · [HTML 归档](../../artifacts/v2/test-evidence/revision-controlled-drift-report.html)
- 独立空库通过 Chrome 完成项目、Agent、真实镜像启动验证和环境模板。Ubuntu KVM 安装固定版本离线依赖，5 GiB XFS 挂载、重启与重置复核和原生 HTTP 检查通过。缺少实际依赖会阻断部署。[空库准备](../../artifacts/v2/test-evidence/browser-initial-setup.json) · [离线依赖与 XFS](../../artifacts/v2/test-evidence/offline-deb-provisioning.json)
- 环境模板可批准时区和 `vm.swappiness` 的限次启动校正。真实 KVM Guest 本次从 52 校正到 33，再次漂移到 64 时因次数已用完而阻断。普通复采仍保留配置阻断，来源快照摘要保持。校正原因、实测前后值和结果可从沙箱详情查看。[限次校正与独立复采](../../artifacts/v2/test-evidence/browser-profile-repair.json)
- 正式路径在 Worker 启动部署前再次采集与复核。故意使真实 Guest 配置失配后，部署任务入队并在传输和运行步骤前以 `ENVIRONMENT_CONFIG_FAILED` 终止。[启动复核](../../artifacts/v2/test-evidence/browser-profile-repair.json)
- Rocky Linux 9.9 官方签名镜像已在独立 KVM 实测，修复了 x86 CPU 基线特性缺失与 BIOS 设备配置。Chrome 创建的模板完成官方 RPM 验签、离线安装和复采，重启后版本与 SELinux Enforcing 保持，原生 HTTP 检查通过。测试 Guest 已清理。[启动与采集](../../artifacts/v2/test-evidence/rocky-9.9-guest.json) · [运行实测](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json)
- 独立 ARM64 TCG 实测应用访问、持久写入和清理。即使完成已固定的必测清单，诊断部署仍禁止签验，实际报告为 `INCOMPLETE`。[诊断和报告门禁](../../artifacts/v2/test-evidence/arm64-tcg-report/report-gate.json)
- Ubuntu 22.04 和 24.04 对 b709 锁定依赖候选包的离线部署、备份恢复、重启及 Chrome 验收各通过 29 项。Linux AMD64 从清洁源码构建两种采集器、Agent 和前端通过。[22.04](../../artifacts/v2/test-evidence/clean-linux-locked-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-locked-noble/result.json) · [源码构建](../../artifacts/v2/test-evidence/linux-source-locked.log) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-b709-locked.json)
- 包含部署详情和项目总览的后续候选包 `offline-b709-workspace` 再次在两个独立 Linux Guest 分别通过 29 项。[22.04](../../artifacts/v2/test-evidence/clean-linux-workspace-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-workspace-noble/result.json) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-b709-workspace.json)
- 包含采集器下载与历史快照工作区的候选包 `offline-b709-environments` 在 Ubuntu 22.04 和 24.04 各通过 29 项。两台 Guest 重启后均从打包工作台实际下载 AMD64 和 ARM64 采集器，两个摘要与发行清单一致，实验 Guest 已清理。[22.04](../../artifacts/v2/test-evidence/clean-linux-environments-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-environments-noble/result.json) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-b709-environments.json)
- 包含快照详情、沙箱清单、全屏终端与配方步骤配置的候选包 `offline-b709-managed-workbench` 再次在干净的 Ubuntu 22.04 和 24.04 各通过 29 项。重启后，Chrome 在实际打包网关打开含 95 项事实的快照并下载原始报告，校验结果与导入字节一致。两台实验 Guest 已清理。[22.04](../../artifacts/v2/test-evidence/clean-linux-managed-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-managed-noble/result.json) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-b709-managed.json)
- 含配方凭据引用、实时日志和 OCI 分析的候选包 `offline-b709-oci-workbench` 在两台干净 Ubuntu Guest 上各通过 29 项。重启后，Chrome 通过各自打包网关下载采集器、复校快照摘要，并实际上传同一 OCI 文件核对两种架构。两台 Guest 已清理。[22.04](../../artifacts/v2/test-evidence/clean-linux-oci-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-oci-noble/result.json) · [离线候选包](../../artifacts/v2/offline-b709-oci-workbench/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-b709-oci.json)
- Guest 文件工作区候选包 `offline-e1-guest-files` 在干净的 Ubuntu 22.04 和 24.04 上分别通过 29 项。验证包括备份恢复、替代端口、重启后浏览器和清理。包体 SHA-256 为 `8ba4bbc53b84375f3641349d9dd6141e266dd84b6ff7d8d23dda389c64836985`。[22.04](../../artifacts/v2/test-evidence/clean-linux-e1-guest-files-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-guest-files-noble/result.json) · [离线候选包](../../artifacts/v2/offline-e1-guest-files/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-guest-files.json)
- 配方与检查候选包 `offline-e1-recipe-check-contracts` 在干净 Ubuntu 22.04 和 24.04 各通过 29 项。重启后 Chrome 实际保存、重开和发布同一配方草稿。包体 SHA-256 为 `ef5ce08583abfc99f98c56d0716783e1c1e1610518a9d185738246b5937fac5b`。[22.04](../../artifacts/v2/test-evidence/clean-linux-e1-recipes-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-recipes-noble/result.json) · [离线候选包](../../artifacts/v2/offline-e1-recipe-check-contracts/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-recipe-check-contracts.json)
- 包含出站撤销和管理审计的 `offline-e1-admin-audit-settings` 在干净 Ubuntu 22.04 和 24.04 各通过 29 项，包括离线安装、数据备份恢复、重启及 Chrome 实际查看部署配置。安装介质包体 SHA-256 为 `efffdea6f5bd1886754239436eada2a8ba5351f3269ff8ea8844909a5393a65e`。两台测试 Guest 已清理。[22.04](../../artifacts/v2/test-evidence/clean-linux-e1-admin-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-admin-noble/result.json) · [离线候选包](../../artifacts/v2/offline-e1-admin-audit-settings/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-admin-audit-settings.json) · [系统许可](../../artifacts/v2/test-evidence/offline-license-e1-admin-audit-settings.json)
- `offline-e1-upload-reliability` 在两台干净 Ubuntu Guest 各通过 29 项。包含上传完整性、项目暂存配额及前述管理功能。包体 SHA-256 为 `90e7648bba005e0dbc73ceed0f181fc74a4ccf8bf824a76c1bc09c439ddfabe7`。[22.04](../../artifacts/v2/test-evidence/clean-linux-e1-upload-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-upload-noble/result.json) · [离线包](../../artifacts/v2/offline-e1-upload-reliability/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-upload-reliability.json) · [系统许可](../../artifacts/v2/test-evidence/offline-license-e1-upload-reliability.json)
- `offline-e1-validation-context` 在干净 Ubuntu 22.04 和 24.04 上各通过 29 项。Chrome 经打包网关创建带产品版本来源的任务，核对实际快照与制品待确认状态。22.04 首轮 SSH 浏览器转发中断，独立连接复测通过。包体 SHA-256 为 `b35cdb61c521b21d34e373e1a75402c90ac5a087d7e7e1471d1b19866b2c925b`。[22.04](../../artifacts/v2/test-evidence/clean-linux-e1-validation-context-jammy-retry/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-validation-context-noble/result.json) · [离线包](../../artifacts/v2/offline-e1-validation-context/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-validation-context.json) · [系统许可](../../artifacts/v2/test-evidence/offline-license-e1-validation-context.json)
- `offline-e1-creation-trace` 在干净 Ubuntu 22.04 和 24.04 上各通过 29 项，包含沙箱创建时间线、取消清理与前述工作台能力。包体 SHA-256 为 `1431cdb1b27d5a5b4f3ddeb750ce31bcb23c9d488f5017e57dde754ab1a59081`。[22.04](../../artifacts/v2/test-evidence/clean-linux-e1-creation-trace-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-creation-trace-noble/result.json) · [离线包](../../artifacts/v2/offline-e1-creation-trace/) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-creation-trace.json) · [系统许可](../../artifacts/v2/test-evidence/offline-license-e1-creation-trace.json)

## 启动及回退

当前分支为 `codex/v2-workbench`。本机 Compose 项目为 `vvplocal`。工作台已更新复现方案选择、报告实测差异和前一轮沙箱创建时间线。本机项目暂存配额默认未启用，单文件上限为 20 GiB。已复核管理员登录与后端就绪状态，数据库迁移头为 `e1b72af937c4`。[本机工作台](http://127.0.0.1:8088/) · [本机运行](../../artifacts/v2/test-evidence/reproduction-revision-local-release.json) · [本机迁移](../../artifacts/v2/test-evidence/admin-audit-local-head.log) · [执行节点](../../artifacts/v2/test-evidence/revocable-egress-local-agent.log)

回退须保留数据库和制品一致备份。原前端入口副本保存在 artifacts/v2/frontend-v1-index.html，本机旧镜像标签为 vvp/platform-backend:v1-local-restore。独立 Compose 栈已验证从 V1 迁移头 `d4e6f8a1b2c3` 升级到 V2 `b709a64fd812`，恢复升级前数据库快照并回退旧镜像。先在隔离库验证数据和制品恢复，再安排目标环境回退。[演练结果](../../artifacts/v2/test-evidence/upgrade-b709a64fd812/result.json)

Guest 直传迁移在独立 Compose 栈从 `b709a64fd812` 升级至 `e1b72af937c4`，再恢复快照和原镜像。演练 16 项通过，升级前的实体制品在升级和恢复后均可下载并匹配原摘要。[升级和回滚结果](../../artifacts/v2/test-evidence/upgrade-e1b72af937c4/result.json)

原任务书和 V1 记录保留。`docs/history` 的移动在开工前已存在。新增改造内容仅作本地阶段提交，未操作远端。

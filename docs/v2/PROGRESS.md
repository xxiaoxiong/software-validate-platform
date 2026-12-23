# 第二轮逐项进度

本机 Windows Docker Desktop，分支 codex/v2-workbench，基线 0bf5019。运行命令和证据口径见 [TEST_EVIDENCE](TEST_EVIDENCE.md)。历史证据不计本轮 PASS。

下表保留全部任务号。源码主要路径为 frontend/src、backend/app、schemas、scripts/v2。缺项只在相应门禁完成后更新。

## R0

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R0-01|PASS|控制面、独立测试库、迁移头、执行节点与镜像基线|[r0-ci.log](../../artifacts/v2/test-evidence/r0-ci.log)|
|R0-02|PASS|旧启动路径、Chrome 十个入口及原始登录截图|[r0-ci.log](../../artifacts/v2/test-evidence/r0-ci.log)|
|R0-03|PASS|按旧版模板、客户端与后端权限逐页核对动作、状态、交互断点和当前深链接。使用样例项目 1 的原版截图及隔离栈无敏感样例复现|[逐页动作矩阵](BASELINE.md) · [原版浏览器](../../artifacts/v2/screenshots/before/workbench-result.json)|
|R0-04|PASS|BASELINE、DESIGN_SPEC、PROGRESS 已建立并进入实际改造|[r0-ci.log](../../artifacts/v2/test-evidence/r0-ci.log)|

## R1

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R1-01|IN_PROGRESS|已统一基础 tokens、主题、状态图标；旧业务页部分仍使用历史内联样式|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-02|PASS|分组导航、项目切换、面包屑、账号、帮助、任务中心、折叠与窄屏布局|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-03|IN_PROGRESS|已统一标题、数据表、状态、原生弹窗、确认及分页；所有旧交互未迁移|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R1-04|IN_PROGRESS|任务事件、预检、报告证据、部署步骤日志、检查轮次和漂移均有可复用组件。已实测跨界面打开同类日志，仍需其余业务日志覆盖|[基础工作台](../../artifacts/v2/test-evidence/browser-workbench.json) · [部署诊断](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json)|
|R1-05|IN_PROGRESS|系统管理栏目、任务中心、常见问题的列表条件进入 URL。Chrome、Edge 复核任务第 2 页和问题第 4 页详情、返回与刷新。慢请求中切换项目会取消上一请求，错误项目的对象详情返回 404。其余深链接继续核对|[工作台](../../artifacts/v2/test-evidence/browser-workbench.json) · [Chrome](../../artifacts/v2/test-evidence/browser-job-center-chrome.json) · [Edge](../../artifacts/v2/test-evidence/browser-job-center-msedge.json) · [常见问题](../../artifacts/v2/test-evidence/browser-knowledge-workspace-chrome.json)|
|R1-06|IN_PROGRESS|安全 GET 重试、取消、响应规范化，部署 REST 事件追赶；旧 SSE 接口迁移未全验|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-07|PASS|真实 Chrome 验证登录失败反馈、空项目准备和账号自助修改密码。当前密码服务端核对，确认不一致时保留表单，成功后返回登录且旧密码拒绝。校验响应去除输入值|[空库准备](../../artifacts/v2/test-evidence/browser-initial-setup.json) · [密码实测](../../artifacts/v2/test-evidence/browser-password-change.json)|
|R1-08|IN_PROGRESS|vue-tsc、Ruff、Chrome 与 Edge 键盘及十组色对已复核。两款浏览器在三尺寸原生 125% 缩放下通过十页回归。逐表单可访问性和人工评审待补|[Chrome](../../artifacts/v2/test-evidence/native-zoom-chrome/browser-workbench.json) · [Edge](../../artifacts/v2/test-evidence/native-zoom-msedge/browser-workbench.json)|

## R2

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R2-01|PASS|总览在项目上下文提供新建验证任务；节点、镜像、快照和已发布配方均显示实际状态及操作入口，空库准备使用真实工作台完成|[总览](../../artifacts/v2/test-evidence/browser-dashboard-states.json) · [空库准备](../../artifacts/v2/test-evidence/browser-initial-setup.json)|
|R2-02|PASS|Chrome 核对运行任务、真实待签验和实际架构阻断的筛选跳转、历史报告及异常。资源展示区分项目预留、项目配额、节点准入上限、宿主采样和同步时间；同机独立空项目核对零预留与单独配额|[总览实测](../../artifacts/v2/test-evidence/browser-dashboard-states.json)|
|R2-03|PASS|最近异常进入真实任务事件，更新时不传其他项目异常|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-04|PASS|客户、主机和全部快照可搜索，真实后端分页及返回条件保持。Chrome 下载并核对两种架构的本地发行版，在断网 Linux 容器执行下载的 AMD64 文件，实际采集结果经界面入库。缺发行文件返回不可用|[采集器与真实搜索](../../artifacts/v2/test-evidence/browser-collector-release.json) · [空文件回归](../../artifacts/v2/test-evidence/environment-workspace-ci.log)|
|R2-05|PASS|快照及主机档案共用关键环境摘要和九域事实。档案可直达最新快照并返回画像，事实读取失败时画像和快照入口仍可用。Chrome 与 Edge 核对下载原始 JSON 的摘要、一次性票据、跨项目拒绝及审计|[快照详情复测](../../artifacts/v2/test-evidence/profile-inventory-detail-regression/browser-snapshot-detail.json) · [档案画像](../../artifacts/v2/test-evidence/profile-inventory-final/browser-environment-profiles-chrome.json)|
|R2-06|PASS|Chrome 在真实跨架构与重复采集中核对架构变化、已实测的一致值和两侧无实测值的未知项。默认展示变化、未知与关键事实，可按领域、影响和采集状态筛选并展开两侧证据|[差异复测](../../artifacts/v2/test-evidence/browser-snapshot-diff.json)|
|R2-07|PASS|产品清单服务端分页并展示版本和实际验证阶段。隔离项目中复测产品更新、版本切换、两次真实 KVM 部署、固定尝试追溯及 22 个报告版本。测试 Guest 已清理，实验项目已归档|[真实版本工作流](../../artifacts/v2/test-evidence/asset-inventory-history/browser-product-history.json) · [清单双浏览器复测](../../artifacts/v2/test-evidence/asset-inventory-delivery/browser-asset-inventory-msedge.json)|
|R2-08|PASS|Chrome 实际拖放和选择制品，显示类型、大小、绑定、摘要与真实分片进度。中断时保留已确认的 8 MiB，重试只发缺失分片。空会话也可续传，实际过期后起新会话，取消后服务端返回 ABORTED。1 GiB 与 5 GiB 另有完整续传证据|[拖放与恢复](../../artifacts/v2/test-evidence/browser-artifact-upload-recovery.json) · [1 GiB](../../artifacts/v2/test-evidence/browser-transfer.json) · [5 GiB](../../artifacts/v2/test-evidence/browser-transfer-5gib.json)|
|R2-09|PASS|制品详情区分架构、格式、依赖、风险与详细证据。Chrome 上传真实双架构采集器 OCI 归档，内置架构项基于实采 AMD64 和 ARM64 均通过。损坏 OCI 配置摘要使分析与架构预检保持 UNVERIFIED。未知二进制只保留元数据|[多架构实测](../../artifacts/v2/test-evidence/browser-oci-analysis.json) · [未知二进制](../../artifacts/v2/test-evidence/browser-transfer.json)|
|R2-10|PASS|可视化编辑按事实域提供字典字段、单位和比较方式；Chrome 完成发布、JSON 下载和导入、三类版本差异核对。实采快照验证全部 21 个比较器及布尔类型错误、未测版本和条件行为，历史发布摘要保持|[完整实测](../../artifacts/v2/test-evidence/browser-contract-versions.json)|
|R2-11|PASS|Chrome 完成配方发布、复制、排序、修订及历史复核。原生样例实测两种 Guest 身份、非敏感变量、预期退出和成功后继续运行。Docker 样例实测固定摘要依赖、就绪等待、HTTP 复测、项目凭据及其清理。错误摘要、缺依赖、跨项目凭据和非隔离 Guest 全部阻断|[原生步骤](../../artifacts/v2/test-evidence/browser-recipe-execution.json) · [Docker 与凭据](../../artifacts/v2/test-evidence/browser-recipe-inputs.json)|
|R2-12|PASS|发布固定清单记载必测、选测、操作、预期和证据要求。实际部署使用该版本，直接接口拒绝缺必测证据和无理由跳过选测，完整清单通过签验|[浏览器签验](../../artifacts/v2/test-evidence/browser-acceptance-evidence.json)|
|R2-13|PASS|Chrome 实测按客户或主机、产品、阶段、状态和日期组合筛选，历史失败版不覆盖当前报告状态。打开详情返回、刷新和真实分页均恢复条件；任务服务器端保存并支持重新登录继续|[筛选与分页](../../artifacts/v2/test-evidence/browser-validation-filters.json) · [任务恢复](../../artifacts/v2/test-evidence/browser-task-continuity.json)|
|R2-14|PASS|Chrome 从快照、产品版本及历史尝试进入新任务。历史继承快照和版本后仍需确认资产，空版本明确缺制品、配方和契约，草稿与不适用配方未进入选择。实际 ARM64 快照与 AMD64 制品提示架构差异并产生阻断，跨项目来源未带入|[产品与历史入口实测](../../artifacts/v2/test-evidence/browser-validation-context.json) · [快照与绑定实测](../../artifacts/v2/test-evidence/browser-binding.json)|
|R2-15|PASS|规则筛选优先展示阻断、未验证和风险。Chrome 在三种视口核对软件要求、客户实测、采集来源、判定器和整改建议。架构冲突禁止生成计划，关键未验证要求人工复核。确认后仅诊断部署，实际 HTTP 检查通过，报告保持未完成|[预检与诊断实测](../../artifacts/v2/test-evidence/browser-precheck-evidence.json)|
|R2-16|PASS|Chrome 在两个真实 KVM 节点间选择节点与模板。界面显示计划实测、资源与网络。超限及跨节点拼接的模板不可选，关键参数改写被拒绝。新计划须独立确认，原快照保留，指定节点的 Guest 实测受控参数|[双节点及归档复测](../../artifacts/v2/test-evidence/browser-reproduction-revision.json)|
|R2-17|PASS|Chrome 跟踪排队、资源预留、覆盖盘与启动、SSH、配置、采集和核验。创建中刷新后自动续接，原任务和 Guest 保持。节点暂停实际返回 `NO_NODE`。用户在覆盖盘启动阶段取消，确认资源释放后以新尝试创建成功|[阶段与取消实测](../../artifacts/v2/test-evidence/browser-sandbox-creation-trace.json) · [预留清理](../../artifacts/v2/test-evidence/sandbox-creation-trace-resources.txt)|
|R2-18|PASS|实际制品校验与 SFTP 传输记录真实字节、摘要及耗时。损坏制品在传输前失败。原生长步骤标准输出和错误流可断线续接，实际 HTTP 检查观察窗口和复查结果可见。Docker 离线依赖与安装通过，实际失败、脱敏日志复制、保留沙箱、重新检查与新尝试均有证据|[完整阶段](../../artifacts/v2/test-evidence/browser-deployment-phase-output.json) · [Docker 运行](../../artifacts/v2/test-evidence/browser-recipe-inputs.json) · [部署诊断](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json) · [新尝试](../../artifacts/v2/test-evidence/validation-recovery.json)|
|R2-19|PASS|Chrome 在实际原生 Guest 核对必需和可选检查，以及通过、失败、跳过和未知四种结果。两次重跑只追加检查轮次，重复请求归并，既有部署任务、步骤和报告摘要保持。时区漂移显示实测前后值。未知项仍使自动检查阶段未完成|[三轮及报告](../../artifacts/v2/test-evidence/browser-automatic-checks.json) · [Docker 复验](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json)|
|R2-20|PASS|由部署进入受控预览，真实写入刷新后保留。Chrome 截图上传至项目制品库，在当前任务按编号和摘要关联。必测门禁、选测原因和签验后凭证下载均通过|[签验证据](../../artifacts/v2/test-evidence/browser-acceptance-evidence.json)|
|R2-21|PASS|五阶段、差异、未验证范围和任务绑定均可追溯。实际签验报告的四版 HTML 逐字节核对，新版 Chrome 离线生成四页 A4，旧版摘要保持|[报告页面](../../artifacts/v2/test-evidence/browser-evidence-views.json) · [归档与打印](../../artifacts/v2/test-evidence/browser-acceptance-archive/result.json)|
|R2-22|PASS|改选上游资产后旧尝试及报告保留，新尝试没有旧计划、Guest、部署或报告。两个 Chrome 标签同时准备新尝试，旧修订返回 409 并刷新至当前尝试。实际并发创建和部署共用一个 KVM Guest 与一次部署，跨项目工作区返回 404|[资产变更](../../artifacts/v2/test-evidence/browser-binding.json) · [多标签和实际部署](../../artifacts/v2/test-evidence/browser-validation-concurrency.json)|
|R2-23|PASS|沙箱列表支持服务端搜索、运行状态和后端过滤及分页，显示系统、架构、资源、复现状态、有效期和绑定任务。Chrome 验证计划查找、无计划诊断创建、查看者菜单、真实启停和清理|[浏览器实测](../../artifacts/v2/test-evidence/browser-sandbox-inventory.json)|
|R2-24|PASS|沙箱独立路由、六个工作区、任务与操作记录；独立 KVM 由 Chrome 实际创建、连续停止/启动两次、重置和删除，刷新保留文件标签|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|R2-25|PASS|Chrome 与 Edge 真实测试 UTF-8 粘贴、选区复制、ANSI、Ctrl+C、全屏 PTY 尺寸变化、断线后新会话和切页释放。既有 xterm 及服务器票据真实回归保持|[双浏览器实测](../../artifacts/v2/test-evidence/browser-terminal-controls.json) · [原有 Guest 流程](../../artifacts/v2/test-evidence/browser-guest.json)|
|R2-26|PASS|Chrome 直传 1 GiB，在刷新后按已确认分片续传，取消时清理暂存文件。原生保存窗口将 1 GiB 流式落盘，从 525,788 字节以 206 续接，摘要一致。源文件替换或范围越界分别返回 412、416。目录面包屑和列表显示权限、大小与修改时间。Guest 实际权限不足与策略拒绝均显示 403，恢复到授权目录后可继续。批量上传、空文件下载、确认覆盖、拒绝二进制和超限编辑已实测，Edge 读回 Guest 新版本|[原生落盘](../../artifacts/v2/test-evidence/native-save-release/browser-guest-native-download.json) · [目录和取消](../../artifacts/v2/test-evidence/browser-transfer-cancellation.json) · [权限、多文件与编辑](../../artifacts/v2/test-evidence/guest-permissions-release/browser-guest-file-workspace.json)|
|R2-27|IN_PROGRESS|Chrome 实测独立源的站内重定向、相对 CSS/JS、真实上传、WebSocket 摘要通知与刷新持久化。双向 Cookie 剥离边界已在工作台可见。独立授权源的 Cookie 登录待正式应用验证|[路由、上传与 WebSocket](../../artifacts/v2/test-evidence/browser-preview-routes.json) · [业务样例](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-28|PASS|真实部署列表筛选、历史分页和刷新通过。部署详情分为步骤与日志、检查、漂移、验收与事件，并与向导共用操作组件。Chrome 复核失败定位、任务和沙箱关联、事件及签验、页面返回与筛选恢复|[部署详情实测](../../artifacts/v2/test-evidence/browser-deployment-step-logs.json) · [分页与签验](../../artifacts/v2/test-evidence/browser-dashboard-states.json)|
|R2-29|PASS|Chrome 对同一次真实 KVM 部署的 22 版归档执行客户、产品、版本、结论组合筛选和分页。刷新、切换归档版本及返回列表后保持条件和第二页。从浏览器下载首版核对原摘要。覆盖率及缺项回跳已有实测|[22 版报告](../../artifacts/v2/test-evidence/browser-product-history.json) · [验收入口](../../artifacts/v2/test-evidence/browser-evidence-views.json)|
|R2-30|PASS|Chrome 在含 15 份实际快照与 11 份登记制品的矩阵上实测两轴分页及系统、架构、后端、版本组合筛选。真实 KVM 单元格显示五阶段和报告入口，切为无对应记录的 TCG 后显示尚未验证。412 CSS 像素宽的工作台只在矩阵内滚动|[组合筛选实测](../../artifacts/v2/test-evidence/browser-matrix-filters.json)|
|R2-31|PASS|Chrome 实测列表、标签搜索、详情、编辑、复制、删除及真实报告和部署链接。知识条目还能通过报告直达其固定验证尝试。验证任务已有新尝试时，旧条目的链接仍打开原尝试和原报告|[历史尝试](../../artifacts/v2/test-evidence/browser-product-history.json) · [编辑与复制](../../artifacts/v2/test-evidence/browser-evidence-views.json)|
|R2-32|PASS|Chrome 实测节点登记、能力同步、镜像验证、模板、项目成员和准入配额。暂停期间已有 Guest 可 SSH，新建任务 #140 返回 `NO_NODE`，恢复后 #141 成功。审计记录进入界面即刷新，并实测第二页。独立栈生效的 6 GiB 告警阈值从平台设置可见，查看者访问返回 403|[配额与成员](../../artifacts/v2/test-evidence/browser-admin.json) · [初始准备](../../artifacts/v2/test-evidence/browser-initial-setup.json) · [准入、审计和设置](../../artifacts/v2/test-evidence/browser-node-admission.json)|
|R2-33|IN_PROGRESS|任务中心、部署、预检、复现计划、归档报告、环境档案、产品及制品已实测服务端分页。7 个产品和 13 个真实制品复测编号查询、第二页、版本范围、断网重试及制品下载摘要。客户与系统管理中的其余清单继续逐表核对|[任务中心](../../artifacts/v2/test-evidence/browser-job-center-chrome.json) · [报告](../../artifacts/v2/test-evidence/report-search-release/browser-report-search-chrome.json) · [环境档案](../../artifacts/v2/test-evidence/profile-inventory-final/browser-environment-profiles-chrome.json) · [产品及制品](../../artifacts/v2/test-evidence/asset-inventory-delivery/browser-asset-inventory-chrome.json)|
|R2-34|IN_PROGRESS|镜像登记焦点环绕、常见问题关闭焦点恢复和报告长摘要键盘展开均有实测。报告、档案和产品详情均可返回原控件。Chrome 与 Edge 在三个桌面尺寸及 412 像素宽窗口复测制品键盘滚动和分析焦点。两款浏览器切换项目时均取消旧查询。全站控件继续核对|[工作台](../../artifacts/v2/test-evidence/browser-workbench.json) · [常见问题](../../artifacts/v2/test-evidence/browser-knowledge-focus-chrome.json) · [报告](../../artifacts/v2/test-evidence/report-search-release/browser-report-search-msedge.json) · [环境档案](../../artifacts/v2/test-evidence/profile-inventory-final/browser-environment-profiles-msedge.json) · [产品及制品](../../artifacts/v2/test-evidence/asset-inventory-delivery/browser-asset-inventory-msedge.json)|

## R3

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R3-01|IN_PROGRESS|Alembic 真实迁移，任务及尝试保留实际绑定，检查任务与历史映射还需完善|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R3-02|PASS|并发重试任务创建、版本绑定、沙箱创建和部署只写入一个对象。实际启动期间换绑被拒绝，两个 Chrome 标签实测旧修订返回 409 后获知当前尝试和历史。Guest #69 已清理|[工作流](../../artifacts/v2/test-evidence/browser-validation.json) · [多标签实测](../../artifacts/v2/test-evidence/browser-validation-concurrency.json)|
|R3-03|IN_PROGRESS|服务端核对当前尝试、关联 ID、制品摘要与计划。跨全部接口绑定与状态需扩测|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R3-04|IN_PROGRESS|工作台分离正式部署与显式诊断入口。实际 KVM 关键未知拒绝正式提交，确认诊断后 HTTP 通过且报告仍为 INCOMPLETE。已确认受控差异通过浏览器发起正式部署并保留报告差异。真实隔离 ARM64 对正式提交返回 409，显式诊断执行后仍拒绝签验，内外层环境均清理。其余阻断的修复入口继续核对|[KVM 诊断](../../artifacts/v2/test-evidence/deployment-scope-diagnostic/browser-precheck-evidence.json) · [受控差异正式部署](../../artifacts/v2/test-evidence/deployment-scope-formal/browser-reproduction-revision.json) · [TCG 正式提交门禁](../../artifacts/v2/test-evidence/arm64-tcg-deployment-scope/tcg-submission-gate.json)|
|R3-05|PASS|Chrome 实测跨刷新保存草稿、拒绝过期写入、发布、复制及修订。未发布配方无法部署，九类检查的非法字段均在发布前返回 422。新版本发布后，旧配方仍在实际 KVM Guest 通过 HTTP 检查，来源审计可查。Worker 项目凭据交付及清理已复核|[草稿与部署](../../artifacts/v2/test-evidence/browser-recipe-drafts.json) · [凭据](../../artifacts/v2/test-evidence/browser-recipe-inputs.json)|
|R3-06|IN_PROGRESS|空库同一项目经 Chrome 新建、登记节点与镜像、创建模板、导入真实环境、发布制品、契约及配方并生成报告，实际绑定逐项核对。资产全量导出和历史归档管理待补|[资产准备](../../artifacts/v2/test-evidence/browser-empty-native-assets.json) · [完整闭环](../../artifacts/v2/test-evidence/browser-empty-native-delivery.json)|
|R3-07|PASS|KVM 与已授权隔离 ARM64 TCG 均从工作台发起真实镜像验证，绑定节点、格式、实际摘要、CPU 配置、采集器版本、快照和任务时间线。暂停节点时拒绝提交。旧人工记录独立标记，镜像字节变更后旧证据失效，恢复须重新实测。精确发行包的 ARM64 登记、启动、原始快照和内外层清理通过|[双节点](../../artifacts/v2/test-evidence/browser-reproduction-revision.json) · [字节变更和恢复](../../artifacts/v2/test-evidence/image-probe-invalidation.json) · [KVM 验证](../../artifacts/v2/test-evidence/browser-image-registration.json) · [ARM64 验证](../../artifacts/v2/test-evidence/arm64-tcg-image-workspace-retry/browser-image-proof.json) · [实际清理](../../artifacts/v2/test-evidence/arm64-tcg-image-workspace-retry/outer-cleanup.json)|
|R3-08|IN_PROGRESS|Chrome 实测四角色与全局角色上限。独立栈覆盖跨项目制品、票据撤销及关联对象。节点对账记录在发起项目，平台级任务对普通成员的列表、详情、事件流和读取票据均验证限制。旧 API 全量迁移继续核对|[四角色](../../artifacts/v2/test-evidence/browser-admin.json) · [对象权限](../../artifacts/v2/test-evidence/project-policy-matrix.json) · [节点对账权限](../../artifacts/v2/test-evidence/browser-job-center-chrome.json)|
|R3-09|IN_PROGRESS|Chrome 已使用用途、用户、项目、对象及 Guest 文件路径绑定的单次下载和 SSE 票据。实际到期、撤销、重放和用途不符均拒绝，断网后按序补取事件。WebSocket 一次性票据与受控预览分别验证。完整生产 CSP 与凭据专项待复核|[下载与 SSE](../../artifacts/v2/test-evidence/browser-read-tickets.json) · [终端](../../artifacts/v2/test-evidence/browser-guest.json) · [预览](../../artifacts/v2/test-evidence/preview-expiry.json)|
|R3-10|PASS|真实原生与 Docker 样例分别绑定不同的固定清单版本，集成测试核对未绑定的旧记录|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json) · [browser-docker.json](../../artifacts/v2/test-evidence/browser-docker.json) · [current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R3-11|PASS|实际原生运行 35 保留五项记录修订与独立签验审计。实测失败、证据缺失、补交截图、带理由跳过选测和通过签验，前后端门禁与四版归档均已核对|[浏览器](../../artifacts/v2/test-evidence/browser-acceptance-evidence.json) · [审计](../../artifacts/v2/test-evidence/browser-acceptance-audit.json)|
|R3-12|PASS|归档区分失败、未完成、范围内通过及有条件通过。真实 KVM 样例的时区漂移可追溯，必测缺项拒绝签验，补充实际网页写入凭证后生成有条件通过 v2，v1 未完成及摘要保持。缺绑定镜像证据的已签验样例仍未完成。复核本机 23 份实际归档及自动检查重跑与诊断门禁|[条件归档](../../artifacts/v2/test-evidence/browser-conditional-report.json) · [镜像证据缺项](../../artifacts/v2/test-evidence/conditional-report-unbound-plan-archives.txt) · [归档复核](../../artifacts/v2/test-evidence/report-live-archive-audit.json) · [自动检查重跑](../../artifacts/v2/test-evidence/browser-automatic-checks.json) · [诊断](../../artifacts/v2/test-evidence/arm64-tcg-deployment-scope/report-gate.json)|
|R3-13|IN_PROGRESS|已覆盖漏测、伪造身份、诊断、旧绑定，以及有签验但缺每次 Guest 绑定的镜像实测证据。镜像证据引用校验和跨项目专项待完善|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|

## R4

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R4-01|PASS|能力矩阵明确输入、测量、失败状态及可执行边界，真实验证记录覆盖可支持组合|[planned-profile.json](../../artifacts/v2/test-evidence/planned-profile.json) · [能力矩阵](SUPPORT_MATRIX.md)|
|R4-02|IN_PROGRESS|版本化 SystemProfile 和实测三值。通用离线动作类型仍需拓展|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R4-03|PASS|实机镜像启动证据绑定节点与摘要。两节点均在线时，使用第一节点镜像证据搭配第二节点、暂停第二节点及磁盘超过实机上限时拒绝生成计划。合法组合仅在选定节点执行，Worker 再读 Agent 实时报备，Agent 创建前复核底盘镜像摘要|[两节点与资源门禁](../../artifacts/v2/test-evidence/browser-reproduction-revision.json) · [隔离网络实测](../../artifacts/v2/test-evidence/arm64-tcg/result.json)|
|R4-04|IN_PROGRESS|镜像以节点、摘要和实际采集为证。Ubuntu 已覆盖内核一致、同发行版内核近似及缺匹配资产。Rocky 9.9 的签名镜像在修正 CPU 特性与 BIOS 设备后通过 KVM 启动、SSH、采集和清理。受控更换内核待实现|[复现计划](../../artifacts/v2/test-evidence/planned-profile.json) · [Rocky 实测](../../artifacts/v2/test-evidence/rocky-9.9-guest.json)|
|R4-05|IN_PROGRESS|Ubuntu 22.04、24.04 通过固定版本 DEB。Rocky 9.9 的 KVM Guest 在断网事务中验证官方签名、依赖和精确包版本。隔离 Ubuntu KVM 实测固定摘要的 Docker 27.5.1 与 Compose，目录缺包和摘要不符阻断。客户依赖和更多运行时组合待验证|[22.04](../../artifacts/v2/test-evidence/offline-deb-provisioning.json) · [24.04](../../artifacts/v2/test-evidence/offline-noble-deb.json) · [Rocky RPM](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json) · [Docker](../../artifacts/v2/test-evidence/browser-recipe-inputs.json)|
|R4-06|IN_PROGRESS|时区、vm.swappiness、固定 DEB/RPM、5 GiB XFS 及 SELinux Enforcing 有 Guest 实测。XFS 与 DEB 经过停止启动和重置，Rocky 的 RPM 与 Enforcing 在重启后和原生 HTTP 部署时均复核，客户策略资产和权限组合待验证|[系统配置](../../artifacts/v2/test-evidence/guest-system-profile.json) · [XFS 与依赖](../../artifacts/v2/test-evidence/offline-deb-provisioning.json) · [SELinux 与 RPM](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json)|
|R4-07|IN_PROGRESS|实际样例的计划保存时区及 sysctl 配置前后测量，失败样例留有退出码。v2/v3 CPU 可见与执行分别采集。Rocky 的旧基线缺失能力导致启动失败，修正后 Guest 复采核对 LAHF/SAHF 和 LZCNT 能力标志|[复现计划](../../artifacts/v2/test-evidence/planned-profile.json) · [CPU 实测](../../artifacts/v2/test-evidence/cpu-baselines.json) · [Rocky 采集](../../artifacts/v2/test-evidence/rocky-9.9-guest.json)|
|R4-08|PASS|Chrome 显式批准每个 Guest 最多一次启动后校正。实际配置一致时不消耗次数，`vm.swappiness` 实测 52→33 并记录前后证据。再次漂移到 64 时停止自动校正并阻断。实采来源快照摘要保持，实验 Guest 已清理|[校正与限额实测](../../artifacts/v2/test-evidence/browser-profile-repair.json)|
|R4-09|PASS|配置实际漂移后，已入队的部署在传输和执行步骤前复核并返回 `ENVIRONMENT_CONFIG_FAILED`，普通复采保留配置阻断。两次原生部署均实测时区从 `Etc/UTC` 到 `Etc/GMT+3`，分别归为预期和非预期，预期变化在报告和 HTML 均可核对|[实测复核与阻断](../../artifacts/v2/test-evidence/browser-profile-repair.json) · [非预期漂移](../../artifacts/v2/test-evidence/browser-automatic-checks.json) · [预期漂移归档](../../artifacts/v2/test-evidence/browser-reproduction-revision.json)|
|R4-10|IN_PROGRESS|Ubuntu 与 Rocky 验证镜像在模板页分别选择 DEB 与 RPM 并登记来源和许可，工作区展示固定清单，沙箱详情展示实际版本、签名结果及安装退出码。客户镜像、更多架构和运行时路径待实测|[Ubuntu 模板](../../artifacts/v2/screenshots/after/1440x900/offline-ubuntu-dependency.jpg) · [Rocky 模板](../../artifacts/v2/screenshots/rocky/1440x900/offline-rocky-dependency.jpg) · [Rocky 实测](../../artifacts/v2/screenshots/rocky/1440x900/offline-rocky-runtime.jpg)|
|R4-11|IN_PROGRESS|实际测试涵盖参数越界、离线包架构与摘要、发行版不符、缺实际依赖、两种盘格式、SELinux 和 AppArmor 状态。异构授权节点及指定 Docker 版本等组合待补|[参数](../../artifacts/v2/test-evidence/guest-system-profile.json) · [Ubuntu](../../artifacts/v2/test-evidence/offline-deb-provisioning.json) · [Rocky](../../artifacts/v2/test-evidence/rocky-9.9-rpm.json)|

## R5

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R5-01|IN_PROGRESS|支持边界已记录，缺实际客户组合|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R5-02|BLOCKED|缺合法国产镜像、目标硬件和授权试点节点|—|
|R5-03|BLOCKED|缺客户脱敏报告、两类正式交付包及契约|—|
|R5-04|BLOCKED|缺公司 Docker 包与授权测试依赖，样例回归另验|—|
|R5-05|BLOCKED|缺公司原生包与 RPM 客户环境，原生样例另验|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R5-06|BLOCKED|缺业务方及实际验收清单。禁止替代正式签验|—|
|R5-07|BLOCKED|同一真实样例制品在两次尝试分别服务退出和修正成功，历史与不同报告已保留；正式公司产品待提供|[validation-recovery.json](../../artifacts/v2/test-evidence/validation-recovery.json)|
|R5-08|BLOCKED|缺专用物理 Linux 节点及授权，开发 KVM 不是该证据|—|

## R6

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R6-01|PASS|实际 1 GiB Web Worker 增量 SHA-256、按阶段显示与暂停|[browser-transfer.json](../../artifacts/v2/test-evidence/browser-transfer.json)|
|R6-02|PASS|Chrome 刷新并重选 47.4 MiB 实际制品，只补五个缺失分片。独立 Docker 栈实测单文件上限、项目暂存配额的并发准入、重复分片、断连、摘要错误和超时回收。8 MiB 测试盘真实 ENOSPC 后返回 507，释放空间可续传。并发完成只发布一个制品，实际 PostgreSQL 拒绝写入时无可见制品，取消后清除临时文件和未提交链接|[Chrome 刷新续传](../../artifacts/v2/test-evidence/browser-artifact-upload-recovery.json) · [并发与故障](../../artifacts/v2/test-evidence/upload-reliability.json)|
|R6-03|IN_PROGRESS|真实 1 GiB 与 5 GiB 完成 Guest SFTP 往返。5 GiB 复制取消后暂存清理并重试成功。直传会话绑定项目、操作者、沙箱、路径和 SSH 身份，经分片校验后原子发布。实测跨 Guest 提交和误入制品库均拒绝。1 GiB 经浏览器原生保存流式落盘，断点续接后摘要一致。归档和异常路径专项继续验证|[5 GiB 往返](../../artifacts/v2/test-evidence/transfer-resource-peaks/guest-transfer-5gib.json) · [取消](../../artifacts/v2/test-evidence/browser-transfer-cancellation.json) · [原生落盘](../../artifacts/v2/test-evidence/native-save-release/browser-guest-native-download.json)|
|R6-04|PASS|独立栈实测 1 GiB 与 5 GiB 非敏感数据，覆盖浏览器续传、票据下载、Guest 往返和摘要。四阶段记录 Chrome 工作集、后台和 Worker 匿名内存、文件缓存、暂存和 Guest 覆盖盘实际占用及清理|[峰值和耗时](../../artifacts/v2/test-evidence/transfer-resource-peaks/result.json) · [Guest 往返](../../artifacts/v2/test-evidence/transfer-resource-peaks/guest-transfer-5gib.json)|
|R6-05|IN_PROGRESS|复用既有 claim、lease、fencing，本轮完整外部副作用审计未完成|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R6-06|PASS|安装使用独立运行 ID 和 systemd 单元，真实取消与超时均确认进程终止。Worker 丢失后旧操作进入人工恢复，Chrome 核验同一单元从运行转为已不存在。旧 Guest 的重复提交复用原任务，旧尝试失效后返回 409。任务中通过新计划在独立 KVM Guest 部署同摘要制品，HTTP 实测 200。两份归档下载摘要一致，未签验保持未完成，两个域均已清理|[取消和超时](../../artifacts/v2/test-evidence/managed-deployment.json) · [完整恢复](../../artifacts/v2/test-evidence/interrupted-validation-replay/browser-interrupted-validation.json) · [Edge](../../artifacts/v2/test-evidence/recovery-inspection/edge-narrow.json)|
|R6-07|IN_PROGRESS|实际 Agent 重启、Worker 强制退出、数据库断开、SSH 中断、取消、超时、配额、测试盘 ENOSPC 与覆盖盘删除故障已测。真实启动阶段关闭 Chrome 并强制退出 Worker 后，只保留一次创建，沙箱与任务同步进入可恢复状态。从界面清理后核对实际域、覆盖盘、中继、会话与配额。其他故障轮次的资源维度仍需逐例复核|[启动中断](../../artifacts/v2/test-evidence/interrupted-creation-final/interrupted-creation.json) · [恢复](../../artifacts/v2/test-evidence/recovery-faults.json) · [SSH](../../artifacts/v2/test-evidence/recovery-ssh.json) · [ENOSPC](../../artifacts/v2/test-evidence/recovery-enospc.json) · [清理失败](../../artifacts/v2/test-evidence/recovery-cleanup.json) · [创建中取消](../../artifacts/v2/test-evidence/browser-sandbox-creation-trace.json)|
|R6-08|PASS|双 Worker 对同一节点定期对账按间隔去重，真实 Agent 中断和恢复分别留存失败与成功事件。Chrome 可查看触发方式和待清理队列。实际缺失域仅清理已登记资源，域、覆盖盘、临时凭据、预览中继和预留按故障与 TTL 证据收敛，其他项目、未登记域与共享基础镜像保持。域快照及节点侧恢复范围已记录|[定期对账](../../artifacts/v2/test-evidence/scheduled-reconciliation/scheduled-reconciliation.json) · [缺失与未登记域](../../artifacts/v2/test-evidence/node-domain-drift-final/node-domain-drift.json) · [TTL](../../artifacts/v2/test-evidence/node-reconcile-release/interrupted-creation-ttl.json) · [预览](../../artifacts/v2/test-evidence/preview-expiry.json) · [覆盖盘](../../artifacts/v2/test-evidence/recovery-cleanup.json) · [域快照](USER_GUIDE.md)|
|R6-09|PASS|实际 Guest PTY 验证会话权限、一次性票据、约 90 秒到期、四会话限额、UTF-8、尺寸与 Ctrl+C。Chrome 和 Edge 分别接收 2 MiB 限速输出，保留退出前末帧。关闭标签页释放活动名额，切页关闭会话。Guest #133 已清理|[终端实测](../../artifacts/v2/test-evidence/terminal-session-release/browser-terminal-controls.json) · [并发锁修复](../../artifacts/v2/test-evidence/terminal-exit-db-wait.txt) · [角色矩阵](../../artifacts/v2/test-evidence/project-policy-matrix.json) · [票据和会话限额](../../artifacts/v2/test-evidence/browser-guest.json)|
|R6-10|IN_PROGRESS|完成跟踪路径与配置项名核查，历史环境配置和沙箱私钥在当前源码已无跟踪。旧凭据有效性、吊销与外部历史副本由授权管理员复核|[git-history-audit.json](../../artifacts/v2/test-evidence/git-history-audit.json) · [处置记录](ADR.md)|
|R6-11|IN_PROGRESS|保留现有类型化 Agent。最小权限部署与专项防御复测未完成|—|
|R6-12|PASS|实验检查覆盖默认隔离、精确 IP 与端口、Guest 重启后规则保持。真实 DNS 返回新地址后该地址仍被阻断。Chrome 撤销放行后，已有连接的请求和回包及新连接均阻断，SSH 管理及独立预览继续可用。正式生产网络由授权部署环境复核|[精确目的地](../../artifacts/v2/test-evidence/guest-egress-atomic-isolation.json) · [DNS 和撤销](../../artifacts/v2/test-evidence/browser-egress-revocation.json)|
|R6-13|IN_PROGRESS|独立无默认路由的外层 KVM 内完成 ARM64 TCG 真实诊断与清理，镜像使用已校验摘要；独立负向组合继续验证|[arm64-tcg/result.json](../../artifacts/v2/test-evidence/arm64-tcg/result.json)|
|R6-14|IN_PROGRESS|Chrome 实测独立源访问管理 API 返回 404，双向 Cookie 隔离，上传与 WebSocket 正常。错端口、撤销、真实 TTL 到期均有证据，Agent 恢复后复用中继端口仍保护旧链接。生产网关部署策略待专项复核|[浏览器路径](../../artifacts/v2/test-evidence/browser-preview-routes.json) · [过期和清理](../../artifacts/v2/test-evidence/preview-expiry.json)|
|R6-15|IN_PROGRESS|四角色对象读取、写入、终端票据、下载和撤销成员已实测。下载/SSE/WS 票据有独立证据。全部遗留入口与生产策略需专项复测|[对象权限](../../artifacts/v2/test-evidence/project-policy-matrix.json) · [票据](../../artifacts/v2/test-evidence/browser-read-tickets.json)|
|R6-16|IN_PROGRESS|真实 KVM 1/2/4 均成功，墙钟约 36/62/129 秒，内存采样约 1682/2616/4469 MiB，实际超额拒绝。持续峰值采样与前端长列表专项待补|[concurrency/result.json](../../artifacts/v2/test-evidence/concurrency/result.json)|
|R6-17|PASS|独立项目连续运行 7233.44 秒，实际创建、复采、运行与删除 76 个 KVM Guest，无欠清理节点域、覆盖盘或活动项目预留。过程采样包含 readiness、磁盘及节点资源|[初轮](../../artifacts/v2/test-evidence/kvm-soak.log) · [复测](../../artifacts/v2/test-evidence/v2-soak-1797406867126.json)|
|R6-18|PASS|数据库实际断开和恢复时，就绪探测发生 503→200。Chrome 重连后按序补取事件。测试盘水位指标实际发生 0→1→0，连续抓取只产出一条带剩余空间和阈值的日志。Worker 心跳和就绪探测均保持有效，对象统计在响应后抽样并注明时间|[故障恢复](../../artifacts/v2/test-evidence/recovery-faults.json) · [事件](../../artifacts/v2/test-evidence/browser-read-tickets.json) · [水位与采样](../../artifacts/v2/test-evidence/upload-reliability.json)|
|R6-19|PASS|e1b72af937c4 升级回滚 16 项通过。产品制品离线包在两种干净 Ubuntu 各通过 29 项，含二进制摘要、备份恢复、重启和真实制品回归。46 个打包文件与本机响应一致，测试 Guest 已清理|[升级](../../artifacts/v2/test-evidence/upgrade-e1b72af937c4/result.json) · [22.04](../../artifacts/v2/test-evidence/clean-linux-e1-asset-inventory-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-asset-inventory-noble/result.json) · [前端文件对照](../../artifacts/v2/test-evidence/asset-inventory-build-binding.json) · [系统许可](../../artifacts/v2/test-evidence/offline-license-e1-asset-inventory.json)|
|R6-20|IN_PROGRESS|本机 Ruff、99 项 pytest、Go、类型检查和前端构建通过。已锁定并审计 Python 和 JS 依赖，运行镜像移除有公告的旧 pip。GitHub Actions 的最新分支与正式分发材料仍待复核|[本地回归](../../artifacts/v2/test-evidence/runtime-transfers-ci.log) · [Python 审计](../../artifacts/v2/test-evidence/python-supply-chain-locked.json) · [JS 审计](../../artifacts/v2/test-evidence/npm-supply-chain-baseline.json)|

## R7

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|11.1 浏览器与视觉|IN_PROGRESS|当前版本在 Chrome 和 Edge 的三个桌面尺寸及原生 125% 缩放下通过十个入口回归。每款浏览器记录 37 张截图，页面错误为 0。另行目视复核产品和制品列表及窄屏表格。剩余交互与指定人员评审待确认|[Chrome](../../artifacts/v2/test-evidence/asset-inventory-zoom-chrome/browser-workbench.json) · [Edge](../../artifacts/v2/test-evidence/asset-inventory-zoom-msedge/browser-workbench.json)|
|11.2 验收场景与 V1 回归|IN_PROGRESS|逐条结果见下表，样例与正式业务范围分别记录|[acceptance-index.json](../../artifacts/v2/acceptance-index.json)|
|12.1 交付物|IN_PROGRESS|九份交付文档及证据索引已建立，仍随复测持续更新|[test-evidence](TEST_EVIDENCE.md)|

## V2 验收

|场景|状态|实际范围与缺项|证据|
|---|---|---|---|
|V2-01|IN_PROGRESS|三尺寸下 Chrome 与 Edge 在原生 125% 各记录 37 张真实截图，待全覆盖和人工视觉评审|[Chrome](../../artifacts/v2/test-evidence/native-zoom-chrome/browser-workbench.json) · [Edge](../../artifacts/v2/test-evidence/native-zoom-msedge/browser-workbench.json)|
|V2-02|PASS|Chrome 在独立空库创建项目、登记专用 Agent 并同步能力、登记 Jammy 镜像、真实启动采集清理和建立环境模板。全部写入来自正常界面|[browser-initial-setup.json](../../artifacts/v2/test-evidence/browser-initial-setup.json)|
|V2-03|PASS|Chrome 导入真实 amd64 与 arm64 报告，首次资产回归产生 50 项变更和 11 项无法判定。另一组实际快照 3 与 262 产生 58 项变更和 8 项无法判定。重复报告复用原快照，格式错误返回 422|[真实资产](../../artifacts/v2/test-evidence/browser-assets.json) · [差异专项](../../artifacts/v2/test-evidence/browser-snapshot-diff.json)|
|V2-04|PASS|Chrome 创建产品与版本，分片发布实际 nginx 制品并分析为 amd64，发布经编辑的契约、两个独立配方版本和必测验收清单|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|V2-05|PASS|Chrome 从空库在同一项目完成资产、预检、复现计划、实际 KVM、复采和原生部署。原生与 Docker 另有双样例证据。制品、计划、部署和归档绑定经服务端逐项复核|[独立空项目闭环](../../artifacts/v2/test-evidence/browser-empty-native-delivery.json) · [双样例流程](../../artifacts/v2/test-evidence/workflow-evidence.json)|
|V2-06|PASS|Chrome 刷新、重新登录、断网重试和项目切换通过。并发重复请求返回同一任务、尝试、KVM 沙箱和部署记录。旧标签收到 409 后打开实际当前尝试，历史报告摘要保持，其他项目不可访问|[连续性](../../artifacts/v2/test-evidence/browser-task-continuity.json) · [并发与历史](../../artifacts/v2/test-evidence/browser-validation-concurrency.json)|
|V2-07|PASS|Chrome 按编号找到旧快照，更换绑定后当前尝试不再有旧计划，历史仍可追溯；直接 API 对旧尝试和错误快照分别返回 409|[browser-binding.json](../../artifacts/v2/test-evidence/browser-binding.json)|
|V2-08|PASS|真实样例从采集事实形成计划，参数应用、复采、重启保持和部署通过。无效时区应用失败并阻断部署|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json) · [planned-profile.json](../../artifacts/v2/test-evidence/planned-profile.json)|
|V2-09|PASS|真实 KVM 的 v2 与 v3 Guest 分别实测 AVX2 不可执行、可执行。独立无默认出口 ARM64 TCG 以真实部署、应用持久写入、重启、重置和清理完成诊断，结论 DEGRADED|[cpu-baselines.json](../../artifacts/v2/test-evidence/cpu-baselines.json) · [arm64-tcg/result.json](../../artifacts/v2/test-evidence/arm64-tcg/result.json) · [arm64-tcg/outer-cleanup.json](../../artifacts/v2/test-evidence/arm64-tcg/outer-cleanup.json)|
|V2-10|PASS|独立 KVM Guest 离线安装 Docker 并启动 Compose 样例，Chrome 访问、刷新、签验、报告摘要和清理均通过。公司包见 V2-18|[browser-docker.json](../../artifacts/v2/test-evidence/browser-docker.json)|
|V2-11|PASS|独立 KVM Guest 原生样例完成自动检查、预览写入与刷新持久化、签验、报告摘要和清理。公司包见 V2-18|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|V2-12|PASS|Chrome 在真实 KVM 上完成 PTY、文件往返摘要、独立源预览与刷新、两轮停止启动、重置擦除、删除与域和覆盖盘无残留|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|V2-13|PASS|Chrome 和直接 API 拒绝缺项签验。实际 Guest 错端口访问失败，报告 FAILED。只记录一项通过时报告 INCOMPLETE，必测实际证据补齐后通过签验。选测跳过须记录原因。实际 ARM64 诊断完成全部必测时仍拒绝签验，报告 INCOMPLETE|[原生签验](../../artifacts/v2/test-evidence/browser-acceptance-evidence.json) · [ARM64 诊断](../../artifacts/v2/test-evidence/arm64-tcg-report/report-gate.json)|
|V2-14|PASS|同一真实运行保留失败、未完成和签验通过版本，四版 HTML 重新下载逐一核对摘要。Chrome 核对 A4 打印、阶段、差异、未知及关联证据，报告可追溯至预检、复采及任务|[归档与打印](../../artifacts/v2/test-evidence/browser-acceptance-archive/result.json) · [报告界面](../../artifacts/v2/test-evidence/browser-evidence-views.json) · [证据关联](../../artifacts/v2/test-evidence/workflow-evidence.json)|
|V2-15|PASS|1 GiB 与 5 GiB 浏览器分片续传、流式下载、Guest 往返、摘要、资源峰值和清理均有实测。取消 5 GiB 复制并重试通过。另在 Guest 文件页刷新后续传 1 GiB，Chrome 原生保存同一文件，暂停后用字节范围续接，核对落盘文件及分段下载摘要|[峰值和耗时](../../artifacts/v2/test-evidence/transfer-resource-peaks/result.json) · [5 GiB 摘要](../../artifacts/v2/test-evidence/transfer-resource-peaks/guest-transfer-5gib.json) · [Guest 原生下载](../../artifacts/v2/test-evidence/native-save-release/browser-guest-native-download.json)|
|V2-16|PASS|实际 Worker 强制退出、Agent/DB/SSH 故障、受控取消与超时、配额、覆盖盘删除错误及隔离盘 ENOSPC。没有重复执行，无法核验的副作用标为人工恢复。清理失败保持配额，重试清除后才释放|[恢复](../../artifacts/v2/test-evidence/recovery-faults.json) · [SSH](../../artifacts/v2/test-evidence/recovery-ssh.json) · [取消和超时](../../artifacts/v2/test-evidence/managed-deployment.json) · [清理](../../artifacts/v2/test-evidence/recovery-cleanup.json) · [ENOSPC](../../artifacts/v2/test-evidence/recovery-enospc.json) · [配额](../../artifacts/v2/test-evidence/concurrency/result.json)|
|V2-17|IN_PROGRESS|Chrome 四角色、配额与访问可见性，跨项目对象和票据拒绝，撤销成员后不可读。实际 DNS 改址、已有连接的双向撤销及沙箱重启后持续阻断均验证。全部危险输入与生产安全复核待完成|[Chrome](../../artifacts/v2/test-evidence/browser-admin.json) · [对象权限](../../artifacts/v2/test-evidence/project-policy-matrix.json) · [出站撤销](../../artifacts/v2/test-evidence/browser-egress-revocation.json)|
|V2-18|BLOCKED|缺合法国产目标系统、两类公司交付包和业务方签验|—|
|V2-19|PASS|同一产品制品离线包在干净 Ubuntu 22.04 和 24.04 各通过 29 项，含 Agent 安装及实际二进制摘要。重启后通过实际 OCI 上传、双架构分析与版本制品查询，报告和部署工作台也已复核。e1b72af937c4 升级回滚 16 项通过|[升级](../../artifacts/v2/test-evidence/upgrade-e1b72af937c4/result.json) · [22.04](../../artifacts/v2/test-evidence/clean-linux-e1-asset-inventory-jammy/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-e1-asset-inventory-noble/result.json) · [发行清单](../../artifacts/v2/test-evidence/offline-inventory-e1-asset-inventory.json) · [系统许可](../../artifacts/v2/test-evidence/offline-license-e1-asset-inventory.json)|

V1 AT-01～AT-14 的历史索引仍在 artifacts/test-evidence。本轮 10 项通过，AT-13 的完整隔离验证继续推进，AT-07、AT-08、AT-10 等待公司制品和正式签验。新增 AT-06 的系统和容器差异、AT-09 的实际部署故障与修正、AT-11 的同模板重建和三版历史报告均已复核。[V2 与 V1 回归索引](../../artifacts/v2/acceptance-index.json)

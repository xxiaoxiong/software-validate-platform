# 视觉评审记录

Chrome 158 首批浏览器执行包含登录、十个功能入口、环境快照详情、验证工作区、任务事件和报告详情，共 37 张截图。三分辨率无全页横向溢出，点击路径、页面刷新和报告字节核验同时经过实际运行。[断言记录](../../artifacts/v2/test-evidence/browser-workbench.json)

|对照|旧版|第二轮|
|---|---|---|
|登录|[单行输入布局](../../artifacts/v2/screenshots/before/00-login.jpg)|[表单标签、密码管理和错误反馈](../../artifacts/v2/screenshots/after/1440x900/00-login.jpg)|
|总览|[统计和原始任务数据](../../artifacts/v2/screenshots/before/01-dashboard.jpg)|[资源准备入口与异常定位](../../artifacts/v2/screenshots/after/1440x900/dashboard.jpg)|
|验证|[九步平铺](../../artifacts/v2/screenshots/before/04-wizard.jpg)|[四阶段、当前工作区与关联对象](../../artifacts/v2/screenshots/after/1440x900/validation-context.jpg)|
|预检|密集横向规则表|[阻断与采集依据](../../artifacts/v2/screenshots/precheck-evidence/1440x900/precheck-blocker-evidence.jpg) · [1280 宽度风险状态](../../artifacts/v2/screenshots/precheck-evidence/1280x720/precheck-warning.jpg) · [窄屏未验证状态](../../artifacts/v2/screenshots/precheck-evidence/412x840/precheck-unknown-evidence.jpg)|
|配方|[产品页只读展示](../../artifacts/v2/screenshots/before/03-product-artifacts.jpg)|[实际创建与编辑为新版本](../../artifacts/v2/screenshots/after/1440x900/recipe-editor.jpg)|
|部署契约|原产品页输入原始规则|[双列字段、事实字典与固定保存区](../../artifacts/v2/screenshots/after/1440x900/contract-editor.jpg)|
|兼容性矩阵|运行记录表|[环境×制品矩阵](../../artifacts/v2/screenshots/after/1440x900/compatibility-grid.jpg) · [单元格追溯](../../artifacts/v2/screenshots/after/1440x900/compatibility-cell.jpg)|
|项目管理|系统管理集中展示|[生效权限与配额](../../artifacts/v2/screenshots/after/1440x900/project-members-quota.jpg) · [查看者权限反馈](../../artifacts/v2/screenshots/after/1440x900/admin-viewer-permission.jpg)|
|常见问题|同页新增与长字段列表|[独立列表、详情和证据链接](../../artifacts/v2/screenshots/after/1440x900/knowledge-evidence.jpg)|

已目视审查新登录、总览、验证上下文、项目管理、契约、兼容性矩阵，以及缩放后的长标题、任务列表和节点能力。首批总览空白调整为顶部对齐，契约窗口采用双列并保留固定保存区。缩放下节点登记表的窄列已改为独立节点卡，CPU 基线等字段可展开。长中文任务名默认保留两行，可通过键盘展开全文。[节点能力截图](../../artifacts/v2/screenshots/after/zoom125/1280x720/admin-node-capability.jpg) · [长标题截图](../../artifacts/v2/screenshots/after/zoom125/1440x900/long-validation-title.jpg)

|评审维度|权重|本轮依据|待扣分项与复核项|
|---|---|---|---|
|视觉一致性与专业度|25|十页统一导航、标题、状态组件和主次动作；缩放下管理能力字段仍可阅读|部分旧详情表格、差异与错误区还保留不同样式|
|信息架构与布局|20|Chrome 与 Edge 在三种窗口尺寸的原生 125% 缩放下通过十页和登录检查；长中文标题可折叠并保留操作区|机型长名称及未覆盖的空项目页面待目视检查|
|交互及工作流|25|双样例路径、重新登录、弱网恢复及切换项目已实测|其余业务错误和无资产分支仍需全覆盖|
|反馈、权限及可访问性|15|十组文本色对满足 4.5:1，弹窗 Escape、焦点恢复和四角色权限有真实证据|还需逐表单键盘复核|
|工程质量|15|基础浏览器回归无页面错误；真实 192 条队列记录逐页读取，前 3 页 60 条互不重复|仍需多浏览器差异和所有旧页面的请求成本复核|

当前版本已用 Chrome 158 和 Edge 159 在原生 125% 复跑。目视复核 1280×720 的部署列表与 1440×900 的任务时间线。顶栏操作和正文右侧完整，宽表内容在表内查看。[Chrome](../../artifacts/v2/test-evidence/native-zoom-chrome/browser-workbench.json) · [Edge](../../artifacts/v2/test-evidence/native-zoom-msedge/browser-workbench.json) · [部署列表](../../artifacts/v2/screenshots/native-zoom-chrome/1280x720/deployments.jpg) · [任务时间线](../../artifacts/v2/screenshots/native-zoom-msedge/1440x900/job-timeline.jpg)

常见问题长标题在列表限制两行并保留完整编号，详情显示正文全称。通过 412×892 的实际页面复核详情在视口内直接打开，关闭后焦点回到原记录。[桌面](../../artifacts/v2/screenshots/knowledge-workspace-chrome/1280x720/knowledge-filtered-detail.jpg) · [窄屏](../../artifacts/v2/screenshots/knowledge-workspace-msedge/412x892/knowledge-filtered-detail.jpg)

条件报告实测页同屏显示结论徽章、归档版本、签验覆盖和五阶段结果。自动检查依据展示四类结果数量，原始检查和签验凭证可以在归档内展开。窄屏的明细表格支持独立横向滚动。 [条件报告](../../artifacts/v2/screenshots/conditional-report/1440x900/report-conditional.jpg)

评分待用户或指定评审人员确认。自动检查、截图与上述开发审查已归档。[缩放、对比度与长列表断言](../../artifacts/v2/test-evidence/browser-visual-density.json) · [工作流恢复](../../artifacts/v2/test-evidence/browser-task-continuity.json) · [角色界面](../../artifacts/v2/test-evidence/browser-admin.json)

环境模板创建区新增明确的参数标签与两组可展开设置。独立空库记录了从无项目、同步节点、镜像验证到模板落库的实际界面。[无项目](../../artifacts/v2/screenshots/after/1440x900/initial-empty-platform.jpg) · [节点](../../artifacts/v2/screenshots/after/1440x900/initial-synchronized-node.jpg) · [镜像验证](../../artifacts/v2/screenshots/after/1440x900/initial-image-probe.jpg) · [离线依赖](../../artifacts/v2/screenshots/after/1440x900/offline-ubuntu-dependency.jpg)

账号菜单的「修改密码」使用原生弹窗和独立输入标签。Chrome 实测打开时焦点进入当前密码，按 Escape 回到账号菜单，验证失败的反馈出现在表单内。[弹窗](../../artifacts/v2/screenshots/after/1440x900/password-change-dialog.jpg) · [断言](../../artifacts/v2/test-evidence/browser-password-change.json)

空项目完整原生链路的工作台与 Guest 应用已录制。工作台末帧包含通过结论、报告版本、摘要和关联对象。应用末帧显示真实 HTTP 写入一次并在刷新后保留。两段录像的路径、时长与校验记录可从证据索引打开。[录像与报告索引](../../artifacts/v2/test-evidence/browser-empty-native-delivery.json) · [画面检查](../../artifacts/v2/test-evidence/browser-empty-video-review.json) · [报告界面](../../artifacts/v2/screenshots/after/1440x900/empty-delivery-workbench-playback.jpg)

验证任务的名称搜索与进阶筛选共用一个表单。1280×720 的实际任务确认日期控件、阶段和结论在同屏可读，过滤后打开实测详情再返回仍保留原条件。[列表截图](../../artifacts/v2/screenshots/after/1280x720/validation-filters.jpg) · [浏览器断言](../../artifacts/v2/test-evidence/browser-validation-filters.json)

部署详情采用独立路由和五个分区，历史失败可以定位日志。Chrome 复核日志面板对键盘焦点的转移和恢复、Docker 探测提醒、漂移分区刷新与返回后保留筛选。[实际失败](../../artifacts/v2/screenshots/after/1440x900/deployment-failed-log.jpg) · [漂移分区](../../artifacts/v2/screenshots/after/1440x900/deployment-detail-drift.jpg)

1280×720 下验证了总览的实际待签验和阻断数量，卡片直达对应任务。验证列表将日期输入成对显示，已归档的未完成报告仍明确标出待签验。独立空项目的零预留和配置上限清楚区分。[总览](../../artifacts/v2/screenshots/after/1280x720/dashboard-validation-counts.jpg) · [待签验列表](../../artifacts/v2/screenshots/after/1280x720/dashboard-pending-list.jpg) · [独立空项目](../../artifacts/v2/screenshots/after/1280x720/dashboard-empty-project-quota.jpg)

客户环境页在 1280×720 复核了两种架构的完整摘要、离线命令和弹窗焦点。历史快照经全库搜索后，从详情返回保留原条目。[采集器下载](../../artifacts/v2/screenshots/after/1280x720/environment-collector-release.jpg) · [历史快照](../../artifacts/v2/screenshots/after/1280x720/environment-historical-snapshot.jpg)

快照差异页同屏对照基准值、目标值、状态和影响。实际 ARM64 与 AMD64 架构变化可展开来源，重复采集的双侧未测状态显示「无法判定」。[架构差异](../../artifacts/v2/screenshots/after/1280x720/environment-diff-architecture.jpg) · [双侧未测](../../artifacts/v2/screenshots/after/1280x720/environment-diff-unmeasured.jpg)

Edge 159 复跑三个分辨率和 125% 等效布局。部署表在 1440×900 的等效宽度可读，筛选与列标题均保留。Chrome 已签验列表显示证据摘要和下载位置，归档的打印首页显示五阶段结论及目标环境。[Edge 部署](../../artifacts/v2/screenshots/edge/zoom125/1440x900/deployments.jpg) · [签验](../../artifacts/v2/screenshots/after/1440x900/acceptance-signed-evidence.jpg) · [打印首页](../../artifacts/v2/test-evidence/browser-acceptance-archive/print-page-1.png)

Rocky 实测模板中核对了单行 SELinux 控件和已选 RPM。沙箱页先展示实际版本、系统参数与安全状态，再展开实际签名输出。两页检查了全页横向溢出。[环境模板](../../artifacts/v2/screenshots/rocky/1440x900/offline-rocky-dependency.jpg) · [签名与实测](../../artifacts/v2/screenshots/rocky/1440x900/offline-rocky-runtime.jpg)

实测快照在 1280×720 可查看关键环境摘要和报告动作。事实页签显示各域数量，长 CPU 标志列表和采集时间可逐项展开。Chrome 与 Edge 的页面均核对了横向边界。[摘要](../../artifacts/v2/screenshots/snapshot-final/1280x720/snapshot-summary-chrome.jpg) · [来源](../../artifacts/v2/screenshots/snapshot-final/1440x900/snapshot-fact-source-msedge.jpg)

真实契约的版本比较在 1280×720 同屏显示新增、移除和规则字段变更，新增和移除规则可展开完整内容。Escape 关闭比较窗并回到触发按钮。[版本差异](../../artifacts/v2/screenshots/after/1280x720/contract-version-differences.jpg)

沙箱清单在 1280×720 同屏显示筛选、实际状态、资源、剩余时长及操作菜单。实际历史记录通过名称或编号查找，链接回到原验证尝试。[沙箱清单](../../artifacts/v2/screenshots/after/1280x720/sandbox-inventory-real.jpg)

全屏终端保留会话、剪贴板和退出全屏操作，正文按 PTY 尺寸重新绘制。[Chrome](../../artifacts/v2/screenshots/after/1280x720/terminal-fullscreen-chrome.jpg) · [Edge](../../artifacts/v2/screenshots/after/1280x720/terminal-fullscreen-msedge.jpg)

真实配方运行的步骤表并列展示退出码和预期，特殊执行身份直接标在步骤名下。[配方表单](../../artifacts/v2/screenshots/after/1440x900/recipe-execution-editor.jpg) · [实际日志](../../artifacts/v2/screenshots/after/1440x900/recipe-execution-result.jpg)

Docker 配方弹窗并列展示离线依赖名称与摘要，凭据配置下沉到对应步骤。运行详情对凭据步骤显示隐藏输出说明和真实退出码。[离线依赖](../../artifacts/v2/screenshots/recipe-inputs/1440x900/recipe-offline-dependencies.jpg) · [凭据引用](../../artifacts/v2/screenshots/recipe-inputs/1440x900/recipe-credential-references.jpg) · [运行日志](../../artifacts/v2/screenshots/recipe-inputs/1440x900/recipe-credential-run.jpg)

运行中步骤位于历史步骤表上方。Chrome 实测的实时视图并列显示步骤名和运行状态，等宽输出区展示标准输出、错误流及脱敏结果。[执行中](../../artifacts/v2/screenshots/live-step/1440x900/deployment-live-output-running.jpg) · [重连补取](../../artifacts/v2/screenshots/live-step/1440x900/deployment-live-output-recovered.jpg)

部署阶段明确显示已完成的完整性校验与真实传输。HTTP 自动检查处于观察窗口时，实际首轮结果显示在实时日志区，检查通过后的复查结果保留在任务事件中。[检查执行中](../../artifacts/v2/screenshots/deployment-phases/1440x900/deployment-automatic-checks-running.jpg)

制品分析页默认展示实际架构、格式、系统、依赖和风险，详细证据可按需展开。双架构 OCI 出现两条平台记录。配置损坏时仍展示另一条已解析记录，同时突出待确认状态及摘要错误。[双平台](../../artifacts/v2/screenshots/oci-analysis/1440x900/oci-two-platforms.jpg) · [配置损坏](../../artifacts/v2/screenshots/oci-analysis/1440x900/oci-invalid-config.jpg)

产品清单同时展示多架构、最近版本和预检阶段。旧版本历史保留独立部署与未签验报告。尝试详情把固定资产和实际执行证据分别排列。[产品清单](../../artifacts/v2/screenshots/product-history/1440x900/products-version-summary.jpg) · [版本历史](../../artifacts/v2/screenshots/product-history/1440x900/products-version-history.jpg) · [固定尝试](../../artifacts/v2/screenshots/product-history/1440x900/products-attempt-detail.jpg)

制品上传区展示文件名、大小和绑定字段。Chrome 过期恢复实测显示新会话的完成进度、摘要及旧会话过期说明。[拖放后](../../artifacts/v2/screenshots/upload-recovery/1440x900/artifact-upload-drop.jpg) · [会话过期后恢复](../../artifacts/v2/screenshots/upload-recovery/1440x900/artifact-upload-expired-recovered.jpg)

Guest 传输对话框显示当前文件、实际已传输字节和目标目录。下载暂停时，当前位置与继续、取消操作保留在文件页顶部，完成后显示摘要核对结果。[上传暂停](../../artifacts/v2/screenshots/guest-download-resume/1440x900/guest-direct-upload-paused.jpg) · [下载暂停](../../artifacts/v2/screenshots/guest-download-resume/1440x900/guest-download-paused.jpg) · [下载完成](../../artifacts/v2/screenshots/guest-download-resume/1440x900/guest-download-verified.jpg)

文件清单同时展示可读容量和实际修改时间，固定文本编辑器的状态提示出现在内容旁。保存冲突时，用户的输入留在原处。Chrome 与 Edge 的文件页均通过横向溢出检查。[Chrome 覆盖确认](../../artifacts/v2/screenshots/guest-file-workspace/1440x900/guest-editor-confirm-overwrite.jpg) · [Chrome 保存冲突](../../artifacts/v2/screenshots/guest-file-workspace/1440x900/guest-editor-conflict.jpg) · [Edge 重新打开](../../artifacts/v2/screenshots/guest-file-workspace/1280x720/guest-editor-reopened.jpg)

配方工作区显示草稿和发布状态。编辑器保留保存草稿及发布两个入口，另一页面已更新时会在原表单中提示重新打开。[配方草稿](../../artifacts/v2/screenshots/recipe-drafts/1440x900/recipe-draft-editor.jpg) · [并行编辑提示](../../artifacts/v2/screenshots/recipe-drafts/1440x900/recipe-draft-stale.jpg) · [版本记录](../../artifacts/v2/screenshots/recipe-drafts/1440x900/recipe-draft-version-history.jpg)

自动检查轮次的四种状态保持独立汇总。桌面表格可完整阅读，手机宽度下横向滚动限定在表格区域。历史轮次与当前执行状态各有标记。[1440×900](../../artifacts/v2/screenshots/automatic-checks-final/1440x900/automatic-checks-history.jpg) · [1280×720](../../artifacts/v2/screenshots/automatic-checks-final/1280x720/automatic-checks-history.jpg) · [412×892](../../artifacts/v2/screenshots/automatic-checks-final/412x892/automatic-checks-history.jpg)

报告列表返回后保留筛选及页码。知识条目详情将真实报告和固定验证尝试并列，用户可直接回查历史证据。[报告第二页](../../artifacts/v2/screenshots/knowledge-report/1440x900/report-filtered-page-two.jpg) · [报告版本](../../artifacts/v2/screenshots/knowledge-report/1440x900/report-actual-version-history.jpg) · [常见问题关联证据](../../artifacts/v2/screenshots/knowledge-report/1440x900/knowledge-historical-validation.jpg)

兼容性矩阵在手机宽度下把横向滚动限定在内容区域，环境和制品分页独立。单元格详情展示真实五阶段结论及关联入口。[移动矩阵](../../artifacts/v2/screenshots/matrix-filters/412x892/compatibility-matrix-scrolled-region.jpg) · [五阶段单元格](../../artifacts/v2/screenshots/matrix-filters/1440x900/compatibility-matrix-validated-cell.jpg)

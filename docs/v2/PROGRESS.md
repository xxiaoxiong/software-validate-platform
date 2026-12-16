# 第二轮逐项进度

本机 Windows Docker Desktop，分支 codex/v2-workbench，基线 0bf5019。运行命令和证据口径见 [TEST_EVIDENCE](TEST_EVIDENCE.md)。历史证据不计本轮 PASS。

下表保留全部任务号。源码主要路径为 frontend/src、backend/app、schemas、scripts/v2。缺项只在相应门禁完成后更新。

## R0

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R0-01|PASS|控制面、独立测试库、迁移头、执行节点与镜像基线|[r0-ci.log](../../artifacts/v2/test-evidence/r0-ci.log)|
|R0-02|PASS|旧启动路径、Chrome 十个入口及原始登录截图|[r0-ci.log](../../artifacts/v2/test-evidence/r0-ci.log)|
|R0-03|IN_PROGRESS|已登记十个工作区与主要 API。逐按钮和异常态仍待补|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R0-04|PASS|BASELINE、DESIGN_SPEC、PROGRESS 已建立并进入实际改造|[r0-ci.log](../../artifacts/v2/test-evidence/r0-ci.log)|

## R1

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R1-01|IN_PROGRESS|已统一基础 tokens、主题、状态图标；旧业务页部分仍使用历史内联样式|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-02|PASS|分组导航、项目切换、面包屑、账号、帮助、任务中心、折叠与窄屏布局|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-03|IN_PROGRESS|已统一标题、数据表、状态、原生弹窗、确认及分页；所有旧交互未迁移|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R1-04|IN_PROGRESS|任务事件、预检结论、报告阶段与证据已拆分；完整日志组件待补|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-05|IN_PROGRESS|真实详情、刷新与换项目已验证；深链接与权限覆盖未穷举|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-06|IN_PROGRESS|安全 GET 重试、取消、响应规范化，部署 REST 事件追赶；旧 SSE 接口迁移未全验|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R1-07|IN_PROGRESS|登录与空项目、新建项目及准备入口可运行；完整密码管理待补|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R1-08|IN_PROGRESS|vue-tsc、Ruff、Chrome 键盘、十组颜色及三分辨率 125% 等效布局已通过。逐表单可访问性和人工评审待补|[browser-visual-density.json](../../artifacts/v2/test-evidence/browser-visual-density.json)|

## R2

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R2-01|IN_PROGRESS|资源入口和新建验证任务已接入，准备清单仍有未覆盖条目|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-02|IN_PROGRESS|真实队列、状态、失败、预留与报告；缺完整业务待验数量和资源峰值|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-03|PASS|最近异常进入真实任务事件，更新时不传其他项目异常|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-04|IN_PROGRESS|环境栏目、搜索、弹窗导入、深链接和真实样例；采集器下载元数据及分页待完善|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R2-05|IN_PROGRESS|可筛选事实域、原始报告与摘要，主机详情披露与字段显示尚有缺项|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-06|IN_PROGRESS|已有真实差异路径迁移到栏目，需补最新筛选与未知态浏览器证据|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-07|IN_PROGRESS|产品可搜索，独立详情、版本切换和用途栏目；历史、架构与状态覆盖未全|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R2-08|IN_PROGRESS|暂停、选择文件、SHA-256 校验与分片续传实测。尚缺完整拖放和失效分支|[browser-transfer.json](../../artifacts/v2/test-evidence/browser-transfer.json)|
|R2-09|IN_PROGRESS|保留制品分析，未知二进制只保留元数据；OCI 多架构页面需专项测试|[browser-transfer.json](../../artifacts/v2/test-evidence/browser-transfer.json)|
|R2-10|IN_PROGRESS|可视化规则与高级 JSON，仍需全比较器、导出与版本差异复测|—|
|R2-11|IN_PROGRESS|实际通过浏览器发布、修订与保留配方。执行身份、secret 引用和全离线配置待补|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R2-12|IN_PROGRESS|已建立不可变清单与操作端，部署签验需完成实际闭环|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R2-13|IN_PROGRESS|服务端验证任务及历史尝试列表已经实现，分页、筛选与重新登录恢复未全覆盖|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-14|IN_PROGRESS|快照入口和发布版本选择实跑，阻断与候选提示、历史发起仍可完善|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-15|IN_PROGRESS|保留真实预检结果，视觉优先级与全部判定分支待复查|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-16|IN_PROGRESS|同节点约束、镜像摘要、候选节点与配置显示，节点或模板切换待补验证|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R2-17|IN_PROGRESS|实际创建、事务存 job ID、刷新恢复以及任务中心已测；多种异常和重试待补|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-18|IN_PROGRESS|真实部署及事件跟踪已运行；步骤、重试和日志进一步统一|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-19|IN_PROGRESS|检查重跑、实际比对与漂移仍需完整浏览器复测|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-20|IN_PROGRESS|实测预览读写与刷新，签验流程接入固定清单；以最新原生脚本为准|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-21|IN_PROGRESS|报告详情、阶段、差异、下载摘要。新任务报告生成与签验需完整复测|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-22|IN_PROGRESS|验证选择更新生成新尝试，拒绝旧绑定。尚缺全并发回归|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R2-23|IN_PROGRESS|沙箱列表、搜索及真实创建经过浏览器验证，列表资源和任务信息未全|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|R2-24|PASS|沙箱独立路由、六个工作区、任务与操作记录；独立 KVM 由 Chrome 实际创建、连续停止/启动两次、重置和删除，刷新保留文件标签|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|R2-25|IN_PROGRESS|xterm、PTY、Ctrl+C、切页关闭与真实 Guest 命令已测，全屏及跨浏览器交互未全覆盖|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|R2-26|IN_PROGRESS|Chrome 文件上传及下载摘要通过，1 GiB 与 5 GiB 经项目制品真实复制和下载已核对。续传、明确取消与目录面包屑待补|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json) · [guest-transfer-5gib.json](../../artifacts/v2/test-evidence/guest-transfer-5gib.json)|
|R2-27|IN_PROGRESS|独立源真实浏览器验证，复杂路由、Cookie、WS 代理和上传未全验|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R2-28|IN_PROGRESS|部署步骤、事件追赶与验收组件复用，完整详情路由和筛选待补|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-29|IN_PROGRESS|报告产品、版本和结论筛选、验收覆盖率、关联任务及缺项回跳已通过 Chrome，客户筛选有 PostgreSQL 集成证据。多版本切换与长列表全量未测|[browser-evidence-views.json](../../artifacts/v2/test-evidence/browser-evidence-views.json) · [final-frontend-ci.log](../../artifacts/v2/test-evidence/final-frontend-ci.log)|
|R2-30|IN_PROGRESS|分页矩阵与五阶段证据详情已接入实际快照、制品和运行。Chrome 验证了版本、后端过滤与缺失组合；完整筛选和长矩阵组合待测|[browser-evidence-views.json](../../artifacts/v2/test-evidence/browser-evidence-views.json)|
|R2-31|IN_PROGRESS|Chrome 通过列表、标签搜索、可编辑详情、复制、删除及现有真实报告和部署证据链接，验证任务跳转待扩测|[browser-evidence-views.json](../../artifacts/v2/test-evidence/browser-evidence-views.json)|
|R2-32|IN_PROGRESS|管理员从界面创建账号、配置成员与配额，Worker 实际拒绝超额创建。镜像已在节点实测；节点完整注册、下线和审计操作待扩测|[browser-admin.json](../../artifacts/v2/test-evidence/browser-admin.json) · [browser-image.json](../../artifacts/v2/test-evidence/browser-image.json)|
|R2-33|IN_PROGRESS|空态、确认、反馈与部分分页迁移，尚余多处历史表格与错误分支|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|R2-34|IN_PROGRESS|三分辨率、长表、键盘导航有记录；全站焦点、缩放及弱网待补|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|

## R3

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R3-01|IN_PROGRESS|Alembic 真实迁移，任务及尝试保留实际绑定，检查任务与历史映射还需完善|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R3-02|IN_PROGRESS|事务绑定 Job、幂等请求和旧 revision 拒绝；刷新实测，完整多标签并发待验|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R3-03|IN_PROGRESS|服务端核对当前尝试、关联 ID、制品摘要与计划。跨全部接口绑定与状态需扩测|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R3-04|IN_PROGRESS|执行态与结论拆分；仍需完善统一诊断和故障处理入口|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R3-05|IN_PROGRESS|配方界面与校验、不可变修订，仍缺完整草稿与密钥治理|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R3-06|IN_PROGRESS|产品、配方、契约、节点登记与项目准备入口；配置能力与全场景未验证|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|R3-07|IN_PROGRESS|Chrome 触发真实 Ubuntu KVM 启动、文件摘要、SSH、实测快照及清理；多节点、镜像变化与 TCG 实测待补|[browser-image.json](../../artifacts/v2/test-evidence/browser-image.json)|
|R3-08|IN_PROGRESS|新增业务签验、报告和成员能力检查，Chrome 实测四角色与全局角色上限。旧 API 全面迁移及对象级组合尚需补测|[browser-admin.json](../../artifacts/v2/test-evidence/browser-admin.json)|
|R3-09|IN_PROGRESS|终端短票据、报告 Bearer 下载、部署 REST 事件及旧 SSE 请求头鉴权。还需专用下载票据、重放/撤销与全量权限回归|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json) · [final-frontend-ci.log](../../artifacts/v2/test-evidence/final-frontend-ci.log)|
|R3-10|PASS|真实原生与 Docker 样例分别绑定不同的固定清单版本，集成测试核对未绑定的旧记录|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json) · [browser-docker.json](../../artifacts/v2/test-evidence/browser-docker.json) · [current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R3-11|IN_PROGRESS|真实双样例分别完成两项必测并签验。证据要求、选测跳过及失败状态仍需扩大浏览器覆盖|[browser-docker.json](../../artifacts/v2/test-evidence/browser-docker.json)|
|R3-12|IN_PROGRESS|报告需清单、签名、复核、摘要与检查一致。全状态覆盖待扩展|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R3-13|IN_PROGRESS|已覆盖漏测、伪造身份、诊断及旧绑定；镜像和跨项目专项待完善|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|

## R4

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|R4-01|IN_PROGRESS|已识别镜像、CPU、数据盘、安全、运行库与复采路径，完整能力矩阵待补|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R4-02|IN_PROGRESS|版本化 SystemProfile 和实测三值。通用离线动作类型仍需拓展|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R4-03|IN_PROGRESS|规划使用同节点且启动前重验，尚缺混合节点实际资源测试|—|
|R4-04|IN_PROGRESS|镜像摘要及 OS 差异仍进门禁，完整内核精确匹配需要补齐|—|
|R4-05|TODO|离线依赖版本、许可和校验清单仍待建设|—|
|R4-06|IN_PROGRESS|真实 Guest 时区与 vm.swappiness 配置及重启复核通过，未覆盖所有环境适配器|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R4-07|IN_PROGRESS|实际客户事实样本生成的计划保存时区及 sysctl 配置前后测量，失败样例留有命令退出码；v2/v3 CPU 可见与执行分别采集。其他配置类型需补|[planned-profile.json](../../artifacts/v2/test-evidence/planned-profile.json) · [cpu-baselines.json](../../artifacts/v2/test-evidence/cpu-baselines.json)|
|R4-08|IN_PROGRESS|仅允许两项版本化参数。自动有限修正与差异历史仍待拓展|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R4-09|IN_PROGRESS|从真实快照创建计划并实测。受支持配置部署成功，无法应用的时区保留失败与实测值，复现阻断及部署 409。完整漂移矩阵待补|[planned-profile.json](../../artifacts/v2/test-evidence/planned-profile.json)|
|R4-10|IN_PROGRESS|展示节点、目标参数与实测差异；缺完全可选节点及离线资产操作覆盖|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|
|R4-11|IN_PROGRESS|越界值拒绝、两个参数真实实测、重启通过，其余组合需节点与离线包|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json)|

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
|R6-02|IN_PROGRESS|实际暂停与离线后续传，错误摘要与 NUL 入库修复。全量过期、配额和 并发回归仍待补|[browser-transfer.json](../../artifacts/v2/test-evidence/browser-transfer.json)|
|R6-03|IN_PROGRESS|真实 1 GiB 与 5 GiB 完成 Guest SFTP 往返和覆盖确认。显式传输取消、归档与异常路径需补|[guest-transfer-5gib.json](../../artifacts/v2/test-evidence/guest-transfer-5gib.json)|
|R6-04|IN_PROGRESS|1 GiB 与 5 GiB 实测浏览器续传、平台下载与 Guest 往返，摘要一致并清理 Guest。隔离复测的进程内存、文件缓存和磁盘峰值仍待补|[browser-transfer-5gib.json](../../artifacts/v2/test-evidence/browser-transfer-5gib.json) · [guest-transfer-5gib.json](../../artifacts/v2/test-evidence/guest-transfer-5gib.json)|
|R6-05|IN_PROGRESS|复用既有 claim、lease、fencing，本轮完整外部副作用审计未完成|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R6-06|IN_PROGRESS|安装步骤使用独立运行 ID 和 systemd 单元，真实取消和超时确认进程终止，副作用保留人工恢复；真实 Worker 丢失的安装步骤未重放，待补旧步骤恢复核验操作|[managed-deployment.json](../../artifacts/v2/test-evidence/managed-deployment.json) · [recovery-faults.json](../../artifacts/v2/test-evidence/recovery-faults.json)|
|R6-07|IN_PROGRESS|实际 Agent 重启、Worker kill、数据库故障、取消、超时、配额与 Guest 清理有证据；其余 SSH、启动中断、测试盘空间耗尽、清理失败继续验证|[recovery-faults.json](../../artifacts/v2/test-evidence/recovery-faults.json) · [managed-deployment.json](../../artifacts/v2/test-evidence/managed-deployment.json)|
|R6-08|IN_PROGRESS|终端会话释放、临时 Guest 清理有记录，长期对账和失败队列待验|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|R6-09|IN_PROGRESS|真实 PTY、一次性短票据、Ctrl+C、尺寸与切页验证；重放、过期、节流持续测试待补|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|R6-10|IN_PROGRESS|保留历史凭据风险记录，审查本轮新增内容后再定结论|—|
|R6-11|IN_PROGRESS|保留现有类型化 Agent。最小权限部署与专项防御复测未完成|—|
|R6-12|IN_PROGRESS|Guest 继续默认隔离，本轮完整授权/撤销/DNS/重启回归未做|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R6-13|IN_PROGRESS|独立无默认路由的外层 KVM 内完成 ARM64 TCG 真实诊断与清理，镜像使用已校验摘要；独立负向组合继续验证|[arm64-tcg/result.json](../../artifacts/v2/test-evidence/arm64-tcg/result.json)|
|R6-14|IN_PROGRESS|真实独立源预览带来一次持久写入，其他代理行为及短票据专项未完整|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|R6-15|IN_PROGRESS|修复总览项目隔离与部分通用 JWT 暴露，权能全矩阵和遗留入口需专项复测|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|R6-16|IN_PROGRESS|真实 KVM 1/2/4 均成功，墙钟约 36/62/129 秒，内存采样约 1682/2616/4469 MiB，实际超额拒绝。持续峰值采样与前端长列表专项待补|[concurrency/result.json](../../artifacts/v2/test-evidence/concurrency/result.json)|
|R6-17|PASS|独立项目连续运行 7233.44 秒，实际创建、复采、运行与删除 76 个 KVM Guest，无欠清理节点域、覆盖盘或活动项目预留。过程采样包含 readiness、磁盘及节点资源|[初轮](../../artifacts/v2/test-evidence/kvm-soak.log) · [复测](../../artifacts/v2/test-evidence/v2-soak-1797406867126.json)|
|R6-18|IN_PROGRESS|数据库真实停止时存活 200、就绪 503，恢复后就绪 200；隔离 Worker 强制退出后的任务状态实测保留。磁盘水位与指标采样待补|[recovery-faults.json](../../artifacts/v2/test-evidence/recovery-faults.json)|
|R6-19|IN_PROGRESS|真实升级回滚 14 项通过，Ubuntu 22.04 和 24.04 干净 Guest 离线安装、恢复、重启及 Chrome 分别通过 29 项。发行清单已生成，正式目标物理节点和许可复核尚缺|[升级](../../artifacts/v2/test-evidence/upgrade/result.json) · [22.04](../../artifacts/v2/test-evidence/clean-linux-browser/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-noble/result.json)|
|R6-20|IN_PROGRESS|本机 Ruff、pytest、Go 和前端检查通过；CI 远端和许可审查未全|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|

## R7

|任务|状态|进度、验证结果与缺项|本轮证据|
|---|---|---|---|
|11.1 浏览器与视觉|IN_PROGRESS|100% 与 125% 等效三尺寸通过，目视并修订长标题及节点卡；真实队列 192 条及键盘、色对通过。剩余交互与指定人员评审待确认|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json) · [browser-visual-density.json](../../artifacts/v2/test-evidence/browser-visual-density.json)|
|11.2 验收场景与 V1 回归|IN_PROGRESS|逐条结果见下表，样例与正式业务范围分别记录|[acceptance-index.json](../../artifacts/v2/acceptance-index.json)|
|12.1 交付物|IN_PROGRESS|九份交付文档及证据索引已建立，仍随复测持续更新|[test-evidence](TEST_EVIDENCE.md)|

## V2 验收

|场景|状态|实际范围与缺项|证据|
|---|---|---|---|
|V2-01|IN_PROGRESS|三尺寸 37 张真实截图，待全覆盖与人工视觉评审|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|V2-02|IN_PROGRESS|新项目、镜像、模板的操作覆盖需完善|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|V2-03|PASS|Chrome 导入真实 amd64 与 arm64 报告，实测 50 项变更、5 项无法判定，重复内容复用原快照，格式错误返回 422|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|V2-04|PASS|Chrome 创建产品与版本，分片发布实际 nginx 制品并分析为 amd64，发布经编辑的契约、两个独立配方版本和必测验收清单|[browser-assets.json](../../artifacts/v2/test-evidence/browser-assets.json)|
|V2-05|PASS|Chrome 创建任务、固定版本、预检、生成和确认计划。独立 KVM Guest 完成复采，各 104 项事实，且制品、计划、部署和归档绑定一致|[workflow-evidence.json](../../artifacts/v2/test-evidence/workflow-evidence.json) · [browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|V2-06|PASS|Chrome 刷新、重新登录、双击、断网重试、项目切换通过。服务端同幂等键返回原任务，另一个项目无原列表记录|[browser-task-continuity.json](../../artifacts/v2/test-evidence/browser-task-continuity.json) · [browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|V2-07|IN_PROGRESS|新增数据库集成测试验证非法绑定与旧版本拒绝，浏览器尚需扩大覆盖|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|V2-08|PASS|真实样例从采集事实形成计划，参数应用、复采、重启保持和部署通过。无效时区应用失败并阻断部署|[guest-system-profile.json](../../artifacts/v2/test-evidence/guest-system-profile.json) · [planned-profile.json](../../artifacts/v2/test-evidence/planned-profile.json)|
|V2-09|PASS|真实 KVM 的 v2 与 v3 Guest 分别实测 AVX2 不可执行、可执行。独立无默认出口 ARM64 TCG 以真实部署、应用持久写入、重启、重置和清理完成诊断，结论 DEGRADED|[cpu-baselines.json](../../artifacts/v2/test-evidence/cpu-baselines.json) · [arm64-tcg/result.json](../../artifacts/v2/test-evidence/arm64-tcg/result.json) · [arm64-tcg/outer-cleanup.json](../../artifacts/v2/test-evidence/arm64-tcg/outer-cleanup.json)|
|V2-10|PASS|独立 KVM Guest 离线安装 Docker 并启动 Compose 样例，Chrome 访问、刷新、签验、报告摘要和清理均通过。公司包见 V2-18|[browser-docker.json](../../artifacts/v2/test-evidence/browser-docker.json)|
|V2-11|PASS|独立 KVM Guest 原生样例完成自动检查、预览写入与刷新持久化、签验、报告摘要和清理。公司包见 V2-18|[browser-validation.json](../../artifacts/v2/test-evidence/browser-validation.json)|
|V2-12|PASS|Chrome 在真实 KVM 上完成 PTY、文件往返摘要、独立源预览与刷新、两轮停止启动、重置擦除、删除与域和覆盖盘无残留|[browser-guest.json](../../artifacts/v2/test-evidence/browser-guest.json)|
|V2-13|IN_PROGRESS|固定清单、伪造身份拒绝、缺测试项拒绝有数据库集成证据|[current-ci.log](../../artifacts/v2/test-evidence/current-ci.log)|
|V2-14|IN_PROGRESS|报告阶段视图及 HTML 真实摘要已验证，历史关联需扩展|[browser-workbench.json](../../artifacts/v2/test-evidence/browser-workbench.json)|
|V2-15|IN_PROGRESS|1 GiB 与 5 GiB 浏览器续传、流式下载、Guest 往返、摘要和清理完成；峰值测量仍需补|[browser-transfer-5gib.json](../../artifacts/v2/test-evidence/browser-transfer-5gib.json) · [guest-transfer-5gib.json](../../artifacts/v2/test-evidence/guest-transfer-5gib.json)|
|V2-16|IN_PROGRESS|本轮实际 Worker、Agent、数据库故障及恢复、取消、超时和配额已测。SSH 断连及其余清理失败组合待实测|[recovery-faults.json](../../artifacts/v2/test-evidence/recovery-faults.json) · [managed-deployment.json](../../artifacts/v2/test-evidence/managed-deployment.json)|
|V2-17|IN_PROGRESS|Chrome 四角色、项目可见性及配额拒绝通过。完整网络与 Guest 文件路径权限矩阵待验|[browser-admin.json](../../artifacts/v2/test-evidence/browser-admin.json) · [workspace-ci.log](../../artifacts/v2/test-evidence/workspace-ci.log)|
|V2-18|BLOCKED|缺合法国产目标系统、两类公司交付包和业务方签验|—|
|V2-19|IN_PROGRESS|最新 a61fb2d539e4 在独立栈升级回滚 14 项通过。两种干净 Ubuntu Guest 分别以真实 Chrome 验收 29 项。公开依赖记录已生成，最新构建的干净安装、独立物理 Linux 节点与许可复核仍需完成|[升级](../../artifacts/v2/test-evidence/upgrade-a61fb2d539e4/result.json) · [22.04](../../artifacts/v2/test-evidence/clean-linux-browser/result.json) · [24.04](../../artifacts/v2/test-evidence/clean-linux-noble/result.json)|

V1 AT-01～AT-14 的历史索引仍在 artifacts/test-evidence。当前尚未完整按 V2 重新执行，详细分开统计。

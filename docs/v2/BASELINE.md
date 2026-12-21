# 第二轮基线

基线提交 0bf5019，改造分支 codex/v2-workbench。开工时工作区已有 v2 任务书和 V1 文档移入 docs/history 的改动，这些改动继续保留。V1 交付记录和实验数据用于定位差距，本轮复测单独存证。[V1 交付记录](../history/FINAL_DELIVERY.md)

Windows 开发机使用 Docker Desktop 及 WSL2。控制面为 vvplocal，工作台与预览仅监听 127.0.0.1 的 8088 和 8089。已存在专用 vvp-lab、KVM、Ubuntu amd64 Jammy/Noble 基础镜像以及项目 1 的样例数据。在线数据库迁移头 d4e6f8a1b2c3，CI 在独立 vvp_test 执行。Node 22.23.1，npm 10.9.8，Chrome 158.0.8127.88。V1 原页面十个入口实测加载通过，另有独立登录截图和 78 项后端基线。[旧版截图](../../artifacts/v2/screenshots/before/) · [基线 CI](../../artifacts/v2/test-evidence/r0-ci.log)

## 页面与操作基线

|工作区|V1 核心入口与 API|访问与状态问题|第二轮映射|
|---|---|---|---|
|总览|刷新，dashboard 与 execution-nodes|没有准备入口，失败转储 JSON，节点仅管理员可见，总览部分数据越出项目作用域|R1-02、R2-01～03、R6-15|
|客户环境|客户、导入、档案、环境快照、差异|导入需 delivery 及以上，动作与长表混排，无快照路由|R2-04～06|
|产品与制品|产品及版本、上传会话、制品分析、契约、配方|写入需 engineer 及以上，配方只读，整文件哈希，列表与编辑堆叠|R2-07～12、R6-01～02|
|验证向导|预检、复现计划、沙箱、部署、检查、人工、报告|页面包含九步和所有请求，任务完成后才保留 ID，选项变化会留下旧引用|R2-13～22、R3-01～04、R3-10～13|
|沙箱与终端|模板创建、生命周期、SSH/SFTP、WS、预览|技术操作需工程权限，文本式终端；详情依靠 App.vue 内存 tab，文件上传限制 64 MiB|R2-23～27、R6-03、R6-09、R6-14|
|部署与检查|部署列表、检查、验收、报告|状态和细节堆叠，EventSource 带登录 JWT，任务和报告跳转有限|R2-28、R3-09|
|报告|详情、HTML 下载|列表与内嵌详情混排，下载使用 URL 登录 JWT，验收覆盖门禁缺固定集合|R2-29、R3-10～13|
|矩阵|矩阵、预检历史、复现计划|不同结论混在同屏，组合筛选有限|R2-30|
|常见问题|搜索、创建、编辑与删除知识记录|列表和编辑区堆叠，浏览器原生二次确认|R2-31、R2-33|
|系统管理|镜像、模板、节点同步/对账、资源、日志、用户|仅管理员可操作，无节点注册界面，手填引用可把镜像标为验证|R2-32、R3-06～08|

F01～F14 按任务书映射推进。F02 已在代码中定位到 App 的 tab 和各页面 onMounted，F03 在 Wizard 的选项重置、恢复和轮询逻辑，F04 在产品配方展示段，F05 在 Admin 的镜像验证提交，F07 在 API 的上传哈希，F08 在报告接受任意验收记录的判断，F12 在浏览器的 URL 通用凭据。环境配置、Worker 租约和真实设备支持继续沿用已有实现。客户正式报告和制品尚未提供，另无合法国产镜像、真实目标硬件与指定业务验收人员。[V2 任务书](../software-validate-platform_Codex改造任务书_v2.0.md)

## 逐页动作与状态

下表依据提交 `0bf5019` 的 Vue 模板、浏览器客户端、FastAPI 路由鉴权和旧版 Chrome 截图。接口路径省略 `/api/v1`，项目接口另省略 `/projects/{p}`。末列为当前程序可直接访问的工作台地址，除登录外统一加 `/projects/{p}`。项目读权限由成员关系决定，写操作等级以上述提交的服务端鉴权为准。

|页面|按钮与操作|旧版接口和最低权限|旧版状态与交互断点|当前深链接|
|---|---|---|---|---|
|登录与导航|登录、退出、切标签|匿名 POST `/auth/login`，认证后 GET `/me` 与 `/projects`|退出清浏览器会话，标签仅 App 内存。刷新无法定位业务详情| `/login`|
|总览|刷新|项目读 GET `/dashboard?project_id={p}`，节点 GET `/execution-nodes` 需管理员|指标与节点同屏，加载失败展示接口错误，未就绪资源无直接准备动作|`/dashboard`|
|客户环境|刷新、新建客户、选择文件、导入、打开档案、快照、原始 JSON、比对|项目读 GET `/customers`、`/environment-profiles[/{id}]`、`/environment-snapshots[/{id}[/raw]]` 和 POST `/environment-diffs`。delivery 可 POST `/customers`、`/environment-reports/import`|长表、上传字段与详情同页，重选快照靠本页状态，原始 JSON 占据纵向空间|`/environments`、`/environments/{snapshot}`|
|产品与制品|刷新、产品与版本选择、新建产品和版本、选择制品、上传、分析、下载及关闭详情|项目读 GET `/products[/{id}]`、`/artifacts`、`/artifacts/{id}/download`。engineer 可 POST 产品与版本、POST `/artifacts/{id}/analyze`，通过 POST 会话、PUT 分片与 POST 完成上传|表格和编辑串接，切版本重取结果，浏览器在上传前整文件哈希，进度恢复不足|`/products`、`/products/{product}`|
|产品契约与配方|添加、编辑、保存、取消、发布、切回版本查看配方|项目读 GET `/product-versions/{id}/contracts` 和 `/recipes` 子集合。engineer 可 POST 新契约、PUT `/contracts/{id}`、POST `/contracts/{id}/publish`|契约表单夹在版本详情内，配方仅能读到现有条目|`/products/{product}` 的版本资产|
|验证向导|刷新选择、查看快照、切产品/版本、步骤导航、预检、生成与确认计划、建 Guest、部署、重跑检查、记录验收、生成/打开报告|delivery 可 POST `/compatibility-runs`、`/reproduction-plans`、`/deployment-runs` 及其 `checks`、`acceptance`、`reports`。engineer 确认计划和创建沙箱。TCG 部署另需管理员|九步选择与结果竞争画面空间。计划、Guest、部署的旧引用可滞留，队列阶段依赖本页轮询，未完成任务没有稳定入口|`/wizard/{task}`、`/wizard/{task}/attempts/{attempt}`、`/jobs/{job}`|
|沙箱清单|刷新、选模板或计划、创建、删除、打开快速终端、发送命令、开预览|项目读 GET `/sandboxes`、`/sandbox-templates`、`/reproduction-plans`。engineer POST/DELETE 沙箱及 POST 终端。delivery POST 预览|运行与完成的状态挤在同一操作区。创建或删除的结果依赖任务轮询，清单跳转依赖当前页面|`/sandboxes`|
|沙箱详情|刷新、启动/停止、重置、快照、删除、文件路径、打开/保存、连接/关闭终端、快捷命令、创建/撤销预览|项目读 GET `/sandboxes/{id}`、文件列表/内容、`/preview-sessions`、`/resources`。delivery 可启动、停止、快照、创建/撤销预览。engineer 可重置、删除、PUT 文件与开关终端。终端另连 WS `/ws/terminal/{session}`|详情依赖应用内存标签，终端是命令文本操作区，限制文件大小，长状态与日志需要纵向滚动|`/sandboxes/{sandbox}`|
|部署与检查|刷新、选运行、重跑检查、填验收、生成报告|项目读 GET `/deployment-runs[/{id}]`。delivery POST 该运行的 `checks`、`acceptance`、`reports`|列表与详情争用画面，日志及终态随选中行，实时事件与恢复依赖本页|`/deployments/{run}?tab=checks`|
|报告与验收|刷新、查看、下载|项目读 GET `/reports[/{id}[/download]]`|列表和内嵌详情需要来回滚动，下载中断无本页恢复动作，签验范围未绑定固定清单|`/reports?report={report}`|
|兼容性矩阵|刷新、点单元格、开或关历史预检、确认计划|项目读 GET `/compatibility-matrix`、`/compatibility-runs[/{id}]`、`/reproduction-plans`。engineer POST 确认|多个阶段结论和计划塞在同页，开关历史依赖页面状态|`/compatibility`|
|常见问题|搜索、刷新、新建、确认删除|项目读 GET `/knowledge-notes`，engineer POST 及 DELETE 条目|编辑区和列表叠在一起，删除使用浏览器原生确认|`/knowledge`|
|系统管理|刷新、登记/核验镜像、创建/复制模板、同步/对账节点、清理、刷审计|管理员可访问页面与全局 `/execution-nodes`、`/users`、`/system/reap`。V1 项目接口中镜像和模板写入需 engineer，审计 GET `/audit-logs` 需 delivery|用户、节点、模板及日志竖向展开，镜像证明与资源执行缺真正任务入口|`/admin`|

基线截图使用本机样例项目 1，覆盖实际登录和十个入口。复现时使用公开校验的 Ubuntu 镜像、项目内采集器、`fixtures/smoke/app.py` 与现有可信离线 Docker 样例。在独立隔离栈新建临时项目，记录真实导入失败、模板准入、部署和报告状态。客户源文件、公司内部包和生产账号不用于该场景。[旧版 Chrome 结果](../../artifacts/v2/screenshots/before/workbench-result.json) · [真实资产准备](../../artifacts/v2/test-evidence/browser-initial-setup.json) · [隔离双节点](../../artifacts/v2/test-evidence/browser-reproduction-revision.json)

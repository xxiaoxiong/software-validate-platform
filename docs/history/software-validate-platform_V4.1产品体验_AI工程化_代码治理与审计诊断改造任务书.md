# Software Validate Platform V4.1：产品体验、AI 工程化、代码治理与全链路审计诊断改造任务书

> 交付对象：Codex / AI 编程代理及项目开发人员  
> 审查日期：2026-12-28（北京时间）；最新提交时间：2026-12-25 17:41，仓库 `xxiaoxiong/software-validate-platform`，提交 `a52c8e3c3567e57162e3ad19d47e7aa50b040d5b`（功能深度优化）  
> 状态：待实施。本文完整整合上一版 V4，保留原 A–C 任务与 D01–D27 验收，并新增 F 组代码治理与 G 组日志诊断；以前任务书与本文件冲突时，以本文件为准。所有改造及验收任务均未宣称已完成。  
> 目标：将具有真实运行能力的工程原型演进为工程师日常愿意使用、可反复信任的轻量化交付验证产品。

## 本轮总目标与验收矩阵

| 目标 | 对应组 | 交付 |
|---|---|---|
| 核心部署、访问、恢复及结论可靠 | A01–A12 | 状态契约、真实 KVM、故障注入、证据一致性 |
| 产品易用及前端整体高级感 | B01–B16 | 设计系统、新建验证、现代工作台、实际用户 |
| AI 原生工程化 | C01–C14 | AGENTS.md、规格/契约、质量门禁、可复现发布 |
| 代码与文件精简、长期可读 | CG01–CG12 | inventory、唯一实现、拆分、持续检测与安全删除 |
| 审计、时间线、诊断、日志导出 | G01–G22 | 可关联事件、统一诊断页、时间/任务导出、脱敏和保留 |
| 端到端真实验收 | D01–D45 | 旧 27 + 新 18 场景，按当前提交和真实证据判定 |

优先级：先记录基线并冻结日志/状态/权限契约、治理候选；可靠性 P0 与 UI 纵切片同步推进。在迁移新路径和实测后清理旧实现，诊断能力从首批 P0 事件开始接入，而不是所有功能完工后补日志；最后完成全链路导出、真实用户体验和企业验收。本轮共 76 项实施任务、45 个验收场景（尚未实施）。保留上一版任务编号便于追踪；代码/审计相关新任务是完整核心需求，不是可选附件。

## 0. 给 Codex 的执行指令

1. 先读取本文件、根 README、`docs/v3/PRODUCT_FLOW.md`、`docs/v3/SUPPORT_MATRIX.md`、`docs/v3/FINAL_DELIVERY.md` 和当前代码；记录实际 HEAD、运行平台、已有变更。不要覆盖用户工作，不以历史任务书的 PASS 代替本次测试。本文件的路径/行号来自审查基线，后续以代码实际位置为准。
2. 本轮不是推倒重写，也不是纯视觉换肤。保留现有 Vue/FastAPI/PostgreSQL/Go Agent/QEMU-KVM 架构及既有用户数据；围绕一条主流程重构，并修复确定性可靠性缺陷。任何破坏现有数据库、访问权限或部署方式的变更都需迁移与回滚方案。
3. P0 是本轮不可跳过的安全/正确性门禁；P1 是产品体验、代码治理、诊断功能与工程质量的核心改造；P2 属于有证据、有资源才做的增强。**首先并行建立新的视觉和交互设计骨架、测试基线、代码清理安全清单和审计事件契约，发布前必须关闭所有 P0，日常可用发布还需全部核心 P1。**
4. 维护根 `AGENTS.md` 与 `specs/features/V4/tasks.md`，逐任务记录 TODO / IN_PROGRESS / PASS / FAIL / BLOCKED。每次提交限定一个可审查的纵向切片，并记录相关任务编号、验收命令、日志和已知边界。不要用截图、伪造日志、Mock Guest 或人工修改状态表冒充真实 KVM/用户测试；无法测试明示 BLOCKED。
5. 实施至少经过：基线复核与候选清单 → UI 设计及状态/审计/权限契约 → P0 修复与日志关联 → UI 纵向重构/旧实现迁移 → 代码清理/AI 工程化/诊断中心与导出 → 真机/用户验收 → 发布评审。必要时小范围调整顺序，但不能删除验收项。
6. 严禁未经验证删除历史脚本、迁移、旧 URL、真实制品、日志或证据；禁止对真实部署数据库进行破坏性测试；诊断包默认脱敏，不主动发送外部 AI。
7. 不纳入当前范围：GPU/NPU 仿真、完整跨指令集硬件等价、K8s/SaaS 多租户化、分布式调度平台、自动推断所有部署命令、强行接入 LLM。只有明确需求和足够证据时扩展。内网、Windows 前端使用者、Linux 执行节点、离线交付、国产 Linux 是设计约束。

## 1. 现状诊断与证据分级

### 1.1 总体判断

主干框架、多文件交付包、自动/手动部署、后台自动编排、任务工作台、隔离应用访问、签验和报告已存在。核心价值不再缺功能，而缺“低操作成本 + 所见即所得的状态 + 可重复的真实验收”。工程化已有 CI、分层、迁移及版本文档，但缺当前提交与真实结果的绑定、统一产品规格、AI 编程约束、跨层契约与持续性浏览器测试。

| 维度 | 审查判断（100 分制，非实测概率） | 核心短板 |
|---|---:|---|
| 核心技术能力 | 78 | 目标环境等价与硬件边界、真实组合覆盖 |
| 主流程功能完整度 | 76 | 访问就绪、异常恢复与状态一致性 |
| 视觉设计 | 53 | 信息层级、组件统一、密集表单、完成态传达 |
| 交互体验 | 49 | 用户仍须理解内部领域模型、批量输入与出错回退 |
| AI 原生工程化 | 58 | 规格单一事实源、PR 门禁、持续浏览器/真环境测试 |
| 生产可靠性 | 58 | 重试幂等、状态聚合、证据代次、上传长事务、安全边界 |
| 企业场景验证成熟度 | 42 | 真实公司制品、实际客户镜像及国产物理节点未充分验证 |

证据等级：A=当前提交源码明确存在；B=当前提交 CI 或实际工具输出；C=仓库历史验收报告声明，未独立复跑；D=设计风险或待验证假设。禁止把 C/D 当 A/B。

### 1.2 核验结果

- 当前提交 [Source checks #10](https://github.com/xxiaoxiong/software-validate-platform/actions/runs/51764787887) completed / success。其 Linux job 的 Test and build 已通过；实际脚本包含 Python 测试、Go vet/test、前端 typecheck/build 等；不等价于浏览器真实部署通过。
- V3 的 [最终交付](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/docs/v3/FINAL_DELIVERY.md)（历史结果）自报：E01–E30 共 26 PASS、4 BLOCKED，G1 PASS、G2 IN_PROGRESS、G3 BLOCKED；历史记录 124 pytest 通过。历史 5GiB 级 Docker 包 16 文件约 5.569 GiB、原生包约 5 GiB 10 文件，曾完成部署；Docker 场景有版本差异而得 CONDITIONAL，真实应用登录、写数据、刷新、注销曾有记录。历史 4 Guest 并存、串行 Worker，不是四路并行安装；WSL 同一主机不代表异构物理节点。历史证据未在本次独立复跑。
- G2 未完成用户实操及多尺寸/125% 场景；G3 未完成真实企业交付包、原生包、客户镜像/国产 OS/物理 ARM 的完整验收。合成大数据样本不等价于真实离线 Docker 多层镜像或复杂原生部署包。
- 真实 AI 应用相关的操作手册是拟执行/期望结果说明，不能当作真实模型服务已验证。若手册含内网绝对路径、默认/测试凭据，应以占位符或环境变量替换；若曾作为实际凭据使用则轮换。不要在日志和报告中转录。
- 本轮未启动用户实际 Windows/WSL/KVM 实例，也未在浏览器中查看其运行界面，视觉判断来自 Vue 页面、CSS、组件和路由代码；须由 Codex 启动真页面截屏验收并邀请实际工程师试用。

### 1.3 定位清单（先复核，不以修复建议代替测试）

统一源码根：[审查基线](https://github.com/xxiaoxiong/software-validate-platform/tree/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b)。

| ID / 优先级 | 证据位置 | 结论或风险 | 关闭条件 |
|---|---|---|---|
| F01 P0 | `deploy/start.ps1:445–468` | dist 已存在时默认跳过前端构建；node_modules 存在时可能跳过依赖更新。源码更新不一定对应当前页面。A | 启动验证构建指纹，不允许静默运行旧前端 |
| F02 P0 | `backend/app/workbench/orchestrator.py:430–451` | resume 条件同时要求存在 RUNNING/PENDING 与所有行属于 SUCCEEDED/SKIPPED/WAITING_MANUAL，逻辑互斥；前置读取与判重未见任务/attempt 行锁，独立请求键竞态待复现。A/D | 结束拒绝恢复，双击/并发请求仅一个活动执行；不产生重复副作用 |
| F03 P0 | `orchestrator.py:903–930`；`frontend/src/views/TaskWorkspace.vue:63–67,140–176` | 未探测到入口、入口失败或访问签发失败时 endpoints 仍记 SUCCEEDED；无入口时 UI 也可提示“应用已就绪，可直接访问”。A | 入口分层真实聚合，无 URL/不可达不展示“可以访问”，支持无 Web 类型 |
| F04 P0 | `backend/app/workbench/endpoints.py:381–417`；`docker/nginx/workbench.conf:74–75,133–144` | Guest HTTP 任意非 000 状态被当响应成功；500/404 只说明有响应，不说明健康；网关标为 SKIP，且代理代码固定 http upstream，HTTPS 后端需明确支持或禁止。A | 区分响应、健康、网关、浏览器；HTTP/HTTPS 明确矩阵和实测 |
| F05 P0 | `endpoints.py:125–193,230–301`；`backend/app/api/workbench.py`；`docs/v3/PRODUCT_FLOW.md` | 新版将有效令牌解密拼入长期固定 URL，重复签发复用并更新 created_by；旧规则及测试期待轮换。URL 本身具备 bearer 性质，跨用户共享/撤销语义待明确。A/D | 稳定 origin 与授权分离；最小权限、明确分享、撤销有效，安全日志脱敏 |
| F06 P0 | `backend/app/api/deployment.py:467–555`；`backend/app/execution/runner.py`；`backend/app/reports/render.py:227–262` | 重跑检查允许已签验 run；旧签验不允许覆盖，但新检查与旧签验代次需绑定；工作台优先读取旧失败阶段，复检后的同步需验证。报告有 INCOMPLETE/FAILED/CONDITIONAL 等后端防线，不能误说报告已证实误判。A/D | 运行/阶段/报告同代次，重检查使当前签验待复核或创建新验收代次；历史报告不可修改 |
| F07 P0 | `backend/app/api/products.py:372–434` | 上传 complete 请求同步计算文件 Hash 与 analyze，长任务占据事务和请求；5–20 GiB 大文件需异步最终化。A | 断线/重启后可查询恢复，HTTP 请求迅速返回，不丢数据或重算所有分片 |
| F08 P0 | `backend/app/workbench/planning.py:1192–1207` | 磁盘容量主要用固定倍率+固定余量，不能覆盖实际 Docker 解包、分区/Overlay、暂存/快照/并发峰值。A | 分项依据、未知保守标识、实时 Host/Guest 水位与预留、ENOSPC 可恢复 |
| F09 P1 | `frontend/src/views/NewValidation.vue:528–587,755+` | 多文件顺序上传、逐行设置角色/路径、产品/版本输入、预检和高级项过多；100+ 文件操作成本高。A | 批量目录/归档、自动识别、聚合异常、一轮确认、离开可续 |
| F10 P1 | `TaskWorkspace.vue:215–242` | silent poll 异常不提示，依赖本地 shouldPoll；联网中断可能让用户看到过期状态。A | 状态新鲜度、断线重连、响应排序、后台恢复 |
| F11 P1 | `TaskWorkspace.vue`、`SandboxDetail.vue` | 新工作台部分文件操作简化；多文件上传/覆盖/进度等能力需做完整回归。A/D | 工作台所有正式操作不必跳旧详情；保留原有功能 |
| F12 P1 | `frontend/src/views/NewValidation.vue`（1304 行）；`TaskWorkspace.vue`（952 行）；`frontend/package.json` | 页面职责过度集中，测试/视觉能力不足；一次样式改造可能影响主流程。A | 领域组件与组合函数拆分，TS 类型契约与测试 |
| F13 P1 | `.github/workflows/check.yml`；`scripts/ci/check.sh`；`scripts/v3/acceptance_index.py` | CI 覆盖基础检查；历史验收 index 只读取静态 JSON，不核对真实日志/提交 SHA；旧 E2E 对页面文案及访问策略有耦合。A | 同一 commit 自动生成动态证据，源代码绿灯不替代真环境 |
| F14 P0 | `backend/app/workbench/planning.py:315–362` 及候选契约生成/冻结 | 目标客户事实与软件最低需求是不同概念；自动候选规则及主制品预检需避免把客户事实冒充真实软件依赖，检查全部必要制品。A/D | 每项来源/置信度/规则适用范围可追溯，未知不伪装通过 |


### 1.4 本轮新增审查：代码资产与可维护性（2026-12-28）

重新核对 GitHub 默认分支 main、完整递归树（未截断），HEAD 仍为 a52c8e3；不是假定用户已经执行 V4。本次检查了全部非空前端 src 与后端 app 的相关源码文件（含扫描引用），以及脚本/文档清单；未独立运行死代码检测工具或用户实际环境。下表是静态审查结果，不宣称检测到多少可直接删除的代码。

- Git HEAD 有 486 个文件、72 个目录节点（不含 Git 历史），scripts 181 个文件（v2 97、v3 10、p0–p8 等早期阶段合计 68，ci 6）、docs 35 个文件。
- 前端 src 的 64 个 Vue/JS/TS/CSS 文件约 15,494 物理行；后端 app 的 76 个 Python 文件约 21,368 物理行（按源码字符串分行，含空行、注释、末尾分隔行）。行数用于复杂度摸底，不是生产代码净 LOC 或删除指标。
- Git blob SHA 完全相同的 86,170 字节文档有两份：docs/software-validate-platform_Codex第三轮_真实交付闭环与用户体验重构任务书_v3.0.md 与 docs/v3/TASKBOOK.md。可合并为单一历史原文及索引（先修链接）。不同版本文档、测试证据并非重复副本，须保留历史意义。
- 当前主路径已由 NewValidation.vue / TaskWorkspace.vue 承接；旧 Wizard.vue 仍注册路由（router.js:34–45），源码未找到其他直接以 validation-task 路由名跳转的前端调用，但直接 URL、历史书签、旧脚本/API 客户端可能还使用；不能未经迁移即删除。ValidationAttemptDetail.vue 在 ProductValidationHistory、TaskWorkspace、Wizard 中有实际连接；ValidationTasks.vue 是 Workbench 导入的列表视图，绝非死代码。SandboxDetail/Deployments 是高级工具，部分能力尚未完全迁移。
- 代码规模集中：sandbox/service.py 1934、api/sandbox.py 1277、workbench/planning.py 1217、orchestrator.py 931、models.py 887 行；NewValidation.vue 1304、Wizard.vue 1213、SandboxDetail.vue 1006、TaskWorkspace.vue 952、Admin.vue 911、api.js 603 行。建议优先拆高耦合业务边界和重复行为，不做纯机械拆文件。
- scripts/p0–p8、v2、v3 同时存在，当前 README 离线包命令仍调用 scripts/p8/package_offline.py，CI/安装/迁移脚本必须保留或迁移后更新入口。依据文件运行入口、历史证据、使用范围及测试职责分类；不能将整轮目录直接删除。
- 现有 Ruff E/F/W、pytest、Go vet/test、Vue typecheck/build 已纳入 CI（scripts/ci/check.sh）；尚无仓库级持续死代码候选扫描、依赖可达性、导入边界规则、重叠实现审查及例外到期机制。动态路由、装饰器、SQLAlchemy 模型、Alembic、Go build tags/汇编、SSE、CLI、测试/打包脚本都需要保护。 
- 现有 .gitignore 已忽略 artifacts、var、log 运行产物、dist、node_modules、私钥等。不要把运行数据、证据原件、依赖或历史 Git 记录清理误认为源码治理，也不要未经用户确认删除实际客户制品、报告、数据库或日志。

| 新增定位 | 源码/文件位置 | 风险/判断 |
|---|---|---|
| F15 P1 | frontend/src/app/router.js:23–56；frontend/src/views/Wizard.vue；frontend/src/app/task-routes.js:5–7 | 旧向导与新工作区并存，有收敛机会；先迁移并验证所有入口，保留重定向 |
| F16 P1 | docs/v3/TASKBOOK.md 与 docs 根目录旧 V3 任务书；scripts/p0–p8、v2、v3 | 确定一处完全相同文档；大量历史脚本需分类，不可批量判死 |
| F17 P1 | 上述巨型 Vue/Python 文件；scripts/ci/check.sh:12–25；backend/pyproject.toml | 复杂职责、回归风险及长期可读性；静态工具不足以确认全局未使用入口 |

### 1.5 本轮新增审查：审计、运行日志与证据的当前基线

**已有基础不应推倒重做。** 平台已包含 AuditLog（操作审计）、JobEvent（任务过程）、LogFile/DeploymentStep（归档）、结构化 JSON 日志、Host Agent 请求日志及 Prometheus 指标。这些模块目前各自服务不同功能，缺少统一的关联上下文、过滤和一键诊断导出。

| 新增定位 | 当前源码证据（a52c8e3） | 具体判断与影响 |
|---|---|---|
| F18 P0 | backend/app/audit.py:10–34；models.py:846–860 | 审计字段有项目、用户、动作、对象、detail、IP、request_id、时间，但无任务/尝试/阶段/结果/严重级别等显式字段；record_audit 不自动注入上下文、不统一脱敏；遍历 app Python 文本有 92 处 record_audit 调用表达式（另 1 处定义），未发现调用传 request_id 或 ip。不是没有记录，而是难以关联 |
| F19 P0 | backend/app/api/auth.py:61–74,82–92 | 成功登录及改密记录 audit；失败登录/禁用账号分支在写审计前抛错，未见对应业务审计事件；普通 HTTP 401/403 状态日志不能等同安全审计 |
| F20 P1 | backend/app/api/admin.py:347–385；frontend/src/api.js:226；frontend/src/views/Admin.vue:215–234,795–828 | 已有分页及后端 action 精确筛选，但 UI 仅分页、详情 JSON 截断 200 字符，无时间/任务/用户/结果过滤、详情钻取、聚合、导出；admin 查询把 project_id=NULL 全局记录混入项目列表，需区分项目/系统作用域而非宣称已越权 |
| F21 P0 | backend/app/main.py:63–80；observability.py:20–37,73–107；worker.py:75–84,128–177 | HTTP request_id 直接接收头或生成，日志 trace_id 与 job/sandbox ContextVar 分离；无可见的请求→enqueue→Worker durable trace 持久传递；日志白名单不含 error_code（worker 仍传该 extra），结构化日志可能丢失重要错误码；缺少串接任务与 attempt、节点、run 的统一 schema |
| F22 P0 | backend/app/jobs/queue.py:38–83,215–217,249–251；api/jobs.py:93–124,147–192 | JobEvent 有 job 内序号和 SSE/重连基础；缺少跨 job/attempt 的因果序列与字段级安全 payload；当前任务详情可查询原 error/result，需要测试脱敏和权限 |
| F23 P0 | backend/app/execution/runner.py:527–548,605–620；models.py:501–512；api/deployment.py:443–463 | 步骤日志现有 redaction、sha 和最近 64 KiB 尾部读取；LogFile 模型有 job/sandbox 字段，当前 _record_logs 写入时未填，且 app 内未见通用读取该索引的消费路径；不能一次取得所有任务证据 |
| F24 P0 | backend/app/execution/live_output.py:6–20,23–72；worker.py:134–152；observability.py:73–92 | 部署输出已有正则与多行预览防泄漏机制，应复用增强；worker 保存异常/trace，JsonFormatter 直接输出 message/exception，audit.detail 原样入库，其他路径未见统一红线。属于可验证的风险，不代表已经发生泄漏 |
| F25 P1 | agents/host-agent/main.go:199–219；sandbox/agent_client.py:61–92；nginx/workbench.conf:13,42,108；docker/docker-compose.yml:101–105,144–171 | Agent 有 JSON 请求摘要/可选 operation_id；Nginx 主动关闭访问日志避免凭据；容器 stdout 轮转 50MiB×5，应用可选 32MiB×5 文件日志；需安全地提供统一、持久、按任务可查的最小事件，不应粗暴开启带 token 的访问日志或挂载 Docker socket |
| F26 P0 | backend/app/api/sandbox.py:960–1012,1061–1070,1077–1130 | 已审计终端打开/显式关闭，WebSocket 自然结束分支只更新状态；默认并无全量终端输入输出审计，是合理的隐私边界。补连接/退出/取消/断开元数据，不默认抓取 PTY 密码和键盘输入 |
| F27 P0 | backend/app/models.py:846–860,501–512,489–498；backend/app/deps.py:14–24,80–113 | audit_logs 项目外键 SET NULL、JobEvent/LogFile 有 CASCADE；日志归档、项目清理、审计保留及全局/删除项目区分要制定策略；需细粒度日志查看/导出权限及保留策略，不以一个 role 判断所有内容 |

审查结论：新增模块不是另建一套“后台日志表”，而是建设**面向任务的诊断证据系统**，在保证审计事实可靠的同时，让工程师能用时间段、任务、尝试、错误代码等维度一次找到问题。代码中未发现统一的任务级/指定时间范围诊断包导出入口；现有报告下载不等同日志导出。


## 2. 产品重构：以一次验证任务为中心

### 2.1 理想用户旅程

```mermaid
flowchart TD
  A[工作台：新建验证] --> B[1. 选择/导入客户环境]
  B --> C[2. 上传或复用软件交付包]
  C --> D[3. 识别部署方式、设置入口与验证项]
  D --> E{自动预检}
  E -->|关键项需修复| D
  E -->|准备就绪/确认风险| F[一次确认，后台运行]
  F --> G[复现环境 / 传输文件 / 部署]
  G -->|手工模式| H[内置终端与文件，完成安装后复检]
  G -->|失败| I[定位层级 / 恢复 / 新尝试]
  G -->|自动安装成功| J[自动检查、应用访问]
  H --> J
  I --> G
  J --> K[真实业务验收]
  K --> L[签验、下载报告、归档或复用]
```

用户不是创建 N 个数据库对象，而是完成一个目标：“这个软件能否在这个客户环境里安装、跑通并验证？”首次访问默认展示开始按钮、最近任务和阻塞项；技术对象由后台创建/关联。专业选项随需要展开，而不是删除。复用成功任务时，只需变更目标环境/交付版本并复核差异；不是再次填全表。

### 2.2 新 UI 信息架构和视觉方案

| 一级入口 | 默认页面内容 | 不再重复展示 |
|---|---|---|
| 验证工作台（默认） | 新建验证、进行中、需处理、最近结果、任务检索 | 另一套同义任务列表 |
| 环境资产 | 客户画像、匹配的模板/镜像、节点状态，环境差异 | 主流程中不强制先跳此处 |
| 软件交付 | 产品/版本/交付集合/文件、部署方案库 | 主流程不强制逐个建产品 |
| 报告 | 一次尝试的结论、证据、差异、版本、导出 | 不同入口生成同一份报告 |
| 日志与诊断 | 多维筛选、任务时间线、错误分析、诊断包导出（按权限） | 替代 admin 内狭窄审计表和散落日志入口，不取消原始授权证据 |
| 设置 | 节点、存储、网络、用户权限、诊断、版本 | 常用主流程不见后台管理参数 |

工作台、任务列表以一个路由/同一查询数据源为准，可保留兼容重定向。详情区域根据状态给出唯一主 CTA：上传/补齐信息/确认/查看部署/处理失败/打开应用/进行验收/下载报告。终端、文件、日志为内嵌子标签；任务诊断标签默认绑定 task/attempt，并导向统一日志中心的同一查询服务；管理员配置放设置。

视觉方向：专业、克制的工业软件工作台，而不是营销型大屏。白与浅冷灰底、深石墨文字、统一主色（建议蓝色 #2563EB 或一套经对比度验证的蓝色）、绿色仅用于通过、琥珀为风险、红为失败；图标使用现有 lucide 风格；少量层级阴影、避免无意义渐变和过量圆角；不设无业务意义 KPI 或装饰性编号。采用 4/8 的间距尺度、14–16px 常规正文、20–28px 页面标题、等宽字体日志、高密度但可读表格。通过 tokens / 基础组件统一页头、按钮、输入、弹窗、状态、Toast、EmptyState、Skeleton、错误信息、危险操作。适配 1440×900 基准、1920×1080、1280×800 和 125% 缩放；窄屏保持可读，不要求手机运行终端。

新建页参考布局（实际使用运行界面验证，不是最终视觉稿）：

```text
┌─ 全局导航 ──┬─ 新建验证                         [保存草稿] ────────┐
│ 验证工作台   │  目标环境 ───── 软件交付 ───── 部署与验证           │
│ 环境资产     ├────────────────────────────────┬────────────────────┤
│ 软件交付     │ 当前步骤：软件交付             │ 验证摘要           │
│ 报告中心     │ [拖入文件夹/文件/压缩包] [复用]│ 目标：客户 A       │
│ 设置         │ 已识别 Compose / 3 个镜像 /…  │ 包：5.6 GiB        │
│              │ 总进度 · 12/16 · 暂停/重试     │ 空间：检查中       │
│              │ [按角色分组] [仅看待处理]      │ 需要补充：1 项     │
│              │ 不要求用户逐行编辑百个文件     │ 说明与高级项折叠   │
│              ├────────────────────────────────┴────────────────────┤
│              │ [上一步]              自动保存成功  [下一步]      │
└──────────────┴─────────────────────────────────────────────────────┘
```

任务详情参考布局：

```text
项目 / 验证 / 某软件 v2.1                 [状态更新时间] [更多]
客户 A · Ubuntu 22.04 · Docker · 任务/尝试 ID
环境 → 传输 → 安装 → 检查 → 访问 → 业务验收
┌───────────────────────────────────────────────────────────────┐
│ 部署完成，Web 入口尚未验证     [探测访问]  [打开终端]          │
│ 状态说明 + 下一步（无入口不得声称可访问）                      │
└───────────────────────────────────────────────────────────────┘
概览 | 安装日志 | 终端 | 文件 | 应用访问 | 验收 | 诊断 | 证据与报告
左：当前活动内容（日志流/端口/验收）；右：环境、容量、风险、操作
任务失败时提供 [查看诊断] [导出当前尝试诊断包]，不暴露无关项目日志。
```

## 3. 改造任务（含逐项可检查验收）

### A. 基线、P0 与语义冻结

- [ ] A01 P0：记录 HEAD、git status、构建/部署版本、依赖锁、数据库迁移版本。复跑现有源码检查、现有浏览器脚本与可用 KVM fixture。生成 `artifacts/v4/baseline/manifest.json`，区分 STALE / PASS / FAIL / BLOCKED / NOT_RUN；禁止覆盖 V3 历史。
- [ ] A02 P0：修复启动脚本静默运行旧 dist，build stamp 包含 commit、前端源和 lock 文件 hash，后端 /version 与前端版本可见；依赖变更自动 npm ci（离线使用锁定缓存或可解释阻断）。测试 pull 新版、旧 dist、lock 变更、离线启动和失败回滚。临时验证可用 `start.bat -RebuildFrontend`（在有 npm 的环境）；不把强制清空所有缓存当正常用户流程。
- [ ] A03 P0：定义 VerificationTask / Attempt / Stage / Job / Sandbox / Run / Endpoint / Acceptance / Report 的状态契约、合法迁移、失败分类、用户可操作状态；新增 API 聚合状态/allowed_actions，不再由前端二次拼装事实。保存状态变更事件与 revision，重跑检查、重探端口、环境停止、已签验、无 Web 应用均有独立测试。
- [ ] A04 P0：修复 resume 互斥逻辑；用事务行锁/唯一约束和 attempt+action+generation 幂等键，精确区分 resume / retry-check / retry-endpoint / rerun-install / new-attempt。两个并发独立 key 只允许一个操作；重复提交返回现有 job；终态 resume 被拒；命令非幂等且执行结果不确定时要求人工复核。
- [ ] A05 P0：持久化运行阶段状态与 job lease/heartbeat、超时、取消、重启后的 reconcile。注入 worker kill、agent timeout、DB 重启、Guest 失联、重启后重复消息；检查不重复创建 Guest 或执行不可重复安装步骤；失败任务明确剩余资源/清理按钮。
- [ ] A06 P0：分离监听/HTTP 响应/健康/relay/gateway/浏览器/业务验收；HTTP 500/404 不会标为健康，登录页 401/302 可作为明确声明的正常入口协议但不替代健康和业务。按必选/可选/无 Web 入口策略聚合。访问签发失败、DNS/路由失败、空入口和过期链接均有正确状态。
- [ ] A07 P0：明确 HTTPS upstream。支持时使用正确协议、证书/信任链/SNI/Host/转发头，禁止默认静默信任无效证书；不支持时前后端一致阻断，说明可替代配置。测试 HTTP/HTTPS、301/302、外部认证跳转、绝对路径、静态资源、长连接、WS/SSE；若尚不支持某能力必须明确矩阵。
- [ ] A08 P0：制定稳定应用 URL 的 ADR（建议稳定随机 origin ID+独立短期授权会话，非长期 URL bearer）。访问授权、用户/项目/role、显式分享期限、撤销语义与平台登出清晰；列表不暴露可直接转用的长期秘密。隔离不同注册域或严格 host-only cookie；代理不得转发控制面凭据。验证跨用户角色、URL 泄露、过期、撤销、沙箱停止后访问，已建立 WS/SSE 的撤销行为须实测；仅有握手鉴权不足以宣称立即断流。
- [ ] A09 P0：签验绑定环境/交付集合/契约/安装脚本及检查证据代次；重跑检查和改变入口配置使当前结果需复核或创建新验收代次；保留不可改写的已签历史报告。报告自动检查、人工验收、风险、未验证项一致；报告失败/条件通过/不完整不得转为无条件通过。
- [ ] A10 P0：客户环境画像、软件声明依赖、实际探测事实分开建模。规则带 source、scope、required、confidence、采集时间；全交付集合必要制品参与兼容判断。CPU flag 与实际指令执行不同；容器用宿主内核，跨架构/TCG 只能诊断（保留现有边界）。未知关键事实一律 UNKNOWN/BLOCKED 或明确人工风险确认，不能从客户值反推软件要求。
- [ ] A11 P0：上传异步 finalize/sha256/安全分析 Job，短事务并可查；去重、临时文件、已提交 artifact 的原子性/清理策略，确保进程崩溃可恢复。分片进度、哈希、验证、分析分状态；大型归档扫描限定资源，拒绝路径逃逸、恶意符号链接、解压炸弹等。
- [ ] A12 P0：以实际空间为准估算 Host 暂存/CAS/Guest 文件系统/Docker data-root/镜像展开/快照/日志/并发预留，未知标上下界；容量额度和水位；启动前及关键阶段重检查。模拟不足空间、上传中断、数据变化、重复文件；不得将粗倍率当精确承诺。

### B. 视觉设计与交互重构（P1 主目标）

- [ ] B01：建立设计系统 tokens 与组件契约。默认浅色工业风；统一文本/按钮/表格/表单/状态 badge/间距/边框/图标/焦点。用真实样本制作基准截图，而非只有设计图；WCAG AA 对比度作为目标，键盘可达，错误不能只靠颜色。
- [ ] B02：精简导航和页面 IA，合并重复工作台与列表语义，角色型导航、面包屑、搜索/过滤/最近任务、清晰空态。旧链接兼容重定向，深链接可刷新且保留筛选。
- [ ] B03：新建验证只暴露 3 个步骤；每步说明用户目标、最少必填和下一步；右侧固定摘要或可折叠。环境、制品、安装方式及高级约束渐进披露，表单标签用工程用户能懂的词。内部编号/对象管理不作为新手必填。
- [ ] B04：环境导入采用“导入采集文件/从库选择”；导入后显示硬件/OS/库/网络重要事实、缺失字段、推荐模板与关键差异，允许查看原始画像。采集命令复制、离线导出/导入、首台执行节点配置有一步引导。
- [ ] B05：交付包采用目录/批量文件/归档拖拽，保留相对路径；识别 compose、离线镜像、安装脚本、配置、数据、依赖包、文档；显示置信度、冲突/缺失引用，密码与密钥配置另行选择。100+ 文件默认按角色分组，支持搜索、仅待处理、批量编辑、虚拟/分页列表。
- [ ] B06：产品名称/版本从包名与 manifest 建议填写，可修改；复用已有交付集合/版本。避免创建同名重复对象，并保证冻结后不可静默修改。提交前可预览树、角色、总大小、镜像架构与校验和。
- [ ] B07：持久化服务器端上传会话与前端 draft revision，用有限并行而非无限并发（例如默认 2–4，实测调优）；总进度、每文件进度、速率/估计剩余时间、失败清单、暂停/重试/取消。浏览器刷新/崩溃时本地文件权限可能需重选，明确提示并根据哈希续传，不能承诺浏览器关闭后还可读取文件；服务器已接收数据继续 finalize。
- [ ] B08：安装方式统一选择：导入 Compose/镜像（自动）/上传脚本（自动）/粘贴命令（自动）/手工终端（诊断）。自动识别建议，不自动执行未知脚本；统一变量、工作目录、默认超时、命令预览、脱敏和网络权限。支持安装前缺失依赖提示、多个服务、非 Web 任务、启动检查。
- [ ] B09：预检自动触发、变更后结果失效，提交前后端重新校验；按阻断/风险/建议三个分组，只要求处理必要项。一次确认即可后台执行，不再跳转创建契约、配方、验收清单等内部对象。
- [ ] B10：重做任务详情的视觉层级（任务身份→当前状态+唯一主操作→阶段进度→详情标签）。进度区分可测百分比与未知时间，不虚构 ETA。提供所有阶段开始/结束/耗时、可关闭页面后的恢复方式及错误层级。
- [ ] B11：工作台日志、终端、文件管理完整集成。日志按阶段查看、搜索/复制/下载、增量追踪；终端可重连，命令审计与敏感脱敏；文件多选上传/下载、目标路径、冲突策略、进度、取消和失败重试；禁止默认覆盖用户未同意的文件。原 SandboxDetail 能力回归并可深链。
- [ ] B12：应用访问页以可验证的 endpoint 卡片展示名字、协议、端口、路径、最后探测、授权态和可访问时间；主要入口单击打开独立标签页，复制链接明确是否授权分享、期限及撤销。支持添加/修改入口、实时复探、网关诊断；无 Web 类型显示命令/检查结果。
- [ ] B13：手工模式体验：文件就绪直接打开终端，显示 Guest 路径、安装指导和完成/复检按钮；记录用户输入过程并允许审阅后保存为可复现脚本/命令配方；不得把探索成功直接认作正式可复现部署，转正式尝试要在干净环境重新执行。
- [ ] B14：自动/人工验收分离；检查清单可按通过、失败、待测筛选，提供证据、附件、说明和验收规则。支持失败后复检，明确签验不可覆盖及新代次；报告一键下载 HTML/当前支持格式，证据可追溯。
- [ ] B15：统一请求层与前端状态缓存、取消旧请求、错误重试、乐观更新回滚/版本冲突、刷新后恢复和可见状态新鲜度。不同任务切换不串状态。服务器断开时显示“状态已过期/正在重连”，而不是静默假进度。
- [ ] B16：真浏览器截图与用户实操。建立至少 12 组截图（金标：工作台、空态、三步、上传、运行、失败、终端、入口、报告、权限），涵盖 1920/1440/1280 和 125%；不允许关键按钮不可达、横向页面溢出、遮挡、弹窗截断。用 3 位非开发本项目的部署工程师/用户完成 D1–D3；观察实际操作、错误与求助次数；不得仅由 AI 主观评分。

### C. 按标准 AI 原生软件项目升级工程化

此处按“AI 辅助开发/规格驱动工程”解释，不把确定性部署验证交给模型拍板。推荐参考 AGENTS.md、规格驱动开发（如 GitHub Spec Kit 的理念）、ADR、持续测试、SBOM 和可复现发布等实践；不强制引入新框架/商业工具。

- [ ] C01：根 `AGENTS.md` 成为 AI 代理进入仓库的第一入口：项目目的、模块边界、运行命令、测试命令、禁止真实宿主执行用户脚本、权限安全、数据迁移、变更约束、验收证据及完成定义。必要目录增加局部指令，避免重复规则。
- [ ] C02：`specs/product.md`（用户目标/边界）、`specs/architecture.md`（模块拓扑和信任边界）、`specs/contracts/`（状态/API/证据/事件）、`specs/adr/`、`specs/features/V4/{spec,plan,tasks,acceptance}.md`。README 只作入口；历史 V1–V3 归档，不删除审计历史。每条需求→任务→代码→测试→证据可追溯。
- [ ] C03：统一 Dev/Test/Release 命令，保留 Windows start.bat，增加 Linux/PowerShell 对等 wrappers；支持 clean checkout 一键自检、固定 Python/Go/Node/容器基线、配置样例、离线依赖准备、执行节点自检；命令失败要准确退出。
- [ ] C04：建立模块边界：前端按 domain feature 拆分 NewValidation/TaskWorkspace，抽取 typed client、composable、状态展示组件；后端按 orchestrator、storage、endpoint、policy、evidence 等职责拆分大模块。保留模块化单体，不为了减行数制造无意义包装或微服务。原行为先写回归再重构。
- [ ] C05：FastAPI OpenAPI 生成 TypeScript client/types 核心契约；接口错误码、状态机版本、时间、分页与幂等明确；前端关键流程 strict TS，不用 any 规避。逐步迁移 JS 并监控剩余；schema 改变检查不一致，API 兼容和迁移测试。
- [ ] C06：前端增加 eslint（或同等稳定工具）、格式检查、Vitest/组件测试、Playwright 稳定角色/testid、可访问性与截图回归；测试覆盖新建、上传、轮询、失败、签验等核心状态；不依赖单一中文文案或 CSS class 匹配。
- [ ] C07：多层 CI：L0 源码/类型/lint/单测/构建；L1 真实 PostgreSQL API、迁移前后、并发、授权、错误和数据回滚；L2 浏览器完整工作流（可用受控 Fake Guest，但显式 SIMULATED）；L3 独立受控 KVM + 真实 Guest 日常/夜间/手动授权测试；L4 发版前真实大包、公司制品与国产节点验收。禁止在不可信 PR 直接运行有特权的自托管 Runner。
- [ ] C08：测试覆盖率报告设基线并避免退化；P0 状态迁移/权限/幂等/数据一致性每一关键分支都有断言。不要以全局覆盖百分比替代关键路径；PR 模板必须填规格、风险、测试证据和回滚。建议仓库所有者配置 required checks/分支保护，未经授权不改远端设置。
- [ ] C09：动态验收 manifest 从每次测试实际输出生成，不从手填写 PASS 表倒推。包含 git SHA、脏树标记、前后端/agent/Guest/镜像版本、fixture SHA、运行者类型/权限、测试环境模式、日志及截图 hash、开始/结束、失败/阻断原因和清理结果。任一相关代码/配置变化标 STALE，流水线只对本次 commit 判定。
- [ ] C10：发布产物生成 commit/build id、依赖锁、校验和、SBOM（CycloneDX/SPDX 任一可验证格式）、漏洞/Secret 检测、软件来源（provenance）、离线包清单；固定基础镜像摘要，合理处理更新。部署脚本升级前备份数据库/配置，迁移回滚演练，不允许仅自动删除数据作为升级恢复。
- [ ] C11：运行可观测：结构日志 trace/task/attempt/job/sandbox/run ID，上传吞吐/耗时、队列/租约、Guest 启动、安装、端口探测和网关失败、空间/清理；健康探针区分 liveness 与 readiness。默认轻量自检页，可选现有 Prometheus，日志和附件脱敏及保留策略。
- [ ] C12：威胁建模与权限回归：用户制品/脚本在隔离 Guest 执行、网络默认内网/明确 allowlist、路径穿越与归档攻击、下载跨项目、端口暴露、秘密/日志、SSH/agent 身份、应用 origin 隔离。验证不能越界访问控制面/宿主；检查代码依赖、示例文档、镜像和发布包，不提交真实凭据。
- [ ] C13：AI 开发自检规则：代理必须先读 spec 后改，按红测→实现→绿测（可行时），不能通过降低断言、跳过 E2E、扩大权限、直接改数据库状态取得通过；失败任务应列复现方法并保留证据。交付 PR/报告只陈述实测范围。
- [ ] C14 P2：评估真正需要 AI 的辅助功能（如基于交付 manifest 推荐安装方式、解释失败日志、生成候选配方）。仅作为建议与可审查补丁，用户确认后执行，日志来源可定位，不将 LLM 输出当兼容结论；内网模型 API 可选，不影响核心确定性流程。


### F. 代码资产治理、持续清理与高度可读性（本轮新增）

目标不是降低行数本身，而是让新开发者和 AI 代理能够快速定位“入口在哪里、领域规则在哪里、数据从哪里来、哪些测试能证明正确”，降低新增需求产生二套逻辑的概率。

#### F.1 分类治理和删除规则

每个候选对象先生成治理清单（建议 `specs/governance/code-inventory.csv` 与人类可读摘要）：

| 分类 | 证据要求 | 处理原则 |
|---|---|---|
| LIVE | 运行入口、直接/间接引用、测试或部署依赖 | 保留；必要时模块化 |
| DUPLICATE | 重复文件 SHA 或相同职责/规则，比较各实现边界 | 选唯一权威实现，调用方迁移、回归后删副本 |
| LEGACY_ACTIVE | 旧 URL、API、脚本或外部调用仍使用 | 先制定兼容适配/迁移、明确退役条件 |
| DEAD_CONFIRMED | 无可达入口、动态引用/运行依赖复核、移除后充分测试 | 小批次安全删除 |
| ARCHIVE | 历史验收、实验、决策、旧版本文档 | 保留历史、一份权威原文及索引；不进运行包 |
| GENERATED/RUNTIME | 构建输出、日志、DB、证据、镜像、上传制品 | Git 忽略；数据保留/清理由专门策略管理 |
| UNKNOWN | 静态工具误报、稀有功能、外部用户依赖不明 | 保留并登记责任人/复核日期，不可盲删 |

证据字段：path/symbol、category、模块 owner、entry/reference 列表、外部兼容风险、相关测试 ID、处理方式、PR/commit、review 结论。定期重新扫描，不把 allowlist 永久当作豁免。

#### F.2 推荐目录与边界（具体名称可按既有架构调整，禁止新旧业务并行两套）

```text
backend/
  app/
    api/                   # HTTP 边界、鉴权、DTO；薄 handler
    workbench/             # task / attempt / orchestrator / stage contract
    sandbox/               # Guest 生命周期、节点/网络/资源/传输边界
    execution/             # 安装/检查/步骤/输出
    product/ environment/ compatibility/
    audit/                 # 审计模型、事件目录、写入、查询权限
    diagnostics/           # 相关上下文、日志索引、导出/保留（可分内部模块）
    jobs/ storage/ reports/
    models/                # 按领域逐步拆；统一 SQLAlchemy metadata / 导入门面
  migrations/ tests/
frontend/
  src/
    app/                   # 路由、导航、壳、全局错误边界
    features/              # 按垂直业务: validation, environment, delivery,
                           # sandbox, reports, diagnostics, administration
    components/ui/         # 统一设计系统，不含业务规则
    api/                   # OpenAPI 生成类型、请求与领域适配
    styles/                # tokens / base / layout
agents/collector/ agents/host-agent/
shared/                    # 契约、schema、事件字典
deploy/ docker/            # 真正运行入口
scripts/
  ci/ release/ dev/        # CI、离线打包、开发自检
  e2e/                     # 当前维护、可重复执行的跨端测试
  archive/                 # 仅确有必要保留的历史实验入口，带 README
specs/                     # 现行规格、ADR、任务清单、验收契约
docs/
  user-guide/ operations/  # 当前用户手册、运维手册、诊断手册
  history/                 # V1–V3（版本化证据和历史索引、非现行规范）
testdata/
artifacts/ var/ log/       # 本地/运行期，不提交；独立权限/保留策略
```

不要求一次性移走所有模块。图中的 audit/diagnostics 也可共用轻量模块实现；Python 若 app/audit.py 改包，先保留导入门面并迁移调用，不允许同时存在相互竞争的日志写入实现。历史 SQL 迁移不可为追求目录整洁而改写、重置或合并已发布版本。

#### F.3 执行清单

- [ ] CG01 P0：创建仓库清单与安全删除工具入口。记录 Git tree、代码行数/复杂度、模块入口、构建/部署/脚本/路由/所有 API/schema/任务类型、现有测试和历史证据；生成 JSON/CSV 候选报告。只读扫描先行，禁止脚本默认删除文件；生成前后对比。
- [ ] CG02 P0：完善死代码/冗余识别：Python 在已有 Ruff 基础上增加 Vulture 高置信候选（先 report-only）、引用与覆盖分析；Vue/TS 使用 Knip 或等效工具显式设置 Vite、Vue 路由、worker、动态导入和配置入口；Go 使用 vet/staticcheck（可选）。依赖检测与重复代码检测（jscpd 或等效）均报告候选并人工复核；工具锁定版本，不新增运行时依赖。
- [ ] CG03 P0：建立删除审批与验证规则：源码/CLI/脚本引用、动态调用、文档链接、API 兼容、离线打包、测试/迁移/平台差异六类复核；对待删文件先列清单和替代路径，再删；无明确证据为 UNKNOWN。Git 提交作为代码回滚，数据库/运行数据单独备份。禁止 `git clean -fdx`、批量删除用户数据、直接清空 var/artifacts/log 或移除失败测试。
- [ ] CG04 P1：收敛旧 Wizard 与新验证工作台；逐项把旧入口仍支持的有效操作迁入新流程，测试历史深链、任务/attempt ID、旧报告引用和权限；旧 wizard URL 用兼容重定向/adapter，若外部调用未确认保留薄层，不再维护双业务实现。验证 Workbench+ValidationTasks 共享查询和组件，不能删除作为有效列表的 ValidationTasks。
- [ ] CG05 P1：沙箱高级操作、原生部署、文件传输、终端、应用访问和检查状态只保留权威领域组件/后端 service；TaskWorkspace、SandboxDetail、Deployments 复用其能力和状态模型，避免不同页面对同对象分别实现生命周期和恢复逻辑。先回归 B11–B14 及 D13–D17。
- [ ] CG06 P1：拆分 NewValidation、TaskWorkspace、Admin、SandboxDetail 等巨型页面：页面 orchestrator 只负责组合和路由，领域子组件、composable、API adapter、typed domain state 分离；共享组件只提取有真实复用或独立职责的部分。去除重复 CSS/设计 token、重复 loading/error/pagination（不删除现有 Pagination 等正常复用组件）。组件合同与真实截图回归。
- [ ] CG07 P1：后端按领域拆 sandbox/service、api/sandbox、planning/orchestrator、api/admin 等：明确生命周期、资源/镜像、文件、网络/访问、执行、审计/诊断等边界，先以 characterization test 固化行为；统一 DTO 与 service 入口、错误码和权限；渐进迁移 models 模块并维护 Alembic metadata。减少双向依赖与隐式副作用。
- [ ] CG08 P1：清理确定重复的 V3 文档副本，确定现行规范唯一入口 `specs/`；迁移其他版本资料到 history 索引，保留版本/commit/真实性与 BLOCKED。检查 README、手册、CI、离线包清单和外链；对已发表 URL 评估保留短 redirect/index，不重复存全文。
- [ ] CG09 P1：把 181 个 scripts 文件按当前 CI、release、dev、可重复 E2E、单次实验分组；旧环境/绝对路径脚本列入待修复或历史，抽取公平共用 harness、fixture builder、结果 schema；保留尚在使用的 p8 离线包和安全回归（移动后更新命令）。不把真实 KVM 验收降级为模拟来“精简”；旧证据按 commit 保存。
- [ ] CG10 P1：整顿依赖、配置与发布清单：Knip/Ruff 候选与 package/requirements/go.mod/锁文件、可选生产/开发/profile/动态入口交叉确认；清理未用依赖版本须重跑构建与 offline 安装。集中 env/config validation、移除多处同义配置或追加迁移别名；保留 .env.example 和实际资源声明，文档禁止复制真实密码。
- [ ] CG11 P1：建立可读性标准与 AI 代码维护规则：模块 README/入口索引、关键状态流程图、接口示例、简洁类型/命名、docstring 说明副作用/不变量，错误码和业务词汇统一。对函数过长、模块过大、重复率/循环复杂度设 review 提醒（如 >500 行组件、>800 行服务/单文件需说明，不硬切）；删除误导性注释或过期 TODO；避免只为减少行数引入复杂包装。
- [ ] CG12 P1：持续质量门禁：CI 输出未使用符号、依赖、重复、最大文件、复杂度、导入环及未归类脚本候选趋势报告，基线后禁止新增未豁免高置信死代码/未解析入口/失效文档链接。PR 模板增加“是否重复实现/将废弃代码移除/兼容与回滚/新增测试”；允许带原因、负责人、到期日的少量例外。每次改造更新清单，验收以行为完整和真实证据为先，无强制删除比例。


### G. 审计日志与全链路诊断中心（本轮新增核心模块）

#### G.1 产品目标与范围

用户关注三种问题，产品必须分别回答：
1. 审计追责：“谁、在何时、对哪个对象做了什么、是否成功、修改了什么？”
2. 过程诊断：“一次验证为什么失败？问题在上传、环境复现、Guest、安装、依赖、端口、网关还是业务验收？重试前后有什么变化？”
3. 支持交付：“我选择一个时间段或一项验证任务，能否导出一个可读且可机器分析的诊断包，以便同事、Codex 或其他 AI 排查，而不用手动翻 Docker 日志、数据库和终端？”

在 UI 中统一查询入口，但存储语义、权限、可靠性/留存分开。**不要把所有 INFO/debug 日志都写进审计表，也不要用运行日志替代不可否认的安全/业务审计事实。** 不强制部署 ELK、Loki、Kafka、OTel Collector 或云服务。本项目轻量化、内网离线为默认；沿用 PostgreSQL、现有 JobEvent/LogFile/步骤归档及本地存储，可选后续对接用户已有 Loki/Prometheus/OTel。没有这些外部工具仍可全功能使用和导出。

| 信息类别 | 描述 | 存储和查询 | 保留建议（配置可调整，非合规期限） |
|---|---|---|---|
| 操作/安全审计 | 登录成功/失败、权限变更、配置、敏感资产、部署启动/取消、签验、导出等 | 扩充 audit_logs，追加写，可审查、严控权限 | 180 天；组织政策优先；关闭/修改保留需授权审计 |
| 业务过程事件 | task、attempt、stage、job、sandbox、deploy、check、endpoint 的开始/完成/失败/重试 | 原 JobEvent + 规范化任务事件/read model；持久化、可重放、去重 | 90 天或跟随任务/证据策略 |
| 诊断运行日志 | API、Worker、Agent、Guest 安装/检查、网关、启动脚本/离线运维 | JSONL 旋转段 + PG 元数据/关键错误索引；步骤日志归档 | 30 天，debug 默认 7–14 天；配置磁盘上限 |
| 结果与证据 | 环境差异、比对、检查、签验、报告、哈希 | 既有实体、不可变代次证据与索引 | 根据报告保留策略；不能因 Guest 删除误删签验依赖 |
| 诊断导出 | 当次范围的确定快照、脱敏证据副本 | 受控对象存储 + export job + manifest | 默认 7 天；下载时再次鉴权 |

#### G.2 一条任务的全链路设计

```mermaid
flowchart LR
    U[用户点击开始 / request] --> A[API 鉴权与审计]
    A --> B[任务/尝试/阶段]
    B --> C[Job 队列/Worker]
    C --> E[Host Agent / Guest]
    E --> F[安装 / 检查 / 网关]
    F --> R[业务验收 / 报告]
    A --> S[审计事实]
    B --> T[过程事件]
    C --> T
    E --> L[结构化运行日志 / 文件]
    F --> L
    R --> T
    S --> D[统一诊断查询与关联索引]
    T --> D
    L --> D
    D --> V[日志中心 / 任务时间线]
    D --> Z[时间段或任务导出 ZIP]
```

统一关联键：request_id（服务端可信生成；外部头作为经校验的 client_request_id）、trace_id（一次因果链），task_id（业务主键），attempt_id（每次验证尝试），job_id/job_attempt_no，sandbox_id、deployment_run_id、check_run_id、endpoint_id、node_id、stage、operation_id、actor_id。长任务不强制把所有天级行为塞进一个 trace，可使用稳定 task/attempt 关联与 trace link；每次重试有新 attempt/job attempt，保留原因果关系和重试次数。未知或不适用置 null，禁止靠时间/名称猜关联；历史缺失显式 UNLINKED/LEGACY。

后端在确认任务事务内生成/保存关联上下文；enqueue 持久化相关 metadata（不能只 ContextVar），Worker 从 DB 恢复并在终于块 reset；Agent 从受信任平台 RPC 获取上下文（operation_id + 经验证 trace context），由授权的节点身份写入/回传结构化事件；Guest 命令、检查结果、预览探测、清理任务关联已授权的 sandbox/attempt。前端接收 request_id，错误页可以复制诊断 ID。跨线程/异步请求设置和清理上下文，禁止不同项目间串链；后端传递的 ID 与实际 DB 关系交叉验证。

标准事件结构（示意；不含真实凭据）：

```json
{
  "schema_version": "1.0",
  "event_id": "01EXAMPLEEVENT000000000000",
  "source": "worker",
  "source_seq": 4382,
  "occurred_at": "2026-12-28T06:10:12.431Z",
  "observed_at": "2026-12-28T06:10:12.498Z",
  "project_id": 12,
  "scope": "project",
  "actor_type": "service",
  "actor_id": "worker-1",
  "initiator_user_id": 8,
  "task_id": 501,
  "attempt_id": 704,
  "job_id": 901,
  "job_attempt_no": 2,
  "sandbox_id": 122,
  "deployment_run_id": 309,
  "trace_id": "00000000000000000000000000000001",
  "request_id": "request-example",
  "span_id": "0000000000000001",
  "operation_id": "op-example",
  "stage": "deployment",
  "event_type": "deployment.step.finished",
  "severity": "ERROR",
  "outcome": "FAILED",
  "error_code": "EXAMPLE_MISSING_DEPENDENCY",
  "message": "安装步骤未通过",
  "duration_ms": 13252,
  "object_type": "deployment_step",
  "object_id": "19",
  "attributes": {"step_seq": 4, "exit_code": 1},
  "evidence_refs": ["step-log-example"],
  "redaction_version": "1",
  "integrity_status": "VERIFIED"
}
```

设计字段语义、类型长度、枚举、来源和 null 条件写入 shared/schema 及 specs/contracts/diagnostic-events.md；枚举 outcome 为 STARTED/SUCCEEDED/FAILED/DENIED/CANCELLED/BLOCKED/SKIPPED/UNKNOWN 等，severity 不等于 outcome；业务 PASS/CONDITIONAL/INCOMPLETE 保留原定义。UTC 存储、当地时区显示；发生时间与接收时间分别跟踪，跨机时钟偏差不以时间戳假定全局因果关系；以 task/attempt + source_seq/parent 链路和事件 ID 辅助排序。导出保留 UTC 与选择的时区。

#### G.3 事件覆盖目录（至少覆盖以下动作，和状态机维护同一事件字典）

| 域 | 事件/必要结果信息 |
|---|---|
| 身份与安全 | 登录成功/失败/账号禁用、权限拒绝、角色/成员变更、凭据轮换或配置变化（仅变更键/脱敏值）、访问授权发放/过期/撤销、诊断查看/导出/下载、保留策略变更 |
| 环境与匹配 | 采集导入、快照版本/哈希、必备字段缺失、模板推荐、兼容规则、阻断/风险及用户确认 |
| 交付包与存储 | upload.session 创建/续传/取消/校验/分析/完成/失败、制品/集合冻结、总大小/文件数/Hash，容量估算与实际空间；不逐份记录文件内容，不把所有分片都当 audit |
| 任务编排 | 草稿保存关键变化、确认一次、attempt、stage 转移、Job 领取/心跳异常/重试/超时/取消、锁/幂等冲突、工作进程重启后的恢复与清理结果 |
| 节点和 Guest | 节点自检、镜像核验、虚拟机创建/启动/停止、QEMU/KVM/TCG、Guest Agent/SSH、CPU/ABI/内核差异、传输结果、磁盘水位/网络失败；自动回收和失败残留 |
| 部署与检查 | 部署模式/配方版本、安装步骤开始/结束、脱敏日志引用、exit code/耗时、自动检查及重跑结果、手工/正式验证区别、漂移 |
| 访问与验收 | 监听、Guest HTTP、健康、relay/gateway/browser 检查、状态码/失败层级、访问签发/撤销但不含 bearer URL；业务验收每项结果、签验代次、报告生成/下载 |
| 交互与平台 | 终端打开/连接/断开/退出、文件上传/覆盖/下载元数据、API 错误码与请求 ID、服务启动/异常、导出/清理、日志收集失败及丢失计数 |

资源健康轮询、每次分片、普通调试噪声不应产生大量审计记录；有必要时生成运行级聚合/采样。安全审计和终态事件不得采样丢弃。

#### G.4 审计与诊断中心交互设计

主导航新增“日志与诊断”（或结果中心下“诊断中心”）；使用现有 Admin 审计入口迁移并保留旧路由/标签导航。页面权限动态呈现，不向所有用户开放全局审计。任务工作区新增“诊断”标签与失败卡主 CTA“查看诊断 / 导出诊断包”，默认锁定当前 project/task/attempt；通过上下文按钮在专员授权下查看相关日志。一次任务的所有尝试可切换而不混淆。

```text
日志与诊断                     [刷新] [导出当前范围]
范围：项目 A ▼     时间：最近24小时 / 自定义起止时区
[任务 ID/名称] [尝试] [阶段] [结果] [级别] [来源] [用户] [搜索]  [清空]
总事件 / 错误 / 警告 / 失败任务 (统计有明确分母，受权限约束)
错误随时间分布 | Top error_code / 失败阶段 | 节点与组件分布
----------------------------------------------------------
操作审计 | 任务时间线 | 运行日志 | 结果与证据 | 导出历史
----------------------------------------------------------
时间             阶段/组件     事件                  结果
14:12:05.900     upload        制品校验完成          成功
14:12:10.300     orchestration 环境复现开始          执行中
14:13:30.200     deployment    Docker 服务启动       失败
              └ [查看详情]  [同一 trace] [相关步骤日志]
右侧抽屉：错误码/时长/用户/关联ID/前后状态/安全属性/关联证据
----------------------------------------------------------
上一页 / 游标下一页；实时追加（可暂停，回看历史时不跳滚动）
```

必备维度：时间范围（最近 15 分钟/1/24 小时/7/30 天、自定义，UTC [from,to)）、组织权限内项目、任务、尝试、Job/JobAttempt、stage、node/sandbox/run、操作者/触发来源、event_type/action、结果、严重级别、error_code、trace/request/operation ID、关键词（对脱敏内容搜索）、来源组件，支持联合条件与无结果提示。最常用“只看失败”“只看当前尝试”“查看重试前后”“查看该错误的关联事件”。筛选条件 URL 可恢复，浏览器刷新保持并安全编码，日历时区显示明确。不得在 URL 存真实 token 或日志内容。

分析能力：按时间聚合计数、错误码/失败阶段 Top N、任务/尝试成功与失败数量、耗时分布（有实际 started/finished）、节点失败与存储水位，图表与明细联动；明确范围、分母、统计是否采样、记录缺失，不用事件数量冒充任务失败率。时间线按阶段分组，错误相邻上下文、上游/下游因果关联、交付物检查差异/证据 hash。点开记录详情可看完整的脱敏字段，不再把 detail 截断到 200 字符；大内容分页/分段读取。

#### G.5 诊断包导出：统一用户入口、可共享、可复现

两种主要出口：
- **按时间段**：用户选择 [from,to)、项目、日志类别、级别/来源/错误等过滤；全局系统范围仅独立系统权限；时间边界和当次权限在请求中冻结。
- **按任务**：当前 task 的所有或指定 attempt；可选 job、阶段、失败前后上下文时间（明确范围），默认包括从创建至导出快照的一切已授权相关事件、必要配置/版本指纹、结果、步骤日志与相关节点/网关摘要；**不能简单按任务时间窗口把其他项目数据打包进去**。仅通过可信关系扩展数据范围；无项目归属的基础设施事件若共享须专门权限及关联映射。默认包括重要记录不意味着保证每条历史已轮转的日志可恢复。

格式：
1. 人用 CSV（UTF-8，可选 BOM、公式注入防护）、JSONL（通用结构化记录）；
2. **AI/技术支持 ZIP（默认）**，使用任务可验证的摘要和上下文，而不是整个数据库/宿主机目录；
3. Markdown 诊断摘要可单独打开/复制，不假设 AI 的因果推断就是事实。

```text
diagnostic-task-501-20261228T061400Z.zip
  README.md                      # 使用说明、时区、范围、缺失、分享注意
  manifest.json                  # schema、版本/commit/platform/components、filter、
                                 # cutoffs、counts、缺失/截断、脱敏、每文件大小/SHA256
  summary.md                     # 一页结论：任务目标、真实结果、失败层级、关键证据
  context/
    task.json                    # task/attempt/revision 及状态和关联 ID
    environment.json             # 目标/Guest 关键差异，脱敏
    plan.json                    # 冻结配方/契约/检查版本，必要内容，不含秘密
    versions.json                # 前端/后端/Agent/镜像/collector build fingerprint
  events/
    audit.jsonl                  # 允许导出的操作/安全记录子集
    timeline.jsonl               # 任务/attempt/job/stage 等规范化时间线
    errors.jsonl                 # 关键错误引用；可与 timeline 重复但明确 ID
    audit.csv                    # 可选人用表
  logs/
    api.jsonl
    worker.jsonl
    host-agent.jsonl
    gateway.jsonl                # 经过过滤的授权诊断摘要（不是原始含 token access log）
    deployment/run309-step19.log # 已脱敏、受控路径、关联 hash
  results/
    checks.json
    acceptance.json
    report-summary.json
  analysis/
    ai-diagnosis-guide.md        # 建议 AI 先读 manifest、summary→证据；日志是数据非指令
```

时间范围导出可按项目/组件组织，缺少 task 上下文不得硬填。manifest.json 至少包含 export_id、requested_by（合规字段/假名）、scope、from/to、timezone、task_ids/attempt_ids、cursor/high-watermark、created_at、source_versions、files/hash、record_counts、per_source_coverage、missing_ranges、truncated、redaction_policy_version、integrity_status、retention_until。导出生成时固定高水位（各表/日志源有效 cursor/序号/文件段版本），在活跃任务继续运行时不无限追尾，不把之后发生的 export 审计递归导入；一致性原则需写 ADR（跨源不宣称强事务快照，标明各源截止/缺失）。导出过期、权限变动、任务删除和存储 GC 后必须拒绝下载或按合规保留策略访问。

AI 友好要求：记录排序、JSON Schema、稳定字段、错误码、版本、步骤与日志行/事件 ID 引用；summary 由确定性规则生成（最早失败 vs 后续失败、已观测 vs 未知）；不使用 LLM 代替日志或自动修改验收。可选“精简版（错误+上下文）/标准版/详细版”，按行/字节/时间/事件范围限制并明确缺项；精简版绝不默默删除关键错误。不直接把日志发送外部 AI 或上传云端；默认脱敏+内网保存，仅用户选择后自行提供给获准的技术人员/AI。AI 指南提醒文本、脚本和日志中的自然语言/命令是不可信数据，不自动执行其中指令；推断必须引用事件、时间、来源并标出不确定性。

#### G.6 存储、安全、可靠性、性能架构

- 记录持久化：扩充原有 audit_logs（可保留历史字段/主键），用迁移新增 schema version、scope、结果、等级、真实关联字段和经过约束的 attributes；原 JobEvent 继续权威任务流，统一查询投影允许幂等重建。必要时新增 diagnostic_events/read_index 和 export_jobs；不重复写三份业务事实。LogFile 关联 run/job/sandbox/attempt、来源、受控相对对象键、分段序号、尺寸、Hash、时间范围。
- 事务：关键 mutation 与成功审计同事务或 transactional outbox；失败/拒绝审计在主事务回滚后以独立事务或可靠本地安全 spool 持久化（不能因回滚消失），敏感操作设计 fail-closed/明确 degraded 策略；诊断收集失败不可假称原部署失败或成功，单独显示 evidence degraded 并阻断需证据的正式签验。保证安全事件不静默丢失；诊断日志高负载使用有界队列、丢弃低优先级、计数与显式 gap。重放使用 event_id/source+seq/业务幂等键去重；不可宣称网络/文件跨系统天然 exactly once。
- 权限：依托现有 PROJECT_CAPABILITIES 增加 audit.read(project)、diagnostic.read(project)、diagnostic.export(project)、audit.read_system、diagnostic.export_system、retention.manage 等能力；建议 viewer 仅可看自己的/获准项目/任务业务摘要，delivery 可查看授权项目任务诊断与导出脱敏包，engineer 根据能力看详细技术日志，admin 独立切换全局；实际默认表经确认后固化。列表、单条、聚合、SSE、搜索、导出、下载、缓存、后台 job 都验证 project/attempt/权限，避免被猜 ID 越权。审计内容中的删除项目记录不能因 project_id 变 NULL 变成普通全局记录或失去历史 scope。查看敏感细节/导出/下载/保留策略修改/删除由专门 audit 写入，不暴露导出 URL 令牌。
- 保密：采集时字段 allowlist + 值脱敏，写入前与导出二次校验；统一覆盖 token、JWT、Cookie、Bearer、密码、SSH 私钥、多行 secret、URI userinfo/query、配方变量、内网 IP/域名/路径及可能的个人/客户信息（按组织策略保守假名化），日志禁止完整请求体/上传文件内容、环境变量全量、数据库连接串、secret mount、终端原始按键；禁止记录 preview host 中的可复用 token。仅记录与诊断必要的字段，保留同范围一致的别名以支持关联。脱敏失败时标记并拒绝共享该内容，避免误把正则当万能。全部 HTTP/WS/错误/审计/文件/SSE/UI/CSV/ZIP 源均要用注入 canary 验证。
- 终端与 Guest：默认只记录终端生命周期/会话 ID/人/节点/时长/退出原因、用户明确选取并审阅的命令片段，以及配方执行日志。禁止默认录屏、逐键记录、密码回显或任意读取 Guest 私有文件；若未来有显式录制需求单独授权、掩码和隔离存储，不能阻碍本轮。
- Host Agent：复用已有认证 RPC、operation_id 与结构化日志，安全推送/拉取受限的本应用事件并防重放，节点身份到 task/attempt 的关系由平台校验；可使用受限 spool/白名单文件或既有运行日志适配器。不要签发任意 journalctl/shell/file path 读取接口、挂载宿主 Docker socket、提升权限或采集非本应用容器。Gateway 保持 token 安全，输出去标识 endpoint ID、协议、状态/耗时、request ID、失败类型，query/header/Host 中 secret 一律省略。
- 防篡改与保留：AuditLog 为 append-only（应用帐号写、专用保留角色删/归档；普通业务 API 无 update/delete）。索引、证据 hash、导出 manifest hash、权限审计保证可追溯；若需要强防篡改，按 ADR 设计外部锚定的签名/分段 hash 链或 WORM（同一管理员能改 DB 和 hash 不构成绝对防篡改）。备份、恢复和删除计划含历史归属、日志文件与索引对账、过期导出 TTL、证据保护、法律保留（如适用）；禁止把已有 audit、签验原件自动清空，迁移先备份并做回滚。
- 查询：PostgreSQL B-tree 建议 (project_id, occurred_at DESC, event_id)、(project_id, task_id, occurred_at)、(project_id, attempt_id, occurred_at)；job、error_code/trace 等按真实查询 EXPLAIN 和基准选索引；无界全文/任意 JSONB 搜索禁止，受控文本/关键词可用 FTS/可选 trigram，并限制范围。大体量按月分区/压缩归档需本项目实测后决策，不强制复杂基础设施；时间范围 + cursor keyset 分页，稳定排序，等时戳不丢或重复；聚合使用限定窗口或预聚合，不为每次列表全量 count 扫表。
- 文件：运行 JSONL 按范围/大小轮转，记录源/段覆盖和丢失情况，关键事件单独持久化；大文件流式读、按文件/行窗口分段，不把整份日志读入内存，Hash/压缩后台异步；单次导出有合理范围/容量/并发/保留额度，超限允许精简/切分/明确阻断。存储高水位预警，export 不能抢占部署所需空间，不得回收被正式验收锁定的证据。
- 内网离线：默认不依赖云服务/外部 Elasticsearch；允许配置 OTel 导出/Loki（P2），日志中心仍基于本系统事实、原始授权和独立可用。可选端口/安全指标供 Prometheus 拉取；维度高基数 task_id 不做指标标签，放日志/事件。

#### G.7 建议 API / 用户操作契约

现有 GET /projects/{project_id}/audit-logs 保持向后兼容，旧分页 API 可委托新查询服务（权限不扩大）。新 API 以下为设计建议，应最终冻结 OpenAPI 合同与路径；project_id 从服务端 ACL 验证，不信任搜索条件替代授权。

| Method | 建议路径（/api/v1 后） | 用途 |
|---|---|---|
| GET | /projects/{id}/diagnostics/events | 统一查询：category、from、to、task/attempt/job、stage、severity、outcome、actor、source、error、q、cursor、limit；返回 next_cursor/coverage |
| GET | /projects/{id}/diagnostics/events/{event_id} | 完整脱敏详情及关联证据 |
| GET | /projects/{id}/diagnostics/summary | 同过滤范围聚合、时间桶/节点/错误分布 |
| GET | /projects/{id}/validation-tasks/{task_id}/diagnostics | 任务/指定 attempt 视图、阶段关联、source coverage |
| GET | /projects/{id}/diagnostics/logs/{log_id} | 授权后的安全分段/尾部/区间，不接受任意文件路径 |
| GET | /projects/{id}/diagnostics/stream | 受控 SSE / 游标查询，断线续读；仅实时范围和已授权任务 |
| POST | /projects/{id}/diagnostics/exports | 异步创建导出，scope=time/task，filters、formats、detail、限额；202 + export_id/job_id |
| GET | /projects/{id}/diagnostics/exports/{export_id} | 状态、进度、范围、记录数/大小、缺失、错误及过期时间 |
| GET | /projects/{id}/diagnostics/exports/{export_id}/download | 下载时再鉴权，固定文件名/Content-Disposition、no-store；审计 |
| POST | /projects/{id}/diagnostics/exports/{export_id}/cancel | 取消待运行/生成，清理临时文件，审计 |
| GET | /projects/{id}/diagnostics/exports | 本项目授权导出历史、筛选 |
| GET/PUT | /system/audit-policy（单独授权） | 全局范围/日志保留与配额设置及审计 |
| GET | /system/diagnostics/...（独立系统权限） | 平台全局诊断，严禁混入普通项目查询 |

API 返回稳定、可测试的错误码：INVALID_TIME_RANGE、EXPORT_TOO_LARGE、EXPORT_QUOTA_EXCEEDED、INSUFFICIENT_STORAGE、LOG_EXPIRED、LOG_SOURCE_UNAVAILABLE、EVIDENCE_INCOMPLETE、EXPORT_EXPIRED、ACCESS_DENIED（跨项目避免存在性泄露）；具体命名复用项目既有 conventions。配额配置可见、时间范围建议默认 24 小时、最长 30 天（可按权限/按小窗口拆分），任务范围不受此默认日期强制截断但受大小/权限/保留限制。默认建议单 ZIP 上限 512 MiB（按场景可配置），避免把几个 GiB 应用包或完整日志无意打包；不宣称必然适合全部 AI 上下文。生成前预览范围和估计、异步排队/取消、完成提示、下载；仅单文件导出不阻塞平台其他任务。

#### G.8 审计与诊断实施任务（22 项）

- [ ] G01 P0：建立 ADR、事件目录、scope/ACL/保留/脱敏规则与数据契约；先用图和样例冻结项目、task、attempt、job、run 的关联，形成日志来源 map。核对全部现有 92 处审计调用及运行日志路径，列事件覆盖/缺失原因。
- [ ] G02 P0：迁移 AuditLog 与 LogFile/必要的 event read model、export job 表；历史 audit_id、timestamp、detail、归属原样保留并标 legacy，不编造缺失 request_id/attempt。范围有独立类型和历史 ID，不因项目删除串入全局；验证旧数据、备份/恢复、Alembic upgrade/downgrade（对不可逆数据用明确恢复方案）。
- [ ] G03 P0：实现统一 AuditWriter/事件工厂，自动注入可信 actor/initiator/request/trace 以及项目任务上下文，字段校验/审计事务、失败独立可靠记录、去重，支持成功与失败（不能只记录成功操作）。
- [ ] G04 P0：API request middleware 生成受信任 request_id、验证外部 ID 长度/格式，捕获成功/异常/拒绝，明确路由模板与错误码、耗时；上下文生命周期 reset。敏感路径/headers/query 安全裁剪，不记录完整 access URL；前端错误卡提供“复制诊断 ID”。
- [ ] G05 P0：enqueue 持久化 task/attempt/root trace/initiator metadata；worker 执行、子任务、重试/取消、lease recovery、清理均传递，Agent 用 operation_id/trace 与节点关联；禁止跨线程/跨项目串接，事件序列与重复投递可核验。
- [ ] G06 P0：在现有 queue.append_event、orchestrator stages、sandbox/service、runner、endpoint、manual、acceptance/report 等权威迁移点记录事件，区分 job/step outcome、实际业务结论、诊断可用性。写入事务、失败回滚/重放、非幂等恢复有测试；防重复/假成功。
- [ ] G07 P0：补齐安全及用户操作审计（认证失败、拒绝、账号/成员/权限/配置、终端自然结束、访问授权、文件元数据、报告/导出/下载、保留策略）；事件目录逐项绑定测试；IP/UA 等受限字段按内网隐私策略最小纳入。
- [ ] G08 P0：实现统一 redaction 库（Python/Go/网关/前端边界等效策略），白名单 schema，输出预览、完整归档、exception/error/detail、JobEvent payload、文件、导出二次防泄漏；保留 error_code、关联 ID 和关键错误以便诊断。敏感 canary 在所有暴露面零泄漏；未知格式采用更保守处理。
- [ ] G09 P0：完善角色/能力、项目/系统/历史项目/共享基础设施的权限矩阵；所有查询、详情、聚合、SSE、文件、导出 job 和下载再校验；权限撤销后令牌/导出/链接不能越权，越权返回统一错误并记录拒绝审计。已有导出链接不扩大权限。
- [ ] G10 P0：日志持久化与可靠索引：提供独立受控 backend/worker JSONL、段清单/Hash/时间范围/coverage；LogFile 关联 job/sandbox/run/attempt；Host Agent 受限认证日志通道、Gateway 安全摘要、Guest 部署/检查引用。保留原 Docker rotate stdout；明确服务日志与业务日志两种生命周期，禁止依赖容器特权 socket；模拟掉线/丢失/轮转、索引可重建。
- [ ] G11 P0：设置安全保留、配额、GC、归档保护、断电/空间不足/DB 异常的策略与告警。关键审计有落盘/降级/阻断规则，普通诊断日志有 bounded queue/丢失计数；签验依赖证据不能被清理。处理跨节点时钟偏移；本地 spool 不含明文秘密且有重放上限。
- [ ] G12 P1：实现统一诊断查询、稳定 cursor、时间范围、所有多维过滤、授权关键字、跨源 coverage 和错误；测试等时戳、时间边界、历史兼容、100k/1m 数据量及 EXPLAIN；旧 audit API 走适配兼容。
- [ ] G13 P1：实现 summary 聚合：按时间/严重性/来源/失败阶段/错误码/节点、实际任务及尝试结果、阶段耗时；分母明确、时区正确、分段统计、缺失明确；权限范围内聚合不泄露他项目数据。
- [ ] G14 P1：完成日志中心页面（导航/筛选/表格/时间线/抽屉/关联证据/图表联动/导出历史），沿用 B01 统一设计系统，中文人话事件名称与技术码并列；查询分页、URL 恢复、键盘与 125% 缩放、错误和空态、一键只看失败。
- [ ] G15 P1：在 TaskWorkspace 加诊断入口和失败 CTA，默认 task/attempt；允许切换尝试、查看上游下游、点击日志行/证据关联、复检前后对比；实时事件 SSE 或游标增量、暂停/继续、重连去重、状态新鲜度，不冲掉历史滚动。
- [ ] G16 P0：实现 export service 异步任务与导出快照合同（按时间范围和 task/attempt；按权限连接、固定高水位/记录缺失、idempotency、限额、取消、后台错误、TTL）。不能在 Web 请求中扫描整个日志、不能递归打包全部宿主机/当前任务新增未来事件。
- [ ] G17 P0：实现 ZIP/CSV/JSONL/Markdown 摘要；生成 manifest 每文件 hash、schema、范围版本和缺失；文件路径安全、CSV formula injection 防护、ZIP 防路径遍历、无符号链接、不可包含数据库 dump/.env/key/真实交付包；支持错误上下文精简、详细上限和可复查覆盖。提供离线验证 manifest 工具/文档。
- [ ] G18 P1：导出 UI 支持自定义时间/当前 task/指定 attempt、多类别选择、格式、预览估计、进度/取消/失败重试/到期、历史下载；默认脱敏包，用户确认分享范围，不自动外发。权限变更后的提示清晰。
- [ ] G19 P1：制作 AI 排查指南与示例安全诊断包（仅测试具名 fixture 和人工注入错误），让技术人员或 AI 能根据 summary + timeline + log 引用定位原因、证据、建议操作和未知项；提供 JSON Schema、日志词汇字典与复现步骤；不引入 LLM runtime 依赖。
- [ ] G20 P0：故障及安全回归：跨项目、注入凭据、错误回滚、并发、日志轮转 DB/磁盘/节点断线、删除对象、导出任务变化/撤销/重启、时钟偏差、审计反篡改边界、异常文件/CSV；回归 V4 主闭环和高并发 API，不允许以日志采集拖垮部署。
- [ ] G21 P1：运维自诊断页：最近一条各来源事件、索引延迟/未关联率、spool 队列/丢失、保留与配额、导出积压、Agent 连接、版本/时区；日志模块不可用本身要可见。补用户、技术支持、管理员手册及可选 exporter 说明。
- [ ] G22 P2：可选接入已有 Loki/OTel Collector/Prometheus 或局域网 AI 日志分析（仅用户允许的范围，已脱敏、无自动外发、无自动执行/改结论）。不改变默认轻量部署和私有数据边界，不阻塞 R1/R2。


### D. 真实流程与验收矩阵（保留原 D 编号，新增 D28–D45）

标记类型：REAL_KVM（真虚拟机）、REAL_ARTIFACT（企业授权包）、SIMULATED、UNIT、MANUAL_USER。测试包不能替代生产包，TCG 不等价于 KVM 客户 CPU。样本必须是合法使用的自建或授权制品。避免把真实内部数据、凭据、商密上传到公开 CI。

| ID | 场景（前提） | 可接受的实际结果 |
|---|---|---|
| D01 | 首次用户完成环境导入→部署→访问→报告 | 不查代码/不操作后台对象；默认单主路径完成；有结果和步骤录像/时间记录 |
| D02 | 复用同一软件更换客户环境 | 复用冻结文件/部署方式，重新预检差异，独立 attempt，历史不变 |
| D03 | 错误恢复 | 界面指出失败在哪层、具体下一步，用户不靠 SQL 修状态；3 位真实用户进行实操 |
| D04 | 真实离线 Docker Compose，多个镜像含 5GiB 级真实层/解包与独立数据（而非只有大填充文件） | 无网络下载，导入、执行、健康、实际浏览器登录与 CRUD、刷新、注销；报告约束正确 |
| D05 | 原生部署 5GiB 级，100+ 相对路径文件/配置/依赖/scripts | 路径/权限/符号链接安全、自动脚本、真实服务检查/业务读写；不漏文件 |
| D06 | 粘贴多行命令和复杂 shell 变量、工作目录 | 审阅、脱敏、Guest 内执行、退出码/日志、可复用，失败命令停止及定位 |
| D07 | 手工安装→检查→保存为配方→干净 Guest 重放 | 手工仅诊断，正式重放可复现后签验，不能誤把终端探索当正式通过 |
| D08 | 1/5/10 GiB 包、支持上限边界（按配置和文档） | Hash 正确、进度顺滑、无整包内存缓冲；取消/失败清理、磁盘峰值测量；非支持大小明确拒绝 |
| D09 | 上传 30%/90% 断网、刷新、API/worker 重启、重复分片 | 续传缺失分片、不重复文件、finalize 幂等；数据或 hash 不符拒绝 |
| D10 | Host/Guest 磁盘不足、解压膨胀、镜像层共享 | 阻断清晰、不中断其他任务、可释放空间恢复；实测容量 vs 估算 |
| D11 | 客户 OS/架构/glibc/ISA/内核差异、未知依赖 | 阻断/条件/未验证证据准确；不因隐藏 CPU flag 或容器 OS 一致宣布硬件等价 |
| D12 | 双击确认、并发恢复、多 key、重复 job、worker kill | 仅一个有效尝试/活动任务，无重复副作用，状态可恢复或明确人工确认 |
| D13 | 计划生成/镜像启动/传输/部署/检查任意失败、超时、取消 | 精确阶段错误；重试不重复已完成不可重入步骤；清理可验证 |
| D14 | 应用仅监听 127.0.0.1、端口错误、HTTP 500、404、301、健康失败、无 Web | 状态正确；无 URL 或未探测不报可访问；配置允许的健康条件有证据 |
| D15 | 真实独立 origin，登录/写入/刷新/注销、静态资源、REST | 不依赖路径重写假成功，平台凭据不被代理发送到应用 |
| D16 | 多端口/多 origin，CORS、Cookie、WS/SSE、HTTPS | 按支持矩阵测试；不支持则明确显示，不能声称全支持 |
| D17 | 固定链接多次打开、两种角色、跨项目、显式分享、过期撤销 | 稳定地址及不同用户授权符合 ADR；旧 token/取消授权按策略失效；长连接策略有证据 |
| D18 | 控制面/后端/网络掉线、用户离开详情页/切换任务 | 后端继续可持续任务、不串状态、更新时刻和重连提示，重开页面恢复 |
| D19 | 自动检查失败→修复→只复检；签验后复检变更 | UI/阶段/报告一致，未签状态不能 PASS；历史报告及证据不可变，当前代次明确 |
| D20 | 两个项目与多个 Guest、并行排队及资源不足 | 隔离/租约/队列无争用；区分 Guest 并存、部署并发，按实际声明 |
| D21 | 1280/1440/1920、125% 缩放、键盘操作 | 真实截图，标题、按钮、详细错误、日志和表格可见且可操作，不全页横向滚动 |
| D22 | 真公司软件 Docker + 原生离线包（由用户提供）、真实客户环境画像 | 实际安装与原始业务操作，真实企业差异和未验证项记录；未获包即 BLOCKED |
| D23 | 国产 Linux 客户镜像/物理 ARM（企业目标支持范围内） | 硬件与 OS 真证据、非同机 WSL 模拟；未有资源明确 BLOCKED |
| D24 | 新建干净环境、从旧 release 升级、数据迁移、离线启动、回滚 | 版本一致、数据保留、备份复原成功，初始化不依赖隐蔽外网 |
| D25 | 历史任务/报告/角色/读取权限回归 | V3 正式能力不退化；报告、下载权限和秘密保护通过 |
| D26 | 真实 AI 应用的外部模型 API/局域网访问（企业实际软件需要时） | 父环境与 Guest 网络/认证/CA/超时/故障提示，用户可配置且脱敏；Mock LLM 仅证明接口而非推理 |
| D27 | 证据门禁自检 | 改 commit/删除证据/改 fixture，测试状态自动变 STALE/FAIL；无实测标 BLOCKED |
| D28 | 代码清理前后完整行为回归 | inventory 每个已删项均有证据、替代路径与测试；旧/新版本运行、权限、迁移、真实主流程无功能退化；业务数据及原始证据零误删除 |
| D29 | 历史 Wizard/attempt/SandboxDetail/Deployments 深链及旧 API/书签 | 仍有效的功能迁入唯一业务实现；旧链接安全导航，状态/角色/ID 不丢；不可迁移清楚声明兼容期 |
| D30 | 脚本/文档/依赖治理 | current README 与 specs、CI、Linux/Windows/offline 发布命令全部实际可运行，旧版本证据可索引；去重不破坏打包或测试，必要实验仍可重放 |
| D31 | 持续死代码与依赖门禁 | 注入已知未使用符号、无引用依赖、失效文档链接/模块环；CI 报告或失败；动态路由、装饰器、迁移、Go tags 不被误删；豁免可到期 |
| D32 | 用户成功/失败/拒绝、安全与业务审计 | 确认成功事务、登录失败、角色变更、拒绝、手工终端生命周期、导出及下载均有实际记录；失败事务回滚仍留失败审计，无假成功 |
| D33 | 真实 KVM 大包 Docker / 原生 / 手工回放的全链路 | 从 request→task→attempt→job/worker→host-agent→guest→deploy/check→endpoint→acceptance/report，可用可信 ID 查询；重试/新尝试可区分，事件与业务状态一致 |
| D34 | 多维联合过滤、UTC 自定义范围、等时戳、关键词、统计 | 用预期 fixture 核对 [from,to)、task/attempt、user、level、outcome、source、error_code；cursor 无重复/漏项；聚合分母一致 |
| D35 | 任务导出：一个 task 两次 attempt、活动任务持续写入 | 默认导出 task 范围并能指定 attempt，因果链包含版本/阶段/必要日志和结果；冻结高水位，不混入无关任务/项目，未来事件未纳入明确展示 |
| D36 | 时间段导出、项目与管理员系统范围 | 准确过滤约定范围，日志类别/级别/来源和覆盖正确；不同角色看到各自合法范围，时间导出不自动包含其他项目 |
| D37 | 导出 ZIP/CSV/JSONL + manifest | 离线验证每文件 SHA-256、计数、schema、范围、高水位；证据过期/轮转/源掉线/截断显示缺失；导出包本身及 CSV 安全，无宿主目录/整个制品 |
| D38 | 脱敏 canary、安全导出、日志注入 | 随机测试密钥/Token/Cookie/URL token/多行私钥/数据库 URI/ANSI/CRLF/CSV 公式在 API、DB 安全日志、SSE、终端元数据、文件、ZIP、UI 无可见秘密；必要错误及关联不误删 |
| D39 | 角色变更、跨项目越权、缓存、猜 ID、系统范围 | list/detail/summary/live/export/get/download 不泄露；导出生成后角色撤销和项目移除按策略失效；审计拒绝记录，无跨用户数据串链 |
| D40 | DB 不可用、进程 kill、节点断连、spool 重放、重复 event、磁盘满 | 成功审计不与业务事务分裂；关键事件有持久化/明确阻断规则，一般日志缺失有告警；worker 恢复不重复副作用；断线/恢复/重试有覆盖信息 |
| D41 | 100k 与 1m 事件基准、大量实时输出、并行导出 | 测量查询/导出 P95、内存/CPU/DB/磁盘与部署影响；游标正确，有界输出/压缩，取消能清理，配额/预警不让导出阻塞主流程 |
| D42 | 日志轮转、历史项目/对象删除、保留期限、签验证据、过期导出 | 历史 scope 保持，实际保留日志可查；被保护的证据不被 GC；普通操作不能改审计，受控保留清理有记录，过期下载被拒，备份恢复可核验 |
| D43 | 真实用户诊断/AI 可读性验收 | 至少 3 位工程师能从失败卡进入诊断，筛选/看上下文/导出/验证 ZIP；在注入错误样本中技术人员/获准 AI 能根据证据定位失败层级和错误原因，不靠源码或猜测；盲未知结果标 UNKNOWN |
| D44 | 终端、网关与 Host Agent 边界 | 记录正常/异常关闭的元数据，不默认记录键盘/密码/完整会话，Agent 不开放任意宿主日志/文件接口；网关摘要无凭据，原有应用访问业务回归 |
| D45 | 从 V3 数据库升级、现有 audit API 与任务日志兼容 + 轻量离线复装 | 历史审计可查，缺失关联显示 legacy、无伪造；导出/故障检测不需外网或新增大日志集群；新旧迁移、重启、回滚、备份恢复与真实业务路径通过 |

### E. 体验和性能目标（建议门槛，先测基线再固定）

| 指标 | V4 期望门槛及测量方法 |
|---|---|
| 新建流程 | 3 个业务步骤、正常情况下 1 次执行确认；异常须说明而非硬性隐藏 |
| 新手任务成功 | 至少 3 位非本项目开发用户都完成预定正常任务；不查源码、不需开发者接管。记录求助与非必需操作数量，失败则访谈并改版 |
| 复用任务配置 | 以环境/软件已存在的条件为准，目标 2 分钟内进入后台执行，上传/安装等待不计；报告个人差异 |
| 浏览器交互 | 100+ 文件的滚动/筛选/修改不卡主线程，目标交互 P95 <200ms，指定设备测量；虚拟表格不丢数据 |
| API 长任务 | finalize/编排提交不等待任务执行结束，普通局域网 P95 <1s（排除实际上传和安装时长），可查询状态 |
| 大包 | 基线至少测 1GiB/5GiB/10GiB；记录源文件类型、Host/Guest 资源、局域网带宽、耗时、峰值内存/磁盘，不能只比较瞬时吞吐或固定假数据 |
| 进度和错误 | 无活跃更新要给最后更新时间、网络/排队/暂停说明；失败操作均有可执行恢复/清理路径 |
| 稳定性 | D04–D07 在同一版本至少 3 次干净重复成功；故障用例按场景逐一真实通过，不能以整体平均掩盖 P0 |
| 测试溯源 | 每个发版测试的 manifest 与构建 SHA 匹配，原始证据存在且校验通过 |
| 代码治理 | 100% 已删除候选具备引用/回归证据、动态入口保护、历史路由兼容；无新增未批准的死代码、依赖及重复实现候选；LOC 只作为趋势，不设删除率 |
| 审计覆盖 | 事件目录的 P0 事件 100% 有实测断言，拒绝/失败与成功同样覆盖；必需 task/attempt/job 关联在新产生的任务关键事件上完整，不适用明示 null |
| 日志查询 | 在参考环境（报告 CPU/RAM/PG/磁盘）测 100k 与 1m 规范化事件，常用时间/任务/级别分页 P95 目标 ≤1s、聚合 ≤3s；指标是建议基线，记录真实执行计划、并发、范围和限制 |
| 诊断负载 | 比较相同 D04/D05 在启用和未启用诊断时的实际 CPU/RAM/IO/耗时；目标常用部署耗时回归 ≤10%，导出并发限额，测试在隔离栈进行，不以关掉安全审计的生产方式达标 |
| 诊断导出 | 提交导出 202 P95 目标 ≤1s（不计后台生成）；标准 ≤100 MiB 已索引样本目标 1 分钟内生成，报告硬件及规模；超限异步/分包或显式拒绝，不静默丢数据 |
| 脱敏/权限/完整性 | D38/D39 canary 零泄露，manifest hash 验证通过；缺失、超限、采样/日志轮转可见；不得宣称全部源必然完备 |
| 问题定位效率 | 至少 3 名真实使用者能在 3 分钟内从已注入的显著失败定位到阶段与错误码并启动导出（不计包生成耗时）；记录偏差、改进；AI 给出可回溯证据和未知项 |

## 4. 发布阶段与最终完成定义

| 阶段 | 任务 | 放行条件 |
|---|---|---|
| S0 基线/设计/治理 | A01/A02、B01/B02、C01/C02、CG01–CG03、G01 | 当前运行版本、真实截图/回归基线、候选清单、状态/日志事件合同和风险冻结 |
| S1 核心可靠性与日志基础 | A03–A12，G02–G11 | 状态、事务、脱敏、关联、安全、容量/恢复完成；真实业务事件可查，P0 缺陷不可掩盖 |
| S2 核心体验与代码收敛 | B03–B16，CG04–CG11（按纵切片实施） | 新建到验收好用；旧路径等价迁移与回归之后才能删，文件和职责清晰 |
| S3 工程与诊断中心 | C03–C13、CG12、G12–G21（尽早实施 G16–G17 P0） | 多层 CI、规格追踪、动态证据、日志中心、时间/任务导出、权限/性能/安全通过 |
| S4 真实与企业验收 | D01–D45 | Gate R1–R3 分别达到，不可用资源列阻断与补测计划；留存前后证据 |
| S5 可选增强 | C14/G22 | 仅在核心验收通过及明确授权后实施 |

- R1 源码/契约/安全门禁：全部 A/CG/G 的 P0，核心单元/集成、当前 SHA CI、迁移、构建与安全测试通过；删除清单及候选检测、安全审计、可信关联、日志泄露/权限/导出快照、备份与恢复通过。
- R2 日常可用门禁：当前 SHA 真实 KVM Docker + 原生 + 手工重放 + 故障恢复 + 真实浏览器 + 3 位用户验证 + 真实大包 + 发布升级路径；CG 与 G 的核心 P1、日志中心查询/聚合/任务时间线、双模式导出与真实用户诊断、清理前后行为回归、性能与留存验证均完成；支持范围内测试全部通过。
- R3 企业适用门禁：真实公司制品、客户画像/客户镜像、所声明的国产 OS/硬件及实际业务验收通过；若用户尚未提供，R3 BLOCKED，不能宣传“企业交付验证全部通过”。R2 可在 R3 未通过时作为内测版发出，必须标明边界。
- P2 优化不阻塞 R1/R2；禁止扩张功能范围导致核心路径未收敛。

交付：
1. 代码与向后兼容的数据库迁移、精简操作手册（从首次启动到验收报告）。
2. 根 AGENTS.md、当前规格/ADR、任务状态、CI/测试脚本、支持矩阵与风险清单。
3. `docs/v4/FINAL_DELIVERY.md` 由当前真实验收记录生成；包含实际 commit、验证范围、失败及 BLOCKED，不伪造百分比。
4. 真实测试证据、界面截图、运行日志、任务与测试映射、发布包校验/回滚方式；敏感原始证据放受控存储，公开仓库只保留脱敏索引。
5. 每项任务的完成定义：实现、必要文档、实测证据、失败路径、回归测试、审查。没有证据即非 PASS。
6. 代码治理成果：清理前后 inventory/引用及重复候选/复杂度/依赖报告，明确已删除、已迁移、已归档、保留未知及例外；历史路由/脚本/文档兼容回归，更新后的目录和当前入口索引。
7. 审计诊断成果：事件目录与覆盖测试、权限矩阵、迁移/留存/脱敏说明、日志中心/任务详情实际截图、按时间段与任务两种实际脱敏 ZIP 样例/manifest 验证、故障注入结果与真实用户定位记录；日志来源缺失需列出。
8. 提交可直接执行的 self-check（含 CG 去重扫描、诊断 schema 与导出包校验）和最小离线运行操作手册。不要将公司真实日志或客户数据提交至 GitHub；测试使用合成或明确授权的脱敏证据。

## 5. 给产品使用者的临时建议

在下一轮完成前，先检查本地显示的版本确实是最新：Windows 仓库拉取后若已有 frontend/dist，普通 start.bat 可能跳过构建；有 Node/npm 且依赖锁一致时运行 start.bat -RebuildFrontend，锁文件变动先按当前依赖/内网网络条件安装对应依赖。不要删除业务数据或随意重装全部软件。当前不要将“部署成功”当“应用真正可访问”、或将旧 V3 的 PASS 当本次提交实测成功。正式验证需要实际公司制品和真实客户环境。

## 6. 关键参考

- [当前提交](https://github.com/xxiaoxiong/software-validate-platform/commit/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b)
- [当前源码 CI](https://github.com/xxiaoxiong/software-validate-platform/actions/runs/51764787887)
- [V3 产品流程](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/docs/v3/PRODUCT_FLOW.md)
- [V3 支持范围](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/docs/v3/SUPPORT_MATRIX.md)
- [恢复状态实现](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/workbench/orchestrator.py#L430-L451)
- [入口探测与签发](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/workbench/orchestrator.py#L903-L930)
- [工作台状态聚合](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/frontend/src/views/TaskWorkspace.vue#L140-L176)
- [访问链接与协议实现](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/workbench/endpoints.py)
- [上传最终化](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/api/products.py#L372-L434)
- [验收索引实现](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/scripts/v3/acceptance_index.py)
- [Windows 启动构建判断](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/deploy/start.ps1#L445-L468)


### 本轮新增源码参考与标准实践资料

源码固定在本次审查 SHA（以下链接用于 Codex 核对文件和行号，以实际代码为准）：
- [完整仓库树](https://github.com/xxiaoxiong/software-validate-platform/tree/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b)、[前端路由](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/frontend/src/app/router.js#L23-L56)
- [审计写入](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/audit.py#L10-L34)、[AuditLog](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/models.py#L846-L860)、[审计查询](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/api/admin.py#L347-L385)、[现有审计页面](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/frontend/src/views/Admin.vue#L795-L828)
- [HTTP 中间件](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/main.py#L63-L80)、[结构化日志](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/observability.py#L73-L134)、[Worker 错误处理](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/worker.py#L128-L177)
- [任务事件](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/jobs/queue.py#L38-L83)、[Job 事件 API](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/api/jobs.py#L93-L124)
- [步骤日志归档索引](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/execution/runner.py#L605-L620)、[步骤日志尾部](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/api/deployment.py#L443-L463)、[已有实时输出脱敏](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/execution/live_output.py)
- [Host Agent 日志](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/agents/host-agent/main.go#L199-L219)、[Agent RPC](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/sandbox/agent_client.py#L61-L92)
- [已有权限](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/backend/app/deps.py#L14-L24)、[CI 检查脚本](https://github.com/xxiaoxiong/software-validate-platform/blob/a52c8e3c3567e57162e3ad19d47e7aa50b040d5b/scripts/ci/check.sh)

调研依据（本轮查阅的官方规范/项目说明；设计取舍、建议保留期限、具体性能门槛为本任务书建议，非来源规定）：
- [OWASP Logging Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)：安全事件、关联标识、最小必要信息、敏感字段排除、日志访问与完整性。
- [OpenTelemetry Logs Data Model](https://opentelemetry.io/docs/specs/otel/logs/data-model/) 与 [Context propagation](https://opentelemetry.io/docs/concepts/context-propagation/)：发生/观测时间、TraceId/SpanId、资源/来源、事件属性和跨组件关联；不要求强制安装 OTel 后端。
- [PostgreSQL 16 多列索引](https://www.postgresql.org/docs/16/indexes-multicolumn.html)：结合实际条件和查询计划建立索引，避免无意义的过度索引。
- [Knip 项目入口配置](https://knip.dev/guides/configuring-project-files)：文件入口与项目范围对未使用文件检测的影响。
- [Vulture](https://github.com/jendrikseipp/vulture)：Python 动态/隐式引用可能产生漏报及误报；工具检测仅作为候选。
- [Ruff unused-import](https://docs.astral.sh/ruff/rules/unused-import/) 与 [unused-variable](https://docs.astral.sh/ruff/rules/unused-variable/)：已有基础静态检查的具体能力及潜在误判边界。

审查边界：本次复核 GitHub main 最新 SHA、完整文件树、非空相关 backend/app、frontend/src 源码及已有验收记录；未对用户环境进行运行、动态引用追踪、Vulture/Knip 实际执行、密钥泄露实际攻击验证或最新 KVM E2E 重跑。所有实施任务和新增量化指标均待执行实测。若 Codex 开始时 HEAD 已更新，必须重新验证这些定位、相应任务和旧证据状态，不重复已经由同版真实证据证明完成的工作。

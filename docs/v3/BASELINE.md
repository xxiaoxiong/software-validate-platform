# V3 基线复核（T0）

- 复核时间：2026-12-23（北京时间）
- 审查基线：`main@721afb0c334166176cdf4eebea00397bb840b726`
- 工作树：初始仅有未跟踪的 V3 任务书 `docs/software-validate-platform_Codex第三轮_真实交付闭环与用户体验重构任务书_v3.0.md`，无其它未提交修改
- 复核方式：源码审阅 + 本机实际运行测试（Windows 11 + Git Bash，PostgreSQL 16 本机容器 `127.0.0.1:55432/vvp_test`，Node 22 / npm 10，Python 3.11）

## 1. 基线环境实测

| 项 | 实测结果 |
|---|---|
| 后端单元/集成测试 | `cd backend && PYTHONPATH=. VVP_TEST_DATABASE_URL=... python -m pytest -q` → **104 passed** |
| 前端类型检查 | `cd frontend && npm run typecheck` → **通过** |
| Docker | 28.3.2；本机存在历史专用栈 `vvplocal-*`（后端 8000、网关 8088/8089、PostgreSQL 55432）与 `vvpv2recovery-*` 栈 |
| 真实执行节点 | `vvp-lab` 容器运行 `vvp-host-agent-linux-amd64 -tcp 0.0.0.0:22200`，`libvirtd` 运行中；`vvplocal` 库中 `lab-node-1` 状态 ONLINE、`kvm=true`、`arch=amd64`，已登记多个 `verified=true` 的 Ubuntu 22.04/24.04 x86_64 镜像 |
| 应用独立源网关 | 基线仅 nginx 8089 `/p/<token>/` 路径预览（剥离 Cookie/Authorization、隐藏 Set-Cookie），尚无独立 origin 访问模式 |
| 浏览器自动化 | Python Playwright + Chromium 1255 已安装；V2 浏览器脚本在 `scripts/v2/` |

## 2. 源码级问题复核（A01–A13）

行号以 `721afb0` 为准；V3 实现后状态在 `PROGRESS.md` 跟踪。

| ID | 当前代码证据 | 基线判定 | V3 处理 |
|---|---|---|---|
| A01 | `Wizard.vue` L23–33 九步骤；需先到其它页面准备配方/契约 | confirmed | T1/T2：新建流程改为三块式单页，任务内就地导入/选择，候选规则与部署方案由服务端生成 |
| A02 | `Wizard.vue` L453–649 每阶段需人工点按钮；默认 TTL 4h（L70–80） | confirmed | T2：一次确认后后台编排作业串接预检→计划→沙箱→复采→传输→部署→检查；默认 TTL 提高并在界面说明 |
| A03 | `ValidationTasks.vue` L84–111 仅输入名称创建；导航将沙箱/部署/报告拆为多个一级入口 | confirmed | T1：工作台首页聚合待处理/进行中/最近完成；任务工作区七个标签在同一页完成日志/终端/文件/应用/验收/报告 |
| A04 | `models.py` L528–545 单 artifact_id/recipe_id/checklist_id；`api/validation.py` L38–40 单制品 | confirmed | T3：新增版本化 `DeliveryBundle`（多文件清单+角色+相对路径+冻结 manifest 摘要）；单制品历史只读兼容 |
| A05 | `RecipeEditor.vue` L123–181 要求手填 Guest 路径/命令/Compose；`recipe_inputs.py` L85 依赖运维目录 | confirmed | T3/T4：从交付包自动生成部署方案（Compose/脚本/命令/手工），离线依赖来自交付包或受控引用 |
| A06 | `adapters.py` L130–260 单归档 Docker、先跑 recipe_steps 再 load；`runner.py` L221–239 单文件拷贝 | confirmed | T4：交付包按相对目录整体传输；Compose 逐个加载所有镜像归档并校验镜像架构；脚本/命令/自管 Docker 不重复执行内置流程 |
| A07 | `products.py` L371–460 complete 同步解析；`analysis.py` L195–204 先 getnames 再检查上限，L683–703 截断/仅警告可疑路径 | confirmed | T3-05/T3-06：解析归档安全上限前移/流式、越界/绝对路径/符号链接/设备文件/压缩炸弹拒绝；可疑归档不可发布部署 |
| A08 | `api.js` L100–163 已有分片续传与缺片列表；`config.py` L25–32 20GiB/8MiB/24h | confirmed（已有能力保留） | T3：任务内多文件上传复用该能力，草稿持久化、阶段状态与容量估算展示 |
| A09 | `SandboxDetail.vue` L277–281 默认 18080、链接仅内存缓存；L859–889 手填端口/TTL | confirmed | T5/T6：`ApplicationEndpoint` + 服务端持久化访问会话；任务内打开应用卡一键签发新链接，刷新可重新签发 |
| A10 | `infra/nginx/workbench.conf` L63–92 路径预览剥离 Cookie/Authorization 并隐藏 Set-Cookie | confirmed | T5：保留路径模式为轻量诊断，新增 Host 路由独立 origin 应用访问网关（Cookie/Authorization 按策略透传，独立站点域） |
| A11 | `api/sandbox.py` L929–1099 终端独立会话；`models.py` 无手工安装记录 | confirmed | T4：新增 `ManualInstallationSession`，同一任务工作区终端/文件操作并记录可重放步骤，手工结果不直接签正式 |
| A12 | `AcceptancePanel.vue` L78–108 固定清单，与应用入口割裂 | confirmed | T6：验收标签页内嵌 AcceptancePanel 与应用入口卡；候选检查/清单由真实入口生成，签验门禁保留 |
| A13 | `README.md` 指向已迁移的 `docs/FINAL_DELIVERY.md` 等旧路径 | confirmed，已修复 | README 链接更新到 `docs/v3/` 与 `docs/v2/`、`docs/history/` |

## 3. 旧路由/API 兼容策略

- 保留全部旧 API 路径与字段；新增字段/接口只追加，不删除既有列；旧 `deployment_runs.artifact_id` 语义保留为“主文件”，新增 `bundle_id`/`bundle_manifest_sha256` 表达交付集合。
- 保留旧一级路由（`/wizard`、`/sandbox`、`/products`、`/reports` 等）；新增 `/projects/:projectId/validation/new` 与 `/projects/:projectId/validation/:taskId` 工作区；旧 `/wizard/:taskId` 继续可用。
- 数据库迁移 `v3_workbench` 仅新增表/可空列，`downgrade` 删除新增对象，不改动历史数据。

## 4. 未能核验的真实输入（对应任务书第 14 节）

| 输入 | 状态 |
|---|---|
| 公司真实 Docker/原生交付包 | 本机不可得，工程样例验证机制；E27/E28 BLOCKED |
| 真实客户环境画像（授权） | 仅仓库自带脱敏样例 `fixtures/environment/*`；正式客户结论 BLOCKED |
| 国产化目标 OS/物理 ARM 节点 | 本机仅有 x86_64 KVM 节点；E29 BLOCKED |
| 3 位非研发用户试用 | 无法在会话内组织真人，记录为 BLOCKED 并给出操作脚本与指标 |

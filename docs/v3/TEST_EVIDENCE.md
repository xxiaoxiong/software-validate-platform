# V3 测试证据与复现说明

证据目录：`artifacts/v3/evidence/`（本地保留、`.gitignore` 忽略，不提交截图/数据库/凭据）。
复现脚本：`scripts/v3/browser_*.py`（浏览器动作）、`scripts/v3/build_fixtures.py`（构建样例交付）、`scripts/v3/acceptance_index.py`（验收清单汇总）。脚本从环境变量读取 `VVP_V3_BASE_URL`、`VVP_V3_ADMIN_PASSWORD`、`VVP_V3_EVIDENCE_DIR` 等，不在仓库中保存密码。

## 1. 静态与自动化测试

| 检查 | 命令（工作目录） | 结果 |
|---|---|---|
| 后端基线 | `cd backend && PYTHONPATH=. VVP_TEST_DATABASE_URL=<test pg> python -m pytest -q` | 基线 **104 passed** |
| 后端 V3 后全量 | 同上 | **114 passed**（新增 `tests/test_workbench_v3.py` 10 项：草稿乐观锁与跨项目隔离、交付包清单冻结/冲突/不可变/修订/跨项目、归档穿越/绝对路径/越界符号链接/可疑归档拒绝、预检就绪与候选规则/建议入口、预检阻断（缺环境/缺交付/架构不匹配）、一次确认编排与幂等及旧任务字段兼容、手动模式无配方编排、独立站点域 Host 授权/错误 Host 拒绝/撤销、不 mock 控制面的端点分层探测、工作台聚合） |
| 后端 Lint | `ruff check backend/app backend/tests scripts`（根目录） | 无告警 |
| 前端类型检查/构建 | `cd frontend && npm run typecheck && npm run build` | 通过，`dist` 正常产出 |
| 迁移升级/降级/再升级 | 以 `vvplocal` 历史库副本 `vvp_v3_upgrade` 执行 `alembic upgrade head` → `downgrade -1` → `upgrade head` | 升级新增 4 表、旧 23 份报告与 92 个任务保留；降级移除新增对象且旧数据仍为 23 份报告；再升级成功；临时库已删除 |

## 2. 真实运行环境（隔离栈）
- 隔离 Compose 项目 `vvpv3`：控制面/网关 `http://127.0.0.1:18288`，路径预览 18289，独立应用访问 18290（`VVP_APP_ACCESS_DOMAIN=verify-apps.localhost`），PostgreSQL 55442，挂接既有执行节点网络 `vvp-local-lab`。
- 执行节点 `lab-node-v3` → `tcp://vvp-lab:22200`（真实 `libvirtd`/KVM，`kvm=true`，`relay_host=vvp-lab`）。
- 系统镜像 `ubuntu-22.04-amd64-v3`：真实经 `image.validate` 启动验证（`agent_boot` 证明，sha256 `3b788f8261b332ecda073aae2d3eed458b54a824479c045a4902bc4861932143`）。
- 模板 `ubuntu-22.04-kvm-2c4g`（id=2）：2 vCPU / 4096 MiB / 30 GiB / isolated 网络。
- 客户环境样例：`artifacts/v3/customer-jammy.json` 为平台采集器从上述模板干净 Guest 收集的真实原始报告；`fixtures/v3/environment/customer-a-ubuntu2204-docker.json` 在其基础上按"客户目标 Ubuntu 22.04 + Docker 24.0.7"建模（仅改 report_id/匿名别名与 `container.docker.*` 期望事实），用于触发真实的环境差异/复现门禁。

## 3. 真实 KVM 垂直切片结果

### 3.1 Docker 多服务交付（真实浏览器 → 后台编排 → 真实应用访问 → 验收 → 报告）
- 任务 #4 / 尝试 #2 / 沙箱 #3 / 部署运行 #1；样例交付集合 `delivery-v2.1`：**11 个文件、610,533,060 字节（约 0.57 GiB）**，含 `demo/api:2.1`、`nginx:1.27-alpine`、`postgres:16-alpine` 三个 docker save 归档、Compose 文件、`.env.example`、配置、静态前端与文档。
- 浏览器流程（`scripts/v3/browser_docker_bundle.py`）：登录 → 工作台 → 新建部署验证 → 就地导入客户报告 JSON → 普通多选 11 文件并校正相对路径/类型/角色 → 上传/解析并自动保存交付集合草稿 → 选择 Docker Compose → 预检就绪（无阻断）→ 一次确认。证据：`01-workbench.png`、`02-bundle-queue.png`、`03-bundle-uploaded.png`、`04-preflight.json`、`05-preflight.png`、`06-workspace-started.png`、`08-workspace.json`、`09-workspace-final.png`。
- 编排（任务事件 `08-workspace.json`，实际耗时 **85.0 s**：12:51:30.294→12:52:55.326 UTC，不含此前浏览器上传耗时）：
  - precheck `PASS`、plan 自动确认、沙箱真实创建并复采、`repro=DEGRADED`（客户 Docker 24.0.7 vs Guest 预装阶段缺失，非关键差异，真实接受门禁允许）、交付包逐文件传输+SHA 校验、Guest 离线安装 Docker 27.5.1、逐个 `docker load` 3 个归档、镜像架构核对、`compose --pull never --no-build up`、3 条自动检查全部 PASS（端口 8080、HTTP 200、磁盘余量）、部署后漂移 `STABLE`（Docker 版本差异属于 `expected_environment_changes`）。
  - 部署运行 #1 的安装+检查阶段耗时 36.9 s（12:52:18.114→12:52:55.064 UTC）。
- 应用访问与验收（`scripts/v3/browser_authenticated_access.py`，`access_acceptance_result.json`、截图 `10`–`15`）：
  - 打开应用获得独立站点域地址 `http://<32hex>.verify-apps.localhost:18290/`，Web 前端静态资源、`/api` 同源代理、真实 PostgreSQL 会话登录（demo）成功；登记记录 → 刷新后仍可见（数据库持久化）；注销后刷新回到登录页且 `/api/records` 返回 401。
  - Cookie 边界：应用 Cookie 仅为 `sid`（`HttpOnly=true`、`SameSite=Lax`、`domain=<32hex>.verify-apps.localhost`）；控制面 `127.0.0.1` 下无任何 Cookie。
  - 验收清单 4 项逐项记录 PASS 并签验成功；生成报告 v1 `CONDITIONAL`（真实原因：复现 DEGRADED），下载 HTML（18,609 字节，SHA-256 `7ad1a1ca008824fec17a03485570f5b5e0d19e3a901cd0dd2cc8ed5e6144a5c4`）与归档摘要一致；报告包含交付集合清单/manifest、应用入口与访问范围、人工验收等章节，无令牌/凭据。

### 3.2 原生安装脚本 + systemd
- 任务 #7 / 尝试 #3 / 沙箱 #4 / 部署运行 #2；`delivery-native-v1.0`（5 个文件、14,026 字节，自有工程样例，非公司真实产品）。
- 浏览器流程（`scripts/v3/browser_native_script.py`）：导入客户环境 → 上传 5 文件 → 选择「运行安装脚本」→ 自动建议并选中 `install.sh`（脚本排序修正后）→ root 身份、服务名 `vvp-native-demo.service`、入口 8081 → 预检就绪 → 一次确认。
- 编排耗时 **55.4 s**（12:56:55.246→12:57:50.639 UTC；部署执行 9.0 s）：7 阶段全部 SUCCEEDED；Guest 内 `install.sh` 以 root 执行：复制应用到 `/opt/vvp-native-app`、创建系统账号与 `/var/lib/vvp-native-demo`、写入并启动 systemd 服务；自动检查（端口 8081、HTTP 200、systemd active、磁盘）全部 PASS；端点探测 `REACHABLE`。证据：`22-native-preflight.json`、`24-native-workspace.json`、`25-native-workspace.png`。
- 浏览器经独立站点域打开原生应用：登录、登记记录、刷新读回、注销并刷新保持未登录；截图 `26-native-app.png`（说明：该次访问验证在清理沙箱前完成，控制台输出未另存 JSON 日志，证据为截图与随后 DELETE 清理记录）。

### 3.3 手动安装/探索
- 任务 #12 / 尝试 #6 / 沙箱（创建后清理）；真实浏览器（`scripts/v3/browser_manual_replay.py`）：复用已发布原生交付集合与环境，选择「手动安装 / 探索」→ 预检通过 → 确认后 44.6 s 停在 `WAITING_MANUAL`；编排先传输 5 个交付文件到 `/opt/vvp-app`（逐文件 SHA-256 校验）。
- 工作区真实 PTY 执行 `sudo bash /opt/vvp-app/delivery-native-v1.0/install.sh` 成功（截图 `33-manual-terminal.png` 显示命令、成功输出与健康提示）；在「应用访问」声明 8081 入口后点击「安装完成，检查当前应用」→ 复检 `VERIFIED`，端点 `REACHABLE`，Guest 复采快照生成（`manual_result.json`：`verify_state=VERIFIED`，截图 `34-manual-verified.png`）。
- 记录步骤并「生成配方草稿」→ 生成 draft 配方 #4（`state=draft`，`mode=native`，需审阅并在干净 Guest 重放）；界面明确手工结果不直接签正式（截图 `35-manual-converted.png`）。所有 `pageerror` 为空。

### 3.4 负向与修复证据（真实过程中遇到并解决）
| 现象 | 根因 | 处理与复验 |
|---|---|---|
| 尝试 #1 复现门禁 `UNVERIFIED`（任务 #1，job #3 42 s STOP） | 旧示例客户画像含旧内核与 `/var/lib/docker.fs`，同镜像 Guest 无该挂载事实 | 使用真实 Guest 采集报告生成的客户样例；尝试 #1 保留为"缺证据门禁阻断"负向证据 |
| Compose 候选契约若含 Docker 必须项，会在 Guest 离线安装 Docker 之前阻断 | 部署前 Guest 契约复核执行在建 Docker 之前 | ADR-002：Docker 要求移到预检（客户缺失即阻断）+ 适配器离线安装；真实复验 `DEGRADED→CONDITIONAL` 如实记录 |
| 连续第 4 次「打开应用」返回 502 | 每次打开都向 Host Agent 申请新 relay，触发节点 relay 上限 | ADR-004：同端点复用单个 relay 并轮换令牌；复验连续打开/下载报告均正常 |
| 第 3 台 Guest 创建失败（任务 #9 尝试 #4 job #10 立即失败） | 节点 `max_memory_mb=8192`，已有 2 台 4 GiB Guest | 记录为真实容量拒绝证据；删除已取证沙箱后重跑成功 |
| 手工模式终端 `No such file or directory` | 手工分支原先未传输交付文件 | ADR-005：先 SFTP 交付集合到 `/opt/vvp-app` 并校验；复验真实 PTY 安装成功 |
| 手工预检首次返回 `deploy_mode_missing` | 前端初始化对空草稿自动预检与用户点击响应竞态 | 初始化仅对非空草稿自动预检；复验正常 |
| 默认脚本建议选了 `app/app.py` | 脚本候选仅按路径排序 | 按 `install/setup/deploy` 优先排序（前后端一致）；复验默认选中 `install.sh` |
| 沙箱创建后页面不自动刷新新端点 | 编排任务尚未写入尝试 jobs 导致初始 `shouldPoll=false` | 入队后立即把编排任务关联到尝试；工作台/工作区初始即轮询到完成 |

### 3.5 清理
- 实测后通过 API `DELETE` 清理全部 5 个 V3 沙箱（状态 `DELETED`），`vvp-lab` 节点 `virsh list --all` 无遗留域；已撤销的预览 relay 在删除沙箱时回收；临时迁移测试库 `vvp_v3_upgrade` 已删除。隔离栈 `vvpv3` 保留在本机供检查（其卷与 `artifacts/v3/` 均被 `.gitignore` 忽略）。

## 4. 未完成/无法在会话内完成的证据
- 1 GiB / 5 GiB 有效大包门禁、故障注入（传输中断/ENOSPC/慢启动/WS/100 MiB 上传）、命令模式与脚本自管 Docker 的真实 Guest E2E、Worker 强杀恢复演练、多尺寸/真人可用性：未完成，相关 E 项标 IN_PROGRESS。
- 公司真实交付包/客户真实画像/国产化实机：无授权输入，E27–E29 BLOCKED。

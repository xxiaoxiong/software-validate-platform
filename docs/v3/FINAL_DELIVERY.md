# V3 最终交付报告

## 1. 本轮结论（按证据，不冒称）
- **G1（交付工作台可用）**：**IN_PROGRESS（仅剩 E19 外部客户端）**。E01–E18、E20–E24 共 23 项已在真实 KVM 隔离栈按工程样例通过；G1 适用项中仅 E19 第二台物理电脑/另一网络环境未实测（本机第二浏览器上下文、分层探测与重签已通过）。
- **G2（真实交付试点候选）**：**IN_PROGRESS**。有效 5GiB Docker 多容器包与 5GiB 原生包、自管 Docker 脚本、手动转配方重放、真实登录/写入/刷新/注销、独立源 WS/SSE/120MiB 上传、失败保留现场、慢启动等待/重检、大包传输取消/重试、Guest 磁盘写满分层诊断、Worker 崩溃不重放、TTL 保护/续期、4 Guest 与双 5GiB 大包混合并存、容量拒绝均已真实通过；仍缺 E19 第二客户端、E25 真人试用、E26 离线从零部署回滚、E30 完整安全审计。
- **G3（正式客户业务发布）**：**BLOCKED**。未提供公司真实交付包、授权客户真实画像、国产化 OS/物理 ARM 节点；未用替代样例冒充正式结论。
- 验收索引统计：`PASS 23 / IN_PROGRESS 3 / BLOCKED 4`（`python scripts/v3/acceptance_index.py` 退出码 2，不隐藏未完成项）。

## 2. 真实运行结果摘要（2026-12-23，隔离栈 vvpv3 + 真实 KVM 节点 vvp-lab）
| 切片 | 结果 | 关键数据 |
|---|---|---|
| Docker 5GiB 三服务（task #28，bundle #13） | 全链路通过 | 16 文件 5,979,270,808 字节（5.569GiB）；上传 90.5s（JS 堆峰值约 11.6MiB 以内）；确认后编排 140.4s；应用真实读取 5GiB 资料库（5 文件合并 SHA）；三检查 PASS；独立源登录/记录/刷新/注销 401；签验后报告 `CONDITIONAL` SHA 与归档一致 |
| Docker 1GiB 上传（task #27） | 通过 | 12 文件 1,113,878,168 字节（1.037GiB），上传 18.3s，JS 堆峰值 9.4MiB，逐文件 SHA 与本地 manifest 一致 |
| 原生 1GiB（task #51） | 全链路通过 | 6 文件 1,073,757,677 字节；上传 16.1s；部署 65.6s；`--non-interactive`/cwd=config/root/systemd；资料库 1.000GiB SHA 与宿主一致；登录/记录/刷新/注销 401 |
| 原生 5GiB（task #52） | 全链路通过 | 10 文件 5,368,724,973 字节；上传 72.5s；部署 110.9s；Guest `/opt/vvp-app` 5.1G；资料库 5.000GiB 合并 SHA 与宿主一致；systemd active、4/4 检查 PASS |
| 自管 Docker 脚本（task #21） | 全链路通过 | 平台仅 `ensure_docker` 安装运行时；无平台 load/compose-up 步骤；脚本自己加载 3 镜像并启动；真实登录/记录通过 |
| 手动探索 → commands 配方重放（任务 #12/#19） | 通过 | 交付文件预传输+PTY 安装+复检 VERIFIED；配方 #4 发布；干净 Guest 复用配方 56.5s SUCCEEDED，不新建配方 |
| 失败安装（任务 #23/#26/#64/#65） | 通过（明确失败） | exit 42 缺依赖、超时转 exit 124、真实端口冲突 `Address already in use` exit 1、配置缺失 `cannot stat config/app.yaml` exit 1；失败步骤日志/提示/现场保留 |
| 慢启动与重检（任务 #56/#18） | 通过 | 端口/HTTP 各 4 次尝试、9.82s 就绪（总时限 60s）、5s 观察复查 PASS；停止→CHECKS_FAILED→恢复→重跑检查 SUCCEEDED 不重装 |
| Guest 磁盘写满（task #72） | 通过（分层诊断） | fallocate 填满根盘至 100%（剩 179MB）→ 5GiB 传输 part-001 写入前拒绝 `INSUFFICIENT_GUEST_SPACE`（步骤 FAILED/exit 1），部署 FAILED/checks/endpoints SKIPPED，无临时文件/半成品，小文件保留；清理后 DELETED/domains 0 |
| 大包传输取消与重试（task #70/#71） | 通过 | 5GiB 原生传输中（Guest 临时文件 69,959,680 字节）取消 → job/部署运行/阶段 CANCELLED、Guest 暂存清理、原包 10 文件 SHA 完整；删除后同包重试 92.7s SUCCEEDED（5×1GiB 文件级重传校验、4/4 检查 PASS）；UI 焦点卡“传输与部署：已取消”+新建尝试入口 |
| 独立源访问与撤销（任务 #18/#29 等） | 通过 | 成员移除旧链 403/重签 404；轮换旧 403/新 200；撤销 403；60s 过期 403/重签 200；停止后 403/重签 409；120MiB 上传下载 1.36s SHA 一致；SSE 3 事件；WS hello/echo |
| 断点续传/多标签（task #61） | 通过 | 480MiB 上传 10% 关页重登；跳过 6/60 片（仅 PUT 54 片）SHA 一致；项目 1/2 草稿隔离 |
| 工作台/目录首次导入（E01/E02/E03） | 通过 | 空项目未就绪→准备真实镜像 probe+模板→刷新不整页刷新即就绪；历史复验 3 次动作；目录导入 7 次动作/3 输入面板真实部署 85.3s |
| 幂等/Worker 崩溃（task #35） | 通过 | 同 key 200/200 同 attempt；不同 key 409；停 Worker 65s 租约回收 NEEDS_MANUAL_RECOVERY；resume 不重放、ID 不变、域 1 → 清理后 0 |
| TTL/配额/混合大包（E23/E24） | 通过 | active_work +1h、pending_acceptance +24h、显式续期 12h；签验后到期真实 DELETED 清域；4×1c2g 峰值域 4 + 第 5 台 CAPACITY_EXCEEDED；Docker 5GiB+原生 5GiB 两 Guest 并存峰值域 2、244s 双成功；清理 active 0/domains 0 |
| 历史报告/迁移 | 通过 | 报告 v5 FAILED/v6 INCOMPLETE/5GiB v1 CONDITIONAL 历史可查；历史库副本升级/降级/再升级保留 23 报告/92 任务 |

证据与复现命令见 `TEST_EVIDENCE.md`、`SUPPORT_MATRIX.md` 与本地 `artifacts/v3/evidence/`（gitignore）。

## 3. 关键交付物
- 后端：`app/workbench/*`（bundles/planning/endpoints/manual/orchestrator/drafts）、`api/workbench.py`/`api/validation.py`/`api/sandbox.py`/`api/admin.py`/`api/deployment.py`、`execution/adapters.py`+`runner.py`+`checks.py`（健康等待/观察窗口、超时 exit124、自管 Docker）、`product/analysis.py` 归档安全、`reports/render.py` 布包/端点/访问范围、迁移 `c3d4e5f6a7b8`、`sandbox/service.py` TTL 保护/显式续期、独立源实时角色校验。
- 前端：`Workbench.vue`、`NewValidation.vue`（目录导入推断修复、配方复用下拉、草稿自动保存）、`TaskWorkspace.vue`（应用入口卡/分层探测/续期按钮）、导航/路由分组、`api.js`；旧 `/wizard` 等保留。
- 测试：`backend/tests/test_workbench_v3.py` 18 项；全量 **122 passed**；ruff 通过；前端 typecheck/build 通过；迁移升降级验证。
- 样例与脚本：`fixtures/v3/{docker,native,docker-script,native-fail,environment}`（5GiB 数据由构建脚本生成不入库）；`scripts/v3/build_fixtures.py`（`--with-large`/`--native-large`）、`scripts/v3/browser_*.py`（含 directory_import/large_native/health_wait）、`scripts/v3/acceptance_index.py`。
- 文档：`docs/v3/{BASELINE,PRODUCT_FLOW,ARCHITECTURE,ADR(001–018),USER_GUIDE,DEPLOY,TEST_EVIDENCE,SUPPORT_MATRIX,PROGRESS,ACCEPTANCE.json,FINAL_DELIVERY,TASKBOOK}.md`；README 链接已修复。

## 4. 如何自查
1. 本地隔离栈保留在 `http://127.0.0.1:18288/`（管理员凭据在本地忽略 `artifacts/v3/stack.env`，不入库），应用访问 `http://<token>.verify-apps.localhost:18290/`；工作台项目「V3交付验证」保留任务 #4（Docker 小样）、#28（5GiB Docker）、#51/#52（原生 1G/5G）、#19（配方重放）、#21（自管脚本）、#56（慢启动）、#64/#65（失败样例）、#18（撤销/重检）等历史与报告。
2. 其他环境按 `DEPLOY.md` 配置、`USER_GUIDE.md` 操作；样例构建 `python scripts/v3/build_fixtures.py --with-large --native-large`（约 11GiB 本地磁盘，镜像/数据不入 Git）。
3. 运行 `python scripts/v3/acceptance_index.py` 查看逐项状态与退出码（当前 2，不隐藏未完成/BLOCKED 项）。
4. 本轮清理核验：41 条沙箱记录 active=0、virsh 无域、active preview=0、active job=0。

## 5. 遗留与建议（按责任角色）
- 可用性/产品：E25 需要 3 位非研发真人试用与系统 3 尺寸/125% 走查（无法在会话内组织）；E19 需要第二台物理电脑/另一网络环境实测。
- 发布运维：E26 在干净 Linux/Windows 离线介质上按 `DEPLOY.md` 从零部署 + 回滚演练（迁移升降级已验）；将单 Worker 扩展为可配置多 Worker 以支持真正同时段并行安装（当前多 Guest 并存与容量受测，但编排串行）。
- 安全：E30 完整安全审计/渗透/依赖漏洞扫描；可顺手将沙箱删除后历史 endpoint `access_state` 回写为 revoked（当前授权已按沙箱状态拒绝）。
- 正式验收：提供公司真实 Docker/原生交付包、授权客户真实画像与国产化/ARM 环境后，才能推进 E27–E29 与 G3；当前保持 BLOCKED。

# 动效与交互体验深度升级 — 结项交付报告

- 源任务书：`docs/software-validate-platform_Trae动效与交互体验深度升级任务书.md`（全程未修改，`git diff` 为空；`docs/v3/TASKBOOK.md` blob 恒为 `bb8f5eb22f700735053b3cbbad51b9302c58661a`）。
- 报告生成时仓库状态：`HEAD=785a21f1e2dfaf084e37d83d4d15f448dc68385d`，`dirty_tree=true`。本地聚焦提交序列含基线指针修复 `e5c44873`、主实现 `d38c3cd9`、验收与规格提交、以及审计补测后的聚焦提交（具体哈希以 `git log` 为准；PASS 均有实测命令输出、结果 JSON 与哈希清单佐证）。
- 证据 SHA256 总清单：`artifacts/motion/evidence-sha256.json`（含全部 manifest、V01–V24 结果 JSON、前后录屏 WebM、性能摘要与 `.cpuprofile` 的 SHA256）。
- 独立测试栈：`vvpv4`（网关 `http://127.0.0.1:19288` bind-mount `artifacts/v4/dist-serve`、后端容器 `vvpv4-backend-1`、Worker `vvpv4-worker-1`、真实 PostgreSQL `vvpv4-postgres-1`、KVM 执行节点容器 `vvp-lab-v4` `ONLINE` 且 `kvm_available=true`）。全程未覆盖运行栈挂载的 `frontend/dist`，所有构建与 CI 均输出到隔离目录。

## 1. 八项交付物逐条对照（任务书 §6，第 433–442 行共 8 项）

1. **在当前项目上的可运行代码改造**（已交付并本地提交）：
   - 前端业务代码、`MotionProgress`/`StatusBadge`/`ConfirmDialog`/`StatePanel`/`Skeleton` 等共享原语、`motion.css`/`tokens.css` 与领域 composable/模块均已落地并通过 `typecheck`、`lint`、`Vitest` 与隔离生产构建（`vite build`）；`vvpv4` 网关正在实际提供改造后产物（`deploy/check_frontend_stamp.py verify` 校验 `fresh=true`）。
   - 严格遵守约束：Vue 3 + Vite + TS/JS 原技术栈不变；`frontend/package.json` **零 diff**（未引入任何动画框架或新依赖）；`backend/app` 与 `backend/migrations` **零 diff**（未改后端状态机、协议、健康检查、审计与签验语义、无 DB 迁移）；用户 `.gitignore` 未提交改动全程保留不提交；仅本地提交、未推送远端、未改写历史。
2. **状态变化审查台账**（已交付：[motion-inventory.md](motion-inventory.md)）：
   - 覆盖 14 个页面区域（登录/会话恢复/登出/401、壳与导航、主题、验证工作台、环境画像/快照、软件制品/上传、三步新建验证、任务工作区 11 标签、沙箱与终端、部署与检查、兼容性矩阵、报告、日志与诊断中心、系统管理、应用授权跳转）；枚举 28 处原生 `<dialog>` + 自定义弹层/抽屉/菜单、`v-if/v-show`、8 处原生 `<progress>` + 3 处自定义 div 进度、图表、骨架、DOM/scroll/resize、SSE/WS/AbortController/定时器与 96 行硬编码颜色。
   - 第 4 节按 **20 类状态变化**给出「触发→前后状态→用户意图→源码→问题→策略→优先级→测试证据」决策表，每条明确标注保留/优化/移除/**刻意不动**及理由（为何刻意不动见下方「必答六问 Q2」）。F01–F14 逐条核验并纠正原评估（如 F07 基线 Loader 根本不转、F06 比原评估多出 3 处 div 进度及 finalize 满格假 100%）。
3. **统一动效与交互设计规范**（已纳入 specs 并登记：[motion-spec.md](motion-spec.md)）：
   - 已在 `specs/features/V4/spec.md` §5 登记索引，供未来 AI 直接检索。规范包含 token 表（时长/曲线/位移/透明度/层级 z-index）、各变化类别使用原则、属性白名单（transform/opacity 优先）、禁止事项（`transition:all`、永久 `will-change`、业务等待动画、数字假滚动、千行 TransitionGroup、为动效延迟权限/取消/敏感清理）、深浅/高对比主题、reduced-motion、性能门槛及 **§7 例外白名单流程**。
4. **测试与可复现命令**（全部在本机实际执行过；构建类命令显式指定隔离 `--outDir`）：
   - 仓库官方门禁与静态检查（PowerShell 5 实测通过；测试库名必须匹配 `^vvp_test(_[a-z0-9]+)?$`，测试后 DROP）：

```powershell
# 官方一键 CI（ruff + pytest + Go vet/test + typecheck + lint + Vitest + build + 治理 + 防篡改 + OpenAPI 漂移检查）
powershell -ExecutionPolicy Bypass -File scripts/ci/check.ps1 -OutDir D:\<仓库绝对路径>\artifacts\ci-dist -SkipNpmCi -DatabaseUrl postgresql+psycopg://<user>:<pass>@127.0.0.1:55443/vvp_test_motionci
# 前端标准四项（build 显式隔离输出，绝不覆盖挂载中的 frontend/dist）
npm --prefix frontend run typecheck
npm --prefix frontend run lint
npm --prefix frontend run test:unit
npm --prefix frontend run build -- --outDir D:\<仓库绝对路径>\artifacts\fe-dist-check --emptyOutDir
git diff --check
python -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts
python scripts/ci/governance_scan.py --check
python scripts/ci/capture_baseline.py self-test
python scripts/dev/generate_openapi_types.py --check
# 诊断包离线校验（V12 已实测 exit 0）
python scripts/ci/verify_diagnostic_export.py <诊断导出 zip 路径>
# 前端构建指纹校验（核验运行栈挂载 dist 与当前源码一致）
python deploy/check_frontend_stamp.py verify --root . --dist-dir D:\<仓库绝对路径>\artifacts\v4\dist-serve
```

   - 本专项新增浏览器/性能/录屏/真实 KVM 测试命令（同源代理与基准脚本用法）：

```powershell
# 1) 启动同源静态+反代+持续 SSE 代理（分别指向基线保存构建 artifacts/motion/dist-baseline-preserved 与改造后构建 artifacts/v4/dist-serve）
python scripts/e2e/motion_static_proxy.py --port 19311 --dist D:\...\artifacts\motion\dist-baseline-preserved --upstream http://127.0.0.1:19288 --stream-rate 200
python scripts/e2e/motion_static_proxy.py --port 19312 --dist D:\...\artifacts\v4\dist-serve --upstream http://127.0.0.1:19288 --stream-rate 200
# 2) 改造前后同脚本 A/B 性能基准（脚本 SHA256 保持 253df0724e1a52a129db074ae398275cd6c1cfcb20afc4daff0ca7bfa56fefa3）
python scripts/e2e/motion_perf.py --label baseline --out-root artifacts/motion/perf/baseline --base-url http://127.0.0.1:19311 --scenarios static_interaction,route_switching,dialog_100x,progress_stream,list_600,list_2000,live_logs,workbench_dwell
python scripts/e2e/motion_perf.py --label after --out-root artifacts/motion/perf/after --base-url http://127.0.0.1:19312 --scenarios static_interaction,route_switching,dialog_100x,progress_stream,list_600,list_2000,live_logs,workbench_dwell
# 3) E03 未达参考门槛场景 CPU trace（.cpuprofile）+ LongTask/CLS 归因与全指标汇总
python scripts/e2e/motion_perf_trace.py
# 4) 真实 KVM PTY 基准与前后录屏/视觉证据（需 RUNNING 沙箱参数）
python scripts/e2e/motion_terminal_pty.py --help
python scripts/e2e/motion_visual_evidence.py --help
# 5) V01–V22 浏览器验收 + Edge/Chrome 跨浏览器（支持 --only V04,V14 增量重跑自动合并结果，--skip-cross-browser 跳过跨浏览器）
python scripts/e2e/motion_acceptance_browser.py --out-dir artifacts/motion/acceptance/browser --base-url http://127.0.0.1:19288
python scripts/e2e/motion_acceptance_browser.py --only V04 --skip-cross-browser
# 6) 扩展门禁与真实路径（v21/v13/v12/v23/v24/cleanup）
python scripts/e2e/motion_kvm_and_gates.py --stages v21,v13
python scripts/e2e/motion_kvm_and_gates.py --stages v12
python scripts/e2e/motion_kvm_and_gates.py --stages v23
python scripts/e2e/motion_kvm_and_gates.py --stages v24
# 7) 严格审计补测：V09 4.3GiB 限速/暂停/断网恢复续传/错误哈希（产出真实字节子项 PASS manifest + V09 BLOCKED manifest），
#    V11 真实 KVM 失败/取消/超时/UI 与修复重试/健康入口失败与手工 PTY 恢复
python scripts/e2e/motion_supplemental_real.py --stages v09
python scripts/e2e/motion_supplemental_real.py --stages v11
python scripts/e2e/motion_supplemental_real.py --stages cleanup
# 8) 汇总重生成 motion-acceptance.md / motion-tasks.md / 本报告 / evidence-sha256.json（自动校验全部 manifest schema）
python scripts/e2e/motion_merge_results.py
```

   - 新增测试文件位置（均不进入生产路由与发行包）：Vitest 单测位于 `frontend/src/app/{progressModel,statusMap,motion-theme,request-scope,overlay-stack,motion-governance}.spec.ts`、`components/ui/{MotionProgress,ConfirmDialog,LogViewerDialog}.spec.ts` 等；E2E/性能脚本位于 `scripts/e2e/motion_*.py`。基线 Vitest 为 13 文件 52 测试，改造后为 **23 文件 97 测试全部 PASS**（既有三步流程、草稿冲突、路由、工作区、诊断、上传 finalize 测试原样保留且全过）。
5. **改造前后证据**（代表性真实页面视觉对照、真实操作录屏、同条件性能对比及环境说明）：
   - **环境与测量条件（A02 / E03 同条件说明）**：
     - OS/硬件：Windows-10-10.0.26200-SP0，CPU `Intel(R) Core(TM) Ultra 7 265K`（20 逻辑处理器），物理内存约 47.7 GiB；Node `v22.23.1`；Chromium Headless `159.0.8154.6`（UA `Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/159.0.8154.6 Safari/537.36`）。
     - GPU/合成：WebGL 渲染器 `ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)`（Playwright headless 使用 SwiftShader 软件光栅/合成，**基线与改造后完全相同**；不对硬件 GPU 桌面合成帧率作外推，报告不宣称「所有机器稳定满帧」）。
     - 窗口/缩放/网络：性能窗口固定 `1440×900 DPR 1`（60Hz 帧预算 16.67ms）；视觉响应式另测 `390/768/1366/1440/1920px` 与 `DPR 1.25/1.5`（对应 125%/150% 缩放）及短高度窗；网络为本机回环，A/B 两侧均经同一 `motion_static_proxy.py --stream-rate 200` 提供 SSE 负载与非夹具 API 透传真实后端。
   - **视觉对照与录屏**：见本报告 §8（4 组前后同名 WebM 录屏与同名截图，另含浅/深/跟随系统、高对比、移动抽屉、finalize 进度、行菜单与零值柱图对照截图）。
   - **同条件性能对比与 trace**：见本报告 §7（同脚本哈希 A/B 表、全 E03 指标表、`.cpuprofile` 与瓶颈归因报告、终端真实 KVM PTY 对比）。
6. **清理记录**（删除的重复 CSS/动画/旧实现，及引用/回归核查依据）：

| 删除/替换项 | 原位置 | 引用与安全性核查依据 | 替换后实现与回归验证 |
|---|---|---|---|
| 重复局部 `@keyframes spin` ×2 与局部 `.spin` | `DeliveryStep.vue:709`、`DeployConfirmStep.vue:507` | 台账 F07 确认仅这两处定义局部旋转，而 `StatusBadge`/`StatePanel` 的 Loader 反而未挂旋转类（基线静止） | 全站唯一 `motion.css` 中 `@keyframes motion-spin` 与 `.motion-spin`（当前全源码 CSS `.vue`/`.css` 的 `@keyframes` 仅 `motion.css` 6 个；`@keyframes spin` 计数 0）；`motion-governance.spec.ts` 强制「所有 keyframes 被引用、无死 keyframes」 |
| `@keyframes v4-skeleton-shimmer` + 骨架 `background-size:200%` 无限背景位移规则 + 仅针对骨架的局部 reduced-motion 媒体查询 | `styles/v4-system.css:88–108`、`Skeleton.vue` 多行动画类 | 被静态骨架方案替换；局部媒体查询被 `motion.css` 全局 reduced-motion 覆盖取代 | 静态骨架色块保留占位几何，无持续重绘；`v4-skeleton-shimmer` 在 CSS 中计数 0（治理测试显式断言 `motionCss` 不含该字符串），V15/V17 PASS |
| `.validation-phases` 死选择器分支（混入 `.section-nav` 选择器组中的死分支） | `styles/workflow.css` | 全仓 Grep `validation-phases` 无任何 `.vue`/`.ts` 模板引用，当前计数 **0** | 已删除该分支；保留仍在用的 `.section-nav` 样式并去字重跳变，V01/V05 PASS |
| `.task-context` 大部分死 CSS（`dl`、`dl > div`、`dt` 等） | `styles/workflow.css` | 全仓 `task-context` 模板引用为 0（基线即无模板引用） | 已删除主要死规则；审查复扫发现尚余 1 行 `.task-context dd { margin: 0; }` 历史孤儿规则（当前源码计数仅 CSS 自身 1 处），已在遗留清单如实注明，不影响任何渲染 |
| 未引用变量 `--v4-border`、`--v4-shadow-md` | `styles/v4-system.css:12,14` | Grep 确认无 `var(--v4-border)` / `var(--v4-shadow-md)` 消费方 | 已删除未用变量；`--v4-shadow-sm` 有使用故保留 |
| `.job-summary progress`、`.wb-progress` 等旧进度样式 | `styles/workflow.css`、`Workbench.vue` 样式 | `.job-summary progress` 与 `.wb-progress` 当前源码计数均 **0**（`.wb-progress` 原为 `width` 插值且在空进度时拼出 `'undefined%'`） | 删除死进度样式；工作台/导出/上传等进度统一复用 `MotionProgress`（视觉 `scaleX` transform），原业务组件分散 `<progress>` 收敛为 `MotionProgress.vue` 内唯一 1 处原生 `<progress>`（其余源码 `<progress` 命中均为治理测试字符串与注释） |
| 自定义 div 遮罩 `.log-modal-backdrop`/`.log-modal` 模拟 dialog（`role=dialog aria-modal`） | `LogViewerDialog.vue` | 改为原生 `<dialog>` 后旧遮罩 div 结构不再存在，当前源码 `log-modal` 计数 **0** | 原生 `showModal()/close()` top layer、Esc 与焦点圈定原生语义；`::backdrop` 统一共享 token；V04/V14 与 `LogViewerDialog.spec.ts` PASS |
| 6 处选中态字重跳变（`font-weight:650` ×5 处、`680` ×1 处及基值不一致） | `workflow.css`、`workspace.css`、`DiagnosticsCenter.vue`、`Workbench.vue`、`Deployments.vue`、`shell.css` | 字重改变导致文字宽度变化挤压相邻标签（任务书 F10/C01 明确禁字重跳动） | 选中/未选中固定同一字重（600/560），改用下边框色 + 背景色 + 文字色过渡；V05/V16 几何稳定断言 PASS |
| 删除范围与依赖说明 | — | `frontend/package.json` 零 diff、未删除任何 `.vue` 组件文件 | **0 个 npm 依赖卸载**（本方案未引入任何动画库，不存在待卸载依赖）；未删组件文件避免误删路由/条件/角色分支（台账 M 组与 F 组原则）。范围内剩余历史 V3 死 CSS（如 `.validation-steps`、`.readiness-*` 等基线即零引用且与在用选择器共用的规则）遵循 D03「范围限已证实无引用或被替换的代码」未越界批量删 |

7. **按 V01–V24 逐项验收记录**（已交付：[motion-acceptance.md](motion-acceptance.md)）：
   - 每个验收项均记录实际测试环境、输入条件、测试步骤、逐条关键断言实测值、PASS/FAIL/BLOCKED、截图/日志/trace/结果 JSON/manifest 路径、相关源码与测试文件路径及限制。
   - **实际用户环境限制**：本机为 Windows 11 + Chrome/Edge/Chromium 环境（内网 Windows 浏览器使用者的主要内核）；未安装 Firefox、无 Safari/国产旧内核浏览器实机；无 3 位非研发真人可组织；未提供公司商业专有授权包/真实客户环境画像。所有未满足外部前置的场景均显式标 BLOCKED 并附补测步骤（见 §9、§10）。
8. **遗留风险及回退说明**：
   - **已验收 vs 尚未验收边界（不隐瞒、不伪造）** 详见 §10 表：商业授权包本体/客户专有制品（V09 BLOCKED）、3 位非研发真人（V24 BLOCKED）、Firefox 及非 Chromium 内核浏览器（未测）、10GB 级制品与 4.3GiB 上传中关闭整个浏览器进程再打开的实机续传（未做该实机项，协议层 `FINALIZING`/`UPLOADING` 会话关联已有 `uploadFinalize.spec.ts` 单测覆盖）、纯 `deploy_mode='manual'` 后端手工安装会话状态机全链（UI 标签已测、真实 PTY 手工命令已测，manual-sessions 编排全链未跑）、长期日志过期（`EXPIRED`）实机等待、非标准外部 CA 复杂 HTTPS 拓扑未组织实测。
   - **回退方案（具体、可执行、低风险）**：
     1. **零数据库/零后端回滚负担**：已核验 `git diff --name-only eb495ca..HEAD -- backend/app backend/migrations` 输出为空——本专项不改任何后端表结构、迁移、状态机与协议，回退**无需 Alembic downgrade、无数据丢失或破坏审计哈希链风险**；`audit_logs` 与已签报告/快照保持原样不可变。
     2. **前端代码与样式回退**：在独立分支执行 `git revert --no-edit d38c3cd9`（以及后续审计提交中修改前端源码的提交；可用 `git log --oneline -- frontend/src` 确认完整清单），随后 `npm --prefix frontend run build -- --outDir D:\...\artifacts\rollback-dist --emptyOutDir`，再按项目规范由 `deploy/check_frontend_stamp.py write-stamp --dist-dir <目录>` 写入指纹并安全替换运行栈挂载目录，执行 `deploy/check_frontend_stamp.py verify` 确认一致（绝不手工半覆盖运行目录）。也可直接在新提交中还原 `frontend/` 到基线：`git checkout eb495ca -- frontend/src frontend/index.html` 后按仓库规范重新构建发布。
     3. **浏览器本地状态兼容**：主题偏好仅存于用户浏览器 `localStorage('vvp-theme')`（值 `light/dark/system`）。回退到无深色规则的基线 CSS 后，残留的 `data-theme` 属性没有对应 CSS 选择器，页面自动回到浅色 `:root` 默认外观；用户也可手动执行 `localStorage.removeItem('vvp-theme')` 彻底清理。上传续传 `localStorage` 键（`vvp-upload-v2:…`）与分片协议本轮**未改键名与格式**（`api.js` 仅改进度回调与超时回退），回退前后在飞上传会话兼容。
     4. **治理指针修复提交（`e5c44873`）建议保留**：该提交仅恢复 `eb495ca` 之前原有的 CG08 短指针文件路径、登记归档副本断链的 CG12 到期例外并让脚本兼容查找 `docs/history/`。**若单独回退该提交会重新引入基线 `eb495ca` 原有的 pytest 1 项 FAIL 与治理断链**，因此回退前端动效时应让它独立保留。
     5. **回退后验证**：执行 `npm --prefix frontend run typecheck` / `lint` / `test:unit` / 隔离目录 `build`，以及独立一次性测试库上的 `scripts/ci/check.ps1` 与 `python scripts/ci/governance_scan.py --check`，确认回到基线后测试与治理门禁复绿（基线已知预存项仅指未含 `e5c4487` 修复的情形）。
   - **行为兼容性说明（D03 明确要求）**：
     - **路由与深链**：`frontend/src/router.js` 零 diff（`git diff eb495ca..HEAD -- frontend/src/router.js` 为空）——全部既有路由、旧入口 redirect、书签深链与 query 语义保持不变，`router.spec.ts` 与 V01 深链/兼容跳转实测通过。
     - **组件对外契约**：`ConfirmDialog` 原有 `message/title/confirmLabel` 与 `answer` emit 保留，新增 `open/seq` 为可选 prop（默认 `undefined/0` 时走原 `v-if + @answer` 分支，父组件无需同步改造）；`StatusBadge` 原有 `status/label` props 不变；`MotionProgress` 替代原裸 `<progress>` 处同时保留原生 `<progress>` 无障碍 `value/max`（不定态用原生缺省 `value` 表达）。`LogViewerDialog` 对外 props/`close` 事件语义不变，仅内部由自定义 div 遮罩改为原生 `<dialog>` 并补齐 `abort()` 清理。
     - **API 与后端契约**：所有 HTTP/SSE/WebSocket 接口路径、请求体、状态码与后端状态枚举解释均未改（后端代码零改动）；`api.js` 仅做超时/取消信号回退兼容（`AbortSignal.any/timeout` 缺失时回退）与既有进度回调信息补充，不改变请求 URL/方法/载荷。
     - **持久化与本地偏好**：默认主题仍为浅色（无 `vvp-theme` 键的老用户打开页面视觉不变）；草稿 `draft_revision` 冲突处理与本地保存 key 不变；上传会话 `localStorage` 续传键 `vvp-upload-v2:*` 未改格式。
     - **权限与角色**：`canEdit`/`canAccept`/管理员分区判断未放宽（未以动效为由放宽任何权限），V22 与 V4 后端权限测试全部验证。

## 2. 基线核验发现、关键纠偏与自我审计修复闭环

- **F07 比原评估更严重**：基线全局 CSS **没有任何旋转动画**，`StatusBadge` 的 `Loader` 与 `StatePanel` 的 `LoaderCircle` 根本不转；`ONLINE` 错误复用 `Loader`；`QUEUED` 用 `CirclePause`；`WAITING_MANUAL/COMPLETED/PENDING/DELETING/CREATED` 回退英文裸码。改造后全部由 `statusMap.ts` 统一映射，仅 `busy=true` 旋转 `.motion-spin`。
- **上传 finalize 语义实证**：基线 `Products.vue` 的 `transferPhases` 缺 `finalize` 键，服务端校验阶段 `<strong>` 为空字符串且进度条满格 `16777216/16777216`（100%）；`api.js` 计算的校验参考进度未被使用。改造后显示「服务端校验与分析」+ 不定进度条（原生 `position=-1`）+ 字节已传完说明与子阶段参考进度。
- **基线 `eb495ca` 预存仓库失败**：用户提交 `eb495ca` 移动 CG08 指针文件到 `docs/history/` 导致 `test_v3_history_untouched_and_acceptance_exit_code_and_dedup_pointer` FileNotFoundError（基线 pytest 1 FAIL / 266 PASS）及 9+1 处断链。本专项在不改 V3 原文前提下恢复原 `docs/` 短指针、登记 CG12 到期例外、工具路径增加 `docs/history/` 回退查找，治理门禁与测试复绿。
- **其他基线实测缺陷**：`SummaryCharts` 零值画 4px/4% 假柱（实测 `[4,52,4]`）；390px 诊断页横向溢出 **313px**；沙箱行菜单展开撑高行 **92px** 下推列表；点击外部不关账号菜单；新建项目弹窗 Esc 关闭后焦点掉 `<body>`（100 次开关后回焦到触发 summary 的比例基线实测仅 **2%**）；`EventDetailDrawer` 与 `LogViewerDialog` Esc 互相穿透，日志弹窗关闭不 abort 导致敏感内容迟到回写内存；实时日志「暂停显示」期间永久丢行；终端每次 `ResizeObserver` 无条件发 WS resize。
- **严格完成度审计中的自我纠偏（本轮审计真实发生并已闭环）**：
  1. 审计发现早期 V09 虽注明用的是合成字节负载却在状态栏标了 PASS，且漏测限速与断网恢复。处理：先补齐 4.3GiB 真实限速、暂停、断网 5s 触发 `role=alert` 告警、恢复网络点「重试上传」复用同一服务端会话续传等实测，再严格按 AGENTS §6 与任务书 E04 第358行把 V09 整项改为 **BLOCKED**（公司商业授权包缺失），子项断言 PASS 单独透明列出。
  2. 审计发现早期 V11 标 PASS 但只开了「新建尝试」对话框按 Esc 关掉，并未真正执行重试，也未测超时和健康/入口失败。处理：在真实 KVM 补齐命令超时（`timeout_seconds=20` 对 `sleep 90`）、UI 对话框真实提交新建尝试跑完干净 Guest 重放、修复命令新尝试跑到 SUCCEEDED 且跨多个轮询周期验证旧失败卡片不回写、8081/8080 端口错配制造健康与入口失败并在真实 xterm PTY 手工键入命令恢复后经 UI 重检/重探测回到 SUCCEEDED 和真实 origin 访问，全部通过后才标 V11 PASS。
  3. 审计发现早期 `cleanup_all` 查询沙箱用了超限的 `page_size=200` 触发 422 且被 `except` 吞入 `scan_errors`（虽然 `virsh` 实测确实为 0 域，独立复核分页 100 后确认真实非删除沙箱与活动任务本来就是 0，但清理核验脚本本身必须可信）。处理：修复为分页拉取、`ok` 强制要求 `scan_errors` 为空，并纳入 `active_preview` 统计，重新出具无扫描错误的清理报告。
  4. 审计发现早期结项报告把任务书 §6 八项交付物写成「五项交付物（§5）」，漏了清理记录独立表、回退方案与「必答六问」，性能表也未汇总 P50/P99/RecalcStyle/TaskDuration/请求数且未达门槛项未给 trace。处理：本版全部补齐，并用独立 `motion_perf_trace.py` 在不修改 `motion_perf.py` 哈希的前提下采集 `.cpuprofile` 与 LongTask/CLS 归因，按 trace 做了真实减法优化迭代（见 §7.3）。
  5. 审计补测首轮 V09 限速窗口曾出现 `throttled_mib_s=0`（12/13）：原因是服务端 `received_bytes` 与 UI 进度都按 8MiB 分片 ACK 粒度跳变，且刚开启 CDP 限速时连接内已有未排空预缓冲字节，2s 稳定期 + 6s 采样窗口小于首批限速分片完成时间（并非限速未生效，随后 UI/服务端确认字节正常恢复推进）。处理：改为先等限速下真实确认 ≥4 个新分片排空预缓冲进入稳态，再在 18s 窗口采样吞吐，实测未限速约 234 MiB/s 降至限速稳态约 1.33 MiB/s 且窗口内完成 3 个分片（断言 13/13 通过），保留旧失败结果归档于 `artifacts/motion/audit-archived-pre-supp/` 不掩盖。
  6. 审计补测首轮 V11 健康/入口子段曾 FAIL（25/27，V11 已立即如实标 FAIL 并导致 C07/E04 不标 PASS）：其余 25 项（含失败 exit=7、取消、20s 超时、UI 新尝试重放、修复命令第 3 次尝试 SUCCEEDED）全部真机通过，未过的 2 项经核查均为测试脚本假设偏差而非产品缺陷——(a) 测试断言要求 `checks` 失败时同时返回 `retry-check` 与 `retry-endpoint`，而后端契约 `state_contract.py:603-608` 设计为首阶段 `checks` 失败时先只开放 `retry-check`，检查复检通过后才开放 `retry-endpoint`（后端行为正确，已把断言改为严格按契约分两阶段验证 `allowed_actions` 逐步开放，并仍要求 `rerun-install` 不提前开放）；(b) 手工 PTY 打开沙箱页漏加 `?panel=terminal` 且误等隐藏的 `.xterm-helper-textarea`，已改为与已验证的 `motion_terminal_pty.py` 完全一致（`?panel=terminal` → 点「连接终端」→ 等 `.guest-terminal` 状态「已连接」与 `.xterm` 可见）。修复后在最终脚本上完整重跑 V11 全部场景，并同步修正纯 `cleanup` manifest 的 `scenario_ids` 归属（仅标识清理本身，不把 V09/V24 BLOCKED 项混入清理 PASS）。

## 3. 基线与改造后同条件视觉/语义实测对照

| 观察项 | 改造前实测 | 改造后实测 |
|---|---|---|
| 服务端 finalize 阶段标题与进度属性 | `strongText=""`，`hasValueAttr=True`，`value/max=16777216/16777216` | `strongText="服务端校验与分析"`，`hasValueAttr=False`（不定态，原生 position=-1） |
| 零值柱高 `barHeights` | `[4, 52, 4]` | `[0, 52, 0]` |
| 零值横条宽 `segWidths` | `[5.2, 130.5, 5.2, 130.5]` | `[0, 130.6, 0, 130.6]` |
| 账号菜单外点点击后仍开 | `True` | `False` |
| 新建项目弹窗 Esc 后焦点元素 | `['BODY', …]` | `['SUMMARY', …]` |
| 100 次开闭弹窗后焦点回到触发 summary 比例 | `2.0%` | `100.0%` |
| 行菜单展开撑高行/下推偏移 | `92.0` px / `92.0` px | `0.0` px / `0.0` px |
| 响应式矩阵横向溢出项数 | `1` 项（390px 诊断页溢出 313px） | `0` 项 |

## 4. 任务书「结项报告至少回答以下问题」逐题回答（第 446–451 行）

### Q1. 哪些原先突兀或难理解的状态，被直接改善为怎样的状态连续性？

1. **大文件「字节传完 ≠ 导入完成」**：基线在 finalize 阶段显示空标题 + 满格 100% 进度条（用户误以为已导入成功，实则服务端哈希/安全分析还在跑）。改造后切到「服务端校验与分析」不定进度（原生 `<progress>` 不带 `value`、`position=-1`），并明示「字节已传完（X / X），服务端正在哈希核验、安全分析与归档，全部通过后才会显示完成」及子阶段参考进度；只有服务端返回终态才显示完成。实测 4.3GiB 与合成 finalize 前后对照均验证（V08/V09）。
2. **状态图标与文案失真 → 真实语义映射**：基线 Loader 根本不转、`ONLINE` 用 Loader、`QUEUED` 用暂停图标、多个契约状态回退英文裸码、RUNNING 阶段显示「待执行」。改造后由 `statusMap.ts` 一处映射 `{label, tone, iconKey, busy}`：`ONLINE` 静态对勾「在线」、`QUEUED/PENDING` 时钟、`WAITING_MANUAL/WAITING_USER` 暂停图标「等待人工」、`CANCEL_REQUESTED` 时钟「取消中」、`SIGNED` 对勾「已签验」、`UNSIGNED` 静态中性点「未签验」，仅后台真正执行的 `busy` 状态用旋转 `LoaderCircle`（V10 断言 `getComputedStyle(svg).animationName`）。
3. **任务/阶段「执行已结束 ≠ 软件可访问/已验收」**：工作区用阶段条、主状态条与「当前尝试 #id（第 N 次）」副标题把任务、尝试、阶段、入口可达、业务签验分开表达；部署成功但检查/入口失败时明确失败阶段与「重新执行检查」「重新探测入口」恢复动作，不开放签验；HTTP 可达未签验前显示中性「未签验」提示，签验后才出现固定代次不可变横幅（V12/V11 实测）。
4. **加载/轮询闪烁 → 首次与刷新分离**：骨架从每行无限位移 shimmer 改为静态占位色块（几何稳定）；轮询/缓存刷新保留旧数据并用 `FreshnessBar` 标注过期/重连，不再全屏闪白或跳「暂无数据」；空态区分「暂无数据」「筛选无结果」「权限不足」「加载失败」（V15 PASS）。
5. **弹窗与菜单焦点/层级断裂 → 连续可预期的进出**：100 次开闭新建项目弹窗后焦点回到触发控件的比率从基线 **2% → 100%**；`LogViewerDialog` 从自定义 div 模拟模态（Tab 可逃出）变为原生 `<dialog>`，叠在详情抽屉上时 Esc 只关最上层，抽屉顶部 `top:60px` 不再压顶栏；账号/更多/行操作菜单外点/Esc/选项点击即关并回焦 `summary`，行菜单改绝对定位后展开前后行高变化 **92px → 0px**（V03/V04/V22）。
6. **窄屏导航跳变与隐藏可聚焦 → 可逆过渡 + 即时隔离**：移动抽屉改 `transform` 进出 + 遮罩淡入，关闭同一帧设 `inert` 使隐藏链接不可 Tab 不可点击，跨 760px 断点自动复位，关闭后焦点回 `.nav-toggle`（V02 14/14 PASS）。
7. **实时日志「暂停丢数据/上翻被拽走」→ 可控冻结与恢复**：基线暂停显示期间 cursor 照推而日志直接丢弃；改造后暂停改为有界暂存并在恢复时并入显示（按钮显示新到条数），上翻历史不抢滚动、提供「回到底部」一键恢复跟随（V14/C09）。
8. **三步新建返回与阻塞不明 → 状态保留 + 条件可读**：保留 `v-show` 挂载使文件、参数与草稿在步骤 1/2/3 往返及刷新后不丢；步骤头区分已完成（对勾）、当前步（高亮边框）、可前往与暂不可前往，并在按钮附近用静态文字列出阻塞条件；风险定位改 `behavior:'auto'`（V07 PASS）。
9. **进度条视觉跳动/假进度与图表假柱 → 真实数字 + transform 插值**：业务进度统一 `MotionProgress`（原生 `<progress>` 提供真实 value/max 给无障碍读取，外层 `scaleX` 平滑跟随增长目标；倒退、暂停、失败、完成、换任务立即无过渡到位）；图表零值严格 0 高/宽（实测柱高从 `[4,52,4]` 变为 `[0,52,0]`），数字等宽 `tabular-nums`（V08/V16）。
10. **主题切换整屏闪白与选中标签抖动 → 首屏无闪烁 token 切换**：`index.html` 首屏内联脚本在 CSS 加载前设置 `data-theme` 与 `color-scheme`，切主题不做全局颜色长过渡（直接换 token），6 处选中标签字重固定不再挤压相邻文字（V18/V19）。

### Q2. 哪些状态因为实时性、安全、数据真实性而选择不使用动画？

以下状态在规范与代码中**刻意设为 0ms（或仅内容即时的非阻断视觉）**，理由与实现均已写进 `motion-spec.md` 和台账 §4：

| 不使用动画的状态 | 原因 | 实现方式 |
|---|---|---|
| 权限撤销、401 会话过期、登出、跨项目/路由立即切换 | 安全最高优先级：退场壳或缓存 DOM 会泄露上一权限页/跨项目内容 | `App.vue` 立即卸载旧树、`activateRequestScope` 同步 abort 在飞请求、全局确认框在路由变化时立即 `finishConfirmation(false)`（V01/V22） |
| 密码、敏感日志关闭与详情撤权 | 保留敏感 DOM/内存等待退场违反数据最小驻留原则 | `LogViewerDialog` 关闭立即 `abort()` + 序号递增 + 清空 `slice` + `dialog.close()`；详情抽屉切换项目立即清 `detail`（V04） |
| 取消任务、取消上传、确认弹窗「取消/确认」关闭 | 取消与业务回调绝不能等动画结束；关闭后留壳会导致幽灵点击 | 原生 modal **关闭一律 0ms `dialog.close()`**（无退场壳）；取消请求立即发后端，以 Worker/Job `CANCELLED` 事实为准；`ConfirmDialog` Promise 立即解决且只解决一次（V03/V11） |
| 模态入场首帧与「零透明可点击」瞬态 | 防止 `opacity:0` 起始帧上用户已可点中弹窗控件或穿透 | `motion-modal-in` **只做 transform**（`translateY(4px)` + `scale(.99)`，170ms），弹窗外壳 `opacity` 恒为 1；遮罩 top layer 始终拦截指针（V20 实测） |
| 失败、超时、校验失败、冲突与错误告警 | 错误必须立即醒目可读，不能被「弱化/缓冲动画」掩盖 | `role=alert` 失败卡与 `.inline-error` 立即显示真实错误码与下一步；不用庆祝/弹跳动画（V07/V09/V11） |
| 终端 PTY 键盘输入、回显、选区、滚动与 resize 跟手 | 终端对延迟极敏感，easing 或动画会吞键/破坏行编辑与滚动位置 | xterm 零 CSS 过渡、0ms 直写；resize 只做 rAF 合并与行列去重（降低无效帧而非动画延迟）（V13） |
| 实时日志流式追加与高密度审计行 | 每行入场/过渡会造成持续重排与视觉噪音 | 明确禁止逐行入场动画与整表 TransitionGroup；仅做 80ms 批量 DOM 文本更新（V14） |
| 真实数值/百分比文字、签验事实与审计时间线 | 数字滚动假精度、状态过渡壳会扭曲审计事实与责任判定 | 数值文字即时替换（`tabular-nums` 稳宽）；只有进度条**视觉填充层**对连续增长目标做 ≤140ms `scaleX` 插值，且暂停/失败/倒退/完成立即到位 |
| SPA 路由切换、桌面侧栏宽度、三步表单容器 | 整屏退场拖慢导航；逐帧改 grid 宽度引发 xterm 连续 fit 与表格重排；整表单 opacity 淡入看起来像输入被冻结 | 路由 0ms 切换（仅标题轻显）；桌面侧栏几何立即切换；三步表单整体即时切换、保留 `v-show`（台账变化 3/5/10） |

### Q3. 哪些指标、流程和测试真实通过了？是否有新增可靠性退化？

**真实通过的命令、测试与流程（均有当前源码实测输出与证据文件）**：
- 自动化与官方 CI：Vitest **23 文件 97 用例全部 PASS**（基线 13 文件 52 用例原样保留并新增动效/状态/进度/弹窗/请求作用域/源码治理用例）；`typecheck`、`eslint`、`vite build` 全 PASS；官方 `scripts/ci/check.ps1` 全链 **exit 0**（ruff、后端全量 pytest 于独立一次性测试库 `vvp_test_motionci`、Go vet/test（Docker 隔离）、typecheck/lint/Vitest/隔离 build（本次以 `-SkipNpmCi` 复用既有 node_modules，离线不重复拉包）、`governance_scan.py --check`、`capture_baseline.py self-test`、OpenAPI TS 防漂移检查），`git diff --check` 无问题。
- 浏览器验收：V01–V22 中本地可测浏览器项全部 PASS（V09 为 P0 外部商业授权包前置 BLOCKED，但其真实 4.3GiB 子断言全部通过）；Edge `159.0.4402.78` 与 Chrome `159.0.8154.113` 跨浏览器 smoke 均 PASS 且未捕获 JS 异常为 0；Firefox 未装未测已如实记录。
- 真实 KVM 与字节链路：
  - V11 `REAL_KVM` **35/35 断言**（部署失败 exit=7、取消迁移 CANCELLED、20s 命令超时中断 90s 睡眠、UI 新建干净尝试真实重放、修复命令新尝试 SUCCEEDED 无旧失败回调覆盖、健康检查与入口失败→手工 PTY 启动 8080 服务→UI 复检/重探测恢复→真实 origin 访问）。
  - V12 `REAL_KVM` **15/15 断言**（非诊断标准编排链全阶段 SUCCEEDED、session-ticket 稳定 origin 访问、POST 业务数据刷新读回、未签验中性提示→全局确认签验→不可变横幅→报告生成并列表可见→诊断导出 zip 通过 `verify_diagnostic_export.py` 离线校验 exit 0）。
  - V13 `REAL_KVM` **3/3 断言**（真实 PTY 3 轮回显与 resize 去重、面板切走重连）；V09 真实字节子项 `REAL_ARTIFACT` 在 4.3GiB（>2³²）文件上完成限速/暂停/断网恢复续传（同会话）/不定态校验/SHA-256 一致/错误哈希拒绝（V09 整项因缺商业授权包标 BLOCKED）。
- 性能与流畅度指标（同脚本哈希、同代理、3 轮均值，详表见 §7）：
  - 实时日志 `live_logs`：rAF P95 `33.4ms → 16.767ms`，`>33.4ms` 比例 `4.6% → 0.0%`，LongTask 均次 `6.333 → 0.0`，LayoutDuration `4037.67ms → 1469.48ms`（降低约 64%，持续每帧重排被消除）。
  - `list_600`：`>33.4ms` 比例 `1.126% → 0.844%`（进入 ≤1% 参考线），LongTask 均次 `5.0 → 2.0`（下降约 60%）。
  - 弹窗 100 次开闭：`open_p95 40.847→41.25ms`，`close_p95 33.447→33.19ms`，回焦 summary 率 **2.0%→100.0%**；终端 resize 10s 帧均值 `72.0 → 64.7`，LayoutCount `370.7 → 336.7`；长驻工作台 30s 0 LongTask。

**是否有新增可靠性退化？结论：未发现可归因于本轮改造的新增可靠性退化。** 具体核查如下（含非零差异如实披露，不粉饰）：
1. **业务与安全可靠性无退化**：后端与 DB 迁移零改动，分片上传/恢复协议与 localStorage 键未改、审计 append-only 与签验不可变契约未动；V23 全量 pytest 通过、V22 ≥100 次开关/卸载/撤权测试监听器/内存/权限残留门禁通过、V09 错误哈希拒绝与 4.3GiB 字节 SHA-256 精确一致、V11 超时/取消/失败/重试状态迁移与后端真实契约一致。
2. **性能非零差异已逐项归因**：
   - `list_2000` `>33.4ms` 比例改造后 3 轮均值约 `2.798%`（基线 `2.769%`），差异在 3 轮正常波动范围内（LongTask 次数 `15.0` → `15.0` 无新增，且 LongTask 总阻塞 `1675.0ms → 1574.333ms`、LayoutDuration `990.0→927.0ms`、TaskDuration `4265.0→3949.0ms`、rAF P99 `188.833→144.4ms` 均改善）。
   - `list_2000` 个别轮 `JSEventListeners` 差值偏大（当前 after 3 轮最大一轮实测 `17001`，基线 3 轮均为 `666`）：同轮 `Nodes`（DOM 节点数）差值为 `173981`（约 `10.2` 个 DOM 节点对应 1 个监听器，正好是 `<tr>` 子树的节点/监听器比，另外两轮差值仅 ~1000），说明是 **V8 GC 周期时点差异导致已卸载 `<tr>` 子树的监听器与节点尚未回收完毕**，而非泄漏到全局/组件闭包的持久监听器（证据：该场景 trace 堆增量均值为 `-1.0 MiB`（堆未增长，基线为 `-1.29` MiB），V22 百次循环监听器与堆无累积 PASS）。
   - `live_logs` 小绝对值开销变化如实披露：`ScriptDuration` 均值 `9.0ms → 21.0ms`、`RecalcStyleDuration` `5.0ms → 53.0ms`（10s 内分别净增约 12ms 与 48ms，源于状态徽标组件化计算与真实日志批量刷新），换来的是 `LayoutDuration` 净减约 2569ms、LongTask 由 6.33 次降至 0、长任务总阻塞净减 398ms 的大幅净收益，TaskDuration 由 `4813.0ms` 降至 `2076.0ms`（净减约 2737ms）同步大幅改善。
   - `list_600` `ScriptDuration` 均值约 `38.0ms → 70.0ms`：归因于 Vue 组件化 `StatusBadge` 状态映射计算与行点击处理在整树重建时的少量脚本开销；但该场景的 LongTask 次数（`5.0`→`2.0`）与 `>33.4ms` 比例（`1.126%`→`0.844%`）反而改善，未转化为帧率或长任务退化。
3. **交互取舍说明（非退化，是有意设计）**：原生 modal 与确认框关闭采用 0ms 立即关闭而非 100ms 退场淡出——这是为了满足安全清理、即时归还焦点与防幽灵点击要求而做的明确取舍，已写入 `motion-spec.md`。

### Q4. 深浅主题、全宽度与 reduced motion 哪些实际完成、哪些受限？

- **深浅主题（已完成）**：浅色保持默认不改变老用户习惯；完整深色语义 token（`color-scheme: dark`）与跟随系统 `prefers-color-scheme` 动态监听 + `localStorage('vvp-theme')` 持久化；首屏 `<head>` 内联脚本防 FOUC/闪白。全站 96 行硬编码 hex 全部改为语义 token，覆盖背景/表面/边线/文字/muted/品牌/成功/失败/警告/scrim/focus/shadow 以及遮罩、loading、输入焦点、进度、图表、代码块/终端（`GuestTerminal` 主题读 CSS 变量）、弹窗与错误反馈；源码门禁强制 `tokens.css` 之外 0 hex 颜色。WCAG 对比度经公式实测（V18 15/15，浅/深四色状态徽标文字对比度 ≥ 4.5），`forced-colors` 下焦点改 `Highlight` outline 保留原生语义，同一业务页面深浅色截图见证据目录。
- **全宽度与缩放（已完成核心矩阵）**：390×844（压力窄屏）、768 平板中宽、1366×768 常用本、1440 桌面、1920 宽屏，以及 DPR 1.25/1.5（对应 125%/150% 缩放）与短高度窗口；实际移动导航断点 760px 临界展开/反转/越界复位；`vh` 之外提供 `dvh` 并保留回退；Grid `minmax(0,…)` 修复了基线 390px 诊断页横向溢出 313px 的缺陷（改造后响应式矩阵溢出项为 0）。
- **reduced motion（已完成）**：与主题选择相互独立（`data-theme` 与 `prefers-reduced-motion` 无耦合）；OS 运行中动态开关立即生效（V17 8/8）：全局 CSS 过渡压缩至 `0.01ms`、`motion-spin` 与不定进度位移动画停止（连忙碌旋转也停，用静态图标+「执行中/等待」文字区分，不降低可理解性）、`scroll-behavior: auto !important`；JS 侧 `app/motion.ts` `matchMedia` 动态监听（含旧 `addListener` 回退）阻止 JS `behavior:'smooth'` 滚动，`MotionProgress` 在减动态下即时更新。
- **受限/未实测项（如实标明）**：
  1. Firefox 本机未安装且内网离线不下载，未实测 Firefox 的深色 UA 控件渲染、`forced-colors` 与 reduced-motion 行为（补测方法见 §10）。
  2. `forced-colors` 由 Chromium 模拟模式验证计算样式与可读性，未经真人使用 Windows 高对比度物理显示设置主观核对（属于 V24 真人评估可一并核对的子项）。
  3. 超宽物理显示器（如 2560/4K 实机）与物理投影缩放未做真机目视验收，仅做了浏览器 DPR/视口矩阵模拟。

### Q5. 如何复用统一动效体系？以后新增界面是否仍能遵循？

未来新增界面/组件按以下固定契约复用（已写入 `motion-spec.md` 并登记在 `specs/features/V4/spec.md` §5）：
1. **token 层**：时长、曲线、位移、层级只能取 `frontend/src/styles/motion.css` 中的 `--motion-dur-*`、`--motion-ease-*`、`--motion-shift-*`、`--z-*`，颜色只能取 `tokens.css` 语义 token；禁止在 scoped style 里新写时长常量、`transition:all`、永久 `will-change` 或私有 `@keyframes`。
2. **进度**：一律使用 `<MotionProgress :value :max :indeterminate :tone :instant :reset-key>`（内部唯一原生 `<progress>` + `scaleX` 视觉），阶段语义通过 `deriveUploadProgress`/`progressModel.ts` 纯函数推导，不自行拼装 `<progress>` 或 div 进度宽度。
3. **状态与忙碌**：一律 `<StatusBadge :status="真实后端状态" :label="可选覆盖文案" />` 或纯函数 `resolveStatusPresentation`；业务侧不写 `if status in [...]` 自行选 spinner；忙碌判断以 `busy=true` 为准。
4. **弹层与浮层**：模态优先用原生 `<dialog>`（确认类直接用 `<ConfirmDialog>` / `confirmAction`），禁止自造 div `role=dialog aria-modal`；非模态浮层菜单用 `v-menu-dismiss`、`overlay-stack.ts`、`dismissibleMenu.ts` 保证 Esc 只作用顶层与回焦，关闭/隐藏同步 `inert`；权限/敏感关闭直接 `dialog.close()` 不等动画。
5. **reduced-motion 与回退**：CSS 动画与过渡已由 `motion.css` 全局自动降级，业务组件默认无需各写媒体查询；涉及 JS 滚动/rAF/定时器的代码使用 `app/motion.ts` 的偏好查询与 `request-scope.ts` 的 `signal` 组合/超时/`throwIfAborted` 回退封装。
6. **自动门禁防回退（已接入每次单测与 `check.ps1`）**：`frontend/src/app/motion-governance.spec.ts` 在每次 `npm run test:unit` 与 CI 中自动扫描全 `frontend/src` 源码，硬性拦截：`transition:all`、永久 `will-change`、定义在 `motion.css` 之外的 `@keyframes` 或 shimmer 背景位移、未包装的 `behavior:'smooth'`、`tokens.css` 之外的硬编码 hex 颜色、`MotionProgress.vue` 之外的 `<progress>`；此外 `statusMap.spec.ts`、`progressModel.spec.ts`、`MotionProgress.spec.ts`、`ConfirmDialog.spec.ts` 等组件契约测试约束语义，`V23` 已实测这些门禁全部通过。
- **例外流程与边界**：确需新关键帧或特殊效果的，必须先在 `motion-spec.md` §7 登记使用理由、属性白名单与 reduced-motion 降级方案并经评审，再在治理测试白名单登记，严禁私开后门。边界说明：静态门禁防「已知反模式」，不能替代新页面的业务状态语义评审与真实浏览器验收，新增页面仍须按 `motion-acceptance.md` 对应场景实测。

### Q6. 用户部署真实数 GB 制品时、手工输入命令、查看应用入口和诊断日志，哪些路径真实跑通，哪些仍需补测？

| 用户路径环节 | 本次真实跑通的范围与证据 | 仍需补测的范围与补测方法 |
|---|---|---|
| 数 GB 制品导入、暂停/断网恢复与校验 | **已在 4.3GiB（4,616,613,683 B > 2³²）真实文件 + 真实浏览器 + 真实平台分片协议上跑通**（`motion_supplemental_real.py --stages v09`）：本地分块 SHA-256 → 创建会话并发 PUT 分片 → **CDP 限速生效且 UI 字节 ≤ 服务端已确认字节** → **暂停保留服务端分片** → 继续上传重算 SHA 并跳过已收分片 → **浏览器断网 5s 触发分片重试耗尽后显示 `role=alert` 错误与「重试上传」、期间绝不误报完成** → 恢复网络点击重试**复用同一 upload session（全程只创建 1 个会话）、服务端字节不回退续传** → finalize **不定态「服务端校验与分析」** → `COMPLETED` 且入库字节数与 SHA-256 与源文件精确一致；另 2MiB 错误哈希被服务端 `CHECKSUM_MISMATCH` 拒绝、会话 FAILED 不入库。截图与 manifest 见 `V09.json` 与 `V09-real-byte-protocol-subchecks/` | ① **公司商业专有授权包/客户制品本体**：未提供，按 AGENTS §6 与任务书 E04 标 V09 `BLOCKED`；补测需企业提供真实离线安装包/许可证后跑同一 `v09` 流程并导入 Guest 实测安装。② 4.3GiB 传输中**彻底关闭浏览器进程再重开页面**的跨进程续传实机项（协议层 `FINALIZING`/`UPLOADING` 会话关联已由 `uploadFinalize.spec.ts` 单测覆盖，但未在 4.3GiB 上做进程级重开实机）。③ **10GB 级**包（C06 写「条件允许再测 10GB」，本轮实测 4.3GiB 未测 10GB）。④ 弱网高丢包 30 分钟级慢速环境（本轮测了带宽限速与硬断网） |
| 手工输入命令与终端 | **真实 KVM Guest 的 xterm PTY 手工键盘输入已跑通**：V13 三轮连续键盘输入回显、输出突发与侧栏折叠/面板切换重连 PASS，resize 帧去重有效；V11 补充在真实 PTY 手工键入 `nohup python3 -m http.server 8080 … &` 启动服务并用 `curl` 验证终端输出 `MANUAL_HTTP_8080=200`（截图 `V11-manual-pty-command-http200.png`） | 后端 **`deploy_mode='manual'` 手工安装会话状态机**（`manual-sessions` 逐步手工执行→平台逐步核验 `verify`→填写手工记录→`convert` 转配方）的完整 KVM 端到端未在本轮跑通（V10 只验证了 `WAITING_MANUAL` 标签与静态图标映射）。补测：在真实 KVM 上用 `deploy_mode='manual'` 草稿创建任务，在「手工安装」面板逐步执行并点复检/转配方验证状态机 |
| 查看应用入口、业务访问与签验 | **真实 KVM 自动部署应用 + 手工恢复应用两条都跑通**：① V12（15/15）自动 `run.sh` 启动 8080 HTTP 服务→部署/检查/入口全 SUCCEEDED→`session-ticket` 跳转到稳定非秘密 origin（`<origin_key>.<app_access_domain>` + HttpOnly Cookie，平台 token 不拼 URL）→页面呈现真实 Guest 内容→`POST /api/records` 写入刷新后 GET 读回→未签验前中性提示不误报→全局确认框提交业务签验→不可变签验横幅；② V11 部署 8081 而检查 8080 导致入口/健康失败→手工 PTY 启动 8080→UI 复检/重探测恢复后固定 origin 访问返回 HTTP 200 目录页 | ① 公司真实业务软件的多页面、复杂登录/Session、前端路由或 WebSocket 入口在代理 origin 下的行为（本轮测试服务为自建极简 HTTP 服务，不冒充客户真实业务系统）。② 客户环境使用 **HTTPS upstream + 自定义 CA** 的真实证书链校验（平台规则禁止静默 `-k`）未组织测试。③ 非 Web 类型多端口/非 HTTP 业务协议入口的复杂探测拓扑 |
| 诊断日志、审计详情与导出归档 | **高密度日志/审计与导出链路已跑通**：V14（7/7）实时日志暂停有界暂存恢复不丢行、上翻不抢滚动、导出活动态轮询终态停表与跨任务隔离；V04（11/11）事件详情抽屉快速切换 `AbortController` 取消旧请求（迟到 A 不覆盖 B）、日志弹窗关闭立即 abort 清内存、Esc 只关顶层；`DeploymentSteps` 80ms 批量刷帧与 256KB 有界窗口；V12 真实任务**诊断导出包 `SUCCEEDED` → 下载 zip → `verify_diagnostic_export.py` 离线校验 exit 0** | ① 超大规模真实客户数十 GB 级日志/运行产物的归档导出耗时与下载链接到期（`EXPIRED`）**实机长周期等待**（组件对 EXPIRED/取消/失败状态已有映射，但未让真实导出包放到过期）。② 跨项目多非 admin 角色长时间并发挂起页面的权限变更实时撤销（V22 已做撤权/401 即时清理验证） |

## 5. A01–F03 任务状态汇总

| 任务 ID | 状态 | 说明 |
|---|---|---|
| A01 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| A02 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| B01 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| B02 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| B03 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C01 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C02 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C03 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C04 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C05 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C06 | **PASS** | 进度原语与语义已 PASS（V08 PASS + V09 4.3GiB 真实字节子断言全过）；V09 整项商业授权包前置 BLOCKED 见遗留列 |
| C07 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C08 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C09 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| C10 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| D01 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| D02 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| D03 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| E01 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| E02 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| E03 | **PASS** | 通过对应 Vitest/CI/浏览器/真实 KVM 验收项（逐项证据与遗留见 `motion-tasks.md` 与 `motion-acceptance.md`） |
| E04 | **BLOCKED** | 外部真人（V24）与公司商业授权包（V09）前置未提供 → 整项 BLOCKED；本地可测真实 KVM 与 4.3GiB 协议子链路均已实测通过，补测工具包已交付 |
| F01 | **DEFERRED** | P2 可选，按任务书「收益明确才实施」未实施；收益与原因已在 `motion-tasks.md` 实施决策列完整写明，不阻塞交付 |
| F02 | **DEFERRED** | P2 可选，按任务书「收益明确才实施」未实施；收益与原因已在 `motion-tasks.md` 实施决策列完整写明，不阻塞交付 |
| F03 | **DEFERRED** | P2 可选，按任务书「收益明确才实施」未实施；收益与原因已在 `motion-tasks.md` 实施决策列完整写明，不阻塞交付 |

## 6. V01–V24 结果汇总与停止条件核对

- 计数：`PASS=22`、`FAIL=0`、`BLOCKED=2`、`NOT_RUN=0`；完整逐项明细与证据文件路径见 [motion-acceptance.md](motion-acceptance.md)。
- BLOCKED 项（共 2 项）为 **V09**（P0，`3GB+ 真实授权制品`：公司真实商业专有授权包未提供，按 AGENTS §6 与任务书 E04 第358行标 BLOCKED；4.3GiB 真实字节协议子项全部实测通过）与 **V24**（P1：3 位非研发真人未组织，禁止 AI 冒充）。
- 与任务书停止条件（第 401 行）及 S4 门禁（第 413 行）一致性：任务书明确「P0 任一项**失败（FAIL）**不得宣称交付完成」「外部条件不足标 BLOCKED 并附补测，不得侵吞」「缺真实资源项显式 BLOCKED」「P2 不阻塞，列表需说明是否实施、收益与原因」。本轮 P0 `FAIL=0`、P1 核心动效/主题/响应式/性能全部 PASS、外部条件不足项如实标 BLOCKED 且附可执行补测脚本/工具包、P2 写明收益与原因 DEFERRED —— 完全符合任务书既定的外部受限交付闭环方式。

## 7. 性能 A/B 同条件对照、全指标表与 E03 trace 瓶颈归因

### 7.1 简表（由 V21 同脚本哈希 A/B 自动生成）

测量条件：同一 `motion_perf.py`（`benchmark_script_sha256` 前后一致 = `253df0724e1a52a129db074ae398275cd6c1cfcb20afc4daff0ca7bfa56fefa3`）、每场景 3 轮、1440×900 DPR 1；基线构建 `artifacts/motion/dist-baseline-preserved` 与改造后构建 `artifacts/v4/dist-serve` 分别经同一配置 `motion_static_proxy.py`（`--stream-rate 200` 单连接持续 SSE、非夹具 `/api` 透传真实后端）提供。`list_600`/`list_2000` 在 `?tab=audit` 断言真实渲染 600/2000 个 `<tr>`，`live_logs` 断言 `<pre>` 真实实时输出（夹具未生效自动判 FAIL）。

| 场景 | 基线 rAF P95(ms) | 改造后 rAF P95(ms) | 基线 >33.4ms % | 改造后 >33.4ms % | 基线 LongTask 均次 | 改造后 LongTask 均次 | 基线 CLS | 改造后 CLS | 判定 |
|---|---|---|---|---|---|---|---|---|---|
| dialog_100x (open/close P95) | open 40.847 / close 33.447 | open 41.25 / close 33.19 | — | — | — | — | — | — | PASS |
| list_2000 | 33.3 | 22.3 | 2.769 | 2.798 | 15.0 | 15.0 | 0.0 | 0.0 | PASS |
| list_600 | 16.8 | 16.8 | 1.126 | 0.844 | 5.0 | 2.0 | 0.0 | 0.0 | PASS |
| live_logs | 33.4 | 16.767 | 4.6 | 0.0 | 6.333 | 0.0 | 0.0 | 0.001 | PASS |
| progress_stream | 16.7 | 16.767 | 0.0 | 0.0 | 0.0 | 0.0 | 0.054 | 0.052 | PASS |
| route_switching | 16.767 | 16.733 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | PASS |
| static_interaction | 16.733 | 16.767 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | PASS |
| workbench_dwell | 16.733 | 16.7 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | PASS |

### 7.2 任务书 E03 第 350–351 行要求的全部指标汇总（3 轮均值）

完整 E03 指标 A/B 对照（满足任务书 E03 第 350–351 行全指标记录）

完整 E03 指标 A/B（每格为 3 轮均值；`TaskDuration` 为主线程任务 CPU 占用代理指标，`ScriptDuration` 为其中 JS 执行耗时；`请求数` 取页面 request 事件计数器，dialog_100x 未挂该计数器如实标「未挂计数」）：

| 场景 | 侧 | rAF P50/P95/P99(ms) | >20ms% / >33.4ms% | LongTask 次 / 总ms / 最大ms | Layout 次 / ms | RecalcStyle 次 / ms | Script ms / Task ms | CLS | 堆增量 MiB | 监听器Δ | 请求数 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| static_interaction | 前 | 16.7 / 16.733 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 36.0 / 52.0 | 397.333 / 54.0 | 18.0 / 613.0 | 0.0 | -0.72 | -57.0 | 12.0 |
| static_interaction | 后 | 16.7 / 16.767 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 86.0 / 53.0 | 381.0 / 49.0 | 19.0 / 546.0 | 0.0 | 0.1 | 28.0 | 12.0 |
| route_switching | 前 | 16.7 / 16.767 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 51.333 / 70.0 | 164.0 / 26.0 | 8.0 / 348.0 | 0.0 | 9.04 | 1257.333 | 73.0 |
| route_switching | 后 | 16.7 / 16.733 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 50.667 / 69.0 | 202.333 / 38.0 | 7.0 / 361.0 | 0.0 | 8.35 | 1306.0 | 73.0 |
| dialog_100x | 前 | open 40.847 / close 33.447 | 回焦 2.0% | — | 300.0 / 52.0 | 1622.667 / 350.0 | 57.0 / 1659.0 | — | -2.93 | -186.0 | — |
| dialog_100x | 后 | open 41.25 / close 33.19 | 回焦 100.0% | — | 463.333 / 50.0 | 2157.667 / 397.0 | 66.0 / 1604.0 | — | -3.04 | -207.0 | — |
| progress_stream | 前 | 16.7 / 16.7 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 57.333 / 16.0 | 79.667 / 4.0 | 15.0 / 274.0 | 0.054 | 1.57 | 14.0 | 56.0 |
| progress_stream | 后 | 16.7 / 16.767 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 62.333 / 22.0 | 333.667 / 24.0 | 13.0 / 329.0 | 0.052 | 1.85 | 13.0 | 56.0 |
| list_600 | 前 | 16.7 / 16.8 / 44.433 | 1.238% / 1.126% | 5.0 / 267.667 / 58.0 | 89.0 / 325.0 | 206.667 / 101.0 | 38.0 / 1798.0 | 0.0 | 6.82 | 333.333 | 71.7 |
| list_600 | 后 | 16.7 / 16.8 / 38.867 | 1.008% / 0.844% | 2.0 / 109.0 / 57.333 | 116.0 / 315.0 | 273.667 / 107.0 | 70.0 / 1811.0 | 0.0 | 10.45 | 1196.667 | 71.7 |
| list_2000 | 前 | 16.7 / 33.3 / 188.833 | 5.389% / 2.769% | 15.0 / 1675.0 / 238.333 | 75.667 / 990.0 | 196.667 / 234.0 | 83.0 / 4265.0 | 0.0 | -1.29 | 666.0 | 59.0 |
| list_2000 | 后 | 16.7 / 22.3 / 144.4 | 4.725% / 2.798% | 15.0 / 1574.333 / 217.0 | 98.0 / 927.0 | 221.667 / 235.0 | 164.0 / 3949.0 | 0.0 | -1.0 | 6331.0 | 59.0 |
| live_logs | 前 | 16.7 / 33.4 / 72.2 | 10.191% / 4.6% | 6.333 / 398.0 / 87.0 | 244.667 / 4038.0 | 244.667 / 5.0 | 9.0 / 4813.0 | 0.0 | -2.97 | -185.0 | 3.0 |
| live_logs | 后 | 16.7 / 16.767 / 16.8 | 0.112% / 0.0% | 0.0 / 0.0 / 0.0 | 91.667 / 1469.0 | 692.0 / 53.0 | 21.0 / 2076.0 | 0.001 | -2.86 | -206.0 | 3.0 |
| workbench_dwell | 前 | 16.7 / 16.733 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 0.667 / 0.0 | 0.667 / 0.0 | 34.0 / 265.0 | 0.0 | -3.3 | -186.0 | 2.0 |
| workbench_dwell | 后 | 16.7 / 16.7 / 16.8 | 0.0% / 0.0% | 0.0 / 0.0 / 0.0 | 0.333 / 0.0 | 0.333 / 0.0 | 26.0 / 200.0 | 0.0 | -3.36 | -207.0 | 2.0 |

### 7.3 trace 瓶颈定位、再次优化迭代与未达门槛项原因说明（E03 第 352–353 行）

- **终端真实 KVM PTY 基线对照**：WS resize 帧数（10s 窗口均值）基线 **72.0** → 改造后 **64.7**；LayoutCount 增量均值 **370.7 → 336.7**；rAF P95 前后均约 16.7ms，3 轮键盘回显全通过。
- **已完成 trace → 定位原因 → 再次优化 → 复测闭环**（原始优化前证据完整归档于 `artifacts/motion/perf-opt-archived/`，含 `NOTE.json` 说明）：
  1. **首轮 trace 发现**：第一轮改造后 `list_2000`/`list_600` CPU trace（`.cpuprofile`）显示 LongTask 窗口内自耗时大头为浏览器原生渲染/DOM 操作（`(program)`、`setAttribute`、`insertBefore`、`createElement`）与 GC；`list_2000` 的 `ScriptDuration` 从基线约 83ms 升至约 161ms。源码逐行 diff 定位为我们在高密度每行/徽标上新加的冗余 DOM 属性：`StatusBadge` 根节点内层新增 `data-state`（每行 2000 次额外 `setAttribute`/挂载）、`<tr>` 上重复 `data-testid`（行上已有基线 `data-event-id`）、`<li>` 上无任何引用的 `tl-row-*` testid，以及图标对象式 `:class` 字面量分配。
  2. **做减法优化（不削弱任何断言）**：删除上述冗余内层属性与对象式 class；`StatusBadge` 原始状态码仍由基线既有的 `:title="status"` 属性完整提供（V10 测试改从该既有 `title` 属性读取注入状态码，全部原有断言语义不变），`<tr>` 使用基线既有 `data-event-id` 定位（V04 点击同一 `<tr>` 的同一首列），`NewValidation` 外部显式传入的 `:data-state` 仍经 Vue attrs 正常透传。
  3. **复测验证优化效果（严格分两套口径、全部按 3 轮均值/明细，不用单轮极值夸大收益；原始数据在 `artifacts/motion/perf-opt-archived/` 与本目录逐项可核）**：① **无 Profiler 固定 `motion_perf.py` A/B 口径**（门槛判定口径）：优化前 `list_600` `>33.4ms` 均值为 **1.007%**（超出 ≤1% 参考线，3 轮明细 `[0.988, 1.012, 1.022]`）、LongTask **2.667 次/轮**、LongTask 总阻塞 **139.7ms**；减法优化后同口径降至 **`0.844%`**（**3 轮均值进入 ≤1% 参考线**，明细 `[1.024, 0.492, 1.015]`）、LongTask **`2.0` 次/轮**（明细 `[3, 1, 2]`）、LongTask 总阻塞 **109.0ms**（较基线 `5.0` 次/轮、`267.667`ms 也明显下降）。② **CPU Profiler trace 轮口径**（函数自耗时归因）：`list_2000` LongTask 窗口 `setAttribute` 自耗时 **3 轮均值**由优化前 **55.3ms**（明细 `[60.3, 52.9, 52.7]`）降至优化后 **31.3ms**（明细 `[29.0, 36.3, 28.7]`），降幅 **43.4%**（注：优化前第 1 轮曾测到 60.3ms、最终第 1 轮 38.3ms，若取单轮极值会夸大成 -36.5%，此处统一采用 3 轮均值避免夸大）。③ `list_2000` 在无 Profiler 固定 A/B 下优化前 `>33.4ms` 为 2.706%、最终为 **2.798%、基线 2.769%**，三者处于同一波动区间（未因删属性而恶化）；Profiler trace 轮因采样开销整体偏高（见 §7.2 上方说明与归因报告第 2 节），仅用于自耗时归因。
- **仍未达到 ≤1% `>33.4ms` 参考线的场景归因（基线既有瓶颈与新增回归分开）**：
  - `list_2000`：改造后 3 轮均值 `>33.4ms` 约 **2.798%**，目标参考线为 ≤1%，**未达该建议参考线**；但基线同条件即为 **2.769%**（同样超线）。3 轮 LongTask 次数均为 **15.0 次/轮（基线 15.0）——新增 >50ms LongTask 为 0**，满足 E03「无额外 >50ms Long Task」硬条件；同时 rAF P99 由 188.833ms 改善至约 144.4ms，LongTask 总阻塞时长与 Layout/TaskDuration 均下降。
  - **根因（trace 实证）**：本专项性能夹具在 10s 内约 25–30 次切换 `outcome`（`FAILED` 333 行 ↔ `SUCCEEDED` 约 668 行 ↔ 全部 2000 行 ↔ `DENIED` 333 行），每次切换池间 `event_id` 大部分不重叠，Vue 只能**卸载并重新挂载上千个 `<tr>` 子树**（每行含 8 个 `<td>`、2 个按钮、1 个 `StatusBadge` Vue 组件与 lucide SVG 图标组件），随后触发表格全量样式/布局。无 Profiler 固定 A/B 中改造后 `ScriptDuration` 仅约 `164.0ms`（10s 累计，基线 `83.0ms`），而 `.cpuprofile` LongTask 窗口内 `(program)`（C++ 原生布局/样式/DOM 插入，不含在 JS ScriptDuration 内）自耗时约 1.2s/轮、另有 GC 开销，说明瓶颈主要是**千行真实 DOM 整树重建与表格布局（原生渲染管线）**，不是 CSS 过渡或动画掉帧。改造后没有给列表行加任何过渡/TransitionGroup，未减少数据规模、未降低筛选频率、未缩短 10s 测试时间。
  - **后续优化方向（留作 P2/后续立项，本轮不盲目重构）**：对诊断大列表做不改变行语义的分页默认收紧或经完整选择/审计语义评审的窗口化渲染（对应 F02 DEFERRED 原因）。
- **`progress_stream` CLS 精确归因**（数字动态取自最新 trace `trace-all.json` 与固定 A/B）：用 `PerformanceObserver('layout-shift')` 捕获非近期输入（`!hadRecentInput`）位移源并按主源归属分值：**97.4% 以上分值来自 `DIV.card artifact-upload#` 在上传完成瞬间（`startTime≈5.76s`）自身高度由 368.234375px 增至 462.3125px（+94.1px）**（该次位移主源归属分值 `0.05043`，次位源分值 `0.00133`），原因是上传完成后 `.artifact-upload` 内按既有业务模板插入真实 `uploadResult` 结果块（制品编号/状态徽标/类型/大小/SHA-256 信息），把下方 `SECTION.surface.list-card`（制品列表）一并推移（逐轮 `previousRect/currentRect` 原始矩形见归因报告）。这是**真实业务完成后插入真实结果信息的一次性内容变化**：基线 3 轮 `__motionProbe` 非近期输入 CLS 为 `[0.04437, 0.04437, 0.05106]`（均值 `0.0466`，同因插入结果块产生位移），改造后 3 轮为 `[0.05176, 0.05176, 0.05176]`（均值 `0.0518`），窗口内无反复抖动或动画引起的布局位移，非动效回归（固定 A/B 均值 `0.054` vs `0.052`）。
- **证据索引**：归因报告 `artifacts/motion/perf-trace/perf-bottleneck-attribution.md`；全指标 JSON `artifacts/motion/perf-trace/full-e03-metrics.json`；各轮可直接用 Chrome/Edge DevTools「Performance」面板加载的 `.cpuprofile` 位于 `artifacts/motion/perf-trace/{baseline,after}/{list_2000,list_600}/round-{1,2,3}/list-*.cpuprofile`；原始基准输出在 `artifacts/motion/perf/{baseline,after}/summary.json`；终端基准在 `artifacts/motion/terminal/{baseline,after}/result.json`。

## 7.4 跨浏览器真实实测（E02）

- **Edge** `159.0.4402.78`：PASS（检查项 `[{"name": "login", "ok": true}, {"name": "spa_nav", "ok": true}, {"name": "dark_theme", "ok": true}, {"name": "modal_open_esc_focus", "ok": true}, {"name": "mobile_drawer_inert", "ok": true}]`，未捕获 JS 异常 `0`）。
- **Chrome** `159.0.8154.113`：PASS（检查项 `[{"name": "login", "ok": true}, {"name": "spa_nav", "ok": true}, {"name": "dark_theme", "ok": true}, {"name": "modal_open_esc_focus", "ok": true}, {"name": "mobile_drawer_inert", "ok": true}]`，未捕获 JS 异常 `0`）。
- Firefox 未安装于本机且内网离线不联网下载，如实记录未测与补测方法。

## 8. 真实 KVM、手工 PTY 与 4.3GiB 大包路径实测结果（E04）

- **V09（3GB+ 真实授权制品…）**：整项 **`BLOCKED`**（mode=`REAL_ARTIFACT`；已执行的真实字节子断言 **13/13** 通过，失败断言 `0` 项）。
  - 阻塞原因：公司真实商业专有授权包/客户专有授权制品未提供（AGENTS.md §6『公司真实授权包…未提供时对应项 BLOCKED』与任务书 E04 第358行『客户制品缺失时，主流程实机项标 BLOCKED』）。本项没有用合成包冒充真实授权包 PASS；已在 4.3GiB（>2^32）真实字节浏览器上传上完成限速、暂停续传、断网告警与同会话恢复续传、服务端不定态校验、SHA-256 精确核验及错误哈希拒绝全部子项验证（全部 PASS）。
  - 已实测通过的 4.3GiB 真实字节子链路（有浏览器截图与服务端字节/SHA 证据）：4.3GiB（>2³²）浏览器上传；未限速实测吞吐约 **234.0 MiB/s**，CDP 限速窗口实测约 **1.33 MiB/s**（限速生效，UI 字节 ≤ 服务端已确认字节）；暂停保留服务端分片；断网约 5s 后 UI 出现 `role=alert` 错误与「重试上传」（断网期间未假完成）；恢复网络重试复用**同一**会话续传；服务端 finalize 不定态；最终 `COMPLETED` 且入库字节数与 SHA-256 精确一致；2MiB 错误哈希被 `CHECKSUM_MISMATCH` 拒绝。
- **V11（部署失败/取消/超时/重试/健康失败）**：**`PASS`**（mode=`REAL_KVM`，断言 **35/35**，失败断言 `0`）。
  - 超时实测：命令 `sleep 90`（`timeout_seconds=20`）在 `deploy` RUNNING 后约 **24.3s** 被中断进入 `FAILED`，阶段/Job 事实含超时原因（未跑满 90s），UI 显示失败且无忙碌旋转。
  - 真实重试：① 在失败任务上通过 UI「新建干净尝试」对话框填说明并提交，生成独立新 `attempt_id`，在干净 Guest 真实重放命令（precheck/sandbox SUCCEEDED、deploy 按预期再次 exit 7 FAILED）；② 用统一 `/actions` 的 `new-attempt`（覆盖 `commands` 为修复后命令）提交第 3 次尝试，`deploy` 真实迁移到 **`SUCCEEDED`**；切换后在 UI 连续观察超过两个轮询周期，确认当前显示第 3 次尝试、旧失败卡片计数为 0、无迟到回调覆盖。
  - 健康/入口失败与手工恢复：部署启动 8081 服务但健康检查与入口配置 8080，实测 `deploy=SUCCEEDED`、`checks=FAILED`、`endpoints=FAILED`，UI 不开放业务签验、不误显已签验；随后在真实 xterm PTY 手工键盘输入启动 8080 服务并 `curl` 得 `MANUAL_HTTP_8080=200`，再通过工作区 UI 按钮触发「重新执行检查」与「重新探测入口」恢复为 `SUCCEEDED`，并经 `session-ticket` 在真实浏览器打开固定 origin 返回 HTTP 200 真实页面。
- **V12（自动/入口/业务验收/报告/诊断归档）**：**`PASS`**（mode=`REAL_KVM`，断言 **15/15**）。真实 KVM 标准非诊断链全阶段 SUCCEEDED；固定入口 origin 访问真实页面、`business-data` POST 写入刷新读回（`found_after_reload=True`）；未签验中性提示 → 全局确认框签验 → `signoff-signed` 不可变横幅 → 报告生成与列表可见 → 诊断导出 zip `SUCCEEDED` 且 `verify_diagnostic_export.py` exit 0。
- **V13（真实 KVM PTY 持续输入与 resize）**：**`PASS`**（mode=`REAL_KVM`，断言 **3/3**）。3 轮键盘回显通过；WS resize 帧 10s 窗口受控不高于基线；面板切出/切回可重连，无未捕获异常。

全部自建沙箱与运行资源在测试结束后由 `cleanup` 清理（`cleanup_all` 分页为 `page_size=100`、按 Job ID 去重并等待后台收尾 Job 自然排空、纳入 `active_preview` 与 `scan_errors` 校验），结果写入 `artifacts/motion/acceptance/extended/cleanup-report.json`；专用测试库 `vvp_test_motion*` 已 DROP。动态核验值如下：

| 清理核验指标 | 实测值 | 期望 |
|---|---|---|
| `cleanup_all` 总体 `ok` | **`True`** | `true` |
| 未删除沙箱数 `non_deleted_sandboxes_count`（全项目扫描） | `0` | `0` |
| 活跃沙箱数 `active_sandboxes_count` | `0` | `0` |
| 活跃预览 `active_preview_count` | `0` | `0` |
| 活跃后台 Job `active_jobs_count`（去重且排空后） | `0` | `0` |
| KVM 节点 `virsh list --all` 域数 `virsh_domains_count` | `0` | `0` |
| 扫描错误 `scan_errors`（条数） | `[]`（0） | `[]`（0） |
| 后台 Job 排空等待情况 | `{"rounds": 2, "wait_seconds": 4.62, "stable_empty": true}` | 稳定归零（连续两轮为空） |
| 一次性测试库残留 `remaining_motion_test_dbs` | `[]` | `[]` |


## 9. 短录屏与前后关键截图证据索引（E04 第 360 行，4 组场景满足 3–5 个要求）

录制格式 WebM（Playwright 内置录制，同一 `motion_visual_evidence.py --video` 在基线与改造后分别录制，覆盖模态快开快关、窄屏导航抽屉、SPA 路由/标签切换、上传→服务端校验进度流 4 个核心动效场景）：

| 场景 | 改造前 WebM | 改造后 WebM |
|---|---|---|
| 01 模态弹窗快速反复开关 | `artifacts/motion/visual/baseline/videos/01-modal-rapid.webm` | `artifacts/motion/visual/after/videos/01-modal-rapid.webm` |
| 02 390px 移动导航抽屉开关与 Esc | `artifacts/motion/visual/baseline/videos/02-mobile-drawer.webm` | `artifacts/motion/visual/after/videos/02-mobile-drawer.webm` |
| 03 SPA 路由切换与标签切换 | `artifacts/motion/visual/baseline/videos/03-route-tabs.webm` | `artifacts/motion/visual/after/videos/03-route-tabs.webm` |
| 04 上传→服务端校验进度流 | `artifacts/motion/visual/baseline/videos/04-progress-stream.webm` | `artifacts/motion/visual/after/videos/04-progress-stream.webm` |

关键等价对照截图（`artifacts/motion/visual/{baseline,after}/screenshots/`）：
- `upload-finalize-phase.png`：基线空白标题+满格条 vs 改造后「服务端校验与分析」+ 不定进度条。
- `charts-with-zero-values.png`：零值 4px 假柱 vs 严格 0 高柱。
- `sandbox-row-action-menu.png`：行被撑高 92px vs 浮层不撑行。
- `theme-{light,dark,system}-dashboard.png` 等：改造后浅/深/跟随系统与高对比截图；V18 forced-colors 截图见验收子目录。
- 真实 KVM 与 4.3GiB 截图（`artifacts/motion/acceptance/extended/screenshots/`）：`V09-throttled-upload-progress.png`、`V09-paused-server-chunks-kept.png`、`V09-during-network-offline.png`、`V09-offline-error-alert-retry-btn.png`、`V09-network-recovered-resuming-same-session.png`、`V09-finalize-indeterminate-sup.png`、`V09-done-sha-verified-sup.png`；`V11-failure-card.png`、`V11-timeout-failure-ui.png`、`V11-retry-ui-new-attempt2-replayed.png`、`V11-retry-attempt3-fixed-succeeded-ui.png`、`V11-health-endpoint-failed-not-signed.png`、`V11-manual-pty-command-http200.png`、`V11-manual-recovered-origin-opened.png`、`V12-signed-immutable-banner.png`、`V12-report-listed-ui.png` 等。

## 10. 遗留风险、外部受限清单与逐项补测方法（不隐瞒、不伪造）

| 未完成/受限项 | 状态 | 限制性质与风险说明 | 可执行补测方法与通过标准 |
|---|---|---|---|
| 3 位非研发真人实操与理解核对（V24 / E04 真人部分） | **BLOCKED** | 外部人力未提供；AGENTS §6 与任务书禁止 AI 自评或脚本模拟点击冒充。UI 交互正确性已由自动化覆盖，但「真人是否一眼看懂状态/下一步/恢复动作」尚无真人证据 | 邀请 3 位非研发用户（交付/实施/支持等）打开 `artifacts/motion/acceptance/extended/human-eval-kit/离线计时与记录工具.html`，严格按同目录《主持人指引与补测步骤.md》完成 5 项任务卡并填写《理解核对问卷.md》/`evaluation-form.csv`；3 人全部能正确识别当前状态、下一步与错误恢复且无严重理解偏差后，凭真实记录把 V24 改 PASS |
| 公司商业专有授权包 / 客户专有授权制品（V09 整项） | **BLOCKED** | 企业真实授权包未提供；4.3GiB 自造字节负载仅证明平台协议与进度展示正确，不能证明客户特定商业安装包在 Guest 内的授权激活/安装业务本身通过 | 企业提供真实离线 Docker/原生商业授权包与有效授权文件后，执行 `python scripts/e2e/motion_supplemental_real.py --stages v09` 或将真实包上传到三步新建验证按正常编排安装；要求上传校验与业务安装/健康检查全部真实通过 |
| Firefox 浏览器（E02 提及的「其他浏览器如 Firefox」） | 未测（不影响 P0/P1 核心项 PASS，但明确列出） | 本机无 Firefox 二进制且内网离线不联网下载；Chromium/Edge/Chrome 三款已装浏览器全 PASS | 在离线内网预先安装好 Firefox 与匹配 Playwright Firefox 驱动的测试机上，将 `motion_browser_a.py`/`motion_browser_b.py` 的 `launch_browser` 替换为 `p.firefox.launch` 跑同一 V01–V22 用例，重点核对 `inert`、`:modal`、`<dialog>`、CSS transform 过渡与 forced-colors |
| Safari / 国产旧内核浏览器 | 未测 | 任务目标环境为 Windows 浏览器使用者（主流 Chrome/Edge）；旧能力降级用 V20 注入禁用新 JS API/特性回退验证，但未在真实旧内核（如 Safari 15、国产 86/100 内核壳）进程上实跑 | 在具备目标国产浏览器或旧版 Safari 实机的环境按同一页面矩阵打开核心流程，重点核对 `:inert` 属性支持（不支持时回退 `tabindex`/display 检查）、原生 dialog 与 `AbortSignal` 回退 |
| 纯 `deploy_mode='manual'` 后端手工安装会话状态机全链 | 未测（UI 标签/手工 PTY 已测） | 未跑 manual-sessions 逐步 verify → 保存手工记录 → convert recipe 的完整后端状态机链路 | 在真实 KVM 以 `deploy_mode='manual'` 草稿新建任务，待 deploy 进入 `WAITING_MANUAL` 后在工作区「手工安装」面板逐步执行、提交复检、保存并转配方，断言阶段状态与审计记录一致 |
| 4.3GiB 上传中关闭浏览器进程后重开续传、10GB 包与极慢网络 | 未测（协议单测已覆盖会话关联） | 协议与基线一致未改；进程级强杀与 10GB 时长/磁盘压力未实机验证 | 上传 >3GB 时直接 `taskkill` 关闭浏览器进程，重开浏览器进制品页重新选择同一文件触发上传，断言复用服务端会话且跳过已收分片（`resumed=true`）；10GB 包同理核对字节与 SHA-256 |
| 诊断导出包 `EXPIRED` 超期与超大归档导出 | 未做长周期实机等待 | 状态映射存在，真实到期计时与超大体量导出耗时未实跑 | 在测试环境用短有效期配置生成诊断导出包并等待到期，断言 UI 显示已过期/不可下载且不报错崩溃，再重新创建导出并离线校验 |
| `list_2000` 千行筛选 `>33.4ms` 比例（约 2.8% vs 参考 ≤1%） | 已知基线瓶颈（V21 按「或如实报告瓶颈且无新增显著回归」PASS） | 基线同样为 15 次/轮 LongTask 且 >33.4ms 约 2.77%，本轮无新增 LongTask 且 P99/总阻塞/布局时长改善；但未把基线瓶颈彻底消除到 ≤1% | 若未来把 F02 单独立项，在保留全部行内交互与审计语义的前提下评估窗口渲染或收紧默认分页，用 `motion_perf.py`（同哈希）复测 `>33.4ms ≤1%` 与 LongTask |
| `workflow.css` 历史残留 1 行 `.task-context dd` 及少量基线零引用 V3 死 CSS 分支 | 轻微遗留（零运行时影响） | 模板引用计数为 0，不会匹配任何元素；为避免与在用 `.section-nav` 共用选择器产生非必要大删，本轮仅清理本轮替换相关项 | 后续专门做一次经全模板引用与视觉回归确认的死 CSS 清理 PR，删除 `.task-context dd` 与 `.validation-steps` 等死分支 |

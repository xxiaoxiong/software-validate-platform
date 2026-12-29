# 动效与交互升级 — V01–V24 逐项验收记录（motion-acceptance）

> 与 V4.1 `acceptance.md`（D01–D45）完全独立，不改写历史验收结果。本文件由 `scripts/e2e/motion_merge_results.py` 根据 `artifacts/motion/acceptance/` 下真实 `results/V*.json` 自动生成，禁止手工改 PASS。
> 判定规则：P0 任一 **FAIL** 不得宣称交付完成；外部真实资源（公司真实商业授权包/客户制品）或 3 位真人未满足时，按 AGENTS §6 与任务书 E04 第358行、§5 S4 门禁（「缺真实资源项显式 BLOCKED」）如实标 `BLOCKED` 并附补测工具包与步骤，绝不以合成包冒充真实授权包 PASS，也不以 AI 冒充真人。

## 1. 汇总表

| 验收 ID | 优先级 | 场景摘要 | 状态 | 模式 | 关键实测断言与结果 | 证据路径 | 限制 / 说明 |
|---|---|---|---|---|---|---|---|
| V01 | P0 | 页面切换、返回、快速路由/项目切换 | **PASS** | L2_BROWSER_SIMULATED | 通过 9/9 项断言（计数 9/9） | `artifacts/motion/acceptance/browser/results/V01.json`<br>`artifacts/motion/acceptance/browser/screenshots/V01-products-query-preserved.png` | — |
| V02 | P0 | 390px 导航展开中关闭、关闭中打开，越过实际断点 | **PASS** | L2_BROWSER_SIMULATED | 通过 14/14 项断言（计数 14/14） | `artifacts/motion/acceptance/browser/results/V02.json`<br>`artifacts/motion/acceptance/browser/screenshots/V02-mobile-nav-open-390.png` | — |
| V03 | P0 | 普通确认窗、嵌套弹窗、Esc、快速反复开启 | **PASS** | L2_BROWSER_SIMULATED | 通过 11/11 项断言（计数 11/11） | `artifacts/motion/acceptance/browser/results/V03.json`<br>`artifacts/motion/acceptance/browser/screenshots/V03-modal-create-project.png`<br>`artifacts/motion/acceptance/browser/screenshots/V03-modal-dark-theme.png` | — |
| V04 | P0 | 诊断抽屉切换事件、快速开闭、关闭日志 | **PASS** | L2_BROWSER_SIMULATED | 通过 11/11 项断言（计数 11/11） | `artifacts/motion/acceptance/browser/results/V04.json`<br>`artifacts/motion/acceptance/browser/screenshots/V04-log-modal-over-drawer.png` | — |
| V05 | P1 | 连续 hover/按下/触屏/键盘操作 | **PASS** | L2_BROWSER_SIMULATED | 通过 5/5 项断言（计数 5/5） | `artifacts/motion/acceptance/browser/results/V05.json` | — |
| V06 | P1 | 拖入制品/移到拖放区域子元素/离开取消 | **PASS** | L2_BROWSER_SIMULATED | 通过 5/5 项断言（计数 5/5） | `artifacts/motion/acceptance/browser/results/V06.json`<br>`artifacts/motion/acceptance/browser/screenshots/V06-drag-reject-feedback.png` | — |
| V07 | P0 | 三步新建验证返回/刷新/失败再操作 | **PASS** | L2_BROWSER_SIMULATED | 通过 7/7 项断言（计数 7/7） | `artifacts/motion/acceptance/browser/results/V07.json`<br>`artifacts/motion/acceptance/browser/screenshots/V07-draft-save-failure-banner.png` | — |
| V08 | P0 | 进度 0→连续目标→100/未知，快速换任务 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（计数 6/6） | `artifacts/motion/acceptance/browser/results/V08.json`<br>`artifacts/motion/acceptance/browser/screenshots/V08-finalize-indeterminate-correct.png` | — |
| V09 | P0 | 3GB+ 真实授权制品，暂停、限速、断网恢复、校验失败 | **BLOCKED** | REAL_ARTIFACT | 外部前置 BLOCKED（已执行的 13/13 项本地真实子断言全部通过）：公司真实商业专有授权包/客户专有授权制品未提供（AGENTS.md §6『公司真实授权包…未提供时对应项 BLOCKED』与任务书 E04 第358行『客户制品缺失时，主流程实机项标 BLO（计数 13/13） | `artifacts/motion/acceptance/extended/results/V09.json`<br>`artifacts/motion/acceptance/extended/V09-commercial-precondition-blocked/manifest.json`<br>`artifacts/motion/acceptance/extended/V09-real-byte-protocol-subchecks/manifest.json`<br>`artifacts/motion/acceptance/extended/screenshots/V09-throttled-upload-progress.png`<br>`artifacts/motion/acceptance/extended/screenshots/V09-paused-server-chunks-kept.png`<br>`artifacts/motion/acceptance/extended/screenshots/V09-during-network-offline.png` | 公司真实商业专有授权包未提供 → 按 AGENTS §6 与任务书 E04 第358行标 BLOCKED（不以合成包冒充授权包）；4.3GiB 真实字节限速/断网/暂停/续传/校验/错误哈希子项已全部实测通过 |
| V10 | P0 | Guest 创建、部署步骤、排队与等待人工 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（计数 6/6） | `artifacts/motion/acceptance/browser/results/V10.json`<br>`artifacts/motion/acceptance/browser/screenshots/V10-status-badges-light.png`<br>`artifacts/motion/acceptance/browser/screenshots/V10-status-badges-dark.png` | — |
| V11 | P0 | 部署运行失败、取消、超时、重试、健康失败 | **PASS** | REAL_KVM | 通过 35/35 项断言（计数 35/35） | `artifacts/motion/acceptance/extended/results/V11.json`<br>`artifacts/motion/acceptance/extended/V11-supplemental-real-kvm/manifest.json`<br>`artifacts/motion/acceptance/extended/screenshots/V11-failure-card.png`<br>`artifacts/motion/acceptance/extended/screenshots/V11-new-attempt-dialog.png`<br>`artifacts/motion/acceptance/extended/screenshots/V11-cancel-confirm-dialog.png`<br>`artifacts/motion/acceptance/extended/screenshots/V11-cancelled-terminal-ui.png` | 真实 KVM Guest 与真实平台后端/PTY 执行；测试后统一清理自建沙箱并核验 virsh 域数与 active 资源为 0 |
| V12 | P0 | 自动/手工执行、真实链接访问、验收 | **PASS** | REAL_KVM | 通过 15/15 项断言（计数 15/15） | `artifacts/motion/acceptance/extended/results/V12.json`<br>`artifacts/motion/acceptance/extended/screenshots/V12-real-app-origin-opened.png`<br>`artifacts/motion/acceptance/extended/screenshots/V12-unsigned-before-acceptance.png`<br>`artifacts/motion/acceptance/extended/screenshots/V12-signed-immutable-banner.png`<br>`artifacts/motion/acceptance/extended/screenshots/V12-report-listed-ui.png` | 真实 KVM Guest 与真实平台后端/PTY 执行；测试后统一清理自建沙箱并核验 virsh 域数与 active 资源为 0 |
| V13 | P0 | 终端持续输入、PTY resize、标签快切 | **PASS** | REAL_KVM | 通过 3/3 项断言（计数 3/3） | `artifacts/motion/acceptance/extended/results/V13.json`<br>`artifacts/motion/terminal/after/result.json` | 真实 KVM Guest 与真实平台后端/PTY 执行；测试后统一清理自建沙箱并核验 virsh 域数与 active 资源为 0 |
| V14 | P0 | 实时日志/审计高密度查询、筛选、导出、快速切任务 | **PASS** | L2_BROWSER_SIMULATED | 通过 7/7 项断言（计数 7/7） | `artifacts/motion/acceptance/browser/results/V14.json`<br>`artifacts/motion/acceptance/browser/screenshots/V14-export-succeeded-terminal.png` | — |
| V15 | P0 | 慢网络、缓存刷新、空、失败、重连 | **PASS** | L2_BROWSER_SIMULATED | 通过 7/7 项断言（计数 7/7） | `artifacts/motion/acceptance/browser/results/V15.json`<br>`artifacts/motion/acceptance/browser/screenshots/V15-query-error-with-retry.png`<br>`artifacts/motion/acceptance/browser/screenshots/V15-workspace-offline-stale.png` | — |
| V16 | P1 | 数字/图表/筛选/分页 + 600/2000 行 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（计数 6/6） | `artifacts/motion/acceptance/browser/results/V16.json`<br>`artifacts/motion/acceptance/browser/screenshots/V16-charts-real-zero-bars.png`<br>`artifacts/motion/acceptance/browser/screenshots/V16-diagnostics-390-no-overflow.png` | — |
| V17 | P0 | OS reduced motion 动态开关 | **PASS** | L2_BROWSER_SIMULATED | 通过 8/8 项断言（计数 8/8） | `artifacts/motion/acceptance/browser/results/V17.json`<br>`artifacts/motion/acceptance/browser/screenshots/V17-reduced-motion-restored.png` | — |
| V18 | P1 | 深色/浅色/跟随系统及高对比 | **PASS** | L2_BROWSER_SIMULATED | 通过 15/15 项断言（计数 15/15） | `artifacts/motion/acceptance/browser/results/V18.json`<br>`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-dashboard.png`<br>`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-products.png`<br>`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-diagnostics.png`<br>`artifacts/motion/acceptance/browser/screenshots/V18-forced-colors.png` | — |
| V19 | P1 | 390、768、1366/1440、1920、125%/150% 缩放及短窗 | **PASS** | L2_BROWSER_SIMULATED | 通过 4/4 项断言（计数 4/4） | `artifacts/motion/acceptance/browser/results/V19.json`<br>`artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-390x844-dpr1.0.png`<br>`artifacts/motion/acceptance/browser/screenshots/V19-vp-390x844-dpr1.0-diagnostics.png`<br>`artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-1366x768-dpr1.0.png`<br>`artifacts/motion/acceptance/browser/screenshots/V19-vp-1920x1080-dpr1.0-dashboard.png` | — |
| V20 | P0 | 旧浏览器、禁用不支持新 CSS/JS 的能力 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（计数 6/6） | `artifacts/motion/acceptance/browser/results/V20.json` | — |
| V21 | P0 | 真实浏览器同条件性能 A/B + 长时运行 | **PASS** | L2_BROWSER_SIMULATED | 通过 3/3 项断言（计数 3/3） | `artifacts/motion/acceptance/extended/results/V21.json`<br>`artifacts/motion/perf-trace/perf-bottleneck-attribution.md`<br>`artifacts/motion/perf-trace/full-e03-metrics.json`<br>`artifacts/motion/acceptance/extended/perf-ab-table.md`<br>`artifacts/motion/acceptance/extended/perf-ab-full.json` | 基线 `dist-baseline-preserved` 与改造后 `dist-serve` 在同一 `motion_perf.py` 哈希与同一 `motion_static_proxy` 下测量；含 trace 与瓶颈归因报告 |
| V22 | P0 | 反复操作至少 100 次，卸载/登出/撤权 | **PASS** | L2_BROWSER_SIMULATED | 通过 9/9 项断言（计数 9/9） | `artifacts/motion/acceptance/browser/results/V22.json`<br>`artifacts/motion/acceptance/browser/screenshots/V22-after-revocation-login-clean.png` | — |
| V23 | P0 | 完整 typecheck/lint/unit/build/适用 CI | **PASS** | UNIT | 通过 4/4 项断言（计数 4/4） | `artifacts/motion/acceptance/extended/results/V23.json`<br>`artifacts/motion/acceptance/extended/ci-check-full.log`<br>`artifacts/motion/acceptance/extended/governance-scan-check.log` | — |
| V24 | P1 | 目标用户连续完成实际任务并看片 | **BLOCKED** | L2_BROWSER_SIMULATED | BLOCKED：任务书 E04/V24 与 AGENTS.md §6 要求 3 位非研发真人组织实操并核对理解；禁止 AI 自评或脚本模拟点击替代真人。当前会话无可用真人，故如实标 BLOCKED。已交付可离线直接执行的主持人指引、理解核对问卷、CSV 记录表与离线（计数 外部前置未执行） | `artifacts/motion/acceptance/extended/results/V24.json`<br>`artifacts/motion/acceptance/extended/V24-human-blocked/manifest.json`<br>`artifacts/motion/acceptance/extended/human-eval-kit/主持人指引与补测步骤.md`<br>`artifacts/motion/acceptance/extended/human-eval-kit/理解核对问卷.md`<br>`artifacts/motion/acceptance/extended/human-eval-kit/evaluation-form.csv`<br>`artifacts/motion/acceptance/extended/human-eval-kit/离线计时与记录工具.html` | 需 3 位非研发真人；离线可复用评估脚本/主持人指引/计时工具/问卷已交付（`artifacts/motion/acceptance/extended/human-eval-kit/`） |

## 2. 汇总与门禁判定

- V01–V24 合计：`PASS=22`、`FAIL=0`、`BLOCKED=2`、`NOT_RUN=0`。
- **P0 FAIL / NOT_RUN 项数：0**（清单：无）。
- **P0 BLOCKED 项数：1**（清单：['V09'] —— 全部为外部真实资源前置未提供并附补测，不计入 PASS、不隐瞒）。
- **P1 BLOCKED 项数：1**（清单：['V24'] —— V24 需 3 位非研发真人，禁止 AI 冒充）。
- 停止条件核对：P0 无任何 FAIL（满足「P0 任一项失败不得宣称交付完成」）；P1 核心动效、主题、响应式与性能项（V05/V06/V16/V18/V19/V21）全部 PASS，唯一 BLOCKED 的 P1 为要求真人主体的 V24（符合「外部条件不足标 BLOCKED 并附补测，不得侵吞」）；P2 F01–F03 标 DEFERRED 并写明未实施、收益与原因，不阻塞交付。
- 跨浏览器 Edge：`PASS`（版本 `159.0.4402.78`，JS 异常数 `0`，证据 `artifacts/motion/acceptance/browser/screenshots/cross-browser-Edge-dashboard.png`）。
- 跨浏览器 Chrome：`PASS`（版本 `159.0.8154.113`，JS 异常数 `0`，证据 `artifacts/motion/acceptance/browser/screenshots/cross-browser-Chrome-dashboard.png`）。
- Firefox：本机未安装 Firefox 可执行文件，且内网离线环境不从外网下载浏览器，未伪造 Firefox 实测；Firefox 补测需在具备 Firefox（含 Playwright 对应版本 Firefox 驱动或本机兼容 Firefox）的测试机上启动后执行与 `motion_browser_a.py`/`motion_browser_b.py` 相同的路由/弹窗/主题/reduced-motion 场景。

## 3. V01–V24 逐项实测明细（环境、输入、步骤、逐条断言、证据、代码与测试文件）

### V01（P0）页面切换、返回、快速路由/项目切换 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈网关 Chromium 159（1440×900）；真实后端路由与项目列表，SPA 内快速连点路由/前进返回/query/跨项目切换，控制台 pageerror 采集
- **结果计数与耗时**：`9/9` 断言通过，耗时 `6.52s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V01.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 快切后仅渲染当前路由标题 — 实测：`["产品与制品"]`
  - [PASS] 跨路由切换后 .workspace-main 滚动回到顶部 — 实测：`0`
  - [PASS] 浏览器后退恢复上一路由 — 实测：`"http://127.0.0.1:19288/projects/1/products"`
  - [PASS] 同路由 query 变化保留输入状态 — 实测：`"下一页不可用，仅验证输入保留"`
  - [PASS] viewer 测试账号可登录 — 实测：`200`
  - [PASS] 非 admin 访问系统管理立即显示权限态且无管理表单 — 实测：`"跳到主内容\n验证工作台\nV\nv4_viewer\n验证\n验证工作台\n资产中心\n环境资产\n软件交付\n结果中心\n报告\n日志与诊断\n高级工具\n兼容性矩阵\n沙箱与终端\n部署与检查\n设置\nv4accept\n#1\nV4.1 独立验收项目\n/\n设置\n/\n系"`
  - [PASS] 非成员项目访问显示不可访问提示 — 实测：`"跳到主内容\n验证工作台\nV\nv4_viewer\n项目不可访问\n项目不可访问\n\n请从导航进入有权限的项目或功能。\n\n返回工作台"`
  - [PASS] viewer 场景无未捕获 JS 异常 — 实测：`[]`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V01.json`、`artifacts/motion/acceptance/browser/screenshots/V01-products-query-preserved.png`。
- **相关源码与测试文件**：`frontend/src/app/AppShell.vue`、`frontend/src/router.js`、`frontend/src/features/workspace/useFreshness.ts`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V02（P0）390px 导航展开中关闭、关闭中打开，越过实际断点 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，视口 390×844（跨越实际断点 760px 至桌面宽度），动画进行中反向点击、Esc、Tab 遍历
- **结果计数与耗时**：`14/14` 断言通过，耗时 `4.03s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V02.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 390px 初始无页面横向溢出 — 实测：`0`
  - [PASS] 关闭态侧栏 inert=true — 实测：`""`
  - [PASS] 关闭态隐藏侧栏链接无法被 Tab 聚焦 — 实测：`""`
  - [PASS] 快速反转后 Esc 最终关闭抽屉且 inert 立即生效 — 实测：`{"cls": false, "inert": true, "active": "icon-button nav-toggle", "overlayOpacity": "0", "overlayVisibility": "hidden"}`
  - [PASS] Esc 关闭后焦点回到导航按钮 — 实测：`"icon-button nav-toggle"`
  - [PASS] 关闭后遮罩不残留可见/可拦截层 — 实测：`{"cls": false, "inert": true, "active": "icon-button nav-toggle", "overlayOpacity": "0", "overlayVisibility": "hidden"}`
  - [PASS] 再次打开后 drawer-visible 生效 — 实测：`""`
  - [PASS] 点击遮罩关闭抽屉 — 实测：`""`
  - [PASS] 打开中跨过 760px 到桌面宽度自动复位关闭态 — 实测：`""`
  - [PASS] 桌面态无横向溢出 — 实测：`0`
  - [PASS] 759px 断点匹配与溢出正常 — 实测：`{"is_mobile": true, "overflow": 0}`
  - [PASS] 760px 断点匹配与溢出正常 — 实测：`{"is_mobile": true, "overflow": 0}`
  - [PASS] 761px 断点匹配与溢出正常 — 实测：`{"is_mobile": false, "overflow": 0}`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V02.json`、`artifacts/motion/acceptance/browser/screenshots/V02-mobile-nav-open-390.png`。
- **相关源码与测试文件**：`frontend/src/app/AppShell.vue`、`frontend/src/styles/shell.css`、`frontend/src/app/overlay-stack.ts`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V03（P0）普通确认窗、嵌套弹窗、Esc、快速反复开启 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，普通新建项目 dialog、ConfirmDialog 确认弹窗、嵌套/连续相同文案确认、Esc 与遮罩隔离测试
- **结果计数与耗时**：`11/11` 断言通过，耗时 `11.06s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V03.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 临时确认测试制品就绪（测试后删除） — 实测：`238`
  - [PASS] 账号菜单点击打开 — 实测：`""`
  - [PASS] 账号菜单外部点击关闭 — 实测：`""`
  - [PASS] 原生 showModal 进入 top layer（:modal） — 实测：`""`
  - [PASS] 原生 modal Tab 循环绝不聚焦到背景交互控件（焦点圈定安全） — 实测：`{"trace": ["INPUT", "BUTTON", "BUTTON", "BODY", "INPUT", "INPUT", "BUTTON", "BUTTON", "BODY", "INPUT", "INPUT", "BUTTON", "BUTTON", "BODY", "INPUT"], "outside": []}`
  - [PASS] 弹窗打开时背景按钮被 top layer 遮罩阻断点击（无幽灵点击） — 实测：`""`
  - [PASS] Esc 立即关闭弹窗（<50ms，无退场阻塞） — 实测：`5.75`
  - [PASS] Esc 关闭后焦点回到账号菜单触发 summary（不掉 body） — 实测：`{"tag": "SUMMARY", "cls": "top-action"}`
  - [PASS] 20 次入场动画中 Esc 打断后无残留打开弹窗 — 实测：`""`
  - [PASS] 深色弹窗文字/输入框/主按钮对比度 ≥ 4.5 — 实测：`[{"selector": "dialog[open]", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": "dialog[open] h2", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": "dialog[open] input", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"sel…`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V03.json`、`artifacts/motion/acceptance/browser/screenshots/V03-modal-create-project.png`、`artifacts/motion/acceptance/browser/screenshots/V03-modal-dark-theme.png`。
- **相关源码与测试文件**：`frontend/src/components/ui/ConfirmDialog.vue`、`frontend/src/app/confirm.js`、`frontend/src/styles/motion.css`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V04（P0）诊断抽屉切换事件、快速开闭、关闭日志 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，网络层注入 A 详情慢响应夹具 + 真实路由跳转切换 B 事件、行点击切换、日志弹窗叠加与关闭 abort 断言
- **结果计数与耗时**：`11/11` 断言通过，耗时 `5.0s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V04.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 抽屉打开且处于等待慢请求 A 详情状态 — 实测：`""`
  - [PASS] 快速切换 B 后先展示 B 详情 — 实测：`""`
  - [PASS] 迟到旧详情 A 不覆盖当前详情 B — 实测：`""`
  - [PASS] 抽屉顶部与 60px 顶栏对齐（不遮顶栏） — 实测：`60`
  - [PASS] 抽屉渲染出关联日志按钮 — 实测：`""`
  - [PASS] 日志查看器已改造为原生 modal <dialog> — 实测：`{"tag": "DIALOG", "modal": true}`
  - [PASS] 叠层下按 1 次 Esc 仅关闭顶层日志弹窗，底层抽屉保持打开 — 实测：`{"lv": false, "drawer": true}`
  - [PASS] 日志弹窗关闭后迟到响应不泄露敏感日志到 DOM — 实测：`""`
  - [PASS] 第 2 次 Esc 关闭底层抽屉 — 实测：`""`
  - [PASS] 抽屉关闭后焦点不再停留在已卸载抽屉内 — 实测：`{"tag": "BUTTON", "inDrawer": false}`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V04.json`、`artifacts/motion/acceptance/browser/screenshots/V04-log-modal-over-drawer.png`。
- **相关源码与测试文件**：`frontend/src/features/diagnostics/EventDetailDrawer.vue`、`EventTable.vue`、`LogViewerDialog.vue`、`DiagnosticsCenter.vue`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V05（P1）连续 hover/按下/触屏/键盘操作 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，鼠标 hover/按下、键盘 Tab/focus-visible、触屏 pointer 模拟，读 getBoundingClientRect 几何变化
- **结果计数与耗时**：`5/5` 断言通过，耗时 `4.02s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V05.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 诊断标签选中/未选中 font-weight 完全一致（消除跳动） — 实测：`["600", "600", "600", "600", "600"]`
  - [PASS] hover 与按下时布局几何（offset 宽高/位置）完全不变 — 实测：`{"before": {"ow": 78, "oh": 36, "ol": 256, "ot": 178}, "hover": {"ow": 78, "oh": 36, "ol": 256, "ot": 178}, "press": {"ow": 78, "oh": 36, "ol": 256, "ot": 178}}`
  - [PASS] 键盘焦点可见轮廓（outline 非 none 且宽度 ≥2px） — 实测：`{"tag": "BUTTON", "ol": "solid", "ow": 3}`
  - [PASS] 390px 触屏轻触打开抽屉并点击导航跳转（无 hover 依赖） — 实测：`"http://127.0.0.1:19288/projects/1/environments"`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V05.json`。
- **相关源码与测试文件**：`frontend/src/styles/motion.css`、`style.css`、`frontend/src/app/dismissibleMenu.ts`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V06（P1）拖入制品/移到拖放区域子元素/离开取消 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，合成可信 DragEvent（含 DataTransfer types/files）穿越父子节点/离开/disabled/drop 拒绝类型
- **结果计数与耗时**：`5/5` 断言通过，耗时 `3.03s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V06.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 拖拽穿越子元素 8 次全程保持 data-active=true 不闪烁 — 实测：`["true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "false", "true", "false"]`
  - [PASS] 移出容器与取消拖拽立即复位 data-active=false — 实测：`["true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "true", "false", "true", "false"]`
  - [PASS] 单次 drop 未产生重复导入请求（≤1 次 POST import） — 实测：`[1]`
  - [PASS] 导入被拒原因即时显示在界面上 — 实测：`"400 导入被拒绝：不是有效的采集报告 JSON（测试拒绝）（请求 req-v06）"`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V06.json`、`artifacts/motion/acceptance/browser/screenshots/V06-drag-reject-feedback.png`。
- **相关源码与测试文件**：`frontend/src/app/dragDrop.ts`、`frontend/src/features/validation/DeliveryStep.vue`、`EnvTargetStep.vue`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V07（P0）三步新建验证返回/刷新/失败再操作 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159 + 真实草稿 API（写入 vvpv4 后端测试草稿）与注入保存失败路由，往返步骤/刷新恢复/阻塞提示
- **结果计数与耗时**：`7/7` 断言通过，耗时 `10.91s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V07.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 步骤 1/2/3 多次往返后输入值保留（v-show 状态未丢） — 实测：`"motion-v07-保留标题-XYZ"`
  - [PASS] 当前步骤 aria-current 与 data-status 正确且展示下一步条件 — 实测：`""`
  - [PASS] 刷新页面后从服务端恢复草稿输入 — 实测：`"motion-v07-保留标题-XYZ"`
  - [PASS] 自动保存失败立即显示可恢复错误横幅（role=alert） — 实测：`"自动保存失败\n\n503 模拟存储暂不可用，请重试\n\n立即重试保存"`
  - [PASS] 恢复网络后点击重试保存成功清除错误横幅 — 实测：`""`
  - [PASS] 全流程未触发未包装的 smooth 滚动 — 实测：`0`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V07.json`、`artifacts/motion/acceptance/browser/screenshots/V07-draft-save-failure-banner.png`。
- **相关源码与测试文件**：`frontend/src/views/NewValidation.vue`、`frontend/src/features/validation/EnvTargetStep.vue`、`DeliveryStep.vue`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V08（P0）进度 0→连续目标→100/未知，快速换任务 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159 + 固定分片上传会话网络夹具驱动真实 `api.uploadArtifact` 与 `MotionProgress`（L2 明确标 SIMULATED），换任务/未知总量/完成态
- **结果计数与耗时**：`6/6` 断言通过，耗时 `6.25s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V08.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 传输中 progress.value/max 为有限数且不产生 NaN — 实测：`[0.0, 0.562]`
  - [PASS] finalize 阶段标题非空且明确为服务端校验与分析（修基线空标题） — 实测：`"服务端校验与分析"`
  - [PASS] finalize 阶段主进度为不定态（无 value、position=-1、不冒充 100% 完成） — 实测：`{"title": "服务端校验与分析", "detail": "字节已传完（8.0 MiB / 8.0 MiB），服务端正在哈希核验、安全分析与归档，全部通过后才会显示完成。（子阶段参考进度 43%）", "hasValue": false, "pos": -1, "mpState": "indeterminate", "mpComplete": "false"}`
  - [PASS] 详情文字说明字节已传完且校验中及真实子阶段参考进度 — 实测：`"字节已传完（8.0 MiB / 8.0 MiB），服务端正在哈希核验、安全分析与归档，全部通过后才会显示完成。（子阶段参考进度 43%）"`
  - [PASS] 真实 COMPLETED 后才进入完成态（上传完成提示或 100%） — 实测：`""`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V08.json`、`artifacts/motion/acceptance/browser/screenshots/V08-finalize-indeterminate-correct.png`。
- **相关源码与测试文件**：`frontend/src/components/ui/MotionProgress.vue`、`frontend/src/app/progressModel.ts`、`frontend/src/api.js`、`views/Products.vue`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V09（P0）3GB+ 真实授权制品，暂停、限速、断网恢复、校验失败 — **BLOCKED**

- **实际测试环境**：`REAL_ARTIFACT`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：REAL_ARTIFACT：本机生成 4.3GiB（4,616,613,683 B > 2^32）真实随机块二进制文件，在真实浏览器 + 真实 vvpv4 后端分片上传协议上实测；另注入 2MiB 错误 SHA-256 文件测服务端拒绝；公司商业专有授权包未提供故整项 BLOCKED
- **结果计数与耗时**：`13/13` 断言通过，耗时 `121.45s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V09.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 测试负载大小 > 4GiB 且 > 2^32（真实字节量级，非截断模拟） — 实测：`4617089843`
  - [PASS] 浏览器创建真实 4.3GiB 分片上传会话 — 实测：`{"session_id": "bd6a6100-1971-4637-a116-e78d6f7a82a4", "created_sessions": ["bd6a6100-1971-4637-a116-e78d6f7a82a4"]}`
  - [PASS] 限速生效：限速稳态窗口服务端吞吐显著低于未限速基准且持续推进（窗口内完成 ≥3 个分片） — 实测：`{"unthrottled_mib_s": 234.0, "throttled_mib_s": 1.33, "chunks_completed_in_window": 3, "window_seconds": 18.02}`
  - [PASS] 限速下 UI 进度为真实字节且不超过服务端已确认字节（无虚构进度） — 实测：`{"ui_value": 1241513984, "server_received_bytes": 1241513984, "text": "正在传输分片\n暂停传输\n\n已传 1.16 GiB / 4.30 GiB（26%）"}`
  - [PASS] 暂停后服务端已收分片保留、界面为已暂停且提供继续上传入口 — 实测：`{"received_bytes": 1258291200, "received_chunks": 150, "ui_phase": "paused"}`
  - [PASS] 断网期间进度不虚构完成（data-phase≠done 且 progress 未满载，服务端仍为未最终完成态） — 实测：`{"ui_during_offline": {"phase": "failed", "value": 1392508928, "max": 4617089843, "hasValue": true, "text": "失败\n从服务端已收分片续传\n\n已传 1.30 GiB / 4.30 GiB（30%） · 速率约 204.4 MiB/s"}, "server_state_during_offline": "UPLOADING", "offline_seconds": 5.2}`
  - [PASS] 断网重试耗尽后 UI 立即显示失败告警（role=alert）与「重试上传」入口且进度不冒充完成 — 实测：`{"error_text": "无法连接服务，请检查网络后重试。", "ui_phase": "failed", "ui_value": 1392508928}`
  - [PASS] 恢复网络点击重试后复用同一上传会话（未新建会话/未从零重传）且服务端已收字节不回退 — 实测：`{"created_session_count": 1, "session_id": "bd6a6100-1971-4637-a116-e78d6f7a82a4", "server_received_before_offline": 1392508928, "server_received_after_retry": 1509949440, "resumed_text": "正在传输分片\n从服务端已收分片续传\n暂停传输\n\n已传 1.41 GiB / 4.30 GiB（32%） · 速率约 222.9 MiB/s", "pre_offline_ui": {"phase": "upload", "value": 1384120320, "max": 4617089843, "hasValue": true,…`
  - [PASS] 全部字节传完后服务端校验阶段为不定态且明确说明未最终完成 — 实测：`{"phase": "finalize", "hasValue": false, "pos": -1, "text": "服务端校验与分析\n从服务端已收分片续传\n\n字节已传完（4.30 GiB / 4.30 GiB），服务端正在哈希核验、安全分析与归档，全部通过后才会显示完成。（子阶段参考进度 0%）"}`
  - [PASS] 后端会话终态 COMPLETED 且返回 artifact_id — 实测：`{"state": "COMPLETED", "artifact_id": 240}`
  - [PASS] 真实入库制品字节数与 SHA-256 与本地 4.3GiB 源文件精确一致 — 实测：`{"state": "ANALYZED_WITH_WARNINGS", "size_bytes": 4617089843, "sha_match": true}`
  - [PASS] 4.3GiB 限速/暂停/断网恢复全流程无未捕获 JS 异常 — 实测：`[]`
  - [PASS] 服务端真实 SHA-256 对错误哈希拒绝/失败，绝不入库为完成制品 — 实测：`{"complete_http_status": 202, "final_state": "FAILED", "error": {"message": "SHA-256 校验失败，已丢弃上传内容", "error_code": "CHECKSUM_MISMATCH"}}`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V09.json`、`artifacts/motion/acceptance/extended/screenshots/V09-throttled-upload-progress.png`、`artifacts/motion/acceptance/extended/screenshots/V09-paused-server-chunks-kept.png`、`artifacts/motion/acceptance/extended/screenshots/V09-during-network-offline.png`、`artifacts/motion/acceptance/extended/screenshots/V09-offline-error-alert-retry-btn.png`、`artifacts/motion/acceptance/extended/screenshots/V09-network-recovered-resuming-same-session.png`、`artifacts/motion/acceptance/extended/screenshots/V09-finalize-indeterminate-sup.png`、`artifacts/motion/acceptance/extended/screenshots/V09-done-sha-verified-sup.png`、`artifacts/motion/acceptance/extended/V09-commercial-precondition-blocked/manifest.json`、`artifacts/motion/acceptance/extended/V09-real-byte-protocol-subchecks/manifest.json`。
- **相关源码与测试文件**：`frontend/src/views/Products.vue`、`frontend/src/api.js`、`MotionProgress.vue`、`progressModel.ts`；后端既有上传会话协议（零改动）；测试：`scripts/e2e/motion_kvm_and_gates.py`、`scripts/e2e/motion_supplemental_real.py`。
- **限制/遗留与补测说明**：公司真实商业专有授权包/客户专有授权制品未提供（AGENTS.md §6『公司真实授权包…未提供时对应项 BLOCKED』与任务书 E04 第358行『客户制品缺失时，主流程实机项标 BLOCKED』）。本项没有用合成包冒充真实授权包 PASS；已在 4.3GiB（>2^32）真实字节浏览器上传上完成限速、暂停续传、断网告警与同会话恢复续传、服务端不定态校验、SHA-256 精确核验及错误哈希拒绝全部子项验证（全部 PASS）。

### V10（P0）Guest 创建、部署步骤、排队与等待人工 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，注入契约状态枚举 deployment-runs/Job 夹具渲染 StatusBadge 与阶段条，读取 computed animationName 与对比度（浅/深主题）
- **结果计数与耗时**：`6/6` 断言通过，耗时 `3.47s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V10.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 所有注入的契约/扩展状态均在真实页面渲染 — 实测：`[]`
  - [PASS] 仅真实忙碌态（RUNNING/CREATING）图标旋转，排队/在线/待人工/完成/取消/失败均静止 — 实测：`[]`
  - [PASS] 不出现英文原始状态码裸文本 — 实测：`[]`
  - [PASS] ONLINE 为静态 good 态显示「在线」而非 Loader — 实测：`{"state": "ONLINE", "busy": "false", "text": "在线", "anim": "none"}`
  - [PASS] 深色下四色状态徽标文字对比度 ≥ 4.5 — 实测：`[{"selector": ".status-badge[data-tone=good]", "found": true, "ratio": 7.53, "fg": "rgb(99, 214, 168)", "bg": "rgba(20,52,43,1)"}, {"selector": ".status-badge[data-tone=warn]", "found": true, "ratio": 8.15, "fg": "rgb(240, 191, 98)", "bg": "rgba(54,43,22,1)"}, {"selector": ".status-badge[data-tone=bad]", "found": true, "ratio": 6.85, "fg": "rgb(255, 139, 155…`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V10.json`、`artifacts/motion/acceptance/browser/screenshots/V10-status-badges-light.png`、`artifacts/motion/acceptance/browser/screenshots/V10-status-badges-dark.png`。
- **相关源码与测试文件**：`frontend/src/app/statusMap.ts`、`components/ui/StatusBadge.vue`、`features/workspace/WorkspaceStageStrip.vue`；测试：`scripts/e2e/motion_browser_a.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V11（P0）部署运行失败、取消、超时、重试、健康失败 — **PASS**

- **实际测试环境**：`REAL_KVM`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：REAL_KVM：真实 QEMU/KVM 隔离 Guest（ubuntu-22.04-kvm-2c4g）+ 真实 Worker/Job/编排状态机。测试命令均为无害内联 bash（exit 7 失败、sleep 120 取消、timeout_seconds=20 对 sleep 90 超时、http.server 8081 错误端口制造健康/入口失败），并在真实 xterm PTY 手工键入恢复命令。绝不在宿主执行用户脚本
- **结果计数与耗时**：`35/35` 断言通过，耗时 `565.84s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V11.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 真实 KVM Guest 部署命令 exit 7 后部署阶段真实进入 FAILED — 实测：`{"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "FAILED", "checks": "SKIPPED", "endpoints": "SKIPPED"}`
  - [PASS] 失败后工作区失败卡片 role=alert 立即可见且所有状态徽标停止旋转（无假忙碌） — 实测：`0`
  - [PASS] 失败详情可读（页面含失败与原因说明） — 实测：`"软件安装失败\n· 阶段：传输与部署\nDEPLOYMENT_FAILED\n错误码\nDEPLOYMENT_FAILED\n失败阶段\n传输与部署\n可恢复性\n需人工核对或新建尝试\n\n步骤失败: 预期失败部署命令 (exit=7, expected=0)\n\n恢复建议：失败步骤 预期失败部署命令；查看日志，修复后新建尝试（保留现场）\n\n诊断 ID（request_id）：\n33dbb03a43dc47f1b3d"`
  - [PASS] 重试/新建尝试对话框立即打开可交互 — 实测：`""`
  - [PASS] 新建尝试对话框 Esc 即时关闭 — 实测：`""`
  - [PASS] 取消测试任务预检就绪 — 实测：`[]`
  - [PASS] 真实 Guest 部署命令进入 RUNNING（可取消窗口） — 实测：`"进入 deploy RUNNING"`
  - [PASS] 取消任务触发局部 ConfirmDialog（确认取消任务）立即打开 — 实测：`""`
  - [PASS] 点击确认取消后局部确认框立即关闭（无 Promise 悬挂或弹窗残留） — 实测：`""`
  - [PASS] 取消请求到达 Worker 后 Job 真实迁移为 CANCELLED 且无残留 RUNNING 阶段 — 实测：`{"jobs": ["CANCELLED"], "stages": {"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "CANCELLED", "checks": "CANCELLED", "endpoints": "CANCELLED"}}`
  - [PASS] 取消完成后界面显示取消状态且忙碌旋转清零 — 实测：`{"hasCancelText": true, "busyBadges": 0}`
  - [PASS] V11 全流程无未捕获 JS 异常 — 实测：`{"ctx1": [], "ctx2": []}`
  - [PASS] 超时任务预检就绪（20s timeout_seconds 合法契约） — 实测：`[]`
  - [PASS] 真实 KVM 命令 sleep 90 在 timeout_seconds=20 被超时中断并标记 deploy FAILED（未跑满 90s） — 实测：`{"deploy": "FAILED", "running_seconds": 24.3}`
  - [PASS] 超时原因在持久化阶段/Job 事实中明确可读（含超过 20s/超时/Timeout 信息） — 实测：`"{\"stage\": \"deploy\", \"state\": \"FAILED\", \"job_id\": null, \"progress\": 55, \"counters\": {\"failed_step\": \"预期超时命令\", \"deployment_run_id\": 50}, \"error\": {\"message\": \"步骤失败: 预期超时命令 (exit=124, expected=0)\", \"error_code\": \"DEPLOYMENT_FAILED\"}, \"recovery_hint\": \"失败步骤 预期超时命令；查看日志，修复后新建尝试（保留现场）\", \"started_at\": \"2026-12-29T10:57:29.41458…`
  - [PASS] 超时失败在工作区 UI 即时可见（失败卡片/失败原因可读）且忙碌旋转清零、无未捕获 JS 异常 — 实测：`{"busy_badges": 0, "js_errors": [], "body_excerpt": "跳到主内容\n验证工作台\nA\nadmin\n验证\n验证工作台\n资产中心\n环境资产\n软件交付\n结果中心\n报告\n日志与诊断\n高级工具\n兼容性矩阵\n沙箱与终端\n部署与检查\n设置\n系统管理\nv4accept\n#1\nV4.1 独立验收项目\n/\n验证\n/\n验证工作台\n/\n验证工作区\nmotion-v11to-t_d59bde\n\nv4-customer-jammy_plain · 动效V11超时健康补测软件 1.0.0 · 当前尝试 #58（第 1 次）\n\n返回工作台\n编辑草稿\n刷新\n状态更新于 18:57:57\n任务 #90\n当前尝试 #58（第 1 …`
  - [PASS] 失败工作区 UI 提供「新建尝试/新建干净尝试」可点击入口 — 实测：`{"clicked": true, "visible_buttons": ["导出诊断", "", "查看诊断与处理建议", "新建尝试", "恢复/继续编排", "打开 Guest 终端", ""]}`
  - [PASS] UI 对话框确认新建尝试后产生全新独立 attempt_id（非复用旧尝试） — 实测：`{"old_attempt_id": 56, "new_attempt_id": 59}`
  - [PASS] UI 新建的第 2 次尝试在干净 Guest 真实重放执行（precheck/sandbox 成功、命令真实执行至 deploy 终态 FAILED） — 实测：`{"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "FAILED", "checks": "SKIPPED", "endpoints": "SKIPPED"}`
  - [PASS] UI 显示第 2 次新尝试的失败结果且不再残留 RUNNING/旧忙碌态 — 实测：`{"has_attempt2_subtitle": true, "busy": 0}`
  - [PASS] 修复命令后新建第 3 次尝试真实执行成功（deploy SUCCEEDED，attempt_id 与 #1/#2 均不同） — 实测：`{"attempt_ids": [56, 59, 60], "stages": {"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "SUCCEEDED", "endpoints": "SUCCEEDED"}}`
  - [PASS] 修复重试成功后 UI 立即切换为当前第 3 次尝试且无旧失败卡片残留、无忙碌旋转、迟到轮询不覆盖（无旧回调污染） — 实测：`{"cur_attempt_backend": 60, "expected": 60, "failure_cards": 0, "busy": 0}`
  - [PASS] 重试子场景浏览器全程无未捕获 JS 异常 — 实测：`{"r": [], "r3": []}`
  - [PASS] 健康/入口失败场景真实部署命令成功（deploy SUCCEEDED）但 8080 健康检查真实失败（checks FAILED）且入口探测不误报 SUCCEEDED — 实测：`{"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "FAILED", "endpoints": "FAILED"}`
  - [PASS] 健康/检查失败首阶段为 checks 时后端按契约开放「重新执行检查 retry-check」恢复动作且不提前放行重装 — 实测：`{"allowed_actions": ["new-attempt", "open-terminal", "retry-check", "view-diagnostics"], "aggregate_state": "FAILED", "contract_note": "state_contract.py:603-605 checks 失败时仅开放 retry-check，retry-endpoint 待检查通过后开放"}`
  - [PASS] 健康/入口失败时 UI 如实呈现未成功状态且不开放业务签验、不误显示已签验横幅 — 实测：`{"sign_enabled": false, "signed_banner": 0}`
  - [PASS] 真实 KVM xterm PTY 手工键入命令启动 8080 服务后 Guest 内 curl 实测返回 HTTP 200（MANUAL_HTTP_8080=200） — 实测：`"00.1.157\n  Swap usage:   0%\nExpanded Security Maintenance for Applications is not enabled.\n0 updates can be applied immediately.\nEnable ESM Apps to receive additional future security updates.\nSee https://ubuntu.com/esm or run: sudo pro status\nThe list of available updates is more than a week old.\nTo check for new updates run: sudo apt update\nFailed …`
  - [PASS] 健康失败恢复动作「重新执行检查」在 UI 可直接触发（不重复安装部署） — 实测：`{"visible_buttons": ["导出诊断", "", "重新执行检查", "查看诊断", "新建尝试", "打开 Guest 终端"], "action_body": {"action": "retry-check", "attempt_id": 61, "run_id": 53, "job_id": 721, "generation": 2, "check_generation": 2, "signoff_state": "UNSIGNED", "duplicate": false}}`
  - [PASS] UI 触发重新执行检查后，Guest 内 8080 服务健康检查真实迁移为 SUCCEEDED — 实测：`{"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "SUCCEEDED", "endpoints": "FAILED"}`
  - [PASS] 健康检查复检通过后后端按契约开放「重新探测入口 retry-endpoint」恢复动作 — 实测：`{"allowed_actions": ["new-attempt", "open-terminal", "retry-endpoint", "view-diagnostics"], "stages": {"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "SUCCEEDED", "endpoints": "FAILED"}, "aggregate_state": "FAILED"}`
  - [PASS] 入口恢复动作「重新探测入口」在 UI 可直接触发并返回服务端探测结果 — 实测：`{"visible_buttons": ["导出诊断", "", "重新探测入口", "查看诊断", "打开 Guest 终端", "新建尝试"], "endpoint_stage": "SUCCEEDED"}`
  - [PASS] UI 触发重新探测入口后 endpoints 阶段真实迁移为 SUCCEEDED（不重复安装） — 实测：`{"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "SUCCEEDED", "endpoints": "SUCCEEDED"}`
  - [PASS] 入口记录 probe_status 真实变为 REACHABLE — 实测：`{"id": 45, "project_id": 1, "attempt_id": 61, "sandbox_id": 64, "deployment_run_id": 53, "name": "Web 应用入口 8080", "protocol": "http", "guest_host": "127.0.0.1", "port": 8080, "path": "/", "source": "declared", "probe_status": "REACHABLE", "probe_detail": {"health": {"state": "PASS", "http_status": 200}, "layers": [{"layer": "sandbox", "detail": "验证环境运行中（kvm，…`
  - [PASS] 通过 session-ticket 打开固定 origin 能真实访问手工 PTY 启动的 Guest 8080 HTTP 服务（HTTP 200 目录页） — 实测：`{"status": 200, "url": "http://004607881d721c75cc7d.verify-v4.localhost:19290/", "body_excerpt": "Directory listing for /\n.bash_history\n.bash_logout\n.bashrc\n.cache/\n.profile\n.ssh/\n.sudo_as_admin_successful"}`
  - [PASS] 恢复后工作区 UI 同步显示健康/入口成功且无失败卡片/无忙碌旋转，浏览器全程无未捕获 JS 异常 — 实测：`{"busy": 0, "fail_cards": 0, "errs": [], "body_len": 1562}`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V11.json`、`artifacts/motion/acceptance/extended/screenshots/V11-failure-card.png`、`artifacts/motion/acceptance/extended/screenshots/V11-new-attempt-dialog.png`、`artifacts/motion/acceptance/extended/screenshots/V11-cancel-confirm-dialog.png`、`artifacts/motion/acceptance/extended/screenshots/V11-cancelled-terminal-ui.png`、`artifacts/motion/acceptance/extended/screenshots/V11-timeout-failure-ui.png`、`artifacts/motion/acceptance/extended/screenshots/V11-retry-ui-new-attempt2-replayed.png`、`artifacts/motion/acceptance/extended/screenshots/V11-retry-attempt3-fixed-succeeded-ui.png`、`artifacts/motion/acceptance/extended/screenshots/V11-health-endpoint-failed-not-signed.png`、`artifacts/motion/acceptance/extended/screenshots/V11-manual-pty-command-http200.png`、`artifacts/motion/acceptance/extended/screenshots/V11-manual-recovered-origin-opened.png`、`artifacts/motion/acceptance/extended/screenshots/V11-health-recovered-workspace-ui.png`、`artifacts/motion/acceptance/extended/V11-supplemental-real-kvm/manifest.json`。
- **相关源码与测试文件**：`views/TaskWorkspace.vue`、`features/workspace/useWorkspaceActions.ts`、`WorkspaceFailureCard.vue`、`WorkspaceStageStrip.vue`、`GuestTerminal.vue`；测试：`scripts/e2e/motion_kvm_and_gates.py`、`scripts/e2e/motion_supplemental_real.py`。
- **限制/遗留与补测说明**：真实 KVM Guest 与真实平台后端/PTY 执行；测试后统一清理自建沙箱并核验 virsh 域数与 active 资源为 0

### V12（P0）自动/手工执行、真实链接访问、验收 — **PASS**

- **实际测试环境**：`REAL_KVM`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：REAL_KVM：真实 KVM 标准非诊断链（precheck→plan→sandbox→repro→deploy→checks→endpoints），Guest 内 python3 HTTP 服务，session-ticket → 稳定非秘密 origin（HttpOnly Cookie）访问，POST/GET 业务数据写读回，全局确认框签验、不可变报告与诊断导出离线校验
- **结果计数与耗时**：`15/15` 断言通过，耗时 `85.03s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V12.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 真实 KVM 自动创建 Guest → 命令部署 → 自动检查/探测完成且部署成功 — 实测：`{"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "SUCCEEDED", "endpoints": "SUCCEEDED"}`
  - [PASS] 平台生成真实应用入口记录 — 实测：`{"id": 43, "project_id": 1, "attempt_id": 49, "sandbox_id": 52, "deployment_run_id": null, "name": "Web 演示入口", "protocol": "http", "guest_host": "127.0.0.1", "port": 8080, "path": "/", "source": "declared", "probe_status": "REACHABLE", "probe_detail": {"health": {"state": "PASS", "http_status": 200}, "layers": [{"layer": "sandbox", "detail": "验证环境运行中（kvm，复现门…`
  - [PASS] 真实入口链接在浏览器打开并返回真实 Guest 应用内容（MOTION-KVM-APP-OK） — 实测：`{"final_url": "http://554946710450ff58038a.verify-v4.localhost:19290/", "body": "MOTION-KVM-APP-OK\n\nreal guest http service"}`
  - [PASS] 真实业务 POST 写入记录并在刷新页面后从 Guest 读回（business-data 真实成立） — 实测：`{"write_status": 201, "found_after_reload": true}`
  - [PASS] 固定 stable origin 可复用访问同一应用 — 实测：`"http://554946710450ff58038a.verify-v4.localhost:19290/"`
  - [PASS] 应用入口页面加载无未捕获 JS 异常 — 实测：`[]`
  - [PASS] HTTP 可达后未签验前界面明确显示未签验中性提示（不冒充已通过） — 实测：`"UNSIGNED"`
  - [PASS] 完成必测项后 UI「提交业务签验」按钮开放（canSignFacts 满足） — 实测：`""`
  - [PASS] 提交业务签验弹出全局确认框（原生 top layer） — 实测：`""`
  - [PASS] 签验提交后 UI 立即显示已签验固定代次横幅（signoff-signed）且状态不旋转 — 实测：`""`
  - [PASS] 已签验通过后生成真实报告（返回 report_id/version/verdict） — 实测：`{"report_id": 9, "raw_keys": ["report_id", "version", "verdict", "path", "sha256"], "version": 1, "verdict": "PASS_IN_SCOPE"}`
  - [PASS] 报告列表接口可查到新生成报告 — 实测：`{"rep_id": 9}`
  - [PASS] 真实任务诊断导出包生成成功（SUCCEEDED） — 实测：`"SUCCEEDED"`
  - [PASS] 下载的真实诊断包通过 scripts/ci/verify_diagnostic_export.py 离线校验（exit 0） — 实测：`{"rc": 0, "tail": "{\n  \"ok\": true,\n  \"zip_path\": \"D:\\\\MyPersonalFile\\\\MyStudyFile\\\\AI\\\\MyCode\\\\SoftwareValidatePlatform\\\\artifacts\\\\motion\\\\acceptance\\\\extended\\\\v12-diagnostic-export.zip\",\n  \"zip_sha256\": \"b47baa3b07354083a37e2eb1cf882e4e7d15e35c5e17b0c9e7dececa45b64c78\",\n  \"zip_size_bytes\": 43142,\n  \"export_id\": \"f6a…`
  - [PASS] 任务工作区全流程无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V12.json`、`artifacts/motion/acceptance/extended/screenshots/V12-real-app-origin-opened.png`、`artifacts/motion/acceptance/extended/screenshots/V12-unsigned-before-acceptance.png`、`artifacts/motion/acceptance/extended/screenshots/V12-signed-immutable-banner.png`、`artifacts/motion/acceptance/extended/screenshots/V12-report-listed-ui.png`、`artifacts/motion/acceptance/extended/v12-diagnostic-export.zip`、`artifacts/motion/acceptance/extended/v12-diagnostic-verify.log`。
- **相关源码与测试文件**：`views/TaskWorkspace.vue`、`WorkspaceAcceptance.vue`、`components/domain/ApplicationAccessPanel.vue`、`features/diagnostics/ExportPanel.vue`；后端既有编排/入口/签验/报告/诊断导出契约；测试：`scripts/e2e/motion_kvm_and_gates.py`。
- **限制/遗留与补测说明**：真实 KVM Guest 与真实平台后端/PTY 执行；测试后统一清理自建沙箱并核验 virsh 域数与 active 资源为 0

### V13（P0）终端持续输入、PTY resize、标签快切 — **PASS**

- **实际测试环境**：`REAL_KVM`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：REAL_KVM：真实 KVM Guest 的 xterm PTY WebSocket 会话（`motion_terminal_pty.py`），3 轮键盘输入回显 + 输出突发 + 侧栏折叠/展开与标签切走重连
- **结果计数与耗时**：`3/3` 断言通过，耗时 `0.0s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V13.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 真实 KVM PTY 3 轮键盘输入回显全部验证成功 — 实测：`3`
  - [PASS] 侧栏折叠与窗口 resize 下会话持续存活且 resize 帧经去重收敛（每 10s ≤ 基线 72 帧） — 实测：`[66, 64, 64]`
  - [PASS] 终端面板切走再切回无未捕获异常且可重新连接会话 — 实测：`""`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V13.json`、`artifacts/motion/terminal/after/result.json`。
- **相关源码与测试文件**：`frontend/src/components/domain/GuestTerminal.vue`、`motion.css`；测试：`scripts/e2e/motion_terminal_pty.py`、`scripts/e2e/motion_kvm_and_gates.py`。
- **限制/遗留与补测说明**：真实 KVM Guest 与真实平台后端/PTY 执行；测试后统一清理自建沙箱并核验 virsh 域数与 active 资源为 0

### V14（P0）实时日志/审计高密度查询、筛选、导出、快速切任务 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，SSE 实时流与高密度审计筛选/分页/导出任务状态路由夹具 + 真实组件流式缓冲逻辑，快速切任务隔离断言
- **结果计数与耗时**：`7/7` 断言通过，耗时 `20.91s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V14.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 实时日志 <pre> 无入场/行过渡动画，且无逐行 DOM 卡片 — 实测：`{"transition": "all", "dur": "0s", "anim": "none", "cards": 1}`
  - [PASS] 用户上翻查看历史时新日志到达不抢滚动位置（scrollTop 保持 0） — 实测：`0`
  - [PASS] 「只看失败」筛选 chip 切换后 aria-pressed 更新 — 实测：`"true"`
  - [PASS] 2000 行高密度列表全量渲染且只看失败筛选后真实减少、无页面横向溢出 — 实测：`{"all": 2000, "fail": 999, "overflow": 0}`
  - [PASS] QUEUED 导出为不定进度条且排队图标不旋转 — 实测：`{"mpState": "indeterminate", "badge": "排队中", "anim": "none"}`
  - [PASS] 导出全部进入终态后自动轮询定时器停止（无空转请求） — 实测：`{"before": 5, "after": 5}`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V14.json`、`artifacts/motion/acceptance/browser/screenshots/V14-export-succeeded-terminal.png`。
- **相关源码与测试文件**：`features/diagnostics/LogViewerDialog.vue`、`EventTable.vue`、`ExportPanel.vue`、`features/workspace/WorkspaceLogs.vue`、`components/domain/DeploymentSteps.vue`；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V15（P0）慢网络、缓存刷新、空、失败、重连 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，路由延迟/断网失败/重试恢复拦截，缓存数据保留与 FreshnessBar stale 提示、空态/权限/错误区分
- **结果计数与耗时**：`7/7` 断言通过，耗时 `13.72s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V15.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 慢请求期间不误报错误、不白屏 — 实测：`""`
  - [PASS] 503 失败立即显示 role=alert 错误与重试入口 — 实测：`"503 模拟诊断存储暂不可用\n重试查询"`
  - [PASS] 恢复后点击重试清除错误状态 — 实测：`""`
  - [PASS] 无结果查询不显示为加载错误（空与错误分离） — 实测：`""`
  - [PASS] 断网时工作台显示「网络连接已断开/状态已过期」且不静默假进度 — 实测：`"网络连接已断开（保留当前已显示数据）\n最后成功更新 18:25:16 · 无法连接服务，请检查网络后重试。\n立即重试"`
  - [PASS] 网络恢复后 FreshnessBar 过期提示消失 — 实测：`""`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V15.json`、`artifacts/motion/acceptance/browser/screenshots/V15-query-error-with-retry.png`、`artifacts/motion/acceptance/browser/screenshots/V15-workspace-offline-stale.png`。
- **相关源码与测试文件**：`frontend/src/app/useFreshness.ts`、`components/ui/FreshnessBar.vue`、`StatePanel.vue`、`Skeleton.vue`、`styles/v4-system.css`、`app/useAutoRefresh.js`；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V16（P1）数字/图表/筛选/分页 + 600/2000 行 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159 + 同源静态代理（`motion_static_proxy.py`），`?tab=audit` 真实渲染 600/2000 个 `<tr>` 并断言初始行数防空气夹具，快速切换 outcome 与分页大小，零值柱图几何测量
- **结果计数与耗时**：`6/6` 断言通过，耗时 `7.28s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V16.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] count=0 的时间桶柱高严格为 0（消除基线 4px 假柱），非零柱正常显示 — 实测：`[0, 52, 0]`
  - [PASS] count=0 横向条视觉宽度为 0 且数字标签仍为真实 0 — 实测：`{"heights": [0, 52, 0], "segW": [0, 130.6, 0, 130.6], "nums": ["0", "8", "0", "6"], "numVariant": "tabular-nums"}`
  - [PASS] 统计数字使用等宽数字 tabular-nums — 实测：`"tabular-nums"`
  - [PASS] 390px 诊断页无横向溢出（修基线 313px 溢出） — 实测：`0`
  - [PASS] 2000 行负载全量与 FAILED 筛选行数真实变化且几何稳定不溢出 — 实测：`{"all": 2000, "fail": 333, "overflow": 0}`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V16.json`、`artifacts/motion/acceptance/browser/screenshots/V16-charts-real-zero-bars.png`、`artifacts/motion/acceptance/browser/screenshots/V16-diagnostics-390-no-overflow.png`。
- **相关源码与测试文件**：`features/diagnostics/SummaryCharts.vue`、`EventTable.vue`、`components/ui/Pagination.vue`、`styles/style.css`；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V17（P0）OS reduced motion 动态开关 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，Playwright `emulate_media(reduced_motion='reduce'/'no-preference')` 运行中动态切换 OS 减少动效偏好
- **结果计数与耗时**：`8/8` 断言通过，耗时 `1.38s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V17.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 默认（no-preference）忙碌图标正常旋转 — 实测：`"motion-spin"`
  - [PASS] 动态开启 reduced-motion 后旋转动画立即停止（animationName=none） — 实测：`{"anim": "none", "busyText": "运行中", "maxTransMs": 0.01}`
  - [PASS] 忙碌语义仍由文字与静态图标完整表达 — 实测：`"运行中"`
  - [PASS] 交互过渡时长降至近 0ms — 实测：`0.01`
  - [PASS] reduced-motion 下弹窗打开立即完全不透明（无透明残留/可点击隐患） — 实测：`"1"`
  - [PASS] reduced-motion 下导航与弹窗功能完整可用 — 实测：`""`
  - [PASS] 动态关闭 reduced-motion 后忙碌旋转恢复 — 实测：`"motion-spin"`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V17.json`、`artifacts/motion/acceptance/browser/screenshots/V17-reduced-motion-restored.png`。
- **相关源码与测试文件**：`frontend/src/styles/motion.css`、`frontend/src/app/motion.ts`、`app/motion.ts` 相关 composable；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V18（P1）深色/浅色/跟随系统及高对比 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，`prefers-color-scheme` 深/浅系统模拟 + localStorage 手动 light/dark/system + `forced_colors='active'` 高对比，WCAG 相对亮度对比度公式实测与多页面截图
- **结果计数与耗时**：`15/15` 断言通过，耗时 `7.44s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V18.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 默认保持浅色主题（不突变老用户默认） — 实测：`{"theme": "light", "cs": "light"}`
  - [PASS] 账号菜单内提供主题切换控件（浅/深/跟随系统） — 实测：`""`
  - [PASS] 切换深色立即生效并本地持久化且 color-scheme=dark — 实测：`{"theme": "dark", "cs": "dark", "ls": "dark", "bg": "rgb(15, 22, 34)"}`
  - [PASS] 深色 dashboard 核心表面/状态徽标/按钮/输入框对比度 ≥ 4.5 — 实测：`[{"selector": "body", "found": true, "ratio": 15.39, "fg": "rgb(230, 237, 247)", "bg": "rgba(15,22,34,1)"}, {"selector": ".workbench-sidebar", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": ".surface", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": ".statu…`
  - [PASS] 深色 dashboard 无页面横向溢出 — 实测：`0`
  - [PASS] 深色 products 核心表面/状态徽标/按钮/输入框对比度 ≥ 4.5 — 实测：`[{"selector": "body", "found": true, "ratio": 15.39, "fg": "rgb(230, 237, 247)", "bg": "rgba(15,22,34,1)"}, {"selector": ".workbench-sidebar", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": ".surface", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": ".statu…`
  - [PASS] 深色 products 无页面横向溢出 — 实测：`0`
  - [PASS] 深色 diagnostics 核心表面/状态徽标/按钮/输入框对比度 ≥ 4.5 — 实测：`[{"selector": "body", "found": true, "ratio": 15.39, "fg": "rgb(230, 237, 247)", "bg": "rgba(15,22,34,1)"}, {"selector": ".workbench-sidebar", "found": true, "ratio": 13.92, "fg": "rgb(230, 237, 247)", "bg": "rgba(22,32,46,1)"}, {"selector": ".status-badge[data-tone=good]", "found": true, "ratio": 7.53, "fg": "rgb(99, 214, 168)", "bg": "rgba(20,52,43,1)"}, {…`
  - [PASS] 深色 diagnostics 无页面横向溢出 — 实测：`0`
  - [PASS] 刷新后首屏绘制前即解析为 dark（无浅色闪白 FOUC） — 实测：`"dark"`
  - [PASS] system 模式随系统 prefers-color-scheme 动态切换 dark↔light 无需刷新 — 实测：`{"dark": "dark", "light": "light"}`
  - [PASS] 深色主题与系统 reduced-motion 独立生效 — 实测：`{"theme": "dark", "rm": true}`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
  - [PASS] forced-colors 高对比模式下键盘焦点轮廓保留可见 — 实测：`{"outline": "solid", "ow": "2px"}`
  - [PASS] forced-colors 页面无横向溢出 — 实测：`0`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V18.json`、`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-dashboard.png`、`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-products.png`、`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-diagnostics.png`、`artifacts/motion/acceptance/browser/screenshots/V18-forced-colors.png`。
- **相关源码与测试文件**：`frontend/src/styles/tokens.css`、`frontend/src/app/theme.ts`、`frontend/index.html`（防闪白内联脚本）、`tokens.css` 语义 token 覆盖的各组件样式；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V19（P1）390、768、1366/1440、1920、125%/150% 缩放及短窗 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，视口矩阵 390×844 / 768×1024 / 1366×768 / 1440×900 / 1920×1080、DPR 1.25/1.5（125%/150% 缩放等价）及短高度窗口，弹窗越界与横向滚动测量
- **结果计数与耗时**：`4/4` 断言通过，耗时 `36.88s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V19.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 390x844 (dpr=1.0) 弹窗不越出视口 — 实测：`{"top": 266.09375, "bottom": 577.890625, "left": 16, "right": 374, "ih": 844, "iw": 390}`
  - [PASS] 1366x768 (dpr=1.0) 弹窗不越出视口 — 实测：`{"top": 220.09375, "bottom": 547.890625, "left": 423, "right": 943, "ih": 768, "iw": 1366}`
  - [PASS] 1366x500 (dpr=1.0) 弹窗不越出视口 — 实测：`{"top": 86.09375, "bottom": 413.890625, "left": 423, "right": 943, "ih": 500, "iw": 1366}`
  - [PASS] 全部 11 组视口/缩放/断点 × 3 页（33 次页面加载）均无页面级横向溢出（>1px 为溢出） — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V19.json`、`artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-390x844-dpr1.0.png`、`artifacts/motion/acceptance/browser/screenshots/V19-vp-390x844-dpr1.0-diagnostics.png`、`artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-1366x768-dpr1.0.png`、`artifacts/motion/acceptance/browser/screenshots/V19-vp-1920x1080-dpr1.0-dashboard.png`、`artifacts/motion/acceptance/browser/screenshots/V19-vp-1366x500-dpr1.0-dashboard.png`、`artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-1366x500-dpr1.0.png`。
- **相关源码与测试文件**：`frontend/src/styles/shell.css`、`style.css`、`styles/motion.css`、`views/DiagnosticsCenter.vue`、`SummaryCharts.vue`；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V20（P0）旧浏览器、禁用不支持新 CSS/JS 的能力 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，通过 `add_init_script` 在页面脚本运行前删除/禁用 `AbortSignal.any`、`AbortSignal.timeout`、`signal.throwIfAborted` 等新 JS 能力与部分新 CSS 特性检测，验证安全立即退化
- **结果计数与耗时**：`6/6` 断言通过，耗时 `3.41s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V20.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 禁用 AbortSignal.any/timeout/throwIfAborted 后真实登录与首屏 API 加载成功 — 实测：`"http://127.0.0.1:19288/projects/1/dashboard"`
  - [PASS] products 真实后端列表数据正常渲染（fallback 超时与组合 signal 正常工作） — 实测：`16`
  - [PASS] 快切路由取消请求后最终到达 products 且无 TypeError — 实测：`"http://127.0.0.1:19288/projects/1/products"`
  - [PASS] 弹窗入场不依赖 starting-style，立即可见可交互 — 实测：`"1"`
  - [PASS] 关闭后无透明残留壳体拦截下层点击（无幽灵点击层） — 实测：`{"open": false, "hitIsDialog": false}`
  - [PASS] 全程无未捕获 JS 异常（回退路径完备） — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V20.json`。
- **相关源码与测试文件**：`frontend/src/app/request-scope.ts`、`api.js`、`app/overlay-stack.ts`、`app/motion.ts`、`styles/motion.css`（纯 CSS 关键帧不依赖 @starting-style）；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V21（P0）真实浏览器同条件性能 A/B + 长时运行 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：L2_BROWSER_SIMULATED（非夹具 API 透传真实后端）+ REAL_KVM PTY 对比：同一 `motion_perf.py` SHA256（253df072…），基线 dist-baseline-preserved 与改造后 dist-serve 分别在同一 `motion_static_proxy.py --stream-rate 200` 下各 3 轮测量；trace 用同一端口顺序运行避免互相争用
- **结果计数与耗时**：`3/3` 断言通过，耗时 `0.01s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V21.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] A/B 使用完全相同的基准脚本（benchmark_script_sha256 一致） — 实测：`{"base": "253df0724e1a52a129db074ae398275cd6c1cfcb20afc4daff0ca7bfa56fefa3", "after": "253df0724e1a52a129db074ae398275cd6c1cfcb20afc4daff0ca7bfa56fefa3"}`
  - [PASS] 全部场景达到参考阈值或无显著新增回归且负载真实生效（无负载空跑） — 实测：`[]`
  - [PASS] 终端 PTY resize 帧数不高于基线且真实回显正常 — 实测：`{"before_resize_frames_avg": 72.0, "after_resize_frames_avg": 64.667, "before_layouts_avg": 370.667, "after_layouts_avg": 336.667}`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V21.json`、`artifacts/motion/acceptance/extended/perf-ab-table.md`、`artifacts/motion/acceptance/extended/perf-ab-full.json`、`artifacts/motion/perf-trace/perf-bottleneck-attribution.md`、`artifacts/motion/perf-trace/full-e03-metrics.json`、`artifacts/motion/perf/after/manifest.json`。
- **相关源码与测试文件**：`scripts/e2e/motion_perf.py`（脚本哈希前后一致未改）、`scripts/e2e/motion_perf_trace.py`、`scripts/e2e/motion_static_proxy.py`、`scripts/e2e/motion_terminal_pty.py`；对比器：`scripts/e2e/motion_kvm_and_gates.py`。
- **限制/遗留与补测说明**：基线 `dist-baseline-preserved` 与改造后 `dist-serve` 在同一 `motion_perf.py` 哈希与同一 `motion_static_proxy` 下测量；含 trace 与瓶颈归因报告

### V22（P0）反复操作至少 100 次，卸载/登出/撤权 — **PASS**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：真实栈 Chromium 159，连续 ≥100 次快速开关/路由/菜单操作、组件卸载、登出与 401/权限撤销模拟，采集 JSEventListeners/堆/定时器/dialog 残留与跨权限 DOM 残留
- **结果计数与耗时**：`9/9` 断言通过，耗时 `5.53s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/browser/results/V22.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 100 次开关弹窗后 0 个 dialog 残留打开 — 实测：`""`
  - [PASS] 100 次开关后事件监听器无异常增长（增量 ≤ 8） — 实测：`{"before": {"JSEventListeners": 122, "Nodes": 1001, "JSHeapUsedSize": 3956696}, "after": {"JSEventListeners": 122, "Nodes": 1001, "JSHeapUsedSize": 4381224}, "delta": 0}`
  - [PASS] 100 次开关 GC 后堆内存增长 < 4MB — 实测：`0.405`
  - [PASS] 100 次快速开合移动抽屉后关闭态稳定、inert=true、遮罩不拦截指针 — 实测：`{"open": false, "inert": true, "ovPe": "none", "ovVis": "hidden"}`
  - [PASS] 撤权前敏感日志确实在页面显示（前置条件确认） — 实测：`""`
  - [PASS] 撤权/401 立即卸载整个工作台（无退场动画延迟）且回到登录页 — 实测：`""`
  - [PASS] 撤权后 DOM 中敏感日志与事件详情文本零残留 — 实测：`""`
  - [PASS] 本地 token 立即清除 — 实测：`""`
  - [PASS] 无未捕获 JS 异常 — 实测：`[]`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/browser/results/V22.json`、`artifacts/motion/acceptance/browser/screenshots/V22-after-revocation-login-clean.png`。
- **相关源码与测试文件**：`frontend/src/app/overlay-stack.ts`、`ConfirmDialog.vue`、`AppShell.vue`、`useFreshness.ts`、`request-scope.ts`、`app/App.vue`；测试：`scripts/e2e/motion_browser_b.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V23（P0）完整 typecheck/lint/unit/build/适用 CI — **PASS**

- **实际测试环境**：`UNIT`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：Windows PowerShell 5 官方 CI `scripts/ci/check.ps1`（独立一次性测试库 `vvp_test_motionci` 符合 `^vvp_test(_[a-z0-9]+)?$`，测试后 DROP）+ 隔离 outDir 构建（不覆盖运行栈挂载的 `frontend/dist`）+ ruff/pytest/Go vet+test/typecheck/lint/Vitest/governance/openapi/防篡改 self-test
- **结果计数与耗时**：`4/4` 断言通过，耗时 `366.42s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V23.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - [PASS] 仓库官方 Windows CI 门禁脚本 scripts/ci/check.ps1 全流程 exit 0（pytest+ruff+治理+openapi+诊断校验+前端全套） — 实测：`0`
  - [PASS] git diff --check 无空白/冲突标记问题 — 实测：`""`
  - [PASS] governance_scan.py --check 单独复跑 exit 0 — 实测：`0`
  - [PASS] 前端 eslint 单独复跑通过 — 实测：`""`
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V23.json`、`artifacts/motion/acceptance/extended/ci-check-full.log`、`artifacts/motion/acceptance/extended/governance-scan-check.log`。
- **相关源码与测试文件**：`scripts/ci/check.ps1`、`scripts/ci/governance_scan.py`、`scripts/ci/capture_baseline.py`、`frontend/src/app/motion-governance.spec.ts`；测试：`scripts/e2e/motion_kvm_and_gates.py`。
- **限制/遗留与补测说明**：无（单测/CI/浏览器证据见上）

### V24（P1）目标用户连续完成实际任务并看片 — **BLOCKED**

- **实际测试环境**：`L2_BROWSER_SIMULATED`；执行起点 origin `见对应结果 JSON / runner 配置`（独立 `vvpv4` 栈网关 `http://127.0.0.1:19288`、真实后端与 PostgreSQL、KVM 节点 `vvp-lab-v4`）。
- **输入条件与测试步骤摘要**：外部真人前置：任务书 E04/V24 与 AGENTS.md §6 要求 3 位非研发目标用户实操；当前会话只有 AI，无可用真人，禁止 AI 自评或脚本模拟点击冒充
- **结果计数与耗时**：`外部前置未执行` 断言通过，耗时 `0.8s`。
- **结果 JSON 与 manifest**：`artifacts/motion/acceptance/extended/results/V24.json`（全部 manifest 已经 `acceptance-manifest.schema.json` 校验并纳入 `artifacts/motion/evidence-sha256.json`）。
- **逐条关键断言与实测结果**：
  - 未产生断言列表（状态 `BLOCKED`；原因见说明）。
- **录屏/截图/日志/trace 等证据路径**：`artifacts/motion/acceptance/extended/results/V24.json`、`artifacts/motion/acceptance/extended/human-eval-kit/主持人指引与补测步骤.md`、`artifacts/motion/acceptance/extended/human-eval-kit/理解核对问卷.md`、`artifacts/motion/acceptance/extended/human-eval-kit/evaluation-form.csv`、`artifacts/motion/acceptance/extended/human-eval-kit/离线计时与记录工具.html`、`artifacts/motion/acceptance/extended/V24-human-blocked/manifest.json`。
- **相关源码与测试文件**：补测工具包 `artifacts/motion/acceptance/extended/human-eval-kit/`（主持人指引、理解核对问卷、evaluation-form.csv、离线计时 HTML）；记录脚本：`scripts/e2e/motion_kvm_and_gates.py` v24。
- **限制/遗留与补测说明**：任务书 E04/V24 与 AGENTS.md §6 要求 3 位非研发真人组织实操并核对理解；禁止 AI 自评或脚本模拟点击替代真人。当前会话无可用真人，故如实标 BLOCKED。已交付可离线直接执行的主持人指引、理解核对问卷、CSV 记录表与离线计时 HTML 工具。

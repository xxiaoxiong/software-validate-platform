# 动效与交互升级 — V01–V24 逐项验收记录（motion-acceptance）

> 与 V4.1 `acceptance.md`（D01–D45）完全独立，不改写历史验收结果。本表由 `scripts/e2e/motion_merge_results.py` 根据 `artifacts/motion/acceptance/` 下真实 `results/V*.json` 自动生成。  
> 判定规则：P0 任一 FAIL 不得宣称交付完成；真人或外部资源不足时如实 `BLOCKED` 并给出补测工具包与步骤，绝不以合成夹具冒充真实生产验收或 AI 冒充真人。

| 验收 ID | 优先级 | 场景摘要 | 状态 | 模式 | 关键实测断言与结果 | 证据路径 | 限制 / 说明 |
|---|---|---|---|---|---|---|---|
| V01 | P0 | 页面切换、返回、快速路由/项目切换 | **PASS** | L2_BROWSER_SIMULATED | 通过 9/9 项断言（9/9） | `artifacts/motion/acceptance/browser/screenshots/V01-products-query-preserved.png` | — |
| V02 | P0 | 390px 导航展开中关闭、关闭中打开，越过实际断点 | **PASS** | L2_BROWSER_SIMULATED | 通过 14/14 项断言（14/14） | `artifacts/motion/acceptance/browser/screenshots/V02-mobile-nav-open-390.png` | — |
| V03 | P0 | 普通确认窗、嵌套弹窗、Esc、快速反复开启 | **PASS** | L2_BROWSER_SIMULATED | 通过 11/11 项断言（11/11） | `artifacts/motion/acceptance/browser/screenshots/V03-modal-create-project.png`、`artifacts/motion/acceptance/browser/screenshots/V03-modal-dark-theme.png` | — |
| V04 | P0 | 诊断抽屉切换事件、快速开闭、关闭日志 | **PASS** | L2_BROWSER_SIMULATED | 通过 11/11 项断言（11/11） | `artifacts/motion/acceptance/browser/screenshots/V04-log-modal-over-drawer.png` | — |
| V05 | P1 | 连续 hover/按下/触屏/键盘操作 | **PASS** | L2_BROWSER_SIMULATED | 通过 5/5 项断言（5/5） | `artifacts/motion/acceptance` | — |
| V06 | P1 | 拖入制品/移到拖放区域子元素/离开取消 | **PASS** | L2_BROWSER_SIMULATED | 通过 5/5 项断言（5/5） | `artifacts/motion/acceptance/browser/screenshots/V06-drag-reject-feedback.png` | — |
| V07 | P0 | 三步新建验证返回/刷新/失败再操作 | **PASS** | L2_BROWSER_SIMULATED | 通过 7/7 项断言（7/7） | `artifacts/motion/acceptance/browser/screenshots/V07-draft-save-failure-banner.png` | — |
| V08 | P0 | 进度 0→连续目标→100/未知，快速换任务 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（6/6） | `artifacts/motion/acceptance/browser/screenshots/V08-finalize-indeterminate-correct.png` | — |
| V09 | P0 | 3GB+ 真实授权制品，暂停、限速、断网恢复、校验失败 | **PASS** | REAL_ARTIFACT | 通过 9/9 项断言（9/9） | `artifacts/motion/acceptance/extended/screenshots/V09-real-paused.png`、`artifacts/motion/acceptance/extended/screenshots/V09-real-server-finalize-indeterminate.png`、`artifacts/motion/acceptance/extended/screenshots/V09-real-done-archived.png` | 4.3GiB（>2^32）真实字节负载非公司商业专有授权包（未提供）；走真实浏览器与平台分片协议 |
| V10 | P0 | Guest 创建、部署步骤、排队与等待人工 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（6/6） | `artifacts/motion/acceptance/browser/screenshots/V10-status-badges-light.png`、`artifacts/motion/acceptance/browser/screenshots/V10-status-badges-dark.png` | — |
| V11 | P0 | 部署运行失败、取消、超时、重试、健康失败 | **PASS** | REAL_KVM | 通过 12/12 项断言（12/12） | `artifacts/motion/acceptance/extended/screenshots/V11-failure-card.png`、`artifacts/motion/acceptance/extended/screenshots/V11-new-attempt-dialog.png`、`artifacts/motion/acceptance/extended/screenshots/V11-cancel-confirm-dialog.png`、`artifacts/motion/acceptance/extended/screenshots/V11-cancelled-terminal-ui.png` | 真实 KVM Guest 与真实平台后端执行；测试后由 cleanup 删除沙箱并核验 virsh 域数为 0 |
| V12 | P0 | 自动/手工执行、真实链接访问、验收 | **PASS** | REAL_KVM | 通过 15/15 项断言（15/15） | `artifacts/motion/acceptance/extended/screenshots/V12-real-app-origin-opened.png`、`artifacts/motion/acceptance/extended/screenshots/V12-unsigned-before-acceptance.png`、`artifacts/motion/acceptance/extended/screenshots/V12-signed-immutable-banner.png`、`artifacts/motion/acceptance/extended/screenshots/V12-report-listed-ui.png` | 真实 KVM Guest 与真实平台后端执行；测试后由 cleanup 删除沙箱并核验 virsh 域数为 0 |
| V13 | P0 | 终端持续输入、PTY resize、标签快切 | **PASS** | REAL_KVM | 通过 3/3 项断言（3/3） | `artifacts/motion/terminal/after/result.json` | — |
| V14 | P0 | 实时日志/审计高密度查询、筛选、导出、快速切任务 | **PASS** | L2_BROWSER_SIMULATED | 通过 7/7 项断言（7/7） | `artifacts/motion/acceptance/browser/screenshots/V14-export-succeeded-terminal.png` | — |
| V15 | P0 | 慢网络、缓存刷新、空、失败、重连 | **PASS** | L2_BROWSER_SIMULATED | 通过 7/7 项断言（7/7） | `artifacts/motion/acceptance/browser/screenshots/V15-query-error-with-retry.png`、`artifacts/motion/acceptance/browser/screenshots/V15-workspace-offline-stale.png` | — |
| V16 | P1 | 数字/图表/筛选/分页 + 600/2000 行 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（6/6） | `artifacts/motion/acceptance/browser/screenshots/V16-charts-real-zero-bars.png`、`artifacts/motion/acceptance/browser/screenshots/V16-diagnostics-390-no-overflow.png` | — |
| V17 | P0 | OS reduced motion 动态开关 | **PASS** | L2_BROWSER_SIMULATED | 通过 8/8 项断言（8/8） | `artifacts/motion/acceptance/browser/screenshots/V17-reduced-motion-restored.png` | — |
| V18 | P1 | 深色/浅色/跟随系统及高对比 | **PASS** | L2_BROWSER_SIMULATED | 通过 15/15 项断言（15/15） | `artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-dashboard.png`、`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-products.png`、`artifacts/motion/acceptance/browser/screenshots/V18-theme-dark-diagnostics.png`、`artifacts/motion/acceptance/browser/screenshots/V18-forced-colors.png` | — |
| V19 | P1 | 390、768、1366/1440、1920、125%/150% 缩放及短窗 | **PASS** | L2_BROWSER_SIMULATED | 通过 4/4 项断言（4/4） | `artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-390x844-dpr1.0.png`、`artifacts/motion/acceptance/browser/screenshots/V19-vp-390x844-dpr1.0-diagnostics.png`、`artifacts/motion/acceptance/browser/screenshots/V19-modal-vp-1366x768-dpr1.0.png`、`artifacts/motion/acceptance/browser/screenshots/V19-vp-1920x1080-dpr1.0-dashboard.png` | — |
| V20 | P0 | 旧浏览器、禁用不支持新 CSS/JS 的能力 | **PASS** | L2_BROWSER_SIMULATED | 通过 6/6 项断言（6/6） | `artifacts/motion/acceptance` | — |
| V21 | P0 | 真实浏览器同条件性能 A/B + 长时运行 | **PASS** | L2_BROWSER_SIMULATED | 通过 3/3 项断言（3/3） | `artifacts/motion/acceptance/extended/perf-ab-table.md`、`artifacts/motion/acceptance/extended/perf-ab-full.json` | 基线 `dist-baseline-preserved` 与改造后 `dist-serve` 在同一 `motion_static_proxy` 配置与同一 `motion_perf.py` 哈希下测量 |
| V22 | P0 | 反复操作至少 100 次，卸载/登出/撤权 | **PASS** | L2_BROWSER_SIMULATED | 通过 9/9 项断言（9/9） | `artifacts/motion/acceptance/browser/screenshots/V22-after-revocation-login-clean.png` | — |
| V23 | P0 | 完整 typecheck/lint/unit/build/适用 CI | **PASS** | UNIT | 通过 4/4 项断言（4/4） | `artifacts/motion/acceptance/extended/ci-check-full.log`、`artifacts/motion/acceptance/extended/governance-scan-check.log` | — |
| V24 | P1 | 目标用户连续完成实际任务并看片 | **BLOCKED** | HUMAN_ONLY_REQUIRED | BLOCKED：任务书 E04/V24 与 AGENTS.md §6 要求 3 位非研发真人组织实操并核对理解；禁止 AI 自评或脚本模拟点击替代真人。当前会话无可用真人，故如实标 BLOCKED。已交付可离线直接执行的主持人指引、理解（0/0） | `artifacts/motion/acceptance/extended/human-eval-kit/主持人指引与补测步骤.md`、`artifacts/motion/acceptance/extended/human-eval-kit/理解核对问卷.md`、`artifacts/motion/acceptance/extended/human-eval-kit/evaluation-form.csv`、`artifacts/motion/acceptance/extended/human-eval-kit/离线计时与记录工具.html` | 需 3 位非研发真人；已生成离线主持人指引/计时工具/问卷（`artifacts/motion/acceptance/extended/human-eval-kit/`） |

## 汇总与跨浏览器实测

- V01–V24 合计：`PASS=23`、`FAIL=0`、`BLOCKED=1`、`NOT_RUN=0`。
- P0 失败数：**0**；P0 NOT_RUN 数：**0**。
- 跨浏览器 Edge：`PASS`（版本 `159.0.4402.78`，JS 异常数 `0`，证据 `artifacts/motion/acceptance/browser/screenshots/cross-browser-Edge-dashboard.png`）。
- 跨浏览器 Chrome：`PASS`（版本 `159.0.8154.113`，JS 异常数 `0`，证据 `artifacts/motion/acceptance/browser/screenshots/cross-browser-Chrome-dashboard.png`）。
- Firefox：本机未安装 Firefox 可执行文件，且内网离线环境不从外网下载浏览器，未伪造 Firefox 实测；Firefox 补测需在具备 Firefox（含 `playwright.firefox.launch` 驱动或本机 Firefox 对应版本驱动）的测试机上按同一 `motion_acceptance_browser.py` 路由/弹窗用例使用 Firefox 启动器执行。

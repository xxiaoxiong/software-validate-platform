# 动效与交互体验深度升级 — 结项交付报告

- 源任务书：`docs/software-validate-platform_Trae动效与交互体验深度升级任务书.md`（全程未修改）
- 实测生成 HEAD：`eb495cacd72bf2bb1572cd6c6aab0aa14eb822c7`（生成时 dirty_tree=`true`；本地提交后见 git log 顶部动效专项提交）
- 证据 SHA256 总清单：`artifacts/motion/evidence-sha256.json`
- 独立测试栈：`vvpv4`（网关 `http://127.0.0.1:19288`、真实 PostgreSQL、KVM 执行节点 `vvp-lab-v4` `ONLINE` 且 `kvm_available=true`）。前端发布到 `artifacts/v4/dist-serve`，全程未覆盖受保护的 `frontend/dist`。

## 1. 五项交付物对照（任务书 §5）

1. **状态变化审查台账（A01）**：[motion-inventory.md](motion-inventory.md)（含 F01–F14 逐条核验与纠偏、28 处原生 `<dialog>` + 自定义层 + 菜单 + 加载/进度/图表/DOM/定时器全枚举、20 类变化类型主台账）。
2. **改造后 Motion token / 原语 / 交互组件代码与业务适配**：
   - 设计 token 与关键帧：`frontend/src/styles/tokens.css`（浅/深完整语义色 token）、`frontend/src/styles/motion.css`（唯一 motion 时长/曲线/位移/层级与 6 个 keyframes 原语）。
   - 共享原语：`frontend/src/components/ui/MotionProgress.vue`、`StatusBadge.vue`、`StatePanel.vue`、`ConfirmDialog.vue`。
   - 行为与状态纯模块：`app/progressModel.ts`、`app/statusMap.ts`、`app/motion.ts`、`app/theme.ts`、`app/overlay-stack.ts`、`app/dismissibleMenu.ts`、`app/dragDrop.ts` 与 `request-scope.ts` 能力回退。
   - 业务路径适配：新建三步（`NewValidation.vue`/`DeliveryStep`/`DeployConfirmStep`）、任务工作区（`TaskWorkspace.vue`/`WorkspaceLogs`/`WorkspaceFiles`/`WorkspaceStageStrip`）、沙箱（`Sandboxes.vue`/`SandboxDetail.vue`/`GuestTerminal`）、部署与诊断（`DeploymentSteps`/`Deployments.vue`/`DiagnosticsCenter.vue`/`EventDetailDrawer`/`LogViewerDialog`/`SummaryCharts`/`ExportPanel`）以及环境/制品/工作台/系统管理页面。
3. **Motion / Interaction Spec**：已写入现行规格目录并登记：[motion-spec.md](motion-spec.md)（`specs/features/V4/motion-spec.md`，已在 `specs/features/V4/spec.md` §5 登记，含源码门禁白名单流程）。
4. **测试报告与证据包（含前后短录屏与等价截图）**：本文件 + [motion-acceptance.md](motion-acceptance.md)；录屏与截图清单见第 6 节，所有 manifest 位于 `artifacts/motion/` 下并通过 `acceptance-manifest.schema.json` 校验。
5. **A01–F03 任务与 V01–V24 逐项验收对照**：见 [motion-tasks.md](motion-tasks.md)、[motion-acceptance.md](motion-acceptance.md) 与本报告第 4、5 节。

## 2. 基线核验发现与关键实证纠偏（不只信原评估数字）

- **F07 比原评估更严重**：基线全局 CSS **没有任何旋转动画**，`StatusBadge` 的 `Loader` 与 `StatePanel` 的 `LoaderCircle` 根本不转；`ONLINE` 错误复用 `Loader`；`QUEUED` 用 `CirclePause`；`WAITING_MANUAL/COMPLETED/PENDING/DELETING/CREATED` 回退英文裸码。改造后全部由 `statusMap.ts` 统一映射，仅 `busy=true` 旋转 `.motion-spin`。
- **上传 finalize 语义实证**：基线 `Products.vue` 的 `transferPhases` 缺 `finalize` 键，服务端校验阶段 `<strong>` 为空字符串且进度条满格 `16777216/16777216`（100%）；`api.js` 计算的校验参考进度未被使用。改造后显示「服务端校验与分析」+ 不定进度条（原生 `position=-1`）+ 字节已传完说明与子阶段参考进度。
- **基线 `eb495ca` 预存仓库失败**：用户提交 `eb495ca` 移动 CG08 指针文件到 `docs/history/` 导致 `test_v3_history_untouched_and_acceptance_exit_code_and_dedup_pointer` FileNotFoundError（基线 pytest 1 FAIL / 266 PASS）及 9+1 处断链。本专项在不改 V3 原文（`docs/v3/TASKBOOK.md` blob 保持 `bb8f5eb2…`）前提下恢复原 `docs/` 短指针、用 `specs/governance/exceptions.json` CG12 到期例外登记归档副本断链、工具路径增加 `docs/history/` 回退查找，治理门禁与测试复绿。
- **其他基线实测缺陷**：`SummaryCharts` 零值画 4px/4% 假柱（实测 `[4,52,4]`）；390px 诊断页横向溢出 **313px**（Grid 子项未 `minmax(0,…)`）；沙箱行菜单展开撑高行 **92px** 下推列表；点击外部不关账号菜单；新建项目弹窗 Esc 关闭后焦点掉 `<body>`；`EventDetailDrawer` 与 `LogViewerDialog` Esc 互相穿透，日志弹窗关闭不 abort 导致敏感内容迟到回写内存；实时日志「暂停显示」期间永久丢行（cursor 先推进再丢）；终端每次 `ResizeObserver` 回调直接 `fit()` 并无条件发 WS resize；`List_2000` 筛选出现长任务（修正负载夹具后每轮 10+ 长任务、P95 33.3ms）。

## 3. 基线与改造后同条件视觉/语义实测对照

| 观察项 | 改造前实测 | 改造后实测 |
|---|---|---|
| 服务端 finalize 阶段标题与进度属性 | `strongText=""`，`hasValueAttr=True`，`value/max=16777216/16777216` | `strongText="服务端校验与分析"`，`hasValueAttr=False`（不定态，原生 position=-1） |
| 零值柱高 `barHeights` | `[4, 52, 4]` | `[0, 52, 0]` |
| 零值横条宽 `segWidths` | `[5.2, 130.5, 5.2, 130.5]` | `[0, 130.6, 0, 130.6]` |
| 账号菜单外点点击后仍开 | `True` | `False` |
| 新建项目弹窗 Esc 后焦点元素 | `[{"tag": "BODY", "cls": "", "text": "跳到主内容\n验证工作台\nA\nadmin\n验证\n验证工作台\n资"}, {"tag": "BODY", "cls": "", "text": "跳到主内容\n` | `[{"tag": "SUMMARY", "cls": "top-action", "text": "A\nadmin"}, {"tag": "SUMMARY", "cls": "top-action", "text": "A\nadmin"` |
| 行菜单展开撑高行/下推偏移 | `92.0` px / `92.0` px | `0.0` px / `0.0` px |
| 响应式矩阵横向溢出项数 | `1` 项（390px 诊断页溢出 313px） | `0` 项 |

## 4. A01–F03 任务状态汇总

| 任务 ID | 状态 | 说明 |
|---|---|---|
| A01 | **PASS** |  |
| A02 | **PASS** |  |
| B01 | **PASS** |  |
| B02 | **PASS** |  |
| B03 | **PASS** |  |
| C01 | **PASS** |  |
| C02 | **PASS** |  |
| C03 | **PASS** |  |
| C04 | **PASS** |  |
| C05 | **PASS** |  |
| C06 | **PASS** |  |
| C07 | **PASS** |  |
| C08 | **PASS** |  |
| C09 | **PASS** |  |
| C10 | **PASS** |  |
| D01 | **PASS** |  |
| D02 | **PASS** |  |
| D03 | **PASS** |  |
| E01 | **PASS** |  |
| E02 | **PASS** |  |
| E03 | **PASS** |  |
| E04 | **BLOCKED** | （含 3 位非研发真人实测外部条件未满足；V09/V11/V12/V13 真实链路均单独 PASS） |
| F01 | **DEFERRED** | （P2 非必做，显式推迟） |
| F02 | **DEFERRED** | （P2 非必做，显式推迟） |
| F03 | **DEFERRED** | （P2 非必做，显式推迟） |

## 5. V01–V24 结果汇总

`PASS=23`、`FAIL=0`、`BLOCKED=1`、`NOT_RUN=0`；完整逐项明细与证据文件路径见 [motion-acceptance.md](motion-acceptance.md)。

## 6. 性能 A/B 同条件对照（E03 / V21）

测量条件：同一 `motion_perf.py`（`benchmark_script_sha256` 前后一致）、每场景 3 轮、1440×900 DPR 1；基线构建 `artifacts/motion/dist-baseline-preserved` 与改造后构建 `artifacts/v4/dist-serve` 分别经同一配置 `motion_static_proxy.py`（`--stream-rate 200` 单连接持续 SSE、非夹具 `/api` 透传真实后端）提供。`list_600`/`list_2000` 在 `?tab=audit` 断言真实渲染 600/2000 个 `<tr>`，`live_logs` 断言 `<pre>` 真实实时输出（夹具未生效自动判 FAIL）。

| 场景 | 基线 rAF P95(ms) | 改造后 rAF P95(ms) | 基线 >33.4ms % | 改造后 >33.4ms % | 基线 LongTask 均次 | 改造后 LongTask 均次 | 基线 CLS | 改造后 CLS | 判定 |
|---|---|---|---|---|---|---|---|---|---|
| dialog_100x (open/close P95) | open 40.847 / close 33.447 | open 41.12 / close 33.167 | — | — | — | — | — | — | PASS |
| list_2000 | 33.3 | 16.8 | 2.769 | 3.14 | 15.0 | 15.0 | 0.0 | 0.0 | PASS |
| list_600 | 16.8 | 16.8 | 1.126 | 1.005 | 5.0 | 4.0 | 0.0 | 0.0 | PASS |
| live_logs | 33.4 | 16.7 | 4.6 | 0.0 | 6.333 | 0.0 | 0.0 | 0.001 | PASS |
| progress_stream | 16.7 | 16.767 | 0.0 | 0.0 | 0.0 | 0.0 | 0.054 | 0.052 | PASS |
| route_switching | 16.767 | 16.7 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | PASS |
| static_interaction | 16.733 | 16.767 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | PASS |
| workbench_dwell | 16.733 | 16.733 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | 0.0 | PASS |

### 终端真实 KVM PTY 对比（`motion_terminal_pty.py`）

- WS resize 帧数（10s 窗口均值）：基线 **72.0** → 改造后 **64.7**（rAF 合并与行列变化去重生效，未丢失有效尺寸变化）。
- LayoutCount 增量均值：基线 **370.7** → 改造后 **336.7**；rAF P95 前后均为 **16.7ms / 16.8ms**（60Hz 满帧）。3 轮键盘回显与面板切出/重连全部通过。

### 跨浏览器真实实测（E02）

- **Edge** `159.0.4402.78`：PASS（检查项：`[{'name': 'login', 'ok': True}, {'name': 'spa_nav', 'ok': True}, {'name': 'dark_theme', 'ok': True}, {'name': 'modal_open_esc_focus', 'ok': True}, {'name': 'mobile_drawer_inert', 'ok': True}]`，未捕获 JS 异常 `0`）。
- **Chrome** `159.0.8154.113`：PASS（检查项：`[{'name': 'login', 'ok': True}, {'name': 'spa_nav', 'ok': True}, {'name': 'dark_theme', 'ok': True}, {'name': 'modal_open_esc_focus', 'ok': True}, {'name': 'mobile_drawer_inert', 'ok': True}]`，未捕获 JS 异常 `0`）。
- Firefox 未安装于本机且内网离线不联网下载，如实记录未测与补测命令。

### 真实 KVM 与 4.3GiB 大包路径（E04 / V09 / V11 / V12 / V13）

- **V09**：`PASS`（mode=`REAL_ARTIFACT`，断言 `9/9`）。{"fixture_write_seconds": 1.25, "server_finalize_and_remaining_seconds": 2.36, "total_pause_resume_to_done_seconds": 40.32, "checksum_failure": {"complete_http_status": 202, "final_state": "FAILED", "error": {"message": "SHA-256 校验失败，已丢弃上传内容", "error_code": "CHECKSUM_MISMATCH"}}}
- **V11**：`PASS`（mode=`REAL_KVM`，断言 `12/12`）。{"fail_run": {"task_id": 78, "attempt_id": 46, "stage_states": {"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "FAILED", "checks": "SKIPPED", "endpoints": "SKIPPED"}, "started": true}, "task_ids": [78, 79]}
- **V12**：`PASS`（mode=`REAL_KVM`，断言 `15/15`）。{"orchestrate_summary": {"task_id": 81, "attempt_id": 49, "stage_states": {"precheck": "SUCCEEDED", "plan": "SUCCEEDED", "sandbox": "SUCCEEDED", "repro": "SUCCEEDED", "deploy": "SUCCEEDED", "checks": "SUCCEEDED", "endpoints": "SUCCEEDED"}, "started": true}, "app_ticket_urls": {"launch_url": "http://554946710450ff58038a.verify-v4.localhost:19290/__vvp_session?ticket=g4Sq3Lbto37A3braUcJmRV0ivrv6-c7ugn59c7wyK7Y", "stable_url": "http://554946710450ff58038a.verify-v4.localhost:19290/"}, "business_wri
- **V13**：`PASS`（mode=`REAL_KVM`，断言 `3/3`）。{"rounds_summary": [{"round": 1, "pty_echo_verified": true, "raf_p95_ms": 16.8, "longtask_count": 0, "ws_resize_frames_in_window": 66, "panel_switch": [{"after_leave_terminal_dom_count": 0}, {"reconnected_after_panel_switch": true}], "page_errors": []}, {"round": 2, "pty_echo_verified": true, "raf_p95_ms": 16.8, "longtask_count": 0, "ws_resize_frames_in_window": 64, "panel_switch": [{"after_leave_terminal_dom_count": 0}, {"reconnected_after_panel_switch": true}], "page_errors": []}, {"round": 3,

## 7. 短录屏与前后关键截图证据索引

录制格式 WebM（Playwright 内置录制，同一 `motion_visual_evidence.py --video` 在基线与改造后分别录制）：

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
- `theme-{light,dark,system}-dashboard.png` 等：改造后浅/深/跟随系统与高对比截图。
- `V18` forced-colors 截图与 `V09`/`V11`/`V12` 真实大包、真实 KVM 截图位于 `artifacts/motion/acceptance/` 对应子目录。

## 8. 未完成 / 外部受限与遗留项如实清单

1. **V24 / E04 真人验收部分 = BLOCKED（外部条件限制，非代码 FAIL）**：要求 3 位非研发真人组织实测并核对理解，AGENTS 与任务书禁止 AI 自评或脚本点击冒充。补测工具包已生成于 `artifacts/motion/acceptance/extended/human-eval-kit/`，按其中《主持人指引与补测步骤.md》即可线下执行并归档证据。
2. **公司商业专有授权包未提供**：V09 使用本机生成的 4.3 GiB（4,616,613,683 字节 > 2^32）真实随机块二进制负载，走真实浏览器 SHA-256 分片计算、暂停/续传、服务端异步 finalize 与 SHA 核验全链路；它与「客户商业专有授权包」的区别已如实注明，不冒充商业授权包通过。
3. **Firefox 未实测**：本机仅安装 Chromium 159（Playwright）、Microsoft Edge 159、Google Chrome 159，内网离线不联网下载 Firefox。三款已装浏览器均完成实测。
4. **剩余性能瓶颈如实说明**：见第 6 节性能对比表；未将测量结果通过改小数据规模美化（首版两个空载夹具已归档并透明重测）。

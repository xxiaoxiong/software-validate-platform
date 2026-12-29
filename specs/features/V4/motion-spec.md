# Motion / Interaction Spec — 全局状态变化与动效交互设计规范

> 适用范围：`frontend/` 全部新增与修改界面。本规范与 `specs/contracts/state-contract.md`、根 `AGENTS.md`、`frontend/AGENTS.md` 同时生效；冲突时以**业务状态真实性、安全/权限与审计契约**为最高优先级。  
> 实现唯一来源：`frontend/src/styles/motion.css`（CSS token 与关键帧）、`frontend/src/app/motion.ts`（JS 动态偏好与能力检测）、`frontend/src/components/ui/MotionProgress.vue` + `app/progressModel.ts`（进度原语）、`app/statusMap.ts` + `components/ui/StatusBadge.vue`（状态与忙碌图标映射）。  
> 状态真实性底线：前端只解释后端已知事实；动画结果永远不作为 API 提交、取消、权限校验、路由跳转或状态迁移的条件。

## 1. 动效 Token（`styles/motion.css`，单一默认来源）

| Token | 值 | 用途 |
|---|---|---|
| `--motion-dur-instant` | `0ms` | 业务状态落地、错误/权限提示、敏感内容卸载、滚动跟随、拖动跟手 |
| `--motion-dur-press` | `90ms` | 小控件按下/悬停色彩与小尺寸缩放反馈 |
| `--motion-dur-feedback` | `100ms` | 输入框边框、拖放激活边线、普通色彩反馈 |
| `--motion-dur-tab` | `130ms` | 标签选中颜色/指示器变化、页面标题轻显 |
| `--motion-dur-popover` | `130ms` | 下拉菜单 / Popover 入场轻显 |
| `--motion-dur-modal` | `170ms` | 原生模态入场（遮罩 `120ms` 淡入） |
| `--motion-dur-drawer` | `210ms` | 侧栏/抽屉入场（离场 `--motion-dur-exit`） |
| `--motion-dur-exit` | `120ms` | 非模态抽屉外壳离场（首帧即 `inert`） |
| `--motion-dur-progress` | `140ms` | 已知总量持续增长时的进度条 `scaleX` 插值 |
| `--motion-ease-standard` | `cubic-bezier(.2,.8,.2,1)` | 默认进入与反馈曲线 |
| `--motion-ease-exit` | `cubic-bezier(.4,0,.8,.4)` | 非模态外壳退场曲线 |
| `--motion-shift-popover` | `-4px` | 菜单入场来源方向位移 |
| `--motion-shift-modal` | `4px` | 弹窗入场位移 |
| `--motion-shift-drawer` | `20px` | 详情抽屉入场位移（非模态，位移小、不整屏滑屏） |
| 层级 `--z-*` | `--z-nav-scrim:4`、`--z-nav-drawer:5`、`--z-topbar:6`、`--z-sticky:10`、`--z-popover:30`、`--z-drawer:60`、`--z-skip:120` | 非原生 top-layer 元素的统一层级标尺；原生 `<dialog>` 由浏览器 top layer 管理，不参与 z-index 竞争 |

**层叠与 specificity 规则**：
1. `main.js` 引入顺序固定为 `tokens.css` → `style.css`（其内部 `@import` shell/workflow/v4-system）→ **`motion.css`（最后引入）**。`motion.css` 与 `style.css` 同权重规则由最后引入保证稳定覆盖，不滥用 `!important`。
2. `!important` 仅允许出现在：无障碍强制覆盖（`prefers-reduced-motion: reduce` 动画关闭、`.sr-only`）、既有 `:focus-visible` 明确兜底；业务组件 scoped CSS 不得用 `!important` 压动效。
3. 组件 `<style scoped>` 不得定义局部 `@keyframes spin` 或另一套 spinner/dialog 动画时长；需要复用时使用全局类（`.motion-spin`）或共享原语组件。

## 2. 最少必要原语

| 原语 | 形式 | 使用范围与约束 |
|---|---|---|
| `.motion-spin` | CSS `animation: motion-spin 900ms linear infinite`（全局唯一 `@keyframes motion-spin`） | **仅**允许加在 `busy=true` 的图标上（`StatusBadge` busy 态、`StatePanel kind="loading"`、`preflightBusy` 单个图标等）。reduced-motion 下强制 `animation: none !important`（图标静止 + 文字说明等待）。 |
| 标题/局部轻显 `motion-fade-in` | `@keyframes motion-fade-in`（opacity 0→1，translateY(3px)→0，130ms） | 仅 `.page-header h1` 或纯文本标题/小提示。不包表单 input、终端、日志 `<pre>` 或长表格。 |
| 原生模态 `dialog[open]` | `motion-modal-in`（**仅** `translateY(4px)` + `scale(.99)` 位移/微缩放，170ms，**弹窗外壳 `opacity` 恒为 1**）+ `dialog[open]::backdrop` 120ms 淡入 | **纯 CSS `@keyframes` 实现**：不依赖 `@starting-style` 或 JS 定时器；弹窗外壳从第 0 帧起即完全不透明可交互（**消除 V20 实测发现的帧 0 `opacity:0` 零透明可点击瞬间**）；遮罩虽视觉淡入但存在于 top layer 始终拦截指针。**关闭一律即时 `dialog.close()`（0ms 移除 top layer 与遮罩）**，由浏览器原生归还焦点。未打开态强制隐藏兜底：全局 `motion.css` 设定 `dialog:not([open]) { display: none !important; }`（`LogViewerDialog` 同时仅 `.log-viewer-dialog[open] { display: flex }`），严禁在任何非 `[open]` 的 `<dialog>` 本体选择器上写 `display: flex/block/grid`，防止组件常驻挂载且 `showModal()` 未调用时作者 CSS 覆盖 UA 隐藏规则造成“无遮罩窄条幽灵框、按钮点击无效”（治理单测强制拦截）。**详情/分析/预览/对账结果/Guest 文件查看等按需查看的内容块统一通过共享 `components/ui/ModalDialog.vue`（原生 `<dialog>.showModal()`）模态呈现**，禁止在列表上方或表格 `<tr>` 内用 `v-if` 插入详情/分析/预览块——内联插块既把列表位置顶走，在 `.fit-page` 固定高度 flex 容器中还会被 `.fit-page > .surface { flex: 1 1 auto; min-height: 0 }` 压缩至只剩局部高度并被下方卡片遮盖（已在制品「查看分析」实测复现并改为弹窗；加载中、错误、重试状态也在同一弹窗内呈现，关闭即取消在飞读取并把焦点还给触发按钮）。 |
| 抽屉 `motion-drawer-right`（详情）/ CSS 类 `.workbench-sidebar` 移动态（左） | `transform: translateX` + `opacity` 过渡（入 210ms，出 120ms） | 关闭路径**同步设置 `inert=true`、`aria-hidden="true"` 与 `pointer-events:none`**（即使外壳仍在 120ms 滑动，也不可点击、不可 Tab）；`projectId` 切换、撤权、卸载时直接 `v-if` 即时移除。 |
| 菜单轻显 `motion-popover-in` | `.account-menu[open] .account-popover` 等 selector 的 130ms keyframe | `<details>` 打开时子元素从 `display:none` 恢复触发动画；关闭即 `<details>` 原生隐藏（0ms 消失），无外点残留。 |
| 进度 `MotionProgress.vue` | 语义层原生 `<progress>`（`.sr-only` 对 AT 可读）+ 视觉层 `scaleX` / 不定态 `translateX` | 见第 4 节。 |

## 3. 动效决策矩阵（本仓库执行版）

| 变化类别 | 采用反馈 | 时长 | 明确不做 / 刻意不动 |
|---|---|---|---|
| 悬停 / 按下 / 焦点 | 背景、边线、文字色过渡；小按钮 `:active` `scale(.985)`；`:focus-visible` 立即 outline | 90–100ms | 大卡片缩放、位移导致“追按钮”、长阴影动画；forced-colors 下不用纯 box-shadow 焦点 |
| 选中 / 标签 / 状态提示 | 固定 `font-weight`，仅下划线/背景/文字色与静态小图标变化 | 100–130ms | 选中改变字重（560↔650/680 引起宽度跳动）、滑动相邻标签 |
| 小菜单 / Popover | 按来源 `translateY(-4px)` + 轻淡入 | 130ms | 大幅弹跳、关闭后仍留在 DOM 可点、hover-only 关键功能 |
| 模态窗口 | 入场 transform 微位移/微缩放（`opacity` 恒为 1，绝不零透明可点击）；遮罩淡入；关闭**立即** `close()` | 入 170ms；出 0ms（刻意） | 弹窗外壳从 opacity:0 淡入导致可点击瞬态、保留退场壳阻塞下层交互、Esc 同时关闭多层、为动画延迟密码/秘密清除 |
| 抽屉 / 移动导航 | `transform` 进出；关闭首帧 `inert` | 入 210ms；出 120ms | 逐帧改 `width`/grid 列宽挤压终端；隐藏侧栏仍可 Tab |
| 路由 / 步骤 / 标签内容 | 路由立即切换；标题文字局部轻显；三步 `v-show` 挂载 | 130ms 或 0ms | `mode="out-in"` 旧页面滑出延迟导航、整屏过渡、对三步表单整体 opacity 导致看似不可输入 |
| 任务 / 上传进度 | 真实数值文字即时更新；视觉填充 `scaleX` 插值（倒退/切换即时） | 140ms / 0ms | 假进度、99% 封顶、verify/finalize 画字节满格、数字滚动假精度、ETA 伪造 |
| 加载骨架 / Spinner | 静态骨架色块（不做 background-position 无限重绘）；单一忙碌图标 `.motion-spin` | 静态 / 900ms 旋转 | 每行 shimmer 重绘、多图标同时旋转、`ONLINE` 用 Loader、排队用 Pause 图标 |
| 完成 / 失败 / 冲突 / 撤权 | 文字、图标、`StatusBadge` 立即更新；失败 `role=alert` 立即醒目 | 0ms | 庆祝动画、错误先播动画再显示、撤权后保留旧 DOM |
| 拖动 / 尺寸 / 滚动 / PTY / 实时日志 | 直接跟手/批量刷帧（≤80ms）；仅跟随时自动滚底 | 0ms（批处理 ≤80ms） | easing 跟手延迟、每行入场动画、用户回看时抢滚动、ResizeObserver 无去重 resize 风暴 |
| 移除 / 权限撤销 / 密码 / 敏感日志关闭 | 立即 `abort()` + 清数据 + 卸载/`close()` | 0ms | 为动画保留敏感内容或缓存跨项目 DOM |

## 4. 进度原语契约（`MotionProgress` 与 `progressModel.ts`）

1. **数据类型**：所有字节数与百分比一律用 JS `Number`（IEEE-754 双精度，安全整数至 `Number.MAX_SAFE_INTEGER = 9007199254740991`，覆盖 4GB、10GB、20GB 及以上），**严禁** `| 0`、`>>`、`>>>` 等 32 位位运算。
2. **归一化规则**（`normalizeProgress`）：
   - `value` 非有限数（`NaN`、`±Infinity`、`null`、`undefined`、字符串）→ 按 `0` 处理（绝不把 `NaN`/`Infinity` 变成满格假完成）；有限负值夹取为 `0`；超过 `max` 夹取为 `max`。
   - `max` 必须为有限正数（`max > 0`）；当 `indeterminate` 为真或 `max` 非法/≤0 且非显式完成态时，输出 `indeterminate=true`，原生 `<progress>` **不设置 `value` 属性**（原生语义即不定进度，`position === -1`），`aria` 不输出 `aria-valuenow`。
3. **平滑与即时切换**：
   - 正常连续增长（新 `ratio` ≥ 旧 `ratio` 且非 `indeterminate` 且非 `instant`）：视觉 `.mp-fill` 使用 `transition: transform 140ms cubic-bezier(.2,.8,.2,1)` 平滑追赶目标；数值文字与 `<progress>` `value` 同步即时更新。
   - 以下任一情况**立即更新（`transition: none`）**：进度回退（新 ratio < 旧 ratio）、进入/离开不定态、`instant` prop 为真、`resetKey`（如会话 ID / 文件 ID / 任务 ID）改变、完成/取消/失败/暂停态。用双 rAF 或 nextTick 后移除瞬时类，卸载时取消 rAF，无定时器泄漏。
4. **阶段语义（上传/传输）**：
   - `hash`：本地计算 SHA-256，按已哈希字节显示 `value/total`（标签「本地计算 SHA-256」）。
   - `upload`：分片发送中，按服务端确认 `bytes/total` 显示真实进度，保留真实速率/ETA（仅当 `speedBps>0` 且来自采样窗口）。
   - `verify` / `finalize`：服务端哈希核对、安全分析、入库——**主条用不定态（或明确标注的服务端子阶段条，不得用已传字节 100% 冒充导入完成）**；文案明确为「服务端校验与分析」/「等待服务端校验」，可附真实后端 `phases` 子阶段百分比文字与已传字节数；只有在收到后端终态成功（`done` / artifact `READY` / 会话 `COMPLETED`）时才显示满格与「已完成 / 已归档」。
   - 暂停：显示「已暂停」与当前已确认字节（进度条静态停在当前比例或显示服务端已接收量，`instant` 更新）；恢复时明确提示「先校验本地文件并核对服务端分片」以符合真实 `hashFile` 前置逻辑。
   - 多文件集合：同时区分单文件行进度与整体字节/文件数进度；保留原 upload session ID、已确认分片与幂等键不变。

## 5. 状态标签与忙碌映射规则（`statusMap.ts`）

- 权威状态枚举来自 `specs/contracts/state-contract.md`（Job、Sandbox、DeploymentRun、Stage、CheckRun、Acceptance、Report）以及端点/上传/导出投影枚举；**不新造后端状态名**，仅补齐前端已有状态的显示文案、色调、图标和 `busy` 标志。
- `busy` 判定表（**只有这些状态允许旋转**，且旋转的是 `LoaderCircle.motion-spin`）：
  `RUNNING`、`CLAIMED`、`CREATING`、`RUNNING_STAGE`、`FINALIZING`、`DELETING`、`REVOKING`、`UPLOADING`、`VERIFYING`、`ANALYZING`、`INSTALLING`、`DEPLOYING`、`PROBING`。
- 明确**不旋转**的典型状态与图标：
  - 排队：`QUEUED`、`PENDING`、`QUEUED_EXPORT` → 时钟 `clock`，中性/pending 色，文案「等待执行」「等待中」。
  - 取消等待：`CANCEL_REQUESTED` → 时钟 `clock`，warn 色，文案「等待取消」。
  - 等待人工：`WAITING_USER`、`WAITING_MANUAL`、`WAITING_ACCEPTANCE`、`PAUSED` → `pause` 静态图标，warn 色，文案明确「等待人工」「待业务验收」等。
  - 需人工恢复：`NEEDS_MANUAL_RECOVERY`、`DRAFT_MANUAL_REVIEW` → `alert` 静态图标，warn 色。
  - 在线/就绪/成功：`ONLINE`、`REACHABLE`、`HEALTHY`、`READY`、`ACTIVE`、`COMPLETED`、`SUCCEEDED`、`PASS`、`VERIFIED` → `check` 静态图标，good 色（`ONLINE` 文案「在线」，绝不用 Loader）。
  - 已停止/取消/离线/撤销：`STOPPED`、`CANCELLED`、`OFFLINE`、`REVOKED`、`DELETED`、`SKIPPED` → `pause`/`dot`/`ban` 静态中性图标。
  - 未知：`UNKNOWN` 或空 → `help`/`dot` 静态中性图标，文案「未知」。

## 6. 主题、减少动效与高对比

1. **主题**：
   - 存储键 `localStorage['vvp-theme']`，取值 `'light' | 'dark' | 'system'`，**默认 `'light'`**（保持老用户默认体验不突变）。
   - `index.html` `<head>` 内联 5 行同步脚本在首次绘制前读取偏好并写入 `document.documentElement.dataset.theme`（`'light'` 或 `'dark'`），避免刷新闪白；CSS 中 `:root` 默认 `color-scheme: light`，`:root[data-theme="dark"]` 定义深色 token 与 `color-scheme: dark`。
   - `app/theme.ts` 监听 `matchMedia('(prefers-color-scheme: dark)')` change，在 `system` 模式下实时切换；UI 在账号菜单提供 `data-testid="theme-select"`（浅色/深色/跟随系统）。
   - **主题切换刻意不加全局颜色 transition**，直接切换 CSS 变量值与原生控件配色，瞬间一致切换，无整屏闪白或长时间渐变。
   - 所有组件背景、文字、边线、遮罩、阴影、状态 soft 色、滚动条、进度轨道、图表色一律使用语义 token；`tokens.css` 是唯一允许定义 hex 色值的样式文件（CI 门禁检查）。
2. **减少动效（`prefers-reduced-motion: reduce`）**：
   - CSS 全局关闭所有非必要动画与过渡（`animation-duration: .01ms !important; animation-iteration-count: 1 !important; transition-duration: .01ms !important; transition-delay: 0ms !important; scroll-behavior: auto !important`），并对 `.motion-spin`、不定态进度位移显式 `animation: none !important`。
   - JS 侧通过 `motion.ts` 的 `prefersReducedMotion()`（即时读取）与 `onReducedMotionChange(cb)`（订阅媒体查询 change，兼容旧 `addListener`）实时生效；任何 JS 平滑滚动必须经过 `motionScrollBehavior()`（reduced-motion 恒返回 `'auto'`）。
   - 等待、忙碌、完成、失败可理解性**不降低**：由文字、`StatusBadge` 静态图标与静态进度位置区分；键盘焦点环立即可见。
3. **高对比 / 强制颜色（`forced-colors: active`）**：
   - 禁止 `outline: none` 后仅靠 box-shadow 表达焦点：在 forced-colors 下恢复 `outline: 2px solid Highlight`；保留原生 `<button>`/`<input>`/`<dialog>` 边框语义（使用 `border-color: ButtonText` 或 CanvasText 保证边界可读）；自定义进度条轨道/填充在 forced-colors 下用系统色 `Highlight` / `Canvas` 描边。

## 7. 性能门槛与例外规则

1. 目标（60Hz 参考环境、相同数据规模与刷新率）：动画窗口 rAF P95 ≤ 20ms、超过 33.4ms 样本比例 ≤ 1%，无改造新增的持续掉帧或额外 >50ms Long Task（对照基线如实报告改善与瓶颈）。基线已存在的 `list_2000` 长任务（每轮 15–17 个，P95 33.3ms）与 `progress_stream` CLS（0.05–0.067）为明确优化对象。
2. 禁止事项（由 Vitest 源码门禁 `motion-governance.spec.ts` 强制执行）：
   - `transition: all` 或 `transition-property: all`；
   - 永久 `will-change`；
   - 在 `motion.css` 之外定义 `@keyframes`（组件局部禁止新造旋转/脉冲/进出场动画；如需新增必须在 `motion.css` 登记并更新本规范）；
   - 代码中未通过 `motionScrollBehavior` 包装的 `behavior: 'smooth'`；
   - 组件 `<style>` 或 `.css`（除 `tokens.css`）中出现 hex 颜色值（`#[0-9a-fA-F]{3,8}`）或硬编码 `background: #fff`；
   - 不定态/终态语义由 JS `setTimeout` 串联动画回调才能落地（业务逻辑禁止 `animationend` 才能提交/取消）。
3. 刻意不动清单（视为规范的一部分，后续不得“为了动而加”）：实时日志 `<pre>` 文本行、xterm 终端内容、内联 `<details>` 披露高度展开、表格千行 `<TransitionGroup>` 列表 FLIP、权限撤销/401/登出路径、密码与 token 关闭清除路径、原生模态关闭（0ms）。

## 8. 例外登记流程

确需偏离本规范时，必须：
1. 在本文件新增“已批准例外”行（位置、业务理由、性能/安全评估、到期/复核日期）；
2. 在 `motion-governance.spec.ts` 中用精确文件+规则白名单登记（禁止宽泛正则豁免）；
3. 补充对应 Vitest 或浏览器断言证明不回归。

当前已批准例外：无（全部规则默认严格执行）。

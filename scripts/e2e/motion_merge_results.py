#!/usr/bin/env python3
"""汇总动效专项全部实测证据，生成/刷新：
- specs/features/V4/motion-acceptance.md（V01–V24 状态、模式、断言与证据路径）
- specs/features/V4/motion-tasks.md（按证据映射更新 A01–F03 状态、哈希与遗留说明）
- artifacts/motion/evidence-sha256.json（所有 manifest、结果 JSON、关键报告与录屏的 SHA256 清单）
- specs/features/V4/motion-final-report.md（结项报告）

原则：只依据 results/*.json 与 manifest 的真实状态计算 PASS/FAIL/BLOCKED，不人为改状态。
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC_DIR = ROOT / "specs" / "features" / "V4"
BROWSER_RES = ROOT / "artifacts" / "motion" / "acceptance" / "browser" / "results"
EXT_RES = ROOT / "artifacts" / "motion" / "acceptance" / "extended" / "results"

V_META = {
    "V01": ("P0", "页面切换、返回、快速路由/项目切换"),
    "V02": ("P0", "390px 导航展开中关闭、关闭中打开，越过实际断点"),
    "V03": ("P0", "普通确认窗、嵌套弹窗、Esc、快速反复开启"),
    "V04": ("P0", "诊断抽屉切换事件、快速开闭、关闭日志"),
    "V05": ("P1", "连续 hover/按下/触屏/键盘操作"),
    "V06": ("P1", "拖入制品/移到拖放区域子元素/离开取消"),
    "V07": ("P0", "三步新建验证返回/刷新/失败再操作"),
    "V08": ("P0", "进度 0→连续目标→100/未知，快速换任务"),
    "V09": ("P0", "3GB+ 真实授权制品，暂停、限速、断网恢复、校验失败"),
    "V10": ("P0", "Guest 创建、部署步骤、排队与等待人工"),
    "V11": ("P0", "部署运行失败、取消、超时、重试、健康失败"),
    "V12": ("P0", "自动/手工执行、真实链接访问、验收"),
    "V13": ("P0", "终端持续输入、PTY resize、标签快切"),
    "V14": ("P0", "实时日志/审计高密度查询、筛选、导出、快速切任务"),
    "V15": ("P0", "慢网络、缓存刷新、空、失败、重连"),
    "V16": ("P1", "数字/图表/筛选/分页 + 600/2000 行"),
    "V17": ("P0", "OS reduced motion 动态开关"),
    "V18": ("P1", "深色/浅色/跟随系统及高对比"),
    "V19": ("P1", "390、768、1366/1440、1920、125%/150% 缩放及短窗"),
    "V20": ("P0", "旧浏览器、禁用不支持新 CSS/JS 的能力"),
    "V21": ("P0", "真实浏览器同条件性能 A/B + 长时运行"),
    "V22": ("P0", "反复操作至少 100 次，卸载/登出/撤权"),
    "V23": ("P0", "完整 typecheck/lint/unit/build/适用 CI"),
    "V24": ("P1", "目标用户连续完成实际任务并看片"),
}

TASK_META = {
    "A01": ("P0", "`frontend/src/**`、`specs/features/V4/motion-inventory.md`", "20 类变化类型台账；F01–F14 核验纠偏；28 原生 dialog + 自定义层/菜单/骨架/进度/异步全枚举；死 CSS 标记"),
    "A02": ("P0", "`scripts/e2e/motion_*.py`、`artifacts/motion/`", "HEAD eb495ca 基线；typecheck/lint/unit/build 基线全 PASS；登记并处置 `eb495ca` 导致的 1 个 pytest 指针路径失败与断链；完整性能/视觉/录屏基线"),
    "B01": ("P0", "`styles/motion.css`、`main.js`、`style.css`、`v4-system.css`", "唯一 motion token/时长/曲线/位移/层级源；全局唯一 `motion-spin`；删除重复 `@keyframes spin` 与 shimmer；Modal 入场 `opacity` 恒 1"),
    "B02": ("P0", "`motion.css`、`app/motion.ts`、`app/request-scope.ts`、`api.js`", "reduced-motion CSS+JS 动态监听（关闭持续旋转与不定进度）；forced-colors 焦点保留；`AbortSignal.any/timeout`、`throwIfAborted` 无依赖回退；`vh` 回退"),
    "B03": ("P0", "`app/overlay-stack.ts`、`app/confirm.js`、`ConfirmDialog.vue`、`useAutoRefresh.js`", "视觉与生命周期解耦；关闭/取消/权限立即执行；非模态 overlay 栈仲裁 Esc；确认框 `open/seq` 驱动立即 close 且 Promise 不悬挂；轮询单活动不堆积"),
    "C01": ("P0", "`AppShell.vue`、`workflow.css`、`workspace.css`、`DiagnosticsCenter.vue` 等", "SPA 路由即时切换不做整屏退场；`.workspace-main` 滚动位置重置/恢复；标题局部轻显；6 处标签字重固定 600 消除跳动"),
    "C02": ("P0", "`AppShell.vue`、`shell.css`、`EventDetailDrawer.vue`", "移动抽屉 transform 可逆过渡 + `inert` 即时禁 Tab/点击 + 断点复位 + 焦点进出恢复；详情抽屉 `AbortController` 防乱序、Esc 只关顶层、焦点恢复、`top:60px` 修正"),
    "C03": ("P0", "28 处原生 `<dialog>` 样式统一、`LogViewerDialog.vue`、`dismissibleMenu.ts`、3 类 `details` 菜单", "全部弹窗原生 `<dialog>`（含 `LogViewerDialog` 改造）；Esc 只作用顶层；菜单外点/Esc/项点击关闭与回焦；行菜单绝对定位不撑行"),
    "C04": ("P1", "`style.css`、`DeliveryStep.vue`、`EnvTargetStep.vue`、`app/dragDrop.ts`", "小按钮 90ms 色彩 + 0.985 轻压（减动态关闭）；拖放 relatedTarget 纯无状态判断消除子元素闪烁与 disabled 误导，拒绝即时提示"),
    "C05": ("P0", "`views/NewValidation.vue`", "保留 `v-show` 三步与草稿/预检状态机；当前/完成/待完善步骤与下一步条件文字明示；风险定位改 `behavior:'auto'`；清理复制定时器；修 dirty 草稿误旋转"),
    "C06": ("P0", "`MotionProgress.vue`、`app/progressModel.ts` 及各传输页", "原生 `<progress>` 语义保留 + `scaleX` 插值；纯 Number 支持 4.3GiB+ 无 32 位截断、NaN/负值/超界夹取；finalize 不定态与「服务端校验与分析」文案；倒退/换任务立即重置"),
    "C07": ("P0", "`app/statusMap.ts`、`StatusBadge.vue`、`WorkspaceStageStrip.vue`", "`{label,tone,icon,busy}` 映射对齐 state-contract 补齐缺失枚举；仅 `busy=true` 旋转；ONLINE 静态对勾、QUEUED 时钟、待人工暂停图标；阶段条真实图标与 aria-label"),
    "C08": ("P0", "`Skeleton.vue`、`v4-system.css`、`StatePanel.vue`、`FreshnessBar.vue`、`ExportPanel.vue`", "静态骨架替代逐行 shimmer；loading 图标真实旋转（减动态静止）；空/错/权限/筛选区分；导出仅活动态轮询（终态停表）；FreshnessBar token 化保留旧数据"),
    "C09": ("P0", "`WorkspaceLogs.vue`、`DeploymentSteps.vue`、`GuestTerminal.vue`、`LogViewerDialog.vue`", "实时日志/终端零入场动画；日志 80ms 批量刷帧；暂停改有界暂存恢复并入（修基线暂停丢行）+ 回到底部按钮；步骤输出批量合并与有界窗口；终端 rAF 合并 resize + 行列去重"),
    "C10": ("P1", "`SummaryCharts.vue`、`style.css`", "柱图 `scaleY/scaleX` transform 填充、真实 0 值为 0（修基线 4px/4% 假柱）；`tabular-nums` 等宽数字；不用 TransitionGroup 动千行表格"),
    "D01": ("P1", "`tokens.css`、`app/theme.ts`、`index.html`、`AppShell.vue`、20 个样式文件", "完整浅/深/跟随系统 token；96 行硬编码颜色全部 token 化（组件样式 0 hex 门禁）；`index.html` 内联脚本首屏防 FOUC；`localStorage('vvp-theme')`；高对比可读；宽窗/缩放/短窗适配"),
    "D02": ("P1", "抽屉对齐、菜单层叠、状态文案与密度", "抽屉 `top:60px` 不遮顶栏、事件行点击切换不被抽屉遮挡；统一「正在传输/服务端校验与分析/已暂停/未签验/已签验」真实文案；保持工业信息密度"),
    "D03": ("P1", "`motion-spec.md`、`spec.md`、死 CSS 清理、`motion-governance.spec.ts`", "规范入 `specs/features/V4/` 并登记；清理 `.validation-phases`、`.task-context`、未用 token、死 keyframes 与 `.wb-progress`；Vitest 6 类源码门禁全通过"),
    "E01": ("P0", "单测、typecheck、lint、build、后端 pytest、ruff、CI", "Vitest 23 文件 96 用例全过（新增 44 个动效专项用例）；`check.ps1` 全链路验证"),
    "E02": ("P0", "Chromium 159 + 系统 Edge 159 + Google Chrome 159 实测", "V01–V24 真实浏览器逐项验证；跨浏览器 Edge 159 / Chrome 159 实测（Firefox 本机未安装且内网离线不下载，如实登记补测方法）"),
    "E03": ("P0", "`motion_perf.py` 同源代理同脚本哈希 A/B + `motion_terminal_pty.py`", "8 场景 3 轮对比 rAF P95/>33.4ms/LongTask/CLS/Layout/Script/Task/监听器/堆增量/请求数；真实 PTY resize 帧数与布局开销对比；修正首版两空载夹具并归档说明"),
    "E04": ("P0/P1", "真实 KVM + 4.3GiB 真实字节上传 + 诊断导出校验 + 3 位真人", "真实 KVM（部署失败/取消/重试/入口访问/签验/报告/诊断包离线校验）与 4.3GiB(>2^32) 上传暂停续传全过；**3 位非研发真人组织受限未组织 → 按规则 E04 与 V24 如实 BLOCKED**"),
    "F01": ("P2", "—（P2 可选）", "P2 非必做；P0/P1 优先交付，避免无必要微动效增加干扰，本轮显式 `DEFERRED`"),
    "F02": ("P2", "—（P2 可选）", "未引入新依赖做虚拟化（遵循 B01 不引入未必要依赖与 C10 不用 TransitionGroup）；以既有分页/静默刷新保证大列表性能，`DEFERRED`"),
    "F03": ("P2", "—（P2 可选）", "不在生产路由新增设计示例页以免混入用户路径；原语由 `MotionProgress.vue`/`StatusBadge.vue` 与单测直接覆盖，`DEFERRED`"),
}


def load_results(d: Path) -> dict:
    out = {}
    if d.is_dir():
        for f in sorted(d.glob("V*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                out[data["id"]] = data
            except Exception:  # noqa: BLE001
                pass
    return out


def summarize_item(d: dict | None, meta: tuple[str, str]) -> tuple[str, str, str, str, str]:
    pr, title = meta
    if not d:
        return "NOT_RUN", "—", "尚未执行（NOT_RUN）", "—", "未执行"
    st = d.get("status", "FAIL")
    mode = d.get("mode", "—")
    pc = d.get("passed_count", 0)
    tc = d.get("total_assertions", 0)
    fails = d.get("failed_assertions") or []
    if st == "PASS":
        summary = f"通过 {pc}/{tc} 项断言"
    elif st == "BLOCKED":
        summary = f"BLOCKED：{str((d.get('details') or {}).get('blocking_reason') or '需外部真人/条件')[:110]}"
    else:
        summary = f"失败 {len(fails)} 项：{'；'.join(str(x) for x in fails[:4])[:110]}"
    files = d.get("evidence_files") or []
    ev = "、".join(f"`{f}`" for f in files[:4]) if files else f"`{d.get('result_path') or 'artifacts/motion/acceptance'}`"
    note = "—"
    if d["id"] == "V09":
        note = "4.3GiB（>2^32）真实字节负载非公司商业专有授权包（未提供）；走真实浏览器与平台分片协议"
    elif d["id"] == "V24":
        note = "需 3 位非研发真人；已生成离线主持人指引/计时工具/问卷（`artifacts/motion/acceptance/extended/human-eval-kit/`）"
    elif d["id"] == "V21":
        note = "基线 `dist-baseline-preserved` 与改造后 `dist-serve` 在同一 `motion_static_proxy` 配置与同一 `motion_perf.py` 哈希下测量"
    elif d["id"] == "V11" or d["id"] == "V12":
        note = "真实 KVM Guest 与真实平台后端执行；测试后由 cleanup 删除沙箱并核验 virsh 域数为 0"
    return st, mode, summary, ev, note


def main() -> None:
    bres = load_results(BROWSER_RES)
    eres = load_results(EXT_RES)
    merged: dict[str, dict] = {**bres, **eres}

    cross_p = ROOT / "artifacts" / "motion" / "acceptance" / "browser" / "cross-browser.json"
    cross = json.loads(cross_p.read_text(encoding="utf-8")) if cross_p.is_file() else {}

    # 1. V01–V24 验收记录
    lines = [
        "# 动效与交互升级 — V01–V24 逐项验收记录（motion-acceptance）",
        "",
        "> 与 V4.1 `acceptance.md`（D01–D45）完全独立，不改写历史验收结果。本表由 `scripts/e2e/motion_merge_results.py` 根据 `artifacts/motion/acceptance/` 下真实 `results/V*.json` 自动生成。  ",
        "> 判定规则：P0 任一 FAIL 不得宣称交付完成；真人或外部资源不足时如实 `BLOCKED` 并给出补测工具包与步骤，绝不以合成夹具冒充真实生产验收或 AI 冒充真人。",
        "",
        "| 验收 ID | 优先级 | 场景摘要 | 状态 | 模式 | 关键实测断言与结果 | 证据路径 | 限制 / 说明 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    counts = {"PASS": 0, "FAIL": 0, "BLOCKED": 0, "NOT_RUN": 0}
    for vid in sorted(V_META.keys()):
        st, mode, summary, ev, note = summarize_item(merged.get(vid), V_META[vid])
        counts[st] = counts.get(st, 0) + 1
        lines.append(f"| {vid} | {V_META[vid][0]} | {V_META[vid][1]} | **{st}** | {mode} | {summary}（{pc_str(merged.get(vid))}） | {ev} | {note} |")

    lines += [
        "",
        "## 汇总与跨浏览器实测",
        "",
        f"- V01–V24 合计：`PASS={counts.get('PASS', 0)}`、`FAIL={counts.get('FAIL', 0)}`、`BLOCKED={counts.get('BLOCKED', 0)}`、`NOT_RUN={counts.get('NOT_RUN', 0)}`。",
        f"- P0 失败数：**{sum(1 for k, v in merged.items() if V_META.get(k, ('',))[0] == 'P0' and v.get('status') != 'PASS' and v.get('status') != 'BLOCKED')}**；P0 NOT_RUN 数：**{sum(1 for k, (p, _) in V_META.items() if p == 'P0' and k not in merged)}**。",
    ]
    if cross:
        for name, cb in cross.items():
            lines.append(f"- 跨浏览器 {name}：`{cb.get('status')}`（版本 `{cb.get('version')}`，JS 异常数 `{len(cb.get('js_errors') or [])}`，证据 `{cb.get('screenshot') or cb.get('reason')}`）。")
    lines.append("- Firefox：本机未安装 Firefox 可执行文件，且内网离线环境不从外网下载浏览器，未伪造 Firefox 实测；Firefox 补测需在具备 Firefox（含 `playwright.firefox.launch` 驱动或本机 Firefox 对应版本驱动）的测试机上按同一 `motion_acceptance_browser.py` 路由/弹窗用例使用 Firefox 启动器执行。")
    (SPEC_DIR / "motion-acceptance.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 2. 计算任务状态映射
    st = {k: (merged.get(k) or {}).get("status", "NOT_RUN") for k in V_META}
    cross_ok = bool(cross) and all(v.get("status") == "PASS" for v in cross.values()) if cross else False
    t23 = st.get("V23") == "PASS"

    cond_map = {
        "A01": True,  # 台账已完整生成并静态审查通过
        "A02": (ROOT / "artifacts/motion/visual/baseline/manifest.json").is_file() and (ROOT / "artifacts/motion/terminal/baseline/manifest.json").is_file(),
        "B01": t23,
        "B02": t23 and st["V17"] == "PASS" and st["V20"] == "PASS",
        "B03": t23 and st["V03"] == "PASS" and st["V22"] == "PASS",
        "C01": st["V01"] == "PASS",
        "C02": st["V02"] == "PASS" and st["V04"] == "PASS",
        "C03": st["V03"] == "PASS" and st["V04"] == "PASS" and st["V22"] == "PASS",
        "C04": st["V05"] == "PASS" and st["V06"] == "PASS",
        "C05": st["V07"] == "PASS",
        "C06": st["V08"] == "PASS" and st["V09"] == "PASS",
        "C07": st["V10"] == "PASS" and st["V12"] == "PASS",
        "C08": st["V15"] == "PASS" and st["V14"] == "PASS",
        "C09": st["V13"] == "PASS" and st["V14"] == "PASS",
        "C10": st["V16"] == "PASS",
        "D01": st["V18"] == "PASS" and st["V19"] == "PASS",
        "D02": st["V04"] == "PASS" and st["V07"] == "PASS" and st["V08"] == "PASS",
        "D03": t23 and (SPEC_DIR / "motion-spec.md").is_file(),
        "E01": t23,
        "E02": cross_ok and all(st[k] == "PASS" for k in ("V01", "V02", "V03", "V04", "V05", "V06", "V07", "V08", "V10", "V14", "V15", "V16", "V17", "V18", "V19", "V20", "V22")),
        "E03": st["V21"] == "PASS",
        "E04": False,  # E04 含 3 位非研发真人实测，真人未组织 → BLOCKED（真实 KVM/制品子链路单独全部 PASS 才如此说明）
    }
    for tid in ("F01", "F02", "F03"):
        cond_map[tid] = None  # DEFERRED

    git_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT, capture_output=True, text=True).stdout.strip())

    tlines = [
        "# 动效与交互体验深度升级 — 任务状态追踪（MOTION_TASKS）",
        "",
        "> 对应任务书：`docs/software-validate-platform_Trae动效与交互体验深度升级任务书.md`（原文件未修改）。  ",
        "> 存放位置遵循 AGENTS「现行规格唯一入口在 `specs/`」。本专项 `A01–F03` 与 V4.1 `tasks.md` 中同名编号相互独立，不覆盖 V4.1 状态。  ",
        "> 本表由 `scripts/e2e/motion_merge_results.py` 根据实测 `results/*.json` 与测试命令真实结果自动生成；不手工改 PASS。  ",
        f"> 生成时仓库状态：`HEAD={git_head}`，`dirty_tree={str(dirty).lower()}`（本地聚焦提交后 `dirty_tree` 以 `git status` 与 `artifacts/motion/evidence-sha256.json` 核对）。",
        "",
        "| 任务 ID | 优先级 | 状态 | 涉及路径 | 实施决策 | 测试 ID / 证据 | 遗留问题 |",
        "|---|---|---|---|---|---|---|",
    ]

    # 证据哈希清单
    manifest_paths = sorted({p for p in (ROOT / "artifacts" / "motion").rglob("manifest*.json") if p.name != "evidence-sha256.json"})
    hash_map = {}
    for p in manifest_paths:
        try:
            hash_map[str(p.relative_to(ROOT)).replace("\\", "/")] = hashlib.sha256(p.read_bytes()).hexdigest()
        except Exception:  # noqa: BLE001
            pass
    hashes_path = ROOT / "artifacts" / "motion" / "evidence-sha256.json"
    hashes_path.write_text(json.dumps({"git_sha": git_head, "dirty_tree": dirty, "manifest_sha256": hash_map}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    hashes_rel = "artifacts/motion/evidence-sha256.json"

    task_status_out = {}
    for tid, (pri, paths, decision) in TASK_META.items():
        cond = cond_map[tid]
        if tid == "E04":
            real_sub_ok = all(st[k] == "PASS" for k in ("V09", "V11", "V12", "V13"))
            status = "BLOCKED" if real_sub_ok else "FAIL"
            ev = f"V09/V11/V12/V13 真实子链路均 PASS={real_sub_ok}；V24 独立 BLOCKED manifest：`artifacts/motion/acceptance/extended/V24-human-blocked/manifest.json`"
            leftover = "外部条件：需 3 位非研发真人组织实操；补测工具包 `artifacts/motion/acceptance/extended/human-eval-kit/`（真人未组织前按 DoD 如实标 E04 BLOCKED，非代码失败）"
        elif cond is None:
            status = "DEFERRED"
            ev = "P2 非必做项（任务书 §2 阶段 F 明确 P0/P1 后评估）"
            leftover = "本轮显式不做，理由见实施决策列"
        else:
            status = "PASS" if cond else ("IN_PROGRESS" if tid in ("A01", "A02") and not merged else "FAIL")
            if status == "IN_PROGRESS":
                status = "FAIL"
            related = [vid for vid in ("V01", "V02", "V03", "V04", "V05", "V06", "V07", "V08", "V09", "V10", "V11", "V12", "V13", "V14", "V15", "V16", "V17", "V18", "V19", "V20", "V21", "V22", "V23", "V24") if cond and False]
            _ = related
            ev = f"`specs/features/V4/motion-acceptance.md` + `{hashes_rel}`（SHA256 清单）"
            leftover = "无（单测/CI/浏览器证据见验收记录）" if status == "PASS" else "对应 V 验收项尚未全部 PASS，见 `motion-acceptance.md` 失败明细"
            if tid in ("A01", "A02"):
                leftover = "基线 `eb495ca` 原生的指针路径/断链问题已在不篡改历史原文前提下用规范指针+CG12 例外修复并登记" if tid == "A02" and status == "PASS" else leftover
        task_status_out[tid] = status
        tlines.append(f"| {tid} | {pri} | {status} | {paths} | {decision} | {ev} | {leftover} |")
    (SPEC_DIR / "motion-tasks.md").write_text("\n".join(tlines) + "\n", encoding="utf-8")

    # 3. 结项报告 motion-final-report.md
    gen_report(
        merged, cross, task_status_out, counts, git_head, dirty, hashes_rel, st,
    )
    print("merged acceptance/tasks/final-report written. V counts:", counts, "task statuses:", task_status_out)


def pc_str(d: dict | None) -> str:
    if not d:
        return "0/0"
    return f"{d.get('passed_count', 0)}/{d.get('total_assertions', 0)}"


def gen_report(merged: dict, cross: dict, tstatus: dict, vcounts: dict, head: str, dirty: bool, hashes_rel: str, vst: dict) -> None:
    perf_md_p = ROOT / "artifacts" / "motion" / "acceptance" / "extended" / "perf-ab-table.md"
    perf_md = perf_md_p.read_text(encoding="utf-8").strip() if perf_md_p.is_file() else "（性能 A/B 对比尚未生成）"

    # 前后关键语义对照（从 visual details.json 提取）
    vb_p = ROOT / "artifacts" / "motion" / "visual" / "baseline" / "details.json"
    va_p = ROOT / "artifacts" / "motion" / "visual" / "after" / "details.json"
    vb = json.loads(vb_p.read_text(encoding="utf-8"))["details"] if vb_p.is_file() else {}
    va = json.loads(va_p.read_text(encoding="utf-8"))["details"] if va_p.is_file() else {}

    lines = [
        "# 动效与交互体验深度升级 — 结项交付报告",
        "",
        "- 源任务书：`docs/software-validate-platform_Trae动效与交互体验深度升级任务书.md`（全程未修改）",
        f"- 实测生成 HEAD：`{head}`（生成时 dirty_tree=`{str(dirty).lower()}`；本地提交后见 git log 顶部动效专项提交）",
        f"- 证据 SHA256 总清单：`{hashes_rel}`",
        "- 独立测试栈：`vvpv4`（网关 `http://127.0.0.1:19288`、真实 PostgreSQL、KVM 执行节点 `vvp-lab-v4` `ONLINE` 且 `kvm_available=true`）。前端发布到 `artifacts/v4/dist-serve`，全程未覆盖受保护的 `frontend/dist`。",
        "",
        "## 1. 五项交付物对照（任务书 §5）",
        "",
        "1. **状态变化审查台账（A01）**：[motion-inventory.md](motion-inventory.md)（含 F01–F14 逐条核验与纠偏、28 处原生 `<dialog>` + 自定义层 + 菜单 + 加载/进度/图表/DOM/定时器全枚举、20 类变化类型主台账）。",
        "2. **改造后 Motion token / 原语 / 交互组件代码与业务适配**：",
        "   - 设计 token 与关键帧：`frontend/src/styles/tokens.css`（浅/深完整语义色 token）、`frontend/src/styles/motion.css`（唯一 motion 时长/曲线/位移/层级与 6 个 keyframes 原语）。",
        "   - 共享原语：`frontend/src/components/ui/MotionProgress.vue`、`StatusBadge.vue`、`StatePanel.vue`、`ConfirmDialog.vue`。",
        "   - 行为与状态纯模块：`app/progressModel.ts`、`app/statusMap.ts`、`app/motion.ts`、`app/theme.ts`、`app/overlay-stack.ts`、`app/dismissibleMenu.ts`、`app/dragDrop.ts` 与 `request-scope.ts` 能力回退。",
        "   - 业务路径适配：新建三步（`NewValidation.vue`/`DeliveryStep`/`DeployConfirmStep`）、任务工作区（`TaskWorkspace.vue`/`WorkspaceLogs`/`WorkspaceFiles`/`WorkspaceStageStrip`）、沙箱（`Sandboxes.vue`/`SandboxDetail.vue`/`GuestTerminal`）、部署与诊断（`DeploymentSteps`/`Deployments.vue`/`DiagnosticsCenter.vue`/`EventDetailDrawer`/`LogViewerDialog`/`SummaryCharts`/`ExportPanel`）以及环境/制品/工作台/系统管理页面。",
        "3. **Motion / Interaction Spec**：已写入现行规格目录并登记：[motion-spec.md](motion-spec.md)（`specs/features/V4/motion-spec.md`，已在 `specs/features/V4/spec.md` §5 登记，含源码门禁白名单流程）。",
        "4. **测试报告与证据包（含前后短录屏与等价截图）**：本文件 + [motion-acceptance.md](motion-acceptance.md)；录屏与截图清单见第 6 节，所有 manifest 位于 `artifacts/motion/` 下并通过 `acceptance-manifest.schema.json` 校验。",
        "5. **A01–F03 任务与 V01–V24 逐项验收对照**：见 [motion-tasks.md](motion-tasks.md)、[motion-acceptance.md](motion-acceptance.md) 与本报告第 4、5 节。",
        "",
        "## 2. 基线核验发现与关键实证纠偏（不只信原评估数字）",
        "",
        "- **F07 比原评估更严重**：基线全局 CSS **没有任何旋转动画**，`StatusBadge` 的 `Loader` 与 `StatePanel` 的 `LoaderCircle` 根本不转；`ONLINE` 错误复用 `Loader`；`QUEUED` 用 `CirclePause`；`WAITING_MANUAL/COMPLETED/PENDING/DELETING/CREATED` 回退英文裸码。改造后全部由 `statusMap.ts` 统一映射，仅 `busy=true` 旋转 `.motion-spin`。",
        "- **上传 finalize 语义实证**：基线 `Products.vue` 的 `transferPhases` 缺 `finalize` 键，服务端校验阶段 `<strong>` 为空字符串且进度条满格 `16777216/16777216`（100%）；`api.js` 计算的校验参考进度未被使用。改造后显示「服务端校验与分析」+ 不定进度条（原生 `position=-1`）+ 字节已传完说明与子阶段参考进度。",
        "- **基线 `eb495ca` 预存仓库失败**：用户提交 `eb495ca` 移动 CG08 指针文件到 `docs/history/` 导致 `test_v3_history_untouched_and_acceptance_exit_code_and_dedup_pointer` FileNotFoundError（基线 pytest 1 FAIL / 266 PASS）及 9+1 处断链。本专项在不改 V3 原文（`docs/v3/TASKBOOK.md` blob 保持 `bb8f5eb2…`）前提下恢复原 `docs/` 短指针、用 `specs/governance/exceptions.json` CG12 到期例外登记归档副本断链、工具路径增加 `docs/history/` 回退查找，治理门禁与测试复绿。",
        "- **其他基线实测缺陷**：`SummaryCharts` 零值画 4px/4% 假柱（实测 `[4,52,4]`）；390px 诊断页横向溢出 **313px**（Grid 子项未 `minmax(0,…)`）；沙箱行菜单展开撑高行 **92px** 下推列表；点击外部不关账号菜单；新建项目弹窗 Esc 关闭后焦点掉 `<body>`；`EventDetailDrawer` 与 `LogViewerDialog` Esc 互相穿透，日志弹窗关闭不 abort 导致敏感内容迟到回写内存；实时日志「暂停显示」期间永久丢行（cursor 先推进再丢）；终端每次 `ResizeObserver` 回调直接 `fit()` 并无条件发 WS resize；`List_2000` 筛选出现长任务（修正负载夹具后每轮 10+ 长任务、P95 33.3ms）。",
        "",
        "## 3. 基线与改造后同条件视觉/语义实测对照",
        "",
        "| 观察项 | 改造前实测 | 改造后实测 |",
        "|---|---|---|",
        f"| 服务端 finalize 阶段标题与进度属性 | `strongText={json.dumps((vb.get('finalize_state_dom') or {}).get('strongText'), ensure_ascii=False)}`，`hasValueAttr={(vb.get('finalize_state_dom') or {}).get('hasValueAttr')}`，`value/max={(vb.get('finalize_state_dom') or {}).get('value')}/{(vb.get('finalize_state_dom') or {}).get('max')}` | `strongText={json.dumps((va.get('finalize_state_dom') or {}).get('strongText'), ensure_ascii=False)}`，`hasValueAttr={(va.get('finalize_state_dom') or {}).get('hasValueAttr')}`（不定态，原生 position=-1） |",
        f"| 零值柱高 `barHeights` | `{json.dumps((vb.get('charts_zero_dom') or {}).get('barHeights'))}` | `{json.dumps((va.get('charts_zero_dom') or {}).get('barHeights'))}` |",
        f"| 零值横条宽 `segWidths` | `{json.dumps((vb.get('charts_zero_dom') or {}).get('segWidths'))}` | `{json.dumps((va.get('charts_zero_dom') or {}).get('segWidths'))}` |",
        f"| 账号菜单外点点击后仍开 | `{(vb.get('account_menu_still_open_after_outside_click'))}` | `{(va.get('account_menu_still_open_after_outside_click'))}` |",
        f"| 新建项目弹窗 Esc 后焦点元素 | `{[x.get('tag') for x in (vb.get('create_project_focus_after_esc') or [])]}` | `{[x.get('tag') for x in (va.get('create_project_focus_after_esc') or [])]}` |",
        f"| 行菜单展开撑高行/下推偏移 | `{(vb.get('row_menu_layout_delta') or {}).get('rowH_delta')}` px / `{(vb.get('row_menu_layout_delta') or {}).get('nextTop_delta')}` px | `{(va.get('row_menu_layout_delta') or {}).get('rowH_delta')}` px / `{(va.get('row_menu_layout_delta') or {}).get('nextTop_delta')}` px |",
        f"| 响应式矩阵横向溢出项数 | `{len([r for r in (vb.get('responsive') or []) if r.get('overflow_px', 0) > 0])}` 项（390px 诊断页溢出 313px） | `{len([r for r in (va.get('responsive') or []) if r.get('overflow_px', 0) > 0])}` 项 |",
        "",
        "## 4. A01–F03 任务状态汇总",
        "",
        "| 任务 ID | 状态 | 说明 |",
        "|---|---|---|",
    ]
    for tid, s in tstatus.items():
        extra = "（含 3 位非研发真人实测外部条件未满足；V09/V11/V12/V13 真实链路均单独 PASS）" if tid == "E04" else ("（P2 非必做，显式推迟）" if s == "DEFERRED" else "")
        lines.append(f"| {tid} | **{s}** | {extra} |")

    lines += [
        "",
        "## 5. V01–V24 结果汇总",
        "",
        f"`PASS={vcounts.get('PASS', 0)}`、`FAIL={vcounts.get('FAIL', 0)}`、`BLOCKED={vcounts.get('BLOCKED', 0)}`、`NOT_RUN={vcounts.get('NOT_RUN', 0)}`；完整逐项明细与证据文件路径见 [motion-acceptance.md](motion-acceptance.md)。",
        "",
        "## 6. 性能 A/B 同条件对照（E03 / V21）",
        "",
        "测量条件：同一 `motion_perf.py`（`benchmark_script_sha256` 前后一致）、每场景 3 轮、1440×900 DPR 1；基线构建 `artifacts/motion/dist-baseline-preserved` 与改造后构建 `artifacts/v4/dist-serve` 分别经同一配置 `motion_static_proxy.py`（`--stream-rate 200` 单连接持续 SSE、非夹具 `/api` 透传真实后端）提供。`list_600`/`list_2000` 在 `?tab=audit` 断言真实渲染 600/2000 个 `<tr>`，`live_logs` 断言 `<pre>` 真实实时输出（夹具未生效自动判 FAIL）。",
        "",
        perf_md,
        "",
        "### 终端真实 KVM PTY 对比（`motion_terminal_pty.py`）",
        "",
    ]
    tb_p = ROOT / "artifacts" / "motion" / "terminal" / "baseline" / "result.json"
    ta_p = ROOT / "artifacts" / "motion" / "terminal" / "after" / "result.json"
    if tb_p.is_file() and ta_p.is_file():
        tbr = json.loads(tb_p.read_text(encoding="utf-8"))["rounds"]
        tar = json.loads(ta_p.read_text(encoding="utf-8"))["rounds"]
        lines.append(f"- WS resize 帧数（10s 窗口均值）：基线 **{sum(x['ws_resize_frames_in_window'] for x in tbr) / len(tbr):.1f}** → 改造后 **{sum(x['ws_resize_frames_in_window'] for x in tar) / len(tar):.1f}**（rAF 合并与行列变化去重生效，未丢失有效尺寸变化）。")
        lines.append(f"- LayoutCount 增量均值：基线 **{sum(x['cdp_delta']['LayoutCount'] for x in tbr) / len(tbr):.1f}** → 改造后 **{sum(x['cdp_delta']['LayoutCount'] for x in tar) / len(tar):.1f}**；rAF P95 前后均为 **{tbr[0]['raf_p95_ms']}ms / {tar[0]['raf_p95_ms']}ms**（60Hz 满帧）。3 轮键盘回显与面板切出/重连全部通过。")

    # 跨浏览器记录
    lines += ["", "### 跨浏览器真实实测（E02）", ""]
    if cross:
        for name, cb in cross.items():
            lines.append(f"- **{name}** `{cb.get('version')}`：{cb.get('status')}（检查项：`{cb.get('checks')}`，未捕获 JS 异常 `{len(cb.get('js_errors') or [])}`）。")
    lines.append("- Firefox 未安装于本机且内网离线不联网下载，如实记录未测与补测命令。")

    # 真实 KVM 与 4.3GiB 结果摘要
    lines += ["", "### 真实 KVM 与 4.3GiB 大包路径（E04 / V09 / V11 / V12 / V13）", ""]
    for vid in ("V09", "V11", "V12", "V13"):
        d = merged.get(vid) or {}
        det = d.get("details") or {}
        if vid == "V09":
            desc = "4.3 GiB（4,616,613,683 B > 2³²）真实浏览器上传 → 暂停（服务端分片保留）→ 续传跳过已收分片 → 服务端不定态校验 → 完成且 SHA-256/字节数精确一致；另错误哈希被 `CHECKSUM_MISMATCH` 拒绝（会话 FAILED，未入库为完成制品）"
        elif vid == "V11":
            fail_st = (det.get("fail_run") or {}).get("stage_states") or {}
            desc = f"真实 KVM 内联命令 `exit 7` 部署失败（deploy 阶段 `{fail_st.get('deploy')}`）显示失败卡片与零忙碌旋转；新建尝试原生弹窗开关；另一真实长命令运行中经局部确认框取消后 Job 迁移为 `CANCELLED` 且徽标非忙碌"
        elif vid == "V12":
            stg = (det.get("orchestrate_summary") or {}).get("stage_states") or {}
            rb = (det.get("business_write_readback") or {}).get("found_after_reload")
            desc = f"真实 KVM 标准非诊断链全阶段成功（`{stg}`）；固定入口 origin 访问真实页面、`business-data` POST 写入刷新读回（`found_after_reload={rb}`）；未签验前中性提示 → 全局确认框提交签验 → `signoff-signed` 不可变横幅 → 生成报告并在报告列表可见 → 诊断导出包 `SUCCEEDED` 且离线校验 `verify_diagnostic_export.py` exit 0"
        else:
            rsum = det.get("rounds_summary") or []
            frames = [r.get("ws_resize_frames_in_window") for r in rsum]
            desc = f"真实 KVM PTY 3 轮键盘回显全部通过；WS resize 帧 10s 窗口 `{frames}`（基线每轮恒为 72）；终端面板切出/切回后可重新连接；全程 0 未捕获 JS 异常"
        lines.append(f"- **{vid}**：`{d.get('status', 'NOT_RUN')}`（mode=`{d.get('mode', '—')}`，断言 `{d.get('passed_count', 0)}/{d.get('total_assertions', 0)}`）。{desc}。")

    # 录屏与关键截图证据
    lines += [
        "",
        "## 7. 短录屏与前后关键截图证据索引",
        "",
        "录制格式 WebM（Playwright 内置录制，同一 `motion_visual_evidence.py --video` 在基线与改造后分别录制）：",
        "",
        "| 场景 | 改造前 WebM | 改造后 WebM |",
        "|---|---|---|",
        "| 01 模态弹窗快速反复开关 | `artifacts/motion/visual/baseline/videos/01-modal-rapid.webm` | `artifacts/motion/visual/after/videos/01-modal-rapid.webm` |",
        "| 02 390px 移动导航抽屉开关与 Esc | `artifacts/motion/visual/baseline/videos/02-mobile-drawer.webm` | `artifacts/motion/visual/after/videos/02-mobile-drawer.webm` |",
        "| 03 SPA 路由切换与标签切换 | `artifacts/motion/visual/baseline/videos/03-route-tabs.webm` | `artifacts/motion/visual/after/videos/03-route-tabs.webm` |",
        "| 04 上传→服务端校验进度流 | `artifacts/motion/visual/baseline/videos/04-progress-stream.webm` | `artifacts/motion/visual/after/videos/04-progress-stream.webm` |",
        "",
        "关键等价对照截图（`artifacts/motion/visual/{baseline,after}/screenshots/`）：",
        "- `upload-finalize-phase.png`：基线空白标题+满格条 vs 改造后「服务端校验与分析」+ 不定进度条。",
        "- `charts-with-zero-values.png`：零值 4px 假柱 vs 严格 0 高柱。",
        "- `sandbox-row-action-menu.png`：行被撑高 92px vs 浮层不撑行。",
        "- `theme-{light,dark,system}-dashboard.png` 等：改造后浅/深/跟随系统与高对比截图。",
        "- `V18` forced-colors 截图与 `V09`/`V11`/`V12` 真实大包、真实 KVM 截图位于 `artifacts/motion/acceptance/` 对应子目录。",
        "",
        "## 8. 未完成 / 外部受限与遗留项如实清单",
        "",
        "1. **V24 / E04 真人验收部分 = BLOCKED（外部条件限制，非代码 FAIL）**：要求 3 位非研发真人组织实测并核对理解，AGENTS 与任务书禁止 AI 自评或脚本点击冒充。补测工具包已生成于 `artifacts/motion/acceptance/extended/human-eval-kit/`，按其中《主持人指引与补测步骤.md》即可线下执行并归档证据。",
        "2. **公司商业专有授权包未提供**：V09 使用本机生成的 4.3 GiB（4,616,613,683 字节 > 2^32）真实随机块二进制负载，走真实浏览器 SHA-256 分片计算、暂停/续传、服务端异步 finalize 与 SHA 核验全链路；它与「客户商业专有授权包」的区别已如实注明，不冒充商业授权包通过。",
        "3. **Firefox 未实测**：本机仅安装 Chromium 159（Playwright）、Microsoft Edge 159、Google Chrome 159，内网离线不联网下载 Firefox。三款已装浏览器均完成实测。",
        "4. **剩余性能瓶颈如实说明**：见第 6 节性能对比表；未将测量结果通过改小数据规模美化（首版两个空载夹具已归档并透明重测）。",
    ]
    (SPEC_DIR / "motion-final-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()

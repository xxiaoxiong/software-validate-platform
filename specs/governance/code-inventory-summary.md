# 代码资产治理清单摘要（CG01/CG02/CG11/CG12）

> 由 `scripts/ci/governance_scan.py` 自动生成（扫描器版本 1.0.0）。**只读扫描，永不删除文件；工具候选不等于删除批准。**

## 1. 扫描快照与仓库规模
- 扫描时间（UTC）：`2026-12-28T08:24:49.096524Z`；HEAD commit：`2c919474e94effc8a49c517ef61be43366ca3d04`；dirty：`True`
- Git 跟踪文件数：510；本次纳入扫描文件数（含未忽略新文件）：632；目录节点数：89
- 各主要目录文件数：`{".": 6, ".github": 3, "agents": 23, "backend": 161, "deploy": 11, "docker": 4, "docs": 36, "frontend": 122, "scripts": 197, "shared": 10, "specs": 28, "testdata": 31}`
- 物理行数（含空行/注释，按后缀）：`{"go": 5483, "js": 1466, "md": 6106, "other": 38562, "ps1": 1195, "py": 78163, "sh": 3110, "ts": 4347, "vue": 17383}`
- 后端 app Python AST 解析异常文件数（并行写入容错记录）：0

## 2. 入口与契约盘点
- 前端路由静态记录数：0；router 动态 import 数：15；未解析 router import：0
- 后端 API 装饰器路由记录数（含方法+路径）：201
- 后台任务类型 HANDLERS 数：16（键：`artifact.finalize`, `audit.retention`, `deployment.checks`, `deployment.execute`, `diagnostic.export`, `image.validate`, `node.reconcile`, `report.generate`, `sandbox.collect`, `sandbox.create`, `sandbox.delete`, `sandbox.reap`, `sandbox.reset`, `sandbox.start`, `sandbox.stop`, `validation.orchestrate`）
- SQLAlchemy 表数：52；Pydantic 模型数：59；含 `__main__` 的 Python CLI 脚本数：3
- Alembic 迁移：链有效 `True`，head = `['e7f8a9b0c1d2']`，revision 数 `13`

## 3. code-inventory 分类统计（严格七枚举）
- `ARCHIVE`：0
- `DEAD_CONFIRMED`：0
- `DUPLICATE`：1
- `GENERATED/RUNTIME`：0
- `LEGACY_ACTIVE`：0
- `LIVE`：214
- `UNKNOWN`：47

## 4. 工具原始候选 vs 引用复核后结论
- **内置 AST 零引用函数门禁源**：15 个候选（指纹登记入 baseline；基线后新增未豁免即失败；当前 CSV 均标 `UNKNOWN` 待人工复核，绝不直接标 `DEAD_CONFIRMED`）。
- **Ruff F401/F841**：tool_available=`True`，原始候选 0 条。
- **Vulture（min-confidence 80）**：tool_available=`True`，退出码 `3`，原始候选 5 条 → 交叉复核为 `LIVE`（误报/已引用）0 条、保护动态入口 `0` 条、仍需人工复核 `UNKNOWN` 5 条。
- **Knip 5.41.1**：tool_available=`True`，原始未使用文件候选 43 个、导出候选 33 个 → 经 src 显式 import 解析与全文交叉复核后，文件候选判 `LIVE` 42 个、仍 `UNKNOWN` 待复核 1 个。
  - 已知工具限制：Knip 5.41.1 内置 Vue 编译器 `tsScriptBodies` 只抽取 `<script lang="ts">`，本仓大量 `<script setup>`（纯 JS）SFC 的 import 边被 Knip 漏抽，因此出现 `ValidationTasks.vue`、`AppShell.vue` 等被误报为未使用文件；本扫描器以 `frontend/src` 显式 import 解析复核纠正（例如 `ValidationTasks.vue` 被 `Workbench.vue` 导入，判 `LIVE`）。
  - `Wizard.vue` 标 `LEGACY_ACTIVE`（`router.js` 仍注册 wizard 路由；按 ADR-0005 待前端收敛为兼容重定向后退役，当前绝不删除）。

## 5. 循环依赖与规模/复杂度提醒（CG11）
- 后端 `app.*` 模块导入强连通分量（导入环）数量：**4**（基线指纹登记；门禁只拦截基线外新增环，不谎报当前为 0）。
  - 环：`app.diagnostics.emit` ↔ `app.observability`
  - 环：`app.jobs.handlers` ↔ `app.workbench.orchestrator`
  - 环：`app.product.finalize` ↔ `app.storage.uploads`
  - 环：`app.sandbox.service` ↔ `app.workbench.endpoints`

### 行数 Top 20 文件（全部扫描文件）

| 文件 | 物理行数 |
|---|---:|
| `docs/history/软件交付环境仿真与兼容性验证平台_详细设计说明书_v1.0.docx` | 18336 |
| `frontend/package-lock.json` | 4947 |
| `specs/governance/scan-report.json` | 4830 |
| `backend/app/diagnostics/export.py` | 2749 |
| `scripts/ci/governance_scan.py` | 2575 |
| `docs/history/软件交付环境仿真与兼容性验证平台_产品需求规格说明书_v1.0.docx` | 2103 |
| `backend/app/sandbox/service.py` | 1933 |
| `backend/app/workbench/planning.py` | 1484 |
| `backend/app/api/sandbox.py` | 1276 |
| `backend/app/diagnostics/query.py` | 1245 |
| `backend/requirements-container.lock` | 1225 |
| `backend/app/models.py` | 1185 |
| `testdata/v3/environment/customer-a-ubuntu2204-docker.json` | 1172 |
| `scripts/e2e/v4_real_kvm_suite.py` | 1166 |
| `agents/collector/collect_linux.go` | 1111 |
| `scripts/p8/at14_clean_guest_deploy.py` | 1041 |
| `frontend/src/views/SandboxDetail.vue` | 1005 |
| `backend/tests/test_workbench_v3.py` | 985 |
| `frontend/src/views/Products.vue` | 978 |
| `frontend/src/components/domain/ApplicationAccessPanel.vue` | 977 |

### Python 最大函数圈复杂度 Top 15（AST 近似）

| 文件 | 行数 | 最大函数行数 | 最大圈复杂度 | 平均圈复杂度 |
|---|---:|---:|---:|---:|
| `backend/app/workbench/planning.py` | 1484 | 481 | 232 | 17.3 |
| `backend/app/diagnostics/export.py` | 2749 | 725 | 220 | 14.44 |
| `backend/app/diagnostics/guide.py` | 551 | 413 | 188 | 33.67 |
| `backend/app/reports/render.py` | 448 | 245 | 126 | 45.0 |
| `backend/app/sandbox/service.py` | 1933 | 243 | 110 | 13.84 |
| `backend/app/workbench/orchestrator.py` | 930 | 421 | 105 | 20.83 |
| `backend/app/execution/runner.py` | 753 | 330 | 103 | 15.0 |
| `backend/app/compatibility/plan.py` | 614 | 235 | 84 | 13.11 |
| `backend/app/api/deployment.py` | 771 | 132 | 80 | 12.42 |
| `backend/app/api/workbench.py` | 758 | 165 | 75 | 8.63 |
| `backend/app/product/finalize.py` | 515 | 275 | 67 | 13.36 |
| `backend/app/compatibility/engine.py` | 557 | 160 | 65 | 15.11 |
| `backend/app/diagnostics/emit.py` | 271 | 78 | 59 | 15.71 |
| `backend/app/api/products.py` | 964 | 116 | 58 | 9.38 |
| `backend/app/diagnostics/retention.py` | 678 | 201 | 54 | 15.1 |

## 6. 依赖与锁文件交叉复核（CG10）
- Python requirements 固定版本与 `requirements-container.lock` 一致性：`True`（不一致项 0）。
- Python 依赖状态统计：imported=12，隐式运行时受保护=3，未直接 import 待复核=4。
- npm 依赖：package.json 声明项 LIVE（src/config 有引用）=21，待复核 UNKNOWN=0；Knip 报出的 `@noble/hashes`、`@xterm/*` 均在源码找到显式 import（Knip 漏抽纯 JS SFC 边导致的误报），不修改 package.json/lock。
- 详细依赖与漏洞扫描汇总见 `dependency-report.json`（本目录）。

## 7. 失效 Markdown 相对链接（CG12）
- 检查相对链接数：945；运行期路径（artifacts/var/log/node_modules）忽略计数：871（README/AGENTS 已说明 artifacts 证据需配套本地归档）。
- 当前非运行期失效链接：2（其中历史 `docs/` 基线豁免项登记在 inventory-baseline.json，基线后新增失效链接或未豁免严格文档失效链接将失败）。

## 8. 已执行与建议治理动作（禁止盲删声明）
- **已执行**：`docs/` 根目录与 `docs/v3/TASKBOOK.md` 字节完全相同的 V3 任务书合并——保留 `docs/v3/TASKBOOK.md` 原全文不动，另一路径改为指向它的短指针文件（保留外部深链可达性，证据记录于 code-inventory.csv `review_status=approved` 行）。
- **未机械执行**：未物理删除任何 `DEAD_CONFIRMED` 项；未强删/强改 `Wizard.vue`；未物理搬移历史 `scripts/p0..p8`/`v2`/`v3`（原位标 `ARCHIVE`/`LEGACY_ACTIVE` 并在 `scripts/archive/README.md` 建索引）；未改 `requirements.txt`、`requirements-container.lock`、`package.json` 或锁文件。
- **删除审批纪律（ADR-0005）**：任何删除必须走「小批次、列清单与替代路径、六类复核（源码/CLI 与脚本、动态调用与字符串引用、文档链接与外部 URL、API 兼容与离线打包 allowlist、测试/迁移/平台差异、独立回归验证）、独立小提交可回滚」。扫描器本身不提供 `--fix`/`--delete`。

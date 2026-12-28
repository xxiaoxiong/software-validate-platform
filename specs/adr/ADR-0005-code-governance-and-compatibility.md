# ADR-0005 代码治理分类、删除审批与历史兼容边界

- 状态：`Accepted`（V4.1）

## 1. 分类与工具纪律
- 分类枚举：`LIVE`、`DUPLICATE`、`LEGACY_ACTIVE`、`DEAD_CONFIRMED`、`ARCHIVE`、`GENERATED/RUNTIME`、`UNKNOWN`（定义与任务书 F.1 一致）。
- 工具只出候选：Ruff（E/F/W）+ Vulture（锁定版本、带保护 allowlist、仅高置信且仍需引用复核）+ Knip（配置 Vite/Vue 路由/动态 import/入口）+ AST 引用可达性 + 重复 blob SHA 与近似 token 重复度 + 依赖清单交叉比对 + Markdown 相对链接有效性 + 函数/文件规模趋势。
- **扫描器永不删除文件**（无 `--fix`/`--delete` 默认路径，显式删除动作不在工具内提供）。任何删除必须走「小批次、列清单与替代路径、六类复核（源码/CLI/动态调用/文档链接/API 与离线打包/测试迁移与平台差异）、跑回归、独立小提交」流程，提交记录回滚路径。无法确认的一律 `UNKNOWN` 并写负责人/复核日期；例外写到期日（CI 检查到期即失败）。
- 动态入口保护清单（默认不判 DEAD）：`FastAPI` 装饰器路由与依赖、`SQLAlchemy` 模型与 Alembic env/versions、Pydantic 模型字段、Vue 路由懒加载组件、动态 `import()`、事件名注册/装饰器（`@event.listens_for`）、`HANDLERS` 字典任务类型、Worker CLI 入口（`python -m app.worker`）、`app.cli` 子命令、Go `main`/`init`/build tags、脚本被 `subprocess`/`bash`/`powershell` 字符串引用、打包/安装/离线脚本。

## 2. 现行治理决策（基线复核后执行）
1. **V3 任务书完全重复文档**：`docs/software-validate-platform_Codex第三轮_真实交付闭环与用户体验重构任务书_v3.0.md` 与 `docs/v3/TASKBOOK.md` blob SHA 完全相同。保留 `docs/v3/TASKBOOK.md` 为历史原文，另一份先用链接检查确认引用后改为短索引/指针（或迁移归档索引并保留跳转说明），同时更新全部链接；`specs/` 为唯一现行规范入口。
2. **旧九步 `Wizard.vue`**：`/projects/:projectId/wizard/:taskId` 迁移为 Vue Router `redirect` 到 `/projects/:projectId/validation/:taskId`（保留 query 与 hash；若有 `attemptId` 参数一并透传）；旧 `validation-attempt-detail`（`/wizard/:taskId/attempts/:attemptId`）保留有效深链（复用 `ValidationAttemptDetail.vue` 或迁入工作台尝试选择参数 `?attempt_id=`）。`Wizard.vue` 内仍独有的有效操作先核对是否已被工作台覆盖（历史复验、手工转配方、签验、报告均已在新工作台）；未覆盖的选项以兼容 adapter 形式接到工作台，验证全绿后删除旧双业务实现或降为薄壳（删除记录 inventory 证据）。`ValidationAttemptDetail.vue`、`ValidationTasks.vue` 有真实调用方，**不删除**；`Workbench` 与 `ValidationTasks` 共用同一 `listTasks` 查询源。
3. **高级工具页共享领域组件**：`TaskWorkspace.vue`、`SandboxDetail.vue`、`Deployments.vue` 的终端、文件、应用访问、检查/生命周期操作统一复用 `components/domain/*` 与 `features/` composable，不在三个页面分别实现状态机。深链 `/sandboxes/:id`、`/deployments/:id`、`/environments/:id`、`/products/:id` 保留并可刷新。
4. **scripts 分组（181+ 文件）**：
   - 生成 `specs/governance/scripts-inventory.csv` 与 `scripts/archive/README.md`（索引，含来源轮次、用途、是否绝对路径/特定机器绑定、重放前提、commit）。
   - 现行维护入口放入 `scripts/ci/`、`scripts/release/`、`scripts/dev/`、`scripts/e2e/`（新建 V4 脚本直接放此处）。`scripts/p8/package_offline.py` 当前仍被 README 离线命令引用：**保留原路径不动**（或复制/迁移后保留原路径薄 wrapper 转发并跑打包 smoke 验证），避免破坏外部离线命令；`scripts/v3/acceptance_index.py` 保留原路径与原退出码语义（当前 26 PASS/4 BLOCKED → 退出码 **2**，不得改成 0 掩盖未完成项），V3 历史脚本若因被测试/文档引用或具备重放价值保留原位并标 `LEGACY_ACTIVE`/`ARCHIVE`，绝不整目录盲删。
   - 历史 p0–p7、v2 中明确一次性、含硬编码临时容器/端口且无当前引用的实验脚本，仅在有充分引用扫描证据与 inventory 条目时小批次移到 `scripts/archive/<phase>/` 并同步更新引用；默认保守标 `ARCHIVE`（原位或归档目录均可追溯，不进离线运行包——检查 `scripts/p8/package_offline.py` 打包清单确认只打包部署必要文件）。
5. **目录结构**：按任务书 F.2 渐进演进，不一次性大搬家导致导入路径断裂。新增后端包 `app/diagnostics/`（审计模型仍在 `models.py` 统一 metadata，`audit.py` 保持导入门面）；前端新增 `src/features/`、`src/api/`、`src/styles/`，既有 `views/` 页面作为薄路由 orchestrator 组合 features 组件。`models.py` 若拆分需先保留 `app.models` 导入门面并验证 Alembic metadata 不变；本轮保持 `models.py` 单一 metadata 入口并对大文件拆分服务层优先。

## 3. 删除前后行为回归（D28/D29）
任何 `DEAD_CONFIRMED` 删除项必须在 `specs/governance/code-inventory.csv` 有：`path/symbol`、删除前引用扫描输出摘要、替代路径、相关测试 ID、commit、review 结论；合并后跑全量 pytest、ruff、typecheck、vitest、build、Go vet/test 与关键深链浏览器回归，业务数据与原始证据零误删。

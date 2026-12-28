# AGENTS.md — AI 代理与开发者的第一入口

本文件约束所有在本仓库工作的 AI 编程代理和开发者。修改代码前必须先读本文件以及 `specs/` 下对应规格；子目录如出现局部 `AGENTS.md`，只补充该目录的局部规则，不重复根规则。

## 1. 项目目的与边界

软件交付环境仿真与兼容性验证平台：在隔离 Guest（QEMU/KVM，TCG 仅诊断）中复现客户环境，离线导入 Docker Compose / 原生脚本 / 命令 / 多文件交付集合，自动或手工安装，分层探测应用入口，完成业务验收、签验与不可变报告，并提供可追溯审计与全链路诊断导出。

- 保留模块化单体：Vue 3 + TypeScript/JavaScript 前端、FastAPI + SQLAlchemy + PostgreSQL 后端、Python Worker、Go collector / host-agent、QEMU-KVM、Nginx 网关。
- 不纳入范围：GPU/NPU 仿真、K8s/SaaS 多租户、分布式调度、自动猜测执行所有部署命令、强制接入 LLM。LLM 仅可作为用户确认前的建议（P2），绝不决定兼容性结论。
- 内网、离线、Windows 浏览器使用者、Linux 执行节点、国产 Linux 是设计约束。核心链路不得依赖云服务或外部 AI API。

## 2. 目录与模块边界（唯一事实源在 `specs/`）

- `specs/`：现行产品、架构、契约、ADR、V4 规格与任务状态的唯一入口。`docs/v1..v3`、`docs/history` 为历史版本记录，不得改写历史 PASS/BLOCKED。
- `backend/app/api/`：HTTP/WS/SSE 边界、鉴权、DTO；薄 handler，业务规则进 service。
- `backend/app/workbench/`：任务/尝试/阶段契约、状态聚合、幂等动作、编排、端点与授权会话。
- `backend/app/sandbox/`、`execution/`、`product/`、`storage/`、`jobs/`、`reports/`：各自领域服务与权威状态迁移点。
- `backend/app/audit.py` + `backend/app/redaction.py` + `backend/app/diagnostics/`：唯一审计写入与脱敏入口、只读投影查询、导出与保留；禁止并行再造第二套日志写入实现。
- `frontend/src/app/`：路由、导航、壳、请求作用域。`frontend/src/components/ui/`：无业务规则的设计系统组件。`frontend/src/features/`：按垂直领域拆分的组件/composable/typed adapter。`frontend/src/api/`：OpenAPI 生成类型与 typed client。`frontend/src/styles/`：tokens/base/layout。
- `agents/`：Go collector 与 host-agent；host-agent 只暴露类型化 RPC，绝不开放任意 shell/journalctl/任意文件读取接口。
- `scripts/ci/`、`scripts/release/`、`scripts/dev/`、`scripts/e2e/`：现行 CI、发布、开发自检与可重复 E2E。`scripts/archive/` 只存历史实验脚本并带索引 README。`scripts/p8/package_offline.py` 与 `scripts/v3/acceptance_index.py` 为仍在使用的入口，移动前必须迁移所有引用并回归。
- `artifacts/`、`var/`、`log/`：本地生成物、运行数据与日志，Git 忽略，严禁提交或整体打包进离线包。原始任务书 Markdown 保持未跟踪、未修改。

## 3. 标准命令

Windows PowerShell（本仓库开发基线）：
- 一键自检：`powershell -ExecutionPolicy Bypass -File scripts/ci/check.ps1`（Linux 对等：`bash scripts/ci/check.sh`）。
- 前端：`npm --prefix frontend run typecheck`、`npm --prefix frontend run lint`、`npm --prefix frontend run test:unit`、`npm --prefix frontend run build`。
- 后端测试：`VVP_TEST_DATABASE_URL=postgresql+psycopg://...:55432/vvp_test_<slice>` 后 `python -m pytest backend/tests -q`。**只允许库名匹配 `^vvp_test(_[a-z0-9]+)?$` 的独立一次性测试库**，测试会重建其 public schema。
- 静态检查：`python -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts`。
- 迁移检查：在临时库执行 `alembic upgrade head` / 指定历史点验证升降级（`backend/` 目录下 `python -m alembic ...`）。
- 治理与离线校验：
  - `python scripts/ci/governance_scan.py --check`（只读报告 + CI 门禁，永不删除文件）
  - `python scripts/ci/verify_diagnostic_export.py <export.zip|manifest.json>`（离线校验诊断包）
  - `python scripts/ci/capture_baseline.py --help`（动态证据 manifest）
- 本地启动：`start.bat`（Windows，内部调用 `deploy/start.ps1`，构建指纹不一致自动重建前端）；Linux 对等入口 `deploy/start.sh` 与 `scripts/dev/*.sh`。

## 4. 安全红线

1. **禁止在真实宿主执行用户交付脚本/命令**：用户制品与脚本只能在隔离 Guest 内执行；后端控制面只做静态流式扫描（限资源、防 zip slip/符号链接/解压炸弹/特殊设备）。
2. 生产 `VVP_JWT_SECRET` ≥ 32 字节；禁止提交 `.env`、token、私钥、真实客户制品、数据库 dump。测试密钥/canary 只能是显式合成的测试值。
3. 审计与日志只经 `app.audit` / `app.diagnostics.emit` 写入并默认脱敏。不得记录 `Authorization`、Cookie、Bearer、`token`、密码、私钥、URI userinfo/query secret、preview URL token、终端按键/回显、完整请求体或数据库连接串。错误码、状态码、关联 ID 不得被脱敏误删。
4. 应用访问使用稳定非秘密 origin（`<origin_key>.<app_access_domain>`）+ HttpOnly host-only 短期会话 Cookie；长期 bearer 不拼入 URL，平台凭据绝不转发给 Guest 应用。HTTPS upstream 默认校验证书链（自定义 CA 经配置提供），禁止静默 `-k`。
5. `audit_logs` 为 append-only（DB trigger + ORM 守卫 + 哈希链；保留清理须显式角色、`app.allow_audit_retention` GUC 与审计事件）。已签报告与签验代次证据不可原位覆盖。
6. 应用代理、查询、详情、聚合、SSE、文件、导出创建与下载每次都必须重新校验项目/系统权限；跨项目资源返回不泄露存在性的 `404` + `error_code=ACCESS_DENIED` 并记录拒绝审计。

## 5. 数据迁移与兼容性

- 历史 SQL/Alembic 迁移不改写、不删除、不合并。新结构只通过新 revision 迁移（当前链 head 见 `backend/migrations/versions/`）。
- 迁移涉及已有数据时必须可升级、可回滚（或有明确经评审的恢复方案，如先备份再恢复），不得把“自动删表/清数据”当回滚。
- 跨环境恢复必须沿用原平台 `VVP_JWT_SECRET`（节点 token 等以 Fernet 密文存库），否则重新登记节点与凭据。
- 旧 URL/API 退役必须先有兼容重定向或 adapter 并实测深链/书签；`Workbench.vue` 与 `ValidationTasks.vue` 共享同一列表查询与组件。

## 6. AI 开发自检与完成定义（红测 → 实现 → 绿测）

- 先读 `specs/features/V4/tasks.md` 与相关契约；修改前尽量先写失败回归测试，再实现，再跑绿；不得通过删除断言、skip E2E、放宽权限或直接改 DB 状态来取得 PASS。
- 维护 `specs/features/V4/tasks.md` 状态：`TODO / IN_PROGRESS / PASS / FAIL / BLOCKED`。标 `PASS` 必须有当前 commit（或记录脏树）的真实命令输出与证据文件哈希；历史 V3 PASS 不自动继承。
- 测试证据 manifest 由实际运行输出动态生成，包含 `git_sha`、`dirty`、`component_hashes`、`fixture_sha256`、`mode`（`REAL_KVM` / `REAL_ARTIFACT` / `SIMULATED` / `UNIT` / `L1_POSTGRES` / `L2_BROWSER_SIMULATED`）、`runner_type`、起止时间、日志/截图 SHA256 与清理结果。代码或配置改变后旧证据自动视为 `STALE`。
- 真人用户验收（D03/D43 等要求 3 位非研发用户）只能由真实人完成；AI 自评、脚本模拟点击不得标为真人 PASS，缺人时如实 `BLOCKED`。公司真实授权包、真实客户画像、国产 OS/物理 ARM 未提供时对应项 `BLOCKED`。
- 测试完成后清理自建沙箱与测试栈资源：自建域数为 0，`active_sandboxes / active_preview / active_jobs` 均为 0；不删除非本任务创建的用户资源（如有历史遗留，单独记录归属）。
- Git 提交仅本地提交，每次提交聚焦一个可审查纵向切片并写明任务编号与验证命令；不推送远端、不改写历史提交。绝不使用 `git clean -fdx` 或批量清空 `var/artifacts/log`。

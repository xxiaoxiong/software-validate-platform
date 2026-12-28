# frontend/ 局部规则（只补充根 `AGENTS.md` 未覆盖的前端局部约束）

- 路由与懒加载入口集中在 `src/app/router.js`；旧路由退役先改兼容 `redirect`（保留 query/hash/attemptId），不得未验证深链就删页面文件（D29、ADR-0005）。
- 新代码优先使用 `src/api/` 生成类型/typed client 与 `src/features/` 领域 composable；`any` 不得用来绕过契约（C05）。
- `ValidationTasks.vue` 与 `Workbench.vue` 共享列表查询与组件；`components/ui/` 只放无业务规则设计系统组件，`components/domain/` 复用领域能力，不在 `TaskWorkspace`/`SandboxDetail`/`Deployments` 重复实现状态机（CG04–CG06）。
- 本机有挂载中的历史栈时，构建测试使用临时输出目录：`npm run build -- --outDir <临时目录>`，不要覆盖运行中栈挂载的 `frontend/dist`（正常启动由 `deploy/check_frontend_stamp.py ensure` 安全替换）。

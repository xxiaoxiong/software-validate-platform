# backend/ 局部规则（只补充根 `AGENTS.md` 未覆盖的后端局部约束）

- API 路由薄 handler 放 `app/api/`，任务/尝试/阶段状态与幂等动作统一走 `app/workbench/`，不要在各 router 或页面 service 另建第二套状态机（A03/CG05）。
- 审计事实只经 `app.audit` 写入，诊断事件与导出只经 `app.diagnostics`；新增可诊断错误码与事件字段同步更新 `specs/contracts/`（C05/G 组）。
- Alembic 迁移只新增不改旧：`backend/migrations/versions/` 保持单一 head，`downgrade` 不得靠删业务数据当恢复手段（ADR-0005、D24/D45）。
- pytest 连接 URL 使用环境变量 `VVP_TEST_DATABASE_URL` 且库名必须匹配 `^vvp_test(_[a-z0-9]+)?$`（`tests/conftest.py` 会重建 public schema）；可用 `scripts/dev/self-check.ps1 -Action quick` 自检。
- OpenAPI 变更后由维护者运行 `python scripts/dev/generate_openapi_types.py` 同步前端类型（若已启用生成文件），CI `--check` 防漂移（C05）。

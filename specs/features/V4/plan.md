# V4 实施计划（纵切片顺序与并行边界）

## 阶段对齐任务书 S0–S5
1. **S0 基线/设计/治理契约（先做）**
   - 实测 HEAD `a52c8e3`（任务书审查基线一致）、工作区初始仅 V4.1 原始任务书未跟踪；记录构建/锁/迁移版本与依赖锁哈希。
   - 跑通基线：ruff、pytest（独立一次性 PG 库）、Go collector/host-agent vet+test（Docker golang:1.24 镜像）、前端 typecheck 与隔离目录 build（绝不覆盖 `vvpv3` 正在使用的 `frontend/dist`）、V3 acceptance_index（如实 exit 2）。
   - 写 `AGENTS.md`、`specs/` 契约与 ADR-0001..0005、共享 JSON Schema、`code-inventory.csv` 与治理扫描工具；冻结状态/事件/权限/脱敏契约。
2. **S1 核心可靠性与审计基础（并行纵切片）**
   - 主线基础（本代理统一落库）：`config.py`、`models.py` 与单一 Alembic revision、`redaction.py`、`observability.py`、`audit.py`、`deps.py`、`diagnostics/emit.py`、`main.py` 中间件/版本/路由、`jobs/queue.py`、`worker.py`、`jobs/handlers.py`。
   - 切片 P0-1：编排/状态机/幂等锁/Worker 恢复协调/沙箱生命周期与终端自然结束审计/规则来源与入口策略联调。
   - 切片 P0-2：入口分层健康/HTTPS（证书验证）/稳定 origin + HttpOnly 会话 + 显式分享 + `app_proxy` 实时撤销断流/网关配置。
   - 切片 P0-3：异步上传 finalize/归档安全边界/容量上下界与实时水位/签验代次与复检 StageOperation 同步/报告代次一致。
   - 切片 Audit-Diag：诊断查询/游标/聚合/SSE、日志受控分段读取、异步导出 ZIP/CSV/JSONL/Markdown/manifest、保留与 GC/spool 重放/自诊断 API、登录失败等安全审计补齐、Host Agent 受限日志摘要通道。
3. **S2/S3 体验重构、代码收敛、工程化与诊断 UI（接口契约冻结后并行）**
   - 前端骨架与诊断中心：设计 tokens/基础组件、导航 IA 与旧链接重定向、typed client/请求层增强、日志与诊断中心、系统自诊断、Admin 审计迁移。
   - 新建流程三步化：批量目录/归档识别与角色分组、建议产品版本去重、有限并行上传与暂停/续传、安装方式统一、自动预检与右侧摘要、草稿 revision 冲突处理。
   - 任务工作区与收敛：`state` 权威渲染、断网过期/重连/响应防乱序、诊断标签与失败 CTA、导出 UI、终端/文件/应用入口/手工/签验完整集成，复用共享组件；旧 Wizard 重定向与深链验证。
   - 治理与 CI：Vulture/Knip/引用/重复/复杂度/导入环/文档死链/依赖交叉检查门禁与到期例外、重复文档与 scripts 分类归档（保留 p8 离线入口与 V3 index）、OpenAPI TS 生成、Vitest/ESLint/覆盖率基线、多层 CI workflow、SBOM/SHA256/provenance、动态验收 manifest 工具、发布备份/迁移回滚演练脚本。
4. **S4 真实与浏览器验收**
   - L0：ruff、pytest 全量、覆盖率基线、Go vet/test、eslint、vitest、typecheck、生产 build、governance gate。
   - L1：真实 PostgreSQL 迁移升降级（含从 V3 库副本升级与备份恢复）、并发幂等、权限矩阵、回滚审计、100k/1m 事件基准与 EXPLAIN/游标正确性。
   - L2：独立 V4 compose 栈（独立项目名/卷/子网/端口，连接独立 `vvp-lab-v4` 真 KVM 节点）+ Playwright Chromium 真页面流程与 ≥12 组多尺寸/125% 截图、前端静态指纹与 `/version` 核验。
   - L3：在 `vvp-lab-v4` 真 KVM 上跑 Docker Compose（真实多镜像层与业务登录/CRUD/刷新/注销，视本机资源覆盖大包或明确标注规模）、原生脚本、手工→配方→干净重放、故障注入/停止恢复/签验代次与全链路 `task/attempt/job/run/endpoint` 诊断证据与导出包离线核验。
   - L4/真人/企业项：明确标 `BLOCKED`（3 位非研发真人、公司授权包、客户画像、国产 OS/物理 ARM 等未提供项），列补测计划，绝不伪造 PASS。
   - 交付汇总：由真实证据生成 `specs/features/V4/acceptance.json`、`docs/v4/FINAL_DELIVERY.md`（含实际 commit、PASS/FAIL/BLOCKED/STALE、R1/R2/R3 判定与边界），执行 self-check 并清理全部自建沙箱/测试栈使自建域=0、active_sandboxes/preview/jobs=0。

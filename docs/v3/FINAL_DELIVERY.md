# V3 最终交付报告

## 1. 本轮结论
- **G1（工程链路可用）**：**IN_PROGRESS**。工作台、单页新建流程、服务端草稿、就绪检查/候选规则与清单、一次确认后台编排、交付集合多文件与 manifest、Docker Compose / 脚本 / 手动三种安装方式、独立站点域应用访问、验收签验与报告，均在真实 KVM 隔离栈上跑通并有浏览器证据。
- **G2（规模/故障/体验完全闭环）**：**IN_PROGRESS**。1 GiB/5 GiB 有效大包、故障注入、Worker/节点恢复演练、WS/SSE/大上传、多尺寸与真人试用未完成；逐项见 `ACCEPTANCE.json`（PASS 4 / IN_PROGRESS 22 / BLOCKED 4）。
- **G3（公司正式验收）**：**BLOCKED**。未提供公司真实交付包、真实客户授权画像、国产化 OS/物理 ARM 节点；未用替代样例冒充正式结论。

## 2. 真实运行结果摘要（2026-12-23）
| 切片 | 结果 | 关键数据 |
|---|---|---|
| Docker 多服务（web+api+db，真实 PostgreSQL） | 全链路通过 | 11 文件 / 610,533,060 字节；7 阶段 SUCCEEDED；确认后 85.0 s；3/3 检查 PASS；独立源 Cookie 登录、记录写入、刷新读回、注销 401；签验后报告 `CONDITIONAL`、SHA-256 与归档一致 |
| 原生脚本 + systemd | 全链路通过 | 5 文件 / 14,026 字节；确认后 55.4 s；install.sh(root) 成功、服务 active、HTTP 200、端到端登录/注销通过 |
| 手动安装/探索 | 通过 | 交付文件预传输并 SHA 校验；真实 PTY 执行 install.sh；复检 `VERIFIED`、端点 `REACHABLE`；转 draft 配方 #4；明确不直接签正式 |
| 复现门禁负向 | 通过（阻断） | 尝试 #1 因客户画像与 Guest 差异证据不足 `UNVERIFIED` 被阻断并保留现场，作为门禁证据 |
| 容量门禁负向 | 通过（拒绝） | 节点 8 GiB 上限下第 3 台 4 GiB Guest 被拒绝；清理后成功 |
| 迁移 | 通过 | 历史库副本升级/降级/再升级；旧 23 报告 & 92 任务保留 |

证据与复现命令见 `TEST_EVIDENCE.md` 与 `artifacts/v3/evidence/`（本地忽略目录）。

## 3. 关键交付物
- 后端：`app/workbench/*`（bundles/planning/endpoints/manual/orchestrator/drafts）、`api/workbench.py`、`api/validation.py` 扩展、`execution/adapters.py`+`runner.py` 升级、`product/analysis.py` 归档安全、`reports/render.py` 布包/端点/访问范围、`infra/nginx/workbench.conf` 8090 独立源网关、迁移 `c3d4e5f6a7b8`。
- 前端：`Workbench.vue`、`NewValidation.vue`、`TaskWorkspace.vue`、导航/路由分组、`api.js` 扩展；删除旧 `Dashboard.vue`（旧 `/wizard` 等页面保留）。
- 测试：`backend/tests/test_workbench_v3.py`（10 项）；全量 114 passed；ruff 通过；前端 typecheck/build 通过。
- 样例与脚本：`fixtures/v3/docker|native|environment`、`scripts/v3/build_fixtures.py`、`scripts/v3/browser_*.py`、`scripts/v3/acceptance_index.py`。
- 文档：`docs/v3/`（BASELINE、PRODUCT_FLOW、ARCHITECTURE、ADR、USER_GUIDE、DEPLOY、TEST_EVIDENCE、SUPPORT_MATRIX、PROGRESS、ACCEPTANCE.json、本文件）；README 链接已修复。

## 4. 如何自查
1. 本地隔离栈保留在 `http://127.0.0.1:18288/`（管理员凭据在本地忽略文件 `artifacts/v3/stack.env`/启动脚本使用，不入库），项目「V3交付验证」含历史任务：任务 #4 Docker 全链路（已签验、报告 v1）、任务 #7 原生、任务 #12 手动探索（配方 #4）、任务 #1 门禁阻断样本。
2. 其他环境按 `DEPLOY.md` 配置、`USER_GUIDE.md` 操作。
3. 运行 `python scripts/v3/acceptance_index.py` 查看逐项状态与退出码（当前应为 2，因为存在 IN_PROGRESS/BLOCKED，不隐藏未完成项）。

## 5. 遗留与建议
- 规模与故障：补充 1 GiB/5 GiB 有效交付集合（真实镜像层/应用读取数据）、ENOSPC/传输中断/Worker 强杀/节点离线恢复演练，并归档证据。
- 体验：验证目录选择相对路径路径、历史复验按钮、三尺寸布局与 3 位非研发用户试用，记录动作数与完成率。
- 边界与安全：多端口 CORS/WebSocket/SSE/100 MiB 上传的真实独立源实测；跨项目与端点枚举对抗演练；完整安全审计。
- 兼容性矩阵升级到交付集合维度；失败/未完成报告的独立样例；Worker 离线部署从零演练。
- 正式验收前必须提供公司真实包、授权客户画像与国产化/ARM 环境；当前 E27–E29 保持 BLOCKED，未声称正式业务通过。

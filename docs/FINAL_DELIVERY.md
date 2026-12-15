# 最终交付说明（v1.0）

> 发布状态：**工程闭环已验证（样例），真实业务验收待完成**。
> 依据：`docs/PROGRESS.md` 逐项状态 + `artifacts/test-evidence/p8-acceptance/acceptance-index.json`
> （AT-01~AT-14 PASS；AT-10 人工验收待业务方，报告 verdict 固定 `INCOMPLETE`）。

## 1. 交付物

| 类别 | 内容 | 位置 |
|---|---|---|
| 后端 | FastAPI 应用、Alembic 迁移（head `d4e6f8a1b2c3`）、Job Worker | `backend/` |
| 前端 | Vue 3 + Vite 工作台（10 页签）与构建产物 | `frontend/`、`frontend/dist` |
| 采集器 | Go 单文件静态二进制（linux/amd64、linux/arm64） | `collector/`、`artifacts/bin/` |
| Host Agent | Go 静态二进制 + systemd 单元 + TCP/Unix 双通道 | `host-agent/`、`infra/host-agent/` |
| 执行节点 | `vvp/lab-node:1.0` 镜像定义（Ubuntu 22.04 + libvirt/QEMU + systemd） | `infra/lab-node/` |
| 编排与网关 | `docker-compose.yml`（postgres/migrate/backend/worker/gateway）、Nginx 配置 | 仓库根、`infra/nginx/` |
| 部署脚本 | preflight、Agent 安装、备份、恢复、离线一键部署 | `infra/host/` |
| 离线交付资产 | 平台镜像 tar（backend/postgres/nginx，564.2MB）与离线 bundle（119.9MB） | `artifacts/offline/` |
| 配置模板 | 全部 `VVP_` 变量、密钥留空 | `backend/.env.example` |
| 数据契约 | 环境报告 Schema、字段字典、部署契约 Schema、复现计划 Schema、CPU 能力字典、版本化兼容性规则 | `schemas/` |
| 依赖清单 | `requirements.txt`（18 项精确固定）、`requirements-dev.txt` | `backend/` |
| 测试 | pytest 60 项；P0–P8 真实证据脚本；CI（ruff + pytest + go vet/build + 前端构建） | `backend/tests/`、`scripts/`、`.github/workflows/ci.yml` |
| 证据 | 按 run-id 的真实 JSON/日志/截图 | `artifacts/test-evidence/` |
| 文档 | README、PROGRESS、ADR、POC、DEPLOY、SUPPORT_MATRIX、TEST_EVIDENCE、USER_GUIDE | 仓库根、`docs/` |

## 2. 架构与链路

```
浏览器 → Nginx 网关(8088) ─┬─ /            → 工作台静态资源
                           ├─ /api, /ws    → backend(8000) → PostgreSQL(55432)
                           └─ /p/<token>/  → auth_request → relay → Guest 服务
backend → Job 队列(SKIP LOCKED/租约/fencing) → worker → Host Agent(22200)
Host Agent → libvirt/QEMU：KVM Guest（x86_64）或 TCG Guest（aarch64）
           → 每沙箱独立 libvirt 网络 10.200.N.0/24 + iptables 链 + relay 端口池
```

关键机制：长任务 `202 + job_id`、SSE 事件流、租约过期由对端回收、fencing_token 防旧 Worker 写入、
Agent 以 `virsh` 为事实源对账、每任务隔离网络、CapabilityBoundingSet 最小权限；
Worker 周期回收（`VVP_REAP_INTERVAL_SECONDS` + PostgreSQL advisory lock）自动清理失败/到期沙箱并释放预留。

## 3. 验收映射（AT-01~AT-14）

| AT | 结论 | 证据入口 |
|---|---|---|
| AT-01 采集/导入/差异 | PASS | `p0-collector/`、`p8-acceptance/diff.json` |
| AT-02 制品识别/契约/预检 | PASS | `p8-acceptance/{artifacts,compatibility}.json` |
| AT-03 架构冲突/关键事实缺失 | PASS | `p8-acceptance/{compatibility,missing-fact}.json` |
| AT-04 x86 CPU 基线差异 | PASS | `p0-02-kvm-v3/`、`p0-03-kvm-v2/` |
| AT-05 ARM64 TCG Guest | PASS | `p0-04-arm64-tcg/`、`p4-tcg-arm64/`（平台级 19/19：TCG 域、隔离与资源）、`p4-tcg-lifecycle/`（生命周期 7/7） |
| AT-06 环境复核与差异阻断 | PASS | `p4-07-gate/result.json` |
| AT-07 Docker Compose 部署 | PASS | `p5-deployment/docker-ok-run.json` |
| AT-08 原生部署（干净 Guest） | PASS | `p8-at08-fresh-guest/result.json` |
| AT-09 失败路径 | PASS | `p5-deployment/native-exit-run.json` 等 |
| AT-10 文件/终端/预览/人工验收门禁 | PASS（人工验收待业务方） | `p4-e2e/`、`p4-09-terminal-ws/`、`p6-workbench-gateway/` |
| AT-11 报告/模板/重复验证 | PASS | `p8-acceptance/{report-download,template-rebuild,repeat-validation}.json` |
| AT-12 故障恢复/取消/磁盘/清理 | PASS | `p7-03-reliability/result.json` |
| AT-13 隔离/越权/SSRF/注入 | PASS | `p7-01-security/result.json`、`p0-06-isolation/` |
| AT-14 干净 Linux Host 部署 | PASS（限制：虚拟化 Guest） | `at14-clean-guest/`（Ubuntu 22.04.5，25/25）、`at14-ubuntu2404/`（Ubuntu 24.04.5，25/25） |

## 4. BLOCKED 与待办

1. **AT-14 的边界**：已在新建干净 KVM Guest 上按 README 完成离线部署，并在**两个宿主发行版**上各通过
   25/25 检查（Ubuntu 22.04.5：`at14-clean-guest/`，sandbox 117；Ubuntu 24.04.5：`at14-ubuntu2404/`，sandbox 116）：
   Docker 27.5.1 + compose 2.32.4、离线镜像导入、
   5 个服务 running 且重启 0 次、healthz/readyz/OpenAPI/直连登录/**网关 `/api/` 转发**/网关页面/metrics 正常、
   迁移 head `d4e6f8a1b2c3`、镜像内运行时依赖可导入；**真实 `backup.sh`+`restore.sh`**（恢复后仅保留备份前项目）；
   **非默认端口部署**（`VVP_API_PORT=18000 / VVP_GATEWAY_PORT=9088 / VVP_PG_PORT=55433` 下健康、就绪、
   网关页面与网关 `/api/` 登录全通，PostgreSQL 端口正确，再还原默认端口）；**容器日志轮转**
   （4 个常驻容器 `LogConfig` 实测 `max-size:50m / max-file:5`）；
   **宿主重启恢复**（`systemctl reboot` 后 docker.service enabled/active、4 个容器按 restart 策略自动拉起、
   数据卷内项目与迁移版本不变、healthz 与网关 200）；**真实 Chromium 经隧道登录工作台**
   （侧边栏 10 项菜单、总览统计卡片，无控制台错误）。
   同一 Guest 上另用 `infra/host/offline-deploy.sh`（交付给运维的一键脚本）幂等重跑，输出“部署完成”且健康检查通过。
   该轮同时修复了**服务器重启后平台不自启**的真实缺陷：一键脚本原先用 `nohup dockerd` 且未 `enable`，
   现改为注册并启用 `docker.service`、sysctl 落盘；`backend/tests/test_gateway_config.py` 已锁定该不变量。
   另修复**Host Agent 安装脚本在真实主机必失败**的缺陷（原用 `--help` 输出里的 `VVP_AGENT_SOCKET` 作判据，
   而 Go flag 不打印环境变量名），现改用 `-token-file`/`-socket` 校验，并在无 `/dev/kvm` 时明确报出原因；
   干净 Guest 实测安装落地（`at14-agent-install/`），运行态由 `p7-02-isolation/`（49/49，真实 KVM）覆盖。
   平台级 ARM64 TCG 链路另修复 5 个缺陷（arch 归一化、`cpu.mode=model`、建域超时/幂等接管、失败预留回收、
   start/reset 长操作超时），见第 5 节“平台级 ARM64 TCG 补充”。
   24.04 镜像按 P4-03 流程先实机启动/SSH/采集（98 facts，`at14-ubuntu2404/image-verify/`）再标记验证。
   但该 Guest 仍是虚拟化实例（宿主为 WSL2 嵌套虚拟化的 lab-node 容器），**未验证物理 Linux 服务器、客户硬件、
   在线拉取镜像与长时间运行稳定性（仅验证一次重启恢复）**；这些需在目标环境复核，不作为已确认结论。
   **解除条件**：在目标物理 Linux 服务器上执行 `infra/host/offline-deploy.sh` 并用同一 25 项检查清单取证，
   另附 ≥24h 运行观测（容器无重启、磁盘水位、日志轮转）与一次升级/回滚演练记录（用真实新版本镜像）；
   本机已在独立 Compose 栈完成一次镜像 tag 切换演练（`p7-07-upgrade-rollback/` 14/14），
   但同镜像内容、head 不变，不能替代目标环境的新版本演练。稳定性观测脚本已就绪并在本机跑通
   9.5 分钟基线（`p7-soak/` 8/8），目标服务器用 `VVP_SOAK_SECONDS=86400` 跑满 24h 后关闭本项。
2. **真实业务验收**：AT-10 的人工验收必须由真实业务方提交；当前报告固定 `INCOMPLETE`。
   **解除条件**：业务方在报告验收表单提交检查项/结论/验收人/时间，`verdict` 由 `INCOMPLETE` 转为最终结论。
3. **真实交付包**：AT-07/AT-08 使用样例制品（nginx 镜像、演示脚本）；正式验收需公司真实 Docker 与原生交付包。
   **解除条件**：提供真实交付包（含 SHA-256）与对应部署契约/Recipe，按现有流程重跑 AT-07/AT-08 并留存证据。
4. **支持矩阵扩展**：麒麟、统信、openEuler、aarch64 KVM、x86-64-v4、GPU/NPU 均未实测，见 `SUPPORT_MATRIX.md`。
   **解除条件**：取得授权镜像与对应硬件后按 P0-08/AT-14 流程实测，再把结果写入支持矩阵；未实测不得写入支持行。
5. **观测规模**：`/metrics` 每次抓取遍历存储目录统计对象大小；大规模制品场景需改为增量统计。
   **解除条件**（非阻塞优化）：改为增量/缓存统计并附压测数据后再关闭本项。

## 5. 运行与验证

- 部署：`README.md` 第 3 节（Linux）或第 4 节（本机开发）。
- 运维（升级/备份/恢复/回滚/排障）：`docs/DEPLOY.md`。
- 使用：`docs/USER_GUIDE.md`。
- 证据复跑：`docs/TEST_EVIDENCE.md` 第 4 节；验收索引：`python scripts/p8/acceptance_index.py`。
- Linux 侧一致性：`python scripts/ci/linux_check.py`（交付镜像内 pytest **60 passed** + ruff 通过，
  `linux-ci-parity/`；Go 由 CI `GOOS=linux` 交叉编译，前端构建平台无关）。
- 周期回收：`python scripts/p4/reaper_auto_evidence.py`（失败沙箱 6/6 自动回收，`p4-reaper-auto/`）。
- TCG 生命周期：`python scripts/p4/arm64_tcg_lifecycle_evidence.py`（创建→stop→start→reset→delete 7/7，`p4-tcg-lifecycle/`）。
- 升级/回滚：`python scripts/p7/upgrade_rollback_evidence.py`（独立 Compose 栈，暂停 Worker→备份→tag 切换→
  迁移/替换→回滚恢复，14/14，`p7-07-upgrade-rollback/`；脚本可在目标 Linux 主机直接复用）。
- 稳定性观测：`python scripts/p7/soak_evidence.py`（默认 10 分钟；本机 37 样本 8/8，`p7-soak/`；
  目标服务器用 `VVP_SOAK_SECONDS=86400` 执行 ≥24h 观测）。

### 需求→证据审计（2026-12-15）

- 任务书 68 个任务项（P0-01…P7-08）在 `PROGRESS.md` 中均有对应 PASS 行，无遗漏。
- 4 份文档（PROGRESS/TEST_EVIDENCE/FINAL_DELIVERY/SUPPORT_MATRIX）中 269 处证据路径引用全部存在。
- `acceptance_index.py` 现校验每条 AT 证据清单（90 个文件）是否存在，输出 `evidence_integrity`：14/14 PASS、`missing=[]`。
- 审计修正：TEST_EVIDENCE 曾把修复前失败留存 `p5-deployment-2/` 与通过证据并列（已标注为失败留存并说明 5 项修复）；
  `p7-02-isolation` 项数在 3 处误写 94（实为 49/49）；SUPPORT_MATRIX #8 项数与沙箱 id 过期（21→25、112/110→116/117）。

### 平台级 ARM64 TCG 补充（2026-12-15）

审计发现 AT-05 此前只有 P0 阶段手工 virsh 证据，平台 API→Job→Agent 的 TCG 链路未真实跑通。本轮补齐并修复 5 个平台缺陷
（详见 `PROGRESS.md` 对应小节）：ARM64 准入 arch 归一化、`cpu.mode=model` 生成、Agent 建域超时（30s→1800s）
与 `DOMAIN_EXISTS` 幂等接管、创建失败预留泄漏（`PENDING` + Reaper 回收）、start/reset 长操作仍用 30s 默认超时
（已改为同一长超时并经实机 185s/128.8s 验证）。
证据 `p4-tcg-arm64/result.json` **19/19 PASS**：平台创建 `virt-6.2`/`qemu-system-aarch64` 沙箱，
Guest `aarch64`、无 `/dev/kvm`、无宿主挂载、2vCPU/2097152KiB，出站/宿主管理端口/跨 KVM Guest 全阻断，
删除后域与网络释放；单测 6 项锁定上述行为。

生命周期由 `p4-tcg-lifecycle/result.json` **7/7 PASS** 覆盖（sandbox 142）：`stop` 64.4s、`start`
**185.0s**、`reset` **128.8s**、删除 1.6s，其中 start/reset 均超过旧的 30s 客户端上限，证明
`agent_create_timeout_seconds`（默认 1800s）已贯穿 create/start/reset；原始时间线与逐阶段接口响应
见 `timeline.log`、`create/stop/start/reset/delete.json`。

### 升级/回滚演练（2026-12-15）

`scripts/p7/upgrade_rollback_evidence.py` 在独立 Compose 栈（`vvpup`，18000/18088/55434）完成
**14/14 PASS**：暂停 Worker（RUNNING/CLAIMED=0）→ 备份（136787B/360 项）→ tag 1.0.1 → migrate+替换
（21.0s，数据与 head 保持、可写入、Worker 恢复）→ 恢复备份并回退 1.0.0（36.9s，升级后数据消失、
升级前数据保留、alembic 一致）→ `down -v` 清理。证据 `p7-07-upgrade-rollback/`。
**边界**：同镜像内容 tag 切换、head 不变，验证升级编排/回滚机制，不代表新版本业务兼容性；
目标 Linux 服务器须用真实新版本镜像重跑。

## 6. 安全与合规要点

- 无默认弱密码：`VVP_JWT_SECRET`、`POSTGRES_PASSWORD` 缺失时 compose 直接失败。
- Agent：Bearer token（0600 文件）+ `X-VVP-Caller` 白名单；`CapabilityBoundingSet=CAP_NET_ADMIN`、
  `NoNewPrivileges`、`ProtectSystem=full`、无任意宿主 Shell 端点。
- Guest：无宿主挂载、无 `/dev/kvm`、无 docker.sock；独立网络与 iptables 链。
- 许可证：Python 55 依赖 0 强 copyleft；4 个弱 copyleft（certifi/paramiko/psycopg/psycopg-binary）保留
  LGPL 说明；前端依赖均为宽松许可（证据 `p7-08-supply-chain/`）。

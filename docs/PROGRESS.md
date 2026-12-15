# 研发进度（按任务书 P0–P8）

> 状态仅可为 `TODO / IN_PROGRESS / PASS / FAIL / BLOCKED`。未运行的测试不得标 PASS。
> 最近更新：2026-12-15（Asia/Shanghai）。证据目录：`artifacts/test-evidence/`。

## 环境基线（实测）

| 项 | 值 | 状态 |
|---|---|---|
| 开发机 OS | Windows 11 26100（i9-12900H，20 逻辑核，31.7GiB） | PASS |
| 容器运行时 | Docker Desktop 27.5.1，Linux 内核 6.6.87.2-microsoft-standard-WSL2（x86_64） | PASS |
| KVM | 容器内 `/dev/kvm` 存在，`ioctl KVM_GET_API_VERSION = 12` | PASS |
| 采集器工具链 | Go 1.25.4，`CGO_ENABLED=0` 交叉编译 linux/amd64、linux/arm64 | PASS |
| 后端运行时 | Python 3.11.7（开发）/ 3.12（容器目标），PostgreSQL 16-alpine（容器，127.0.0.1:55432） | PASS |
| 前端工具链 | Node 22.20.0 / npm 10.9.3 | PASS |
| 实验执行节点 | `vvp/lab-node:1.0`（Ubuntu 22.04 + libvirt + QEMU 6.2 + systemd，需 `--privileged --device /dev/kvm`） | PASS |
| 目标镜像 | Ubuntu 22.04 cloudimg amd64 704,048,128B / arm64 676,557,312B（`artifacts/images/`） | PASS（下载完成，待启动实测） |
| 独立 Linux 服务器 | 未提供 | BLOCKED（以容器内真实内核 + KVM 替代，证据标注为 WSL2 嵌套虚拟化） |
| 客户真实交付包 / 客户环境报告 | 未提供 | BLOCKED（样例制品与脱敏 fixture 仅验证工程链路） |

## P0 可行性预研

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P0-01 仓库与环境预检 | PASS | `scripts/p0/preflight_linux.sh`、`node_probe.sh`；节点能力由 Agent `/v1/node` 实测（libvirt 8.0.0 / QEMU 6.2.0 / KVM 可用 / v2、v3 基线可配置，v4 不可用） |
| P0-02 KVM Guest 创建/启动/SSH/关机/删除 | PASS | `scripts/p0/guest_lifecycle.sh`；`artifacts/test-evidence/p0-02-kvm-v3`（16s 拿到 IP、32s SSH 可用、优雅关机、重启、删除含 overlay/网络清理） |
| P0-03 两种 CPU 能力配置 + 指令探针 | PASS | `p0-02-kvm-v3`（v3 基线）与 `p0-03-kvm-v2`（v2 基线）对比：v2 下 avx2/fma `SIGILL`，bmi2/aes 未声明仍可执行，avx512f 硬件缺失 |
| P0-04 ARM64 TCG 系统启动 | PASS | `artifacts/test-evidence/p0-04-arm64-tcg`（90s 拿到 IP、154s SSH、探针 asimd/aes 可执行、`go tool objdump` 核对指令编码） |
| P0-05 KVM Guest 内 Docker/原生部署 | PASS | `artifacts/test-evidence/p0-05-deploy`：nginx 原生部署 200；Docker 27.5.1 静态安装 + 离线 `docker load` + nginx 容器 200（apt 路径因镜像站不可达失败，已记录） |
| P0-06 Guest 网络隔离与预览 | PASS | `artifacts/test-evidence/p0-06-isolation`：出站/宿主管理端口/跨 Guest 全部阻断；relay 经节点 eth0 返回 Guest 页面（loopback 限制已记录）。**TCG 外层隔离与资源限制单独证明**：`p4-tcg-arm64/`（平台创建 arm64 TCG 沙箱，19/19：出站/宿主管理端口/跨 Guest 阻断、无宿主挂载、2vCPU/2GiB 与 XML 一致、删除后域释放） |
| P0-07 troubleshoot 复用评估 | PASS | `docs/POC.md` 第 7 节 + ADR-004（Apache-2.0，不引入为运行时依赖） |
| P0-08 两种发行版初始化差异 | PASS | `p0-08-ubuntu2204` / `p0-08-ubuntu2404`；仅这两个组合标记已实测 |
| P0-09 容量实测 | PASS | `artifacts/test-evidence/p0-09-capacity`：3 并发各 21/22/22 s，内存 +1485 MiB；第 4 个被 `CAPACITY_EXCEEDED(max_domains=6)` 拒绝 |

## P1 项目底座

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P1-01 工程初始化/迁移/健康检查 | PASS | FastAPI 应用可导入；`alembic upgrade head`（当前 head `d4e6f8a1b2c3`）在 PostgreSQL 16 建表；`/healthz`、`/readyz`、`/metrics`；CI/lint：`backend/pyproject.toml`（ruff E/F/W，忽略 E501）、`scripts/ci/check.ps1|check.sh`、`.github/workflows/ci.yml`；本机完整复跑 `scripts/ci/check.ps1`：ruff 0 问题、pytest 60 passed、collector/host-agent `go vet`+`go build`、前端 `vite build`，最后输出 `ALL CHECKS PASSED`（证据 `p1-01-ci/`） |
| P1-02 登录 / 项目 / RBAC / 审计 | PASS | `backend/tests/test_auth_projects.py`：401/403/404 跨项目隔离、viewer 只读 |
| P1-03 数据模型 | PASS | `backend/app/models.py`，覆盖任务书要求的实体；快照/契约/报告版本化 |
| P1-04 制品存储（分片+哈希） | PASS | `backend/tests/test_artifacts_compatibility.py::test_chunk_upload_checksum_and_download`；SHA 不匹配拒绝 |
| P1-05 Job 队列（SKIP LOCKED/租约/fencing） | PASS | `backend/tests/test_jobs.py`：幂等、独占领取、租约过期回收、取消 |
| P1-06 资源预留 | PASS | 预留表 + 准入校验（节点行 `FOR UPDATE` 串行化）；实机 2 Worker 并发 4 个创建请求，2 成功 / 2 `CAPACITY_EXCEEDED`，合计预留 4vCPU/6000MiB ≤ 限额 8/8192；证据 `p1-06-reserve-sse/result.json` |
| P1-07 SSE/事件/日志索引 | PASS | 实机消费 `GET /jobs/{id}/stream`（text/event-stream）：seq 单调、收到 `end` 终态、错误令牌 401；证据 `p1-06-reserve-sse/sse-stream.json`（前端联调见 P6） |

## P2 采集器与画像

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P2-01 Schema / 字典 / 敏感策略 | PASS | `schemas/environment-report.schema.json`、`schemas/fact-dictionary.json` |
| P2-02 Go 采集器 | PASS | 单文件静态二进制（linux/amd64、linux/arm64）；无常驻服务、不自动提权；`--offline`、`--targets` 授权探测、`--mode deep`、单项超时与错误隔离；`--preview` 脱敏预览只输出事实键/状态/类型与 `sensitive_markers=0`，不输出值、不落盘。实机 6/6：预览 exit=0、内核值未泄露、无敏感标记、无文件写入、deep 预览正常、普通采集仍产出 100 facts。证据 `p2-02-preview/` |
| P2-03 九域采集 | PASS | 真实容器采集 97 条事实/86 COLLECTED，九域均有数据（`report-amd64.json`） |
| P2-04 敏感内容拦截 | PASS | 导入时命中私钥/密码模式 → 422 `SENSITIVE_CONTENT`（用例已覆盖） |
| P2-05 导入/标准化/幂等 | PASS | 重复导入返回既有快照；未知键警告；缺失状态保留 |
| P2-06 快照差异 | PASS | `environment-diffs`：changed/unknown 分离，NO_PERMISSION 不得视为相同 |
| P2-07 多 fixture 与真实架构验证 | PASS | x86_64 实测 97 条事实；ARM64 TCG Guest 内运行 arm64 采集器实测 91 条事实/85 COLLECTED，`cpu.arch=aarch64`、`cpu.hwcap` 含 fp/asimd/aes；证据 `p0-04-arm64-tcg/guest-environment-report.json`、`guest-collect.log` |

## P3 制品 / 契约 / 兼容性

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P3-01 产品版本制品管理 | PASS | 产品/版本/制品/部署方式 API |
| P3-02 制品静态分析 | PASS | docker-archive/OCI/compose/ELF/RPM/DEB/tar 解析（不执行制品）；单测覆盖镜像分析 |
| P3-03 契约 Schema 与发布冻结 | PASS | 草稿/发布/发布后不可改；`test_contract_requires_published_version`。契约 JSON Schema 落盘 `schemas/deployment-contract.schema.json`，创建/更新契约时用 `jsonschema` 校验（违反返回 422），契约的真实发布记录通过 schema 校验（`tests/test_contract_plan_schema.py`） |
| P3-04 比较器 | PASS | deb/rpm/semver/kernel + 集合/数值/正则；无法解析 → UNVERIFIED |
| P3-05 CPU 能力字典与配置生成 | PASS | `schemas/cpu-capabilities.json`、`app/compatibility/cpu.py`；节点 `/v1/capabilities` 真实允许基线（v2/v3）与型号清单已入库并在创建沙箱前校验（`CPU_BASELINE_UNAVAILABLE` / `CPU_MODEL_UNAVAILABLE`）；证据 `artifacts/test-evidence/p3-05-plan/` |
| P3-06 判定结果与结论 | PASS | BLOCKER 失败优先；`test_compatibility_pass_and_arm64_block`（AMD64 制品 vs ARM64 目标 → BLOCKED） |
| P3-07 L1–L4 路由与复现计划 | PASS | 计划改用节点真实 `allowed_cpu_baselines`/`allowed_images`/`max_domains`：v3 目标 L2 精确；构造 v4 目标被降级并阻断精确结论；证据 `p3-05-plan/plan-v3.json`、`plan-v4.json`、`result.json`（Guest 门禁见 P4-07）。计划 JSON Schema：`schemas/reproduction-plan.schema.json`，真实 `plan-v4.json` 通过 schema 校验（`tests/test_contract_plan_schema.py`） |
| P3-08 组合规则 | PASS | 版本化知识库 `schemas/compatibility-rules.json`（schema 1.0 / kb 1.0）+ 加载器 `app/compatibility/knowledge.py`：Docker/内核下限（blocker）、cgroup 模式、存储驱动、overlay2 后端文件系统、SELinux 可见性、DNS 解析器、外部依赖 API 可达性；规则按制品类型生效，缺失/未采集按 `missing_policy`（UNVERIFIED / NOT_APPLICABLE）处理并记录 kb_version。单测 5 项（`tests/test_compatibility_knowledge.py`）；实机证据 7/7：真实 nginx docker 制品下 7 条知识库规则全部求值，amd64 快照 PASS、arm64 快照 BLOCKED，外部依赖未声明为 NOT_APPLICABLE。证据 `p3-08-knowledge/` |

## P4 沙箱与执行代理

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P4-01 ExecutionBackend 接口 | PASS | `app/sandbox/backend.py`（kvm/tcg 两种加速；能力不足抛错）。TCG 真实链路：`p4-tcg-arm64/`（平台创建 `qemu-system-aarch64` 沙箱 19/19，含隔离/资源/清理）；长操作超时与 `DOMAIN_EXISTS` 幂等接管有单测锁定（`tests/test_sandbox_backend.py`） |
| P4-02 Host Agent | PASS | `host-agent/` Go 静态二进制，实机运行于 `vvp-lab-node`；Unix Socket + TCP(Bearer) 双通道，operation_id 幂等 |
| P4-03 镜像库 | PASS | 登记/未验证拒绝创建（API 层 409 `IMAGE_NOT_VERIFIED`）/实测后标记 verified；导入阶段路径校验（仅允许镜像目录文件名，拒绝绝对路径/`..`/URL）；Host Agent 用 `qemu-img info` 拒绝外部 backing chain 与符号链接镜像。实机 7/7：非法路径 400、外部 backing 与 symlink 创建任务均 FAILED、升级后 Agent 正常创建/删除 Guest。证据 `p4-03-image/`、`p4-e2e/negative-image-unverified.json` |
| P4-04 overlay / 快照 / 清理 | PASS | 实机：overlay 创建、快照 200、删除后 `state=DELETED cleanup=DONE`（`p4-e2e/sandbox-after-delete.json`） |
| P4-05 按计划配置 CPU/内存/磁盘/网络 | PASS | Agent 依据类型化参数生成 XML；实机 v3 基线 + 2vCPU/2GiB/20GiB + 独立网络；**TCG 生命周期** start/stop/reset 实机 7/7（`p4-tcg-lifecycle/`，start 185s / reset 128.8s，证明长超时修复生效） |
| P4-06 Guest Connector | PASS | 实机 SSH/SFTP/命令执行（relay 22000 → Guest 22）；`p4-e2e/file-roundtrip.json` |
| P4-07 Guest 采集与复现门禁 | PASS | 带 `plan_id` 创建沙箱 → Guest 实测采集 → 门禁判定实机跑通：DEGRADED（真实客户快照，内核/docker 差异）、BLOCKED（CentOS 目标 os.id 差异）、VERIFIED（P0-08 同镜像参考环境）、ARCH_MISMATCH 409；证据 `p4-07-gate/result.json` |
| P4-08 每任务隔离网络 | PASS | Agent 每沙箱独立 libvirt 网络 10.200.N.0/24 + 独立 iptables 链；`p0-06-isolation` 实测阻断 |
| P4-09 文件/终端 | PASS | 文件：`/home/vvp` 200、写读 200、`/etc/shadow` 403；终端 WebSocket 实机验证：Guest 内执行 `echo` 返回标记、`close=1000`、错误令牌握手被拒（HTTP 403）；证据 `p4-09-terminal-ws/` |
| P4-10 保留/清理/对账 | PASS | Reaper 实机：到期沙箱 → `/system/reap` → 域/overlay/relay 端口/预留全部释放；对账实机：外删域识别 `missing` 并置 ERROR、孤儿域识别、Agent 内部中继域不误报；**Worker 周期回收**：`VVP_REAP_INTERVAL_SECONDS`（默认 300s）+ PostgreSQL advisory lock 串行化，自动清理 `ERROR+PENDING` 失败沙箱并释放预留（`p4-reaper-auto/` 6/6）；证据 `p4-10-reaper/result.json` |

## P5 部署执行

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P5-01 Recipe | PASS | 版本化、模式分离、步骤/超时/检查清单校验 |
| P5-02 Executor 适配器 | PASS | Docker/Native 两个真实实现；固定制品哈希校验 |
| P5-03 Docker Adapter | PASS | 离线 docker 静态包 + compose 插件 + `docker load` + compose config/up/状态采集实机验证；nginx:1.27-alpine 起服务，8080/HTTP/容器/镜像四项检查全 PASS；证据 `p5-deployment/docker-ok-run.json` |
| P5-04 Native Adapter | PASS | 脚本落盘 + systemd 单元 + 启动实机验证；`/bin/true` 类服务退出被步骤级断言拦截（`failed_step=assert-running`） |
| P5-05 自动检查器 | PASS | 观察窗口后复查 systemd/端口/HTTP/文件/磁盘/日志实机执行：5 项全 PASS；错端口用例 `CHECKS_FAILED`（`http-wrong-port=FAIL`）；新增 `container` 检查（状态 running + 重启次数上限，容器名白名单防注入），单测 4 项，实机真实 Docker Compose 部署 4/4 PASS（`container-vvp-web` running/restarts=0 + 端口/HTTP/镜像）。证据 `p5-05-container/` |
| P5-06 部署后漂移复核 | PASS | 部署前后关键事实对比：native/docker 均 `STABLE`；docker 版本变化在 `expected_environment_changes` 声明后被识别为预期 |
| P5-07 日志/取消/失败诊断 | PASS | 每步日志落盘 + 索引；失败保留现场（`failed_step`）；`deployment.execute` 不自动重试；报告生成 201（无人工验收时 verdict=INCOMPLETE） |

## P6 Web 工作台

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P6-01 工作台首页 | PASS | 真实接口 KPI/节点/最近报告/失败原因/资源预留；浏览器实测 `p6-workbench-ui/result.json` + `01-overview.jpg` |
| P6-02 客户环境页 | PASS | 报告导入、九域画像、字段搜索、快照详情/原文、双快照差异与缺失/风险筛选；`02-customer-environment.jpg` |
| P6-03 产品与制品页 | PASS | 产品/版本、分片上传带进度与 SHA-256、制品分析、契约编辑/发布、Recipe 检查清单；`03-product-artifacts.jpg` |
| P6-04 验证向导 | PASS | 9 步真实链路（快照→产品/制品→预检→计划确认→沙箱门禁→部署→检查→验收→报告），刷新后按 id 恢复；`04-verification-wizard.jpg` |
| P6-05 沙箱详情 | PASS | 生命周期/复现差异/CPU 与资源/文件/终端/快照/预览/清理；`05-sandbox-terminal.jpg` |
| P6-06 系统管理 | PASS | 镜像（实测验证）、模板、执行节点能力/同步/对账、配额、审计、用户；`09-system-admin.jpg` |
| P6-07 UI 状态与可用性 | PASS | loading/empty/error/403/长任务/取消/重试齐备；9 页浏览器实测无白屏无未捕获异常 |
| P6-08 预览网关 | PASS | Nginx `auth_request` 授权后转发 relay；SPA/API/WS 经网关可用；`/p/<token>/` 200、错误令牌 403、撤销 403；证据 `p6-workbench-gateway/result.json` |
| P6-09 人工验收 | PASS | 工作台验收表单（检查项/结论/备注/验收人）+ 报告展示；自动检查通过不算业务验收 |
| P6-10 报告 | PASS（后端 + UI） | HTML 报告生成/下载，内容哈希固定；PDF 未实现（任务书可选） |
| P6-11 结论拆分 | PASS | 预检/复现/部署/检查/验收分列；未验收 → INCOMPLETE |
| P6-12 模板/历史/矩阵/常见问题 | PASS | 矩阵、验证历史、复现计划确认已上工作台；环境模板支持复制为新版本（`POST .../sandbox-templates/{id}/duplicate`，version+1，实测 id=4 v2）；常见问题：`knowledge_notes` 表 + `/knowledge-notes` CRUD（标签精确检索、关键字全文检索、报告/部署运行关联、审计），工作台新增“常见问题”页。实机 8/8：关联真实报告 5（INCOMPLETE）创建记录、标签/文本/报告反查、更新后检索生效、审计含 knowledge.create，浏览器实测列表与新建均正常。证据 `p6-12-knowledge/` |


## P7 安全与可靠性

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| P7-01 越权/IDOR/路径 | PASS | 94 项负向检查全通过：未认证 401；跨项目 IDOR 404 且无数据外泄；沙箱资源越权 404（且越权删除无效）；路径穿越/sensitive 403 或 400，合法目录 200；预览令牌错误/撤销 403；分片校验 400/422 且制品不可用；恶意 zip 未越界落盘；配方注入未执行。证据 `p7-01-security/` |
| P7-02 隔离/最小权限 | PASS | 49 项检查全通过（真实 KVM Guest + 真实 Agent）：Guest 无 virtiofs/9p/宿主路径挂载、无 /dev/kvm、无 docker.sock、看不到宿主哨兵文件；网关管理端口/元数据/公网 TCP+ICMP 全阻断，DNS 仅经节点解析器；Agent 以 CAP_NET_ADMIN 收敛并叠加 NoNewPrivileges/ProtectSystem=full，Socket 0660 root:root、token 0600、无 docker.sock，无 token/伪造 token 401、未登记调用方 403、无任意执行端点、镜像/域名穿越 400；QEMU `-m 2048`/`-smp 2` 固定资源、域 XML 无 filesystem/hostdev；镜像 sha256 已回填真实值。Agent 后续因 P4-03 镜像校验升级并重新部署（sha256 `226af28d…`，仍为 CAP_NET_ADMIN），重启后正常创建/删除 Guest 已由 `p4-03-image/` 复核。**TCG 条款**（TCG 外层隔离、可信制品准入与资源限制）另由 `p4-tcg-arm64/` 19/19 覆盖：未验证镜像 409、平台创建 `virt-6.2`/`qemu-system-aarch64` 沙箱、独立 `vvpnet3` + iptables、无宿主挂载、出站/宿主管理端口/跨 KVM Guest 全阻断、2vCPU/2097152KiB 固定。证据 `p7-02-isolation/`、`p4-tcg-arm64/` |
| P7-03 可靠性故障注入 | PASS | 42/42 项检查通过（真实触发）：Admin 强制 kill Worker 后租约过期被对端回收（attempts=3、事件 `lease_recovered`、无重复域）；Agent 重启后 `/v1/ping` 与节点同步恢复、同 operation_id 重放返回缓存且只建 1 个域；PostgreSQL 停止时 `/readyz` 500、`/healthz` 保持 200、恢复后 API 可用；SSH 会话强制断开后重连可用且沙箱保持 RUNNING；预览令牌过期 403 且状态 EXPIRED；外部 `virsh destroy/undefine` 后对账识别 missing 并置 ERROR；上传缺片 complete 409 且不落制品、补齐后 201；磁盘 200GiB 超限被 Agent 拒绝且 job FAILED/sandbox ERROR；取消任务可终止且无孤儿；停 Agent 后删除失败（sandbox ERROR + cleanup FAILED + 域保留），重启 Agent 重试成功并释放域。证据 `p7-03-reliability/` |
| P7-04 资源与并发 | PASS | 真实 1/2/4 并发（1vCPU/1024MiB 模板）：1 并发 34.5s、峰值 1572.9MiB；2 并发 36.6s、2458.6MiB；4 并发 69.0s（单任务 32.3–32.6s）、峰值 4224.0MiB、域数 5（含内部 relay）；全部 SUCCEEDED 并清理为 DELETED。配额 8vCPU/8192MiB 下 5×2vCPU 提交，4 个成功、第 5 个在任务执行期被 `CAPACITY_EXCEEDED` 拒绝（预留行锁判定，未创建 VM）。磁盘告警：`/metrics` 输出 `vvp_storage_low_space`、`vvp_storage_free_ratio`、`vvp_storage_alert_threshold_bytes`（阈值 `VVP_DISK_ALERT_FREE_BYTES`，默认 5GiB），低水位/读取失败写一次 `storage.low_space` 告警日志；单测覆盖阈值切换。证据 `p7-04-concurrency/` |
| P7-05 可观测性 | PASS | 17/17 项检查通过（真实 API + 2 Worker）：`/metrics` 暴露 14 个必选指标族（队列积压含 0 值、任务类型/状态、失败计数、耗时 sum/count、沙箱状态、节点状态、Worker 存活与心跳年龄、存储水位、运行时长）；请求日志为 JSON 行且含 `trace_id`（回显客户端 `x-request-id`）/method/path/status/duration_ms；Worker 日志 `job.started`/`job.finished` 带 job_id/sandbox_id/stage/duration_ms（job 217，31.4s）；真实创建沙箱 SUCCEEDED；磁盘超限触发 Guest 启动失败后 `vvp_jobs_failed_total{type="sandbox.create"}` 13→14 真实增长。证据 `p7-05-observability/` |
| P7-06 部署包 | PASS | `infra/host/preflight.sh` 在 lab-node 实跑（PASS 25/WARN 2/FAIL 5，FAIL 均为环境事实）、`install-agent.sh`、`docker-compose.yml`（`docker compose config` 通过、缺密钥强制失败）、`backend/.env.example`、`docs/DEPLOY.md`、`backup.sh`/`restore.sh`；离线部署链路在干净 Guest 真跑并通过（AT-14，25/25），备份/恢复也在 Guest 内实跑（恢复后仅剩备份前数据，`at14-clean-guest/backup.txt`、`restore.txt`）；同一 compose/网关配置在 Windows Docker Desktop 上做交叉验证（`vvpwin` 栈、网关 `/api/` 登录 200、容器栈内经 API 真实导入客户报告 201/64 条事实，证据 `p7-06-compose-windows/`）。证据 `p7-06-deploy/`、`at14-clean-guest/` |
| P7-07 备份升级 | PASS | 真实 `pg_dump -Fc`（347 个归档项，SHA-256 留存）→ 临时库 `pg_restore` 2.3s；9 张关键表行数全部一致、alembic 版本一致；恢复库上 `downgrade -1 → upgrade head` 往返成功；抽样 3 个制品文件与 DB sha256 一致；临时库已删除。**升级/回滚演练 14/14**（`p7-07-upgrade-rollback/`）：独立 Compose 栈 `vvpup`（18000/18088/55434）→ 停 Worker 且 RUNNING/CLAIMED=0 → 备份 136787B/360 项 → tag 1.0.1 → migrate+替换（21.0s，head 与数据保持、可写入、Worker 恢复）→ 回滚停服、恢复备份、回退 1.0.0（36.9s，升级后数据消失、alembic 一致）→ `down -v` 清理。边界：同镜像内容 tag 切换，验证升级编排而非新版本业务兼容。证据 `p7-07-backup/`、`p7-07-upgrade-rollback/` |
| P7-08 测试与构建产物 | PASS | 10/10 项检查通过：后端用例通过（该轮 42 项，当前 60 项）并生成 `backend/requirements.txt`（18 项精确固定）与 `requirements-dev.txt`；Python 55 个依赖许可证全部识别、0 个强 copyleft（GPL/AGPL）、4 个弱 copyleft（LGPL/MPL：certifi/paramiko/psycopg/psycopg-binary）标记 REVIEW 并保留动态链接说明；前端 3 个依赖同为宽松许可；构建产物清单 12 个文件 / 2,208,666,111B（采集器 amd64/arm64、Agent amd64、docker/nginx 离线包、前端 dist）逐一记录 SHA-256。证据 `p7-08-supply-chain/` |

## P8 端到端验收

统一证据索引：[artifacts/test-evidence/p8-acceptance/acceptance-index.json](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p8-acceptance/acceptance-index.json)（脚本 `scripts/p8/acceptance_index.py`，逐条校验证据文件与内容，14 PASS / 0 BLOCKED）。

| 任务 | 状态 | 说明 / 证据 |
|---|---|---|
| AT-01 Linux 采集、离线导出、导入与两次快照比较 | PASS | 真实 amd64 报告 97 facts（含 NOT_COLLECTED/NOT_PRESENT/NOT_SUPPORTED 状态）与 arm64 报告 91 facts 导入；重复导入幂等；差异 changed=53 / unknown=5 且识别 `cpu.arch` x86_64→aarch64。证据 `p0-collector/`、`p8-acceptance/snapshots.json`、`diff.json`、`p6-workbench-ui/02-customer-environment.jpg` |
| AT-02 产品制品识别、契约发布及兼容性预检 | PASS | 真实 Go 采集器 ELF 静态分析 `x86_64`/`aarch64`；两份契约（期望 x86_64 / aarch64）发布冻结；判定项带 comparator 与版本（engine 1.0 / comparator 1.0）。证据 `p8-acceptance/artifacts.json`、`compatibility.json` |
| AT-03 AMD64 制品对 ARM64 目标硬性冲突；关键事实缺失 | PASS | amd64 制品 + arm64 快照 → `BLOCKED`（BUILTIN-ARCH FAIL、契约 blocker FAIL）；删除 `cpu.arch` 的真实报告导入后 → `UNVERIFIED`。证据 `p8-acceptance/compatibility.json`、`missing-fact.json` |
| AT-04 x86 同架构 KVM + 不同可用 CPU model/feature | PASS | v3 基线 Guest `avx2` 可执行；v2 基线同 guest 内 `avx2` SIGILL(exit=2)；v2 下 `aes` 未声明但实际可执行（隐藏 ≠ 禁止）；两次 domain XML CPU 配置不同。证据 `p0-02-kvm-v3/`、`p0-03-kvm-v2/` |
| AT-05 x86 Host → ARM64 TCG 完整 Guest | PASS | aarch64 Guest 内核 5.15.0-208、91 facts；arm64 采集器在 Guest 内真实运行；指令反汇编核对；限制：TCG 无硬件加速，仅功能验证。**平台链路**：经 API 登记 arm64 镜像（未验证 409）→ tcg 模板 → 真实沙箱 `RUNNING` → 域 XML/隔离/资源 19/19。证据 `p0-04-arm64-tcg/`、`p4-tcg-arm64/` |
| AT-06 OS/内核/文件系统/安全策略/容器环境复核 | PASS | 真实客户快照 vs Guest：DEGRADED（内核/容器版本差异）、BLOCKED（os.id 差异）、VERIFIED（同镜像参考）、ARCH_MISMATCH 409。证据 `p4-07-gate/result.json` |
| AT-07 真实 Docker Compose 产品部署 | PASS | 离线 docker 静态包 + compose + `docker load`；Guest 内端口/HTTP/容器/镜像 4 项检查 PASS；制品 SHA-256 固定。证据 `p5-deployment/docker-ok-run.json` |
| AT-08 真实原生产品部署（不同干净 Guest） | PASS | 新建 sandbox 88（与 Docker 部署 sandbox 26 不同）重新走复现门禁 VERIFIED → native 部署 SUCCEEDED → systemd/端口/HTTP 200/文件/磁盘 5 项 PASS → 删除 DELETED。证据 `p8-at08-fresh-guest/`（原 P5 证据共用同一 Guest，已补跑） |
| AT-09 失败路径 | PASS | 服务退出 → `FAILED` 且 `failed_step=assert-running`；错误端口检查 → `CHECKS_FAILED`；修复后新 attempt 可追溯（native-ok 与 rerun 检查记录）。证据 `p5-deployment/native-exit-run.json`、`native-bad-check-run.json` |
| AT-10 Guest 文件/终端/浏览器访问与人工验收 | PASS（人工验收待业务方） | 文件列表/写入 200、读取内容一致、`/etc/shadow` 403；终端 WebSocket 实机回显；预览网关 200 / 错误令牌 403；未提供人工验收 → 报告 verdict `INCOMPLETE`（验收阶段 INCOMPLETE），平台不以自动检查替代业务验收。证据 `p4-e2e/`、`p4-09-terminal-ws/`、`p6-workbench-gateway/`、`p8-acceptance/report-detail.json` |
| AT-11 报告、环境模板、重复验证 | PASS | 真实报告下载 200，SHA-256 与目录记录一致，含“复现差异/人工验收/未验证范围与建议”；模板复制 version+1 后重建新 Guest（RUNNING、独立 IP、模板 id 匹配）；同输入重跑兼容性结论与规则结果一致。证据 `p8-acceptance/report-download.*`、`template-rebuild.json`、`repeat-validation.json` |
| AT-12 Worker 异常恢复、取消、磁盘不足与资源清理 | PASS | 42/42：Worker kill 租约回收、Agent 重启幂等、DB 停机、SSH 断线、Guest 崩溃对账、取消收敛 CANCELLED、磁盘 200GiB 拒绝、清理失败重试后释放。证据 `p7-03-reliability/result.json` |
| AT-13 两项目隔离、Guest 越权、预览 SSRF 与宿主机注入 | PASS | 94 项负向检查（跨项目 IDOR 404、路径穿越、预览令牌、上传恶意归档、命令注入）+ 网络隔离实测（出站/宿主管理端口/跨 Guest 阻断）。证据 `p7-01-security/`、`p0-06-isolation/` |
| AT-14 从干净 Linux Host 按 README 部署平台 | PASS | 两个**不同宿主发行版**各新建干净 KVM Guest（Ubuntu 22.04.5 / Ubuntu 24.04.5，均无 Docker）→ 上传离线 bundle 与镜像 tar → 安装 Docker 27.5.1 静态包 + compose 2.32.4（**注册 docker.service 并 enable**）→ `docker load` 三个镜像 → `.env`(0600) → `compose config` → `up -d --no-build` → healthz/readyz/OpenAPI/登录/网关页面与 **网关 `/api/` 转发**/metrics/4 容器 running 且重启 0 次/alembic `d4e6f8a1b2c3`/镜像运行时依赖/`offline-deploy.sh` 幂等重跑/**备份+恢复**/**日志轮转 50m×5 实测**/**非默认端口 18000+9088+55433 部署并还原**/**宿主重启恢复**（容器自动拉起、数据保留）/**真实浏览器 Web E2E**；两次均 25/25 通过（sandbox 117/116），Guest 已删除。24.04 镜像先经节点实机启动/SSH/采集（98 facts）后入库验证。限制：虚拟化 KVM Guest（宿主为 WSL2 嵌套虚拟化的 lab-node 容器），非物理服务器；离线镜像，未验证在线拉取与长期运行。证据 `at14-clean-guest/`、`at14-ubuntu2404/` |

## 已知问题

1. 采集器探针曾因 Go `func` 值布局导致全部判定失败，已修正为构造 funcval；`bmi2` 探针字节改为 VEX 编码（`c4e27bf5c0c3`），需重新实测。
2. 后端 SSE 以轮询数据库实现（1s），断线补取按 `last_seq`；未做压力测试。
3. 报告 PDF 导出未实现（任务书为可选）。
4. 容器内嵌套 KVM 的证据需在文档中标注为 WSL2 嵌套虚拟化环境，不冒充独立物理服务器。
5. 兼容性组合规则知识库为版本化 JSON（`schemas/compatibility-rules.json`，kb 1.0），新增规则须递增 `kb_version` 并补单测；历史运行的结论以当时 `summary.knowledge_version` 为准。
6. AT-14 已在两个干净 KVM Guest（Ubuntu 22.04.5 与 24.04.5，离线镜像）按 README 部署，均通过 25/25 检查（含真实浏览器登录、备份恢复、非默认端口、日志轮转与一次宿主重启恢复），证据 `at14-clean-guest/`、`at14-ubuntu2404/`；
   但 Guest 本身是虚拟化实例（宿主为 WSL2 嵌套虚拟化的 lab-node 容器），物理 Linux 服务器/客户硬件与长期运行稳定性仍需在目标环境复核；真实业务人工验收未提供，报告固定 `INCOMPLETE`。

## 复现命令

```powershell
# 数据库
docker run -d --name vvp-pg -e POSTGRES_USER=vvp -e POSTGRES_PASSWORD=vvp -e POSTGRES_DB=vvp -p 127.0.0.1:55432:5432 postgres:16-alpine
# 后端
cd backend; $env:PYTHONPATH="."; ..\.venv\Scripts\python.exe -m alembic upgrade head
..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
# 测试
..\.venv\Scripts\python.exe -m pytest tests -q
# 采集器
cd collector; $env:CGO_ENABLED="0"; $env:GOOS="linux"; $env:GOARCH="amd64"; go build -o ../artifacts/bin/vvp-collector-linux-amd64 .
docker run --rm -v "$PWD/../artifacts/bin:/opt/bin:ro" ubuntu:22.04 /opt/bin/vvp-collector-linux-amd64 --offline --output /tmp/r.json --alias demo
```

## 2026-12-14 P0 收尾补充

- Host Agent 已实现并实机运行：`host-agent/`（Go 静态二进制，Unix Socket + SO_PEERCRED 校验、TCP 可选 Bearer token、
  operation_id 幂等；类型化接口 ping/node/capabilities/images/domains{create,start,stop,reset,delete,snapshot,restore,relays,wait-ip,serial}/reconcile）。
  部署单元 `infra/host-agent/vvp-host-agent.service`；镜像 `vvp/lab-node:1.1`（新增 qemu-efi-aarch64、dnsmasq-base、ebtables）。
- P0-07：troubleshoot 复用评估完成，结论见 `docs/ADR.md` ADR-004（Apache-2.0，不作运行时依赖）。
- P0-08：Ubuntu 22.04.5 与 24.04.5 初始化差异实测完成（`p0-08-ubuntu2204` / `p0-08-ubuntu2404`），仅这两个组合标记已实测。
- P0-09：并发容量压测（`scripts/p0/capacity_test.sh`）尚未执行 -> TODO；已有非估算数据见 `docs/POC.md` 第 9 节。
  （历史记录：该项后续已完成，结论见本文件 P0-09 行与 `artifacts/test-evidence/p0-09-capacity/`。）
- 后端已按真实 Agent 契约对齐：`backend/app/sandbox/agent_client.py`、`backend/app/sandbox/backend.py`；
  `pytest` 19 项仍全通过。待办：真实 API -> Agent -> Guest 端到端联调（P4-03/P4-04）。

### 已知问题（务必先读）
1. `docker exec ... bash -lc "<含 $()/|/\\\"/$ 的命令>"` 会被 PowerShell 解析破坏；一律改为“写脚本文件 -> docker cp -> 执行脚本”。
2. 既有沙箱在 Agent 升级后不会自动获得新 iptables 规则，需重建或手工补链（见 `scripts/p0/patch_isolation.sh`）。
3. `127.0.0.1:<relay>` 访问 Guest 服务会超时（loopback 路由）；预览必须走 Nginx 网关，不依赖 loopback DNAT。
4. Guest 内 apt 受网络影响很大；离线路径（静态二进制 + `docker load`）更可靠，应作为默认交付方式。
5. 单元测试用的 `vvp_test` 库与真实节点是两套环境，联调后需补真实链路测试。

## 2026-12-14 P4 真实链路联调（PASS）

平台进程（Windows）→ Job 队列 → Worker → Host Agent(`tcp://127.0.0.1:22200`, Bearer) → libvirt → Guest → SSH/SFTP。
脚本：[scripts/p4/e2e_sandbox.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p4/e2e_sandbox.py)
证据：[artifacts/test-evidence/p4-e2e](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p4-e2e)（`timeline.log` + 每步响应 JSON）。

实测结果（16:34:27 → 16:38:44）：
| 步骤 | 结果 |
|---|---|
| 注册执行节点（tcp + token） | 201；Agent 令牌加密入库（`agent_token_sealed`），接口不回显 |
| 节点同步 | `ONLINE arch=amd64 kvm=True libvirt 8.0.0 QEMU 6.2.0` |
| 未验证镜像创建沙箱 | 409 `IMAGE_NOT_VERIFIED`（API 层快速失败） |
| sandbox.create Job | 35 s 内 `SUCCEEDED`，Guest 10.200.2.130 |
| Guest 采集 | `origin=guest` 快照 98 条事实（kernel 5.15.0-208-generic，docker NOT_PRESENT） |
| 文件 | `/home/vvp` 200；写读往返 200；`/etc/shadow` 403 |
| 终端会话 | 201 |
| 快照 / 停机 / 启动 / 删除 | 200 / SUCCEEDED / SUCCEEDED（重启后 RUNNING）/ DELETED + `cleanup=DONE` |

### 本轮修复的真实缺陷
1. `settings_ssh_host()` 未定义（NameError，创建沙箱必崩）→ 改用 `settings.sandbox_ssh_host`。
2. `HostAgentClient` 不支持 `tcp://`，且 `httpx.HTTPTransport` 不接受 `timeout` 参数（跨机通路完全不可用）。
3. 预览创建/撤销调用了不存在的 `add_relay/remove_relay` → 改为 `add_relays/remove_relays`。
4. `sync_node` 读 `info["capabilities"]`，而 Agent `/v1/node` 返回扁平结构 → 节点能力、限额写不进库。
5. relay 转发被 libvirt `LIBVIRT_FWI` REJECT，且 Guest 内 docker0 与调用方 172.17.0.0/16 冲突 → 见 POC 第 10 节。

### 环境现状（本轮结束）
- 执行节点容器 `vvp-lab-node`：Agent 已升级（含 relay 修复），TCP 22200 已启用，`/etc/vvp/agent.token` 存在。
- 后端 `.env` 已配置固定 `VVP_JWT_SECRET`（开发用）与 `VVP_COLLECTOR_BIN`；API 8000、Worker 常驻运行，管理员 `admin`，项目 `demo`。

## 2026-12-14 P3-05 / P3-07 真实能力接入（PASS）

脚本：[scripts/p3/real_plan_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p3/real_plan_evidence.py)
证据：[artifacts/test-evidence/p3-05-plan](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p3-05-plan)（`timeline.log`、`node-sync.json`、`plan-v3.json`、`plan-v4.json`、`result.json`）。

节点 `/v1/capabilities` 实测：`allowed_cpu_baselines=["x86-64-v2","x86-64-v3"]`、`allowed_cpu_models` 61 项、
`allowed_images` 4 项（amd64/arm64 22.04、24.04、relay overlay）、`max_domains=6`、`max_vcpu=8`、
`max_memory_mib=8192`、`relay_port_range=[22000,22199]`（AVX-512 物理缺失 → v4 不可用，与 P0-03 一致）。

| 用例 | 结果 |
|---|---|
| 节点同步（`/v1/node` + `/v1/capabilities`） | 允许基线与镜像清单入库，接口不回显 Agent 令牌 |
| 客户 x86-64-v3 快照 + 真实脚本制品 | 兼容性 `PASS`（4 PASS / 2 NOT_APPLICABLE） |
| 复现计划（v3） | `route=L2`、`state=DRAFT`、`baseline_exact=True`、镜像 `registered_on_node=True`、无阻断 |
| 构造 v4（AVX-512）目标 | `baseline_exact=False`、降级 v3、阻断 `CPU_BASELINE_NOT_REPRODUCIBLE:x86-64-v4`、`state=DRAFT_MANUAL_REVIEW` |

### 本轮修复的真实缺陷
1. `reproduction_plans.state` 为 `VARCHAR(16)`，写不下 `DRAFT_MANUAL_REVIEW`（19 字符），带阻断原因的计划必然入库失败；
   已改为 `VARCHAR(32)` 并新增迁移 `a1f2c3d4e5f6_widen_reproduction_plan_state`（`alembic upgrade head` 已在开发库执行）。
2. 计划 payload 会把节点 `capabilities` 原样落库，其中含加密令牌字段；已在 `build_plan` 中剔除 `agent_token`/`agent_token_sealed`。
3. 计划原先使用静态 `x86-64-v2` 假设；现改为“客户 flags 推导基线 → 节点允许基线 → 不可用则降级并阻断精确结论”。

### 后端验证
`pytest` 20 项通过（新增 `test_plan_uses_real_node_capabilities` 覆盖精确/降级/镜像未登记三种情况）。

## 2026-12-14 P4-07 复现门禁 / P4-10 回收与对账（PASS）

脚本：[scripts/p4/reproduction_gate_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p4/reproduction_gate_evidence.py)、
[scripts/p4/reaper_reconcile_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p4/reaper_reconcile_evidence.py)
证据：[artifacts/test-evidence/p4-07-gate](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p4-07-gate)、
[artifacts/test-evidence/p4-10-reaper](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p4-10-reaper)

### P4-07 复现门禁（16:54:00 → 16:55:50，三次真实沙箱）
| 用例 | 目标 | 计划 | 实测结论 |
|---|---|---|---|
| DEGRADED | 真实客户快照（docker 24.0.7 / 内核 5.15.0-91） | `route=L2`、无阻断 | `repro=DEGRADED`，差异 `os.kernel_release`、`container.docker.version`（Guest 侧实测 `NOT_PRESENT`） |
| BLOCKED | CentOS Stream 9 目标 | 阻断 `OS_IMAGE_OS_MISMATCH`（已登记镜像只有 Ubuntu） | 沙箱 `RUNNING` 但 `repro=BLOCKED`（`blocked_facts=["os.id"]`）：VM 生命周期与合格结论解耦 |
| VERIFIED | P0-08 同镜像独立实机采集报告 | 无阻断（`baseline_exact=True`） | `repro=VERIFIED`，差异为空 |
| ARCH_MISMATCH | aarch64 目标 | 阻断 `NO_OS_IMAGE` | 创建沙箱 409 `ARCH_MISMATCH`（禁止用 x86_64 镜像冒充） |

### P4-10 回收与对账（16:57:41 → 16:59:23）
| 用例 | 结果 |
|---|---|
| 到期回收 | 域删除、overlay 删除、relay 端口 22000 不再监听、`Reservation=RELEASED`、`state=DELETED cleanup=DONE` |
| 外部漂移 | 节点上直接删域 → `reconcile` 报 `missing=["vvp-10-84ff67"]`，沙箱置 `ERROR` 并记录 `detail.reconcile` |
| 漂移后删除 | 删除幂等成功（域已不存在不判失败），`DELETED cleanup=DONE` |
| 孤儿域 | 绕过平台直接建域 → `reconcile` 报 `orphans=["vvp-orphan-..."]`；Agent 内部中继域 `vvp-sbx-relay` 不误报 |

### 本轮修复的真实缺陷
1. 门禁把 `NOT_PRESENT`（实测确认不存在）当成“未采集”，导致 docker 缺失等真实差异被判 `UNVERIFIED`；现区分实测缺失与采集失败，
   并在差异条目记录 `target_status`/`guest_status`。
2. 计划未校验目标 OS 与登记镜像是否匹配，会把 Ubuntu 镜像套到 CentOS 目标上；新增 `OS_IMAGE_OS_MISMATCH` 阻断与 `image.os_match`。
   存在阻断项的计划必须填写确认说明（409 `PLAN_BLOCKING_REQUIRES_ACK`）才能确认，用于显式诊断场景。
3. 创建沙箱未校验计划目标架构与镜像架构，跨架构会用错误镜像启动；服务层与 API 层均加 `ARCH_MISMATCH` 409。
4. 采集器输出 `/proc/cpuinfo` 命名（SSE3=`pni`），基线检测未做别名归一，真实 v3 机器被误判为 `x86-64-v1` 并触发错误的
   `CPU_BASELINE_NOT_REPRODUCIBLE`；`detect_baseline`/`missing_flags_for_baseline` 现按字典 `feature_naming.host_cpuinfo` 归一。
5. 门禁只看 8 个关键事实，计划已声明的 CPU 基线偏离未反映到结论；现 `baseline_exact=False/None` 分别降级为 `DEGRADED`/`UNVERIFIED`。
6. 对账把 Agent 内部中继域当孤儿；`reconcile_node` 过滤 `sandbox_id=relay`。删除已不存在的域视为清理成功（幂等）。

### 后端验证
`pytest` 27 项通过（新增 `tests/test_reproduction_gate.py`：门禁四态、实测缺失语义、计划 OS/镜像不匹配与确认说明、CPU 基线偏离、flag 别名）。

## 2026-12-14 P1-06 预留并发 / P1-07 SSE / P4-09 终端 WebSocket（PASS）

脚本：[scripts/p1/reservation_sse_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p1/reservation_sse_evidence.py)、
[scripts/p4/terminal_ws_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p4/terminal_ws_evidence.py)
证据：[p1-06-reserve-sse](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p1-06-reserve-sse)、
[p4-09-terminal-ws](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p4-09-terminal-ws)

| 用例 | 结果 |
|---|---|
| 并发准入（2 Worker、4 个创建请求、模板 2vCPU/3000MiB） | 2 `SUCCEEDED` / 2 `FAILED CAPACITY_EXCEEDED`；`RUNNING=2`，预留合计 4vCPU/6000MiB，未超 8/8192 |
| SSE 事件流 | `seq=[1,2,3]` 单调、收到 `end{status:SUCCEEDED}`、`token=broken` → 401 |
| 终端 WebSocket | Guest 内 `echo VVP-WS-MARKER-OK; id -un; uname -s` 回显 `vvp` / `Linux`，正常 `close=1000`，错误令牌握手 HTTP 403 |

### 本轮修复的真实缺陷
1. 资源准入“查已用 + 插入预留”未加锁，多 Worker 并发时存在超额预留窗口；`_reserve_resources` 现先对节点行 `SELECT ... FOR UPDATE` 串行化准入。

## 2026-12-14 P5 部署执行器实机验证（PASS）

脚本：[scripts/p5/deployment_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p5/deployment_evidence.py)
证据：[artifacts/test-evidence/p5-deployment](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p5-deployment)

同一台真实沙箱（复现门禁 `VERIFIED`）上串行执行 4 次部署运行：

| 运行 | 结论 | 关键证据 |
|---|---|---|
| native-ok | `SUCCEEDED` / drift `STABLE` | 5 项检查全 PASS（systemd/端口 18080/HTTP 200/文件内容/磁盘 ≥512MiB） |
| 重新检查 | `SUCCEEDED`，2 轮检查 | 第 2 轮 5 项全 PASS，`run.state` 不因重跑退化 |
| report | 201，verdict `INCOMPLETE` | 无人工验收不得签发通过 |
| docker-ok | `SUCCEEDED` / drift `STABLE` | 离线 docker 27.5.1 + compose 插件 + `docker load` nginx:1.27-alpine；8080/HTTP 200/容器 Up/镜像存在 |
| native-bad-check | `CHECKS_FAILED` | `http-wrong-port(18081)=FAIL`，其余 PASS |
| native-exit | `FAILED`，`failed_step=assert-running` | 服务未保持运行被步骤断言拦截，现场保留 |

### 本轮修复的真实缺陷
1. Runner 把适配器 `facts["service_checks"]`（**原始检查清单**，没有 `status` 字段）当成检查结果持久化，导致自动检查永远全部 SKIP/空；
   现由编排层在 Guest 内统一 `run_checks`，Docker/Native 两种模式都真实执行。
2. `/opt/vvp-artifacts`、`/opt/vvp-assets` 用无 sudo 的 `mkdir` 创建，vvp 用户无写权限导致 SFTP 上传 ENOENT；改为 `sudo mkdir && chown $(id -u):$(id -g)`。
3. 部署 Job 异常后 `deployment_runs.state` 停留在 `RUNNING`；新增 `mark_deployment_failed` 兜底，且 `deployment.execute` 纳入不可自动重试类型（禁止在脏现场重跑）。
4. `reports/render.py` 使用不存在的 `DeploymentStep.deployment_run_id` 字段，报告生成 500；改为 `run_id`。
5. DockerAdapter 的 presence/verify 步骤未走 `docker_cmd`（默认 `sudo docker`），Guest 内无 docker 组时直接 permission denied；
   新增 `docker_cmd` 并为 `docker version` 采集真实版本号（原取值取到了 presence 步骤的空输出）。

## 2026-12-14 P6 工作台与预览网关实机验证（PASS）

脚本：[scripts/p6/workbench_gateway_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p6/workbench_gateway_evidence.py)
证据：[artifacts/test-evidence/p6-workbench-gateway](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p6-workbench-gateway)、[artifacts/test-evidence/p6-workbench-ui](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p6-workbench-ui)

链路：浏览器/HTTP → Nginx(8088) → 平台 API(8000) → Host Agent → libvirt Guest；预览 `/p/<token>/` 经 `auth_request`
到 `/api/v1/preview/authorize` 取 `X-Preview-Upstream`，再按 relay 端口转发到 Guest 内真实 `python3 -m http.server`。

13 项检查全部通过（`result.json`）：SPA 首页/静态资源/深链接回落、经网关登录与看板、Guest 文件上传、经网关 WebSocket
终端执行命令、Guest HTTP 服务启动、预览首页与子路径 200、错误令牌 403、撤销后 403、沙箱清理。
9 个前端页面用真实浏览器逐个打开并截图（`p6-workbench-ui/`），无白屏、无未捕获异常。

### 本轮修复的真实缺陷
1. **预览 relay 端口与沙箱 SSH relay 端口冲突**：`create_preview` 只在 `preview_sessions` 里找空闲端口，不知道
   `sandboxes.ssh_port` 已占用同一宿主端口；Agent 侧 relay 是 iptables DNAT（同端口规则先命中者生效），
   于是网关连到 Guest 的 22 端口，报 `upstream sent no valid HTTP/1.0 header`（实测 502）。
   修复：新增 `allocate_preview_relay_port`，同时排除未删除沙箱的 SSH 端口与 ACTIVE 预览端口。
2. **Agent 重复 relay 端口静默覆盖**：`relayAction` 允许两个域/两次映射登记同一 `host_port`，DNAT 后写规则永不生效。
   修复：Agent 侧对同域冲突返回 409 `RELAY_PORT_IN_USE`，跨域占用同样拒绝（已重建并重启节点 Agent）。
3. **沙箱永久停留在 CREATING**：`create_sandbox` 的准入/校验段（如 `CAPACITY_EXCEEDED`）在 try 之外抛错，
   Job 失败后沙箱状态不更新，长期占用 relay 端口与列表名额。修复：`handle_sandbox_create` 兜底调用 `_fail_sandbox`。
4. **Nginx 运行期 DNS**：Windows Docker Desktop 默认 bridge 网络的 `127.0.0.11` 不可用（`recv() failed 111`），
   网关必须运行在用户自定义网络上（`docker network create vvp-gw`），已记录到部署说明。

## 2026-12-14 P7-01 安全负向 / P7-06 部署包（实测）

脚本：[scripts/p7/security_negative_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p7/security_negative_evidence.py)
证据：[artifacts/test-evidence/p7-01-security](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p7-01-security)、[artifacts/test-evidence/p7-06-deploy](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p7-06-deploy)

- P7-01：94 项 checks 全通过（未认证 401、跨项目 IDOR 404、沙箱越权 404、路径穿越 400/403、预览令牌 403、
  分片校验 400/422、恶意 zip 不越界、配方注入未执行、审计与设计一致），**未发现安全缺陷、未修改鉴权**。
- P7-06：`docker compose config` 通过且缺 `POSTGRES_PASSWORD`/`VVP_JWT_SECRET` 时强制失败；`infra/host/preflight.sh`
  在 `vvp-lab-node` 容器内实跑（PASS 25 / WARN 2 / FAIL 5，FAIL 为“容器内无 docker”“/var/lib/vvp 未创建”
  “绑定挂载权限过宽”等环境事实）；四个脚本 `bash -n` 通过；备份/恢复真实执行因宿主为 Windows 无 bash 标注 BLOCKED。

### 本轮修复的真实缺陷
1. **采集器二进制路径解析失效**：`VVP_COLLECTOR_BIN` 写在 `.env` 里时 `os.environ.get` 读不到（pydantic-settings
   不注入进程环境），且回落名用镜像 arch（`x86_64`）拼文件名，与产物 `vvp-collector-linux-amd64` 不匹配，
   导致 Guest 采集必然失败。修复：`Settings` 新增 `collector_bin`/`schemas_dir`，`_collector_binary` 做
   `x86_64→amd64`、`aarch64→arm64` 别名并优先使用 `runtime_assets_dir`，返回绝对路径；
   实测在不设置任何环境变量的情况下，新沙箱 `guest_snapshot_id=36`、`repro_status=UNVERIFIED`（无计划）采集成功。
2. **沙箱无法二次删除**：`sandbox.delete` 幂等键为 `sandbox.delete:{id}`，一旦首次删除任务进入终态，
   再次删除会直接复用旧任务（实测 `duplicate=true` 且沙箱仍 `RUNNING`，形成不可删除的僵尸沙箱）；
   改为按秒分桶（`sandbox.delete:{id}:{ts}`），实测删除后 `DELETED`。
3. **Worker 启动方式**：以 `Start-Process -WindowStyle Hidden` 启动的 Worker 会在父进程退出后死亡（任务停留 QUEUED、
   租约到期），部署与验证必须用受管服务（systemd/compose）或前台后台命令启动；已写入部署说明。

## 2026-12-15 P7-02 隔离与最小权限（实测）

脚本：[scripts/p7/isolation_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p7/isolation_evidence.py)
证据：[artifacts/test-evidence/p7-02-isolation](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p7-02-isolation)（49/49 PASS，真实创建/SSH/采集/删除全链路）

- 宿主面：`/proc/mounts` 28 项无 virtiofs/9p/宿主路径；根文件系统为 `/dev/vda1`；Guest 内 `/dev/kvm`、`docker.sock`、
  `/var/lib/libvirt`、`/run/vvp` 均不存在；节点放置的 `vvp-p7-sentinel-*` 在 Guest 内不可见；Guest 主机名 `sbx-*` 与节点不同。
- 网络：默认网关 `10.200.N.1` 的 22/8000/55432/16509/2375/8088/22200/自身 relay 端口全部 BLOCKED；`169.254.169.254:80`、
  `1.1.1.1:443`、`8.8.8.8:53` 及 ICMP 全部阻断；DNS 仅经 systemd-resolved → 节点 dnsmasq（上游 `10.200.N.1`），无公网解析器。
  节点 `VVP-ISO` 链存在且含私网 DROP。
- 鉴权：Agent TCP 无 token 401、伪造 token 401、`X-VVP-Caller` 未登记 403、正确 token 200；`POST /v1/exec` 404；
  `image=../../etc/passwd` 与 URL 编码域名穿越均 400/404；Unix Socket `0660 root:root`（SO_PEERCRED）、token `0600`。
- 资源：Guest `nproc=2`、`MemTotal≈1963MiB`（模板 2048MiB）；QEMU 命令行实测 `-m 2048`、`-smp 2`；
  domain XML 无 `<filesystem>`/`<hostdev>`，主盘在 `/var/lib/libvirt/images/`、seed ISO 在 `/var/lib/vvp-agent/seed/`，
  接口为 `type='network'` 的 `vvpnetN`（非 direct/hostdev）。
- 来源可追溯：模板 → 镜像 → 节点真实文件 SHA-256 一致（`image-sha256-backfill.json`）。

### 本轮修复的真实缺陷
1. **Agent 权限未真正收敛**：单元文件仅 `NoNewPrivileges`/`ProtectHome`，`CapabilityBoundingSet` 为空（root 全量 capability）。
   已改为 `CapabilityBoundingSet=CAP_NET_ADMIN` + `AmbientCapabilities=CAP_NET_ADMIN` + `RestrictAddressFamilies` +
   `ProtectSystem=full`，并重建/重启节点 Agent；随后真实创建/删除沙箱与 `/v1/ping` 全部成功（证明限制不影响 libvirt/iptables/relay 功能）。
2. **镜像登记缺少 sha256**：`os_images.sha256` 为空，无法校验镜像来源。已用节点真实文件与 `artifacts/images/` 双端
   SHA-256 交叉校验后回填（`3b788f82…`），未改动 `verified` 人工标记。
3. **上次中断遗留 RUNNING 沙箱**：`p7-iso-205248`（id=35）在上一窗口中断后仍占用 1 个域与 2GiB 内存且已过 TTL；
   已按 API 正常删除（Job 117 SUCCEEDED），节点域与 cgroup scope 全部释放——再次验证删除幂等链路。

## 2026-12-15 P7-03 可靠性故障注入（PASS）

脚本：[scripts/p7/reliability_fault_injection.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p7/reliability_fault_injection.py)
证据：[artifacts/test-evidence/p7-03-reliability](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p7-03-reliability)（42/42 PASS）

- Worker kill：创建中强制 `taskkill /T` 杀掉持锁 Worker，租约 60s 过期后由对端回收（attempts=3），
  事件含 `lease_recovered`，同一域只存在 1 个，任务/沙箱终态一致（FAILED/ERROR），删除后释放。
- Agent 重启：`systemctl restart vvp-host-agent` 后 `/v1/ping` 恢复、节点 sync=ONLINE；
  相同 `operation_id` 重放返回 `X-VVP-Idempotent-Replay: 1`，域数量保持 1。
- 数据库不可达：`docker stop vvp-pg` 后 `/readyz` 500、`/healthz` 200，`docker start` 后 `/readyz` 200 且 API 正常。
- SSH 断线：paramiko 直接 `close()` 中断会话后重连成功，沙箱仍 RUNNING。
- 预览过期：DB 将 `expires_at` 置为过去 → `GET /preview/authorize` 403，状态 EXPIRED。
- Guest 崩溃/外部删除：`virsh destroy + undefine` 后对账返回 missing 并将沙箱置 ERROR。
- 上传中断：缺片 `complete` 409 且制品列表无记录；补齐后 `complete` 201。
- 磁盘配额：200GiB 模板被 Agent 拒绝，job FAILED、sandbox ERROR，原因含磁盘上限。
- 取消：`POST /jobs/{id}/cancel` → CANCEL_REQUESTED → 任务终态 CANCELLED，随后删除无孤儿。
- 清理失败：停 Agent 后删除 job FAILED（sandbox ERROR / cleanup FAILED / 域保留），重启 Agent 重试成功并释放域。

### 本轮修复的真实缺陷
1. **任务永久卡在 CANCEL_REQUESTED**：`cancel` 接口把运行中任务置为 `CANCEL_REQUESTED`，而 Worker 心跳只接受
   `CLAIMED/RUNNING`，心跳失败后按 fencing 放弃写入，任务永不进入终态（实测 Job 122 卡死）。
   修复：`queue.heartbeat` 接受 `CANCEL_REQUESTED`；`recover_expired_leases` 对已请求取消且租约过期的任务直接收敛为
   `CANCELLED`（含事件与 attempt 记录）。
2. **Agent 对账只看内存、无法发现外部删除**：`reconcile` 以 `node.Domains` 内存表为准，`virsh undefine` 后仍返回存在，
   对账结果 `missing=[]`、沙箱保持 RUNNING。修复：Agent 以 `virsh list --all --name` 为事实源计算 `missing`，
   清理对应隔离/relay 规则并收敛内存记录；`ReconcileResponse` 新增 `missing`；后端 `reconcile_node` 调用
   `POST /v1/reconcile` 合并结果后再标记 ERROR。重建 Agent 并部署（sha256 `cdc050a3…`），pytest 27 passed。
3. **测试 Worker 重启的生命周期限制**：脚本用 `Popen(DETACHED_PROCESS)` 重启的 Worker 在测试进程退出后仍会被
   终端作业对象回收；生产部署必须用 systemd/compose 托管（不改变“被杀 Worker 后对端可恢复”的实测结论）。



## 2026-12-15 P7-05 可观测性 / P7-08 构建产物 / P8 端到端验收（PASS）

脚本：
- [scripts/p7/observability_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p7/observability_evidence.py)（P7-05）
- [scripts/p7/supply_chain_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p7/supply_chain_evidence.py)（P7-08）
- [scripts/p8/acceptance_core.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p8/acceptance_core.py)（AT-01/02/03）
- [scripts/p8/acceptance_extras.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p8/acceptance_extras.py)（AT-03 缺失事实/AT-10 门禁/AT-11）
- [scripts/p8/at08_native_fresh_guest.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p8/at08_native_fresh_guest.py)（AT-08 干净 Guest）
- [scripts/p8/acceptance_index.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p8/acceptance_index.py)（AT-01~AT-14 证据索引）

证据目录：`p7-05-observability/`、`p7-08-supply-chain/`、`p8-acceptance/`、`p8-at08-fresh-guest/`。

- P7-05：API/Worker 以 `VVP_LOG_FILE` 启动后，`/metrics` 输出 14 个指标族；带 `x-request-id` 创建沙箱，
  API 日志 trace_id 一致、Worker 日志 `job.started/finished` 含 job_id/sandbox_id/duration_ms（job 217，31.4s）；
  磁盘超限用例使 `vvp_jobs_failed_total{type="sandbox.create"}` 13→14。
- P7-08：`backend/requirements.txt` 18 项精确固定；Python 55 个依赖 0 强 copyleft、4 个弱 copyleft 标记 REVIEW；
  前端 3 个依赖宽松许可；产物清单 12 文件 / 2,208,666,111B 记录 SHA-256。
- P8：`acceptance-index.json` 汇总 14 PASS / 0 BLOCKED；AT-14 于 2026-12-15 在干净 KVM Guest 上补跑通过，并在
  2026-12-15 追加 Ubuntu 24.04.5 宿主复跑（两次各 25/25，详见文末 “AT-14 干净 Guest 离线部署” 与 “第二宿主发行版”）。

### 本轮修复的真实缺陷
1. **AT-08 证据共用同一 Guest**：P5 的 docker 与 native 部署都在 sandbox 26，无法证明“不同干净 Guest”。
   已新增 `at08_native_fresh_guest.py`：新建 sandbox 88（复现门禁 VERIFIED）→ native 部署 SUCCEEDED →
   5 项检查 PASS → 删除后 DELETED/cleanup DONE。
2. **缺关键事实未验证**：原 P8 只覆盖架构冲突，未覆盖“关键事实缺失 → UNVERIFIED”。已用真实报告删除
   `cpu.arch` 后导入（新 report_id 避免冲突），兼容性结论 `UNVERIFIED`，BUILTIN-ARCH 与契约 blocker 均为 UNVERIFIED。
3. **报告内容结构字段名错误**：验收脚本按 `content.stages` 读取结论拆分，实际字段为 `content.conclusions`；
   已修正并复跑（报告 verdict INCOMPLETE、人工验收阶段 INCOMPLETE、下载 SHA-256 与目录一致）。
4. **旧 API 进程未加载新指标**：`/metrics` 缺少 `vvp_queue_depth` 说明运行的是改动前的进程；
   重启 API（带 `VVP_LOG_FILE`）后指标齐全，P7-05 才具备运行条件。

## 2026-12-15 P3-08 组合规则知识库（PASS）

脚本/文件：[schemas/compatibility-rules.json](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/schemas/compatibility-rules.json)、
[backend/app/compatibility/knowledge.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/backend/app/compatibility/knowledge.py)、
[backend/app/compatibility/engine.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/backend/app/compatibility/engine.py)、
[scripts/p3/knowledge_rules_evidence.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p3/knowledge_rules_evidence.py)
证据：[artifacts/test-evidence/p3-08-knowledge](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/p3-08-knowledge)（7/7 PASS）

- 规则与版本：JSON 知识库 `schema_version=1.0`、`kb_version=1.0`；加载时校验 id 唯一、operator、severity、missing_policy 与制品类型枚举；
  `summary.knowledge_version` 与每条规则 `evidence.kb_version/rule_source` 一并落库，历史结论可追溯。
- 覆盖：KB-DOCKER-KERNEL（内核 ≥3.10，blocker）、KB-DOCKER-CGROUP（v1/v2）、KB-DOCKER-STORAGE-DRIVER（overlay2/btrfs/zfs/vfs，
  未安装 Docker 时 NOT_APPLICABLE）、KB-DOCKER-BACKING-FS（ext4/xfs/btrfs/overlay/vfs）、KB-SELINUX-VISIBILITY、
  KB-DNS-RESOLVER、KB-EXTERNAL-API（解析声明端点并核对 network.connectivity 探测，未声明为 NOT_APPLICABLE）。
- 语义：规则按制品类型生效；事实缺失或未采集成功时按 `missing_policy` 输出 UNVERIFIED / NOT_APPLICABLE / FAIL，
  绝不把“未知/不存在”当成通过；结论仍由 blocker 决定。
- 实机：上传真实 nginx docker 制品（sha `2ed3004b…`）对真实 amd64 快照 → PASS（7 条规则全部求值），
  对 arm64 快照 → BLOCKED；单测 5 项（`tests/test_compatibility_knowledge.py`），全套 32 passed。

### 本轮修复的真实缺陷
1. **未采集状态被当作“存在”**：知识库规则最初直接用 `exists/in` 求值，`container.docker.storage_driver` 在未安装 Docker 时
   状态为 `NOT_PRESENT`，会得到 UNVERIFIED 并抬高结论风险。已改为：知识库规则遇到非 COLLECTED 状态时按 `missing_policy`
   处理（NOT_APPLICABLE/FAIL/UNVERIFIED），并补单测覆盖缺失与 NOT_PRESENT 两种情形。
2. **实机证据用错制品类型**：P8 证据里的制品是 Go 采集器 ELF（binary），不会触发 Docker 组合规则；已改为上传真实
   nginx docker-archive 制品取证，避免“规则存在但未被验证”。

## 2026-12-15 交付审计补充：CI/lint、常见问题、磁盘告警、容器检查

本轮按任务书逐项复核后发现并补齐 4 个此前证据不足的检查点：

1. **P1-01 CI/lint**：新增 `backend/pyproject.toml`（ruff E/F/W，忽略 E501；pytest 配置）、
   `scripts/ci/check.ps1`、`scripts/ci/check.sh`、`.github/workflows/ci.yml`（Python/Go/前端三作业 + PostgreSQL service）。
   本机实跑：ruff 0 问题、pytest 40 passed、collector 与 host-agent `go vet`+`go build`、前端 `vite build` 全部通过。
   清理 lint 暴露的问题：`security.py` 字符串注解未导入 `Fernet`（改为 TYPE_CHECKING）、
   多处未使用导入/变量、`runner.py` 中未被使用且会误建快照的 `_snapshot_of_sandbox` 死代码。
2. **P6-12 常见问题与修复方案**：新增 `knowledge_notes` 表（迁移 `d4e6f8a1b2c3`）、`/knowledge-notes` CRUD
   （标签精确检索、关键字全文检索、报告/部署运行关联、跨项目 404、审计）与工作台“常见问题”页。
   实机 8/8：关联真实报告 5（INCOMPLETE）创建记录、三类检索、更新后检索生效、审计含 `knowledge.create`；
   浏览器实测列表/新建/无错误横幅，截图 `p6-12-knowledge/ui-knowledge.jpg`。
3. **P7-04 磁盘告警**：`/metrics` 新增 `vvp_storage_low_space`、`vvp_storage_free_ratio`、
   `vvp_storage_alert_threshold_bytes`（`VVP_DISK_ALERT_FREE_BYTES`，默认 5GiB），低水位或读取失败写一次
   `storage.low_space` 告警日志；单测覆盖阈值切换（未知状态按告警处理）。
4. **P5-05 容器状态/重启次数**：新增 `container` 检查类型（running + `max_restarts`，容器名白名单防注入），
   单测 4 项；在新建干净 Guest 上真实 Docker Compose 部署 4/4 PASS
   （`container-vvp-web` running/restarts=0、端口、HTTP 200、镜像加载），证据 `p5-05-container/`。

> 说明：以上均为新增能力/证据，不改变既有结论；P8 验收索引为 14 PASS / 0 BLOCKED（AT-14 已补跑，见文末）。

### 审计续补（同日）

5. **P4-03 镜像导入与 backing chain**：导入阶段新增路径白名单（仅镜像目录文件名，拒绝绝对路径/`..`/URL，错误码 `INVALID_IMAGE_PATH`）；
   Host Agent 新增 `ValidateImageFile`：`Lstat` 拒绝符号链接/非普通文件，`qemu-img info` 解析 backing，越出镜像目录即拒绝。
   实机 7/7：非法路径 400、外部 backing 与 symlink 创建任务均 FAILED（错误可见）、Agent 重新构建部署后
   （sha256 `226af28d…`）正常创建/删除 Guest，排除“全部拒绝”假象。证据 `p4-03-image/`。
6. **P2-02 脱敏预览**：采集器新增 `--preview`，只打印事实键/状态/类型与 `sensitive_markers=0`，不输出事实值、不落盘；
   重新构建 amd64/arm64 二进制，实机 6/6 PASS（内核值未泄露、无敏感标记、普通采集仍 100 facts）。证据 `p2-02-preview/`。
   产物哈希已由 P7-08 重新盘点（12 文件 / 2,211,622,358B）。

## 2026-12-15 AT-14 干净 Guest 离线部署（PASS，25/25）

脚本：[scripts/p8/at14_clean_guest_deploy.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p8/at14_clean_guest_deploy.py)
证据：[artifacts/test-evidence/at14-clean-guest](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/at14-clean-guest)

- 命令：`cd backend; $env:PYTHONPATH="."; $env:AT14_WEB="1"; ..\.venv\Scripts\python.exe ..\scripts\p8\at14_clean_guest_deploy.py`
- 流程（全部真实执行，无 mock）：新建 KVM Guest（sandbox 117，Ubuntu 22.04.5、内核 5.15.0-208、无 Docker）→
  SFTP 上传 `artifacts/offline/platform-bundle.tar.gz` 与 `platform-images.tar` →
  解包到 `/opt/vvp-deploy`、安装 Docker 27.5.1 静态包与 compose 2.32.4 → 启动 dockerd →
  `docker load`（backend/postgres:16-alpine/nginx:1.27-alpine）→ 写入 `.env`(0600) → `docker compose config` →
  `up -d --no-build`（postgres→migrate→backend/worker→gateway 顺序由 depends_on 保证）→ 逐项验证 →
  备份/恢复 → 真实浏览器 Web E2E → 删除 Guest。
- 实测（25/25）：healthz `ok`、readyz `{"status":"ready"}`、`/api/openapi.json` 返回 3.1.0 文档、
  直连登录 220 字符 bearer、**经网关 `/api/v1/auth/login` 转发同样 200**、网关 8088 返回工作台 HTML、
  `/metrics` 输出 `vvp_*`、4 个容器 running 且 `RestartCount=0`、alembic `d4e6f8a1b2c3 (head)`、
  镜像内 `import jsonschema, yaml` 通过、`backup.sh`+`restore.sh` 真跑（恢复后 users=1，仅保留备份前的
  `at14-before-backup` 项目，备份后创建的 `at14-after-backup` 已回滚）、真实 Chromium 登录后进入工作台
  （侧边栏 10 个菜单、总览统计卡片与执行节点区块均出现，无控制台错误）、Guest 删除后 `state=DELETED`。
- 限制：Guest 仍是虚拟化实例（宿主为 WSL2 嵌套虚拟化的 lab-node 容器），不等同物理服务器；
  部署走离线镜像，未验证在线拉取；部署后立即删除，未做长期运行/重启恢复验证。
- 附加：把交付给运维的 [infra/host/offline-deploy.sh](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/infra/host/offline-deploy.sh)
  在同一 Guest 上又跑了一遍（复用已有镜像与 `.env`，Guest 无 curl 走 python3 探测回退），输出 `==> 部署完成`，
  之后 healthz 200、网关 200，证明该一键脚本与手工步骤一致且可幂等重跑（证据 `offline-deploy-script.txt`）。

### 本轮修复的真实缺陷（均影响 AT-14 能否成立）

1. **远程命令被外层 shell 提前展开**：经 `ssh sudo bash -lc "<cmd>"` 传参时，命令里的 `$(...)` 会被外层
   shell 先执行（`.env` 尚未创建就执行 `wc -l`），导致误报失败。已改为 `bash -s` 经 stdin 传脚本，
   彻底消除引号/变量展开问题，并新增 `env_secret_file` 检查（9 行、权限 600）。
2. **Guest 无 curl 时整项失效**：离线 Guest 不能 `apt install curl`，改为上传 `python3` 探测脚本
   （`http_probe.py`，支持 GET/POST 并打印 `STATUS=`），健康检查不再依赖 curl。
3. **compose 可能触发在线构建**：离线 bundle 不含 `backend/app` 构建上下文，`up` 若判定需要构建会失败；
   改为 `up -d --no-build`，确保只使用 `docker load` 导入的镜像。
4. **OpenAPI 路径写错**：平台把 OpenAPI 挂在 `/api/openapi.json`（`backend/app/main.py`），
   原脚本请求 `/openapi.json` 得到 404；已修正并复跑。
5. **`infra/host/offline-deploy.sh` 三个可用性缺陷**：默认 `VVP_API_BIND=127.0.0.1` 会让网关容器经
   `host.docker.internal` 回连失败（改为 0.0.0.0 并提示防火墙收敛）；`up -d` 可能触发无构建上下文的构建
   （改为 `--no-build`）；硬依赖 curl 在最小化主机/离线环境会失败（改为 curl→python3 探测回退）。
   修正后在 Guest 内实跑通过（`offline-deploy-script.txt`）。
6. **部署镜像缺运行时依赖**：compose 的 `dockerfile_inline` 手写 pip 清单漏了 `jsonschema`、`PyYAML`，
   容器内“导入客户报告/解析 docker-compose”才会 `ModuleNotFoundError`（本机开发环境装了依赖所以没暴露）。
   已改为 `pip install -r backend/requirements.txt`，并新增 `.dockerignore` 裁剪构建上下文；
   AT-14 增加 `image_runtime_deps` 检查（镜像内 `import jsonschema, yaml`）。
7. **网关 `/api/` 在 Linux 上 502（首次部署真实暴露）**：原配置用变量 `set $api_backend "host.docker.internal:8000"`，
   nginx 对变量型 `proxy_pass` 走 Docker 内嵌 DNS，而该名字只在 `/etc/hosts`（`extra_hosts`），DNS 不认；
   第一次改成静态 `proxy_pass http://backend:8000` 又引入新问题：静态上游只在启动时解析一次，
   backend 容器重建换 IP 后网关持续 502。最终改为**服务名 + resolver 的变量转发**
   （`set $api_backend "backend:8000"; proxy_pass http://$api_backend;`），并新增 `gateway_api_proxy`
   检查（经 8088 调登录接口必须 200），把这类问题纳入每次 AT-14。
8. **预览上游同样不可解析**：`VVP_PREVIEW_BACKEND_HOST=host.docker.internal` 给 nginx 变量转发用时
   Linux 解析失败。compose 网络改为固定网段 `${VVP_NET_SUBNET:-172.28.0.0/16}`，网关 IP 可预测，
   `offline-deploy.sh` 与 AT-14 自动填 `172.28.0.1` 字面量（无需 DNS），并在 `docs/DEPLOY.md` 写明原因。
9. **`backup.sh`/`restore.sh` 硬编码容器名/存储目录**：默认 `vvp-pg` 与 `/var/lib/vvp/storage`
   在 compose 部署（`vvp-postgres-1` + 命名卷）下直接失败。改为自动识别（`docker ps` 匹配
   `vvp-pg|vvp-postgres(-1)`，存储目录从 backend 容器挂载点反查），本机开发与 Compose 部署都能直接跑。
10. **契约/复现计划缺 JSON Schema 交付物**：新增 `schemas/deployment-contract.schema.json`、
    `schemas/reproduction-plan.schema.json`；创建/更新契约时用 `jsonschema` 校验（违反 422），
    并用真实发布契约与 `plan-v4.json` 做一致性测试（`backend/tests/test_contract_plan_schema.py`）。

## 2026-12-15 AT-14 第二宿主发行版：Ubuntu 24.04.5（PASS，25/25）

目的：证明同一套离线交付物与部署流程不依赖某个 Ubuntu 版本，可适配不同 Linux 宿主环境
（开发机为 Windows 11，目标为 Linux 服务器）。

脚本：[scripts/p8/at14_clean_guest_deploy.py](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/scripts/p8/at14_clean_guest_deploy.py)（新增 `AT14_EXPECT_OS` 参数，避免用 22.04 结论冒充其它发行版）
证据：[artifacts/test-evidence/at14-ubuntu2404](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/artifacts/test-evidence/at14-ubuntu2404)

镜像入库（P4-03 流程，真实实机验证后标记）：
- 登记 `os-image id=8`（`ubuntu-24.04-server-cloudimg-amd64.img`，621,284,352B，SHA-256 `04e8f246…5b6c94`），
  节点侧 `sha256sum` 与登记值一致（`node-image-sha256.txt`）。
- 入库前在节点实机跑 `guest_lifecycle.sh`：创建 19s 拿到 IP、30s SSH 可用、Guest 内运行 amd64 采集器
  98 facts（92 COLLECTED）、优雅关机/重启/删除全通过，证据 `image-verify/`。
- 之后才 `POST /projects/1/os-images/8/verify` 标记 verified，并建模板 `id=19`（2vCPU/2GiB/20GiB，隔离网络）。

实测（25/25，sandbox 116，Ubuntu 24.04.5 LTS / 内核 6.8.0-147-generic / Python 3.12.3 / 无 Docker）：
- Docker 27.5.1 + compose 2.32.4 静态安装、离线 `docker load` 三镜像、`.env` 0600、`compose config` 通过。
- healthz/readyz/OpenAPI/直连登录 200、**网关 `/api/` 转发 200**、网关页面 200、`/metrics` 输出 `vvp_*`。
- 4 个容器 running 且 `RestartCount=0`、alembic `d4e6f8a1b2c3 (head)`、镜像内 `jsonschema/PyYAML` 可导入。
- `offline-deploy.sh` 幂等重跑通过；`backup.sh` + `restore.sh` 真跑（恢复后仅保留备份前项目、healthz 200）。
- 真实 Chromium 经 SSH 隧道（127.0.0.1:18089）登录工作台：总览页、10 项侧边栏、统计卡片均正常，无控制台错误。
- Guest 删除后 `state=DELETED`；`acceptance_index.py` 的 AT-14 现在要求 **两个宿主发行版各 25/25 且 sandbox 不同**。

本轮无新增产品缺陷；不同发行版差异仅体现在镜像与内核（24.04 为 6.8 内核、Python 3.12），
交付物、compose、网关与备份脚本行为一致。

## 2026-12-15 AT-14 增补宿主重启恢复：修复服务器重启后平台不自启（PASS，25/25）

**发现的问题（真实缺陷）**：`infra/host/offline-deploy.sh` 与 AT-14 脚本都用 `nohup dockerd &` 启动 Docker，
既没有 systemd 单元也没有 `systemctl enable`；`sysctl -w net.ipv4.ip_forward=1` 同样只在本次开机生效。
这在本机演示无感，但**部署到 Linux 服务器后一旦重启**：dockerd 不会启动 → 4 个容器全停 → 平台不可用，
而 compose 里的 `restart: unless-stopped` 只有在 dockerd 运行时才生效。

**修复**：
- `infra/host/offline-deploy.sh`：写入 `/etc/systemd/system/docker.service`（Type=notify、Restart=always）
  并 `systemctl enable --now docker`；转发参数落盘 `/etc/sysctl.d/99-vvp-docker.conf`；
  仅当宿主无 systemd 时退化为后台进程，并在输出中明确提示“重启后需手工启动”。
- `scripts/p8/at14_clean_guest_deploy.py`：安装 Docker 改用同一 systemd 方案，新增检查
  `docker_service_enabled`（enabled+active）与 `host_reboot_recovery`（真 `systemctl reboot`）。
- `backend/tests/test_gateway_config.py::test_docker_autostart_after_reboot` 锁定上述不变量
  （systemd enable、sysctl 落盘、容器 restart 策略、AT-14 必须含重启检查），防止回退。

**实测（22.04 与 24.04 各一次，均 25/25）**：
- 重启前经 API 建项目 `at14-before-reboot`，重启后 `projects=2 keys=at14-before-backup,at14-before-reboot` 仍在（命名卷保留）。
- 重启后 `systemctl is-enabled docker`=enabled、`is-active`=active，4 个容器自动 running，healthz 200、网关 200，
  `alembic current` 仍为 `d4e6f8a1b2c3 (head)`；随后再跑真实浏览器登录工作台仍正常。
- 证据：`at14-clean-guest/`（sandbox 117）、`at14-ubuntu2404/`（sandbox 116）中的
  `docker-service.txt`、`reboot-before.txt`、`reboot-after.txt`、`reboot-compose-ps.json`、`reboot-docker-service.txt`。

边界：只做了一次重启恢复，尚未覆盖长期运行老化、异常掉电与 Docker 版本升级；这些仍需目标服务器复核。

## 2026-12-15 AT-14 增补端口可配置与日志轮转（25/25，两个发行版各一次）

目的：目标服务器上 8000/8088/55432 常被既有服务占用；长期运行还必须限制容器日志，否则 json-file 会写满磁盘。

新增检查（均在干净 Guest 内实测，非配置推断）：
- `alternate_ports`：`docker compose down` 后用 `VVP_API_PORT=18000 VVP_GATEWAY_PORT=9088 VVP_PG_PORT=55433`
  重新 `up -d --no-build`，实测 `/healthz`、`/readyz`、网关页面、**网关 `/api/` 登录（后端反代）**全部 200，
  `compose port postgres 5432`=127.0.0.1:55433；随后 `down` + 默认端口 `up` 还原，默认端口健康检查仍 200。
  证据 `alt-ports.txt`。
- `container_log_rotation`：`docker inspect` 实测 4 个常驻容器 `LogConfig` 均为
  `map[max-file:5 max-size:50m]`（compose `x-vvp-logging` 生效），证据 `container-log-config.txt`。

实测结果：Ubuntu 22.04.5（sandbox 117）与 Ubuntu 24.04.5（sandbox 116）均 **25/25 PASS**，
重启恢复与真实浏览器登录在其后复跑仍通过。`acceptance_index.py` 已把这 25 项（含上述两项）设为 AT-14 硬门槛。

## 2026-12-15 Host Agent 安装脚本：修复“真实主机必失败”的校验缺陷（PASS，24/24）

**发现的问题（真实缺陷）**：`infra/host/install-agent.sh` 用
`"$BINARY" --help | grep -q 'VVP_AGENT_SOCKET'` 判断二进制是否正确，但 Go `flag` 的 Usage 只打印
flag 名与默认值（`-socket`、`-token-file`…），**从不打印环境变量名**，因此该判据在任何真实 Linux 主机上
都会失败并 `die`——即“交付给运维的 Agent 安装脚本”此前根本装不上。

**修复**：
1. 校验改为 Agent 独有的 `-token-file` 与 `-socket` flag（`VVP_AGENT_SOCKET` 仅作旧版本兼容分支）。
2. 服务未 active 时区分原因：若 `/dev/kvm` 不存在或 `ConditionResult=no`，明确输出“本机缺少 /dev/kvm，
   Agent 需要 KVM 才能创建沙箱”，并给出诊断命令；不再让运维只看到 `inactive`。
3. `backend/tests/test_gateway_config.py::test_install_agent_validates_binary_by_flag_usage` 锁定这两点，防回退。

**实测（干净 Ubuntu 24.04.5 Guest，sandbox 123，证据 `at14-agent-install/`）**：
- 安装脚本走完 0~5 步：sha256 校验二进制（`226af28d…`）、`/usr/local/bin/vvp-host-agent` 0755、
  `/etc/vvp` 0700、`agent.token` 0600、单元与 TCP drop-in 写入、`systemctl enable` = enabled。
- guest 无 `/dev/kvm`：单元 `ConditionPathExists` 按设计不启动，脚本输出明确的缺 KVM 原因（`agent-install.txt`）。
- 该目录同时复跑离线部署全链路（24 项）：`offline_deploy_script`、备份恢复、日志轮转、宿主重启恢复均 PASS。
- Agent 运行态（Socket 0660、TCP `/v1/ping` 带 Bearer 200/匿名 401、真实建域/SSH/采集）由 `p7-02-isolation/`
  的 49 项检查覆盖（真实 KVM 环境），本条不重复计入 AT-14 门禁。

边界：Guest 内无 KVM，因此“安装后服务 active + ping”只能在具备 `/dev/kvm` 的节点复核；
目标 Linux 服务器安装时请先按 `docs/DEPLOY.md` 第 6 节确认 `/dev/kvm`。

## 2026-12-15 需求→证据完整性审计（PASS）

**审计方法（不依赖记忆，逐项对磁盘取证）**：
1. 任务书 68 个任务项（P0-01…P7-08）逐条在 `PROGRESS.md` 中匹配状态行：68/68 有 PASS 行，无遗漏。
2. 抽取 `PROGRESS/TEST_EVIDENCE/FINAL_DELIVERY/SUPPORT_MATRIX` 中所有反引号路径引用（227 处）逐一 `Path.exists()`：227/227 存在。
3. 重跑 `scripts/p8/acceptance_index.py`：AT-01~AT-14 断言全部成立，14/14 PASS、0 BLOCKED；索引内 79 个证据文件全部存在。
4. 以 `app.openapi()` 导出 108 条路由，与任务书 13.1 最小 API 目录逐条比对：全部覆盖（含 SSE `/jobs/{id}/stream`、终端 WebSocket 会话、预览授权、报告下载、节点/资源/审计）。
5. 扫描 `backend/app` 与 `frontend/src` 的 TODO/mock/空实现标记：仅 `execution/adapters.py` 的抽象基类 `raise NotImplementedError`（Docker/Native 均已实现），无模拟接口。

**审计修正（只修正表述与校验，不放宽任何口径）**：
1. `TEST_EVIDENCE.md` 原把修复前失败留存 `p5-deployment-2/`（`passed=false`，4 次部署 FAILED、报告 500）与通过证据并列；
   现明确标注为失败留存，PASS 证据只指向 `p5-deployment/`（9/9）。
2. `p7-02-isolation` 项数在 `FINAL_DELIVERY.md`、`TEST_EVIDENCE.md`、`PROGRESS.md` 三处误写 94（实为 49/49，94 属于 `p7-01-security`），已更正。
3. `SUPPORT_MATRIX.md` 第 8 行“同 #7 全部 21 项”与沙箱 id（112/110）过期，更正为 25 项、116/117；补充 Agent 安装附证（24/24）与运行态归属。
4. `acceptance_index.py` 增加 `evidence_integrity`：逐条校验证据清单路径必须存在（此前只校验部分扩展名，且允许 `#锚点`/目录混入）；
   同时把 AT-07 的 `#check_runs` 锚点与 AT-13 的目录引用改为真实文件（`p0-06-isolation/{b-to-a,a-to-host-mgmt,a-egress-internet,iptables-rules}.txt`）。
5. `FINAL_DELIVERY.md` 第 4 节为 5 项阻塞逐条补“解除条件”，并记录本次审计结论与修正。

**回归**：改动后完整复跑 `scripts/ci/check.ps1` → ruff `All checks passed`、pytest `51 passed`、
collector/host-agent `go vet`+`go build`、`vite build`，末行 `ALL CHECKS PASSED`（证据 `p1-01-ci/result.json`，含 `ran_at`）。

## 2026-12-15 平台级 ARM64 TCG 沙箱：隔离与资源（AT-05 补充 / P0-06 第二句，PASS）

**为什么做**：审计发现 P0-06 的“TCG 外层隔离与资源限制单独证明”与 P7-02 的 TCG 条款只有
P0 阶段手工 virsh 证据，**平台 API/Agent 链路未被真实跑通**。本轮按真实链路补齐并发现问题。

脚本：`scripts/p4/arm64_tcg_isolation_evidence.py`
证据：`artifacts/test-evidence/p4-tcg-arm64/`（result.json **19/19 PASS**，sandbox 137，KVM 对端 136）

实测链路：
1. 登记 arm64 云镜像（`aarch64` / `boot_mode=uefi` / `machine=virt` / 真实 SHA-256 `da58081e…`）→ 未验证时创建沙箱 **409 `IMAGE_NOT_VERIFIED`**；
2. 依据 P0-04 实机启动/SSH/采集证据标记 verified → `tcg` 模板（2vCPU/2048MiB/20GiB）→ `POST /sandboxes` **202 + Job** → `SUCCEEDED`、`state=RUNNING`、`backend=tcg`、IP `10.200.3.46`（TCG 建域约 3 分钟）；
3. libvirt 侧：`arch='aarch64' machine='virt-6.2'`、`qemu-system-aarch64`、`<vcpu>2</vcpu>`、`<memory>2097152KiB`、独立网络 `vvpnet3`、**无 `<filesystem>`/virtiofs/9p**；
4. Guest 内（终端 WebSocket → 真实 SSH）：`uname -m=aarch64`、`/dev/kvm` 不存在、`/proc/mounts` 无宿主挂载；
5. 隔离（真实 TCP 连接）：`8.8.8.8:443` 阻断、宿主管理端口 `192.168.122.1:22200` 阻断、跨 Guest（同期 KVM `10.200.2.135:22`）阻断；
6. 删除两个沙箱：`state=DELETED / cleanup=DONE`，`virsh list` 无残留域。

**本轮修复的真实缺陷（均为平台级 TCG 链路上的真实失败，已加回归测试）**：
1. **ARM64 准入 arch 比较错误**：`service._validate` 把 `image.arch`（`aarch64`）直接与
   `caps.tcg_arches`（`arm64`）比较，合法 arm64 镜像会被误判 `TCG_UNSUPPORTED_ARCH`；
   改为 `normalize_arch` 双侧归一（`backend/app/sandbox/service.py`）。
2. **CPU 模式不符合 Agent 约束**：后端默认发送 `cpu.mode=baseline`（x86 基线），Agent 对 arm64 只接受
   `model`，导致 `POST /v1/domains` 400。改为 arm64 强制 `mode=model`（未指定则 Agent 取默认 `cortex-a72`），
   x86 行为不变（`backend/app/sandbox/backend.py`）。
3. **Agent 建域请求超时过短**：`agent_timeout_seconds=30s`，而 TCG 建域需等 Guest DHCP（实测约 150s），
   客户端先超时 → Job 重试 → 撞 `DOMAIN_EXISTS` 后任务永久失败（首次错误被覆盖）。
   新增 `VVP_AGENT_CREATE_TIMEOUT_SECONDS`（默认 1800s）用于 `create_domain`；并在 `DOMAIN_EXISTS` 时
   以真实域状态接管（`inspect`）而不是重复创建。
4. **创建失败的资源预留泄漏**：`_fail_sandbox` 只置 `ERROR`，预留永久占用配额；累计 3 次负向用例后
   节点报 `CAPACITY_EXCEEDED`（真实发生，遗留预留 6vCPU）。改为置 `cleanup_status=PENDING`，
   Reaper 纳入 `ERROR+PENDING/FAILED` 并释放预留；另补齐 `job.error` 结构化日志便于定位首次错误。
5. **脚本侧终端会话复用错误**：终端 WS 会话一次性，复用被拒 403；证据脚本改为每条命令新建会话。

**回归**：新增 6 项单元测试（`tests/test_sandbox_backend.py`、`tests/test_sandbox_cleanup.py`）；完整复跑
`scripts/ci/check.ps1` → ruff 0、pytest **57 passed**、go vet/build、vite build，`ALL CHECKS PASSED`（`p1-01-ci/`）；
验收索引复跑 **14/14 PASS**（AT-05 现要求平台级 TCG 19/19 + 证据文件存在），`evidence_integrity.missing=[]`。

## 2026-12-15 Linux 侧测试一致性（PASS）

开发机为 Windows、交付目标为 Linux 服务器。为排除“只在开发机可复现”，新增
`scripts/ci/linux_check.py`：把仓库只读挂载进交付镜像
`vvp/platform-backend:1.0.0`（Python 3.12.16），对 PostgreSQL 16 `vvp_test` 库运行同一套测试与 lint。

- 结果：pytest **60 passed**（8.57s）、ruff 0.8.4 `All checks passed`；内核 `6.6.87.2-microsoft-standard-WSL2`。
- 证据：`artifacts/test-evidence/linux-ci-parity/{result.json,env.txt,pytest.log,ruff.log}`（含原始日志与镜像/内核/Python 版本）。
- 边界：镜像不含 Go/Node；Go 二进制由 `scripts/ci/check.ps1` 以 `GOOS=linux` 交叉编译，前端构建与平台无关；
  生产部署的 Linux 实机验证仍以 AT-14 两个发行版为准。

## 2026-12-15 Worker 周期回收（P4-10 补充，PASS）

**背景**：创建失败/清理失败的沙箱此前只有人工 `/system/reap` 入口；上一轮真实复现了后果——3 次负向用例遗留
6vCPU 预留，节点直接报 `CAPACITY_EXCEEDED`。长期运行的 Linux 服务器不能依赖人工触发。

**实现**：
- Worker 每 `VVP_REAP_INTERVAL_SECONDS`（默认 300s）执行一次 `run_reaper_once`；
- 用 `pg_try_advisory_lock(873202501)` 保证多 Worker 同时只有一个执行回收，另一个直接跳过；
- `_fail_sandbox` 置 `cleanup_status=PENDING` → 回收器删除域/网络/overlay，释放预留，置 `DELETED/DONE`；
- 日志输出 `worker.reaped count=N sandbox_ids=[...]`（格式器只透出固定字段，明细放 message 便于检索）。

**实机证据** `artifacts/test-evidence/p4-reaper-auto/`（6/6 PASS）：
真实库写入 `ERROR+PENDING` 沙箱与 1vCPU 预留 → 以 `VVP_REAP_INTERVAL_SECONDS=1` 启动单轮 Worker
（`python -m app.worker reaper-evidence --once`）→ `seed.json`/`worker.log`/`after.json` 记录：
沙箱 `DELETED`、`cleanup=DONE`、预留 `RELEASED`、节点已用配额回落到 0。

**回归**：`tests/test_sandbox_cleanup.py` 两项（`reap_expired` + `run_reaper_once` 幂等）；pytest **60 passed**，
Linux 容器同套 **60 passed**、ruff 通过。

## 2026-12-15 平台级 TCG 生命周期 start/stop/reset（P4-05 补充 / AT-05，PASS）

**为什么做**：`p4-tcg-arm64/` 只证明“创建 → 运行 → 删除”一次通过，任务书 AT-05 还要求 Guest 全生命周期可用；
而上一轮只修了 `create` 的超时，`start`/`reset` 仍走默认 30s，TCG 下必然超时。

**真实失败**：沙箱 142 创建成功后执行 `start`，Agent 在等 Guest 拿 IP（上限 240s），平台侧 30s 即超时并重试，
最终任务失败——与 `create` 同一根因（客户端超时短于 Agent 长操作）。

**修复**：`AgentClient.start_domain/reset_domain` 接受 `timeout`，`LibvirtBackend` 统一使用
`agent_create_timeout_seconds`（默认 1800s）；`create` 的 `DOMAIN_EXISTS` 幂等接管保留。

**实机证据** `artifacts/test-evidence/p4-tcg-lifecycle/`（**7/7 PASS**，sandbox 142，模板 id=20）：
- 创建：15:26:43 Job 327 `SUCCEEDED`（169.5s），`RUNNING`；
- `stop`：64.4s → `SHUTOFF`；
- `start`：**185.0s** → `RUNNING`（远超旧 30s 上限，证明长超时生效）；
- `reset`：**128.8s** → `RUNNING`（同样超过旧 30s）；
- 删除：1.6s → `DELETED`，`cleanup=DONE`。
- 逐阶段原始时间线/接口响应：`timeline.log`、`create/stop/start/reset/delete.json`、`result.json`。

**回归**：`tests/test_sandbox_backend.py` 覆盖 start/reset 长超时（共 6 项），CI 与 Linux 容器均已复跑。

## 2026-12-15 升级/回滚演练（P7-07 补充 / DEPLOY 清单，PASS）

**为什么做**：`DEPLOY.md` 部署验收清单最后一项“升级与回滚各演练一次”此前未执行；P7-07 只有
`pg_dump/pg_restore` 与 alembic 往返，没有验证升级编排（暂停 Worker、迁移前置、镜像切换、回滚数据一致）。

**脚本**：`scripts/p7/upgrade_rollback_evidence.py`（可移植到目标 Linux 主机）——在独立 Compose 栈
（project `vvpup`，API 18000 / 网关 18088 / PG 55434，临时卷）上执行：基线部署 → 创建标记项目 →
`pg_dump -Fc` → `stop worker` 并确认 RUNNING/CLAIMED=0 → `docker tag` 1.0.1 → `up -d --no-build`
（migrate + 替换）→ 健康/数据/head/写入/Worker 恢复检查 → 停服、恢复备份、回退 1.0.0 →
健康/数据/版本检查 → `down -v` 清理。

**证据** `artifacts/test-evidence/p7-07-upgrade-rollback/`（**14/14 PASS**）：
备份 136787B/360 项；升级 21.0s，head `d4e6f8a1b2c3` 与升级前数据保持、升级后可写入、Worker 恢复；
回滚 36.9s，升级后创建的项目消失、升级前项目仍在、alembic 与升级前一致；演练栈容器全部清理。

**边界（不夸大）**：本次为同一镜像内容的 tag 切换，数据库 head 不变，验证的是升级编排与回滚机制，
不代表新版本业务代码/新迁移的兼容性；目标物理 Linux 服务器须用真实新版本镜像重跑本脚本并附 ≥24h 观测。

## 2026-12-15 一次性 Worker 心跳注销 + 稳定性观测（P7-05 补充，PASS）

**真实缺陷**：`python -m app.worker <id> --once`（回收取证脚本）退出后，`worker_heartbeats` 行永久保留，
`/metrics` 持续输出 `vvp_worker_up{worker_id="reaper-evidence"} 0` 与不断增长的 heartbeat age，
监控会把一个早已退出的取证 Worker 误报为掉线。修复：`run_worker` 在 `once=True` 退出时调用
`deregister_worker` 删除心跳（`backend/app/worker.py`），单测 `test_once_worker_deregisters_heartbeat`
锁定；实机运行 `soak-once-check --once` 后 `/metrics` 不再出现该 id，并清理了历史残留行。

**稳定性观测脚本**：`scripts/p7/soak_evidence.py`——按间隔只读采样 `/healthz`、`/readyz`、
`/projects`、`/execution-nodes`、`/metrics` 与 `docker inspect` 重启次数，检查队列/DB 池/存储/
Worker 心跳/延迟/重启，输出 `samples.jsonl`、`result.json`、`timeline.log`；目标 Linux 服务器
可直接用 `VVP_SOAK_SECONDS=86400` 执行 ≥24h 观测。

**本机证据** `artifacts/test-evidence/p7-soak/`（**8/8 PASS**）：37 样本 / 9.5 分钟，全部
healthz+readyz+projects+execution-nodes=200，延迟 p95 107.3ms、最大 111.4ms，队列 0，DB 池
checked_out 0，存储 free_ratio 0.2537、无低水位，worker-a/worker-b 心跳新鲜，`vvp-pg`/`vvp-workbench`/
`vvp-lab-node` 重启次数均为 0。

**边界**：本机是 9.5 分钟短时基线，不等于 24h 结论；目标服务器仍需跑满 24h 并留存同一格式证据。



# V3 测试证据与复现说明

证据目录：`artifacts/v3/evidence/`（本地保留、`.gitignore` 忽略，不提交截图/数据库/凭据）。
复现脚本：`scripts/v3/browser_*.py`（公开脱敏浏览器流程：`browser_directory_import.py` 对应 E03、`browser_large_native.py` 对应 E13 1GiB/5GiB、`browser_health_wait.py` 对应 E16 慢启动、`browser_second_environment.py` 对应 E19 WSL 第二环境，另有 docker/native/manual/authenticated 第一轮脚本）、`scripts/v3/build_fixtures.py`（构建样例交付，支持 `--with-large` / `--native-large`）、`scripts/v3/acceptance_index.py`（验收汇总）。本地中间取证脚本在 `artifacts/v3/r2_*.py`（gitignore），密码/密钥来自本地忽略文件 `artifacts/v3/stack.env`（脚本通过 `VVP_V3_ADMIN_PASSWORD` 等环境变量读取），不入库。

## 1. 静态与自动化测试（最近一次全量）

| 检查 | 命令（工作目录） | 结果 |
|---|---|---|
| 后端全量测试 | `cd backend && PYTHONPATH=. VVP_TEST_DATABASE_URL=<test pg> python -m pytest -q` | **124 passed**（基线 104；`tests/test_workbench_v3.py` 20 项：草稿乐观锁/跨项目、交付包冻结/修订/同 basename 不同目录/冲突/跨项目、归档穿越/链接/特殊文件拒绝、预检就绪/候选规则/阻断缺资产与架构不符/缺事实与镜像、一次确认幂等与并发锁、已发布配方复用不新建版本、手动无配方编排、独立源 Host 授权/撤销/成员角色移除拒绝、分层探测、HTTP/SSH/中继错误分层、工作台聚合、TTL 保护与显式续期、慢启动健康等待与观察窗口、上传存储 ENOSPC 映射 507、沙箱撤销同步端点状态、Guest 文件路径策略拒绝越界/敏感路径） |
| 后端 Lint | `python -m ruff check --config backend/pyproject.toml backend/app backend/tests scripts` | All checks passed |
| 前端类型检查/构建 | `cd frontend && npm run typecheck && npm run build` | 通过，`dist` 正常产出 |
| 迁移升级/降级/再升级 | 历史 `vvplocal` 库副本 `vvp_v3_upgrade`：`alembic upgrade head` → `downgrade -1` → `upgrade head` | 升级新增表/列、旧 23 份报告与 92 个任务保留；降级移除新增对象且旧数据不变；再升级成功；临时库已删除 |
| 验收索引 | `python scripts/v3/acceptance_index.py` | PASS 26 / IN_PROGRESS 0 / BLOCKED 4，退出码 2（不隐藏 BLOCKED 项）；G1 PASS / G2 IN_PROGRESS（仅 E25 真人试用）/ G3 BLOCKED |
| 依赖漏洞扫描 | 前端 `npm audit --omit=dev --json`；后端 `pip-audit -r requirements.txt/-build/-dev --format json`（工具安装在 gitignore 的 `artifacts/v3/tools/pip-audit`） | 前端生产依赖 31 项 0 漏洞；后端三套 requirements 均 No known vulnerabilities found；证据 `npm_audit.json`、`pip_audit*.json` |

## 2. 真实运行环境（隔离栈）

- 隔离 Compose 项目 `vvpv3`：工作台 `http://127.0.0.1:18288`，路径预览 18289，独立应用访问 18290（`VVP_APP_ACCESS_DOMAIN=verify-apps.localhost`），PostgreSQL 55442，挂接既有执行节点网络 `vvp-local-lab`。
- 执行节点 `lab-node-v3` → `tcp://vvp-lab:22200`（真实 `libvirtd`/KVM，`kvm=true`，`relay_host=vvp-lab`，`max_memory_mb=8192`、`max_vcpu=8`、`max_domains=6`）。
- 系统镜像 `ubuntu-22.04-amd64-v3`：真实经 `image.validate` 启动验证（sha256 `3b788f8261b332ecda073aae2d3eed458b54a824479c045a4902bc4861932143`）。
- 模板：`ubuntu-22.04-kvm-2c4g`（id=2，2 vCPU/4096 MiB/30 GiB/isolated）；`ubuntu-22.04-kvm-1c2g`（id=7，1 vCPU/2048 MiB/20 GiB，E24）。
- 客户环境样例：平台采集器从上述模板干净 Guest 收集的真实报告建模（`fixtures/v3/environment/customer-a-ubuntu2204-docker.json`，期望 Ubuntu 22.04 + Docker 24.0.7）。真实 Guest 无预装 Docker，由 Worker 离线资产安装 27.5.1，复现结论如实为 `DEGRADED`。

## 3. 第一轮真实 KVM 垂直切片（保留）

- Docker 小样任务 #4：`delivery-v2.1` 11 文件 610,533,060 字节(0.57GiB)，web/api/db 三容器真实运行，PostgreSQL 仅私网可达；独立源登录/记录/刷新/注销 401；签验报告 v1 `CONDITIONAL`（SHA 与归档一致）；证据 `08-workspace.json`、`12-app-authenticated.png`、`v3-report-v1.html`。
- 原生小样任务 #7：5 文件 14,026 字节，install.sh(root)+systemd 服务，检查 4/4 PASS；证据 `24-native-workspace.json`、`26-native-app.png`。
- 手动探索任务 #12：交付文件预传输 + 真实 PTY 安装 + 复检 `VERIFIED` + 转 draft 配方 #4；证据 `manual_result.json`、`33-manual-terminal.png`、`35-manual-converted.png`。
- 负向：复现门禁 `UNVERIFIED` 阻断样本、容量拒绝样本（2×4GiB 后第 3 台）、连续打开 relay 耗尽修复（ADR-004）、手工会话文件预传输修复（ADR-005）。

## 4. 第二轮真实证据（大包、三模式、失败、生命周期、并发）

### 4.1 工作台与首次导入（E01/E02/E03/E05）
- E01：空项目工作台未就绪（缺失 已实测系统镜像/环境模板、责任 平台管理员、前往系统管理）→ 项目内登记真实镜像 probe + 模板 → 点击刷新（window 标记保留，无整页刷新）变为平台已就绪并可新建。截图 `40-e01-empty-workbench.png`、`41-e01-ready-without-reload.png`。
- E02：工具栏从历史任务 #7 复验，3 次主动作，自动预检 `reuse_recipe=3`，56.3s SUCCEEDED，步骤未重生成配方；`r2_batch1.json`、`43-e02-reverify-prefilled.png`、`44-e02-workspace.json`。
- E03：新建页就地导入报告 + 目录选择 `delivery-v2.1`（11 文件相对路径/类型自动推断）→ 上传解析 → Compose 自动提示 `delivery-v2.1/compose.yaml` 与 `.env.example` → 预检 ready → 一次确认；**7 主动作/3 输入面板**，真实部署 85.3s SUCCEEDED，3/3 检查 PASS，8080 REACHABLE。`r2_e03.json`、`71`–`75` 截图/预检/工作区。
- E05：真实新建页加载 aarch64 客户画像 + x86_64 Docker 交付，预检阻断 `arch_mismatch` 等；`42-e05-arch-mismatch.png`、`42-e05-preflight.json`。

### 4.2 1GiB/5GiB 有效大包与真实上传（E07/E04/E11/E13）
- Docker 1GiB 上传（task #27，bundle #12）：12 文件 1,113,878,168 字节(1.037GiB)，18.3s，Chromium JS 堆峰值 9,888,619 字节（9.4 MiB / 9.89 MB），逐文件 SHA 与本地 manifest 一致；`r2_upload_1g.json`。
- Docker 5GiB（task #28，bundle #13）：16 文件 5,979,270,808 字节(5.569GiB)，上传 90.5s；后台编排 140.4s（deployment 12：13:49:17→13:50:47 UTC 约 90s）；5×1GiB 资料库文件传输每片约 9.3–12.5s；`r2_large_5g.json`、`r2_large_5g_metrics.jsonl`、`61`/`62`/`63`/`64` 截图与 `62-e11-5g-report.html`。
  - Guest 内应用 `/api/dataset` 返回 5 文件 5,368,709,120 字节与合并 SHA；独立源登录、记录写入、刷新读回、根路径/深路径、第二浏览器上下文读回、注销 401；签验后报告 v1 `CONDITIONAL`（20,939 字节，SHA-256 `401fcffeda83a5d36011b951ec551a7f8e2ca69a2426ad266e4e698a75d5c673`，与归档一致）。
  - 资源峰值：backend 3.98GB、worker 2.28GB、PG 104MB、gateway 24MB、存储 10.76GB、宿主 D 盘剩余最低 183.1GB。
- 原生 1GiB（task #51，bundle #18）：6 文件 1,073,757,677 字节；上传 16.1s、JS 堆峰值 10.2 MiB（10.7 MB）；部署 65.6s（1GiB SFTP 8.78s + 安装 1.58s）；应用页面资料库 `1 个文件 · 1.000 GiB`，合并 SHA-256 与宿主计算一致；记录/刷新/注销 401。
- 原生 5GiB（task #52，bundle #19）：10 文件 5,368,724,973 字节；上传 72.5s、JS 堆峰值 11.6 MiB（12.2 MB）；部署 110.9s（5×1GiB 传输约 7.8–11.3s/文件，安装 1.49s）；Guest `du -sh /opt/vvp-app = 5.1G`、systemd active；应用页面 `5 个文件 · 5.000 GiB`，合并 SHA-256 与宿主一致；记录/刷新/注销 401。证据 `r2_native_1g.json`、`r2_native_5g.json`、`r2_native_5g_workspace.json`、`70-e13-*` 截图。
  - 脚本参数/相对 cwd/身份在步骤命令与日志验证：`cd /opt/vvp-app/config && bash /opt/vvp-app/install.sh --non-interactive`，日志 `install.sh args: --non-interactive ; BASE_DIR=/opt/vvp-app`。
  - 原生 5GiB 运行 Worker 内存峰值约 4.78GB（流式传输/校验下的真实峰值）。
- E04（task #61）：`delivery-v2.1-1g` 的 480MiB 文件，60 个 8MiB 分片，上传到 10% 时已确认 6 片后关页；清除 token 重新登录后恢复同草稿/会话，仅 PUT 54 片（跳过 6 片），最终制品 SHA-256 与完整文件一致；多标签项目 1/项目 2 草稿互不污染。`r2_e04.json`、`66`/`67` 截图。

### 4.3 自管 Docker 脚本、手动重放、失败与慢启动（E12/E14/E15/E16）
- E12（task #21）：`delivery-docker-script` 由 install.sh 自己 `docker load` 3 镜像并 `docker compose up`；平台步骤仅 `docker-presence(WARNING)`→`install-docker-runtime`→`verify-docker`→脚本；`platform_load_or_compose_steps=[]`；业务登录/记录成功。`r2_docker_script.json`、`53`–`55` 截图。
- E14（task #19）：配方 #4（由手工探索转换，`install_strategy=commands`，步骤“安装原生样例服务”）发布后，预检 `reuse_recipe=4`、`checks_source=recipe`；干净 Guest 重放 56.5s SUCCEEDED，步骤不生成新配方，真实登录/写入成功。`r2_manual_replay.json`、`50`–`52` 截图。
- E15：
  - 缺依赖/非 0：task #23 `fail-exit.sh` → 步骤 FAILED/exit 42，日志含 `缺少依赖 python3-extra`、修复提示，checks SKIPPED、沙箱 RUNNING；
  - 超时：task #26 `fail-timeout.sh`（2s）→ FAILED/exit 124，stderr `执行超时：超过 2s，已停止并复核执行单元…`；
  - 端口冲突/配置缺失：task #64 `port-conflict.sh` → OSError `[Errno 98] Address already in use` / exit 1；task #65 `missing-config.sh` → `install: cannot stat ... config/app.yaml: No such file or directory` / exit 1；均保留现场（RUNNING）、页面“步骤失败”。
  - 证据 `r2_native_fail.json`、`r2_e15_more.json`、`56`/`58`/`78` 截图。
- E16：
  - 慢启动 task #56 `slow-start.sh`：systemd 立即 active、8081 延迟 8s；自动检查在 60s 总时限内重试：端口/HTTP 各 4 次尝试、等待 9.82s 就绪，随后 5s 观察复查保持 PASS；`automatic-checks` 步骤 15.21s；打开应用返回 `slow-start-ready`。证据 `r2_e16_slow.json`、`76`/`77` 截图。
  - 停止/恢复重查任务 #18：停止服务 → 重跑检查 CHECKS_FAILED（端口/HTTP/systemd 3 项 FAIL，步骤仍 10 步不重装）→ 恢复服务 → 重跑检查 SUCCEEDED；`r2_batch2.json`、`45`/`46` 证据。

### 4.4 独立源应用访问、生命周期、幂等与并发（E17/E18/E20/E21/E22/E23/E24）
- E18（task #29 小样）：更新样例 web nginx 配置（`client_max_body_size 256m`、Upgrade map、`proxy_buffering off`）后，独立源 120MiB 附件上传 1.36s 并下载 SHA 一致；SSE `/api/events` 3 事件；WebSocket `/api/ws` 收到 hello 与 `echo:hello-ws`；深路径正常。`r2_small_e18.json`、`65-e18-app-features.png`。
- E20（任务 #18 沙箱 #10 与单元）：成员移除旧链 403/重签 404；轮换旧 403/新 200；撤销 403；60s 过期 403/重签 200；停止后旧链 403/重签 409；清理 DELETED；独立源与路径令牌不互通、错误 Host 403、控制面无 Cookie 由单元/浏览器覆盖。`r2_batch2.json`。
- E21（任务 #18/#28）：停止服务生成报告 v5 FAILED、未签验生成 v6 INCOMPLETE、历史 v1–v6 可查；任务 #28 报告 v1 CONDITIONAL 下载 SHA 与归档一致。`r2_batch2.json`、`r2_large_5g.json`、`62-e11-5g-report.html`。
- E22（task #35）：并发同 request_key 两次 200（duplicate [false,true] 同 attempt/job）；不同 key 409 ATTEMPT_RUNNING；停 Worker 65s 重启后 job NEEDS_MANUAL_RECOVERY/LEASE_EXPIRED；resume job 终止于 DEPLOYMENT_RECOVERY_REQUIRED，deploy 阶段 NEEDS_MANUAL_RECOVERY，沙箱/部署 ID 不变、步骤未重放、域保持 1；清理后域 0。`r2_e22.json`、`68-e22-workspace-after.json`。
- E23：active_work 自动延长 `expires_at` +1h（reap job 91，reason=active_work）；pending_acceptance +24h（沙箱 #32，reason=pending_acceptance）；显式续期 12h（`detail.ttl_last_extend.hours=12`，UI 按钮）；签验后 task #49 到期被 reap 真实 DELETED 且 domains 为空。`r2_e23.json`、`69-e23-extended.png`。
- E24：
  - 4 台 1c2g Guest（模板 #7，同复用配方 #3/原生小样 bundle #7）峰值域 4、223.4s 全部 SUCCEEDED；第 5 台 2c4g 被节点内存上限拒绝 `CAPACITY_EXCEEDED`（无第 5 域）；清理 active 0/domains 0；`r2_e24.json`。
  - 混合大包：task #59（Docker 5GiB，bundle #13，recipe #11）与 task #60（原生 5GiB，bundle #19，recipe #20）两台 2c4g Guest 并存，峰值域 2，244s 均 SUCCEEDED、检查全部 PASS、端点 8080/8081 REACHABLE；Guest 占用 5.6G+1.3G 与 5.1G；Worker 峰值内存 4.14GB、宿主 D 盘剩余最低 179.7GB、存储 20.55GB；项目 2 任务 #34 保持可读；清理 active_remaining 0/domains 0。`r2_e24_mixed.json`、`r2_e24_mixed_metrics.jsonl`。
  - 说明：当前单 Worker 顺序执行编排作业，4/2 台 Guest 并存期间安装并非同时段并行；已如实记入 SUPPORT_MATRIX 限制。

### 4.5 空间不足分层诊断与大包传输取消（E09/E10）
- E09（task #72，bundle #19/recipe #20）：沙箱 #50 创建后立即在 Guest 内 `fallocate` 填充根盘至 100%（剩余 179MB / 29GB），5GiB 原生交付传输到 `data/library/part-001.bin`(1GiB) 时在写入前被 `publish_file` 的 Guest 剩余空间检查明确拒绝：失败步骤 `transfer-data/library/part-001.bin` FAILED / exit 1，stderr `INSUFFICIENT_GUEST_SPACE · Guest 文件系统空间不足或无法确认`；部署运行 `FAILED`、阶段 deploy FAILED / checks SKIPPED / endpoints SKIPPED；Guest 内无 `.vvp-transfer-*`、无 part-001 半成品，已传小文件保留，沙箱保持 RUNNING 供核对；随后删除沙箱 DELETED、domains=0。归档越界/链接/设备拒绝由单元覆盖，上传存储 ENOSPC 映射 507 `UPLOAD_STORAGE_FULL` 由新增单元覆盖。证据 `r3_e09_enospc.json`、`r3_e09_disk.log`、`r3_e09_workspace.json`。
- E10（task #70，bundle #19/recipe #20）：控制面容器内单个 SSH 连接高频观察 Guest `.vvp-transfer-*`，当临时文件达到 69,959,680 字节时调用 `POST /jobs/{id}/cancel`；job 变 `CANCELLED`，部署运行 #40 `CANCELLED`，阶段 deploy/checks/endpoints 均 `CANCELLED` 并给出“新建尝试重新执行；当前验证环境保留供核对”提示；Guest `/opt/vvp-app` 仅剩已完成小文件（README/app/app.py/config/app.yaml，44K），无 `.vvp-transfer-*`、无 part-001 半成品；原交付包保持 published 且 10 文件 SHA-256 与本地 manifest 全部一致。
  - 清理与重试：删除沙箱 #48（DELETED，domains 0）后用同一已发布交付包/配方新建 task #71，92.7s `SUCCEEDED`：5 个 1GiB 数据文件逐一文件级重传并校验、4/4 检查 PASS、8081 REACHABLE；删除沙箱 #49 后 domains 0。
  - UI：task #70 工作区焦点卡显示“传输与部署：已取消”与“新建尝试重新执行”（`/validation/new?from=70`），时间线/徽标一致，无 pageerror；`r3_e10_cancel.json`、`r3_e10_workspace_after_cancel.json`、`r3_e10_ui.json`、`r3_e10_cancelled_workspace.png`。
- E30 清理一致性：`_revoke_sessions`（停止/重置/删除）同步把关联 active 端点标记 `revoked`，预览过期回收时无其它 ACTIVE 会话同样标记；新增单元测试；历史遗留行保留但授权按实时条件拒绝。

### 4.6 第二环境浏览器访问与分层诊断（E19）
- task #76（bundle #7/recipe #3 原生小样）部署成功后签发旧链接 `http://65e977fc...verify-apps.localhost:18290/`；在 Windows 宿主添加临时端口转发（172.24.112.1:18288/18290 ↔ 127.0.0.1）与临时防火墙规则供 WSL 访问，验证后全部移除并停止 WSL。
- WSL2 Ubuntu（Linux 6.18.33.2-microsoft-standard-WSL2，Python 3.12.3，headless Chromium 161）作为独立 Linux 环境与网络命名空间：经 `172.24.112.1:18288` 登录工作台进入任务 #76，旧链接 200 显示应用登录页；在工作区「应用访问」点击「打开应用」重新授权并轮换令牌后，旧链接 403，新链接弹出应用页；demo 登录、写入记录 `WSL第二环境验收-233824`、刷新后读回、注销后 `/api/records` 返回 401；`page_errors=[]`。证据 `r4_e19.json`、`r4_e19_wsl_inner.json`、`r4_e19_wsl_app.png`、`r4_e19_wsl_workspace_access.png`。
- 分层诊断补充单测：未监听端口 NOT_LISTENING、仅监听 127.0.0.1 LISTEN_LOCAL_ONLY、端口监听但 HTTP 失败 UNREACHABLE（下一步“端口已监听但 HTTP 未返回有效状态码…”）、SSH 失败 GATEWAY_ERROR（ssh 层）、中继失败 GATEWAY_ERROR（relay 层）；网关/证书/DNS 属部署侧，文档在 ADR-003/DEPLOY.md 给出 HTTPS/泛域名要求并在网关层提示需打开应用时验证。
- 范围说明：第二环境为同主机 WSL 独立环境而非另一台物理电脑（E19 标准为“电脑/环境”）。

### 4.7 备份恢复、干净栈部署与回滚（E26）
- 旧库备份：`pg_dump --clean --if-exists` 导出隔离栈 `vvpv3`（5.5MB，保存于本地忽略 `artifacts/v3/evidence/vvp_v3_backup.sql`）。
- 干净栈恢复：生成独立 `fresh.env`（项目 `vvpv3fresh`、端口 28288/28289/28290、PG 55842、独立卷/网段/新库口令；沿用旧平台 `VVP_JWT_SECRET` 以解密节点 token 密文——首次更换密钥演练在 sandbox 阶段得到 `InvalidToken`，据此明确恢复必须沿用平台密钥或重登记节点/凭据并写入 DEPLOY.md）；启动 fresh postgres → 导入备份 → 复制 bundle 7 的 5 个制品与 8 份报告文件到 fresh storage → 启动全部服务健康。
- 恢复一致性：旧/新库均 8 份报告、76 个任务；报告摘要哈希（id/sha256/verdict/path/version）均为 `78d98429edda613b5dd76c9669b0ec0e`；尝试绑定摘要哈希均为 `822e93ba7756f94fbaf502460cc4a924`。
- 恢复栈真实部署：fresh 栈用恢复的数据/节点/镜像/模板/配方 #3 新建 task #77，54.5s `SUCCEEDED`（4/4 检查 PASS、8081 REACHABLE）；签发独立源地址 `http://9141cac8...verify-apps.localhost:28290/`，真实浏览器登录 demo、写入记录 `E26恢复栈应用验收-234827`、刷新读回，无 pageerror；清理沙箱 DELETED、domains `[]`。
- 回滚：`docker compose ... down -v --remove-orphans` 移除 fresh 全部容器/卷/网络；旧栈仍可登录且 workbench 200、8 份报告/76 任务、报告摘要哈希不变。证据 `r5_e26_restore.json`、`r5_e26_restore.log`、`fresh_restore.log`、`r5_e26_fresh_app.png`。

### 4.8 安全回归、依赖扫描与清理（E30）
- 124 后端测试覆盖：跨项目访问拒绝/票据归属与过期/角色门禁（viewer、delivery 权限）、上传分片校验与 ENOSPC 507、归档路径穿越/符号链接/设备文件/流式上限、报告跨项目链接拒绝与签验门禁、编排幂等/行锁/租约/取消/不重放/TTL、Guest 路径策略（允许目录与拒绝 `/etc/shadow`、`/proc`、`/dev`、`/run/secrets`、`/boot` 及未规范化路径）、生产凭据校验与日志 secret 脱敏（split/multiline）。
- 依赖扫描：`npm audit --omit=dev --json` 生产依赖 31 项 0 漏洞（`npm_audit.json`）；`pip-audit` 对 `requirements.txt`、`requirements-build.txt`、`requirements-dev.txt` 均 `No known vulnerabilities found`（`pip_audit.json`、`pip_audit_*.json`）。
- 隔离与清理：控制面不解压/不执行客户命令，Guest 默认 isolated；active_sandboxes=0、active_preview=0、active_jobs=0、vvp-lab 无域；E19 临时端口转发/防火墙规则已删除、WSL 已停止并清理 Playwright 安装。历史迁移保留旧 23 报告/92 任务。
- 边界：未执行外部商业渗透/红队与 SBOM 合规审计；依赖扫描结果基于当前公开漏洞库，建议纳入 CI 定期复查。

## 5. 负向/修复记录（真实过程）

| 现象 | 根因 | 处理与复验 |
|---|---|---|
| E01 未就绪页文案顺序与新断言不一致 | 测试期望顺序写反 | 调整断言为包含实际缺失项与角色；复验通过 |
| 前端目录导入类型/角色全部误判（`*.tar`/`README`/`app.yaml` 变 binary；多扩展 `endsWith(('a','b'))` 实为逗号表达式只取最后一项） | JS 多参数 `endsWith` 写法错误（旧代码亦存在），且 `*.yaml` 一律当 compose | 改为正则判定（仅 compose 文件名→compose，其他 yaml/config 扩展→config，`sh/py`→script，`.env*`→env，md/txt/pdf→docs，data 目录→data）；E03 复验 11 文件推断正确且真实部署成功 |
| E12 api.py `/api/login` 500 | `attachments` 处理局部变量 `digest` 遮蔽模块函数 `digest()` | 改名为 `hasher`，重建镜像与 fixtures 后登录/记录/附件/SSE/WS 全通过 |
| E18 独立源 120MiB 上传返回 HTML 413 | 样例 web nginx 默认 `client_max_body_size 1m` | 更新样例 nginx：256m、Upgrade map、proxy_buffering off；小样重部署后 E18 通过（5GiB 任务早于修复，E18 特性由小样 + 原生 5GiB 复验覆盖） |
| E15 timeout 原被视为 UNKNOWN/需人工恢复且无步骤记录 | runner 未将被停止的步骤转明确失败 | runner 将 `DEPLOYMENT_RECOVERY_REQUIRED + TimeoutError + unit_stopped` 转为 exit 124 失败步骤（ADR-012）；重跑通过 |
| E24 首轮并发确认偶发 500 | 并发创建契约/配方版本号唯一竞争 | `orchestrate_task` 加任务行锁 + `ProductVersion` 行锁（ADR-011）；4 并行通过 |
| E23 单 Worker 被编排占用无法处理 reap；或步骤记录只在完成时出现 | 取证方式与单 Worker 串行 | 用 `deployment.state=RUNNING` 判定并用 one-shot `python -m app.worker --once` 并发执行 reap；自动保护/续期/回收全部实测 |
| 历史复验 E16 任务复用了旧 exit42 配方 | 复验预填 `recipe_id` 复用上一次配方 | 用全新任务（不带走旧配方）重测超时；说明复用配方语义正确（原样重放） |
| 5GiB 原生任务首次断言 cwd 引号过严 | 实际命令中安全路径未加引号 | 调整断言为路径包含；任务 #50 部署成功且新任务 #51/#52 全流程通过 |
| E24 混合任务原生预检 `BUILTIN-ARCH` UNVERIFIED | 通过 API 创建草稿未填 `script_path/service`，primary artifact 落到无架构数据文件 | 按 UI 实际行为补齐 `script_path=install.sh/service` 后预检就绪并两包成功（未见产品缺陷） |
| E03 首次目录导入 `delivery-v2.1/.env.example` 需确认 role=env | 目录选择自动推断修复后正确 | 复验队列 11 文件角色/类型正确；动作 7 次 ≤12 |
| 慢启动原实现可能被误判失败（一次评估+观察） | 无就绪等待，仅 observe 复查 | 新增 ready_timeout+间隔退避，证据记录 attempts/waited；慢启动 9.82s 通过，5s 观察复查保留 |

## 6. 清理与残留

- 全量 V3 沙箱均已 `DELETE` 并确认 `DELETED`（本轮新增 #48/#49/#50 等全部清理）；`vvp-lab` `virsh list --all` 无遗留域；DB 校验 `active_preview=0`、`active_jobs=0`、`active_sandboxes=0`；`preview_sessions` 无 ACTIVE/REVOKING。
- 历史 endpoint 行（新增代码之前创建）部分仍保留 `access_state=active` 历史值（会话已失效，授权按沙箱状态/角色实时拒绝）；新停止/重置/删除/过期路径会同步标记为 `revoked` 并已有单元覆盖。
- 隔离栈 `vvpv3` 保留在本机供检查（卷、截图、数据库与 `artifacts/v3/` 均 `.gitignore`）；历史库迁移临时库已删除；E19 临时宿主端口转发/防火墙规则已删除、WSL 环境已停止并清理临时 Playwright；大包与测试制品留在本地忽略存储/artifacts 目录，不入 Git。

## 7. 未完成/无法在会话内完成的证据

- E25：3 位非研发真人用户试用与系统性 3 尺寸/125% 走查（无真人资源，BLOCKED）。
- E27–E29：公司真实交付包、授权客户真实画像、国产化 OS/物理 ARM 环境均无授权输入，保持 BLOCKED，不以工程样例冒充。

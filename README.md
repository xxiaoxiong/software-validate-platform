# 软件交付环境仿真与兼容性验证平台

当前状态为工程样例验证，正式业务验收受阻。第三轮（V3）工作台与交付闭环文档见 [V3 交付报告](docs/v3/FINAL_DELIVERY.md)、[V3 任务进度](docs/v3/PROGRESS.md)、[V3 证据说明](docs/v3/TEST_EVIDENCE.md) 和 [V3 支持矩阵](docs/v3/SUPPORT_MATRIX.md)；第二轮（V2）历史材料见 [V2 交付报告](docs/v2/FINAL_DELIVERY.md)、[V2 任务进度](docs/v2/PROGRESS.md)、[V2 证据说明](docs/v2/TEST_EVIDENCE.md) 和 [V2 支持矩阵](docs/v2/SUPPORT_MATRIX.md)。第一轮（V1）材料归档在 [docs/history](docs/history)。V3 历史任务书唯一权威原文见 [docs/v3/TASKBOOK.md](docs/v3/TASKBOOK.md)（根 `docs/` 下同名旧任务书路径已合并为指针说明）。源码库包含任务书，离线包仅含运行所需素材与部署、用户指南。

## V4.1 现行规范与工程入口

现行产品、架构、契约与任务状态的唯一入口在 [`specs/`](specs/)，AI 代理与开发者第一约束文件为 [`AGENTS.md`](AGENTS.md)（`deploy/`、`backend/`、`frontend/` 下另有简短局部 `AGENTS.md`）：

- 产品与架构：[产品规格](specs/product.md)、[系统架构与信任边界](specs/architecture.md)
- V4.1 规格与任务：[V4 规格](specs/features/V4/spec.md)、[实施计划](specs/features/V4/plan.md)、[任务状态](specs/features/V4/tasks.md)、[验收记录](specs/features/V4/acceptance.md)
- 契约与决策：[API 契约](specs/contracts/api-contract.md)、[状态契约](specs/contracts/state-contract.md)、[ADR-0005 代码治理与兼容性](specs/adr/ADR-0005-code-governance-and-compatibility.md)
- 代码治理与安全：[代码治理摘要](specs/governance/code-inventory-summary.md)、[脚本治理摘要](specs/governance/scripts-inventory-summary.md)、[威胁模型](specs/governance/threat-model.md)、历史脚本索引 [`scripts/archive/README.md`](scripts/archive/README.md)

> 历史 `docs/v1..v3`、`docs/history` 仅作版本记录，不改写历史 PASS/BLOCKED。V4.1 最终交付报告由 S4 真实验收完成后在 `docs/v4/` 生成。

## 从 GitHub 源码构建

仓库保留源码、依赖清单、迁移、配置示例和可公开复用的测试输入。运行库、实验记录、私钥、基础镜像、离线包、编译结果和 node_modules 仅在本机保留。文档中指向 artifacts 的链接需要配套的授权归档。请勿将开发机上的 .env 或 var 目录复制进新部署。

## 目录结构

```text
backend/      FastAPI 后端、Alembic 迁移、依赖清单与 pytest
frontend/     Vue 3 + Vite 工作台（构建产物 frontend/dist 由网关挂载）
agents/       Go 客户端：collector/ 环境采集器、host-agent/ 宿主机执行代理
shared/       跨端共享契约：schemas/（JSON Schema、事实字典、兼容规则）
docker/       docker-compose.yml、nginx/ 网关配置、lab-node/ 实验节点
specs/        现行规格、契约、ADR 与治理清单的唯一事实源
deploy/       Linux 部署与备份脚本（host/）、systemd 单元（systemd/）、本地启动 start.ps1/start.sh 与前端构建指纹工具
testdata/     脱敏环境画像 environment/、Schema 样例 schema/、smoke/、V3 样例 v3/
scripts/      构建、CI、验收与离线打包脚本
artifacts/    本地生成物与验证证据（不提交）：bin/ 构建产物、images/ 基础镜像、offline/ 离线包、work/ 本地工作区、test-evidence/ 与 v2/ v3/ 各轮证据
var/          原生运行期数据（不提交）：storage/ 制品、报告、密钥与平台日志对象
log/          本地日志（运行期生成，不提交）：launcher/ 启动日志与状态、backend/ 原生服务日志、scripts/ 脚本日志
docs/         各轮交付文档与部署/用户指南
start.bat     Windows 双击启动本地服务
```

在 Linux AMD64 使用 Bash、Go 1.24、Node.js 22 和 npm，从仓库根目录运行以下命令。构建脚本通过 npm ci 按锁文件重装依赖，并生成 frontend/dist、Linux amd64 与 arm64 采集器以及 amd64 Host Agent。Compose 网关依赖构建后的静态目录。

```bash
bash scripts/ci/build.sh
cp -n backend/.env.example backend/.env
# 在 backend/.env 中设置独立的随机密钥、数据库凭据及本机端口
docker compose --env-file backend/.env -f docker/docker-compose.yml config --quiet
docker compose --env-file backend/.env -f docker/docker-compose.yml up -d --build --wait
```

### Windows 双击启动

在已安装并启动 Docker Desktop 的 Windows 开发机上，双击项目根目录的 `start.bat` 即可拉起平台服务，脚本会自动：

1. 检查 Docker CLI、Docker 引擎与 Docker Compose v2；
2. 选择环境文件：显式 `-EnvFile` / `VVP_ENV_FILE` → `log/launcher/.start-state.json` 上次成功配置 → 正在运行的同仓库服务栈 → `backend/.env` → 由 `backend/.env.example` 生成；
3. 若环境文件缺少 `VVP_JWT_SECRET`（或不足 32 字节）或 `POSTGRES_PASSWORD`，自动生成随机值补全（不输出明文）；
4. 识别指向 `vvp-lab` 等容器节点的配置并自动追加 `docker/lab-node/compose.override.yml`；
5. 按 A02 构建指纹校验前端：计算 `commit + 前端源码聚合哈希（含未提交源码改动）+ package-lock/package.json 哈希` 与 `dist/build-stamp.json` 比对，指纹不一致或 `node_modules` 与 lock 不一致时自动 `npm ci` 并在独立临时目录构建，成功后原子替换并保留最近一份旧版备份；**构建或替换失败自动回滚保留旧 `dist`**，绝不默认静默运行旧前端；
6. 将 `VVP_COMMIT_SHA`、`VVP_BUILD_ID` 注入 compose 后执行 `docker compose up -d --build --wait`，随后核对后端 `/version` 与网关 `/build-stamp.json`，等待工作台与 API 健康后打开浏览器；启动日志写入 `log/launcher/start-*.log`，前端构建日志写入 `log/launcher/frontend-build-*.log`。

```bat
start.bat
start.bat -EnvFile artifacts\v3\stack.env
start.bat -EnvFile artifacts\v3\stack.env -Lab -NoBuild -NoBrowser
start.bat -RebuildFrontend
start.bat -OfflineFrontend
start.bat -Help
```

参数说明：`-RebuildFrontend` 强制重装依赖并重建；`-OfflineFrontend`（或环境变量 `VVP_NPM_OFFLINE=1`）离线模式，`npm ci` 只使用本地锁定缓存（`--offline --prefer-offline`），无缓存时明确非零阻断，不会联网下载冒充离线；`-AllowStaleFrontend` 仅为显式调试逃生门，允许在指纹不一致时跳过重建并打印醒目 WARN。

也可直接执行 `powershell -ExecutionPolicy Bypass -File deploy/start.ps1 -NoBrowser`；Linux 对等入口为 `bash deploy/start.sh`（与 `start.ps1` 共用 `deploy/check_frontend_stamp.py ensure` 同一 Python 编排）或 `bash scripts/dev/start.sh`。停止服务时使用启动日志中打印的 `docker compose ... down` 命令。

执行节点、镜像、产品制品及离线依赖需要按 [部署指南](docs/v3/DEPLOY.md) 单独准备（历史版本见 [docs/history/DEPLOY.md](docs/history/DEPLOY.md)）。构建脚本不启动特权容器。Windows 开发机可在 WSL2 中使用上述 Linux 构建流程。

### 自动检查与统一自检

GitHub Actions 在 push 和 pull request 时运行基础检查（`.github/workflows/check.yml`）与 V4.1 分层流水线（`.github/workflows/ci-v4.yml`：L0 源码/类型/lint/单测/构建/治理/覆盖率，L1 真实 PostgreSQL 迁移与回滚备份演练，L2 `SIMULATED` 浏览器流程；L3 受控 KVM 与 L4 企业验收只在 self-hosted runner 上由夜间计划或手动显式触发，**禁止在 `pull_request` 上运行自托管 Runner**）。

手动复测使用 Python 3.12 虚拟环境，安装 `python -m pip install -r backend/requirements-dev.txt`，将 `VVP_TEST_DATABASE_URL` 设为独立临时库的 `postgresql+psycopg://用户:密码@主机:端口/vvp_test`（库名必须匹配 `^vvp_test(_[a-z0-9]+)?$`，脚本与测试都会拒绝其它库名；测试会重建该库的 public schema，**禁止指向业务数据库**）。

统一命令 wrappers（Windows PowerShell 与 Linux Bash 对等）：

```bash
# CI 全量检查（Linux Bash；Windows 对应 scripts/ci/check.ps1）
bash scripts/ci/check.sh
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/ci/check.ps1

# 开发者自检：quick 或 full；前端构建默认输出到 artifacts/selfcheck/... 不覆盖 frontend/dist
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev/self-check.ps1 -Action quick
bash scripts/dev/self-check.sh --scope full
```

治理、契约与发布工具命令：

```bash
# 生成/更新只读治理清单与基线快照（永不删除文件）
python scripts/ci/governance_scan.py --out-dir specs/governance
# CI 增量门禁：新增高置信死代码候选、未解析入口、失效相对链接、新导入环、迁移链多 head/断链或已过期例外即失败
python scripts/ci/governance_scan.py --check

# OpenAPI 3 -> TypeScript 类型与接口映射（首次/契约变更后生成，CI --check 防漂移，不使用 any）
python scripts/dev/generate_openapi_types.py
python scripts/dev/generate_openapi_types.py --check

# CycloneDX 1.5 SBOM（默认可复现）与 SHA256SUMS + provenance.json
python scripts/release/build_sbom.py --output artifacts/release/sbom.cdx.json
python scripts/release/build_provenance.py artifacts/release/sbom.cdx.json --out-dir artifacts/release

# 迁移升降级、备份恢复与回滚演练（只允许 vvp_test* 测试库；默认使用本机 pg 工具或自动回退容器 vvp-v4-test-pg）
python scripts/release/migration_drill.py --source-db-url postgresql+psycopg://vvp:vvp@127.0.0.1:55432/vvp_test_drill --work-dir artifacts/v4/migration-drill
```

Windows 开发者也可在激活虚拟环境后运行 `start.bat` 或在 PowerShell 中运行 `.\scripts\ci\check.ps1`（可用 `-SkipNpmCi`、`-OutDir <临时目录>` 调整）。

testdata/schema 仅保留本轮真实契约规则与复现计划的测试字段，移除了执行节点详情和容量记录。常规 CI 不需要私有实验归档。真实 KVM、隔离 TCG 和业务验收另见 [V3 实测说明](docs/v3/TEST_EVIDENCE.md) 与 [V2 实测说明](docs/v2/TEST_EVIDENCE.md)。

## 在干净的 Linux AMD64 主机安装

使用专用主机。目标端需 Python 3、tar、sha256sum、systemd 以及支持容器网络的内核。在可信渠道核对发行摘要后，将 artifacts/offline 中的四个文件一起传至目标机，在该目录执行以下命令。

```bash
sha256sum --strict -c SHA256SUMS
sudo bash offline-deploy.sh .
cd /opt/vvp-deploy
sudo docker compose --env-file backend/.env -f docker/docker-compose.yml ps
sudo docker compose --env-file backend/.env -f docker/docker-compose.yml exec -T backend python -m app.cli create-project --key delivery --name 交付验证
```

首次安装保管好随机管理员密码。工作台默认在 http://127.0.0.1:8088/ ，应用预览单独使用 8089。远程端请转发对应端口，或按 [部署指南](docs/v3/DEPLOY.md) 配置控制面、路径预览与应用独立源三个隔离的 HTTPS 源。数据库初始化、API、Worker 和工作台就绪后，还需接入经过验证的执行节点及合法基础镜像。

## 本机开发与复测

本次专用项目由 docker/docker-compose.yml 与 docker/lab-node/compose.override.yml 共同定义。本机配置存在忽略的 artifacts/work/local.env 及 run.env。凭据只用于本次实例，不分发或提交这两个文件。项目内运行 PowerShell 脚本 `./scripts/ci/local.ps1 -Action Status` 查看服务，`-Action Start` 恢复已创建的专用节点与控制面，`-Action Check` 在独立测试库运行检查。请勿加载历史 backend/.env。

测试与构建输出统一位于 artifacts。离线包由 `python scripts/p8/package_offline.py` 生成，需要先构建前端、后端镜像、两种架构采集器及 AMD64 Agent，准备对应 Docker/Compose 静态包。请勿将运行库、基础镜像、私钥或历史日志整体打包。使用 [V3 用户指南](docs/v3/USER_GUIDE.md)（历史版：[V2 用户手册](docs/v2/USER_GUIDE.md)）从客户环境画像开始验证。

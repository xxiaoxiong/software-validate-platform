# 软件交付环境仿真与兼容性验证平台

在受控虚拟化环境中复现客户 Linux 交付环境，对真实制品做兼容性预检、Guest 复现、真实部署、自动检查与
人工验收，最终输出可追溯的报告。平台由 FastAPI 后端、Vue 3 工作台、Go 采集器与 Go Host Agent（libvirt/QEMU）组成。

## 1. 目录结构

```
backend/         FastAPI 应用、Alembic 迁移、Job Worker、pytest 用例
frontend/        Vue 3 + Vite 工作台（10 个页签）
collector/       Go 单文件环境采集器（linux/amd64、linux/arm64）
host-agent/      Go Host Agent（libvirt/QEMU、隔离网络、relay 端口池）
schemas/         环境报告 Schema、事实字典、CPU 能力字典
infra/           Host 前置检查/Agent 安装/备份恢复脚本、systemd 单元、Nginx 网关、lab-node 镜像
scripts/         P0–P8 真实证据脚本（采集、Guest、部署、可靠性、安全、验收）
artifacts/       构建产物（bin/images）与 test-evidence/<run-id> 证据
docs/            PROGRESS、ADR、POC、DEPLOY（运维手册）、SUPPORT_MATRIX、TEST_EVIDENCE、用户手册
```

## 2. 组件与端口

| 组件 | 说明 | 默认端口 |
|---|---|---|
| backend（uvicorn） | REST API `/api/v1`、`/healthz`、`/readyz`、`/metrics` | 8000 |
| worker | Job 队列消费者（SKIP LOCKED + 租约 + fencing） | — |
| postgres | PostgreSQL 16 | 55432 → 5432 |
| gateway（Nginx） | 工作台静态资源 + API 反代 + 预览 `auth_request` | 8088 |
| Host Agent | `tcp://127.0.0.1:22200`（Bearer token + 调用方白名单），或 Unix Socket | 22200 |
| 沙箱 relay | 每沙箱 SSH/预览端口 | 22000–22199 |

## 3. Linux Host 快速开始（部署平台）

前置要求：Ubuntu 22.04/24.04、systemd、libvirt/QEMU、KVM 可用、Docker 与 compose 插件。
先跑前置检查（缺失项会明确失败，不会静默跳过）：

```bash
sudo bash infra/host/preflight.sh
```

准备配置（密钥必须自行生成，禁止使用示例值）：

```bash
cp backend/.env.example backend/.env
python3 -c "import secrets;print('VVP_JWT_SECRET='+secrets.token_urlsafe(48))"
python3 -c "import secrets;print('POSTGRES_PASSWORD='+secrets.token_urlsafe(24))"
# 将上面两项写入 backend/.env，并按实际环境修改 VVP_STORAGE_ROOT/VVP_PREVIEW_* 等
```

校验并启动（`migrate` 会先执行 `alembic upgrade head`，失败则不启动后端）：

```bash
docker compose --env-file backend/.env -f docker-compose.yml config
docker compose --env-file backend/.env -f docker-compose.yml build
docker compose --env-file backend/.env -f docker-compose.yml up -d
docker compose --env-file backend/.env -f docker-compose.yml ps
```

首次部署需要创建管理员与至少一个项目（密码至少 10 位，请勿使用示例值）：

```bash
docker compose --env-file backend/.env -f docker-compose.yml exec -T backend \
  python -m app.cli create-admin --username admin --password '<强密码>'
docker compose --env-file backend/.env -f docker-compose.yml exec -T backend \
  python -m app.cli create-project --key demo --name '演示项目'
```

构建前端并刷新网关：

```bash
cd frontend && npm ci && npm run build && cd ..
docker compose --env-file backend/.env -f docker-compose.yml restart gateway
```

安装 Host Agent（执行节点）：

```bash
sudo bash infra/host/install-agent.sh
# 按 prompt/文档配置 VVP_AGENT_TOKEN 与允许的调用方（X-VVP-Caller）
sudo systemctl enable --now vvp-host-agent
curl -s -H "Authorization: Bearer $VVP_AGENT_TOKEN" http://127.0.0.1:22200/v1/ping
```

健康检查：

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
curl -fsS http://127.0.0.1:8000/metrics | head
```

浏览器访问 `http://<host>:8088/`，使用部署方创建的管理员账号登录。

### 3.1 离线部署（推荐用于无外网 Linux Host）

在有外网的构建机准备离线资产（已生成在 `artifacts/offline/`）：

```bash
# 构建并导出平台镜像（postgres/nginx 为固定版本）
docker compose --env-file backend/.env -f docker-compose.yml build backend
docker save -o artifacts/offline/platform-images.tar \
  vvp/platform-backend:1.0.0 postgres:16-alpine nginx:1.27-alpine
# 打包部署文件（compose、dist、nginx 配置、采集器、docker 静态包）
tar -czf artifacts/offline/platform-bundle.tar.gz docker-compose.yml backend/.env.example \
  frontend/dist infra/nginx/workbench.conf infra/host artifacts/bin README.md docs/DEPLOY.md docs/USER_GUIDE.md
# 校验清单（目标机可用 sha256sum -c SHA256SUMS 复核）
python - <<'PY'
import hashlib, pathlib
root = pathlib.Path("artifacts/offline")
lines = []
for name in ("platform-images.tar", "platform-bundle.tar.gz"):
    digest = hashlib.sha256((root / name).read_bytes()).hexdigest()
    lines.append(f"{digest}  {name}")
(root / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="ascii")
PY
```

把两个文件（连同 `SHA256SUMS`）拷到目标 Host 同目录后执行：

```bash
sudo bash infra/host/offline-deploy.sh /path/to/offline-assets
```

脚本会安装 Docker 静态包、导入镜像、生成密钥与 `.env`、启动编排、创建管理员并做健康检查；
管理员密码通过 `VVP_ADMIN_PASSWORD` 指定，未指定则随机生成并在首次输出一次。

该路径已在新建干净 KVM Guest 上实测通过 25/25（AT-14，含真实浏览器登录工作台、备份/恢复与宿主重启恢复）：
Ubuntu 22.04.5（`artifacts/test-evidence/at14-clean-guest/`）与 Ubuntu 24.04.5（`artifacts/test-evidence/at14-ubuntu2404/`）
两个宿主发行版各跑通一次；一键脚本会注册并启用 `docker.service`，服务器重启后容器自动恢复。
端口可用 `VVP_API_PORT/VVP_GATEWAY_PORT/VVP_PG_PORT` 改（已实测 18000/9088/55433），容器日志已按 50m×5 轮转。
物理服务器仍需按 `docs/DEPLOY.md` 第 3 节做前置检查。

备份/恢复与升级见 [docs/DEPLOY.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/DEPLOY.md)。

## 4. 本机开发（Windows + Docker Desktop）

```powershell
# 1) 数据库（示例端口 55432）
docker run -d --name vvp-pg -e POSTGRES_USER=vvp -e POSTGRES_PASSWORD=vvp -e POSTGRES_DB=vvp `
  -p 127.0.0.1:55432:5432 postgres:16-alpine

# 2) 依赖与迁移
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd backend
$env:PYTHONPATH="."
..\.venv\Scripts\python.exe -m alembic upgrade head

# 3) API 与 Worker（各自独立终端）
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
..\.venv\Scripts\python.exe -m app.worker worker-a

# 4) 前端
cd ..\frontend
npm ci
npm run dev
```

结构化日志：设置 `VVP_LOG_FILE=<路径>` 后，API/Worker 输出 JSON 行（`trace_id/job_id/sandbox_id`）。

## 5. 测试与验收

```powershell
cd backend; $env:PYTHONPATH="."; ..\.venv\Scripts\python.exe -m pytest -q
```

真实环境证据脚本（需 API/Worker/节点可用）：

```powershell
..\.venv\Scripts\python.exe ..\scripts\p7\observability_evidence.py
..\.venv\Scripts\python.exe ..\scripts\p7\reliability_fault_injection.py
..\.venv\Scripts\python.exe ..\scripts\p8\acceptance_core.py
..\.venv\Scripts\python.exe ..\scripts\p8\acceptance_extras.py
..\.venv\Scripts\python.exe ..\scripts\p8\at08_native_fresh_guest.py
..\.venv\Scripts\python.exe ..\scripts\p8\acceptance_index.py
```

结果写入 `artifacts/test-evidence/<run-id>/`。

## 6. 文档

- [docs/PROGRESS.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/PROGRESS.md)：逐项状态、命令、实际结果与缺陷记录
- [docs/SUPPORT_MATRIX.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/SUPPORT_MATRIX.md)：仅实测组合的支持矩阵
- [docs/TEST_EVIDENCE.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/TEST_EVIDENCE.md)：证据索引与复跑命令
- [docs/DEPLOY.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/DEPLOY.md)：部署、升级、备份恢复、故障排查（运维手册）
- [docs/USER_GUIDE.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/USER_GUIDE.md)：工作台使用手册
- [docs/ADR.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/ADR.md)、[docs/POC.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/POC.md)：架构决策与可行性验证
- [docs/FINAL_DELIVERY.md](file:///e:/@@MyStudyFiles/AI/MyCode/SoftwareVadidatePlatform/docs/FINAL_DELIVERY.md)：交付说明与验收映射

## 7. 状态与边界

- P0–P8 任务状态见 `docs/PROGRESS.md`；P8 验收 14 项 PASS（AT-14 已在干净 KVM Guest 上离线部署通过，含环境限制）。
- 当前证据来自 Windows 11 + Docker Desktop/WSL2 嵌套虚拟化开发机，不冒充独立物理服务器。
- AT-07/AT-08 使用样例制品；无真实业务方人工验收时报告固定 `INCOMPLETE`。
- 发布状态：**工程闭环已验证（样例），真实业务验收待完成**。

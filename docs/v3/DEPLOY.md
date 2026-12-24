# V3 部署指南

## 1. 平台组成
- 控制面：PostgreSQL 16 + FastAPI backend + Worker + Nginx 网关（工作台/API/预览/应用访问）。
- 执行节点：Linux + libvirt/KVM（或授权隔离 TCG）上的 Host Agent，通过 `tcp://` 或 Unix socket 连接。
- 关键更新（V3）：迁移 `c3d4e5f6a7b8`；网关新增 8090 应用访问端口；新增 `VVP_APP_ACCESS_*` 配置。

## 2. 从源码构建与启动
```bash
bash scripts/ci/build.sh                     # 构建前端 dist、采集器与 Host Agent
cp -n backend/.env.example backend/.env      # 设置 VVP_JWT_SECRET、POSTGRES_PASSWORD 等
docker compose --env-file backend/.env -f docker/docker-compose.yml up -d --build --wait
```
构建后端镜像会执行 Alembic `upgrade head`（一次性 `migrate` 服务）。
Windows 开发机可使用 WSL2 构建；仓库已有隔离实验室栈参考（见 `scripts/ci/local.ps1` 与 `docker/lab-node/compose.override.yml`）。

## 3. V3 新增环境变量
| 变量 | 默认 | 说明 |
|---|---|---|
| `VVP_APP_ACCESS_DOMAIN` | 空 | 独立应用访问域（如 `verify-apps.example`）；留空回退路径预览并提示 Cookie 限制。必须与控制面域不同 |
| `VVP_APP_ACCESS_PUBLIC_BASE` | 空 | 浏览器可达的 application 网关基址（如 `https://verify-apps.example` 或 `http://verify-apps.localhost:8090`） |
| `VVP_APP_ACCESS_TTL_SECONDS` | `3600` | 应用访问短时授权有效期 |
| `VVP_APP_ACCESS_PORT` | `8090` | Compose 发布的网关应用访问端口（仅回环绑定 `VVP_GATEWAY_BIND`） |
| `VVP_RUNTIME_ASSETS_DIR` | `/var/lib/vvp/bin` | Worker 受控离线资产目录；V3 Compose 方案会在此查找 `docker-27.5.1.tgz` 与 `docker-compose-linux-x86_64` 用于 Guest 内安装 Docker |
| `VVP_GATEWAY_PORT` / `VVP_PREVIEW_PORT` | `8088` / `8089` | 控制面与路径预览 |

## 4. 应用访问域、DNS 与 TLS（生产）
1. 为应用访问准备**与控制面不同的可注册域**（例：控制面 `validate.intra.example`，应用访问 `verify-apps.example`）。
2. 配置泛域名解析 `*.verify-apps.example` 指向应用访问网关（8090 或前置 TLS 终止）。
3. 在网关前置 TLS（或扩展 8090 server 证书）；配置 `VVP_APP_ACCESS_PUBLIC_BASE=https://verify-apps.example`。
4. 控制面与预览源、应用源三者使用不同 origin；不要把应用域设成控制面的子域（Cookie Domain 风险），预检接口会在共享可注册域时返回警告。
5. 本地验证示例：
   ```
   VVP_APP_ACCESS_DOMAIN=verify-apps.localhost
   VVP_APP_ACCESS_PUBLIC_BASE=http://verify-apps.localhost:18290
   ```
   Chrome/Edge 将 `*.localhost` 解析到回环；这是本地工程验证语义，不等同生产域隔离。

## 5. 管理员一次性准备清单
1. 在系统管理登记执行节点（`tcp://host:port` + Agent Bearer token + `relay_host`），点击同步；确认 `kvm=true`、`allowed_images`、`allowed_cpu_baselines`。
2. 登记合法系统镜像（来源、许可、SHA-256、节点镜像文件名），点击「运行实测」完成真实启动/SSH/采集；验证后 `verified=true` 且带 `agent_boot` 证明。
3. 创建环境模板（镜像、vCPU/内存/磁盘 ≥ 交付包估算需求；网络 `isolated` 或授权 `allowlist`）。
4. 在 Worker 的 `runtime_assets_dir` 放置授权离线 Docker 运行时静态包（`docker-27.5.1.tgz`、`docker-compose-linux-x86_64`，摘要由制品/配方校验记录）；如不提供，目标 Guest 必须自带 Docker。
5. 创建项目与成员；`delivery` 可建草稿/参与验收，`engineer` 可确认编排/发布/手工转配方。

## 6. 隔离实验室栈（本次验证）
本次工程验证使用独立栈（项目名 `vvpv3`，端口 18288/18289/18290，PostgreSQL 55442，网络 172.30.89.0/24，挂接既有真实 KVM 节点网络 `vvp-local-lab`）：
```bash
docker compose --env-file artifacts/v3/stack.env -f docker/docker-compose.yml -f docker/lab-node/compose.override.yml up -d --build --wait
```
`artifacts/v3/stack.env` 含本地随机密钥且被 `.gitignore` 忽略，不提交。该栈绑定既有 `vvp-lab` 节点（`tcp://vvp-lab:22200`，`relay_host=vvp-lab`）与本地已下载的 jammy 镜像。用户工作台：`http://127.0.0.1:18288/`，应用访问题 8090（`*.verify-apps.localhost`）。

## 7. 升级、回退、备份与恢复
- 升级：备份数据库与存储卷 → `alembic upgrade head`（或重新 `up -d` 让 `migrate` 服务执行）→ 核对旧任务/报告仍可读。
- 回退：`alembic downgrade e1b72af937c4` 仅删除 V3 新增表/列，不修改旧表数据（已在历史数据库副本验证：23 份报告/92 个旧任务保留）。
- 备份：PostgreSQL（如 `pg_dump --clean --if-exists`）+ `vvp-storage` 卷（上传制品、Guest 文件、报告归档）+ **平台密钥与 `.env`**。节点 `agent_token` 与项目凭据以平台密钥（`VVP_JWT_SECRET` 等）派生的 Fernet 密文存库；恢复时必须沿用同一平台密钥，或恢复后重新登记节点/凭据。
- 干净环境恢复演练（已实测，E26）：新建独立 compose 项目/端口/卷/网段/数据库口令 env → 启动 postgres → 导入 `pg_dump` → 复制所需 `vvp-storage` 文件 → `up -d --wait --no-build`（`migrate` 见已到 head 跳过）→ 核对旧报告/尝试绑定摘要一致 → 新建部署并打开真实应用入口 → `down -v` 回滚；回滚后旧栈继续可用且报告/任务摘要不变。

## 8. 容量与资源
- 单 Guest 模板需覆盖交付包上传传输 + 镜像展开 + 容器层 + 应用数据/日志与余量；界面在就绪检查给出估算（非固定倍率），实际以 Guest 内磁盘检查/ENOSPC 为准。
- 节点并发受模板内存/磁盘/CPU 上限约束；实测 4 台 1c2g Guest 并存（峰值域 4）第 5 台 2c4g 被节点 `max_memory_mb=8192` 以 `CAPACITY_EXCEEDED` 拒绝并在阶段中明确失败；Docker 5GiB + 原生 5GiB 两台 2c4g（4GiB+4GiB=8GiB）混合并存均成功（244s），清理后恢复。当前 Worker 单进程同步顺序执行编排（Guest 可并存，但安装不同时并发）；同时段并行安装需评估并验证多 Worker 部署方案。

## 9. 运行时健康等待、超时与生命周期配置
- 新生成/手工转换的配方 spec 默认：`observe_seconds=5`、`ready_timeout_seconds=60`、`check_interval_seconds=2`（退避上限 5s）。自动检查先评估存活类项，未通过则在总时限内重试至就绪或超时，随后执行观察窗口复查；每项证据写入 `readiness{attempts,waited_seconds,timeout_seconds,ready}` 与 `observed_seconds`。旧配方缺省该字段时为 0（保持旧行为），可通过配方 spec 调整。
- 部署步骤超时（`DEPLOYMENT_RECOVERY_REQUIRED + TimeoutError + unit_stopped`）持久化为 `exit_code=124` 的明确失败步骤并保留现场。
- 沙箱默认 TTL 12h；到期回收前会自动保护：活动部署/编排 +1h（`detail.ttl_auto_extend.reason=active_work`），成功未签验 +24h（`pending_acceptance`）；`POST /api/v1/projects/{pid}/sandboxes/{sid}/extend {"ttl_hours":12}` 显式续期并记录 `detail.ttl_last_extend`。
- 独立站点域授权每次 `/api/v1/preview/authorize` 实时校验用户仍启用且具备项目成员角色；移除成员/停用/停止/撤销/过期/删除后旧链接立即拒绝（重新签发即轮换令牌）。

# 平台部署与运维手册（P7-06 交付部署）

> 本文档对应任务书 P7-06：Linux 主机前置检查、依赖安装、Host Agent systemd 配置、Compose 编排、
> `.env.example`、Nginx 网关、数据库迁移、镜像导入、离线部署 / 升级 / 备份 / 恢复 / 回滚 / 故障排查。
> 所有命令都来自本仓库真实实现（`backend/app/config.py`、`infra/nginx/workbench.conf`、
> `infra/host-agent/*`、`infra/lab-node/Dockerfile`、`docker-compose.yml`），不含虚构参数。
>
> 状态说明：`PASS` 表示已实测，`PENDING` 表示需要在真实 Linux 物理机上复核。当前开发环境为
> Windows 11 + Docker Desktop（WSL2 嵌套虚拟化），因此凡涉及“物理机 / 真实独立服务器”的结论一律标注待复核。

## 1. 交付物清单

| 文件 | 作用 |
|---|---|
| `infra/host/preflight.sh` | 执行主机前置检查（只读），缺失即非零退出 |
| `infra/host/install-agent.sh` | 安装 / 升级 Host Agent、写 token、装 systemd 单元与 TCP drop-in、自检 |
| `infra/host/backup.sh` / `infra/host/restore.sh` | 数据库 + 制品存储备份与恢复（含 sha256 清单校验） |
| `docker-compose.yml` | postgres / migrate / backend / worker / gateway 编排（自定义网络、健康检查） |
| `backend/.env.example` | 全部 `VVP_` 配置项、含义与安全要求（密钥留空） |
| `infra/nginx/workbench.conf` | 网关：静态站 + `/api/` 反代 + `/p/<token>/` 预览 `auth_request` |
| `infra/host-agent/vvp-host-agent.service`、`.service.d/tcp.conf` | Agent systemd 单元与跨机 TCP 覆盖配置 |
| `infra/lab-node/Dockerfile` | 执行节点镜像（Ubuntu 22.04 + libvirt + QEMU） |

## 2. 目标拓扑

```
浏览器 ──:8088──> gateway(Nginx 容器, 自定义网络 vvp-net)
                     ├─ /            → frontend/dist 静态站
                     ├─ /api/        → backend:8000（Compose 服务名）→ backend(uvicorn)
                     └─ /p/<token>/  → auth_request → backend 授权 → relay 端口转发

backend / worker(容器) ── host.docker.internal:22200 ──> Host Agent(TCP, Bearer)
                                                          │
                                   vvp-lab-node(特权容器, /dev/kvm) ── libvirt ── QEMU Guest
backend / worker ── host.docker.internal:22000-22199 ──> Guest 服务(relay)

postgres 容器：仅 127.0.0.1:55432（compose 内为 postgres:5432）
```

要点：
- **网关必须接入用户自定义网络**（`vvp-net`）。`workbench.conf` 使用 `resolver 127.0.0.11`，
  该 Docker 内嵌 DNS 在默认 bridge 网络不可用（Windows Docker Desktop 已实测）。
- **`host.docker.internal` 在 Linux 必须显式映射**：compose 已为 backend / worker / gateway 配
  `extra_hosts: ["host.docker.internal:host-gateway"]`；它只用于**进程解析**（Python `getaddrinfo` 读
  `/etc/hosts`），**不能**给 nginx 的变量型 `proxy_pass` 用（见上一条）。
- 预览链路同理：后端返回的上游是 `VVP_PREVIEW_BACKEND_HOST:relay_port`，网关容器按此转发；
  nginx 以变量转发时走 Docker DNS，因此 `VVP_PREVIEW_BACKEND_HOST` 要填**字面量 IP**
  （`offline-deploy.sh` 会自动取 `vvp-net` 网关 IP）；不要用 `127.0.0.1:<relay>`（loopback 路由会超时，已在 P4 实测）。

## 3. 前置检查（必做，缺失即失败）

```bash
# 在目标 Linux 主机（执行节点）上执行
sudo bash infra/host/preflight.sh
echo "exit=$?"      # 0=必需项全通过；1=存在 FAIL
```

检查项与阈值（全部可用环境变量覆盖）：

| 检查 | 变量 | 默认 | 判定 |
|---|---|---|---|
| 架构 | — | — | 仅 `x86_64` / `aarch64` |
| 发行版 | `VVP_ALLOWED_OS_IDS` | `ubuntu debian` | 不在列表 → FAIL |
| CPU 虚拟化 | — | — | 无 `vmx`/`svm` → FAIL（aarch64 为 WARN） |
| `/dev/kvm` | — | — | 不存在 / 非字符设备 / 无法读写打开 → FAIL |
| 嵌套虚拟化 | — | — | `nested=N` → WARN（单层 KVM 仍可用） |
| 内存 | `VVP_MIN_MEM_GIB` | 8 | 小于阈值 → FAIL |
| 根分区可用 | `VVP_MIN_DISK_GIB` | 20 | 小于阈值 → FAIL |
| 镜像目录可用 | `VVP_MIN_IMAGES_DISK_GIB` | 40 | 小于阈值 → FAIL |
| 必需命令 | `VVP_REQUIRED_CMDS` | `qemu-img virsh qemu-system-x86_64 iptables ip sysctl` | 缺失 → FAIL |
| cloud-init 工具 | — | — | `cloud-localds` 或 `genisoimage` 都缺失 → FAIL |
| libvirt 版本 | `VVP_LIBVIRT_MIN` | 8.0 | 低于 → FAIL |
| QEMU 版本 | `VVP_QEMU_MIN` | 6.0 | 低于 → FAIL |
| libvirtd/virtqemud | — | — | 非 active → FAIL |
| `virsh -c qemu:///system nodeinfo` | — | — | 失败 → FAIL |
| Docker + compose 插件 | — | — | 任一缺失 → FAIL |
| relay 端口池 | `VVP_RELAY_START/END` | 22000-22199 | 池内有监听端口 → FAIL |
| Guest SSH 端口冲突 | `VVP_GUEST_SSH_PORT` | 22 | 落在 relay 池内 → FAIL |
| Agent TCP / 网关端口 | `VVP_AGENT_TCP_PORT` / 8088 | 22200 | 已占用 → WARN |
| 数据目录权限 | `VVP_DATA_DIR` / `VVP_STORAGE_DIR` / `VVP_IMAGES_DIR` | `/var/lib/vvp`、`/var/lib/vvp/storage`、`/var/lib/libvirt/images` | 不存在 / 不可写 / 其它用户可写 → FAIL |

实测记录见 `artifacts/test-evidence/p7-06-deploy/preflight-lab-node.txt`（容器内执行，Docker 检查项为 FAIL 属预期：
执行节点容器内不装 Docker）。

## 4. 系统依赖安装

### 4.1 在线（可访问发行版镜像源）

```bash
# Ubuntu 22.04 / 24.04
sudo apt-get update
sudo apt-get install -y --no-install-recommends \
    qemu-system-x86 qemu-utils qemu-efi-aarch64 \
    libvirt-daemon-system libvirt-clients dnsmasq-base ebtables \
    genisoimage cloud-image-utils iptables iproute2 openssh-client
sudo systemctl enable --now libvirtd
```

Docker 与 compose 插件（二选一：发行版仓库或官方静态包）：

```bash
# 官方静态包（离线首选，避免 apt 网络抖动；本仓库 artifacts/bin 已有 docker-27.5.1.tgz、docker-compose-linux-x86_64）
sudo tar -xzf docker-27.5.1.tgz -C /usr/local/bin --strip-components=1 docker/docker docker/dockerd docker/containerd docker/runc docker/ctr docker/docker-init docker/docker-proxy
sudo install -m 0755 docker-compose-linux-x86_64 /usr/local/lib/docker/cli-plugins/docker-compose
```

### 4.2 离线

1. 在联网机准备：Docker 静态包、compose 插件二进制、`postgres:16-alpine` / `nginx:1.27-alpine` /
   平台后端镜像（`docker save` 成 tar）、`vvp-host-agent-linux-amd64`、采集器二进制、
   Ubuntu cloud image（放到执行节点 `$VVP_IMAGES_DIR`）；
2. 目标机 `docker load -i <tar>` 导入镜像；
3. 目标机 apt 依赖若无法联网，使用发行版安装介质（`apt-get --no-download` / 本地 deb 源）安装第 4.1 节包。

> 实测坑：Guest 内 `apt` 受网络影响极大，离线路径（静态二进制 + `docker load`）是默认交付方式，
> 见 `docs/PROGRESS.md`“已知问题（务必先读）”。

## 5. 执行节点（libvirt 容器 / 真实 Linux 主机）

### 5.1 用容器承载执行节点（无独立 Linux 服务器时）

```bash
cd <repo>
docker build -t vvp/lab-node:1.1 -f infra/lab-node/Dockerfile .
docker run -d --name vvp-lab-node \
  --privileged --device /dev/kvm \
  -p 22000-22199:22000-22199 -p 22200:22200 \
  -v "$PWD/artifacts/images:/var/lib/libvirt/images" \
  vvp/lab-node:1.1
# 容器内 systemd 与 libvirt 状态
docker exec vvp-lab-node bash -lc 'systemctl is-system-running; virsh --version'
```

限制说明：容器内 KVM 属于嵌套虚拟化，**不代表物理机性能**，证据中必须注明
（`docs/POC.md` 第 1 节）。若宿主是 WSL2，需确认已开启嵌套虚拟化后再透传 `/dev/kvm`。

### 5.2 真实 Linux 主机

跳过 5.1，直接执行第 3、4 节检查与装包，`$VVP_IMAGES_DIR` 默认 `/var/lib/libvirt/images`。

## 6. Host Agent 安装与注册

```bash
# 部署 token（只从这里读，不写死）：建议从密钥管理系统取
sudo VVP_AGENT_TOKEN='<32 字节以上随机串>' \
     bash infra/host/install-agent.sh --binary artifacts/bin/vvp-host-agent-linux-amd64 --tcp 0.0.0.0:22200

# 平台与 Agent 同机（只走 Unix Socket）时
sudo bash infra/host/install-agent.sh --no-tcp
```

脚本行为（全部幂等）：
1. 校验 `systemctl`、root、二进制可执行（真实跑一次 `--help`，输出里必须含 `VVP_AGENT_SOCKET`）；
2. 安装二进制到 `/usr/local/bin/vvp-host-agent`（0755）；
3. 创建 `/etc/vvp`（0700）与 token 文件（0600，长度 >=32；未提供则随机生成并只显示一次）；
4. 安装 `infra/host-agent/vvp-host-agent.service` → `/etc/systemd/system/`，并把 `ExecStart` 校正为实际路径；
5. `--tcp` 时写 drop-in `/etc/systemd/system/vvp-host-agent.service.d/tcp.conf`
   （`VVP_AGENT_TCP` + `VVP_AGENT_TOKEN_FILE`）；
6. `daemon-reload` + `enable` + `restart`，自检 `is-active`、Unix Socket、`/v1/ping`（TCP 模式再校验 22200 监听与 Bearer）。

注册到平台：系统管理 → 执行节点，填写 `tcp://<节点IP>:22200` 与 Bearer token；接口不会回显 token
（库内为 `agent_token_sealed` 加密存储）。

## 7. 平台编排（docker compose）

### 7.1 准备配置

```bash
cp backend/.env.example backend/.env
# 必填：VVP_JWT_SECRET、POSTGRES_PASSWORD
python -c "import secrets;print(secrets.token_urlsafe(48))"   # JWT
python -c "import secrets;print(secrets.token_urlsafe(24))"   # 数据库密码
```

`backend/.env` 同时承担两个角色：容器部署时作为 compose 插值文件（`--env-file`）；
原生部署时被 `backend/app/config.py`（`env_file=".env"`）直接读取。

### 7.2 校验与启动

```bash
docker compose --env-file backend/.env -f docker-compose.yml config     # 先校验（可离线）
docker compose --env-file backend/.env -f docker-compose.yml build      # 在线构建后端镜像
docker compose --env-file backend/.env -f docker-compose.yml up -d
docker compose --env-file backend/.env -f docker-compose.yml ps
```

启动顺序由 `depends_on` 保证：`postgres(healthy)` → `migrate(alembic upgrade head 成功退出)` → `backend`/`worker` → `gateway`。

首次部署创建管理员与项目（新库没有默认账号，必须显式创建）：

```bash
docker compose --env-file backend/.env -f docker-compose.yml exec -T backend \
  python -m app.cli create-admin --username admin --password '<强密码，至少 10 位>'
docker compose --env-file backend/.env -f docker-compose.yml exec -T backend \
  python -m app.cli create-project --key demo --name '演示项目'
```

> 密码只应通过安全渠道传递；创建后立即在系统中修改为业务方密码，并避免写入 shell 历史（可用 `read -s` 读取）。

健康检查：

```bash
curl -fsS http://127.0.0.1:8000/healthz        # ok
curl -fsS http://127.0.0.1:8000/readyz         # {"status":"ready"}
curl -fsS http://127.0.0.1:8000/metrics | head # 队列/沙箱指标
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8088/    # 200
```

Worker 扩容（相同镜像、hostname 作为 worker_id）：

```bash
docker compose --env-file backend/.env -f docker-compose.yml up -d --scale worker=2
```

构建说明（重要）：
- 后端镜像使用 `docker-compose.yml` 里的 `dockerfile_inline`（无独立 Dockerfile），
  构建上下文是仓库根目录；仓库根已有 `.dockerignore`，会排除 `.venv`、`frontend/node_modules`、
  `artifacts/`、`docs/` 等，避免把 GB 级目录发给 Docker；
- 依赖以 `backend/requirements.txt` 为唯一来源（`pip install -r`），不要在 compose 里手写依赖清单：
  漏掉 `jsonschema`/`PyYAML` 这类惰性导入的库，会在容器内“导入报告/解析 compose”时才暴露；
- 构建需要访问 PyPI（版本已在 requirements 固定）。目标机若不联网，走 7.3 的离线导入；
- 镜像只 `COPY backend/app`、`backend/migrations`、`backend/alembic.ini`、`schemas`，
  不会把 `backend/.env` 打进镜像。

### 7.3 离线导入镜像

```bash
# 联网机（构建产物）
docker compose -f docker-compose.yml build
docker save vvp/platform-backend:1.0.0 -o vvp-platform-backend-1.0.0.tar
docker save postgres:16-alpine nginx:1.27-alpine -o vvp-base-images.tar
# 目标机：先校验离线包完整性，再导入
sha256sum -c SHA256SUMS
docker load -i vvp-platform-backend-1.0.0.tar
docker load -i vvp-base-images.tar
docker compose --env-file backend/.env -f docker-compose.yml up -d --no-build
```

> 仓库已提供打包好的离线资产：`artifacts/offline/platform-images.tar`、
> `platform-bundle.tar.gz` 与 `SHA256SUMS`（生成命令见 `README.md` 3.1）；一键部署用
> `sudo bash infra/host/offline-deploy.sh <资产目录>`。
> 该离线路径已在两个新建干净 KVM Guest 上实测 25/25：Ubuntu 22.04.5 与 24.04.5
> （`artifacts/test-evidence/at14-clean-guest/`、`at14-ubuntu2404/`），含一次宿主重启恢复
> （`docker.service` 已 enable，容器按 `restart: unless-stopped` 自动拉起、数据卷保留）；
> 也实测了非默认端口（18000/9088/55433）部署与容器日志 50m×5 轮转；
> 物理服务器按第 3 节前置检查复核。

## 8. 前端构建与网关

```bash
cd frontend && npm ci && npm run build      # 产物 frontend/dist（compose 以只读方式挂载）
docker compose --env-file backend/.env -f docker-compose.yml restart gateway
```

网关行为（`infra/nginx/workbench.conf`）：
- `/api/` → `backend:8000`，**必须**用「服务名 + resolver 的变量转发」
  （`set $api_backend "backend:8000"; proxy_pass http://$api_backend;`）：Docker 内嵌 DNS 只解析容器/服务名，
  不解析 `extra_hosts` 写进 `/etc/hosts` 的名字（`host.docker.internal` 会 502/超时）；而静态上游只解析一次，
  backend 容器重建换 IP 后网关会持续 502。AT-14 已用 `gateway_api_proxy` 检查锁定该行为；
- `/p/<token>/...` → 内部 `/_preview_auth` 请求后端 `/api/v1/preview/authorize?token=...`，
  由后端返回 `X-Preview-Upstream`，再转发；令牌错误或已撤销返回 403（P6-08 实测）；
- 其余路径 `try_files $uri $uri/ /index.html`（SPA 回退）。

## 9. 数据库迁移与升级

迁移由 `migrate` 服务执行（`alembic upgrade head`，配置见 `backend/alembic.ini`，脚本目录 `migrations/`）。
手工执行：

```bash
docker compose --env-file backend/.env -f docker-compose.yml run --rm migrate
docker compose --env-file backend/.env -f docker-compose.yml run --rm migrate alembic current
```

升级步骤（SOP）：

1. `sudo bash infra/host/backup.sh`（升级前必须备份，见第 10 节）；
2. 拉取新版本代码 / 导入新镜像（`docker load` 或 `build`），`.env` 按新版 `.env.example` 补齐；
3. `docker compose ... up -d --no-deps migrate` 或直接 `up -d`（migrate 会先跑）；
4. `docker compose ... up -d` 滚动替换 backend / worker / gateway；
5. 按 7.2 做健康检查 + 页面回归（登录、项目、沙箱、报告）；
6. 失败则按第 11 节回滚。

升级注意（P7-07 要求）：
- 升级前暂停长任务：先 `docker compose stop worker`，等队列中 `RUNNING` 任务结束或 `CANCELLED`；
- 不默认备份 Guest 运行磁盘/内存快照（体积大）；需要保留现场时对个别沙箱单独 `virsh snapshot-create-as`；
- 迁移前确认 `alembic_version` 与代码版本匹配（`migrate` 输出的 `alembic current`）。
- 升级/回滚演练可用 `scripts/p7/upgrade_rollback_evidence.py` 在独立 Compose 栈预演（停 Worker→备份→
  切换镜像→迁移/替换→恢复备份回滚），输出 `result.json` 与时间线，不触碰现网数据。

## 10. 备份与恢复

```bash
# 备份（root）：数据库 custom 格式 + 制品存储 + 可选离线资产 + SHA256SUMS + manifest
sudo bash infra/host/backup.sh
sudo VVP_BACKUP_DIR=/data/vvp-backups VVP_BACKUP_KEEP=14 \
     VVP_ASSETS_DIR=/opt/vvp/artifacts-bin bash infra/host/backup.sh

# 恢复：必须先停机
docker compose --env-file backend/.env -f docker-compose.yml stop backend worker migrate
sudo bash infra/host/restore.sh /var/lib/vvp/backups/vvp-backup-20261214T101500 --stop-services
docker compose --env-file backend/.env -f docker-compose.yml up -d
```

脚本关键行为：
- 备份时 `pg_dump --format=custom` 后立即 `pg_restore --list` 校验（空库/损坏会直接失败）；
- `manifest.txt` 记录时间、主机、git commit、PG 版本、`alembic_version`、目录与文件大小；
- `SHA256SUMS` 覆盖全部备份文件，恢复前 `sha256sum -c` 不通过即拒绝恢复；
- 恢复前生成 `pre-restore-<时间戳>.dump` 快照，可回退；
- 恢复制品存储时旧目录改名为 `storage.bak-<时间戳>`，不直接删除；
- 恢复后核对 `alembic_version` 与行数（users/projects/jobs/sandboxes），不一致会告警。

备份范围与环境变量：`VVP_BACKUP_DIR`、`VVP_BACKUP_KEEP`、`VVP_PG_CONTAINER`（默认 `vvp-pg`）、
`VVP_DB_USER`/`VVP_DB_NAME`（默认 `vvp`）、`VVP_STORAGE_DIR`（默认 `/var/lib/vvp/storage`）、`VVP_ASSETS_DIR`（可选）。

## 11. 回滚

| 场景 | 操作 |
|---|---|
| 镜像升级失败 | `VVP_BACKEND_IMAGE=vvp/platform-backend:<旧tag>` 后 `docker compose ... up -d --no-build`（旧镜像需保留） |
| 数据库迁移失败 | 停 backend/worker → `restore.sh <升级前备份>` → 回退代码/镜像 → `up -d` |
| 网关配置问题 | `docker compose ... restart gateway`，先 `docker exec -it <gateway> nginx -t` 验证语法 |
| Agent 升级异常 | `install-agent.sh --binary <旧二进制>` 重装；token 文件不变可保持注册有效 |
| 存储目录损坏 | `restore.sh --files-only <备份>`，旧目录自动保留为 `storage.bak-<ts>` |

## 12. 故障排查（含已实测的坑）

1. **PowerShell 会破坏带引号的远程命令**
   `docker exec ... bash -lc "<含 $()/|/\"/$ 的命令>"` 在 PowerShell 下被本地解析。统一做法：
   写脚本文件 → `docker cp` 进容器 → 在容器内执行脚本（本手册所有脚本都按此验证）。
2. **Windows 宿主必须显式后台启动 dockerd**
   在 WSL / 容器内以 `sudo sh -c 'nohup dockerd >/var/log/dockerd.log 2>&1 &'` 启动；
   否则 `docker` 命令报 `Cannot connect to the Docker daemon`。
3. **docker 组权限**
   普通用户需加入 `docker` 组并重新登录（`sudo usermod -aG docker $USER`），否则每次都要 `sudo`。
4. **systemd 单元文件换行**
   Windows 克隆的仓库可能带 CRLF，`systemd` 会解析失败；`install-agent.sh` 已统一 `sed 's/\r$//'`，
   手工维护时请用 `printf '%b\n'` 或 `sed` 去掉 CR（日志中表现为 `undefined ` 之类异常）。
5. **Nginx 必须运行在自定义网络**
   `workbench.conf` 依赖 `resolver 127.0.0.11`；在默认 bridge 网络该地址不存在，
   表现为 `/api/` 502 或预览 502。compose 已固定 `vvp-net`。
6. **relay 端口与 SSH 端口冲突**
   relay 池 22000-22199 不得包含 Guest SSH 端口（默认 22）或宿主已占用端口；
   `preflight.sh` 会在池内有监听时直接 FAIL。发布时窗口 `22000-22199` + Agent `22200`。
7. **`127.0.0.1:<relay>` 访问 Guest 会超时**
   Guest 服务在容器的 netns 内，必须经网关/宿主映射地址访问（P4 已实测）。
8. **Guest 内 docker0 与宿主 172.17.0.0/16 冲突**
   会导致转发失效，需要时调整 Guest 内 docker 网段或宿主网桥（见 `docs/POC.md` 第 10 节）。
9. **Agent 升级后旧沙箱缺 iptables 规则**
   既有沙箱不会自动补链，需重建或执行 `scripts/p0/patch_isolation.sh`。
10. **`/readyz` 失败但 `/healthz` 正常**
    说明数据库不可用：检查 `postgres` 容器健康检查、`VVP_DATABASE_URL` 密码是否需 URL 编码、`migrate` 是否成功。
11. **前端 404 / 空白**
    `frontend/dist` 未构建或未挂载；确认 `ls frontend/dist/index.html` 存在后重启 gateway。
12. **端口被占用**
    `ss -lntp | grep -E ':(8000|8088|55432|22200)\b'`；`preflight.sh` 会检查 22000-22199 与 8088。

## 13. 部署验收清单

- [ ] `preflight.sh` 退出码 0（或仅剩可接受 WARN）
- [ ] `docker compose ... config` 无错误（证据：`artifacts/test-evidence/p7-06-deploy/compose-config.txt`）
- [ ] `systemctl status vvp-host-agent` active，`/v1/ping` 通
- [ ] 平台「执行节点」状态 ONLINE，能力与 relay 端口池正确
- [ ] `/healthz`、`/readyz`、`/metrics` 正常；`/` 返回 200
- [ ] `backup.sh` 成功且 `sha256sum -c SHA256SUMS` 通过；按恢复流程演练一次（`restore.sh`）
- [x] 升级与回滚各演练一次（镜像 tag 切换）：本机独立 Compose 栈 14/14（`artifacts/test-evidence/p7-07-upgrade-rollback/`，
  2026-12-15）；目标 Linux 主机用真实新版本镜像重跑 `python scripts/p7/upgrade_rollback_evidence.py`
  （脚本使用独立 project/端口 18000/18088/55434 与临时卷，结束 `down -v`，不触碰现网）
- [ ] 稳定性观测 ≥24h：`VVP_SOAK_SECONDS=86400 python scripts/p7/soak_evidence.py`（或等价监控），
  要求容器无重启、队列不积压、存储不低水位、Worker 心跳新鲜；本机已跑 9.5 分钟基线（`p7-soak/` 8/8）

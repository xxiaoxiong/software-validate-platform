# Linux 部署和运维

## 前提和边界

控制面离线包仅面向 Linux AMD64。已使用 Ubuntu 22.04 和 24.04 KVM 虚机进行验证。ARM64 属于受隔离的模拟目标。目标主机须核对 CPU、磁盘、可用网段、端口、时钟、依赖许可和备份策略。单独的计算节点需启用虚拟化、KVM、libvirt、QEMU system、qemu-img、cloud-localds 或 genisoimage、ssh-keygen、可用的 libvirt 网络与 iptables。先执行 `sudo bash infra/host/preflight.sh` 并逐项解决不满足的条件。控制面单独运行时不要求本机 KVM。

## 安装与检查

将可信发行目录完整复制至目标机，包含 platform-images.tar、platform-bundle.tar.gz、offline-deploy.sh、SHA256SUMS。先对照独立渠道提供的清单摘要，再在该目录执行以下命令。校验清单只能检测文件变化，不能代替发行签名。

```bash
sha256sum --strict -c SHA256SUMS
sudo bash offline-deploy.sh .
cd /opt/vvp-deploy
sudo docker compose --env-file backend/.env ps
sudo docker compose --env-file backend/.env exec -T backend alembic current
curl -fsS http://127.0.0.1:8000/readyz
curl -fsS http://127.0.0.1:8000/metrics
```

已有 Docker 时使用原服务及 Compose v2。全新系统上脚本会安装 Docker 27.5.1 与 Compose 2.32.4、配置容器转发和 systemd 自启，仅在专用且获准的服务器执行。离线镜像为 PostgreSQL 16、nginx 1.27 与 vvp/platform-backend:1.0.0。先完成 migrate，检查迁移头、Worker 心跳和容器健康。初次随机生成的密码必须安全交接并轮换。重复安装保留现有配置和管理员。

第一次可通过环境变量设置 VVP_INSTALL_DIR、VVP_NET_SUBNET、VVP_PG_PORT、VVP_API_PORT、VVP_GATEWAY_PORT、VVP_PREVIEW_PORT、VVP_PREVIEW_PUBLIC_BASE。已有实例编辑受保护的 backend/.env，再运行 `sudo docker compose --env-file backend/.env up -d --no-build --wait`。默认 API、数据库、工作台、预览绑定 127.0.0.1，分别为 8000、55432、8088、8089。远程运维可在客户端使用 `ssh -N -L 8088:127.0.0.1:8088 -L 8089:127.0.0.1:8089 user@server`。面向团队时用 TLS 反向代理两个不同源，保留 WebSocket 升级且禁用 SSE 缓冲，不记录查询串或预览路径。配置 VVP_PREVIEW_PUBLIC_BASE 为浏览器可达的预览源。

## 接入执行节点

1. 先做主机前检。将 vvp-host-agent-linux-amd64 和安装脚本、systemd 单元复制到同一目录结构，使用 `sudo bash infra/host/install-agent.sh --binary artifacts/bin/vvp-host-agent-linux-amd64 --no-tcp`。同机直接访问 Unix Socket 须将 /run/vvp 以受控方式挂载给后端与 Worker，并核对组权限。默认 Compose 未挂载此目录。
2. 容器或分机可用 `--tcp <专用管理地址>:22200` 代替 --no-tcp，保护 /etc/vvp/agent.token，仅允许可信管理网内后端、Worker 访问。TCP Bearer 未提供加密，跨机必须有可信加密通道。不得暴露至公网。控制面与网关还须能访问节点 relay 范围，具体端口以能力同步结果为准。管理端注册 tcp://地址:22200、令牌和节点名，再同步。VVP_SANDBOX_SSH_HOST 和 VVP_PREVIEW_BACKEND_HOST 分别由容器 SSH 和 nginx 使用，后者应为可解析的 Docker 名或 IP。多节点可由管理员在注册 API 提交 relay_host。
3. 在 /var/lib/libvirt/images 放置有使用许可且校验过的只读基础镜像，同步允许列表，按来源、版本、架构和实际 SHA-256 登记。独立验证开机、实例 SSH 身份和采集后填写证据引用。禁止用未验证镜像直接创建业务沙箱。旧实例若缺少主机公钥应重建。
4. TCG 必须在经批准、无生产网络与秘密的外层隔离 VM 内使用独立控制面，设置 VVP_AGENT_TCG_ISOLATED=1 仅表明部署者已落实物理边界。需要 AAVMF、qemu-system-aarch64 与 ARM64 基础镜像。通过控制面和 Worker 的 VVP_TCG_TRUSTED_SHA256 设置获准制品的小写 SHA-256，多个用逗号分隔。默认拒绝。管理员仅能执行本人审核的配方。开发机的特权实验容器不得搬到共享生产宿主。

## 备份与恢复

先停止接单、等待无活动任务、清理沙箱。通过独立密钥管理保存 JWT 密钥、数据库密码和节点令牌，遗失会导致已封装的令牌不可解密。另存基础镜像、校验清单和离线包，备份不含运行中虚机、临时 SSH 私钥。下列命令适用于默认命名，在 /opt/vvp-deploy 运行。自定义资源需显式配置 VVP_PG_CONTAINER、VVP_DB_USER、VVP_DB_NAME、VVP_STORAGE_DIR。

```bash
sudo docker compose --env-file backend/.env stop gateway worker backend
sudo bash infra/host/backup.sh
# 仅恢复演练或授权回滚时执行下一行，覆盖当前数据库
sudo bash infra/host/restore.sh /var/lib/vvp/backups/<已校验的备份目录> --stop-services
sudo docker compose --env-file backend/.env up -d --no-build --wait
```

恢复后复核数据库迁移头、项目、制品和报告摘要、健康与预览。升级前保留旧版包、配置和一致备份。迁移不兼容时停机恢复旧包及其配套备份。禁止两版 Worker 同时领取任务。对 NEEDS_MANUAL_RECOVERY 必须检查域、overlay、端口、部署步骤与事件后再决定清理或重做。监控 /metrics、日志轮转和磁盘余量，数据库不可用时 /readyz 返回 503，/healthz 仅表示进程存活。

# 软件交付环境仿真与兼容性验证平台

当前状态为工程样例验证，正式业务验收受阻。第三轮（V3）工作台与交付闭环文档见 [V3 交付报告](docs/v3/FINAL_DELIVERY.md)、[V3 任务进度](docs/v3/PROGRESS.md)、[V3 证据说明](docs/v3/TEST_EVIDENCE.md) 和 [V3 支持矩阵](docs/v3/SUPPORT_MATRIX.md)；第二轮（V2）历史材料见 [V2 交付报告](docs/v2/FINAL_DELIVERY.md)、[V2 任务进度](docs/v2/PROGRESS.md)、[V2 证据说明](docs/v2/TEST_EVIDENCE.md) 和 [V2 支持矩阵](docs/v2/SUPPORT_MATRIX.md)。第一轮（V1）材料归档在 [docs/history](docs/history)。源码库包含任务书，离线包仅含运行所需素材与部署、用户指南。

## 从 GitHub 源码构建

仓库保留源码、依赖清单、迁移、配置示例和可公开复用的测试输入。运行库、实验记录、私钥、基础镜像、离线包、编译结果和 node_modules 仅在本机保留。文档中指向 artifacts 的链接需要配套的授权归档。请勿将开发机上的 .env 或 var 目录复制进新部署。

在 Linux AMD64 使用 Bash、Go 1.24、Node.js 22 和 npm，从仓库根目录运行以下命令。构建脚本通过 npm ci 按锁文件重装依赖，并生成 frontend/dist、Linux amd64 与 arm64 采集器以及 amd64 Host Agent。Compose 网关依赖构建后的静态目录。

```bash
bash scripts/ci/build.sh
cp -n backend/.env.example backend/.env
# 在 backend/.env 中设置独立的随机密钥、数据库凭据及本机端口
docker compose --env-file backend/.env config --quiet
docker compose --env-file backend/.env up -d --build --wait
```

执行节点、镜像、产品制品及离线依赖需要按 [部署指南](docs/v3/DEPLOY.md) 单独准备（历史版本见 [docs/history/DEPLOY.md](docs/history/DEPLOY.md)）。构建脚本不启动特权容器。Windows 开发机可在 WSL2 中使用上述 Linux 构建流程。

### 自动检查

GitHub Actions 在 push 和 pull request 时使用独立 PostgreSQL 16 服务运行检查。手动复测使用 Python 3.12 虚拟环境，安装 `python -m pip install -r backend/requirements-dev.txt`，将 `VVP_TEST_DATABASE_URL` 设为独立临时库的 `postgresql+psycopg://用户:密码@主机:端口/vvp_test`，然后运行 `bash scripts/ci/check.sh`。测试会重建该库的 public schema。禁止指向业务数据库。

fixtures/schema 仅保留本轮真实契约规则与复现计划的测试字段，移除了执行节点详情和容量记录。常规 CI 不需要私有实验归档。真实 KVM、隔离 TCG 和业务验收另见 [V3 实测说明](docs/v3/TEST_EVIDENCE.md) 与 [V2 实测说明](docs/v2/TEST_EVIDENCE.md)。

## 在干净的 Linux AMD64 主机安装

使用专用主机。目标端需 Python 3、tar、sha256sum、systemd 以及支持容器网络的内核。在可信渠道核对发行摘要后，将 artifacts/offline 中的四个文件一起传至目标机，在该目录执行以下命令。

```bash
sha256sum --strict -c SHA256SUMS
sudo bash offline-deploy.sh .
cd /opt/vvp-deploy
sudo docker compose --env-file backend/.env ps
sudo docker compose --env-file backend/.env exec -T backend python -m app.cli create-project --key delivery --name 交付验证
```

首次安装保管好随机管理员密码。工作台默认在 http://127.0.0.1:8088/ ，应用预览单独使用 8089。远程端请转发对应端口，或按 [部署指南](docs/v3/DEPLOY.md) 配置控制面、路径预览与应用独立源三个隔离的 HTTPS 源。数据库初始化、API、Worker 和工作台就绪后，还需接入经过验证的执行节点及合法基础镜像。

## 本机开发与复测

本次专用项目由 docker-compose.yml 与 infra/lab-node/compose.override.yml 共同定义。本机配置存在忽略的 artifacts/work/local.env 及 run.env。凭据只用于本次实例，不分发或提交这两个文件。项目内运行 PowerShell 脚本 `./scripts/ci/local.ps1 -Action Status` 查看服务，`-Action Start` 恢复已创建的专用节点与控制面，`-Action Check` 在独立测试库运行检查。请勿加载历史 backend/.env。

测试与构建输出统一位于 artifacts。离线包由 `python scripts/p8/package_offline.py` 生成，需要先构建前端、后端镜像、两种架构采集器及 AMD64 Agent，准备对应 Docker/Compose 静态包。请勿将运行库、基础镜像、私钥或历史日志整体打包。使用 [V3 用户指南](docs/v3/USER_GUIDE.md)（历史版：[V2 用户手册](docs/v2/USER_GUIDE.md)）从客户环境画像开始验证。

# 软件交付环境仿真与兼容性验证平台

当前状态为工程样例验证，正式业务验收受阻。请先读 [交付报告](docs/FINAL_DELIVERY.md)、[任务进度](docs/PROGRESS.md)、[证据说明](docs/TEST_EVIDENCE.md) 和 [支持矩阵](docs/SUPPORT_MATRIX.md)。源码库包含任务书，离线包仅含运行所需素材与部署、用户指南。

## 在干净的 Linux AMD64 主机安装

使用专用主机。目标端需 Python 3、tar、sha256sum、systemd 以及支持容器网络的内核。在可信渠道核对发行摘要后，将 artifacts/offline 中的四个文件一起传至目标机，在该目录执行以下命令。

```bash
sha256sum --strict -c SHA256SUMS
sudo bash offline-deploy.sh .
cd /opt/vvp-deploy
sudo docker compose --env-file backend/.env ps
sudo docker compose --env-file backend/.env exec -T backend python -m app.cli create-project --key delivery --name 交付验证
```

首次安装保管好随机管理员密码。工作台默认在 http://127.0.0.1:8088/ ，应用预览单独使用 8089。远程端请转发两个端口或按 [部署指南](docs/DEPLOY.md) 配置两个独立的 HTTPS 源。数据库初始化、API、Worker 和工作台就绪后，还需接入经过验证的执行节点及合法基础镜像。

## 本机开发与复测

本次专用项目由 docker-compose.yml 与 infra/lab-node/compose.override.yml 共同定义。本机配置存在忽略的 artifacts/work/local.env 及 run.env。凭据只用于本次实例，不分发或提交这两个文件。项目内运行 PowerShell 脚本 `./scripts/ci/local.ps1 -Action Status` 查看服务，`-Action Start` 恢复已创建的专用节点与控制面，`-Action Check` 在独立测试库运行检查。请勿加载历史 backend/.env。

测试与构建输出统一位于 artifacts。离线包由 `python scripts/p8/package_offline.py` 生成，需要先构建前端、后端镜像、两种架构采集器及 AMD64 Agent，准备对应 Docker/Compose 静态包。请勿将运行库、基础镜像、私钥或历史日志整体打包。使用 [用户手册](docs/USER_GUIDE.md) 从实测快照开始验证。

# 第二轮支持与证据范围

当前工程环境为 Windows 11、Docker Desktop/WSL2、PostgreSQL 16 以及授权的 libvirt/KVM 执行节点。三种桌面尺寸通过实际 Chrome 操作。源镜像、运行记录与下载摘要保存在项目的可审查证据目录。

|系统与后端|启动与复采|配置与执行|范围|
|---|---|---|---|
|Ubuntu 22.04.5，AMD64 KVM|核验镜像 SHA-256、启动、固定 SSH 身份、采集快照和清理，内核 5.15.0-208-generic|x86-64-v2/v3 CPU 指令实测。时区及 vm.swappiness 重启后保持。原生与 Docker 独立 Guest 样例|本机授权 KVM 节点。[镜像校验](../../artifacts/v2/test-evidence/browser-image.json) · [CPU](../../artifacts/v2/test-evidence/cpu-baselines.json)|
|Ubuntu 24.04.5，AMD64 KVM|真实启动及复采，内核 6.8.0-155-generic。干净控制面离线安装、重启和实际 Chrome 共 29 项通过|实测迁移头 2ab7f360c239、备份恢复、替换端口、十个入口与实际环境导入。样例应用的签验依赖 Ubuntu 22.04 链路|受控虚拟化 Linux。[本轮 Ubuntu 24.04 证据](../../artifacts/v2/test-evidence/clean-linux-noble/result.json)|
|Ubuntu 22.04.5，ARM64 TCG|独立隔离容器及外层 KVM，内层实测 aarch64 和 5.15.0-208-generic，SSH、采集、启动、停止、重置与清理|受信 Python 样例 HTTP 和实际持久写入通过，始终标记 DEGRADED|功能诊断。物理 ARM、性能与硬件能力仍需独立实测。[隔离诊断](../../artifacts/v2/test-evidence/arm64-tcg/result.json)|
|国产 Linux、物理 ARM、客户硬件|等待合法镜像、授权节点、CPU/内核与环境采集|等待实际包管理生态与交付适配实测|正式客户范围 BLOCKED|

|交付方式|运行与网络边界|实际签验|
|---|---|---|
|离线 Docker Compose|Ubuntu AMD64 KVM 通过离线 Docker 引擎和镜像加载，Nginx 样例的自动检查和受控预览访问通过|工程样例签验 PASS_IN_SCOPE。[报告证据](../../artifacts/v2/test-evidence/browser-docker.json)|
|原生 Python/SQLite|Ubuntu AMD64 KVM 独立部署，实际浏览器写入计数并刷新保留|工程样例签验 PASS_IN_SCOPE。[报告证据](../../artifacts/v2/test-evidence/browser-validation.json)|
|实际客户 Docker/原生包|待两类交付包、离线依赖、对应契约与脱敏报告；RPM 与公司多容器生产组合尚需实测|待指定验收人员和真实业务步骤，正式发布 BLOCKED|

干净 Ubuntu 22.04.5 Linux Guest 的控制面离线安装、备份恢复、改端口、重启和 Chrome 复测共 29 项通过。生产目标为独立物理 Linux 节点，部署与授权独立验收。[清洁部署](../../artifacts/v2/test-evidence/clean-linux-browser/result.json) · [复测入口](TEST_EVIDENCE.md)

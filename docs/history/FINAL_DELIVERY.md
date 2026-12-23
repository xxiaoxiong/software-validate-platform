# 研发交付报告 · 2026-12-16

**工程闭环已验证（样例），真实业务验收待完成。首期停止条件未满足，不能批准正式发布。**

基线为 [Trae 研发实施任务书 v1.0](软件交付环境仿真与兼容性验证平台_Trae研发实施任务书_v1.0.md)。本轮从 main 7d795201 的干净工作区开始，在授权开发机完成仓库核查、实机复测、修复和离线部署验证。未变更任务书。P0–P7 共 68 条，其中 21 项 PASS、46 项 IN_PROGRESS、1 项 BLOCKED。连同 P8 的 14 项，结果见 [逐项进度](PROGRESS.md)。验收脚本实际退出码为 2。

|P8 状态|数量|范围|
|---|---:|---|
|PASS|10|AT-01 至 06、09、11、12、14。各项受下述实测环境约束|
|BLOCKED|3|AT-07 缺公司 Docker 制品，AT-08 缺公司原生制品，AT-10 缺人工签验|
|IN_PROGRESS|1|AT-13 仍缺完整宿主命令注入专项，接口参数拒绝仅为部分证据|
|FAIL|0|当前索引无失败项。历史失败、预期负向及未测场景分别保留|

实际脱敏客户报告与公司契约也未提供。当前客户侧输入为实验环境真实采集。预检、复现、执行、自动检查与人工结论独立。[样例报告](../artifacts/test-evidence/p8-acceptance/report-download.html) 维持 INCOMPLETE，下载字节与目录摘要一致。不得依靠 HTTP 成功或脚本通过签发产品兼容结论。

## 一、如何运行

**本机**　[工作台](http://127.0.0.1:8088/) 已返回 200，API 8000、预览 8089、PostgreSQL 55432 仅绑定回环。backend、worker、postgres、gateway 健康。出于临时特权节点的授权范围，任务结束后停止 vvp-lab，保留项目卷、基础镜像与可恢复的实例。新建任务前先从项目根目录运行以下 PowerShell 命令。管理账号 admin 使用本机忽略文件 artifacts/work/run.env 内的 VVP_ADMIN_PASSWORD，勿复制进报告。

```powershell
./scripts/ci/local.ps1 -Action Start
./scripts/ci/local.ps1 -Action Status
```

Start 已实测恢复 libvirt、Agent 和 Compose，并在恢复后完成两台新 Guest 的隔离验证。只查看历史数据不需启动特权节点。状态页可能保留上次节点能力，执行前以实际连通性为准。结束后先确认没有活动任务且 `docker exec vvp-lab virsh list --all` 无域，再运行 `docker stop vvp-lab`。不得清除其他 Docker 资源。

**Linux AMD64**　传输 [离线目录](../artifacts/offline/) 内四件套，在专用干净主机按 [README](../README.md) 和 [运维指南](DEPLOY.md) 执行。SHA256SUMS 自身 SHA-256 为 `de40556ee3953f03d6c99d67f4218bb9178a5a96e7944d41437925e2da83524f`，本轮三项内容校验均通过。先部署控制面，再为执行节点验证硬件虚拟化、libvirt、网络和密钥，登记镜像与资源配额。服务器环境应重新分配网段、主机、端口与 ID，独立生成凭据。不要移植开发机数据库或特权节点配置。离线包仅含运行所需材料与操作指南，本报告、验收归档及 Guest 基础镜像单独保管。重建 Docker 导出包须重新核对清单及复测。

## 二、研发改动与实测

|领域|实际变更与观察|
|---|---|
|项目底座|增加 Worker 就绪、独立测试库保护、上传锁、租约及尝试一致性。任务中断后转 NEEDS_MANUAL_RECOVERY，排队取消同步释放未分配的沙箱记录，重复取消拒绝。Windows Python 3.11 与 Linux Python 3.12 各 78 项通过。Go vet/test、Ruff、前端构建通过|
|采集与匹配|普通权限断网采集 95 项，amd64、arm64 单文件均在 Guest 运行。修复附加路径丢失默认项、ARM 错用 x86 基线。架构错配阻断，关键事实缺失未验证。CPU 能力隐藏与实际执行分列|
|仿真|真实 KVM 双 CPU 档位及两版 Ubuntu。Agent 核验实际 KVM 能力，固定 SSH 主机密钥，隔离网络失败时拒绝继续。ARM64 在无外网 KVM 外层内完成 TCG 系统启动、原生部署、HTTP 读写、停启、重置与 SSH 重连、销毁，32/32，复现 DEGRADED|
|部署|独立 Guest 运行 nginx Compose 和 Python/SQLite systemd。缺依赖、端口冲突、服务退出、健康检查失败均有失败证据。ARM 首次复测 systemd 已启动但 HTTP 未就绪，配方加入真实 HTTP 就绪等待后重跑。服务可用性由实际响应验证|
|工作台|修复管理与验证接口、预览分源、终端授权、SFTP 路径限制和报告字节一致性。Chrome 158 加载十个页签，实测文件、终端及原生应用写入 0→1、刷新持久化、撤销后 403。未覆盖所有页面编辑交互|
|权限与可靠性|105 项权限策略检查，另测 Agent 三个未声明字段返回 400、预览附加 URL 返回 422。默认出站超时，指定 /32 与端口才写入成功。恢复 44/44、可观测性 17/17。并发 1、2、4 台成功，第五台超额拒绝。磁盘测试为配额不足|
|Linux 部署|全新 Ubuntu 22.04.5、24.04.5 KVM Guest 各 28/28。覆盖离线安装、迁移、健康、登录、浏览器、备用端口、幂等安装、数据库备份恢复及系统重启。仅证明两种虚拟 Linux 控制面部署|

### REST 目录补充复核

从运行中的 /api/openapi.json 读取 85 个路径。按项目作用域、参数名及文件上传子路径归一后，第 13.1 节列举的 39 个方法与路径组合均存在。管理员读取 19 个项目一级 GET 端点均返回 200。10 个声明分页的端点在每页 1 条时检查前两页，页大小 0 均被拒绝。成员、客户、环境档案、产品、镜像、模板、预览会话、资源、矩阵未声明标准分页参数，其中资源等聚合接口须逐项评估。此复核不证明写操作、编辑、权限和全部分页完备。[补充实测记录](../artifacts/api-review/inventory.json) 单列于已封存的批次之外。

## 三、交付物核查

1. 源码及依赖配置在 backend、frontend、collector、host-agent。构建产物见 [bin](../artifacts/bin/)，含两架构采集器与 AMD64 Host Agent。具体摘要见 [清点记录](../artifacts/test-evidence/local-20261215/inventory.txt)。锁定依赖的全量许可证与供应链审核未完成。
2. Linux 包含平台镜像、运行包、安装脚本和清单。仓库提供 docker-compose.yml、backend/.env.example、数据库迁移、infra/host 和专用实验配置。生产 Host Agent 的独立物理安装与最小权限仍待验证。
3. [数据契约](../schemas/) 含画像与字段、部署契约、兼容规则、CPU 字典和复现计划。真实样例包括 fixtures/smoke/app.py、artifacts/bin 下的 nginx 归档、scripts/p5/deployment_evidence.py 与 scripts/p4/tcg_api_inner.py 中的配方。
4. [用户手册](USER_GUIDE.md)、[运维手册](DEPLOY.md)、[决策记录](ADR.md)、[PoC 与容量](POC.md)、[支持组合](SUPPORT_MATRIX.md)、[进度](PROGRESS.md) 与 [复测说明](TEST_EVIDENCE.md) 随源码交付。
5. [验收索引](../artifacts/test-evidence/p8-acceptance/acceptance-index.json) 核查 97 条引用，无缺失。[证据归档](../artifacts/evidence-20261215.zip) 含 579 份文件及摘要清单，已复验。artifacts 未纳入 Git，克隆代码时需单独转交授权的包与证据。不得整体分发 artifacts/work。

## 四、遗留风险与关闭条件

- **业务验收**　取得两类正式交付包、各自版本契约、校验摘要、合法镜像、实际脱敏客户报告与验收清单。按真实报告重新导入、预检，分别创建无污染 Guest 部署，复核漂移及自动检查。由指定业务人员通过受控预览验收并记录身份、逐项结论与证据，归档新报告。现有样例索引不能直接签发正式结论。
- **安全**　AT-13 及 P7-01 需在授权范围完成专项审查、恶意归档防护与完整权限回归。开发节点为特权容器，只允许内部可信实验。TCG 只跑已核对摘要的可信样例，不可用于不可信租户。跨机需独立认证、隔离、密钥管理与 HTTPS。历史版本曾跟踪 backend/.env、沙箱私钥和三份日志，本轮已取消跟踪，原件留在本地，未改写 Git 历史。应轮换仍有效的旧凭据，审查历史副本后再对外分发。
- **工程缺口**　补齐 Guest 大文件分片、接口编辑与分页、复杂向导和权限态、全格式制品与组合规则、多节点容量、水位与持续运行、实际磁盘写满、强制清理、跨版本升级回滚和依赖许可审计。详见 68 条任务状态。上述事项不能由业务材料到位自动关闭。
- **外部环境**　需要获授权的目标服务器及客户硬件，验证实际内核、国产系统、CPU 指令、包管理器与设备。当前未验证物理 ARM/KVM、国产系统或性能。TCG 正常工作不能替代这些检查。
- **资源边界**　本轮只使用项目内文件、专用 Docker 网络/卷和授权虚机。未更改 Windows 防火墙或其他业务服务。收尾时无实验 domain、实例 overlay 或项目转发规则，节点内保留两份基础盘和默认 libvirt 网络。参见 [最终服务状态](../artifacts/test-evidence/local-20261215/final-status.txt)。

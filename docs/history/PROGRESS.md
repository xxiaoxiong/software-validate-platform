# 实施进度 · 2026-12-15 批次

基线为同目录 Trae 研发实施任务书 v1.0，起点 7d795201。表内按任务编号逐条核查，PASS 限本轮已验证范围，IN_PROGRESS 表示子项尚缺代码或实测，BLOCKED 需外部条件。各节注明代码位置和证据目录，复测命令见 [测试证据](TEST_EVIDENCE.md)。不沿用前次机器的 PASS。

## P0 可行性

scripts/p0、collector、host-agent。详见 [实测记录](POC.md) 和 [技术决策](ADR.md)。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P0-01|PASS|仓库、WSL、KVM、容器、磁盘及工具链盘点，local-20261215
P0-02|PASS|真实 domain XML、overlay、SSH、删除，p0-02-kvm-v3
P0-03|PASS|v2/v3 指令可见性与执行差异，p0-03-kvm-v2
P0-04|PASS|系统级 ARM64、安装与 HTTP，p0-04-arm64-tcg
P0-05|PASS|两种部署路径实跑，p5-deployment、p8-at08-fresh-guest
P0-06|PASS|管理网、特定依赖、预览、外层隔离，p0-06-isolation、p4-tcg-lifecycle
P0-07|PASS|上游许可与集成取舍，ADR 01
P0-08|PASS|Jammy/Noble 初始化比较，p0-08-ubuntu2404
P0-09|IN_PROGRESS|p7-04-concurrency 与 PoC 试点估算，缺真实 GB 包峰值和完整 TCG 磁盘增量曲线

## P1 项目与任务

backend/app 下 api、storage、jobs、worker_health，docker-compose.yml、scripts/ci。证据 local-20261215、linux-ci-parity、p7-01-security、p7-03-reliability、p7-04-concurrency。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P1-01|PASS|迁移、双端测试、构建、健康检查和本地恢复入口
P1-02|IN_PROGRESS|四角色与跨项目拒绝有实测，未穷举所有对象详情和编辑接口
P1-03|PASS|两套新库迁移及真实业务链路落库，at14-clean-guest
P1-04|IN_PROGRESS|分片锁、断点续传、摘要、路径保护，仍需多文件 GB 级回收压力验证
P1-05|IN_PROGRESS|并发认领、租约过期禁止重放、取消终态通过，长时间等待和全部超时分支待测
P1-06|IN_PROGRESS|第五台拒绝与回收已验证，跨节点混合后端并发未覆盖
P1-07|IN_PROGRESS|事件权限与持久化通过，断线补取和全日志索引未逐项验收

## P2 环境画像

collector、schemas、backend/app。证据 p0-collector、p4-07-gate、p8-acceptance、p6-workbench-ui。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P2-01|PASS|Schema、字典及真实报告导入校验
P2-02|IN_PROGRESS|双架构单文件执行，普通权限断网采集，深度模式逐项权限与超时待补
P2-03|IN_PROGRESS|九域事实含缺失状态，补充路径保留默认项，发行版矩阵不全
P2-04|IN_PROGRESS|白名单与证据敏感字段检查，缺实际客户复核
P2-05|PASS|实采报告导入、快照留存、重复内容校验
P2-06|PASS|快照差异接口与浏览器实测，42/43 有 5 项变化
P2-07|IN_PROGRESS|普通用户、容器、双架构已覆盖，老系统与更多缺命令场景待扩充

## P3 兼容性

schemas、backend/app/compatibility、api/products。证据 p8-acceptance、p4-07-gate、p4-tcg-lifecycle、p5-deployment。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P3-01|IN_PROGRESS|产品、版本、镜像与 ELF 实跑，制品全格式未覆盖
P3-02|IN_PROGRESS|真实架构识别及摘要核对，OCI 多平台与复杂 Compose 待测
P3-03|IN_PROGRESS|契约发布和版本绑定，表单完整编辑流程待测
P3-04|IN_PROGRESS|基础规则命中可追踪，RPM、Debian 边界与跨版本行为需扩测
P3-05|IN_PROGRESS|修正 ARM 误用 x86 基线，实测 AVX2 等，未覆盖目标国产 CPU
P3-06|PASS|阻断架构错配，缺失关键项保留 UNVERIFIED
P3-07|IN_PROGRESS|预检到真实计划可执行，L1–L4 全路由未逐项验收
P3-08|IN_PROGRESS|组合规则有测试，SELinux、XFS 与容器组合需真实节点

## P4 执行与沙箱

host-agent、backend/app/sandbox、api/sandbox。证据 p4-e2e、p4-09-terminal-ws、p4-07-gate、p4-tcg-lifecycle、p7-03-reliability。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P4-01|PASS|KVM 与受限 TCG 实际生命周期、节点能力按实例检查
P4-02|IN_PROGRESS|本地 socket 和受控实验 TCP，正式 Linux 最小权限部署待复核
P4-03|IN_PROGRESS|官方 cloud image 与验证约束，ISO、golden image 全链路未验
P4-04|IN_PROGRESS|独立 overlay、重建、重置、删除，克隆及引用保留全路径未验
P4-05|IN_PROGRESS|CPU、内存、网络和磁盘可配置，复杂文件系统及内核变更待补
P4-06|PASS|实例密钥、固定 Host Key、SSH/SFTP、重启重连
P4-07|PASS|同镜像 VERIFIED、近似 DEGRADED、系统冲突 BLOCKED
P4-08|PASS|默认拒绝、精确授权、同伴与管理网隔离及映射清理，p0-06-isolation
P4-09|IN_PROGRESS|真实文件和终端授权通过，Guest 文件仍限 64 MiB，缺分片
P4-10|IN_PROGRESS|重启对账、释放和孤儿检查，长期 TTL 及强制清理故障待测

## P5 部署与检查

backend/app/execution、jobs、fixtures/smoke。证据 p5-deployment、p8-at08-fresh-guest、p4-tcg-lifecycle。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P5-01|IN_PROGRESS|版本化配方及实际参数绑定通过，复杂组合与回滚路径待补
P5-02|PASS|两种适配器经 Worker 在独立 Guest 执行
P5-03|IN_PROGRESS|离线加载、Compose 启动和检查通过，缺公司包及其他引擎版本
P5-04|IN_PROGRESS|systemd 样例及 ARM dpkg 实跑，RPM 与公司安装流程未验
P5-05|IN_PROGRESS|HTTP、端口、容器、进程、退出故障通过，TLS 与长周期重启阈值待测
P5-06|IN_PROGRESS|复采及稳定漂移样例通过，升级内核等高影响漂移待测
P5-07|IN_PROGRESS|失败日志、修复后新尝试与租约保护，全部中途取消和短凭据销毁待验

## P6 工作台

frontend/src、infra/nginx、backend/app/reports。证据 p6-workbench-ui、p8-at08-fresh-guest、p8-acceptance、p7-01-security。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P6-01|IN_PROGRESS|真实 API 总览加载，资源、失败原因各状态未全验
P6-02|IN_PROGRESS|真实画像与差异截图，筛选组合待测
P6-03|IN_PROGRESS|产品、制品链路实跑，复杂规则及配方表单待测
P6-04|IN_PROGRESS|修复计划接口，向导全交互分支尚未逐项验收
P6-05|IN_PROGRESS|详情、文件、终端与生命周期已测，长任务交互待测
P6-06|IN_PROGRESS|管理页真实数据与节点能力，全部配置的编辑、分页待补
P6-07|IN_PROGRESS|浏览器十页加载，错误与权限态未全覆盖
P6-08|IN_PROGRESS|分源、授权访问及撤销 403 已测，复杂应用代理兼容待验
P6-09|BLOCKED|浏览器真实写入及刷新已测，缺业务人员签验
P6-10|IN_PROGRESS|HTML 下载及 SHA-256 一致，真实签验后完整报告待验
P6-11|PASS|执行成功与人工未验独立，未验报告为 INCOMPLETE
P6-12|IN_PROGRESS|模板 v2 重建，矩阵及知识库完整编辑流程待验

## P7 运维与质量

infra、scripts/ci、scripts/p7。证据 p7-01-security、p7-03-reliability、p7-04-concurrency、p7-05-observability、at14-clean-guest、at14-ubuntu2404。

|编号|状态|本轮结果与未尽项|
|---|---|---|
P7-01|IN_PROGRESS|105 项策略与额外字段拒绝通过，未完成宿主命令注入及恶意归档专项
P7-02|IN_PROGRESS|实测挂载、路由、外层限额，正式节点最小权限尚需审查
P7-03|IN_PROGRESS|Worker 中断、Agent 重启、数据库失联、续传通过，缺真实 ENOSPC 与全部断链故障
P7-04|IN_PROGRESS|1/2/4 并发、超额拒绝、释放，缺长期水位和压力测试
P7-05|PASS|日志、指标和任务关联 17/17
P7-06|IN_PROGRESS|两种 Ubuntu 新机离线部署通过，独立物理执行节点待验
P7-07|IN_PROGRESS|备份、恢复、重启、幂等安装通过，跨版本升级及回滚未全验
P7-08|IN_PROGRESS|双端各 78 项、Go、前端及真实 E2E，依赖许可全量核查待补

## P8 验收

scripts/p8/acceptance_index.py 按实物证据判定，详见 [索引](../artifacts/test-evidence/p8-acceptance/acceptance-index.json)。本轮 10 PASS、3 BLOCKED、1 IN_PROGRESS，退出码 2。AT-01 实采来自实验环境，另缺正式客户报告。

|编号|状态|检查结果|
|---|---|---|
AT-01|PASS|Linux 离线采集导入与差异
AT-02|PASS|真实制品识别、契约发布及预检
AT-03|PASS|架构冲突阻断与缺失事实未验证
AT-04|PASS|KVM 双 CPU 配置与探针
AT-05|PASS|系统级 ARM64 TCG 32/32，限诊断
AT-06|PASS|OS、内核、文件系统、安全策略、容器差异
AT-07|BLOCKED|缺公司 Docker 包与契约
AT-08|BLOCKED|缺公司原生包与契约
AT-09|PASS|四类失败与修复后新尝试
AT-10|BLOCKED|文件、终端、预览通过，缺真实人工验收
AT-11|PASS|下载摘要及模板重建
AT-12|PASS|恢复、取消、磁盘配额拒绝与清理 44/44，物理写满另列 P7-03
AT-13|IN_PROGRESS|两项目隔离和接口拒绝已测，注入专项未完成
AT-14|PASS|两个全新 Ubuntu KVM Guest 各 28/28，控制面部署范围


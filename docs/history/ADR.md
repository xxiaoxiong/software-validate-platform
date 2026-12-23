# 架构决策与验证范围

2026-12-15 本机复核。证据目录见 [测试记录](TEST_EVIDENCE.md)。

## 01 采集器与离线契约

查阅 [Troubleshoot 仓库与许可证](https://github.com/replicatedhq/troubleshoot) 及 [Host collectors 与 analyzers](https://www.troubleshoot.sh/docs/host-collect-analyze/overview/)。仓库标注 Apache-2.0。host preflight 可按 spec 调用主机采集和分析，适合复用检查思想，host 模式不要求 Kubernetes 集群。离线场景还须随包准备本地 spec、可执行文件及所需依赖，逐条排除需联网的检查。未锁定或分发其源码与发行版。若引入代码，先固定版本，复查依赖、许可、NOTICE 与修改声明。

平台需要逐事实的 scope、subject、缺失原因和来源、可比较的版本化快照以及架构相关行为探针。直接集成需转换其 bundle 和 analyzer 结果，审查每个 collector 的权限及 redactor 对原始内容的覆盖。选择独立 Go 单文件，借鉴声明式检查模式，采集端白名单加服务端再校验，规则引擎与采集解耦。代价是自行维护不同发行版解析器、字典与回归环境。amd64、arm64 在本轮 Linux 实跑，不能据上游构建清单推定麒麟、统信或其他 ISA 已验证。

## 02 执行节点与信任

开发机用授权的专用容器承载真实 libvirt，必须检查 KVM ioctl 并启动 Guest，设备文件存在不足以判定可用。Linux 正式部署优先独立节点、本地 Unix socket 和受控系统服务。实验节点仅在项目网络使用有令牌的 TCP，未发布至宿主。生产跨机须增加可信隧道或双向认证、网络隔离与密钥托管。特权容器不能作为租户安全边界。

按 [QEMU 安全模型](https://www.qemu.org/docs/master/system/security.html) 单独限制 TCG。仅在无外部路由的独立 KVM 外层内执行，使用登记摘要的可信制品、限额和独立 overlay，结果限诊断。未知来源包不得走该路径。平台与 Guest 使用不同信任域，按实例固定 SSH Host Key。预览与工作台分源，受控端口映射，撤销后须失效。

## 03 一致性与结论

PostgreSQL 短事务认领、幂等键、租约和尝试记录支持多 Worker。外部变更无法随数据库事务回滚，过期变更任务需先核对域、磁盘、端口再人工恢复，禁止自动重复安装。上传按摘要校验并锁定会话。镜像、模板、已发布契约和报告需保留版本及摘要。报告下载保持原始字节，避免跨系统换行导致摘要失配。

CPU 可见能力和指令实测分别存证。预检、复现、部署、自动检查、人工验收及报告分别判定。同镜像可验证，关键差异阻断，信息不足保持 UNVERIFIED。TCG 诊断及人工未签不能提升为最终兼容。详见 [PoC](POC.md)。

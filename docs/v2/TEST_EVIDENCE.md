# 第二轮复测入口

本轮证据位于 artifacts/v2，控制面为现有 Windows Docker Desktop 专用项目 vvplocal，执行节点 vvp-lab。开发账户由 artifacts/work/run.env 的环境变量读入。勿记录密码、短时票据、预览 URL、原始客户证据。Python 助手依赖项目测试环境、httpx、Playwright 和真实 Chrome。数据库回归仅使用 vvp_test。

|检查|入口|可复核结果|
|---|---|---|
|旧版 UI 基线|scripts/p6/browser_acceptance.py|screenshots/before，十页与单独登录截图|
|三尺寸新工作台|scripts/v2/browser_workbench.py|test-evidence/browser-workbench.json，共 9 组检查、37 张截图；按最新日志确认|
|真实资产准备|scripts/v2/browser_assets.py|test-evidence/browser-assets.json，真实采集报告、契约草稿编辑与发布摘要、版本及配方历史|
|系统镜像实测|scripts/v2/browser_image.py|test-evidence/browser-image.json，任务 134 在节点 1 校验实际镜像摘要、启动 Ubuntu KVM、实测快照 77 并清理|
|真实 KVM 与 PTY|scripts/v2/browser_guest.py|test-evidence/browser-guest.json，实际域、交互输出、切页清理和撤销删除断言|
|大文件分片|scripts/v2/browser_transfer.py、scripts/v2/browser_transfer.py 5|test-evidence/browser-transfer.json、browser-transfer-5gib.json。1 GiB 与 5 GiB 随机数据暂停、刷新、续传及流式下载校验|
|Guest 文件往返|scripts/v2/guest_transfer.py|test-evidence/guest-transfer.json，1 GiB 从制品库复制入 Guest，再经 SFTP 流式下载。双方摘要一致；写入 7.42 秒，下载 225.06 秒，已清理 Guest|
|Guest 配置实测|scripts/v2/guest_profile.py|test-evidence/guest-system-profile.json，目标/应用/测量/重启/清理|
|真实原生部署|scripts/v2/browser_validation.py|test-evidence/browser-validation.json，任务 5，Guest 60，浏览器写入后刷新保留，必测签验、报告 5 的 HTML 下载摘要与清理均通过|
|真实 Docker 部署|scripts/v2/browser_validation.py docker|test-evidence/browser-docker.json，任务 4，Guest 59，离线 Compose 启动、浏览器访问 Nginx、必测签验、报告 4 的 HTML 下载摘要与清理均通过|
|源码检查|scripts/ci/local.ps1 的 Check、npm run typecheck|test-evidence/current-ci.log、current-typecheck.log、current-frontend-build.log|
|迁移与运行|Compose 专用栈上构建并重启 backend 与 worker|test-evidence/current-local-compose.log，数据库迁移增量已执行|
|真实升级回滚|scripts/p7/upgrade_rollback_evidence.py，环境参数 VVP_DRILL_EXPECTED_HEAD=f1a84ce30d7b|test-evidence/upgrade/result.json。独立栈由 d4e6f8a1b2c3 升至 f1a84ce30d7b，回退旧镜像并恢复升级前快照，14 项通过|
|强制验收索引|scripts/v2/acceptance_index.py|artifacts/v2/acceptance-index.json。0 全部通过，1 有失败，2 未完成或有明确阻塞。历史 AT 结果不计本轮回归通过|

## 保留的失败

- 沙箱页面首轮把计划分页对象当作数组，真实浏览器出现视图渲染错误。后续规范化分页响应，并补查控制台错误。
- PTY 首轮请求已返回真实 Guest 输出，测试直接匹配控制字符中的换行失败。校验改为按终端控制序列还原可见字符。
- 1 GiB 首轮收到全部分片，二进制分析把 NUL 字节写入 PostgreSQL JSONB，归档事务无法提交。修复后二进制不保留文本预览，文件入库前保留暂存链接，新轮按真实摘要复核。
- 验证工作区首次恢复时阶段切换过早可用，修复后恢复期间暂停阶段切换。两次尝试的虚机均清理，过程证据保留。

本文件中的浏览器通过范围具体到列出的场景。完整 V2-01～19 与 V1 回归状态以 [逐项进度](PROGRESS.md) 为准。

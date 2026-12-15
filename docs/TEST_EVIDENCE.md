# 实测证据与复核

本轮执行于 2026-12-15 至 16 日，亚洲上海时区。起始代码 7d795201，实测实现与脚本分组提交至 99aba98。证据按运行批次保存在项目下，构建缓存与凭据保留在忽略目录，未将运行库和证据提交到 Git。

- [验收索引](../artifacts/test-evidence/p8-acceptance/acceptance-index.json) 逐项列出命令、机器、状态、断言、证据。97 条引用均在，含不同测试复用的路径。索引以样例为输入，真实业务通过需新增真实验证流程和签验记录，不能通过删除阻塞判断实现。
- [只读复核用压缩包](../artifacts/evidence-20261215.zip) SHA-256 为 `edd2304b6fe4f2d780ee58fcb3803f48dc9b7af38e06314a9b81e2eb02dab87f`。解压后含 test-evidence 目录，579 个文件及 SHA256SUMS。清单自身 SHA-256 为 `5ed1086d80b380d1b77b1b8ca766f24b67306eed2a48f44660c78a1f47e57d71`。这是本地完整性校验，未做发行签名。
- [运行环境](../artifacts/test-evidence/local-20261215/inventory.txt) 含平台及二进制摘要、镜像校验记录与清理后资源。日志和截图含内部拓扑、路径、用户及系统信息，仅在授权范围内查阅。已检查常见私钥、JWT 及本次环境密钥值，不能替代发布前人工脱敏审查。

## 复核入口

在项目根目录先运行 `python scripts/p8/evidence_manifest.py`。脚本只读校验，新增、改动或丢失文件均会失败。检查解压副本可在命令最后指定目录。以下测试会生成新状态、重写索引或证据，复跑前保留本轮归档，另用独立项目副本或证据目录。仅新批次使用 `--write`，禁止覆盖旧清单。

|检查|命令或脚本|artifacts/test-evidence 下的结果|
|---|---|---|
|开发机|`./scripts/ci/local.ps1 -Action Check`|local-20261215/quality.log，Python 3.11.9 测试 78 项、Ruff、两 Go 模块 vet/test、前端构建|
|Linux 对照|`python scripts/ci/linux_check.py`|linux-ci-parity 下 env.txt、pytest.log、ruff.log，Python 3.12.13 测试 78 项。两侧均有 Starlette TestClient 弃用告警|
|采集与判定|scripts/p8/acceptance_core.py、acceptance_extras.py|p0-collector、p8-acceptance，核心 10/10、补充 8/8。快照对不同，不能把索引的 49 个差异与页面 42/43 的 5 个差异混用|
|真实 VM|scripts/p0/guest_lifecycle.sh、isolated_tcg.sh，scripts/p4/tcg_platform.py|p0-02-kvm-v3、p0-03-kvm-v2、p0-04-arm64-tcg、p4-tcg-lifecycle。完整生命周期见 6 个 job 文件、部署记录和 outer-cleanup.json|
|环境门禁|scripts/p4/reproduction_gate_evidence.py|p4-07-gate，与 p4-07-before-path-fix 对照|
|业务样例|scripts/p5/deployment_evidence.py、scripts/p8/at08_native_fresh_guest.py|p5-deployment 与 p8-at08-fresh-guest，分别核对部署状态、每个 check、漂移、浏览器写入及清理|
|交互|scripts/p4/e2e_sandbox.py、terminal_ws_evidence.py，scripts/p6/browser_acceptance.py|p4-e2e、p4-09-terminal-ws、p6-workbench-ui/web-e2e-result.json 和 JPEG|
|权限与网络|`python scripts/p7/local_validation.py policy`、scripts/p7/typed_boundary.py、egress_check.py|p7-01-security/result.json、typed.json，p0-06-before-restart 和 p0-06-isolation。后者在完整节点重启后重测|
|恢复|`python scripts/p7/local_validation.py recovery`|p7-03-reliability。真实终止专用 Worker、Agent 重启、数据库暂停期间 503、恢复及 49,669,120 字节续传。仅在无其他任务的专用栈执行|
|容量与观测|scripts/p7/concurrency_capacity.py、observability_evidence.py|p7-04-concurrency、p7-05-observability。资源采样非峰值，未做物理盘写满|
|干净环境|scripts/p8/at14_clean_guest_deploy.py 后接独立证据目录|at14-clean-guest、at14-ubuntu2404，各含 result、backup、restore-verify、reboot-ids、web-e2e-result 和 cleanup|
|索引|`python scripts/p8/acceptance_index.py`|p8-acceptance/acceptance-index.json。0 表示全通过，1 有失败，2 有阻塞或未完成。本轮为 2，重生成会改变时间戳|

## 复现条件

本机先 `./scripts/ci/local.ps1 -Action Start`，确认专用节点可用。宿主脚本依赖 Bash、Docker、Python 及项目依赖，浏览器验证使用装有 Playwright 与 Chrome 的解释器。仅在可信终端按键名读入 artifacts/work/run.env 与 local.env，不记录值。设置 PYTHONPATH 为 backend，工作目录为仓库根，临时目录指向 artifacts/work/tmp。Linux 对照容器的 VVP_CHECK_NETWORK 使用专用控制面网络，VVP_TEST_DATABASE_URL 指向其中 postgres:5432 的 vvp_test，测试会重建该独立测试库，禁止指向业务库。

本机 VVP_COMPOSE_PROJECT 为 vvplocal，VVP_NODE_CONTAINER 为 vvp-lab，VVP_BACKEND_CONTAINER 为 vvplocal-backend-1。VVP_PROJECT_ID、VVP_NODE_ID、VVP_IMAGE_ID 本批均为 1。AT14 使用 VVP_TEMPLATE_ID 1 和 5，AT14_EXPECT_OS 分别为 Ubuntu 22.04 和 Ubuntu 24.04，保留浏览器、重启和非默认端口检查。跨机器必须重新登记对应资源、校验镜像并使用实际 ID。实验专用脚本限制本机地址及项目，禁止直接用来中断生产服务。Linux 交付流程见 [部署指南](DEPLOY.md)。

## 独立补充检查

封存后以本机 VVP_PROJECT_ID 和 VVP_ADMIN_PASSWORD 执行 `python scripts/p8/check_api_inventory.py`，仅登录及读取实际控制面。输出 [API 核查](../artifacts/api-review/inventory.json)，不记录响应中的业务行或令牌。结果为 85 个路径、39 个目录映射、19 个一级 GET、10 个分页端点。文件 POST 的实际路径为 files/upload。该文件独立于原 579 份归档。

## 保留的失败与负向记录

初次与修复后的证据分目录保存。p4-tcg-attempt1 的调用参数错误、p4-tcg-arm64 的 UNVERIFIED、p4-tcg-http-before-ready 的冷启动 HTTP 失败、p5-first-run、p7-policy-memory-limit 和 at14 两个 first 目录均不得当作最终通过依据。p5-deployment 中故意触发的缺依赖、端口冲突、服务退出、检查失败必须保持失败状态。修复后用新运行验证，报告 1 仍保留人工未验状态。

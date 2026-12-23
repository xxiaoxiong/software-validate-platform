# V3 任务进度（T0–T8）

状态口径：✅ 已实现并有证据；🟡 主链路可用但该项仍有未完成子件；⛔ 缺少外部授权输入。逐项验收状态以 `ACCEPTANCE.json` 为准（当前：**PASS 26 / IN_PROGRESS 0 / BLOCKED 4**；G1 PASS / G2 IN_PROGRESS（仅 E25 真人试用未具备）/ G3 BLOCKED）。

## T0 基线复核
- ✅ `docs/v3/BASELINE.md` 登记审查 commit、本机环境实测、A01–A13 代码级证据与处理方向；README 旧链接已修复。
- ✅ 旧路由/旧 API 兼容策略与迁移只增对象策略已确认；旧数据迁移副本升降级通过。

## T1 工作台与工作区减负（M0）
- ✅ 导航按验证 / 资产中心 / 结果中心 / 高级工具 / 管理设置分组，默认首页「验证工作台」。
- ✅ 工作台平台就绪真实判定（节点/已实测镜像/模板/存储 + 平台管理员）；空项目未就绪 → 项目内准备真实镜像 probe 与模板 → 点击“刷新”无需整页刷新即就绪并可新建（E01，截图 40/41）。
- ✅ 单页四块新建流程；目录选择保留 `webkitRelativePath` 并自动推断类型/角色（修复多参数 `endsWith` 误判：仅 compose 文件名判 compose，其余 yaml→config，`.sh/.py`→script，`.env*`→env，`.md`→docs，`data/`→data，归档按路径判 docker-archive）。
- ✅ 首次导入 E03：目录选择 11 文件交付包 + 就地导入报告，**7 次主动作 / 3 输入面板**，预检就绪后一次确认真实部署成功（85.3s）。
- ✅ 历史复验 E02：3 次主动作、自动预填环境/交付/入口/已发布配方 #3、56.3s 成功；配方复用下拉可用（E14）。

## T2 一次确认与后台编排（M1/M2）
- ✅ 工作台/草稿/预检/编排/恢复 API；确认时自动发布交付包、契约、配方、清单；7 阶段后台编排与幂等。
- ✅ 已发布配方优先复用（ADR-010）：`draft.recipe_id` 有效时预检/确认原样复用，`deploy.reuse_recipe`、`checks_source=recipe`；E02/E14/E24 均验证不重新生成版本。
- ✅ 并发确认串行化（ADR-011）：`ValidationTask` 行锁 + `ProductVersion` 行锁修复并发版本竞争；E24 4 并行提交全部成功。
- ✅ 编排幂等/崩溃恢复实测（E22）：同 request_key 200/duplicate 同 attempt/job；不同 key 409；停 Worker 65s 租约回收 NEEDS_MANUAL_RECOVERY/LEASE_EXPIRED；resume 不重放步骤/不重复域。
- ✅ 5GiB 大包一次确认后台编排：Docker 140.4s、原生 110.9s、自管脚本/手动/失败样例均真实跑通。

## T3 多文件交付集合与上传（M3）
- ✅ `delivery_bundles` 版本化草稿/发布/修订/不可变；相对路径/角色/冲突/跨项目/缺摘要/未就绪/可疑归档拒绝；发布冻结 manifest。
- ✅ 真实大包：1GiB Docker(12 文件 1.037GiB，18.3s 上传)、5GiB Docker(16 文件 5.569GiB，90.5s)、1GiB/5GiB 原生(6/10 文件，上传 16.1s/72.5s)；应用真实读取数据并校验合并 SHA；浏览器 JS 堆峰值约 9.9–11.6MiB。
- ✅ E04 断点续传：480MiB 上传到 10%（6 分片确认）关页，重登恢复同会话仅 PUT 54/60 片（跳过 6 片），SHA 一致；多标签项目草稿互不串。
- ✅ 归档安全扫描（流式上限：100k 条目 / 256GiB 展开 / 500 倍压缩比 / 500 嵌套；路径穿越/绝对路径/越界链接/设备文件拒绝并阻断）。
- ✅ E09 空间不足分层诊断：真实 Guest fallocate 填满根盘（剩 179MB）→ 大文件写入前被 `INSUFFICIENT_GUEST_SPACE` 明确拒绝（失败步骤/exit 1、部署 FAILED、checks/endpoints SKIPPED、无临时文件/半成品、小文件保留、清理后 DELETED/domains 0）；上传存储 ENOSPC→507 与归档拒绝由单元覆盖。
- ✅ E10 大包传输取消：5GiB 原生传输中（Guest 临时文件 69,959,680 字节）取消 → job/部署运行/阶段均 CANCELLED、Guest 暂存清理、原交付包 10 文件 SHA 完整；删除沙箱后同包/配方重试 92.7s SUCCEEDED（5×1GiB 文件级重传校验、4/4 检查 PASS）；UI 焦点卡“传输与部署：已取消”+“新建尝试重新执行”。

## T4 三种安装方式与执行器（M3）
- ✅ Compose：交付集合相对目录传输+逐文件 SHA；多镜像 load；子目录 work_dir/--env-file/-p/离线 --pull never --no-build/架构核对；Guest 缺 Docker 时离线安装运行时；5GiB 三服务真实部署+应用读取 5GiB 资料库+独立源登录/写入/刷新/注销/验收 CONDITIONAL 报告（E11）。
- ✅ 自管 Docker 脚本（E12）：平台只 `ensure_docker` 保障运行时，脚本唯一 load/up；无平台 load-image/compose-up 步骤，真实容器登录/记录通过。
- ✅ 原生脚本（E13）：1GiB/5GiB 资料库 + 多目录 + 参数 `--non-interactive` + 相对 cwd + root 选择 + systemd + 入口探测 + 独立源真实登录/写入/刷新/注销 401，资料库 SHA 与宿主一致。
- ✅ 手动探索→配方发布→干净 Guest 重放（E14）：manual 记录/复检 VERIFIED → 配方 #4（commands）→ 任务 #19 复用配方 56.5s SUCCEEDED；诊断不直接签正式。
- ✅ 失败样例全覆盖（E15）：缺依赖 exit 42、超时转明确失败步骤 exit 124、端口冲突真实 OSError Address already in use、配置缺失 install cannot stat、架构/缺资产预检阻断；均保留现场与修复提示。
- ✅ 健康等待与观察窗口（E16/ADR-014）：新方案默认 60s 总时限 + 2s 起退避重试存活类检查，成功后 5s 观察复查，证据记录 attempts/waited/observed；慢启动 8s 样例 4 次尝试 9.82s 就绪、打开应用返回 slow-start-ready；停止→CHECKS_FAILED→恢复→SUCCEEDED 仅重跑检查不重装。
- ✅ 部署步骤超时转 exit 124 明确失败并保留现场（ADR-012）；单 Worker 同步执行（限制记录于 SUPPORT_MATRIX）。

## T5 应用访问与独立站点域（M3）
- ✅ `ApplicationEndpoint` + 分层探测 + 监听发现 + 端口黑名单 + 不自动暴露；每次授权实时校验用户启用与项目成员角色（ADR-016）。
- ✅ Nginx 8090 独立源网关：Host 标签令牌 + 完整 Host 校验，Cookie/Authorization/根路径/深路径/WS/SSE/大请求透传，平台内部头剥离；样例 nginx 支持 256m 请求体与 Upgrade。
- ✅ 真实浏览器独立源：120MiB 附件上传下载 1.36s SHA 一致、SSE 3 事件、WebSocket hello+echo、深路径、注销 401；5GiB Docker 与原生应用均通过独立源验证。
- ✅ E20：成员移除旧链 403/重签 404；轮换旧 403/新 200；撤销 403；60s 过期 403/重签 200；停止后旧链 403/重签 409；删除后拒绝；控制面无 Cookie。
- ✅ E23：活动工作到期自动延长 1h、未签验自动延长 24h；显式续期 12h 按钮/API 留痕；签验后到期真实回收并清域。
- ✅ E19 第二环境：WSL2 Ubuntu 独立环境 Chromium 经宿主网关访问工作台与独立源应用，旧链 200→工作台重新授权轮换→旧链 403→新链完成登录/写入/刷新/注销 401；分层诊断单测补 HTTP/SSH/中继失败与未监听/仅本地监听。范围：同主机 WSL 环境而非另一物理电脑。
- 🟡 独立多端口跨域样例未实测（单入口同源模式已实测，边界文档化）。

## T6 验收与报告（M4）
- ✅ 任务内验收面板；候选清单由真实入口/部署方式生成并随确认冻结；手工面板与探索记录。
- ✅ 5GiB 报告 CONDITIONAL 下载 SHA 与归档一致，含交付集合清单/manifest、安装策略、应用入口与访问范围、人工验收，无凭据。
- ✅ 历史报告：FAILED（停止服务）、INCOMPLETE（未签验）、CONDITIONAL 多版本保留可查（E21）。
- 🟡 兼容性矩阵按交付集合维度汇总仍为旧单制品粒度（SUPPORT_MATRIX 限制）。

## T7 可靠性与安全（M5）
- ✅ 编排幂等/非重试/恢复按持久状态/不重放；失败保留现场与修复提示；Worker 强停租约回收实测（E22）；部署前取消/明确失败落 CANCELLED/FAILED 终态并清理暂存（ADR-017）。
- ✅ 生命周期 TTL 自动保护 + 显式续期 + 到期真实回收（E23）；容量拒绝与 4 Guest + 混合 5GiB 双大包实测（E24）；停止/重置/删除/预览过期同步端点 `revoked`（ADR-018）。
- ✅ 迁移历史副本升级/降级/再升级并保留旧 23 报告/92 任务；旧 API/旧页面保留。
- ✅ **124 后端测试**、ruff、前端 typecheck/build 通过；依赖扫描 npm 生产 0 漏洞、pip-audit runtime/build/dev 无已知漏洞；Guest 文件路径策略安全单测；清理核验 active 0/domains 0，历史可读（E30 PASS）。
- ✅ E26 备份恢复/干净栈部署/回滚：旧库 pg_dump → fresh 独立项目/端口/卷/网段/库口令（沿用平台密钥）恢复 → 旧 8 份报告/76 任务摘要哈希一致 → fresh 栈 task #77 54.5s SUCCEEDED 且真实浏览器独立源登录写入刷新 → down -v 后旧栈完好；DEPLOY 补恢复密钥注意事项。
- ⛔ 仅剩 E25（3 位非研发真人试用 + 系统多尺寸/125% 走查，会话内无真人资源）与 E27–E29（公司真实包/授权客户画像/国产化 ARM 环境）外部输入阻塞。

## T8 输入材料与文档（交付）
- ✅ 样例与构建：`fixtures/v3/docker`（web/api/db + 登录/记录/资料库 SHA/附件/SSE/WS，nginx 256m+Upgrade）、`fixtures/v3/native`（install.sh+systemd+SQLite+资料库校验）、`fixtures/v3/docker-script`（自管 Docker）、`fixtures/v3/native-fail`（exit42/timeout/port-conflict/missing-config/slow-start）、客户样例报告、`scripts/v3/build_fixtures.py --with-large/--native-large`、`scripts/v3/browser_*.py`、`scripts/v3/acceptance_index.py`。
- ✅ `docs/v3/` 全套文档已按第二轮证据更新：BASELINE、PRODUCT_FLOW、ARCHITECTURE、ADR(001–016)、USER_GUIDE、DEPLOY、TEST_EVIDENCE、SUPPORT_MATRIX、PROGRESS、ACCEPTANCE.json、FINAL_DELIVERY；README 链接修复。
- ⛔ 公司真实交付包、真实客户画像、国产化镜像/物理 ARM 未提供（E27–E29 BLOCKED）；3 位非研发真人试用无法在会话内组织（E25 BLOCKED）。

## 架构问题 A01–A13 处理状态
| ID | 状态 | 结果 |
|---|---|---|
| A01 | 已解决 | 一页四块内选择/就地导入环境与交付；目录选择自动相对路径与推断；预检生成候选规则/方案无需跳转 |
| A02 | 已解决 | 一次确认后台编排；默认 TTL 12h（可调）；活动工作/待验收自动保护 + 显式续期 12h |
| A03 | 已解决 | 工作台聚合三组任务；工作区七标签；应用入口卡/分层探测/打开/复制/撤销/续期 |
| A04 | 已解决（清单/报告） | 交付集合版本化清单+冻结 manifest+报告清单表；兼容性矩阵布包维度汇总仍记 🟡 |
| A05 | 已解决 | 从交付集合自动生成 Compose/脚本/命令方案与最简字段；复用已发布配方不重复询问 |
| A06 | 已解决 | 目录整体传输、多镜像加载、架构核对、自管脚本唯一执行；5GiB 真实验证 |
| A07 | 已解决 | 归档流式上限与成员安全拒绝；可疑归档创建/发布阻断 |
| A08 | 已解决 | 复用分片上传/续传/协作者一致性；草稿与上传阶段进度；E04 实测跳片续传 |
| A09 | 已解决 | 端点绑定任务/运行；一键打开/复制/轮换/撤销；TTL 续期；E20/E23 实测 |
| A10 | 已解决 | 独立站点域网关 8090 + 路径预览诊断保留；实时角色校验；真实 Cookie 登录/WS/SSE/大文件实测 |
| A11 | 已解决 | 手工会话 + 真实 PTY/文件 + 交付文件预传输 + 复检 + 转配方草稿 + 干净 Guest 重放实测 |
| A12 | 已解决 | 验收标签内嵌面板 + 应用入口卡 + 真实入口生成候选清单；报告/历史版本实测 |
| A13 | 已修复 | README 链接更新；历史 V2/V1 文档保留 |

# V3 支持矩阵与已知边界

## 1. 交付格式

| 格式 | 支持级别 | 说明 |
|---|---|---|
| `docker save` tar/tar.gz（多个归档） | 已实测可部署 | `install_strategy=compose` 逐个 `docker load`，核对镜像架构与 Compose 引用；OCI layout 归档会被预检阻断（提示转为 docker save 或手动安装）；5GiB 样例含 3 个真实镜像归档 |
| Compose `compose.yaml/yml` + `.env`/配置/静态目录/数据目录 | 已实测 | 支持子目录 compose（`work_dir`）、`--env-file`、相对 bind mount、`-p`；离线 `--pull never --no-build`，不隐式联网；5GiB 数据由应用真实读取并校验 SHA |
| 原生 `install.sh`/脚本 | 已实测 | bash/sh/python3/direct、参数、相对 cwd、guest/root、超时、systemd；离线隔离网络；真实 1GiB/5GiB 资料库样例由应用读取校验合并 SHA |
| 命令步骤 | 已实测（配方重放） | 可排序步骤、cwd、身份、超时、预期退出码、必选/可选；手工探索转换的 commands 配方 #4 在干净 Guest 重放通过 |
| 脚本自管 Docker（install.sh 内自带 `docker load`/`compose up`） | 已实测 | 平台只保障 Guest Docker 运行时（缺失时离线安装并核对），不生成平台 load/compose-up 步骤；脚本唯一执行 |
| `.deb`/`.rpm`/`tar`/二进制/普通配置目录 | 存储/分析/交付集合可用 | 历史单制品配方保持原自动安装语义；V3 标准流程由命令/脚本/手动安装显式安装；**rpm/deb 真实包自动安装未在 V3 样例中实测** |
| `.env` 敏感文件 | 元数据预览 | 仅显示键名，不展示明文值；不把真实 secret 打进交付集合 |
| 目录选择导入 | 已实测 | 浏览器 `webkitRelativePath` 自动保留相对路径并推断类型/角色；队列仍可手改 |

## 2. 安装与访问

| 能力 | 状态 | 边界 |
|---|---|---|
| Docker Compose 自动离线部署 | 已实测（web/api/db 三服务 + PostgreSQL 持久化 + 5GiB 资料库） | 需要客户目标环境有 Docker 或 Worker 提供授权离线运行时；缺失镜像/架构不符在步骤明确失败并保留现场；缺 Docker 且无离线资产时预检/部署明确失败 |
| 原生脚本 root 安装 + systemd | 已实测（1GiB/5GiB 真实 KVM，systemd active、HTTP 200、独立源业务登录） | Guest 需有脚本所需运行时（样例用系统自带 python3）；额外系统依赖由交付包/脚本自带离线依赖解决（样例未额外打包第三方依赖） |
| 手动模式 + 真实 PTY + 文件 | 已实测（交付文件预传输→手工 install.sh→复检 VERIFIED/REACHABLE→转配方草稿→干净 Guest 重放） | 不自动录制密码/终端全量输入；手工结果仅探索/诊断，不直接签正式 |
| 独立站点域应用访问 + Cookie 登录 | 已实测（登录、/api 写入、刷新读回、深路径、注销 401、重新签发、第二浏览器上下文） | 需 `VVP_APP_ACCESS_DOMAIN` 独立域 + 泛域名 DNS/TLS；HTTP 下 Secure Cookie、固定外部回调/OAuth、HTTPS-only、mTLS、任意多域应用不承诺支持 |
| 路径预览 `/p/<token>/` | 保留（轻量诊断） | 双向剥离 Cookie/Authorization、隐藏 Set-Cookie；不支持 Cookie 登录与根路径绝对资源 |
| 多端口/前后端分离 | 已实测单入口同源反向代理模式；多入口按端点独立 origin | Docker 样例 web 同源代理 /api 到 api、api 私网连接 db；独立多端口跨域样例未实测，跨域应用需自行配置 CORS/回调，且每个入口为独立 origin |
| WebSocket/SSE/大文件上传 | 已实测（独立源 120MiB 上传 1.36s 下载 SHA 一致、SSE 3 事件、WS hello/echo、网关 1GiB 请求体上限） | 需应用自身支持 Upgrade/SSE；网关关闭响应缓冲；大文件上传受网关 `client_max_body_size` 与 Guest/应用自身限制 |
| 应用层分层探测 | 已实测 + 单元 | Guest 监听 → Guest HTTP → relay → 网关/浏览器；单元覆盖未监听 NOT_LISTENING、仅本地监听 LISTEN_LOCAL_ONLY、HTTP 失败 UNREACHABLE、SSH 失败/中继失败 GATEWAY_ERROR；工作区展示逐层结论与下一步 |
| 第二环境浏览器访问 | 已实测（WSL2 Ubuntu 独立网络环境 Chromium） | 经宿主端口转发访问工作台与独立源应用；旧链 200 → 工作台重新授权轮换 → 旧链 403 → 新链登录/写入/刷新/注销 401；范围为主机内 WSL 环境而非另一物理电脑；HTTPS 证书/泛域名 DNS 属部署侧配置 |
| 应用访问撤销/轮换/角色边界 | 已实测 | 每次授权实时校验用户启用与项目成员角色；成员移除 403、重签 404；轮换/撤销/过期/停止/删除旧链拒绝；旧长连接按上游关闭收敛（未单独测量已建立 WebSocket 在撤销瞬间的强制断连） |
| 健康等待与观察窗口 | 已实测（默认 60s 总时限、2s 起退避、5s 观察复查） | 新生成方案带 `ready_timeout_seconds=60` / `check_interval_seconds=2`；旧配方无字段默认 0（保持旧行为）；总时限可经配方 spec 调整 |
| 失败处理 | 已实测 | 缺依赖/非 0 退出码、超时转 exit 124 明确失败、真实端口冲突、配置缺失、架构/缺资产预检阻断；保留现场与修复提示，重装需新建尝试 |
| 生命周期/TTL | 已实测 | 活动部署/编排自动延长 1h；成功未签验自动延长 24h；显式续期 12h（UI/API 留痕）；签验或无活动工作到期真实回收并清域；停止/重置/删除/预览过期同步把端点标记 revoked |
| 空间不足分层诊断 | 已实测 | Guest 根盘填满至 100%（剩 179MB）时大文件写入前被 `INSUFFICIENT_GUEST_SPACE` 拒绝：失败步骤/exit 1、部署 FAILED、checks/endpoints SKIPPED、无 `.vvp-transfer-*`/半成品、已传小文件保留；平台上传存储 ENOSPC→507 `UPLOAD_STORAGE_FULL`；归档越界/链接/特殊设备拒绝 |
| 大包传输取消/重传 | 已实测 | 5GiB 原生传输中取消（Guest 临时文件约 67MB）：job/部署运行/阶段 CANCELLED、暂存清理、原交付包 10 文件 SHA 完整；删除沙箱后同包/配方重试 92.7s SUCCEEDED（文件级重传校验）；取消态工作区提供“新建尝试重新执行” |

## 3. 环境复现与门禁
- 保持 V2：客户画像关键事实 versus Guest 实测比较；KVM 同架构/TCG 隔离诊断边界；`UNVERIFIED/BLOCKED` 不得正式部署；TCG 不得签正式结论。
- 客户 Docker 版本与 Guest 预装/离线安装版本差异记录为 `DEGRADED`（非关键 EXACT），报告结论为 `CONDITIONAL`（5GiB 与 0.57GiB 样例均如实记录）；不把差异隐藏为 `VERIFIED`。
- 候选契约仅生成可证明规则（架构/OS/包生态/glibc）；未知事实由兼容性引擎保持 `UNVERIFIED` 并阻断；仅有 TCG 模板且非诊断模式时预检明确阻断。
- 平台就绪判定覆盖在线执行节点/已实测镜像/环境模板；节点离线的单独停节点演练未做（空项目资源缺失与准备后刷新已验证）。

## 4. 容量与规模（真实测量）
- 有效多容器交付集合：
  - 0.57GiB 小样 `delivery-v2.1`：11 文件 610,533,060 字节；
  - **1GiB Docker** `delivery-v2.1-1g`：12 文件 1,113,878,168 字节（1.037GiB），浏览器上传 18.3s，JS 堆峰值约 9.4MiB；
  - **5GiB Docker** `delivery-v2.1-5g`：16 文件 5,979,270,808 字节（5.569GiB），浏览器上传 90.5s，确认后编排 140.4s；后端峰值内存 3.98GB、Worker 2.28GB、存储 10.76GB、宿主剩余最低 183.1GB；
  - **1GiB 原生** `delivery-native-v1.0-1g`：6 文件 1,073,757,677 字节（1.000GiB 数据），上传 16.1s，部署 65.6s；
  - **5GiB 原生** `delivery-native-v1.0-5g`：10 文件 5,368,724,973 字节（5.000GiB 数据），上传 72.5s，部署 110.9s；Worker 峰值内存约 4.78GB；Guest 内 `/opt/vvp-app` 5.1G。
- 节点容量实测：`max_memory_mb=8192`、`max_vcpu=8`、`max_domains=6`；4 台 1c2g Guest 并存峰值域 4（223.4s 全部成功），第 5 台 2c4g 被 `CAPACITY_EXCEEDED` 明确拒绝且无第 5 域；Docker 5GiB + 原生 5GiB 两台 2c4g Guest 混合并存峰值域 2（244s 两者成功，Guest 占用 5.6G+1.3G / 5.1G，Worker 峰值 4.14GB，宿主剩余最低 179.7GB，存储 20.55GB）。
- 说明：当前单 Worker 同步顺序执行编排作业；多台 Guest 在部署完成后并存并占用节点资源（因此容量/配额/域并存真实受测），但安装阶段不是多进程同时执行。节点磁盘需覆盖交付传输+展开+数据（5GiB 样例模板 30GiB 实际使用约 6.7–8.3GiB）。
- 平台侧流式上限：归档扫描条目 100k、展开 256GiB、压缩比 500 倍（>256MiB 时）、嵌套 500；控制面不解压执行，解码/安装在隔离 Guest。

## 5. 兼容与历史
- 旧 API/旧路由/旧九步向导/旧报告/旧签验保持可用；数据库迁移 `c3d4e5f6a7b8` 在历史副本上升级/降级/再升级并保留旧 23 报告/92 任务。
- 兼容性矩阵当前仍以单主制品粒度展示旧记录；V3 交付集合（bundle）维度的矩阵汇总尚未补齐（记入 ACCEPTANCE E11 备注/遗留风险）。
- 历史 endpoint 记录在沙箱删除后 `access_state` 可能仍保留 `active` 历史值；实际授权按沙箱 RUNNING/USER 活跃/角色校验拒绝，访问会话已回收（`preview_sessions` ACTIVE=0）。

## 6. 不支持/明确排除与未完成边界
- Kubernetes/云管控/GPU-NPU 仿真/P2V 数据复制/自动改写客户仓库/任意网络放行。
- 用 Ubuntu 或 ARM TCG 冒充国产化 OS/物理 ARM 等价复现。
- 公司真实交付包、客户真实环境画像、国产化实机（E27–E29）——缺少授权输入，BLOCKED。
- 未完成证据：3 位非研发真人试用与系统多尺寸/125% 走查（E25，BLOCKED）；公司真实交付包/客户画像/国产化 ARM 环境（E27–E29，BLOCKED）。
- 备份恢复与回滚（E26）：已验证 `pg_dump` + storage 复制到全新独立 compose 项目/端口/卷/网段恢复、旧报告/绑定摘要哈希一致、fresh 栈真实部署并打开应用、`down -v` 回滚后旧栈完好；恢复需沿用平台 `VVP_JWT_SECRET`（节点 token/项目凭据以 Fernet 密文存库）或恢复后重登记节点与凭据。
- 安全回归与依赖扫描（E30）：124 后端测试、npm 生产依赖 0 漏洞、pip-audit runtime/build/dev 无已知漏洞；未执行外部商业渗透/红队与 SBOM 合规审计（建议 CI 定期复查）。

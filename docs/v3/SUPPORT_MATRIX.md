# V3 支持矩阵与已知边界

## 1. 交付格式
| 格式 | 支持级别 | 说明 |
|---|---|---|
| `docker save` tar/tar.gz（多个归档） | 已实测可部署 | `install_strategy=compose` 逐个 `docker load`，核对镜像架构与 Compose 引用；OCI layout 归档会被预检阻断（提示转为 docker save 或手动安装） |
| Compose `compose.yaml/yml` + `.env`/配置/静态目录 | 已实测 | 支持子目录 compose（`work_dir`）、`--env-file`、相对 bind mount、`-p`；离线 `--pull never --no-build`，不隐式联网 |
| 原生 `install.sh`/脚本 | 已实测 | bash/sh/python3/direct、参数、相对 cwd、guest/root、超时、systemd；脚本自管包/Docker 时不重复自动安装 |
| 命令步骤 | 已实现（未单独 E2E） | 可排序步骤、cwd、身份、超时、预期退出码、必选/可选；危险命令由工程师在 Guest 授权执行 |
| `.deb`/`.rpm`/`tar`/二进制/普通配置目录 | 存储/分析/交付集合可用 | 历史单制品配方保持原自动安装语义；V3 标准流程中由命令/脚本/手动安装显式安装 |
| `.env` 敏感文件 | 元数据预览 | 仅显示键名，不展示明文值；不把真实 secret 打进交付集合 |

## 2. 安装与访问
| 能力 | 状态 | 边界 |
|---|---|---|
| Docker Compose 自动离线部署 | 已实测（3 服务 web/api/db + PostgreSQL 持久化） | 需要客户目标环境有 Docker 或 Worker 提供授权离线运行时；缺失镜像/架构不符在 `image-architecture`/`compose-up` 明确失败 |
| 原生脚本 root 安装 + systemd | 已实测（真实 KVM，systemd active、HTTP 200） | Guest 需有 python3 等运行时；无离线依赖安装器（由脚本/交付包负责） |
| 手动模式 + 真实 PTY + 文件 | 已实测（手工执行 install.sh → 复检 REACHABLE → 转配方草稿） | 不自动录制密码/终端全量输入；结果仅探索/诊断，不直接签正式 |
| 独立站点域应用访问 + Cookie 登录 | 已实测（登录、/api 写入、刷新读回、注销 401） | 需 `VVP_APP_ACCESS_DOMAIN` 独立域 + 泛域名 DNS/TLS；HTTP 下 Secure Cookie、固定外部回调/OAuth、HTTPS-only、mTLS、任意多域应用不承诺支持 |
| 路径预览 `/p/<token>/` | 保留（轻量诊断） | 双向剥离 Cookie/Authorization、隐藏 Set-Cookie；不支持 Cookie 登录与根路径绝对资源 |
| 多端口/前后端分离 | 已实现端点声明与独立 origin | 每个入口独立 origin；应用 CORS/回调配置需按真实软件核对（未在样例中实测跨域多端口） |
| WebSocket/SSE/大文件上传 | 网关已支持 Upgrade/流式、上限 1 GiB | V3 新独立源链路未单独跑 WS/100 MiB 上传实测（V2 路径预览链路有历史证据） |
| 应用层分层探测 | 已实现并单元验证 | Guest 监听 → Guest HTTP → relay → 网关/浏览器；网关层在浏览器打开时最终验证 |
| 应用访问撤销/轮换 | 已实现 | 重新签发即轮换令牌使旧链接失效；撤销回收 relay；沙箱停止/删除/重建后拒绝访问；旧长连接在网关侧按上游关闭收敛 |

## 3. 环境复现与门禁
- 保持 V2：客户画像关键事实 versus Guest 实测比较；KVM 同架构/TCG 隔离诊断边界；`UNVERIFIED/BLOCKED` 不得正式部署；TCG 不得签正式结论。
- 客户 Docker 版本与 Guest 预装/离线安装版本差异记录为 `DEGRADED`（非关键 EXACT），报告结论为 `CONDITIONAL`；不把差异隐藏为 `VERIFIED`。
- 候选契约仅生成可证明规则（架构/OS/包管理器/glibc）；未知事实由兼容性引擎保持 `UNVERIFIED` 并阻断。

## 4. 容量与规模
- 实测有效多容器交付集合：**610,533,060 字节（约 0.57 GiB，11 文件，3 镜像归档）** 全链路通过。
- **1 GiB / 5 GiB 有效大包门禁尚未完成**（当前样例未达到规格，记 IN_PROGRESS）；禁止用随机大文件或空壳归档替代。
- 实测工业瓶颈点：单节点 8 GiB 上限下 2 台 4 GiB Guest 并行后第 3 台被拒绝（CAPACITY_EXCEEDED）；模板磁盘 30 GiB 满足 0.57 GiB 交付包；更大包需按估算提升模板/磁盘。
- 平台侧解压/哈希：控制面仅做流式哈希与元数据解析（归档扫描上限 100k 条目 / 256 GiB 展开 / 500 倍压缩比）；解码/安装均在隔离 Guest 内。

## 5. 兼容与历史
- 旧 API/旧路由/旧九步向导/旧报告/旧签验保持可用；数据库迁移可升级降级（历史副本验证）。
- 兼容性矩阵当前仍以单主制品粒度展示旧记录；V3 交付集合维度的矩阵汇总尚未补齐（记 IN_PROGRESS）。

## 6. 不支持/明确排除
- Kubernetes/云管控/GPU-NPU 仿真/P2V 数据复制/自动改写客户仓库/任意网络放行。
- 用 Ubuntu 或 ARM TCG 冒充国产化 OS/物理 ARM 等价复现。
- 公司真实交付包、客户真实环境画像、国产化实机（E27–E29）——缺少授权输入，BLOCKED。

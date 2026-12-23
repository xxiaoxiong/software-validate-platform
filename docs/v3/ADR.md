# V3 架构决策记录（ADR）

## ADR-001 交付集合复用制品存储与 DeploymentRecipe，而非另建执行引擎
- **决策**：新增 `delivery_bundles` 版本化清单引用既有 `artifacts`（SHA-256/存储复用）；部署方案继续用 `DeploymentRecipe`，通过 `spec.install_strategy`（compose/script/commands）区分策略；`DeploymentRun` 追加 `bundle_id/bundle_manifest_sha256`，保留 `artifact_id` 为主文件。
- **理由**：保留 V2 的上传/分析/兼容性/执行/报告/审计路径与历史数据；单制品尝试仍可读；多文件能力不污染既有字段语义。
- **取舍**：`DeploymentRun.artifact_id` 对布包含义为"主文件"，多制品结论由 `bundle_manifest_sha256` 与报告交付集合表表达，兼容性矩阵旧粒度暂未全面升级到布包维度（记入 SUPPORT_MATRIX 限制）。

## ADR-002 Docker 运行时要求放在预检与适配器，而不是契约硬阻断
- **决策**：候选契约只包含可由客户画像与交付分析证明的规则（CPU 架构、OS、包生态、glibc）；Compose 的 Docker 要求由预检检查客户快照 `container.docker.present`（明确不存在才阻断），Guest 侧由 `DockerAdapter` 先核对 `docker presence`，缺失时用平台授权离线静态包（`docker-27.5.1.tgz`、`docker-compose-linux-x86_64`，来自 Worker `runtime_assets_dir`）安装并验证版本；`expected_environment_changes=["container.docker.version"]` 使部署后漂移归为预期变化。
- **理由**：V2 事实门禁在部署前对 Guest 做契约复核；若把 Docker 写为 Guest 契约必需项，则未预装 Docker 的合法基础镜像无法进入部署步骤。客户环境缺失 Docker 仍会阻断，不降低目标保真要求；Docker 版本差异通过复现门禁 `DEGRADED` 如实记录（本次实测客户 24.0.7 / Guest 离线 27.5.1 → 报告 `CONDITIONAL`）。
- **风险**：Guest 未预装 Docker 且 Worker 缺少离线资产时，预检给出待确认项，部署阶段会在 `install-docker` 步骤明确失败并保留现场。

## ADR-003 独立站点域应用访问网关采用 Nginx auth_request + Host 标签令牌
- **决策**：在现有网关新增 8090 server；访问地址为 `http://<32hex>.<VVP_APP_ACCESS_DOMAIN>[:port]/`，首标签为不可预测令牌（数据库只存哈希），`app_host` 完整记录并要求 Host 完全匹配（含端口）；鉴权走子请求，应用请求保留自身 Cookie/Authorization 并由应用设置 `Set-Cookie`；控制面使用完全独立的源（8088）且不使用 Cookie 存平台 JWT。
- **理由**：不引入新集群/服务即可提供每实例独立 origin；应用登录 Cookie、根路径 `/login`、`/api`、绝对资源、WebSocket/SSE、重定向可保持真实行为；平台凭据不会随应用请求泄漏。
- **边界**：本地用 `*.verify-apps.localhost` 验证浏览器回环行为；生产必须配置与控制面不同的可注册域 + 泛域名 DNS + TLS（TLS 终止可由前置网关完成）。`localhost` 后缀下恶意应用设置 Domain Cookie 的隔离保证弱于独立注册域，UI/文档明确此限制。路径 `/p/<token>/` 保留为轻量诊断并明确 Cookie 限制。

## ADR-004 访问会话按端点复用 relay、签发即轮换令牌
- **决策**：每个端点最多保留一个 ACTIVE relay 会话；再次打开/复制地址时更新 `token_hash/app_host/expires_at` 并复用原 relay，旧链接立即失效；历史多余 ACTIVE 会话一并回收。
- **理由**：实测发现连续打开会快速消耗宿主机 relay 端口并导致第 4 次签发 502；复用后端口占用恒定 1/端点，同时轮换令牌满足短时授权与不留存浏览器秘密。

## ADR-005 手工模式先传输交付包、再停在工作区；结果不直接签正式
- **决策**：`deploy_mode=manual` 时编排器在 `sandbox/repro` 通过后把交付集合逐文件 SFTP 到 Guest `/opt/vvp-app`（校验 SHA-256 并记录到阶段 counters），随后创建 `ManualInstallationSession` 并停在 `WAITING_MANUAL`；工作区提供真实 PTY、Guest 文件与“检查当前应用”（复采 + 端点探测），结论为探索/诊断记录；`convert` 生成 draft `DeploymentRecipe`，另建干净 Guest 自动重放后才可正式签验。
- **理由**：实测发现若只创建会话不传输文件，用户需自行找路径/上传；同时保留“手工不能直接产生正式通过”的边界。
- **副作用**：手工步骤记录是用户显式填写/整理的可重放命令，不自动录制 PTY 全部输入（避免记录密码/历史）。

## ADR-006 编排作业不可自动重试，恢复按持久状态分支
- **决策**：`validation.orchestrate` 加入 `NON_RETRYABLE_TYPES`；`orchestrate/resume` 新建任务但处理器按 `compatibility_run_id/plan_id/sandbox_id/deployment_run_id` 跳过已完成阶段；遇到 `RUNNING/UNKNOWN` 的 Guest/部署进入 `NEEDS_MANUAL_RECOVERY` 而不自动重建/重装。
- **理由**：满足“关闭页面继续、Worker 重启不重复安装/不重建 Guest、失败保留现场”的可靠性要求。

## ADR-007 归档安全检查前移并拒绝而非仅警告
- **决策**：静态分析采用单次顺序扫描/双重上限校验（条目数、展开体积、压缩比、嵌套数量）与成员级路径/链接/特殊文件检查，违反即 `safety.safe_to_deploy=false` 且 `status=UNVERIFIED`；交付包创建/发布拒绝这类文件；控制面从不解压执行。
- **边界**：Docker save 层内嵌套 tar 仍由隔离 Guest 的 `docker load` 与磁盘配额/检查承担；未在控制面递归展开任意嵌套归档（避免 CPU/解压炸弹放大攻击面）。

## ADR-008 迁移只新增对象，旧流程与旧路由保持可用
- **决策**：Alembic `c3d4e5f6a7b8` 仅添加表/可空或带默认值列；`downgrade` 完全删除新增对象；旧 API 字段与旧页面（`/wizard/:taskId` 九步向导、沙箱/部署/报告页）保留。已在 vvplocal 历史数据库副本验证：升级后 23 份旧报告与 92 个旧任务保留，降级/再升级成功。

## ADR-009 候选验收清单与候选检查由真实输入生成并随确认冻结
- **决策**：确认时若无已发布验收清单，按声明的应用入口/部署方式生成最小候选清单并发布；检查来自入口端口/HTTP、systemd、磁盘余量；工程师在「就绪检查」中审阅后一次确认；后续变更需新尝试保留旧结果。
- **边界**：目前前端未提供检查项逐条手改编辑器（作为 `draft.checks` 可经 API 提交自定义数组）；清单编辑可继续使用既有 ChecklistEditor。

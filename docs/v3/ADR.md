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
- **决策**：静态分析采用单次顺序扫描/双重上限校验（条目上限 100k、展开体积上限 256 GiB、压缩比上限 500 倍且 >256 MiB 时检查、嵌套压缩包上限 500）与成员级路径（绝对路径/`..` 越界）/越界符号链接与硬链接/特殊设备文件检查，违反即 `safety.safe_to_deploy=false` 且 `status=UNVERIFIED`；交付包创建/发布拒绝这类文件；控制面从不解压执行。
- **边界**：Docker save 层内嵌套 tar 仍由隔离 Guest 的 `docker load` 与磁盘配额/检查承担；未在控制面递归展开任意嵌套归档（避免 CPU/解压炸弹放大攻击面）。

## ADR-008 迁移只新增对象，旧流程与旧路由保持可用
- **决策**：Alembic `c3d4e5f6a7b8` 仅添加表/可空或带默认值列；`downgrade` 完全删除新增对象；旧 API 字段与旧页面（`/wizard/:taskId` 九步向导、沙箱/部署/报告页）保留。已在 vvplocal 历史数据库副本验证：升级后 23 份旧报告与 92 个旧任务保留，降级/再升级成功。

## ADR-009 候选验收清单与候选检查由真实输入生成并随确认冻结
- **决策**：确认时若无已发布验收清单，按声明的应用入口/部署方式生成最小候选清单并发布；检查来自入口端口/HTTP、systemd、磁盘余量；工程师在「就绪检查」中审阅后一次确认；后续变更需新尝试保留旧结果。
- **边界**：目前前端未提供检查项逐条手改编辑器（作为 `draft.checks` 可经 API 提交自定义数组）；清单编辑可继续使用既有 ChecklistEditor。

## ADR-010 已发布配方优先复用，不重复生成方案版本
- **决策**：草稿携带 `recipe_id` 且该配方属于当前项目、已发布、且与交付包产品版本一致时，预检直接复用该 `spec`（`deploy.reuse_recipe/recipe_name/recipe_version/checks_source=recipe`），确认时也不新建配方版本；手工探索转出的配方发布后在干净 Guest 原样重放（E14/E02 实测）。前端新建页提供「复用已发布方案」下拉，复验入口自动带入绑定配方。
- **理由**：避免每次复验重新生成配方造成版本膨胀与“看似复用实际重跑不同方案”；保持人工审阅过的配方为唯一执行依据。
- **边界**：复用配方的检查项不重新生成；自动检查仍按配方登记项在 Guest 真实执行。若交付包产品版本不一致或配方为草稿/跨项目，预检明确阻断而非回退。

## ADR-011 确认与版本分配以任务行锁 + ProductVersion 行锁串行化
- **决策**：`orchestrate_task` 先对 `ValidationTask` 行 `FOR UPDATE` 串行化同一任务的并发确认；发布交付包/契约/配方/清单时再锁 `ProductVersion` 行分配版本号。
- **理由**：实测 4 并行确认同一产品版本时出现唯一约束竞争 500；加锁后并发确认均成功且每个尝试绑定唯一交付包/配方/清单版本，幂等键仍返回同一尝试。

## ADR-012 部署步骤超时成为显式失败步骤而不是悬空恢复态
- **决策**：`runner.py` 捕获 `DEPLOYMENT_RECOVERY_REQUIRED` 且 `details.cause=TimeoutError` 且 `unit_stopped=true` 时，将步骤持久化为 `FAILED`、`exit_code=124`，stderr 写入超时与已停执行单元提示并保留现场；其他恢复错误保持原 `NEEDS_MANUAL_RECOVERY` 语义。
- **理由**：超时后单元已被 runner 停止，继续标为 UNKNOWN/需人工恢复会让用户无法判断“到底停没停”；转为明确失败步骤（E15 实测 `fail-timeout.sh` 2s → exit 124）与日志可读性更好。

## ADR-013 沙箱 TTL 对活动工作与待验收自动保护，并支持显式续期
- **决策**：`reap_expired` 到期扫描前先判断：存在活动部署/编排的沙箱自动延长 1 小时（`detail.ttl_auto_extend.reason=active_work`）；已有成功部署但尚未签验的延长 24 小时（`pending_acceptance`）；只有已签验/无活动工作的过期沙箱才真实回收。新增 `POST /projects/{pid}/sandboxes/{sid}/extend {ttl_hours}`（工程师/管理员）写 `detail.ttl_last_extend` 与审计，工作区提供“延长环境有效期 12 小时”按钮。
- **理由**：长安装/长验收期间 TTL 静默回收会丢失现场；自动保护避免误杀，显式续期把决定权交给工程师并留痕。
- **复验**：E23 真实 KVM 验证 active_work/pending_acceptance/显式续期/签验后到期真实删除并回收域。

## ADR-014 健康等待与观察窗口分离：总时限 + 间隔退避 + 观察到点复查
- **决策**：`run_checks` 增加 `ready_timeout_seconds`（新生成方案默认 60s）与 `check_interval_seconds`（默认 2s，指数退避上限 5s）：首轮检查后仅对未通过的存活类检查（端口/HTTP/systemd/进程/容器/external）在总时限内重试；就绪（或超时）后再执行 `observe_seconds` 观察窗口并对通过项复查，避免“启动后立即退出”误判。每项检查的证据记录 `readiness{attempts,waited_seconds,timeout_seconds,ready}` 与 `observed_seconds`，API 检查项输出包含 `evidence`。
- **理由**：E16 要求慢启动服务在总时限内变就绪且观察窗口有实际测量；原实现仅一次性评估+观察，8s 慢启动会被误判失败（实测新样例 4 次尝试/9.82s 就绪/5s 观察复查通过）。
- **边界**：旧配方无该字段时默认 0 保持旧行为（不阻塞历史检查）；总时限可配，不设虚假 SLA。

## ADR-015 脚本自管 Docker：平台只保障运行时，不重复 load/up
- **决策**：当交付包包含 docker 归档且用户选择 `install_strategy=script` 时，仅设置 `ensure_docker=true`，由 `NativeAdapter` 确保 Guest 有 Docker 运行时（缺失时用离线资产安装并核对）；镜像加载、Compose 启动完全由安装脚本唯一执行，适配器不再生成 `load-image/compose-up` 步骤。
- **理由**：客户式 install.sh 往往自带 `docker load` 与 `docker compose up`；平台重复执行会导致二次加载/端口冲突。E12 实测步骤中无平台 load/compose-up，日志只有脚本自己的加载与启动。

## ADR-016 独立源授权每次请求实时校验用户活跃与项目角色
- **决策**：`/api/v1/preview/authorize` 除校验 Host 令牌/完整 `app_host`/会话状态/沙箱运行外，每次请求解析会话所属用户并校验其仍为启用状态且仍具备项目成员角色（含 owner/engineer/delivery/viewer 等项目角色）；成员被移除或用户停用后旧链接立即 403，重新签发 404/409。
- **理由**：访问授权不能只在签发时检查；E20 实测成员移除后旧链接 403，停止沙箱后旧链接 403 且重新签发 409。
- **边界**：旧长连接（已建立的 WebSocket）按网关/上游关闭收敛，新请求立即拒绝；路径预览与独立源令牌不互通。

## ADR-017 取消与部署前失败必须落明确终态并清理暂存
- **决策**：`runner.execute_deployment` 在安装尚未开始（交付传输/前置阶段）捕获 `ApiError` 时：取消 → 部署运行置 `CANCELLED`，其它明确错误（如 `INSUFFICIENT_GUEST_SPACE`）→ 置 `FAILED` 并记录 `failed_step/error`；不再落入 `mark_deployment_failed` 的 `UNKNOWN`。`OrchestrationContext.mark` 增加 `allow_cancelled=True` 供取消处理落 `deploy/checks/endpoints=CANCELLED`（安装已开始才取消则部署阶段落 `NEEDS_MANUAL_RECOVERY`）；沙箱创建被取消时同样落 `CANCELLED` 并清理后续阶段。
- **理由**：实测取消 5GiB 传输时旧逻辑因 `ctx.mark` 拒绝且在途状态被保守置 UNKNOWN，出现“job CANCELLED 但阶段 RUNNING/部署 UNKNOWN”的误导；修复后 job、部署运行、阶段与 UI 焦点卡一致显示已取消，未完成 `.vvp-transfer-*` 由 `publish_file finally` 清理，原制品与已完成小文件保留，可新建尝试重试成功。
- **边界**：安装步骤已开始后的取消保持人工恢复语义，不自动回滚已执行副作用；前端取消态提供“新建尝试重新执行”入口。

## ADR-018 访问端点状态随沙箱/预览生命周期同步
- **决策**：`_revoke_sessions`（停止/重置/删除沙箱）把关联 `active` 端点同步标记 `revoked`；预览会话过期回收时若该端点无其它 ACTIVE 会话也标记 `revoked`。历史遗留行保留但授权始终按沙箱 RUNNING/用户活跃/项目角色实时拒绝。
- **理由**：修复 E30 审计中发现的“沙箱删除后历史端点仍显示已授权”清理一致性问题，避免 UI 误示；新增单元测试覆盖 `_revoke_sessions`。

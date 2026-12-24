# V3 架构说明

## 1. 总览

```mermaid
flowchart LR
  UI["Vue 工作台（Workbench / NewValidation / TaskWorkspace）"] --> API["FastAPI /api/v1"]
  UI --> UP["分片上传（复用 V2 会话续传）"]
  UP --> ST[("本地不可变文件存储")]
  API --> DB[("PostgreSQL")]
  API --> Q["Job 队列（jobs / lease / fencing）"]
  Q --> ORCH["validation.orchestrate 处理器"]
  ORCH --> COMPAT["兼容性引擎 + 复现计划（复用）"]
  ORCH --> SBX["沙箱创建流水线（Host Agent / KVM）"]
  ORCH --> RUN["部署执行器（adapters + runner）"]
  RUN --> GUEST["目标 Linux Guest（SSH/SFTP/PTY）"]
  GUEST --> APP["业务应用"]
  API --> GW["Nginx 网关：8089 路径预览 / 8090 独立源应用访问"]
  GW --> GUEST
  UI --> ACC["验收 / 报告（复用 AcceptancePanel / render）"]
```

## 2. 新增数据对象（迁移 `c3d4e5f6a7b8`）

| 对象 | 关键列 | 说明 |
|---|---|---|
| `validation_tasks` 扩展 | `mode`, `draft JSONB`, `draft_revision`, `draft_updated_at` | 草稿独立于 `revision`（尝试修订），乐观锁 `draft_revision` 防多标签覆盖 |
| `delivery_bundles` | `product_version_id`, `name`, `version`, `state`, `revision`, `files JSONB`, `manifest_sha256` | 交付集合：`files` 为 `[{artifact_id, logical_path, role, sha256, size_bytes, kind, name}]`；发布时冻结 manifest、绑定产品版本与文件归属；历史版本只读，修订创建新草稿行 |
| `stage_operations` | `attempt_id`, `stage`, `state`, `job_id`, `progress`, `counters`, `error`, `recovery_hint` | 7 阶段单一权威状态（unique attempt_id+stage） |
| `application_endpoints` | `attempt_id`, `sandbox_id`, `deployment_run_id`, `name`, `port`, `path`, `source`, `probe_status`, `probe_detail`, `access_state` | 应用入口与分层探测结果 |
| `manual_installation_sessions` | `attempt_id`, `sandbox_id`, `operator_id`, `environment_fingerprint`, `state`, `steps`, `notes`, `conclusion` | 手工探索记录与复检结论，不直接签正式 |
| `preview_sessions` 扩展 | `access_mode`（path/origin）, `endpoint_id`, `app_host` | 独立源模式按 Host 首标签令牌+完整 Host 校验授权；同端点复用 relay |
| `deployment_runs` 扩展 | `bundle_id`, `bundle_manifest_sha256` | 旧 `artifact_id` 保留为主文件；部署前校验交付包 manifest 与绑定时一致 |

所有旧表/列保持可读；单制品历史流程（`/validation-tasks/{id}/attempts`、`/compatibility-runs`、`/deployment-runs`）不删除、不改变语义。

## 3. 新增 API（`/api/v1`）

- 工作台：`GET /projects/{pid}/workbench`
- 草稿/预检/编排：`PATCH /projects/{pid}/validation-tasks/{tid}/draft`、`POST .../preflight`、`POST .../orchestrate`、`POST .../orchestrate/resume`、`GET .../workspace`
- 交付包：`GET/POST /projects/{pid}/delivery-bundles`、`GET/PUT /.../{bid}`、`POST /.../{bid}/publish`、`POST /.../{bid}/revise`、`GET /projects/{pid}/artifacts/{aid}/preview`（敏感 `.env` 仅返回键名）
- 应用入口：`GET/POST /projects/{pid}/application-endpoints`、`POST /.../{eid}/probe`、`POST/DELETE /.../{eid}/access`、`POST /projects/{pid}/application-endpoints/suggest`
- 手工：`GET /projects/{pid}/validation-tasks/{tid}/manual-session`、`PATCH /projects/{pid}/manual-sessions/{sid}`、`POST .../verify`、`POST .../convert`
- 旧 `/preview/authorize` 扩展：`X-Preview-Token`（path）或 `Host`（origin）+ 模式/Host 一致性校验。

## 4. 服务端编排（`app/workbench/orchestrator.py`）

- 确认接口（`orchestrate`）：
  1. 任务行锁（`ValidationTask FOR UPDATE`）内校验 `draft_revision` 与幂等键、运行只读 `build_preflight`（真实兼容性引擎 + 复现计划在保存点内计算后回滚）；发布版本时锁 `ProductVersion` 行串行分配版本号，避免并发确认竞争；
  2. 冻结/发布：草稿交付包 → 发布并冻结 manifest；已选择且有效的已发布配方直接复用（不新建方案版本，见 ADR-010）；否则候选规则 → 发布契约、按模式生成已发布 `DeploymentRecipe`（`install_strategy=compose|script|commands`，`checks` 来自预检候选）；无清单则发布候选验收清单；
  3. 创建 `ValidationAttempt`（binding 固定 snapshot/bundle/manifest/契约/配方/清单/端点/模板/TTL/诊断标记）与 7 个 `StageOperation`，入队 `validation.orchestrate`（非重试类型，避免盲目重放），幂等键保证重复提交返回同一尝试/任务。
- Worker 处理器：
  - 复用 `api.compatibility` 创建预检/计划/确认（顺序调用同一门禁函数）；
  - 复用 `api.sandbox.create_sandbox_record` + `handle_sandbox_create` 真实创建 Guest 与复采；
  - 复用 `api.deployment.create_deployment_record` + `execute_deployment(run_id, orchestrate_job)`，把步骤事件写入同一任务事件流；
  - 手工模式先把交付包按相对路径 SFTP 到 `/opt/vvp-app` 并核对 SHA-256，再创建手工会话并停在 `WAITING_MANUAL`；
  - 部署后对端点执行分层探测（Guest 监听 → Guest HTTP → relay → 网关/浏览器）。
  - 恢复：每个阶段先看持久 ID；已完成跳过；`RUNNING/UNKNOWN` 的 Guest/部署进入 `NEEDS_MANUAL_RECOVERY`，不自动重建或重装。

## 5. 执行器升级

- `runner.py`：`bundle_files` 逐文件校验摘要→SFTP（保留相对路径、脚本 0755）→Guest 校验；`run.bundle_manifest_sha256` 在部署前与交付包实时 manifest 比对；旧单制品路径保留。
- `adapters.py`：
  - `DockerAdapter`（`install_strategy=compose`）：核对/离线安装 Docker → 逐个 `docker load` → 可选自定义步骤 → `compose config` → 镜像架构核对 → `--pull never --no-build up` → 容器状态/日志/镜像摘要；支持 compose 位于交付包子目录（`work_dir`）、`--env-file`、`-p` 与变量导出。
  - `NativeAdapter`：`script/commands` 策略不执行旧自动安装；交付包含 Docker 归档且脚本自管时仅 `ensure_docker=true` 保障运行时（不重复 load/up）；`rpm/deb/offline-bundle` 历史单制品配方保持原语义；运行脚本/命令后按需 systemd 启停与进程/监听/容器快照。
  - 部署步骤超时（`DEPLOYMENT_RECOVERY_REQUIRED + TimeoutError + unit_stopped`）转为 `exit_code=124` 的明确失败步骤并保留现场（ADR-012）。
- `execution/checks.py`：自动检查支持 `ready_timeout_seconds` / `check_interval_seconds` 健康等待（仅存活类检查 FAIL 时按间隔退避重试，总时限内就绪），随后执行 `observe_seconds` 观察窗口复查；每项证据记录 `readiness` 与 `observed_seconds`（ADR-014）。`api/deployment.py` 在检查项输出中暴露 `evidence` 与 `check_run.finished_at`。
- 归档安全（`product/analysis.py`）：流式枚举执行条目上限（100k）、展开体积上限（256 GiB 或归档 200 倍取小且下限 2 GiB）、压缩比上限（>256 MiB 且 >500 倍拒绝）、嵌套压缩包数量上限；绝对路径/`..`/越界符号或硬链接/特殊设备/管道文件一律 `safe_to_deploy=false` 并阻止进入交付包与发布。

## 6. 应用访问网关（`docker/nginx/workbench.conf` 8090）

- 监听 8090：`/_app_auth` 子请求将 `Host` 传给后端 `/preview/authorize`；授权成功后 `proxy_pass` 到 `X-Preview-Upstream`（relay）。
- 转发保留应用 `Cookie`、`Authorization`、`Set-Cookie`、`/api` 根路径、WebSocket Upgrade、大文件（`client_max_body_size 1024m`、关闭请求/响应缓冲）；仅剥离平台内部头 `X-VVP-Read-Ticket`/`X-Preview-Token`；`proxy_redirect` 将上游绝对重定向改写为应用 Host。
- 控制面与预览/应用源分离：管理端在 8088（/api），路径预览在 8089，独立应用源在 8090 且不提供任何控制面 API；生产要求独立可注册域 + 泛域名 DNS/TLS（ADR-004）。

## 7. 报告与兼容性

- `reports/render.py` 新增交付集合文件表（相对路径/角色/类型/大小/SHA-256/manifest）、安装策略、应用入口与访问范围章节；报告不包含访问令牌或业务凭据。
- 既有 verdict 门禁保持不变：预检/复现/部署/自动检查/人工验收/漂移共同决定 `PASS_IN_SCOPE / CONDITIONAL / INCOMPLETE / FAILED`。
- 兼容性矩阵与旧报告/历史尝试继续可读；旧单文件部署在报告中显示为"历史单文件部署"。

## 8. 生命周期、续期与访问授权补充

- `sandbox/service.py` 的 `reap_expired` 在到期回收前执行自动保护：存在活动部署/编排的沙箱延长 1 小时（`detail.ttl_auto_extend.reason=active_work`），已有成功部署但未签验的延长 24 小时（`pending_acceptance`）；只有无活动工作且已签验/过期的沙箱才真实删除。
- `POST /projects/{pid}/sandboxes/{sid}/extend {ttl_hours}`（engineer/admin）把 `expires_at` 顺延并记录 `detail.ttl_last_extend{at,by,hours}` 与审计；工作区「应用访问」提供“延长环境有效期 12 小时”按钮并展示当前有效期。
- 独立源网关 `auth_request` 后端每次校验：Host 首标签令牌哈希、完整 `app_host`、会话状态 ACTIVE/未过期、沙箱 RUNNING、会话所属用户仍启用且仍是项目成员；成员移除/停用/停止/撤销/过期均立即拒绝，旧链接在重新签发（令牌轮换）后失效（ADR-016）。

## 9. 前端交付集合目录导入与推断

- 目录选择使用 `webkitRelativePath` 保留相对路径并自动推断类型/角色（`compose.yaml`→compose/根目录优先建议、其他 `*.yaml`→config、`*.sh/*.py`→script、`.env*`→env、`*.md/*.txt/*.pdf`→docs、`data/`→data、归档按路径含 image/docker 判定 docker-archive），修复了多参数 `endsWith` 导致的误判；用户仍可在队列中修改。
- 修复后 E03 目录导入 11 文件交付包只需 7 个主动作（含确认）且一次确认后后台完成真实 Docker 部署（85.3s）。

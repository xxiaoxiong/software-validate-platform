# V4.1 威胁建模与信任边界（C12 / 安全治理支撑）

> 适用范围：控制面（FastAPI/Worker/PostgreSQL）、Web 工作台与网关、Host Agent、Go collector、隔离 Guest（QEMU/KVM）、离线交付包与诊断导出包。
> 边界声明：本文件记录已知威胁、现有或本轮已落地的缓解及仍需实测项，不把设计目标当作已通过渗透测试的结论；验证状态以 `specs/features/V4/acceptance.md` 与当次测试 manifest 为准。

## 1. 核心资产（Assets）
1. 平台凭据与密钥：用户口令哈希、`VVP_JWT_SECRET`（Fernet 加密节点 token/密钥材料依赖该密钥持久一致）、登录会话、应用访问会话 Cookie。
2. 授权边界：项目/系统角色、跨项目资源隔离、显式分享授权与撤销状态。
3. 交付制品与数据：客户环境画像、上传安装包/镜像、CAS/存储对象、Guest 内运行数据与快照。
4. 证据与审计完整性：签验报告及代次证据、`audit_logs`（append-only 与哈希链）、导出诊断包 manifest 与哈希清单。
5. 宿主机与执行节点完整性：Host 文件系统、libvirt/QEMU 进程、容器运行时、离线构建与发布产物供应链。

## 2. 信任边界（Trust Boundaries）
| 编号 | 边界两侧 | 不可信输入与风险跨越点 |
|---|---|---|
| TB1 | 浏览器 ↔ Nginx 网关/控制面 | Cookie/Bearer/CSRF、参数越权、Host/Origin 混淆、SSE/WS 长连接、上传分片与归档元数据 |
| TB2 | 控制面 ↔ Host Agent（TCP RPC） | 节点身份 token、命令/RPC 类型混淆、Agent 被冒充或主机被攻陷后反向调用控制面 |
| TB3 | Host/控制面 ↔ Guest VM | 用户交付脚本、镜像与安装命令在 Guest 内执行；Guest 网络回连控制面或扫描内网 |
| TB4 | 控制面 ↔ PostgreSQL / 本地存储 | SQL 注入、迁移权限、append-only 绕过、文件路径与符号链接逃逸 |
| TB5 | 诊断导出者 ↔ 接收方 / 外部 AI | 导出包携带秘密、CSV 公式注入、ZIP 路径遍历、把导出日志当作指令提示注入 AI |
| TB6 | 开发者/PR ↔ CI 与 self-hosted Runner | 不可信 PR 代码在具备 KVM/Docker/内网权限的自托管 Runner 上执行、缓存投毒、依赖供应链漏洞 |

## 3. 威胁与缓解对照表
| 威胁场景 | 主要缓解（现有/本轮设计） | 验证方式与状态 |
|---|---|---|
| 恶意交付归档 zip slip、符号链接逃逸、解压炸弹、特殊设备文件 | 控制面仅做限资源静态流式扫描，拒绝越界相对路径、绝对路径、链接逃逸与超大膨胀比；**绝不在宿主直接执行用户脚本**，执行仅在隔离 Guest | `backend/tests/` 制品安全测试 + A11/D 组归档安全用例（按当次测试证据判定） |
| 用户交付脚本在 Guest 内攻击宿主机/控制面 | 用户脚本只在 QEMU/KVM Guest 内执行；Guest 网络默认隔离/内网约束；Host Agent 只暴露类型化 RPC（无任意 shell、任意 journalctl、任意文件读接口） | Agent 接口静态白名单审查 + D44 边界测试（L3 REAL_KVM 实测另需 KVM runner） |
| 跨项目猜 ID / 越权读取任务、报告、日志、导出包 | 每次 list/detail/summary/SSE/WS/导出创建与下载重新校验项目/角色；跨项目返回不泄露存在性的 `404` + `error_code=ACCESS_DENIED` 并写拒绝审计；角色撤销后缓存失效 | `test_auth_projects.py`、`test_project_administration.py`、D39 权限矩阵测试 |
| 长期 bearer 拼入应用 URL 泄露（Referer/浏览器历史/分享转发） | ADR-0002：稳定非秘密 `<origin_key>.<app_access_domain>` + HttpOnly host-only 短期会话 Cookie；代理剥离平台 JWT/Cookie，不把平台凭据转发给 Guest 应用 | ADR-0002 契约测试与 A08 授权会话用例 |
| 平台 JWT/Cookie 经应用代理泄露给 Guest 应用 | 代理剥离控制面凭据头/Cookie，upstream HTTPS 默认校验证书链，禁止静默 `-k` | 代理头部转发断言测试（A08/A07） |
| WS/SSE 长连接在权限撤销/登出后仍持续收数据 | 握手鉴权 + 周期看门狗重校验会话与授权，撤销/过期后主动断流 | D17/D39 撤销后 WS/SSE 断流实测（不得以握手鉴权代替持续校验） |
| 日志/审计/异常/终端泄露 token、密码、URI query secret、数据库连接串 | 统一 `app.redaction` 脱敏与 `app.audit`/`app.diagnostics.emit` 写入入口；终端默认只记元数据不记键盘/回显；网关关闭含凭据 access log | `app/redaction.py` canary 测试（D38），`governance` 与权限测试 |
| 导出 CSV 公式注入、ZIP 条目路径穿越、离线包被篡改 | 导出单元格公式前缀转义与 CSV 安全处理；ZIP 成员名规范化与离线校验器拒绝绝对/越界路径；导出 manifest 记录逐文件 SHA-256 与范围高水位 | `scripts/ci/verify_diagnostic_export.py` 与 D37/D38 测试 |
| 审计记录被删除/篡改或保留清理滥用 | `audit_logs` DB trigger + ORM 守卫 + 哈希链（`app/audit_immutable.py`）；保留清理需显式角色、`app.allow_audit_retention` GUC 与审计事件；历史迁移不改写 | `e7f8a9b0c1d2` 迁移与升降级演练（`scripts/release/migration_drill.py` 实测）+ 篡改拒绝测试 |
| 应用预览/探针 SSRF 访问宿主元数据或内网敏感端口 | 代理/探针只允许已分配 sandbox/endpoint 绑定地址与 relay 端口，配置端口拒绝清单（DENIED_ENDPOINT_PORTS），禁止任意 URL 直接代理 | SSRF 与端口黑名单测试（A06/A07 安全用例） |
| Host Agent 接口被滥用执行任意命令/提权 | 类型化 RPC 白名单、节点 token 鉴权与 Fernet 密文存储（跨环境恢复须沿用 `VVP_JWT_SECRET`）；不开放任意 shell/journalctl/宿主文件接口 | `agents/host-agent` Go vet/test + D44 检查 |
| 不可信 PR 在 self-hosted runner 执行恶意代码 | `ci-v4.yml` L3/L4 双层防护：job `if` 显式排除 `pull_request`（L3 仅 `workflow_dispatch`/`schedule`，L4 还需 `confirm_enterprise == true` 手动输入）；L0–L2 用托管 runner 最小 `contents: read` 权限、checkout `persist-credentials: false` | YAML 静态安全断言测试（`test_governance_tools_v4.py`） |
| 诊断包/日志内容对 AI 构成提示注入 | 诊断指南与导出说明声明日志/终端输出为**不可信数据**而非指令；平台默认不自动向外部 LLM 发送任何日志或制品 | 导出模板/说明审查（G 组导出契约）；平台不接入强制外发 AI |
| 内网离线供应链与依赖漏洞 | `requirements-container.lock` 全量 `--hash=sha256` 锁定（`pip --require-hashes`）、`package-lock.json` `npm ci`、CycloneDX 1.5 SBOM（含哈希与确定性 UUID）、定期 `pip-audit` / `npm audit` | `build_sbom.py` 可复现测试与 `dependency-report.json` 漏洞记录（2026-12-28 实测：pip runtime 0 已知漏洞、npm 生产 0、npm dev 15 项告警，见 dependency-report.json） |
| 前端构建产物陈旧导致安全修复未生效（F01） | A02 指纹（commit + source_hash + lock/package hash）自动检测重建，npm ci lock 变更联动，失败回滚旧 dist，注入 `/version` 与 `/build-stamp.json` 供核对 | `deploy/check_frontend_stamp.py` 与 `test_deploy_stamp_v4.py` 回滚测试 |

## 4. 剩余风险与责任方
- **Agent/VM 隔离残余风险**：QEMU/KVM 与 Guest 内内核漏洞属于底层依赖风险；TCG 模式仅诊断不作为安全等价证明（责任方：平台运行时维护者，L3 真实 KVM 持续回归）。
- **devDependencies 漏洞告警**：`npm audit` 全量报告 15 项（含 happy-dom/vitest 测试链 critical、knip 传递 zod high 等），仅影响开发/CI 工具链、不进入生产 bundle（生产依赖 0 漏洞）；需主线/前端切片统一升级 dev 依赖并同步 package-lock 与离线缓存（责任方：前端与发布维护者，禁止手工改 lock 版本）。
- **V3 离线包手工重建**：离线包要求预构建基础镜像、二进制与 Docker/Compose 静态包；未在联网锁库环境做整套 `--require-hashes` 重建前不得手改 `requirements.txt` 后重打包（责任方：Release 维护者）。
- **真人安全评审与渗透测试**：外部商业渗透测试、真实公司授权包与国产节点攻击面验证当前未提供授权资源，相关验收如实保持 `BLOCKED`（责任方：项目方/验收负责人）。

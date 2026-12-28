# ADR-0004 统一脱敏、保留配额与审计防篡改边界

- 状态：`Accepted`（V4.1）

## 1. 脱敏（`app/redaction.py`，`redaction_version="1"`）
- **多层防线**：采集/写入前脱敏（`record_audit`、`append_event`、`emit_event`、`JsonFormatter`、步骤日志 `_save_step`/`live_output` 复用同一函数）、序列化/API 输出前脱敏、导出写入前逐条二次脱敏。任一层绝不假定上游已干净。
- **字段名规则（大小写不敏感，去 `_ -` 后匹配）**：`password, passwd, secret, token, authorization, cookie, setcookie, apikey, privatekey, sshkey, credential, clientsecret, bearer, jwt, sessionsecret, signingkey` 等键名（包含匹配）→ 值替换为 `"<redacted>"`（对 `*_id`、`token_hash` 等元数据字段采用精确键名白名单豁免：`endpoint_id, session_id, preview_id, client_id, trace_id, request_id, span_id, operation_id` 不含秘密，可保留）。如 `token_sealed`、`auth_token`、`id_token`、`access_token`、`refresh_token` 一律脱敏。
- **值模式规则**：
  - PEM 私钥/证书私钥块：`-----BEGIN ... PRIVATE KEY-----` 至 `-----END ... PRIVATE KEY-----`（若只有 BEGIN 无 END 则截到字符串末尾）→ `<redacted-private-key>`；
  - `Authorization: Bearer ...` / `Bearer <token>` → `Bearer <redacted>`；
  - JWT 三段式 `eyJ...` → `<redacted-jwt>`；
  - URI userinfo（`scheme://user:pass@`）→ `scheme://<redacted>@`；DB URI 密码同样覆盖；
  - URL query 敏感参数（`token, access_token, ticket, key, api_key, apikey, password, secret, signature, sig, code` 中的凭证类；`code` 仅在 OAuth callback 路径谨慎处理，默认覆盖 `ticket/token/key/secret/password/sig/signature`）值 → `<redacted>`；
  - Cookie / Set-Cookie 头行整行值 → `<redacted-cookie>`；
  - 键值对文本（日志/命令回显）`password=...`、`TOKEN: ...`、`SECRET="..."` → 保留键名、替换值；
  - ANSI 转义序列与 OSC 控制序列、NUL 字节全部剥离；CRLF 注入防护：写 JSONL 时 JSON 转义保证单行，`message` 内原始 `\r` 替换为 `\\r` 或空格，CSV 中换行保留在引号内但公式前缀转义（首字符为 `= + - @` 或前导空白后跟这些字符 → 前置 `'`）。
- **不改坏诊断要素**：SHA-256（64 hex）与 git commit（40 hex）属于证据哈希，**不**当 token 删除；`error_code`、状态码、trace/request/job/task/attempt ID、退出码、耗时、步骤名完整保留。内网 IP/路径按策略 `pseudonymize_ip` 处理：开启时以平台密钥 HMAC-SHA256 截 12 hex 生成稳定别名 `ip-<12hex>`（同一导出/同一环境内可关联，跨环境不可直接反推；原始内部排查模式可保留 IP 给具 `audit.read`/`audit.read_system` 权限者）。
- **失败关闭**：`redact_value` 自身异常时返回 `{"_redaction_failed": true}` 并丢弃原值，绝不原样返回输入；导出遇到标记行计入 `redaction_failures` 并跳过共享敏感字段。

## 2. 保留与证据保护
| 类别 | 默认期限 | 清理规则 |
|---|---|---|
| 操作/安全审计 `audit_logs`（含 `diagnostic_events` 对应 audit 投影） | 180 天（`audit_days`） | 到期批量删除需平台管理员能力 `retention.manage` 或专用保留任务；在同一事务先写一条 `retention.cleanup` 审计（保留清理元数据与行数，不递归删自身）、设 `SET LOCAL app.allow_audit_retention = 'on'`，按 `created_at < cutoff` 分批（≤1000/批）删除并同步删除对应投影；正在法律保留/签验争议的不自动删 |
| 业务过程 `diagnostic_events(category='timeline')` / `job_events` | 90 天（`timeline_days`） | 只清理未关联有效签验代次证据的普通过程投影；`job_events` 历史保留沿用任务策略，不主动批量删 JobEvent 以免破坏运行中/历史任务 SSE |
| 诊断运行 JSONL 段 / `LogFile(kind='runtime_segment')` | 30 天（`runtime_days`），debug 段按 14 天（`debug_days`） | 未封存且未超期的活动段绝不清理；过期且未 `protected` 的段删除文件与索引并记清理计数；被导出引用的段若在导出后过期不影响已完成导出包（包有独立 TTL） |
| 签验证据（`protected=True` 或关联有效 `AcceptanceSignoff`/未删除正式报告的步骤日志与快照） | 跟随报告/签验保留策略 | **绝不**被常规日志 GC 清理；删除报告/显式清理前做引用保护检查 |
| 导出包 `diagnostic_exports` | 7 天（`export_ttl_days`） | 到期 `state='EXPIRED'` 并删除 zip 文件；下载拒绝并写审计（或拒绝详情查看敏感内容） |

- 存储水位：导出前与 GC 时检查 `shutil.disk_usage(storage_path)`；可用空间 < `disk_alert_free_bytes` 时禁止新导出（`INSUFFICIENT_STORAGE`）、优先清理过期导出与过期非保护运行日志并写告警；不抢占部署空间。
- 保留策略修改（`PUT /system/audit-policy`）仅平台管理员，缩短审计保留期在变更前立即对超期数据执行一次带审计的保护性清理（或按策略明确仅对后续 GC 生效，ADR 选定：**缩短审计保留不自动追溯删除既有历史审计，下一次显式/周期保留任务才清理**，并在策略响应和审计中注明 `effective='next_gc'`，防止一次误操作瞬间抹掉历史审计）。

## 3. 防篡改与边界（诚实声明）
1. 应用层 SQLAlchemy `before_update`/`before_delete` 事件守卫阻止 ORM 修改/删除 `AuditLog`（除非 session `info['allow_audit_retention']=True` 的受控保留事务）。
2. 数据库层触发器 `audit_logs_immutable_guard`：
   - `UPDATE`：仅允许 PostgreSQL 外键 `ON DELETE SET NULL` 将 `project_id` 从非空改为 `NULL`（且 `OLD.project_scope_key`/`OLD.scope` 不变、其余所有列完全相同），其他一律 `RAISE EXCEPTION`；即便 SET NULL 后该行 `scope` 仍为原 `'project'`（或迁移 legacy 的 `'legacy'`），查询系统审计只认 `scope='system'`，项目历史审计仍可按 `project_scope_key` 被平台管理员检索，绝不“洗白”为普通全局系统记录。
   - `DELETE` / `TRUNCATE`：除非 `current_setting('app.allow_audit_retention', true) = 'on'`，否则拒绝。
3. 每行 `row_hash = sha256(prev_row_hash + canonical_entry_json)`，`prev_row_hash` 取插入时事务内最近一行（通过 PostgreSQL 事务级 advisory lock 串行化链写入，避免并发分叉）；审计查询详情可返回该行哈希，自诊断/离线脚本可校验哈希链连续性。
4. **边界声明**：同一数据库超级管理员既能改数据也能改哈希链/触发器，因此本机制是“防应用误改、防普通业务角色篡改、可检测非协同篡改”的完整性证据，**不是**绝对抗恶意 DBA 的 WORM。若客户合规要求强不可否认性，后续通过外部签名锚定/WORM 存储扩展（当前范围外，明确写入风险文档）。

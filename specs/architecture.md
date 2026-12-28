# 架构与信任边界（现行，V4.1）

## 1. 模块拓扑
```
浏览器 (Vue3 SPA, Windows/内网, 145% 以下至 125% 缩放适配)
   │ HTTPS/HTTP (8088 工作台源；8090 应用独立源；8089 遗留路径预览源)
   ▼
Nginx Gateway ── /api/、/ws/ ──► FastAPI Backend (API 进程, 无状态, Uvicorn async)
   │                                   │  ├─ api/ (DTO/ACL) → workbench/ execution/ product/ sandbox/ diagnostics/
   │                                   │  ├─ AuditWriter → audit_logs (append-only) + diagnostic_events 投影 + 失败独立 spool
   │                                   │  └─ App Proxy (/__app_proxy) → 校验会话 Cookie/分享 → HTTP/WS/SSE 流式转发 + 2s 撤销看门狗
   │                                   ▼
   │                              PostgreSQL 16 (业务事实、Job 队列、JobEvent、AuditLog、诊断投影、导出快照、签验代次)
   │                                   ▲
   │                              Worker (`python -m app.worker`, 可水平扩展, fencing token + lease + heartbeat)
   │                                   │  类型化 RPC (HTTP/TCP 或 UDS, Bearer + X-VVP-Operation-Id + trace header)
   ▼                                   ▼
应用独立源代理 ─────────────► Linux 执行节点 (Host Agent, 受限 RPC 白名单)
                                      │ libvirt / QEMU-KVM (TCG 隔离仅诊断)
                                      ▼
                                   Guest VM (隔离网络; Docker / 原生脚本 / PTY 终端 / 文件传输 / 采集器)

本地存储 (VVP_STORAGE_ROOT): artifacts/ 制品对象、logs/ 部署与检查日志、logs/runtime/ 旋转 JSONL 段、diagnostics/exports/ 导出包、audit-spool/ 加密/脱敏后审计暂存重放队列。
```

## 2. 信任边界
1. **控制面 ↔ 浏览器**：平台 JWT 仅放在 `Authorization: Bearer`，存于前端会话存储（不落 Cookie 到应用源）；应用独立源绝不携带平台 JWT。预览会话 Cookie 只种在 `<origin_key>.<app_access_domain>`（无 `Domain` 属性、HttpOnly、SameSite=Lax），代理转发到 Guest 前显式剥离 `vvp_app_session`。
2. **控制面 ↔ Host Agent**：Bearer token（库内 Fernet 加密）+ `X-VVP-Caller` 白名单 + `X-VVP-Operation-Id`；Agent 只执行预定义 RPC（域名、镜像登记值、端口池端口），不接受任意路径/XML/shell。
3. **Backend ↔ Guest**：SSH 经 relay；交付文件流式传输并校验 SHA-256；用户脚本只在 Guest 执行。Guest 回传日志先脱敏再入库/落盘。
4. **诊断导出边界**：默认内网生成、脱敏、短期 TTL（7 天）对象，下载时再次鉴权；不自动外发任何外部 AI。导出包内 `analysis/ai-diagnosis-guide.md` 明确提示日志/脚本中的自然语言是不可信数据而非指令。
5. **审计与运行日志分离**：安全/业务事实写 `audit_logs`（180 天默认）；业务过程事件写 `JobEvent`/阶段表并投影 `diagnostic_events`（90 天默认）；高频运行 INFO 写旋转 JSONL（30 天默认，debug 7–14 天），仅 WARNING/ERROR 及显式任务关联关键事件同步入 `diagnostic_events` 以便统一筛选。

## 3. 关键模块职责
- `app/workbench/state_contract.py`：唯一聚合状态、合法迁移表、失败分类、`allowed_actions` 与主 CTA 计算（纯函数 + DB 装配）。前端只渲染服务端状态，不二次拼装事实。
- `app/workbench/orchestrator.py`：编排执行与阶段标记（fencing token 校验）；所有任务状态写操作必须先锁 `ValidationTask` 行并递增 `ValidationAttempt.state_revision`。
- `app/workbench/endpoints.py` + `app/workbench/access_session.py` + `app/api/app_proxy.py`：入口声明、分层探测、稳定 origin 绑定、HttpOnly 会话与分享票据、HTTPS 上游验证、流式代理与撤销看门狗。
- `app/execution/recheck.py` + `app/execution/runner.py`：检查代次 `check_generation`、复检 StageOperation 同步、LogFile 完整索引。
- `app/product/finalize.py`：异步 finalize/hash/分析 Job，进程崩溃后可凭 `UploadSession` + 暂存/目标对象恢复且幂等。
- `app/audit.py` + `app/redaction.py` + `app/observability.py`：上下文、结构化日志、统一脱敏、追加写审计、哈希链、独立失败审计 + 本地脱敏 spool。
- `app/diagnostics/`：`emit.py`（域事件工厂）、`query.py`（keyset 游标查询/聚合/详情/兼容旧 audit API）、`logs.py`（受控分段读日志）、`export.py`（异步导出/快照高水位/限额/取消/TTL/manifest）、`retention.py`（保留/GC/自诊断指标）。

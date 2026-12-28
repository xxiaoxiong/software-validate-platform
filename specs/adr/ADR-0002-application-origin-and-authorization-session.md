# ADR-0002 稳定应用 Origin 与独立短期授权会话、HTTPS 上游策略

- 状态：`Accepted`（V4.1，替代 V3「URL 首标签即长期 bearer token」的授权方式）

## 背景
项目既有约定（用户已确认的产品诉求）：应用预览入口需要固定、可复用、多次打开的地址，不能每次点击都换随机链接；应用部署完成后自动准备好入口，多处页面一致展示。V3 后期将可解密的长期 bearer 复用进 URL（`token` 作为 host 首标签或 `/p/<token>/`），导致：URL 被转发/收藏/日志泄露即等于泄露访问权；`issue_access` 每次把 `created_by` 改成最后点击的人导致原授权者权限语义被覆盖；撤销与 URL 耦合（撤销后重签 URL 改变）；握手后建立的 WebSocket/SSE 在撤销后不会主动断开。此外 Guest HTTPS 探测使用 `curl -k`，静默忽略无效证书；代理固定 `http://` upstream，HTTPS 应用不可用。

## 决策：稳定非秘密 Origin 与授权分离
1. **稳定 origin 标识 `origin_key`**：`ApplicationEndpoint.origin_key` 是创建时生成的 20 位小写十六进制**非秘密随机标识**（仅作 DNS 标签路由键，不具任何授权能力）。应用独立源地址固定为 `http(s)://<origin_key>.<app_access_domain>[:port]<path>`，在同一端点/沙箱生命周期内保持不变：重复打开、重复点击、撤销后重新开启都保持同一 `url`。没有配置 `app_access_domain` 时回退路径预览并在 `mode='path'` 与 `warnings` 中明确降级语义与 Cookie 限制（不作为独立源登录验收通过证据）。
2. **列表不泄露任何可转用秘密**：`endpoint_with_access` / 列表接口返回：
   - `access.url`：稳定非秘密 origin URL（未开启访问也可知道地址结构，但能否访问完全取决于会话 Cookie；未运行沙箱或已撤销时标记 `access_state`）；
   - `access.authorized`（当前请求用户是否有有效会话）、`access.session_expires_at`、`access.mode`、`access.warnings`；
   - **不返回** `token_sealed`、长期 token、有效 `launch_url` 一次性票据或 Cookie。
3. **本人访问会话（`POST .../access`）**：
   - 权限：项目成员具备 `endpoint.access` 能力（viewer 及以上按矩阵）即可为**本人**开启会话；`delivery` 及以上可管理共享/撤销。检查沙箱 `RUNNING`（不强制 `probe_status=REACHABLE` 才能开启授权，但 UI 明确提示未探测通过的风险；无 URL/沙箱停止/撤销时返回准确状态）。
   - 复用/创建 `PreviewSession` 作为中继绑定（`access_mode='origin'`，复用同一 `relay_port` 并在 Host Agent 侧保证只添加一次 relay；`PreviewSession.token_hash` 仅用于兼容记录，不再放进 origin URL），`created_by` 记录首次创建者不被后续打开者覆盖（另记录 `last_opened_by` 于 detail/审计）。
   - 为该用户创建/复用有效 `AccessSession(kind='user', user_id=current_user.id, token_hash=sha256(secret), expires_at=会话期限)`，会话默认 TTL `app_access_ttl_seconds`（默认 3600s，最大不超过沙箱 `expires_at`）。明文 secret 仅用于生成一次性 bootstrap ticket，**会话 Cookie 值是 `<session_id>.<secret>`**。
   - 生成单次 `AccessTicket(kind='bootstrap', max_uses=1, expires_at=now+120s)`，返回 `launch_url = http://<origin_key>.<domain>:<port>/__vvp_session?ticket=<ticket>`。浏览器新标签打开 `launch_url`：后端验证 ticket（hash 匹配、未用、未过期、未撤销、`app_host` Host 头精确匹配）→ 原子置 `used_count=1` → `Set-Cookie: vvp_app_session=<sid>.<secret>; Path=/; HttpOnly; SameSite=Lax`（**不设 Domain**，host-only 隔离；HTTPS 部署时附加 `Secure`）→ 302 到干净的 `endpoint.path`。
4. **日常刷新/书签直达（稳定 URL 直接打开）**：浏览器请求 `<origin_key>.<domain>/...`：
   - 带有效 `vvp_app_session` Cookie 且端点未被整体撤销、沙箱 RUNNING、用户启用且仍有项目成员角色 → 允许转发。
   - 无有效 Cookie 且请求为浏览器页面导航（`Accept` 含 `text/html` 且非 `/api`/`assets` 等静态资源，或顶层导航 `Sec-Fetch-Mode: navigate`）→ 302 重定向到工作台控制面 `/app-auth?endpoint_id=...&return=<url编码的相对或同源应用路径>`（控制面源）；控制面 `/app-auth` 前端页若已登录平台则调用 `POST .../access` 拿 `launch_url` 自动跳回，未登录则先跳登录后再执行。若后端独立处理且无需前端页，也可由后端生成一次性票据后经控制面鉴权端点完成；前后端实现需保证匿名用户绝不绕过登录获得会话。
   - 非 HTML 请求（API/静态）无有效会话 → 401/403 拒绝（不返回 Guest 内容）。
5. **显式分享**：`POST .../shares` 显式创建 `AccessTicket(kind='share', max_uses=N, expires_at=now+ttl, created_by=user.id)`，返回带明文 share ticket 的完整 `http://<origin_key>.<domain>/__vvp_session?ticket=...` URL（只在创建响应中出现一次，库中只存 hash）。分享链接兑换出的 `AccessSession(kind='share', user_id=NULL, expires_at=min(now+会话剩余, share.expires_at))` 只依赖分享票据的有效期与撤销状态，不要求访问者具有平台账号，但权限范围严格限于该单个端点端口。每次创建/兑换/撤销写审计。撤销分享或整体撤销访问会吊销对应 `AccessSession`。
6. **撤销与实时断流**：
   - `AccessSession` 每次请求检查：`revoked_at IS NULL`、`expires_at > now`、`AccessTicket`（若为 share 兑换，其来源 grant 未撤销）或关联 `PreviewSession` 状态允许；`Sandbox.state == 'RUNNING'`；kind='user' 时 `User.is_active` 且 `project_role(user, project_id)` 非空。
   - 撤销（`DELETE .../access`、沙箱停止/重置/删除、会话到期、成员移除/账号停用）立即让后续 HTTP 请求 401/403。
   - **已建立 WebSocket/SSE 强制断开**：8090 网关不再直接把流量透传到 relay 了事，而是反代到后端 `app_proxy`（`proxy_pass http://$app_proxy_backend` 其中 `$app_proxy_backend = "backend:8000"`，`proxy_pass http://$app_proxy_backend/__app_proxy` 保留原始 URI 与 Host 通过 `X-Original-URI` 与 Host 传递，或后端路由按 Host 解析 origin_key + 原始路径）。
     - 后端 HTTP 代理使用 `httpx.AsyncClient.stream` 流式收发；SSE（`text/event-stream`）在流读取与后台「每 1.5s 复查会话/沙箱状态」任务之间用任务取消监听，撤销后 ≤2s 主动结束流并关闭上游连接。
     - WebSocket 使用 FastAPI `WebSocket` 接收浏览器连接、`websockets.connect` 连接上游 `ws://`/`wss://`，双向转发任务 + 每 1.5s 权限复查任务 `asyncio.wait(..., return_when=FIRST_COMPLETED)`：权限失效时立即关闭两端 WebSocket（关闭码 `1008` / policy violation），测试以真实 WS echo 上游验证撤销前消息可达、撤销后已建立连接在阈值内收到关闭且无法继续收发。
     - 短请求（普通 REST/静态资源）逐请求鉴权，响应 `Cache-Control: no-store` 仅针对控制面/鉴权响应（应用自身缓存策略透传但私有授权响应默认 `Vary: Cookie`）。

## HTTPS Upstream 支持矩阵与策略（A07）
| 项 | 策略 |
|---|---|
| Guest 协议 | `ApplicationEndpoint.protocol` ∈ `http` / `https`；Nginx/后端代理到 relay 的上游 scheme 由 `PreviewSession.scheme`（与 endpoint 同步）决定：`https` 时连接 `https://<relay_host>:<relay_port>`（Host Agent relay 是 TCP 透传，TLS 在 Guest 终止，因此上游请求 `https://relay_host:relay_port` 会以 TCP 透传到 Guest 的 HTTPS 服务 —— 注意 SNI 与证书 SAN：relay 透传 TLS 时上游主机名是 relay_host，而证书签给应用域名或 localhost。为准确支持 SNI/Host 校验，后端代理通过 HTTP CONNECT 语义直连 relay TCP 并在其上包装 SSL 时设置 `server_hostname` 为声明的应用 TLS 名，默认可用 `endpoint.guest_host` 或显式 `tls_server_name` 配置字段；第一版采用 `ssl.create_default_context(cafile=...)`，`server_hostname` 取配置的 `tls_server_name`（默认 `127.0.0.1` 若证书签给 IP/localhost，或用户声明域名））。 |
| 证书验证 | **默认强制验证证书链与主机名，绝不 `verify=False` 或 `curl -k`**。自签/内网 CA 通过平台配置 `VVP_APP_UPSTREAM_CA_BUNDLE`（PEM 文件路径，挂载给 backend/worker 可读）提供受信 CA。证书不受信时探测标 `guest_http=FAIL`（`error_code='UPSTREAM_TLS_UNTRUSTED'`）且代理返回 `502` + 明确说明，绝不静默放行。 |
| SNI / Host / 转发头 | 上游 TLS SNI 取 `tls_server_name`（或 host），HTTP `Host` 默认保留浏览器访问的应用 Host（也可按 endpoint 配置），并设置标准 `X-Forwarded-Proto`、`X-Forwarded-Host`、`X-Forwarded-For`；不透传平台内部头（`X-VVP-*`、`X-Preview-Token`、`X-Read-Ticket`）。 |
| 301/302 跳转 | 相对跳转原样透传；指向上游内部地址（`127.0.0.1:guest_port`、`relay_host:relay_port`）的绝对 Location 重写为应用 origin URL；跳向外部域名（如外部 IdP/OAuth）的 Location 保留原外部地址并在支持矩阵声明外部认证回调域名限制。 |
| WebSocket / SSE | 独立 origin 模式支持 Upgrade 与流式无缓冲；`/p/<token>/` 遗留 path 模式仍为轻量诊断（剥离 Cookie/Authorization、不支持 Cookie 登录与根绝对路径）。 |
| 不支持项明确声明 | 公网 OAuth 固定回调白名单未配置、双向 mTLS（客户端证书）应用、自定义 TCP/UDP 非 HTTP 协议入口不经 HTTP 应用代理（非 Web 任务用命令/检查结果验收）。 |

## 后果与迁移
- 数据库迁移为现有 `origin` 模式的 `PreviewSession` 生成非秘密 `origin_key`（写回关联 `ApplicationEndpoint`），旧含 token 的 URL 不再作为授权凭据；浏览器旧书签若 host 首标签是旧 32hex token，后端识别为 legacy host 并返回明确失效页/引导回工作台重新打开（不泄露应用）。
- 保留 `GET /api/v1/preview/authorize` 供遗留 `/p/<token>/` 路径预览 `auth_request` 使用；同时支持在携带 `Cookie: vvp_app_session=...` 时对 origin host 做鉴权（纵深防御，兼容旧测试与直接 auth_request 部署形态）。`test_workbench_v3.py` 中假定「Host 首标签即 token、仅凭 Host 200」的断言按新 ADR 更新为「Host 本身不含秘密，带合法会话 Cookie 才 200」。

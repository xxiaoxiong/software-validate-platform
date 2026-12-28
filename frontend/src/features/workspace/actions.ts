import type {
  ActionDescriptor,
  ActionHandlerKind,
  EndpointLayerSummary,
  EndpointRow,
  StageRow,
  WorkspaceState,
  WorkspaceTabKey,
} from './types'

export const STAGE_LABELS: Record<string, string> = {
  precheck: '预检',
  plan: '计划',
  sandbox: '环境创建',
  repro: '环境复现',
  deploy: '部署',
  checks: '检查',
  endpoints: '入口',
  acceptance: '验收',
  report: '报告',
}

export const STAGE_FULL_LABELS: Record<string, string> = {
  precheck: '静态兼容性预检',
  plan: '复现计划确认',
  sandbox: '创建验证环境（Guest）',
  repro: 'Guest 环境复采',
  deploy: '传输与部署',
  checks: '自动检查',
  endpoints: '应用入口探测',
  acceptance: '业务验收',
}

export const STAGE_STATES: Record<string, string> = {
  PENDING: '等待中', RUNNING: '执行中', SUCCEEDED: '已完成', FAILED: '失败', BLOCKED: '阻断', SKIPPED: '跳过',
  WAITING_MANUAL: '等待手工安装', NEEDS_MANUAL_RECOVERY: '需人工恢复', CANCELLED: '已取消',
}

export const DEPLOY_STATES: Record<string, string> = {
  QUEUED: '排队中', RUNNING: '执行中', SUCCEEDED: '已完成', CHECKS_FAILED: '自动检查未通过', FAILED: '失败',
  UNKNOWN: '需人工恢复', CREATED: '已创建', CANCELLED: '已取消',
}

export const FAILURE_CLASS_LABELS: Record<string, string> = {
  environment: '环境/沙箱失败', capacity: '容量或配额不足', transfer: '交付传输/校验失败',
  dependency: '依赖缺失', install: '安装执行失败', health: '自动检查未通过',
  endpoint: '应用入口未就绪', gateway: '中继/网关/通道异常', auth: '认证或会话失败',
  permission: '权限不足', storage: '平台存储异常', platform: '平台执行异常', business: '业务验收未通过',
}

export const ACTION_LABELS: Record<string, string> = {
  'open-application': '打开应用',
  'view-diagnostics': '查看诊断',
  'external-diagnostics': '打开完整诊断中心',
  'retry-check': '重新执行检查',
  'retry-endpoint': '重新探测入口',
  resume: '恢复/继续编排',
  'rerun-install': '重跑安装',
  'new-attempt': '新建尝试',
  cancel: '取消任务',
  orchestrate: '开始执行验证',
  preflight: '重新预检',
  acceptance: '业务验收与签验',
  sign: '提交签验',
  report: '生成报告',
  'generate-report': '生成报告',
  'download-report': '下载最新报告',
  terminal: '打开 Guest 终端',
  'open-terminal': '打开 Guest 终端',
  files: '浏览 Guest 文件',
  logs: '查看安装日志',
  manual: '打开手工安装面板',
  'manual-verify': '手工安装复检',
  'convert-recipe': '转为配方草稿',
  'export-diagnostic': '导出当前尝试诊断包',
  'export-diagnostic-package': '导出诊断包',
  draft: '继续完善草稿',
  'view-progress': '查看执行进度',
}

const ALIAS_MAP: Record<string, string> = {
  view_diagnostics: 'view-diagnostics',
  open_diagnostics: 'view-diagnostics',
  external_diagnostics: 'external-diagnostics',
  open_application: 'open-application',
  open_app: 'open-application',
  retry_check: 'retry-check',
  retry_checks: 'retry-check',
  checks: 'retry-check',
  retry_endpoint: 'retry-endpoint',
  rerun_install: 'rerun-install',
  new_attempt: 'new-attempt',
  download_report: 'download-report',
  generate_report: 'generate-report',
  export_diagnostic: 'export-diagnostic',
  export_diagnostics: 'export-diagnostic',
  export_diagnostic_package: 'export-diagnostic-package',
  open_terminal: 'terminal',
  open_files: 'files',
  view_logs: 'logs',
  manual_verify: 'manual-verify',
  verify_manual: 'manual-verify',
  convert_recipe: 'convert-recipe',
  resume_orchestration: 'resume',
  cancel_task: 'cancel',
}

export function normalizeActionId(raw: string | null | undefined): string {
  const key = String(raw || '').trim()
  if (!key) return ''
  if (Object.prototype.hasOwnProperty.call(ALIAS_MAP, key)) return ALIAS_MAP[key]
  return key.replace(/_/g, '-')
}

const KNOWN_ACTIONS = new Set([
  'open-application', 'view-diagnostics', 'external-diagnostics', 'retry-check', 'retry-endpoint',
  'resume', 'rerun-install', 'new-attempt', 'cancel', 'orchestrate', 'preflight', 'acceptance',
  'sign', 'report', 'generate-report', 'download-report', 'terminal', 'open-terminal', 'files',
  'logs', 'manual', 'manual-verify', 'convert-recipe', 'export-diagnostic', 'export-diagnostic-package',
])

export function isKnownAction(actionId: string): boolean {
  return KNOWN_ACTIONS.has(normalizeActionId(actionId))
}

export function resolveActionHandlerKind(actionId: string): ActionHandlerKind {
  const id = normalizeActionId(actionId)
  switch (id) {
    case 'open-application':
      return 'open-app'
    case 'external-diagnostics':
      return 'external-diagnostics'
    case 'export-diagnostic':
    case 'export-diagnostic-package':
      return 'export-diagnostics'
    case 'orchestrate':
      return 'orchestrate'
    case 'resume':
    case 'retry-check':
    case 'retry-endpoint':
    case 'rerun-install':
    case 'new-attempt':
    case 'cancel':
      return 'api-task-action'
    case 'manual-verify':
      return 'manual-verify'
    case 'convert-recipe':
      return 'convert-recipe'
    case 'download-report':
      return 'download-report'
    case 'report':
    case 'generate-report':
      return 'generate-report'
    case 'preflight':
      return 'link'
    default:
      // 含 view-diagnostics、acceptance、terminal、manual 及未知 actionId（降级到诊断标签）
      return 'tab'
  }
}

export function actionTargetTab(actionId: string): WorkspaceTabKey | null {
  const id = normalizeActionId(actionId)
  switch (id) {
    case 'view-diagnostics':
      return 'diagnostics'
    case 'open-terminal':
    case 'terminal':
      return 'terminal'
    case 'files':
      return 'files'
    case 'logs':
      return 'logs'
    case 'acceptance':
    case 'sign':
    case 'manual':
    case 'manual-verify':
    case 'convert-recipe':
      return 'acceptance'
    case 'report':
    case 'generate-report':
    case 'download-report':
      return 'evidence'
    case 'open-application':
      return 'access'
    case 'manual-open':
      return 'acceptance'
    default:
      return isKnownAction(id) ? null : 'diagnostics'
  }
}

export interface ActionContext {
  sandboxRunning?: boolean
  manualWaiting?: boolean
  canAccept?: boolean
  isEngineer?: boolean
}

function fallbackPrimary(ws: Record<string, any> | null | undefined, context: ActionContext): ActionDescriptor {
  const attempt = ws?.attempt
  const stages: StageRow[] = ws?.stages || []
  const run = ws?.deployment
  const manual = ws?.manual_session
  const signoff = ws?.signoff
  const make = (id: string, label: string, kind: ActionHandlerKind, tab: WorkspaceTabKey | null): ActionDescriptor => ({
    id, canonicalId: normalizeActionId(id), label, reason: '', kind, tab, known: isKnownAction(id), isFallback: true,
  })
  if (!attempt) return make('preflight', ACTION_LABELS.preflight, 'link', 'overview')
  const problem = stages.find(row => ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(row.state))
  if (problem) {
    if (problem.stage === 'checks') return make('retry-check', ACTION_LABELS['retry-check'], 'api-task-action', null)
    if (problem.stage === 'endpoints' && problem.state !== 'NEEDS_MANUAL_RECOVERY') {
      return make('retry-endpoint', ACTION_LABELS['retry-endpoint'], 'api-task-action', null)
    }
    if (problem.state === 'NEEDS_MANUAL_RECOVERY' || problem.state === 'BLOCKED') {
      return make('view-diagnostics', ACTION_LABELS['view-diagnostics'], 'tab', 'diagnostics')
    }
    return make('resume', ACTION_LABELS.resume, 'api-task-action', null)
  }
  if (context.manualWaiting || manual || stages.some(row => row.stage === 'deploy' && row.state === 'WAITING_MANUAL')) {
    return make('manual', ACTION_LABELS.manual, 'tab', 'acceptance')
  }
  if (run?.state === 'CHECKS_FAILED') return make('retry-check', ACTION_LABELS['retry-check'], 'api-task-action', null)
  if (run?.state === 'SUCCEEDED' && !run.acceptance_signed_at && signoff?.state !== 'SIGNED') {
    return make('acceptance', ACTION_LABELS.acceptance, 'tab', 'acceptance')
  }
  if (run?.acceptance_signed_at || signoff?.state === 'SIGNED') {
    return make('report', ACTION_LABELS.report, 'generate-report', 'evidence')
  }
  return make('view-progress', ACTION_LABELS['view-progress'], 'tab', 'logs')
}

/**
 * 主 CTA 描述：只要后端提供了 state.primary_action，100% 使用服务端 id/label/reason，
 * 绝不用本地拼装覆盖服务端标签。fallback 仅在 state 缺失时启用，避免过渡期白屏。
 */
export function primaryActionDescriptor(
  state: WorkspaceState | null | undefined,
  ws?: Record<string, any> | null,
  context: ActionContext = {},
): ActionDescriptor {
  const pa = state?.primary_action
  if (state && pa && pa.id) {
    const id = String(pa.id)
    const canonicalId = normalizeActionId(id)
    const kind = resolveActionHandlerKind(id)
    const known = isKnownAction(id)
    return {
      id,
      canonicalId,
      label: pa.label || ACTION_LABELS[canonicalId] || id,
      reason: pa.reason || '',
      kind,
      tab: actionTargetTab(id),
      known,
      isFallback: false,
    }
  }
  if (state && Array.isArray(state.allowed_actions) && !pa) {
    // state 存在但明确没有 primary_action：取 allowed_actions 首项或展示诊断，不自行发明业务主状态
    const first = state.allowed_actions[0]
    if (first) {
      const canonicalId = normalizeActionId(first)
      return {
        id: first, canonicalId, label: ACTION_LABELS[canonicalId] || first, reason: '',
        kind: resolveActionHandlerKind(first), tab: actionTargetTab(first),
        known: isKnownAction(first), isFallback: false,
      }
    }
  }
  return fallbackPrimary(ws, context)
}

export function allowedActionIds(
  state: WorkspaceState | null | undefined,
  ws?: Record<string, any> | null,
): string[] {
  if (state && Array.isArray(state.allowed_actions)) return state.allowed_actions
  if (Array.isArray(ws?.available_actions)) return ws.available_actions
  return []
}

export function secondaryActionDescriptors(
  state: WorkspaceState | null | undefined,
  ws?: Record<string, any> | null,
  primary?: ActionDescriptor | null,
): ActionDescriptor[] {
  const exclude = primary ? primary.canonicalId : ''
  const seen = new Set<string>()
  const list: ActionDescriptor[] = []
  for (const raw of allowedActionIds(state, ws)) {
    const canonicalId = normalizeActionId(raw)
    if (!canonicalId || canonicalId === exclude || seen.has(canonicalId)) continue
    seen.add(canonicalId)
    const kind = resolveActionHandlerKind(raw)
    let tab = actionTargetTab(raw)
    if (canonicalId === 'preflight' || canonicalId === 'draft') tab = 'overview'
    list.push({
      id: String(raw),
      canonicalId,
      label: ACTION_LABELS[canonicalId] || String(raw),
      reason: '',
      kind,
      tab,
      known: isKnownAction(raw),
      isFallback: !state,
    })
  }
  return list
}

const LAYER_LABELS: Record<string, string> = {
  sandbox: '验证环境',
  ssh: 'SSH 通道',
  guest_listen: 'Guest 监听',
  guest_http: 'HTTP 响应',
  health: '健康策略',
  relay: '中继',
  gateway: '网关',
  browser: '浏览器',
}

const LAYER_ORDER = ['sandbox', 'guest_listen', 'guest_http', 'health', 'relay', 'gateway', 'browser', 'ssh']

function extractHttpStatus(ep: EndpointRow | null | undefined): number | null {
  const detail = ep?.probe_detail
  const direct = detail?.http_status ?? detail?.health?.http_status
  if (typeof direct === 'number' && Number.isFinite(direct) && direct > 0) return direct
  const layers = Array.isArray(detail?.layers) ? detail.layers : []
  for (const layer of layers) {
    if (layer.layer === 'health' && typeof layer.http_status === 'number') return layer.http_status
  }
  for (const layer of layers) {
    if (typeof layer.http_status === 'number' && layer.http_status > 0) return layer.http_status
    if (layer.layer === 'guest_http' || layer.layer === 'health') {
      const match = String(layer.detail || '').match(/(?:HTTP\s*|返回\s*)(\d{3})/i)
      if (match) return Number(match[1])
    }
  }
  return null
}

function layerText(status: string): string {
  const s = String(status || '').toUpperCase()
  if (['PASS', 'OK', 'SUCCEEDED', 'REACHABLE'].includes(s)) return 'PASS'
  if (['WARN', 'WARNING', 'PENDING'].includes(s)) return s === 'PENDING' ? 'PENDING' : 'WARN'
  if (['SKIP', 'SKIPPED', 'UNVERIFIED'].includes(s)) return s === 'UNVERIFIED' ? 'UNVERIFIED' : 'SKIP'
  if (['FAIL', 'FAILED', 'ERROR', 'UNHEALTHY'].includes(s)) return 'FAIL'
  return s || 'UNKNOWN'
}

function layerTone(status: string): string {
  const text = layerText(status)
  if (text === 'PASS') return 'good'
  if (text === 'FAIL') return 'bad'
  if (text === 'WARN') return 'warn'
  return 'neutral'
}

function isRedirectCode(code: number): boolean {
  return code === 401 || code === 403 || code === 301 || code === 302 || code === 307 || code === 308
}

export function formatEndpointLayerSummary(
  ep: EndpointRow | null | undefined,
  options: { sandboxState?: string; noWeb?: boolean; entryPolicy?: string } = {},
): EndpointLayerSummary {
  const summaryNoWeb = options.noWeb === true || options.entryPolicy === 'none'
  const noWeb = Boolean(summaryNoWeb || ep?.entry_kind === 'non_web' || ep?.non_web === true)
  const sandboxState = options.sandboxState ?? ''
  const sandboxRunning = sandboxState ? sandboxState === 'RUNNING' : true
  const revoked = ep?.access_state === 'revoked' || (ep?.access as Record<string, unknown> | null | undefined)?.state === 'revoked'
  const probeStatus = String(ep?.probe_status || 'UNKNOWN')
  const httpStatus = extractHttpStatus(ep)
  const expect = Array.isArray(ep?.expect_status) ? ep.expect_status.filter(n => typeof n === 'number') : []
  const detail = ep?.probe_detail || {}
  const healthState = String(detail.health_state || detail.health?.state || '').toUpperCase()

  let effectiveProbe = probeStatus
  if (probeStatus === 'REACHABLE' && httpStatus !== null) {
    const policyPass = expect.length ? expect.includes(httpStatus) : (httpStatus >= 200 && httpStatus < 300)
    if (!policyPass) {
      effectiveProbe = isRedirectCode(httpStatus) ? 'AUTH_OR_REDIRECT' : 'HTTP_UNHEALTHY'
    }
  }

  const statusMap: Record<string, { label: string; tone: EndpointLayerSummary['tone']; badge: string }> = {
    REACHABLE: { label: '探测通过', tone: 'good', badge: 'PASS' },
    HTTP_UNHEALTHY: { label: httpStatus ? `HTTP 不健康 (${httpStatus})` : 'HTTP 不健康', tone: 'bad', badge: 'HTTP_UNHEALTHY' },
    AUTH_OR_REDIRECT: { label: httpStatus ? `需认证或跳转 (${httpStatus})` : '需认证或跳转', tone: 'warn', badge: 'AUTH_OR_REDIRECT' },
    LISTEN_LOCAL_ONLY: { label: '仅监听本地', tone: 'warn', badge: 'LISTEN_LOCAL_ONLY' },
    NOT_LISTENING: { label: '端口未监听', tone: 'bad', badge: 'FAIL' },
    UNREACHABLE: { label: 'HTTP 无响应', tone: 'bad', badge: 'FAIL' },
    GATEWAY_ERROR: { label: '网关/中继异常', tone: 'bad', badge: 'GATEWAY_ERROR' },
    SANDBOX_NOT_RUNNING: { label: '环境未运行', tone: 'warn', badge: 'SANDBOX_NOT_RUNNING' },
    UNKNOWN: { label: '未探测', tone: 'neutral', badge: 'UNKNOWN' },
  }
  const meta = statusMap[effectiveProbe] || statusMap.UNKNOWN

  let httpHealthy = effectiveProbe === 'REACHABLE'
  if (healthState && ['FAIL', 'FAILED', 'UNHEALTHY', 'HTTP_UNHEALTHY'].includes(healthState)) httpHealthy = false
  if (httpStatus !== null && (httpStatus >= 500 || httpStatus === 404) && !expect.includes(httpStatus)) httpHealthy = false

  const entryReady = Boolean(
    !noWeb && effectiveProbe === 'REACHABLE' && httpHealthy && ep?.entry_ready !== false && !revoked,
  )
  const canOpen = Boolean(entryReady && sandboxRunning && ep?.can_access !== false)

  const rawLayers = Array.isArray(detail.layers) ? detail.layers : []
  const sortedLayers = rawLayers.slice().sort((a, b) => {
    const ia = LAYER_ORDER.indexOf(a.layer)
    const ib = LAYER_ORDER.indexOf(b.layer)
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib)
  })
  const layers = sortedLayers.map(item => ({
    key: item.layer,
    label: LAYER_LABELS[item.layer] || item.layer,
    status: String(item.status || 'UNKNOWN'),
    text: layerText(item.status),
    detail: String(item.detail || ''),
    tone: layerTone(item.status),
  }))
  const failedLayers = layers.filter(item => item.text === 'FAIL').map(item => item.label)

  let nextStep = String(detail.next_step || '')
  if (!nextStep) {
    if (noWeb) nextStep = '非 Web 类型请以自动检查/命令结果与业务验收为准。'
    else if (effectiveProbe === 'HTTP_UNHEALTHY') nextStep = '应用在 Guest 内返回了非健康 HTTP 状态码，请在「终端」查看应用日志并修复后点击「重新探测」。'
    else if (effectiveProbe === 'AUTH_OR_REDIRECT') nextStep = '服务返回认证或重定向响应，请确认入口协议与路径，或配置期望状态码（expect_status）后复探。'
    else if (revoked) nextStep = '该入口访问已被撤销，重新签发授权后可恢复访问。'
    else if (!sandboxRunning) nextStep = '验证环境未在运行，启动环境后再探测。'
    else if (probeStatus === 'UNKNOWN') nextStep = '尚未完成探测，请点击「重新探测」。'
  }

  let statusLabel = meta.label
  if (noWeb) statusLabel = '非 Web 入口'
  else if (revoked && effectiveProbe !== 'REACHABLE') statusLabel = `${meta.label} · 已撤销`

  return {
    statusLabel,
    probeLabel: meta.label,
    tone: noWeb ? 'neutral' : meta.tone,
    badgeStatus: meta.badge,
    entryReady,
    canOpen,
    httpStatus,
    failedLayers,
    nextStep,
    stableUrl: !noWeb && typeof ep?.access?.url === 'string' ? ep.access.url : '',
    noWeb,
    revoked,
    accessLabel: revoked ? '已撤销' : (ep?.access_state === 'expired' ? '已过期' : (ep?.access?.url ? '已签发' : '未签发')),
    layers,
  }
}

export function canQuickOpenApp(
  state: WorkspaceState | null | undefined,
  endpoints: EndpointRow[] | undefined,
  sandboxState = '',
): boolean {
  const summary = state?.endpoint_summary
  if (summary?.no_web === true) return false
  const list = Array.isArray(endpoints) ? endpoints : []
  if (list.some(ep => ep.entry_kind === 'non_web') && !list.some(ep => ep.entry_kind !== 'non_web')) return false
  if (summary?.can_access === true) return true
  return list.some(ep => {
    const s = formatEndpointLayerSummary(ep, { sandboxState, noWeb: summary?.no_web })
    return s.canOpen && Boolean(s.stableUrl)
  })
}

export function quickOpenTarget(
  state: WorkspaceState | null | undefined,
  endpoints: EndpointRow[] | undefined,
  sandboxState = '',
): EndpointRow | null {
  const list = (Array.isArray(endpoints) ? endpoints : []).filter(ep => ep.entry_kind !== 'non_web')
  if (!list.length) return null
  const openable = list.filter(ep => formatEndpointLayerSummary(ep, { sandboxState }).canOpen)
  if (openable.length) {
    return openable.find(ep => ep.entry_ready === true) || openable.find(ep => Boolean(ep.access?.url)) || openable[0]
  }
  if (state?.endpoint_summary?.can_access) return list.find(ep => ep.required !== false) || list[0]
  return null
}

export function isRetryableNetworkError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return true
  const e = err as { status?: unknown; code?: unknown; name?: unknown; cause?: unknown }
  if (e.name === 'AbortError') return false
  if (typeof e.status === 'number') {
    if (e.status === 0 || e.status === 408 || e.status === 429 || e.status >= 500) return true
    return false
  }
  if (e instanceof TypeError || e.name === 'TimeoutError' || e.name === 'TypeError') return true
  // api.js 对网络断开/超时包装的 ApiError 不带 status，仅带 code 业务错误码时不算网络错误
  if (e.status === undefined || e.status === null) return !e.code
  return true
}

export function defaultActionKey(): string {
  const rand = typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function'
    ? Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, '0')).join('')
    : Math.random().toString(36).slice(2) + Date.now().toString(36)
  return `ws_${rand}`.slice(0, 60)
}

/**
 * 幂等动作执行器（A04/A05/B15）：
 * - 一次逻辑意图首次执行生成 request_key；
 * - 网络/超时/5xx 等结果不确定错误保留同一 request_key，用户重试复用同 key（服务端重复提交返回原 Job）；
 * - 明确成功或业务 4xx/409 拒绝后清除 key，下一次新意图生成全新 key。
 */
export function createIdempotentActionExecutor<TArgs extends unknown[], TResult>(
  invoke: (requestKey: string, ...args: TArgs) => Promise<TResult>,
  options: { keyFactory?: () => string; isRetryable?: (err: unknown) => boolean } = {},
) {
  const keyFactory = options.keyFactory || defaultActionKey
  const retryable = options.isRetryable || isRetryableNetworkError
  let currentKey: string | null = null

  async function run(...args: TArgs): Promise<TResult> {
    if (!currentKey) currentKey = keyFactory()
    try {
      const result = await invoke(currentKey, ...args)
      currentKey = null
      return result
    } catch (err) {
      if (!retryable(err)) currentKey = null
      throw err
    }
  }

  return {
    run,
    reset: () => { currentKey = null },
    currentKey: () => currentKey,
  }
}

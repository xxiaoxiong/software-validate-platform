import type { EventFilters, DiagTab, QuickRange } from './types'

export const STAGE_LABELS: Record<string, string> = {
  precheck: '预检', plan: '计划', sandbox: '环境复现', repro: '门禁比对', deploy: '部署/传输',
  checks: '自动检查', endpoints: '应用入口', acceptance: '业务验收', upload: '上传',
  export: '诊断导出', retention: '日志保留', report: '报告', '': '全部阶段',
}

export const OUTCOME_LABELS: Record<string, string> = {
  STARTED: '执行中', SUCCEEDED: '成功', FAILED: '失败', DENIED: '已拒绝',
  CANCELLED: '已取消', BLOCKED: '已阻断', SKIPPED: '已跳过', UNKNOWN: '未知',
}

export const PRESET_MS: Record<Exclude<QuickRange, 'custom'>, number> = {
  '15m': 15 * 60 * 1000,
  '1h': 60 * 60 * 1000,
  '24h': 24 * 60 * 60 * 1000,
  '7d': 7 * 24 * 60 * 60 * 1000,
  '30d': 30 * 24 * 60 * 60 * 1000,
}

export const DEFAULT_FILTERS: EventFilters = {
  task_id: '', attempt_id: '', job_id: '', stage: '', severity: '', outcome: '',
  actor_id: '', source: '', error_code: '', trace_id: '', request_id: '', operation_id: '',
  q: '', onlyFailures: false,
}

export const MAX_TIME_SPAN_MS = 30 * 24 * 60 * 60 * 1000

export function tabToCategory(tab: DiagTab): string {
  if (tab === 'audit') return 'audit'
  if (tab === 'timeline') return 'timeline'
  if (tab === 'logs') return 'runtime'
  return 'all'
}

export function cloneDefaultFilters(): EventFilters {
  return { ...DEFAULT_FILTERS }
}

function firstQueryString(value: unknown): string {
  if (Array.isArray(value)) return value.length ? String(value[0]) : ''
  return value === undefined || value === null ? '' : String(value)
}

export function filtersFromQuery(query: Record<string, unknown>): {
  filters: EventFilters
  quickRange: QuickRange
  customFrom: string
  customTo: string
  tab: DiagTab
  pageSize: number
  systemScope: boolean
} {
  const filters = cloneDefaultFilters()
  for (const key of Object.keys(filters) as Array<keyof EventFilters>) {
    if (key === 'onlyFailures') continue
    filters[key] = firstQueryString(query[key]).slice(0, 120)
  }
  filters.onlyFailures = firstQueryString(query.only_failures) === '1' || firstQueryString(query.only_failures) === 'true'

  const presetRaw = firstQueryString(query.preset) as QuickRange
  const customFrom = firstQueryString(query.from)
  const customTo = firstQueryString(query.to)
  let quickRange: QuickRange = presetRaw && (presetRaw in PRESET_MS || presetRaw === 'custom') ? presetRaw : '24h'
  if ((customFrom || customTo) && !presetRaw) quickRange = 'custom'

  const tabRaw = firstQueryString(query.tab) as DiagTab
  const validTabs: DiagTab[] = ['audit', 'timeline', 'logs', 'results', 'exports', 'selfcheck']
  const tab = validTabs.includes(tabRaw) ? tabRaw : 'timeline'
  const sizeNum = Number(firstQueryString(query.limit) || 50)
  const pageSize = [20, 50, 100].includes(sizeNum) ? sizeNum : 50
  const systemScope = firstQueryString(query.scope) === 'system'
  return { filters, quickRange, customFrom, customTo, tab, pageSize, systemScope }
}

export function filtersToQuery(input: {
  filters: EventFilters
  quickRange: QuickRange
  customFrom: string
  customTo: string
  tab: DiagTab
  pageSize: number
  systemScope: boolean
}): Record<string, string> {
  const out: Record<string, string> = {}
  const { filters } = input
  for (const [key, value] of Object.entries(filters) as Array<[string, string | boolean]>) {
    if (key === 'onlyFailures') continue
    const text = String(value || '').trim().slice(0, 120)
    if (text) out[key] = text
  }
  if (filters.onlyFailures) out.only_failures = '1'
  if (input.quickRange !== '24h') out.preset = input.quickRange
  if (input.quickRange === 'custom') {
    if (input.customFrom) out.from = input.customFrom
    if (input.customTo) out.to = input.customTo
  }
  if (input.tab !== 'timeline') out.tab = input.tab
  if (input.pageSize !== 50) out.limit = String(input.pageSize)
  if (input.systemScope) out.scope = 'system'
  return out
}

/** 计算当前查询的 UTC [from, to) ISO 字符串；任务上下文未指定时间时不强行截断 24h */
export function resolveTimeWindow(quickRange: QuickRange, customFrom: string, customTo: string, nowMs = Date.now()): {
  from: string | null
  to: string | null
} {
  if (quickRange === 'custom') {
    return {
      from: customFrom ? new Date(customFrom).toISOString() : null,
      to: customTo ? new Date(customTo).toISOString() : null,
    }
  }
  const span = PRESET_MS[quickRange] ?? PRESET_MS['24h']
  return {
    from: new Date(nowMs - span).toISOString(),
    to: new Date(nowMs).toISOString(),
  }
}

export function validateTimeWindow(quickRange: QuickRange, customFrom: string, customTo: string, taskLocked = false): string {
  if (quickRange !== 'custom') return ''
  if (!customFrom || !customTo) return taskLocked ? '' : '自定义时间范围需要填写起止时间。'
  const fromMs = new Date(customFrom).getTime()
  const toMs = new Date(customTo).getTime()
  if (!Number.isFinite(fromMs) || !Number.isFinite(toMs)) return '时间格式无效。'
  if (fromMs >= toMs) return '开始时间必须早于结束时间（查询区间按 [from, to) 左闭右开处理）。'
  if (toMs - fromMs > MAX_TIME_SPAN_MS) return '时间查询跨度最长 30 天，请缩小时间窗口或按任务导出。'
  return ''
}

/** datetime-local 控件值（本地时区）转 UTC ISO */
export function localInputToIso(value: string): string {
  if (!value) return ''
  const d = new Date(value)
  return Number.isFinite(d.getTime()) ? d.toISOString() : ''
}

/** UTC ISO 转 datetime-local 本地控件字符串 YYYY-MM-DDTHH:mm */
export function isoToLocalInput(iso: string): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (!Number.isFinite(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export function formatLocalTime(iso: string | null | undefined, withMs = false): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (!Number.isFinite(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  const base = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  return withMs ? `${base}.${String(d.getMilliseconds()).padStart(3, '0')}` : base
}

export function formatLocalDateTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (!Number.isFinite(d.getTime())) return iso
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${formatLocalTime(iso)}`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '—'
  const units = ['B', 'KiB', 'MiB', 'GiB']
  let size = Math.max(0, bytes)
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  return `${size >= 10 || unit === 0 ? size.toFixed(0) : size.toFixed(1)} ${units[unit]}`
}

export function tabForCategory(cat: string): DiagTab {
  if (cat === 'audit') return 'audit'
  if (cat === 'runtime') return 'logs'
  return 'timeline'
}

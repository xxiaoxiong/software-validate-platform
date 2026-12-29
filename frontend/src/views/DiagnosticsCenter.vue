<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { Download, ExternalLink, Layers, Table2 } from '@lucide/vue'
import { api, streamDiagnostics } from '../api'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import DiagnosticId from '../components/ui/DiagnosticId.vue'
import FilterBar from '../features/diagnostics/FilterBar.vue'
import SummaryCharts from '../features/diagnostics/SummaryCharts.vue'
import EventTable from '../features/diagnostics/EventTable.vue'
import EventDetailDrawer from '../features/diagnostics/EventDetailDrawer.vue'
import ExportPanel from '../features/diagnostics/ExportPanel.vue'
import SelfDiagnosisPanel from '../features/diagnostics/SelfDiagnosisPanel.vue'
import LogViewerDialog from '../features/diagnostics/LogViewerDialog.vue'
import {
  fetchEvents, fetchSummary, fetchTaskDiagnostics,
} from '../features/diagnostics/apiAdapter'
import { createLiveEventBuffer } from '../features/diagnostics/liveBuffer'
import {
  STAGE_LABELS, formatLocalDateTime, filtersFromQuery, filtersToQuery,
  isoToLocalInput, localInputToIso, resolveTimeWindow, tabToCategory, validateTimeWindow,
  cloneDefaultFilters,
} from '../features/diagnostics/filterCodec'
import type {
  DiagnosticEvent, DiagnosticSummary, DiagTab, EventFilters, QuickRange,
} from '../features/diagnostics/types'

const props = defineProps<{
  projectId?: number | null
  user?: { role: string; id?: number }
  projectRole?: string
  embeddedTaskId?: number | null
  embeddedAttemptId?: number | null
}>()

const route = useRoute()
const router = useRouter()

const isEmbedded = computed(() => Boolean(props.embeddedTaskId))
const isPlatformAdmin = computed(() => props.user?.role === 'admin')
const effectiveRole = computed(() => {
  const r = props.projectRole || ''
  if (['viewer', 'delivery', 'engineer', 'admin'].includes(r)) return r
  const ur = props.user?.role || ''
  return ['viewer', 'delivery', 'engineer', 'admin'].includes(ur) ? ur : 'viewer'
})
const canReadFullAudit = computed(() => ['engineer', 'admin'].includes(effectiveRole.value))
const canExport = computed(() => ['delivery', 'engineer', 'admin'].includes(effectiveRole.value))

const systemScope = ref(false)
const allowedTabs = computed<Array<{ id: DiagTab; label: string; hint?: string }>>(() => {
  if (systemScope.value) {
    return [
      { id: 'audit', label: '系统安全审计' },
      { id: 'timeline', label: '系统时间线' },
      { id: 'logs', label: '系统运行日志' },
      { id: 'exports', label: '系统导出历史' },
      { id: 'selfcheck', label: '自诊断与保留' },
    ]
  }
  if (isEmbedded.value) {
    const list: Array<{ id: DiagTab; label: string; hint?: string }> = [
      { id: 'timeline', label: '任务时间线' },
      { id: 'results', label: '结果与证据' },
    ]
    if (effectiveRole.value !== 'viewer') list.splice(1, 0, { id: 'logs', label: '运行日志' })
    return list
  }
  if (effectiveRole.value === 'viewer') {
    return [
      { id: 'timeline', label: '任务时间线' },
      { id: 'results', label: '结果与证据' },
    ]
  }
  return [
    { id: 'audit', label: '操作审计', hint: canReadFullAudit.value ? '' : '仅任务/本人相关摘要' },
    { id: 'timeline', label: '任务时间线' },
    { id: 'logs', label: '运行日志' },
    { id: 'results', label: '结果与证据' },
    { id: 'exports', label: '导出历史' },
  ]
})

function sanitizeTab(tab: DiagTab, sys: boolean): DiagTab {
  const ids = allowedTabsFor(sys).map(t => t.id)
  return ids.includes(tab) ? tab : (ids[0] || 'timeline')
}
function allowedTabsFor(sys: boolean) {
  if (sys && isPlatformAdmin.value) {
    return [
      { id: 'audit' as DiagTab }, { id: 'timeline' as DiagTab }, { id: 'logs' as DiagTab },
      { id: 'exports' as DiagTab }, { id: 'selfcheck' as DiagTab },
    ]
  }
  if (isEmbedded.value) {
    const base: DiagTab[] = ['timeline']
    if (effectiveRole.value !== 'viewer') base.push('logs')
    base.push('results')
    return base.map(id => ({ id }))
  }
  if (effectiveRole.value === 'viewer') return [{ id: 'timeline' as DiagTab }, { id: 'results' as DiagTab }]
  return [
    { id: 'audit' as DiagTab }, { id: 'timeline' as DiagTab }, { id: 'logs' as DiagTab },
    { id: 'results' as DiagTab }, { id: 'exports' as DiagTab },
  ]
}

const initialUrlState = !isEmbedded.value ? filtersFromQuery(route.query as Record<string, unknown>) : null
systemScope.value = Boolean(initialUrlState?.systemScope && isPlatformAdmin.value)

const filters = reactive<EventFilters>(initialUrlState
  ? initialUrlState.filters
  : { ...cloneDefaultFilters(), task_id: props.embeddedTaskId ? String(props.embeddedTaskId) : '', attempt_id: props.embeddedAttemptId ? String(props.embeddedAttemptId) : '' })
const quickRange = ref<QuickRange>(isEmbedded.value ? '24h' : (initialUrlState?.quickRange || '24h'))
const presetExplicit = ref(!isEmbedded.value)
const customFromLocal = ref(isoToLocalInput(initialUrlState?.customFrom || new Date(Date.now() - 24 * 3600 * 1000).toISOString()))
const customToLocal = ref(isoToLocalInput(initialUrlState?.customTo || new Date().toISOString()))
const activeTab = ref<DiagTab>(sanitizeTab(isEmbedded.value ? 'timeline' : (initialUrlState?.tab || (isEmbedded.value ? 'timeline' : 'timeline')), systemScope.value))
const pageSize = ref(initialUrlState?.pageSize || 50)

const events = ref<DiagnosticEvent[]>([])
const nextCursor = ref<string | null>(null)
const cursorStack = ref<Array<string | null>>([null])
const summary = ref<DiagnosticSummary | null>(null)
const loading = ref(false)
const silentLoading = ref(false)
const queryError = ref('')
const queryRequestId = ref('')
const coverage = ref<Record<string, unknown> | null>(null)
const lastUpdatedAt = ref<number | null>(null)
const timelineGrouped = ref(true)
const selectedEventId = ref<string | null>(null)
const selectedFallback = ref<DiagnosticEvent | null>(null)
const activeLogId = ref<number | null>(null)
const eventTitles = ref<Record<string, string>>({})

const attemptsList = ref<Array<{ id: number; revision: number; created_at?: string }>>([])
const selectedAttemptKey = ref<string>(props.embeddedAttemptId ? String(props.embeddedAttemptId) : '')
const taskDiagExtra = ref<Record<string, unknown> | null>(null)
const reportItems = ref<Array<Record<string, unknown>>>([])

const liveState = ref<'off' | 'on' | 'paused'>('off')
const pendingCount = ref(0)
const liveBuffer = createLiveEventBuffer(500)
const liveStatusNote = ref('')

const exportDialog = ref<HTMLDialogElement | null>(null)
const exportDialogMode = ref<'time' | 'task'>('time')
const exportDialogKey = ref(0)
const exportDialogAttemptIds = ref<number[]>([])
const exportDialogFrom = ref<string | null>(null)
const exportDialogTo = ref<string | null>(null)

const timezoneLabel = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

const taskLogRows = computed(() => {
  const logs = taskDiagExtra.value?.logs
  if (!Array.isArray(logs)) return [] as Array<{ id: number; label: string }>
  return logs
    .map(item => item as Record<string, unknown>)
    .filter(item => Number.isInteger(Number(item.id)))
    .map(item => ({ id: Number(item.id), label: String(item.name || ('日志 #' + item.id)) + '（' + String(item.kind || 'log') + '）' }))
})

let querySeq = 0
let queryController: AbortController | null = null
let autoTimer: ReturnType<typeof setInterval> | null = null
let streamController: AbortController | null = null
let lastSyncedQueryText = JSON.stringify(route.query || {})
let syncingUrl = false

const canPrev = computed(() => cursorStack.value.length > 1)
const atFirstPage = computed(() => cursorStack.value.length <= 1)
const effectiveTaskId = computed(() => Number(props.embeddedTaskId || filters.task_id || 0) || null)

function buildParams(cursor: string | null) {
  const params: Record<string, unknown> = {
    category: activeTab.value === 'audit' ? 'audit' : (activeTab.value === 'logs' ? 'runtime' : (activeTab.value === 'timeline' ? 'timeline' : 'all')),
    limit: pageSize.value,
  }
  for (const [k, v] of Object.entries(filters)) {
    if (k === 'onlyFailures' || !String(v || '').trim()) continue
    params[k] = String(v).trim().slice(0, 120)
  }
  if (isEmbedded.value && props.embeddedTaskId) {
    params.task_id = props.embeddedTaskId
    if (filters.attempt_id) params.attempt_id = Number(filters.attempt_id) || filters.attempt_id
  }
  if (filters.onlyFailures) params.only_failures = true
  const includeWindow = !(isEmbedded.value && !presetExplicit.value)
  if (includeWindow) {
    const fromIso = quickRange.value === 'custom' ? localInputToIso(customFromLocal.value) : null
    const toIso = quickRange.value === 'custom' ? localInputToIso(customToLocal.value) : null
    const win = resolveTimeWindow(quickRange.value, fromIso || '', toIso || '')
    if (win.from) params.from = win.from
    if (win.to) params.to = win.to
  }
  if (cursor) params.cursor = cursor
  return params
}

function syncUrl() {
  if (isEmbedded.value) return
  const next = filtersToQuery({
    filters: { ...filters }, quickRange: quickRange.value,
    customFrom: quickRange.value === 'custom' ? localInputToIso(customFromLocal.value) : '',
    customTo: quickRange.value === 'custom' ? localInputToIso(customToLocal.value) : '',
    tab: activeTab.value, pageSize: pageSize.value, systemScope: systemScope.value,
  })
  const nextText = JSON.stringify(next)
  lastSyncedQueryText = JSON.stringify(route.query || {})
  if (JSON.stringify(Object.fromEntries(new URLSearchParams(window.location.search))) !== nextText) {
    syncingUrl = true
    router.replace({ query: next }).finally(() => { syncingUrl = false })
  }
}

async function loadCatalogTitles() {
  if (!props.projectId) return
  try {
    const data = await api.diagnosticEventCatalog(props.projectId)
    const list = Array.isArray(data) ? data : (data?.items || [])
    const map: Record<string, string> = {}
    for (const item of list) {
      if (item?.event_type && item?.title) map[item.event_type] = item.title
    }
    eventTitles.value = map
  } catch {
    eventTitles.value = {}
  }
}

async function loadTaskContextExtras(silent = false) {
  if (!props.projectId) return
  const tid = effectiveTaskId.value
  if (isEmbedded.value && tid) {
    try {
      const ws = await api.taskWorkspace(props.projectId, tid)
      attemptsList.value = Array.isArray(ws?.attempts) ? ws.attempts : []
    } catch { attemptsList.value = [] }
  }
  if (activeTab.value === 'results') {
    try {
      taskDiagExtra.value = tid ? await fetchTaskDiagnostics(props.projectId, tid, filters.attempt_id ? { attempt_id: Number(filters.attempt_id) } : {}) : null
    } catch { taskDiagExtra.value = null }
    if (!systemScope.value) {
      try {
        const rep = await api.reports(props.projectId, 1, { page_size: 10 })
        reportItems.value = Array.isArray(rep?.items) ? rep.items : []
      } catch { reportItems.value = [] }
    }
  } else if (!silent) {
    taskDiagExtra.value = null
  }
}

async function runQuery(options: { replaceUrl?: boolean; silent?: boolean; resetCursor?: boolean; cursorOverride?: string | null } = {}) {
  if (activeTab.value === 'exports' || activeTab.value === 'selfcheck') {
    if (options.replaceUrl !== false) syncUrl()
    return
  }
  const errMsg = validateTimeWindow(quickRange.value, customFromLocal.value, customToLocal.value, isEmbedded.value || Boolean(filters.task_id))
  if (errMsg) {
    queryError.value = errMsg
    return
  }
  if (options.replaceUrl !== false) syncUrl()
  if (options.resetCursor) {
    cursorStack.value = [null]
    nextCursor.value = null
  }
  const cursor = options.cursorOverride !== undefined ? options.cursorOverride : (cursorStack.value[cursorStack.value.length - 1] || null)

  queryController?.abort()
  const controller = new AbortController()
  queryController = controller
  const mySeq = ++querySeq
  const silent = Boolean(options.silent)
  if (silent) silentLoading.value = true
  else loading.value = true
  queryError.value = ''
  queryRequestId.value = ''
  try {
    const params = buildParams(cursor)
    const [page, sum] = await Promise.all([
      fetchEvents(systemScope.value ? null : (props.projectId || null), systemScope.value, params, controller.signal),
      fetchSummary(systemScope.value ? null : (props.projectId || null), systemScope.value, params, controller.signal).catch(() => null),
    ])
    if (mySeq !== querySeq || controller.signal.aborted) return
    events.value = Array.isArray(page.items) ? page.items : []
    nextCursor.value = page.next_cursor || null
    coverage.value = page.coverage || null
    if (sum) summary.value = sum
    lastUpdatedAt.value = Date.now()
    await loadTaskContextExtras(silent)
  } catch (failure: unknown) {
    if (mySeq !== querySeq || controller.signal.aborted) return
    const e = failure as { message?: string; requestId?: string }
    queryError.value = e?.message || '诊断查询失败'
    queryRequestId.value = e?.requestId || ''
  } finally {
    if (mySeq === querySeq) {
      loading.value = false
      silentLoading.value = false
    }
  }
}

function applyFilterChange(payload: { filters: EventFilters; quickRange: QuickRange; customFromLocal: string; customToLocal: string }) {
  Object.assign(filters, payload.filters)
  quickRange.value = payload.quickRange
  presetExplicit.value = true
  customFromLocal.value = payload.customFromLocal
  customToLocal.value = payload.customToLocal
  if (isEmbedded.value) selectedAttemptKey.value = filters.attempt_id || ''
  void runQuery({ resetCursor: true })
}

function resetFilters() {
  Object.assign(filters, cloneDefaultFilters())
  if (isEmbedded.value && props.embeddedTaskId) {
    filters.task_id = String(props.embeddedTaskId)
    filters.attempt_id = ''
  }
  quickRange.value = isEmbedded.value ? '24h' : '24h'
  presetExplicit.value = !isEmbedded.value
  selectedAttemptKey.value = ''
  void runQuery({ resetCursor: true })
}

function switchTab(tab: DiagTab) {
  if (!allowedTabs.value.some(t => t.id === tab)) return
  activeTab.value = tab
  cursorStack.value = [null]
  nextCursor.value = null
  selectedEventId.value = null
  void runQuery({ resetCursor: true })
}

function toggleSystemScope() {
  if (!isPlatformAdmin.value) return
  systemScope.value = !systemScope.value
  activeTab.value = sanitizeTab(systemScope.value ? 'timeline' : 'timeline', systemScope.value)
  cursorStack.value = [null]
  selectedEventId.value = null
  void runQuery({ resetCursor: true })
}

function applyPatch(patch: Partial<EventFilters>) {
  if (!Object.keys(patch).length) {
    resetFilters()
    return
  }
  Object.assign(filters, patch)
  presetExplicit.value = true
  void runQuery({ resetCursor: true })
}

function onTrace(traceId: string) {
  filters.trace_id = traceId
  filters.outcome = ''
  filters.error_code = ''
  filters.onlyFailures = false
  if (['15m', '1h'].includes(quickRange.value)) quickRange.value = '24h'
  presetExplicit.value = true
  if (activeTab.value === 'audit' && !systemScope.value && !canReadFullAudit.value) activeTab.value = 'timeline'
  else if (activeTab.value === 'logs' || activeTab.value === 'results') activeTab.value = 'timeline'
  selectedEventId.value = null
  void runQuery({ resetCursor: true })
}

function onBucketRange(fromIso: string, toIso: string) {
  quickRange.value = 'custom'
  presetExplicit.value = true
  customFromLocal.value = isoToLocalInput(fromIso)
  customToLocal.value = isoToLocalInput(toIso)
  void runQuery({ resetCursor: true })
}

function onPrevPage() {
  if (cursorStack.value.length <= 1) return
  cursorStack.value.pop()
  liveBuffer.setFollowing(atFirstPage.value)
  void runQuery()
}

function onNextPage() {
  if (!nextCursor.value) return
  cursorStack.value.push(nextCursor.value)
  liveBuffer.setFollowing(atFirstPage.value)
  void runQuery()
}

function onDetail(row: DiagnosticEvent) {
  selectedEventId.value = row.event_id
  selectedFallback.value = row
}

function flushLiveIntoList() {
  const buffered = liveBuffer.drain()
  pendingCount.value = 0
  if (!buffered.length || !atFirstPage.value) return
  const existing = new Set(events.value.map(e => e.event_id))
  const merged = [...buffered.filter(e => !existing.has(e.event_id)), ...events.value]
  merged.sort((a, b) => String(b.occurred_at).localeCompare(String(a.occurred_at)) || String(b.event_id).localeCompare(String(a.event_id)))
  events.value = merged.slice(0, Math.max(pageSize.value * 2, 100))
}

function stopStream() {
  streamController?.abort()
  streamController = null
}

async function startStream() {
  stopStream()
  streamController = new AbortController()
  const signal = streamController.signal
  liveStatusNote.value = '实时事件流已连接（仅当前授权范围）'
  try {
    await streamDiagnostics(systemScope.value ? null : (props.projectId || null), { ...buildParams(null), __system: systemScope.value }, {
      signal,
      onEvent: (payload: unknown) => {
        const rec = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : null
        const dataRec = rec && rec.data && typeof rec.data === 'object' ? (rec.data as Record<string, unknown>) : null
        const item = (rec && rec.event_id ? rec : (dataRec && dataRec.event_id ? dataRec : null)) as unknown as DiagnosticEvent | null
        if (!item || !item.event_id) return
        // 仅接纳符合当前基础过滤域的事件（后端已按过滤流式推送，这里做本地域二次核对）
        const expectCat = tabToCategory(activeTab.value)
        if (expectCat !== 'all' && item.category && item.category !== expectCat) return
        if (isEmbedded.value && props.embeddedTaskId && item.task_id && Number(item.task_id) !== Number(props.embeddedTaskId)) return
        liveBuffer.ingest([item])
        if (liveState.value === 'on' && atFirstPage.value) {
          flushLiveIntoList()
        } else {
          pendingCount.value = liveBuffer.pendingCount
        }
      },
    })
    if (!signal.aborted) {
      liveStatusNote.value = '实时流已断开，可使用“开启实时追加”重新连接'
      if (liveState.value === 'on') liveState.value = 'off'
    }
  } catch (failure: unknown) {
    if (signal.aborted) return
    liveStatusNote.value = '实时连接中断：' + ((failure as { message?: string })?.message || '网络异常') + '（当前页面列表仍可通过刷新获取最新状态）'
    liveState.value = 'off'
  }
}

function onToggleLive() {
  if (liveState.value === 'on') {
    stopStream()
    liveState.value = 'paused'
    liveBuffer.setPaused(true)
  } else {
    // 恢复/开启时先拉一次服务端增量确保暂停期间无遗漏，再开启 SSE 流
    liveBuffer.setPaused(false)
    liveBuffer.setFollowing(atFirstPage.value)
    liveState.value = 'on'
    if (atFirstPage.value) flushLiveIntoList()
    void runQuery({ replaceUrl: false, silent: true }).then(() => {
      if (liveState.value === 'on') void startStream()
    })
  }
}

function onFlushPending() {
  if (atFirstPage.value) flushLiveIntoList()
  else {
    pendingCount.value = 0
    liveBuffer.drain()
  }
}

function openExportDialog(mode: 'time' | 'task', onlyCurrentAttempt = false) {
  exportDialogMode.value = mode
  exportDialogAttemptIds.value = []
  if (mode === 'task' && onlyCurrentAttempt && filters.attempt_id) {
    exportDialogAttemptIds.value = [Number(filters.attempt_id)]
  }
  if (mode === 'time') {
    const fromIso = quickRange.value === 'custom' ? localInputToIso(customFromLocal.value) : resolveTimeWindow(quickRange.value, '', '').from
    const toIso = quickRange.value === 'custom' ? localInputToIso(customToLocal.value) : resolveTimeWindow(quickRange.value, '', '').to
    exportDialogFrom.value = fromIso
    exportDialogTo.value = toIso
  } else {
    exportDialogFrom.value = null
    exportDialogTo.value = null
  }
  exportDialogKey.value += 1
  exportDialog.value?.showModal()
}

function onAttemptSelectChange(value: string) {
  selectedAttemptKey.value = value
  filters.attempt_id = value === 'all' ? '' : value
  void runQuery({ resetCursor: true })
}

watch(() => route.query, (q) => {
  if (isEmbedded.value || syncingUrl) return
  const text = JSON.stringify(q || {})
  if (text === lastSyncedQueryText) return
  lastSyncedQueryText = text
  const parsed = filtersFromQuery(q as Record<string, unknown>)
  systemScope.value = Boolean(parsed.systemScope && isPlatformAdmin.value)
  Object.assign(filters, parsed.filters)
  quickRange.value = parsed.quickRange
  customFromLocal.value = isoToLocalInput(parsed.customFrom || new Date(Date.now() - 24 * 3600 * 1000).toISOString())
  customToLocal.value = isoToLocalInput(parsed.customTo || new Date().toISOString())
  pageSize.value = parsed.pageSize
  activeTab.value = sanitizeTab(parsed.tab, systemScope.value)
  void runQuery({ replaceUrl: false, resetCursor: true })
})

watch(() => [props.embeddedTaskId, props.embeddedAttemptId], ([taskId, attemptId]) => {
  if (!taskId) return
  filters.task_id = String(taskId)
  filters.attempt_id = attemptId ? String(attemptId) : ''
  selectedAttemptKey.value = attemptId ? String(attemptId) : ''
  cursorStack.value = [null]
  selectedEventId.value = null
  void runQuery({ replaceUrl: false, resetCursor: true })
})

watch(activeTab, (tab, oldTab) => {
  if (tab !== oldTab) liveBuffer.setFollowing(atFirstPage.value)
})

onMounted(() => {
  void loadCatalogTitles()
  void runQuery({ replaceUrl: false })
  autoTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return
    if (liveState.value === 'on') return
    if (!atFirstPage.value || selectedEventId.value) return
    if (!['exports', 'selfcheck'].includes(activeTab.value)) void runQuery({ replaceUrl: false, silent: true })
  }, 15000)
})

onBeforeUnmount(() => {
  querySeq += 1
  queryController?.abort()
  stopStream()
  if (autoTimer !== null) clearInterval(autoTimer)
  autoTimer = null
})
</script>

<template>
  <div class="diagnostics-center v4-page-stack" :class="{ embedded: isEmbedded }" data-testid="diagnostics-center">
    <template v-if="!isEmbedded">
      <PageHeader title="日志与诊断" description="统一查询操作审计、任务时间线与运行日志；导出按权限隔离并默认脱敏，支持离线 SHA-256 验证。">
        <template #actions>
        <div class="head-actions">
          <button v-if="isPlatformAdmin" type="button" :class="{ primary: systemScope }" :aria-pressed="systemScope" data-testid="diag-system-toggle" @click="toggleSystemScope">
            <Layers :size="14" aria-hidden="true" />{{ systemScope ? '返回项目范围' : '切换系统全局范围' }}
          </button>
          <template v-if="canExport && !systemScope">
            <button type="button" @click="openExportDialog('time')"><Download :size="14" aria-hidden="true" />按时间段导出</button>
            <button v-if="effectiveTaskId" type="button" class="primary" data-testid="export-current-task-top" @click="openExportDialog('task')">
              <Download :size="14" aria-hidden="true" />导出当前任务诊断包
            </button>
          </template>
        </div>
        </template>
      </PageHeader>
    </template>

    <div v-else class="embedded-head v4-card" data-testid="task-diag-header">
      <div class="embedded-title-row">
        <div>
          <strong>任务诊断时间线</strong>
          <span class="v4-inline-meta">任务 #{{ embeddedTaskId }} · 默认锁定当前任务，不混入无关项目日志</span>
        </div>
        <div class="embedded-actions">
          <label v-if="attemptsList.length" class="attempt-select-label">尝试范围
            <select :value="selectedAttemptKey" data-testid="diag-attempt-switch" @change="onAttemptSelectChange(($event.target as HTMLSelectElement).value)">
              <option value="">全部尝试（对比重试前后）</option>
              <option v-for="a in attemptsList" :key="a.id" :value="String(a.id)">第 {{ a.revision }} 次（attempt #{{ a.id }}）</option>
            </select>
          </label>
          <button type="button" class="small-btn" @click="onAttemptSelectChange('')">重试前后对比</button>
          <button v-if="canExport" type="button" class="primary small-btn" data-testid="diag-export-task" @click="openExportDialog('task', true)">
            <Download :size="13" aria-hidden="true" />导出诊断包
          </button>
          <RouterLink v-if="projectId" class="button small-btn" :to="{ name: 'diagnostics', params: { projectId }, query: { task_id: embeddedTaskId, attempt_id: filters.attempt_id || undefined, tab: 'timeline' } }">
            <ExternalLink :size="13" aria-hidden="true" />完整诊断中心
          </RouterLink>
        </div>
      </div>
    </div>

    <StatePanel v-if="systemScope" kind="permission" title="当前正在查看系统全局范围"
      detail="这里只查询 scope='system' 的平台基础设施/安全事件，不混入普通项目业务事件；项目事件请返回项目范围查看。" />

    <p v-if="effectiveRole === 'viewer' && !systemScope && !isEmbedded" class="viewer-scope-note" role="note">
      只读成员视图：仅展示项目任务业务时间线与结果摘要；操作安全审计、运行原始日志与日志导出按权限对只读角色关闭。
    </p>

    <nav class="diag-tabs" role="tablist" aria-label="诊断视图标签">
      <button
        v-for="tab in allowedTabs" :key="tab.id" type="button" role="tab"
        :aria-selected="activeTab === tab.id" :class="{ active: activeTab === tab.id }"
        :data-testid="'diag-tab-' + tab.id" @click="switchTab(tab.id)"
      >{{ tab.label }}<small v-if="tab.hint">（{{ tab.hint }}）</small></button>
      <span class="tabs-spacer" />
      <span v-if="silentLoading" class="muted auto-refresh-note" role="status">后台更新中…</span>
      <small v-if="lastUpdatedAt" class="muted auto-refresh-note">更新于 {{ new Date(lastUpdatedAt).toLocaleTimeString('zh-CN', { hour12: false }) }}</small>
    </nav>

    <template v-if="activeTab === 'exports'">
      <ExportPanel :project-id="projectId || 0" :system-scope="systemScope" :can-export="canExport" :initial-task-id="effectiveTaskId" />
    </template>
    <SelfDiagnosisPanel v-else-if="activeTab === 'selfcheck'" />

    <template v-else>
      <FilterBar
        :filters="filters" :quick-range="quickRange" :custom-from-local="customFromLocal" :custom-to-local="customToLocal"
        :timezone-label="timezoneLabel" :lock-task="isEmbedded" :lock-attempt="false" :system-scope="systemScope" :loading="loading"
        @apply="applyFilterChange" @reset="resetFilters"
      />

      <p v-if="queryError" class="query-error v4-card" role="alert" data-testid="diag-query-error">
        {{ queryError }}<DiagnosticId v-if="queryRequestId" :request-id="queryRequestId" />
        <button type="button" @click="runQuery({ replaceUrl: false })">重试查询</button>
      </p>

      <SummaryCharts :summary="summary" :loading="loading" @filter="applyPatch" @range="onBucketRange" />

      <div v-if="activeTab !== 'results'" class="v4-card list-card">
        <div class="list-toolbar">
          <div class="view-switch" role="group" aria-label="时间线显示方式">
            <button v-if="activeTab === 'timeline'" type="button" class="text-button" @click="timelineGrouped = !timelineGrouped">
              <Layers v-if="!timelineGrouped" :size="14" aria-hidden="true" /><Table2 v-else :size="14" aria-hidden="true" />
              {{ timelineGrouped ? '切换表格视图' : '切换阶段分组时间线' }}
            </button>
            <span class="muted">共显示 {{ events.length }} 条本页事件<template v-if="coverage?.from"> · 窗口 {{ formatLocalDateTime(String(coverage.from)) }} 起</template></span>
          </div>
          <button v-if="canExport" type="button" class="text-button" :data-testid="'export-current-scope'" @click="openExportDialog(effectiveTaskId ? 'task' : 'time')">
            <Download :size="14" aria-hidden="true" />导出当前范围
          </button>
        </div>

        <EventTable
          :events="events" :loading="loading" :next-cursor="nextCursor" :can-prev="canPrev" :page-size="pageSize"
          :group-by-stage="activeTab === 'timeline' && timelineGrouped" :event-titles="eventTitles"
          :live-enabled="liveState === 'on'" :live-paused="liveState !== 'on'" :pending-count="pendingCount"
          @detail="onDetail" @trace="onTrace" @filter="applyPatch" @prev="onPrevPage" @next="onNextPage"
          @page-size="size => { pageSize = size; runQuery({ resetCursor: true }) }"
          @toggle-live="onToggleLive" @flush-pending="onFlushPending"
        />
        <p v-if="liveStatusNote" class="muted live-note" role="status">{{ liveStatusNote }}</p>
      </div>

      <!-- 结果与证据标签 -->
      <div v-else class="results-tab v4-page-stack" data-testid="results-evidence-tab">
        <section class="v4-card">
          <h3>步骤日志与证据索引 <small class="muted">（从任务诊断接口与步骤日志关联索引读取）</small></h3>
          <div v-if="taskDiagExtra" class="task-diag-summary v4-mono">
            <pre>{{ JSON.stringify({ stages: taskDiagExtra.stages || null, coverage: taskDiagExtra.coverage || taskDiagExtra.source_coverage || null }, null, 2) }}</pre>
            <div v-if="taskLogRows.length" class="log-chip-list">
              <button
                v-for="lg in taskLogRows"
                :key="lg.id" type="button" class="log-chip"
                @click="activeLogId = lg.id"
              >{{ lg.label }}</button>
            </div>
          </div>
          <p v-else class="muted">输入任务 ID 查看该任务的阶段状态与步骤日志引用；下方列出当前窗口事件关联的证据引用。</p>
          <h4>当前结果内引用的证据</h4>
          <div class="evidence-refs-wrap">
            <template v-for="row in events.filter(e => (e.evidence_refs || []).length).slice(0, 30)" :key="row.event_id">
              <div class="ref-line">
                <code>{{ row.event_type }}</code>
                <span class="evidence-pill" v-for="ref in row.evidence_refs" :key="ref">{{ ref }}</span>
                <button type="button" class="link-button" @click="onDetail(row)">上下文</button>
              </div>
            </template>
            <p v-if="!events.some(e => (e.evidence_refs || []).length)" class="muted">当前事件结果中暂无附加证据引用。</p>
          </div>
        </section>

        <section v-if="!systemScope" class="v4-card">
          <h3>最近报告（结论与不可变版本）</h3>
          <div v-if="reportItems.length" class="data-table v4-local-scroll">
            <table>
              <thead><tr><th>报告</th><th>版本</th><th>结论</th><th>生成时间</th></tr></thead>
              <tbody>
                <tr v-for="r in reportItems" :key="Number(r.id)">
                  <td>{{ r.title || ('报告 #' + r.id) }}</td>
                  <td>v{{ r.version }}</td>
                  <td><StatusBadge :status="String(r.verdict || '')" /></td>
                  <td>{{ formatLocalDateTime(String(r.created_at || '')) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="muted">当前项目暂无可列出的报告或当前角色无报告查看权限。</p>
        </section>
      </div>
    </template>

    <EventDetailDrawer
      :event-id="selectedEventId" :fallback-event="selectedFallback" :project-id="systemScope ? null : (projectId || null)" :system="systemScope"
      @close="selectedEventId = null" @trace="onTrace" @filter="applyPatch" @open-log="id => activeLogId = id"
    />
    <LogViewerDialog :log-id="activeLogId" :project-id="systemScope ? null : (projectId || null)" :system="systemScope" @close="activeLogId = null" />

    <dialog ref="exportDialog" class="export-dialog" aria-labelledby="export-dialog-title">
      <div class="export-dialog-head">
        <h2 id="export-dialog-title">导出脱敏诊断包</h2>
        <form method="dialog"><button type="submit" class="icon-button" aria-label="关闭导出窗口">✕</button></form>
      </div>
      <div class="export-dialog-body v4-local-scroll">
        <ExportPanel
          v-if="projectId" :key="exportDialogKey" :project-id="projectId" :system-scope="systemScope" :can-export="canExport"
          :initial-mode="exportDialogMode" :initial-task-id="exportDialogMode === 'task' ? effectiveTaskId : null"
          :initial-attempt-ids="exportDialogAttemptIds" :initial-from="exportDialogFrom" :initial-to="exportDialogTo" :compact="true"

        />
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.diagnostics-center { max-width: 100%; min-width: 0; }
.diagnostics-center.embedded { padding: 0; }
.head-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.viewer-scope-note { margin: 0; font-size: 12.5px; color: var(--muted); background: var(--panel-muted); padding: 7px 11px; border-radius: 5px; border: 1px solid var(--line); }
.diag-tabs { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; border-bottom: 1px solid var(--line); padding-bottom: 0; }
.diag-tabs button { border-radius: 5px 5px 0 0; border-bottom: 2px solid transparent; background: transparent; min-height: 36px; padding: 5px 12px; font-size: 13px; font-weight: 600; transition: color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1), background-color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1), border-color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1); }
.diag-tabs button.active { color: var(--brand-text); border-bottom-color: var(--brand); background: var(--brand-soft); font-weight: 600; }
.diag-tabs button small { font-size: 11px; font-weight: 400; margin-left: 3px; color: var(--muted); }
.tabs-spacer { flex: 1; }
.auto-refresh-note { font-size: 12px; padding-right: 4px; }
.query-error { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; color: var(--fail); font-size: 13px; border-color: var(--fail-line); background: var(--fail-soft); }
.query-error button { margin-left: auto; min-height: 28px; font-size: 12px; }
.list-card { display: grid; gap: 10px; }
.list-toolbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.view-switch { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; font-size: 12.5px; }
.live-note { font-size: 12px; }
.results-tab h3 { font-size: 14px; margin-bottom: 8px; }
.results-tab h4 { font-size: 13px; margin: 12px 0 6px; }
.task-diag-summary pre { background: var(--panel-muted); border: 1px solid var(--line); border-radius: 5px; padding: 8px; max-height: 200px; overflow: auto; white-space: pre-wrap; font-size: 11.5px; }
.log-chip-list { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0; }
.log-chip { min-height: 28px; font-size: 12px; padding: 2px 8px; }
.ref-line { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; font-size: 12px; padding: 3px 0; border-bottom: 1px dashed var(--line); }
.evidence-pill { background: var(--panel-muted); border: 1px solid var(--line); border-radius: 4px; padding: 1px 5px; font-size: 11px; font-family: var(--font-code); }
.embedded-head { padding: 10px 12px; }
.embedded-title-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; }
.embedded-title-row strong { font-size: 14px; margin-right: 8px; }
.embedded-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.attempt-select-label { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 500; color: var(--muted); }
.attempt-select-label select { min-height: 30px; height: 30px; font-size: 12px; padding: 2px 6px; }
.small-btn { min-height: 30px; font-size: 12px; padding: 3px 9px; }
.export-dialog { width: min(980px, calc(100vw - 32px)); max-width: calc(100vw - 32px); max-height: calc(100vh - 48px); max-height: calc(100dvh - 48px); border: 1px solid var(--line); background: var(--panel); color: var(--text); border-radius: var(--r); padding: 0; box-shadow: var(--shadow-popover); overflow: hidden; }
.export-dialog-head { display: flex; align-items: center; justify-content: space-between; padding: 11px 16px; border-bottom: 1px solid var(--line); }
.export-dialog-head h2 { font-size: 16px; }
.export-dialog-body { padding: 12px 16px; max-height: calc(90vh - 56px); overflow: auto; }
</style>

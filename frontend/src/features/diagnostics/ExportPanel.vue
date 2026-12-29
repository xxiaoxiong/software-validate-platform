<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Download, Plus, RotateCw, XCircle } from '@lucide/vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import MotionProgress from '../../components/ui/MotionProgress.vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import ModalDialog from '../../components/ui/ModalDialog.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import {
  cancelExport, createExport, downloadExport, fetchExportDetail, fetchExports, previewExport,
} from './apiAdapter'
import {
  formatBytes, formatLocalDateTime, isoToLocalInput, localInputToIso,
} from './filterCodec'
import type { ExportItem } from './types'

const props = withDefaults(defineProps<{
  projectId: number
  systemScope?: boolean
  canExport?: boolean
  initialMode?: 'time' | 'task'
  initialTaskId?: number | null
  initialAttemptIds?: number[]
  initialFrom?: string | null
  initialTo?: string | null
  compact?: boolean
}>(), {
  systemScope: false, canExport: true, initialMode: 'time',
  initialTaskId: null, initialAttemptIds: () => [], initialFrom: null, initialTo: null, compact: false,
})

const emit = defineEmits<{ created: [exportId: string] }>()

const mode = ref<'time' | 'task'>(props.initialMode)
const taskIdInput = ref(props.initialTaskId ? String(props.initialTaskId) : '')
const attemptIdsInput = ref(props.initialAttemptIds?.length ? props.initialAttemptIds.join(',') : '')
const fromLocal = ref(isoToLocalInput(props.initialFrom || new Date(Date.now() - 24 * 3600 * 1000).toISOString()))
const toLocal = ref(isoToLocalInput(props.initialTo || new Date().toISOString()))
const categories = ref<string[]>(['audit', 'timeline', 'runtime_log', 'evidence'])
const detail = ref<'compact' | 'standard' | 'detailed'>('standard')
const errorCodeFilter = ref('')
const severityFilter = ref('')
const shareAcknowledged = ref(false)
const timezoneLabel = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'

const preview = ref<Record<string, unknown> | null>(null)
const formError = ref('')
const requestId = ref('')
const creating = ref(false)
const lastCreatedId = ref('')
const lastElapsedMs = ref<number | null>(null)

const items = ref<ExportItem[]>([])
const historyLoading = ref(false)
const historyError = ref('')
const downloadingId = ref('')
const downloadNotice = ref('')
const coverageRow = ref<ExportItem | null>(null)
const coverageLoading = ref(false)
let coverageSeq = 0
const detailCache = ref<Record<string, ExportItem>>({})

let pollTimer: ReturnType<typeof setInterval> | null = null
let mounted = true

watch(() => props.systemScope, () => {
  if (!props.systemScope && mode.value !== 'task') mode.value = 'time'
  void loadHistory()
})

watch(() => props.initialTaskId, v => {
  if (v) { mode.value = 'task'; taskIdInput.value = String(v) }
})
watch(() => props.initialAttemptIds, v => {
  if (v && v.length) attemptIdsInput.value = v.join(',')
})

function buildPayload() {
  const base: Record<string, unknown> = {
    detail: detail.value,
    formats: ['zip'],
    categories: categories.value.length ? [...categories.value] : ['timeline'],
    timezone: timezoneLabel,
  }
  if (mode.value === 'task') {
    const tid = Number(taskIdInput.value.trim())
    if (!Number.isInteger(tid) || tid <= 0) throw new Error('按任务导出需要有效的任务 ID。')
    base.mode = 'task'
    base.task_id = tid
    const aids = attemptIdsInput.value.split(',').map(s => Number(s.trim())).filter(n => Number.isInteger(n) && n > 0)
    if (aids.length) base.attempt_ids = [...new Set(aids)]
  } else {
    const fromIso = localInputToIso(fromLocal.value)
    const toIso = localInputToIso(toLocal.value)
    if (!fromIso || !toIso || new Date(fromIso).getTime() >= new Date(toIso).getTime()) {
      throw new Error('请选择有效的起止时间（开始时间须早于结束时间）。')
    }
    if (new Date(toIso).getTime() - new Date(fromIso).getTime() > 30 * 24 * 3600 * 1000) {
      throw new Error('按时间段导出单次最长 30 天，请切分窗口或按任务导出。')
    }
    base.mode = 'time'
    base.from = fromIso
    base.to = toIso
  }
  if (errorCodeFilter.value.trim()) base.error_code = errorCodeFilter.value.trim()
  if (severityFilter.value) base.severity = severityFilter.value
  return base
}

async function onPreview() {
  formError.value = ''
  preview.value = null
  if (props.systemScope || mode.value === 'task') {
    preview.value = { note: '任务范围或系统范围导出将在后台按权限与限额生成，提交后立即返回 202；可在下方查看实时进度与限额拒绝原因。', estimate: false }
    return
  }
  try {
    const payload = buildPayload()
    preview.value = await previewExport(props.projectId, payload)
  } catch (failure: unknown) {
    const e = failure as { message?: string }
    formError.value = e?.message || '预览失败'
  }
}

async function onCreate(reusePayload?: Record<string, unknown>) {
  formError.value = ''
  requestId.value = ''
  downloadNotice.value = ''
  if (!props.canExport) {
    formError.value = '当前角色没有导出诊断包权限（需要 delivery / engineer 或平台系统导出权限）。'
    return
  }
  if (!shareAcknowledged.value && !reusePayload) {
    formError.value = '请先阅读并勾选分享范围确认后再创建导出。'
    return
  }
  let payload: Record<string, unknown>
  try {
    payload = reusePayload || buildPayload()
  } catch (e: unknown) {
    formError.value = (e as { message?: string })?.message || '参数无效'
    return
  }
  creating.value = true
  const started = performance.now()
  try {
    const res = await createExport(props.systemScope ? null : props.projectId, props.systemScope, payload)
    const elapsed = Math.round(performance.now() - started)
    const id = String(res.export_id || res.id || '')
    lastCreatedId.value = id
    lastElapsedMs.value = elapsed
    downloadNotice.value = `已提交导出请求（受理耗时 ${elapsed} ms，后台异步生成，不会阻塞页面）`
    await loadHistory()
    ensurePolling()
    if (id) emit('created', id)
  } catch (failure: unknown) {
    const e = failure as { message?: string; requestId?: string; code?: string }
    formError.value = `${e?.code ? '[' + e.code + '] ' : ''}${e?.message || '创建导出失败'}`
    requestId.value = e?.requestId || ''
  } finally {
    creating.value = false
  }
}

async function loadHistory(silent = false) {
  if (!mounted) return
  if (!silent) historyLoading.value = true
  historyError.value = ''
  try {
    const data = await fetchExports(props.systemScope ? null : props.projectId, props.systemScope, { page: 1, page_size: 20 })
    items.value = Array.isArray(data?.items) ? data.items : []
    return items.value
  } catch (failure: unknown) {
    const e = failure as { message?: string; status?: number }
    historyError.value = e?.message || '导出历史加载失败'
    items.value = []
    return []
  } finally {
    if (!silent) historyLoading.value = false
    ensurePolling()
  }
}

function hasActiveExports() {
  return items.value.some(row => ['QUEUED', 'RUNNING'].includes(row.state))
}

/** 仅在存在排队/生成中的导出任务时保持定时轮询，全部终态或卸载后停止定时器（C08/V22）。 */
function ensurePolling() {
  if (!mounted) return
  if (!hasActiveExports()) {
    if (pollTimer !== null) {
      clearInterval(pollTimer)
      pollTimer = null
    }
    return
  }
  if (pollTimer !== null) return
  pollTimer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return
    void loadHistory(true)
  }, 4000)
}

async function onCancel(row: ExportItem) {
  try {
    await cancelExport(props.systemScope ? null : props.projectId, row.id, props.systemScope)
    await loadHistory(true)
  } catch (failure: unknown) {
    formError.value = (failure as { message?: string })?.message || '取消失败'
  }
}

async function onRetry(row: ExportItem) {
  const payload: Record<string, unknown> = {
    mode: row.mode, detail: row.detail || 'standard', formats: ['zip'],
    categories: row.categories?.length ? row.categories : ['audit', 'timeline', 'runtime_log', 'evidence'],
    filters: undefined,
  }
  if (row.task_id) { payload.task_id = row.task_id; payload.attempt_ids = row.attempt_ids || [] }
  else { payload.from = row.from_at; payload.to = row.to_at; payload.timezone = row.timezone || timezoneLabel }
  await onCreate(payload)
}

async function onDownload(row: ExportItem) {
  downloadingId.value = row.id
  downloadNotice.value = ''
  formError.value = ''
  try {
    const res = await downloadExport(props.systemScope ? null : props.projectId, row.id, props.systemScope)
    downloadNotice.value = res.verified === true
      ? `已下载 ${res.name}，浏览器 SHA-256 与服务端校验一致。`
      : `已下载 ${res.name}（文件较大未在浏览器内存重算哈希，服务端下载前已完成 SHA 一致性检查）。`
  } catch (failure: unknown) {
    const e = failure as { message?: string; requestId?: string }
    formError.value = e?.message || '下载失败'
    requestId.value = e?.requestId || ''
  } finally {
    downloadingId.value = ''
  }
}

async function openCoverage(row: ExportItem) {
  const seq = ++coverageSeq
  coverageRow.value = row
  coverageLoading.value = true
  try {
    detailCache.value[row.id] = await fetchExportDetail(props.systemScope ? null : props.projectId, row.id, props.systemScope)
  } catch {
    // 详情加载失败时仍展示列表内已有字段
  } finally {
    if (seq === coverageSeq) coverageLoading.value = false
  }
}

function closeCoverage() {
  coverageSeq += 1
  coverageRow.value = null
  coverageLoading.value = false
}

function stateLabel(state: string) {
  const map: Record<string, string> = { QUEUED: '排队中', RUNNING: '生成中', SUCCEEDED: '已完成', FAILED: '失败', CANCELLED: '已取消', EXPIRED: '已过期' }
  return map[state] || state
}

function isExpired(row: ExportItem) {
  return row.expires_at && new Date(row.expires_at).getTime() <= Date.now()
}

function coverageSummary(row: ExportItem) {
  const cached = detailCache.value[row.id] || row
  const manifest = (cached.manifest || {}) as Record<string, unknown>
  const cov = (cached.coverage || {}) as Record<string, unknown>
  return {
    per_source_coverage: manifest.per_source_coverage || cov.per_source_coverage || null,
    missing_ranges: manifest.missing_ranges || cov.missing_ranges || [],
    truncated: cached.truncated ?? manifest.truncated ?? false,
    high_watermark: manifest.high_watermark || null,
  }
}

onMounted(async () => {
  await loadHistory()
  ensurePolling()
})
onBeforeUnmount(() => {
  mounted = false
  if (pollTimer !== null) clearInterval(pollTimer)
  pollTimer = null
})
</script>

<template>
  <div class="export-panel" :class="{ compact }" data-testid="export-panel">
    <section v-if="canExport" class="v4-card export-form-card" aria-label="创建诊断包导出">
      <h3>导出诊断包（默认脱敏 ZIP，可离线校验 manifest）</h3>
      <div class="mode-line" role="radiogroup" aria-label="导出范围方式">
        <label><input v-model="mode" type="radio" value="time" />按时间段</label>
        <label><input v-model="mode" type="radio" value="task" :disabled="systemScope" />按验证任务</label>
        <span v-if="systemScope" class="v4-tag" data-tone="warn">系统范围导出（只含平台系统事件）</span>
      </div>

      <div v-if="mode === 'task' && !systemScope" class="form-grid">
        <label>任务 ID <input v-model="taskIdInput" inputmode="numeric" placeholder="如 501" data-testid="export-task-id" /></label>
        <label>指定尝试 ID（可选，逗号分隔） <input v-model="attemptIdsInput" placeholder="留空导出全部尝试" data-testid="export-attempt-ids" /></label>
      </div>
      <div v-else class="form-grid">
        <label>开始时间（本地 {{ timezoneLabel }}） <input v-model="fromLocal" type="datetime-local" data-testid="export-from" /></label>
        <label>结束时间（本地 {{ timezoneLabel }}） <input v-model="toLocal" type="datetime-local" data-testid="export-to" /></label>
      </div>
      <p class="muted small-note">UTC [from, to) 半开区间，最长 30 天；按任务导出不按窗口误截断，只包含该任务可信关联的尝试/Job/步骤日志，绝不混入无关项目。</p>

      <fieldset class="cat-fieldset">
        <legend>包含类别</legend>
        <label><input v-model="categories" type="checkbox" value="audit" />操作审计</label>
        <label><input v-model="categories" type="checkbox" value="timeline" />任务时间线</label>
        <label><input v-model="categories" type="checkbox" value="runtime_log" />运行日志</label>
        <label><input v-model="categories" type="checkbox" value="evidence" />结果与证据/步骤日志</label>
      </fieldset>

      <div class="form-grid">
        <label>明细级别
          <select v-model="detail" data-testid="export-detail">
            <option value="compact">精简版（关键错误 + 前后上下文，不删关键错误）</option>
            <option value="standard">标准版（推荐，完整索引事件与受控日志）</option>
            <option value="detailed">详细版（更大日志预算，仍受安全限额约束）</option>
          </select>
        </label>
        <label>级别过滤（可选）
          <select v-model="severityFilter">
            <option value="">全部</option><option value="WARNING">WARNING 及以上</option><option value="ERROR">仅 ERROR</option>
          </select>
        </label>
      </div>

      <label class="ack-label">
        <input v-model="shareAcknowledged" type="checkbox" data-testid="export-share-ack" />
        <span>我已确认分享范围：导出包默认脱敏且不含令牌，但包含内网环境/错误摘要，仅提供给获准技术人员或获准 AI；平台不会自动外发。</span>
      </label>

      <div class="form-actions">
        <button v-if="!systemScope" type="button" :disabled="creating" data-testid="export-preview-btn" @click="onPreview">预览估计范围</button>
        <button type="button" class="primary" :disabled="creating" data-testid="export-create-btn" @click="onCreate()">
          <Plus :size="14" aria-hidden="true" />{{ creating ? '正在提交…' : '创建导出任务' }}
        </button>
        <span v-if="lastElapsedMs !== null" class="muted small-note" aria-live="polite">本次提交耗时 {{ lastElapsedMs }} ms（{{ lastCreatedId ? '编号 ' + lastCreatedId.slice(0, 8) + '…' : '已受理' }}）</span>
      </div>
      <p v-if="preview" class="preview-box" data-testid="export-preview-box">
        <template v-if="preview.estimate !== false">
          预计记录 {{ preview.estimated_records ?? '—' }} 条，原始约 {{ formatBytes(Number(preview.estimated_bytes || 0)) }}，压缩后估计约 {{ formatBytes(Number(preview.estimated_compressed_bytes || 0)) }}（估算值）。
        </template>
        <template v-else>{{ preview.note }}</template>
      </p>
      <p v-if="formError" class="inline-error" role="alert">{{ formError }}<DiagnosticId v-if="requestId" :request-id="requestId" /></p>
    </section>

    <p v-if="downloadNotice" class="export-notice" role="status" data-testid="export-notice">{{ downloadNotice }}</p>

    <section class="v4-card export-history" aria-label="导出历史">
      <h3>导出历史 <small>（本范围权限内记录，服务端实时校验到期与角色）</small></h3>
      <StatePanel v-if="historyError" kind="permission" title="无法读取导出历史" :detail="historyError" />
      <p v-else-if="historyLoading && !items.length" class="muted">正在加载导出历史…</p>
      <p v-else-if="!items.length" class="muted">尚无导出记录。</p>
      <div v-else class="data-table v4-local-scroll">
        <table>
          <thead>
            <tr><th scope="col">创建时间</th><th scope="col">范围</th><th scope="col">明细</th><th scope="col">状态</th><th scope="col">大小/记录</th><th scope="col">到期时间</th><th scope="col">操作</th></tr>
          </thead>
          <tbody>
            <template v-for="row in items" :key="row.id">
              <tr :data-export-id="row.id" :data-state="row.state">
                <td class="nowrap">{{ formatLocalDateTime(row.created_at) }}</td>
                <td>{{ row.mode === 'task' ? `任务 #${row.task_id}` : '时间段' }}<small class="block muted">{{ row.scope === 'system' ? '系统范围' : '项目范围' }}</small></td>
                <td>{{ row.detail === 'compact' ? '精简' : row.detail === 'detailed' ? '详细' : '标准' }}</td>
                <td>
                  <StatusBadge :status="row.state" :label="stateLabel(row.state)" />
                  <MotionProgress
                    v-if="['QUEUED', 'RUNNING'].includes(row.state)" size="sm" label="导出包生成进度"
                    :value="typeof row.progress === 'number' && Number.isFinite(row.progress) ? row.progress : 0" :max="100"
                    :indeterminate="row.state === 'QUEUED' || !(typeof row.progress === 'number' && Number.isFinite(row.progress))"
                  />
                </td>
                <td>{{ formatBytes(row.file_size || row.estimated_bytes) }}</td>
                <td class="nowrap" :class="{ 'warn-text': isExpired(row) }">{{ formatLocalDateTime(row.expires_at) }}</td>
                <td class="nowrap actions">
                  <button v-if="row.state === 'SUCCEEDED' && !isExpired(row)" type="button" class="link-button" :disabled="downloadingId === row.id" :data-testid="'export-download-' + row.id" @click="onDownload(row)">
                    <Download :size="13" aria-hidden="true" />{{ downloadingId === row.id ? '下载中…' : '下载' }}
                  </button>
                  <button v-if="['QUEUED', 'RUNNING'].includes(row.state)" type="button" class="link-button" @click="onCancel(row)">
                    <XCircle :size="13" aria-hidden="true" />取消
                  </button>
                  <button v-if="['FAILED', 'CANCELLED', 'EXPIRED'].includes(row.state) && canExport" type="button" class="link-button" :disabled="creating" @click="onRetry(row)">
                    <RotateCw :size="13" aria-hidden="true" />重试
                  </button>
                  <button type="button" class="link-button" :data-testid="'export-coverage-' + row.id" @click="openCoverage(row)">覆盖/缺失</button>
                </td>
              </tr>
            </template>
          </tbody>
        </table>
      </div>
    </section>
    <ModalDialog :open="Boolean(coverageRow)" :title="'导出覆盖与缺失 · ' + (coverageRow?.id || '')" close-text="关闭" data-testid="export-coverage-modal" @update:open="v => { if (!v) closeCoverage() }">
      <template v-if="coverageRow">
        <p v-if="coverageLoading" class="muted small-note" role="status">正在读取最新覆盖详情…</p>
        <div class="coverage-detail v4-mono">
          <div>export_id：{{ coverageRow.id }} · 文件 SHA256：{{ (detailCache[coverageRow.id] || coverageRow).file_sha256 || coverageRow.file_sha256 || '—' }}</div>
          <div v-if="coverageRow.error?.message" class="bad-text">错误：{{ coverageRow.error.message }}</div>
          <pre>{{ JSON.stringify(coverageSummary(coverageRow), null, 2) }}</pre>
        </div>
      </template>
    </ModalDialog>
  </div>
</template>

<style scoped>
.export-panel { display: grid; gap: 12px; }
.export-panel.compact { gap: 10px; }
.export-panel.compact .export-form-card h3 { font-size: 14px; }
.export-panel h3 { font-size: 14px; margin-bottom: 8px; }
.export-panel h3 small { font-weight: 400; color: var(--muted); font-size: 12px; }
.mode-line { display: flex; flex-wrap: wrap; gap: 14px; align-items: center; margin-bottom: 10px; font-size: 13px; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px 14px; margin-bottom: 10px; }
.form-grid label { font-size: 12.5px; }
.small-note { font-size: 12px; margin-bottom: 8px; }
.cat-fieldset { border: 1px solid var(--line); border-radius: 5px; padding: 8px 10px; display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 10px; }
.cat-fieldset legend { font-size: 12px; color: var(--muted); padding: 0 4px; }
.cat-fieldset label { display: inline-flex; align-items: center; gap: 5px; font-weight: 500; font-size: 12.5px; }
.ack-label { display: flex; align-items: flex-start; gap: 8px; background: var(--panel-muted); padding: 8px 10px; border-radius: 5px; font-size: 12.5px; font-weight: 400; }
.form-actions { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
.preview-box { margin-top: 8px; font-size: 12.5px; background: var(--brand-soft); color: var(--brand-text); padding: 6px 9px; border-radius: 4px; }
.export-notice { padding: 8px 11px; border-radius: 5px; background: var(--pass-soft); color: var(--pass); font-size: 13px; }
.export-history .motion-progress { max-width: 96px; margin-top: 4px; }
.actions button { display: inline-flex; align-items: center; gap: 3px; }
.warn-text { color: var(--warn); }
.bad-text { color: var(--fail); }
.coverage-detail { font-size: 11.5px; }
.coverage-detail pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: 6px 0 0; }
</style>

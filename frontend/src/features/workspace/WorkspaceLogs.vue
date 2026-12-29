<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Clipboard, Download, Pause, Play, RefreshCw } from '@lucide/vue'
import { api, streamJobEvents } from '../../api'
import { errorMessage, formatTime } from '../../app/presentation'
import { delay } from '../../app/request-scope'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import DeploymentChecks from '../../components/domain/DeploymentChecks.vue'
import JobActivity from '../../components/domain/JobActivity.vue'
import { STAGE_FULL_LABELS, STAGE_LABELS, STAGE_STATES } from './actions'
import type { StageRow } from './types'

const props = defineProps<{
  projectId: number
  deployment?: Record<string, any> | null
  stages?: StageRow[]
  activeJob?: Record<string, any> | null
  canOperate?: boolean
  busy?: string
}>()

const emit = defineEmits<{ 'retry-check': []; 'open-diagnostics': [] }>()

const stageFilter = ref('')
const checkFilter = ref('')
const search = ref('')
const liveLines = ref<string[]>([])
const livePaused = ref(false)
const liveFollow = ref(true)
const livePendingCount = ref(0)
const liveOverflow = ref(0)
const reconnecting = ref(false)
const liveLogEl = ref<HTMLElement | null>(null)
const copyFeedback = ref('')
const stepLogs = ref<Record<number, { text: string; loading: boolean; error: string; truncated?: boolean }>>({})
const openSteps = ref<Record<number, boolean>>({})
const bulkLoading = ref(false)
const recovery = ref<Record<string, any> | null>(null)
const recoveryError = ref('')
const checkingRecovery = ref(false)
const diagRequestId = ref('')

const stepTitles: Record<string, string> = {
  'verify-artifact': '制品完整性校验', 'transfer-artifact': '传输制品并校验', preflight: 'Guest 执行前检查',
  'prepare-dir': '准备部署目录', 'docker-presence': '核对 Docker 运行时', 'install-docker': '安装 Docker 运行时',
  'load-image': '导入容器镜像', 'compose-up': '启动 Docker Compose', 'automatic-checks': '运行自动检查',
  'install-deb': '安装 DEB', 'install-rpm': '安装 RPM', 'systemctl-start': '启动原生服务',
}
const recoveryStates: Record<string, string> = {
  active: '旧执行单元仍在运行或退出中。', stopped: '旧执行单元已停止。',
  not_present: 'Guest 当前没有该执行单元。', not_recorded: '没有可核验的旧执行单元记录。', unverified: '未能确认旧执行单元状态。',
}

const deploymentRunning = computed(() => Boolean(props.deployment && ['RUNNING', 'QUEUED'].includes(props.deployment.state)))
const tailJobId = computed(() => {
  if (props.activeJob && ['QUEUED', 'CLAIMED', 'RUNNING', 'CANCEL_REQUESTED', 'WAITING_USER'].includes(props.activeJob.status)) {
    return props.activeJob.id as number
  }
  return deploymentRunning.value ? (props.deployment?.job_id as number) : null
})

const filteredSteps = computed(() => {
  const all = props.deployment?.steps || []
  const q = search.value.trim().toLowerCase()
  return all.filter((s: Record<string, any>) => {
    if (stageFilter.value && stageFilter.value !== 'deploy' && s.stage && s.stage !== stageFilter.value) return false
    if (stageFilter.value && !s.stage && !['', 'deploy'].includes(stageFilter.value)) return false
    if (!q) return true
    return String(s.name || '').toLowerCase().includes(q) || stepTitle(s.name).toLowerCase().includes(q)
      || String(stepLogs.value[s.id]?.text || '').toLowerCase().includes(q)
  })
})

const liveText = computed(() => {
  const q = search.value.trim().toLowerCase()
  return liveLines.value.filter(line => {
    if (q && !line.toLowerCase().includes(q)) return false
    if (!stageFilter.value || stageFilter.value === 'deploy') return true
    const label = (STAGE_FULL_LABELS[stageFilter.value] || '').toLowerCase()
    return line.toLowerCase().includes(stageFilter.value.toLowerCase()) || (label && line.toLowerCase().includes(label))
  }).join('\n')
})

const filteredCheckRun = computed(() => {
  if (!props.deployment) return null
  if (!checkFilter.value) return props.deployment
  const rounds = (props.deployment.check_runs || []).map((r: Record<string, any>, idx: number) => {
    if (idx !== 0) return r
    const items = (r.items || []).filter((item: Record<string, any>) => {
      if (checkFilter.value === 'FAIL') return ['FAIL', 'ERROR'].includes(item.status)
      if (checkFilter.value === 'PENDING') return ['SKIP', 'UNKNOWN', 'NOT_TESTED'].includes(item.status)
      return item.status === checkFilter.value
    })
    return { ...r, items }
  })
  return { ...props.deployment, check_runs: rounds }
})

function stepTitle(name: string) {
  return stepTitles[name] || (name?.startsWith('upload-asset-') ? `传输依赖 ${name.slice(13)}` : (name || '步骤'))
}

function formatLineTime(value?: string) {
  if (!value) return new Date().toLocaleTimeString('zh-CN', { hour12: false })
  const d = new Date(value)
  return Number.isFinite(d.getTime()) ? d.toLocaleTimeString('zh-CN', { hour12: false }) : formatTime(value)
}

async function toggleStepLog(step: Record<string, any>) {
  const next = !openSteps.value[step.id]
  openSteps.value = { ...openSteps.value, [step.id]: next }
  if (next && step.has_log && !stepLogs.value[step.id]?.text && !stepLogs.value[step.id]?.loading) {
    await loadStepLog(step)
  }
}

async function loadStepLog(step: Record<string, any>) {
  if (!props.deployment) return
  stepLogs.value = { ...stepLogs.value, [step.id]: { text: stepLogs.value[step.id]?.text || '', loading: true, error: '' } }
  try {
    const result = await api.deploymentStepLog(props.projectId, props.deployment.id, step.id)
    stepLogs.value = {
      ...stepLogs.value,
      [step.id]: { text: result?.text || '', loading: false, error: '', truncated: Boolean(result?.truncated) },
    }
  } catch (err: any) {
    diagRequestId.value = err?.requestId || diagRequestId.value
    stepLogs.value = { ...stepLogs.value, [step.id]: { text: '', loading: false, error: err?.message || '读取日志失败' } }
  }
}

/** 汇总加载当前部署所有有日志的历史步骤（用于跨步骤全文搜索/复制/下载） */
async function loadAllStepLogs() {
  if (bulkLoading.value || !props.deployment) return
  bulkLoading.value = true
  const targets = (props.deployment.steps || []).filter((s: Record<string, any>) => s.has_log)
  const queue = targets.slice()
  const workers = Array.from({ length: Math.min(3, queue.length || 1) }, async () => {
    while (queue.length) {
      const step = queue.shift()
      if (step) await loadStepLog(step)
    }
  })
  await Promise.all(workers)
  bulkLoading.value = false
  // 汇总完成后自动展开全部已加载日志块供搜索定位
  const opened = { ...openSteps.value }
  for (const s of targets) opened[s.id] = true
  openSteps.value = opened
}

function composedLogText(): string {
  const parts: string[] = []
  for (const step of filteredSteps.value) {
    const entry = stepLogs.value[step.id]
    if (entry?.text) {
      const q = search.value.trim().toLowerCase()
      const lines = entry.text.split('\n').filter(line => !q || line.toLowerCase().includes(q))
      if (lines.length) {
        parts.push(`=== ${step.seq}. ${stepTitle(step.name)} (${step.status}, exit=${step.exit_code ?? '—'}) ===\n${lines.join('\n')}`)
      }
    }
  }
  if (liveText.value) parts.push(`=== 实时增量事件流 ===\n${liveText.value}`)
  return parts.join('\n\n')
}

async function copyOneStep(stepId: number) {
  const text = stepLogs.value[stepId]?.text || ''
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    copyFeedback.value = '已复制该步骤的脱敏日志。'
  } catch {
    copyFeedback.value = '剪贴板不可用，请手动选中日志复制。'
  }
}

async function copyVisibleLogs() {
  const text = composedLogText() || '（当前筛选条件下暂无已加载文本；可先点击「汇总加载历史步骤日志」或展开单个步骤日志）'
  try {
    await navigator.clipboard.writeText(text)
    copyFeedback.value = `已复制 ${text.length} 字符的脱敏日志。`
  } catch {
    copyFeedback.value = '剪贴板不可用，请选中日志文本手动复制。'
  }
}

function downloadVisibleLogs() {
  const text = composedLogText()
  const blob = new Blob([text || ''], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `task-logs-${props.deployment?.id || 'latest'}-${new Date().toISOString().replace(/[:.]/g, '-')}.log`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
  copyFeedback.value = '已导出当前筛选范围内的脱敏日志文件（.log）。'
}

async function inspectRecovery() {
  if (!props.deployment || checkingRecovery.value) return
  checkingRecovery.value = true
  recoveryError.value = ''
  try {
    recovery.value = await api.deploymentRecovery(props.projectId, props.deployment.id)
  } catch (err: any) {
    recoveryError.value = errorMessage(err) || '执行单元核验失败。'
    diagRequestId.value = err?.requestId || ''
  } finally {
    checkingRecovery.value = false
  }
}

function toggleLivePause() {
  if (!livePaused.value) {
    flushLiveNow()
    livePaused.value = true
  } else {
    livePaused.value = false
    flushLiveNow()
    liveFollow.value = true
    scrollLiveToBottom()
  }
}

let flushLiveFn: (() => void) | null = null
let scrollLiveFn: (() => void) | null = null

function flushLiveNow() {
  flushLiveFn?.()
}

function scrollLiveToBottom() {
  scrollLiveFn?.()
}

function onLiveScroll() {
  const el = liveLogEl.value
  if (!el) return
  liveFollow.value = el.scrollHeight - el.scrollTop - el.clientHeight < 40
}

watch(() => [props.projectId, tailJobId.value], (_next, _prev, onCleanup) => {
  const jobId = tailJobId.value
  const projectId = props.projectId
  liveLines.value = []
  livePaused.value = false
  liveFollow.value = true
  livePendingCount.value = 0
  liveOverflow.value = 0
  reconnecting.value = false
  flushLiveFn = null
  scrollLiveFn = null
  if (!jobId) return
  const control = new AbortController()
  const { signal } = control
  const MAX_LINES = 4000
  const buffer: string[] = []
  const pending: string[] = []
  let cursor = 0
  let flushTimer: ReturnType<typeof setTimeout> | null = null
  let disposed = false

  const flush = (force = false) => {
    if (disposed) return
    if (flushTimer !== null) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
    // 暂停显示期间新行进入有界暂存，不被丢弃；恢复时一次性并入显示
    if ((!livePaused.value || force) && pending.length) {
      for (const l of pending) buffer.push(l)
      pending.length = 0
    }
    if (buffer.length > MAX_LINES) buffer.splice(0, buffer.length - MAX_LINES)
    liveLines.value = buffer.slice()
    livePendingCount.value = pending.length
    liveOverflow.value = livePendingCount.value >= MAX_LINES ? 1 : 0
    if (liveFollow.value && liveLogEl.value) {
      nextTick(() => { if (!disposed && liveLogEl.value) liveLogEl.value.scrollTop = liveLogEl.value.scrollHeight })
    }
  }
  const scheduleFlush = () => {
    if (disposed || flushTimer !== null) return
    flushTimer = setTimeout(() => flush(false), 80)
  }
  const scrollBottom = () => {
    if (liveLogEl.value) liveLogEl.value.scrollTop = liveLogEl.value.scrollHeight
  }
  flushLiveFn = () => flush(false)
  scrollLiveFn = scrollBottom

  onCleanup(() => {
    disposed = true
    control.abort()
    if (flushTimer !== null) clearTimeout(flushTimer)
    flushTimer = null
    pending.length = 0
    buffer.length = 0
    livePendingCount.value = 0
    liveOverflow.value = 0
  })

  const accept = (event: Record<string, any>) => {
    if (signal.aborted || disposed || (typeof event.seq === 'number' && event.seq <= cursor)) return
    if (typeof event.seq === 'number') cursor = event.seq
    reconnecting.value = false
    const payload = event.payload || {}
    const stageTag = payload.stage || event.stage || ''
    const stepTag = payload.step_seq ? `步骤 ${payload.step_seq}` : ''
    const body = payload.stdout || (payload.stderr ? `[stderr] ${payload.stderr}` : '') || event.message || ''
    if (!body && !stageTag && !stepTag) return
    const line = `${formatLineTime(event.created_at)} ${stageTag ? `[${STAGE_LABELS[stageTag] || stageTag}] ` : ''}${stepTag ? stepTag + ' ' : ''}${body}`.trim()
    if (livePaused.value) {
      if (pending.length >= MAX_LINES) {
        pending.shift()
        liveOverflow.value = 1
      }
      pending.push(line)
      livePendingCount.value = pending.length
      return
    }
    buffer.push(line)
    scheduleFlush()
  }
  void (async () => {
    while (!signal.aborted) {
      try {
        const outcome = await streamJobEvents(projectId, jobId, { lastSeq: cursor, signal, onEvent: accept })
        if (outcome === 'end') return
        reconnecting.value = outcome === 'disconnected'
      } catch {
        if (!signal.aborted) reconnecting.value = true
      }
      if (!reconnecting.value) continue
      try { await delay(1500, signal) } catch { return }
    }
  })()
}, { immediate: true })

watch(() => props.deployment?.id, () => {
  stepLogs.value = {}
  openSteps.value = {}
  recovery.value = null
  recoveryError.value = ''
})

onBeforeUnmount(() => { liveLines.value = []; livePendingCount.value = 0 })
</script>

<template>
  <div class="ws-subpanel" aria-label="安装与检查日志">
    <section class="surface ws-panel">
      <header class="panel-head">
        <div>
          <h3>按阶段查看与实时增量日志</h3>
          <p class="muted small">事件流按序号去重增量追踪；回看历史时可暂停显示，关闭页面上来的后台任务不受影响。</p>
        </div>
        <div class="row">
          <button v-if="deployment && canOperate" type="button" class="primary-soft" :disabled="Boolean(busy)" @click="emit('retry-check')">
            <RefreshCw :size="14" />{{ busy === 'retry-check' ? '正在提交复检…' : '重新执行检查（不重装）' }}
          </button>
          <button type="button" @click="emit('open-diagnostics')">跨源诊断检索</button>
        </div>
      </header>

      <div class="ws-chip-row" role="group" aria-label="按阶段筛选日志">
        <button type="button" class="ws-chip" :aria-pressed="stageFilter === ''" @click="stageFilter = ''">全部阶段</button>
        <button v-for="row in stages" :key="row.stage" type="button" class="ws-chip" :aria-pressed="stageFilter === row.stage" @click="stageFilter = row.stage">
          {{ STAGE_LABELS[row.stage] || row.stage }} · {{ STAGE_STATES[row.state] || row.state }}
        </button>
      </div>

      <div v-if="activeJob" class="job-box">
        <JobActivity :project-id="projectId" :job="activeJob" :title="'当前关联任务 #' + activeJob.id" />
      </div>

      <section v-if="deployment?.state === 'UNKNOWN'" class="info-card">
        <h4>人工恢复核验（部署结果 UNKNOWN）</h4>
        <p class="muted small">部署结果待核对，请勿盲目重跑安装。先核验 Guest 执行单元是否已停止。</p>
        <div class="row">
          <button type="button" :disabled="checkingRecovery" @click="inspectRecovery">{{ checkingRecovery ? '正在核验…' : '核验旧执行单元' }}</button>
        </div>
        <p v-if="recoveryError" class="inline-error" role="alert">{{ recoveryError }}</p>
        <p v-if="recovery" role="status">{{ recoveryStates[recovery.state] || recovery.state }}<template v-if="recovery.step"> · 步骤 {{ recovery.step }}</template></p>
      </section>

      <div class="log-toolbar">
        <input v-model="search" class="log-search" type="search" placeholder="搜索步骤名、命令输出、错误码关键字…" aria-label="搜索日志内容" />
        <div class="row wrap">
          <button type="button" :disabled="bulkLoading || !deployment?.steps?.some((s: any) => s.has_log)" @click="loadAllStepLogs">
            {{ bulkLoading ? '正在汇总历史日志…' : '汇总加载历史步骤日志' }}
          </button>
          <button type="button" :disabled="!tailJobId" @click="toggleLivePause">
            <component :is="livePaused ? Play : Pause" :size="14" />{{ livePaused ? `继续追踪${livePendingCount ? `（${livePendingCount} 条新日志）` : ''}` : '暂停显示' }}
          </button>
          <button v-if="!liveFollow" type="button" class="link-button" data-testid="log-follow-latest" @click="liveFollow = true; flushLiveNow(); scrollLiveToBottom()">回到底部</button>
          <button type="button" @click="copyVisibleLogs"><Clipboard :size="14" />复制日志</button>
          <button type="button" @click="downloadVisibleLogs"><Download :size="14" />下载 .log</button>
        </div>
      </div>
      <p v-if="copyFeedback" class="muted small" role="status">{{ copyFeedback }}</p>
      <p v-if="reconnecting" class="notice-warn-box" role="status">实时事件流连接中断，正在自动重连（已接收序号游标保留，不重复追加）。</p>
      <p v-if="diagRequestId" class="muted small">最近诊断关联 ID：<code>{{ diagRequestId }}</code> <DiagnosticId :request-id="diagRequestId" /></p>

      <section v-if="tailJobId || liveLines.length" class="info-card">
        <h4>实时增量事件流（{{ liveLines.length }} 条，已脱敏）<template v-if="livePaused"> · 显示已冻结{{ livePendingCount ? `，暂存 ${livePendingCount} 条新日志` : '' }}<template v-if="liveOverflow">（暂存已达 4000 条上限，超出部分仅保留最新）</template></template><template v-else-if="!liveFollow"> · 正在查看历史位置（自动跟随已暂停）</template></h4>
        <pre ref="liveLogEl" class="log-viewer" tabindex="0" aria-label="实时增量日志" @scroll.passive="onLiveScroll">{{ liveText || (livePaused ? '显示已暂停，点击「继续追踪」恢复并查看暂存输出。' : '等待新的步骤输出…') }}</pre>
      </section>

      <template v-if="deployment">
        <div class="ws-table-wrap">
          <table class="ws-table" aria-label="部署步骤日志列表">
            <thead><tr><th>#</th><th>步骤</th><th>状态</th><th>退出码</th><th>耗时</th><th>日志操作</th></tr></thead>
            <tbody>
              <tr v-for="step in filteredSteps" :key="step.id">
                <td>{{ step.seq }}</td>
                <td>{{ stepTitle(step.name) }}<div v-if="step.run_as === 'root'" class="muted small">Guest root</div></td>
                <td><StatusBadge :status="step.status" /></td>
                <td>{{ step.kind === 'shell' ? (step.exit_code ?? '—') : '—' }}</td>
                <td>{{ step.duration_seconds == null ? '—' : `${step.duration_seconds.toFixed(2)} 秒` }}</td>
                <td>
                  <button v-if="step.has_log" type="button" class="link-button" :aria-expanded="Boolean(openSteps[step.id])" @click="toggleStepLog(step)">
                    {{ openSteps[step.id] ? '收起日志' : '查看日志' }}
                  </button>
                  <span v-else class="muted">无日志</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div v-for="step in filteredSteps.filter((s: any) => openSteps[s.id])" :key="'log-' + step.id" class="info-card">
          <div class="row between">
            <strong>{{ stepTitle(step.name) }} · 脱敏步骤日志</strong>
            <div class="row">
              <button v-if="stepLogs[step.id]?.text" type="button" class="text-button" @click="copyOneStep(step.id)">复制此步</button>
              <button type="button" class="text-button" :disabled="stepLogs[step.id]?.loading" @click="loadStepLog(step)">刷新</button>
            </div>
          </div>
          <StatePanel v-if="stepLogs[step.id]?.loading" kind="loading" title="正在读取步骤日志" />
          <p v-else-if="stepLogs[step.id]?.error" class="inline-error" role="alert">{{ stepLogs[step.id].error }}</p>
          <template v-else>
            <p v-if="stepLogs[step.id]?.truncated" class="muted small">日志过长，仅显示末尾部分；完整归档请使用「导出诊断包」。</p>
            <pre class="log-viewer" tabindex="0">{{ stepLogs[step.id]?.text || '该步骤暂无文本输出。' }}</pre>
          </template>
        </div>
        <p v-if="!deployment.steps?.length" class="muted small">尚未产生部署步骤记录。</p>
      </template>

      <section v-if="deployment" class="info-card">
        <div class="panel-head">
          <div>
            <h4>自动检查结果（按状态筛选）</h4>
            <p class="muted small">复检产生新的检查代次（check_generation），历史报告不被覆盖。</p>
          </div>
          <div class="ws-chip-row" role="group" aria-label="筛选自动检查结果">
            <button type="button" class="ws-chip" :aria-pressed="checkFilter === ''" @click="checkFilter = ''">全部</button>
            <button type="button" class="ws-chip" :aria-pressed="checkFilter === 'PASS'" @click="checkFilter = 'PASS'">通过</button>
            <button type="button" class="ws-chip" :aria-pressed="checkFilter === 'FAIL'" @click="checkFilter = 'FAIL'">失败</button>
            <button type="button" class="ws-chip" :aria-pressed="checkFilter === 'PENDING'" @click="checkFilter = 'PENDING'">跳过/未知</button>
          </div>
        </div>
        <DeploymentChecks v-if="filteredCheckRun" :run="filteredCheckRun" />
      </section>
      <StatePanel v-else-if="!deployment" title="尚无部署运行日志" detail="确认部署方案并完成预检后，此处显示真实步骤退出码与脱敏日志；也可前往「诊断」标签检索预检/建机阶段事件。">
        <button type="button" class="primary-soft" @click="emit('open-diagnostics')">查看任务诊断时间线</button>
      </StatePanel>
    </section>
  </div>
</template>

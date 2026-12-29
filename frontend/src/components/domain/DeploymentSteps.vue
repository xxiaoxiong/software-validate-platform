<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Clipboard, FileText } from '@lucide/vue'
import { api, streamJobEvents } from '../../api'
import { errorMessage, formatTime } from '../../app/presentation'
import { delay } from '../../app/request-scope'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'
import MotionProgress from '../ui/MotionProgress.vue'

const props = defineProps({ projectId: { type: Number, required: true }, run: { type: Object, required: true }, canInspectRecovery: Boolean })
const open = ref(null)
const log = ref(null)
const loading = ref(false)
const failure = ref('')
const feedback = ref('')
const logTitle = ref(null)
const active = computed(() => ['RUNNING', 'QUEUED'].includes(props.run.state))
const liveStep = ref(null)
const liveLog = ref(null)
const reconnecting = ref(false)
const recovery = ref(null)
const recoveryError = ref('')
const checkingRecovery = ref(false)
let recoveryRequest = null
let request = null
let trigger = null
const stepTitles = { 'verify-artifact': '制品完整性校验', 'transfer-artifact': '传输制品并校验', preflight: 'Guest 执行前检查',
  'prepare-dir': '准备部署目录', 'docker-presence': '核对 Docker 运行时', 'install-docker': '安装 Docker 运行时',
  'load-image': '导入容器镜像', 'compose-up': '启动 Docker Compose', 'automatic-checks': '运行自动检查',
  'install-deb': '安装 DEB', 'install-rpm': '安装 RPM', 'systemctl-start': '启动原生服务' }
const recoveryStates = {
  active: '旧执行单元仍在运行或退出中。',
  stopped: '旧执行单元已停止。',
  not_present: 'Guest 当前没有该执行单元。',
  not_recorded: '没有可核验的旧执行单元记录。',
  unverified: '未能确认旧执行单元状态。',
}

async function inspectRecovery() {
  const control = new AbortController()
  recoveryRequest = control
  checkingRecovery.value = true
  recovery.value = null
  recoveryError.value = ''
  try {
    const result = await api.deploymentRecovery(props.projectId, props.run.id, control.signal)
    if (!control.signal.aborted) recovery.value = result
  } catch (error) {
    if (!control.signal.aborted) recoveryError.value = errorMessage(error) || '执行单元核验失败。'
  } finally {
    if (!control.signal.aborted) checkingRecovery.value = false
  }
}

function resetRecovery() {
  recoveryRequest?.abort()
  recovery.value = null
  recoveryError.value = ''
  checkingRecovery.value = false
}

function stepTitle(name) {
  return stepTitles[name] || (name?.startsWith('upload-asset-') ? `传输依赖 ${name.slice(13)}` : name)
}

function transferSize(bytes) {
  const n = Number(bytes)
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GiB`
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MiB`
  return `${(n / 1024).toFixed(1)} KiB`
}

const MAX_LIVE_CHARS = 256 * 1024
let pendingChunk = ''
let pendingNotice = ''
let pendingSeq = null
let flushTimer = null

function clearLiveFlush() {
  if (flushTimer !== null) {
    clearTimeout(flushTimer)
    flushTimer = null
  }
  pendingChunk = ''
  pendingNotice = ''
}

function flushLiveOutput() {
  if (flushTimer !== null) {
    clearTimeout(flushTimer)
    flushTimer = null
  }
  if (!liveStep.value || pendingSeq !== liveStep.value.sequence) {
    pendingChunk = ''
    pendingNotice = ''
    return
  }
  if (!pendingChunk && !pendingNotice) return
  const prev = liveLog.value
  const followTail = !prev || prev.scrollHeight - prev.scrollTop - prev.clientHeight < 24
  const combined = liveStep.value.text + pendingChunk
  const overflowed = combined.length > MAX_LIVE_CHARS
  liveStep.value.text = overflowed ? combined.slice(combined.length - MAX_LIVE_CHARS) : combined
  if (pendingNotice) liveStep.value.notice = pendingNotice
  if (overflowed && !liveStep.value.notice) liveStep.value.notice = '实时窗口仅保留最近输出，完整日志请点击下方步骤「查看日志」。'
  pendingChunk = ''
  pendingNotice = ''
  if (followTail) {
    nextTick(() => {
      if (liveLog.value && liveStep.value) liveLog.value.scrollTop = liveLog.value.scrollHeight
    })
  }
}

function scheduleLiveFlush() {
  if (flushTimer !== null) return
  flushTimer = setTimeout(flushLiveOutput, 80)
}

function close(returnFocus = false) {
  request?.abort()
  request = null
  open.value = null
  log.value = null
  loading.value = false
  failure.value = ''
  feedback.value = ''
  if (returnFocus) trigger?.focus()
  trigger = null
}

async function show(step, source = trigger) {
  close()
  trigger = source
  open.value = step
  loading.value = true
  const control = new AbortController()
  request = control
  await nextTick()
  logTitle.value?.focus()
  try {
    const result = await api.deploymentStepLog(props.projectId, props.run.id, step.id, control.signal)
    if (!control.signal.aborted) log.value = result
  } catch (error) {
    if (!control.signal.aborted) failure.value = errorMessage(error) || '无法读取步骤日志。'
  } finally {
    if (!control.signal.aborted) loading.value = false
  }
}

async function copyLog() {
  if (!log.value || !open.value) return
  try {
    await navigator.clipboard.writeText(`部署 #${props.run.id} · ${open.value.name}\n${log.value.text}`)
    feedback.value = '已复制脱敏日志。'
  } catch {
    feedback.value = '浏览器剪贴板不可用，可手动选取日志。'
  }
}

watch([() => props.projectId, () => props.run.id], () => close())
watch([() => props.projectId, () => props.run.id, () => props.run.state, () => props.canInspectRecovery], resetRecovery)
watch([() => props.projectId, () => props.run.id, () => props.run.job_id, active],
  async ([projectId, , jobId, running], _previous, onCleanup) => {
    const control = new AbortController()
    onCleanup(() => control.abort())
    liveStep.value = null
    reconnecting.value = false
    clearLiveFlush()
    onCleanup(() => clearLiveFlush())
    if (!jobId || !running) return
    const { signal } = control
    let cursor = 0
    const accept = event => {
      if (signal.aborted || event.seq <= cursor) return
      cursor = event.seq
      reconnecting.value = false
      const { step_seq: sequence, stdout, stderr, notice, output_hidden: hidden,
        bytes_processed: processed, total_bytes: total } = event.payload || {}
      if (event.type === 'step_started') {
        clearLiveFlush()
        liveStep.value = { sequence, name: event.message, hidden, text: '', notice: '', progress: null }
      } else if (liveStep.value?.sequence === sequence) {
        if (event.type === 'step_progress' && Number.isFinite(processed) && total > 0) {
          liveStep.value.progress = { processed, total }
        }
        if (event.type === 'step_output') {
          pendingSeq = sequence
          pendingChunk += (stdout || '') + (stderr ? `[stderr] ${stderr}` : '')
          if (notice) pendingNotice = notice
          scheduleLiveFlush()
        }
        if (event.type === 'step_finished') {
          flushLiveOutput()
          liveStep.value = null
          clearLiveFlush()
        }
      }
    }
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
  }, { immediate: true })
onBeforeUnmount(() => {
  clearLiveFlush()
  request?.abort()
  recoveryRequest?.abort()
})
</script>

<template>
  <section class="deployment-steps" aria-label="部署步骤与日志">
    <section v-if="run.state === 'UNKNOWN'" class="step-log recovery-panel" aria-labelledby="deployment-recovery">
      <h4 id="deployment-recovery">人工恢复</h4>
      <p>部署结果待核对。请核验 Guest 执行单元，并确认安装产生的文件、服务和配置变更。</p>
      <button v-if="canInspectRecovery" type="button" :disabled="checkingRecovery" @click="inspectRecovery">
        {{ checkingRecovery ? '正在核验…' : '核验旧执行单元' }}
      </button>
      <p v-if="recoveryError" class="inline-error" role="alert">{{ recoveryError }}</p>
      <div v-if="recovery" role="status">
        <p>{{ recoveryStates[recovery.state] }} 本次核验后部署仍需人工恢复。</p>
        <p v-if="recovery.step">步骤 {{ stepTitle(recovery.step) }}<span v-if="recovery.unit"> · {{ recovery.unit }}</span></p>
        <time :datetime="recovery.checked_at">{{ formatTime(recovery.checked_at, { includeSeconds: true }) }}</time>
      </div>
    </section>
    <p v-if="run.result?.failed_step" class="inline-error" role="alert">
      <strong>失败步骤 {{ stepTitle(run.result.failed_step) }}</strong><span v-if="errorMessage(run.result.error)"> · {{ errorMessage(run.result.error) }}</span>
    </p>
    <p v-if="active && reconnecting" class="muted" role="status">正在恢复实时日志连接。</p>
    <section v-if="active && liveStep" class="step-log live-step" aria-label="实时步骤日志">
      <div class="section-heading">
        <h4>正在执行 · {{ stepTitle(liveStep.name) }}</h4><StatusBadge status="RUNNING" />
      </div>
      <p v-if="liveStep.hidden" class="muted">此步骤使用项目凭据，已隐藏命令输出。</p>
      <template v-else>
        <div v-if="liveStep.progress" class="step-progress">
          <MotionProgress :value="liveStep.progress.processed" :max="liveStep.progress.total" :label="stepTitle(liveStep.name) + '进度'" />
          <span>{{ transferSize(liveStep.progress.processed) }} / {{ transferSize(liveStep.progress.total) }}</span>
        </div>
        <pre v-if="liveStep.text" ref="liveLog" tabindex="0" aria-label="实时脱敏日志内容">{{ liveStep.text }}</pre>
        <p v-else-if="!liveStep.progress" class="muted">等待步骤输出。</p>
        <p v-if="liveStep.notice" class="muted">{{ liveStep.notice }}</p>
      </template>
    </section>
    <DataTable v-if="run.steps?.length" label="部署步骤">
      <thead><tr><th scope="col">步骤</th><th scope="col">状态</th><th scope="col">退出码</th><th scope="col">耗时</th><th scope="col">日志</th></tr></thead>
      <tbody><tr v-for="step in run.steps" :key="step.id">
        <th scope="row"><span class="muted">{{ step.seq }}.</span> {{ stepTitle(step.name) }}<div v-if="step.run_as === 'root'" class="muted">Guest root</div></th>
        <td><StatusBadge :status="step.status" /></td><td>{{ step.kind === 'shell' ? (step.exit_code ?? '—') : '—' }}
          <div v-if="step.kind === 'shell' && step.expected_exit_code != null" class="muted">预期 {{ step.expected_exit_code }}</div>
        </td>
        <td>{{ step.duration_seconds == null ? '—' : `${step.duration_seconds.toFixed(2)} 秒` }}</td>
        <td><button v-if="step.has_log" type="button" class="text-button" :aria-label="'查看日志 ' + step.name"
          :aria-expanded="open?.id === step.id" @click="show(step, $event.currentTarget)"><FileText :size="15" aria-hidden="true" />查看日志</button>
          <span v-else class="muted">—</span></td>
      </tr></tbody>
    </DataTable>
    <StatePanel v-else :kind="['RUNNING', 'QUEUED'].includes(run.state) ? 'loading' : 'empty'" title="暂无已记录的部署步骤" />
    <section v-if="open" class="step-log" aria-label="步骤日志">
      <div class="section-heading">
        <h4 ref="logTitle" tabindex="-1">{{ stepTitle(open.name) }} 的日志</h4>
        <div class="row">
          <button v-if="log" type="button" @click="copyLog"><Clipboard :size="15" aria-hidden="true" />复制脱敏日志</button>
          <button type="button" @click="close(true)">关闭日志</button>
        </div>
      </div>
      <StatePanel v-if="loading" kind="loading" title="正在读取步骤日志" />
      <StatePanel v-else-if="failure" kind="error" title="步骤日志无法读取" :detail="failure">
        <button v-if="open" type="button" @click="show(open)">重试</button>
      </StatePanel>
      <template v-else-if="log">
        <p v-if="log.truncated" class="muted">显示末尾 {{ log.shown_bytes }} 字节，原日志共 {{ log.total_bytes }} 字节。</p>
        <pre tabindex="0" aria-label="脱敏日志内容">{{ log.text }}</pre>
        <p v-if="feedback" role="status" class="muted">{{ feedback }}</p>
      </template>
    </section>
  </section>
</template>

<style scoped>
.deployment-steps { display: grid; gap: var(--space-3); min-width: 0; }
.step-log { border: 1px solid var(--line); border-radius: var(--r); overflow: hidden; }
.step-log .section-heading { padding: var(--space-3); }
.step-log h4 { margin: 0; }
.step-log pre { margin: 0; max-height: 24rem; overflow: auto; overscroll-behavior: contain; }
.live-step pre { max-height: 15rem; }
.step-log p { padding-inline: var(--space-3); }
.recovery-panel { padding: var(--space-3); overflow-wrap: anywhere; }
.recovery-panel p { padding: 0; }
.step-progress { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--space-3); padding: 0 var(--space-3) var(--space-3); }
.step-progress .motion-progress { width: 100%; }
</style>

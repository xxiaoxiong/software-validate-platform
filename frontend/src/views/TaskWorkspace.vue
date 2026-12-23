<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import {
  ArrowLeft, CircleAlert, CircleCheck, CircleDashed, Copy, Eye, FileText, FolderOpen, Play, Plus, RefreshCw, Trash2, Upload,
} from '@lucide/vue'
import { api, downloadReport, openGuestDownload } from '../api'
import { formatTime } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import AcceptancePanel from '../components/domain/AcceptancePanel.vue'
import DeploymentChecks from '../components/domain/DeploymentChecks.vue'
import DeploymentDrift from '../components/domain/DeploymentDrift.vue'
import DeploymentSteps from '../components/domain/DeploymentSteps.vue'
import GuestTerminal from '../components/domain/GuestTerminal.vue'
import JobActivity from '../components/domain/JobActivity.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const taskId = Number(route.params.taskId)
const ws = ref(null)
const loading = ref(true)
const error = ref('')
const tab = ref('overview')
const actionBusy = ref('')
const actionError = ref('')
const actionNotice = ref('')
const jobDetail = ref(null)
const extraJobId = ref(null)
const bundleInfo = ref(null)
const accessInfo = ref({})
const openLayers = ref({})
let pollTimer = null
let disposed = false
let syncingManual = false

function formatBytes(bytes) {
  if (bytes == null) return '—'
  const value = Number(bytes)
  if (value < 1024) return value + ' B'
  if (value < 1024 ** 2) return (value / 1024).toFixed(1) + ' KiB'
  if (value < 1024 ** 3) return (value / 1024 ** 2).toFixed(1) + ' MiB'
  return (value / 1024 ** 3).toFixed(2) + ' GiB'
}

const allowed = role => ['admin', 'engineer', 'delivery'].includes(role)
const isEngineer = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const canAccept = computed(() => allowed(props.user?.role) && allowed(props.projectRole))
const task = computed(() => ws.value?.task || null)
const attempt = computed(() => ws.value?.attempt || null)
const binding = computed(() => attempt.value?.binding || {})
const deployment = computed(() => ws.value?.deployment || null)
const sandbox = computed(() => ws.value?.sandbox || null)
const sandboxRunning = computed(() => sandbox.value?.state === 'RUNNING')
const stages = computed(() => ws.value?.stages || [])
const stageMap = computed(() => Object.fromEntries(stages.value.map(row => [row.stage, row])))
const endpoints = computed(() => ws.value?.endpoints || [])
const manual = computed(() => ws.value?.manual_session || null)
const reports = computed(() => ws.value?.reports || [])
const manualWaiting = computed(() => stageMap.value.deploy?.state === 'WAITING_MANUAL' || Boolean(manual.value))
const activeJobId = computed(() => {
  if (extraJobId.value) return extraJobId.value
  const jobs = attempt.value?.jobs || []
  if (jobs.length) return jobs[jobs.length - 1].id
  const stageJobs = stages.value.map(row => row.job_id).filter(Boolean)
  return stageJobs.length ? Math.max(...stageJobs) : null
})
const jobActive = computed(() => jobDetail.value && ['QUEUED', 'CLAIMED', 'RUNNING', 'CANCEL_REQUESTED'].includes(jobDetail.value.status))
const anyStageRunning = computed(() => stages.value.some(row => row.state === 'RUNNING'))
const shouldPoll = computed(() => Boolean(attempt.value) && (jobActive.value || (anyStageRunning.value && !manualWaiting.value)))

const STAGE_LABELS = {
  precheck: '静态兼容性预检', plan: '复现计划确认', sandbox: '创建验证环境（Guest）', repro: 'Guest 环境复采',
  deploy: '传输与部署', checks: '自动检查', endpoints: '应用入口探测',
}
const STAGE_STATES = {
  PENDING: '等待中', RUNNING: '执行中', SUCCEEDED: '已完成', FAILED: '失败', BLOCKED: '阻断', SKIPPED: '跳过',
  WAITING_MANUAL: '等待手工安装', NEEDS_MANUAL_RECOVERY: '需人工恢复', CANCELLED: '已取消',
}
const DEPLOY_STATES = {
  QUEUED: '排队中', RUNNING: '执行中', SUCCEEDED: '已完成', CHECKS_FAILED: '自动检查未通过', FAILED: '失败',
  UNKNOWN: '需人工恢复', CREATED: '已创建', CANCELLED: '已取消',
}
const PROBE_LABELS = {
  REACHABLE: ['good', '可访问'], LISTEN_LOCAL_ONLY: ['warn', '仅监听本地'], NOT_LISTENING: ['bad', '未监听端口'],
  UNREACHABLE: ['bad', '无法访问'], GATEWAY_ERROR: ['bad', '网关/中继异常'], UNKNOWN: ['neutral', '未探测'],
}
const tabDefs = computed(() => [
  { key: 'overview', label: '概览' },
  { key: 'logs', label: '安装与日志' },
  { key: 'terminal', label: '终端', disabled: !sandboxRunning.value, reason: '等待验证环境运行' },
  { key: 'files', label: '文件', disabled: !sandboxRunning.value, reason: '等待验证环境运行' },
  { key: 'access', label: '应用访问' },
  { key: 'acceptance', label: '验收', badge: deployment.value?.acceptance_signed_at ? '已签验' : manualWaiting.value ? '手工安装' : '' },
  { key: 'evidence', label: '证据与报告' },
])

const businessStages = computed(() => {
  const att = attempt.value
  const sb = sandbox.value
  const run = deployment.value
  const prepare = att ? 'done' : (Object.keys(task.value?.draft || {}).length ? 'active' : 'pending')
  let env = 'pending'
  if (sb) env = sb.state === 'RUNNING' ? 'done' : ['ERROR', 'DELETED'].includes(sb.state) ? 'error' : 'active'
  else if (att) env = ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(stageMap.value.sandbox?.state) ? 'error' : 'active'
  let deploy = 'pending'
  if (manualWaiting.value) deploy = manual.value && ['VERIFIED', 'CONVERTED'].includes(manual.value.state) ? 'done' : 'active'
  else if (run) deploy = run.state === 'SUCCEEDED' ? 'done' : ['FAILED', 'CHECKS_FAILED', 'UNKNOWN', 'CANCELLED'].includes(run.state) ? 'error' : 'active'
  else if (att) deploy = ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY', 'CANCELLED'].includes(stageMap.value.deploy?.state) ? 'error' : (stageMap.value.deploy?.state === 'RUNNING' ? 'active' : 'pending')
  let accept = 'pending'
  if (run) accept = run.acceptance_signed_at ? 'done' : run.state === 'SUCCEEDED' ? 'active' : run.state === 'CHECKS_FAILED' ? 'error' : 'pending'
  else if (manualWaiting.value) accept = manual.value?.state === 'VERIFIED' ? 'active' : 'pending'
  else if (reports.value.length) accept = 'done'
  return [
    { key: 'prepare', title: '准备资料', state: prepare, summary: att ? '已冻结交付清单与方案' : '草稿已保存，等待确认方案' },
    { key: 'env', title: '创建验证环境', state: env, summary: sb ? `Guest #${sb.id} · ${sb.backend || ''} · ${sb.state}` : '确认后自动创建并复采' },
    { key: 'deploy', title: '部署软件', state: deploy, summary: run ? `运行 #${run.id} · ${DEPLOY_STATES[run.state] || run.state}` : manualWaiting.value ? '等待在同一工作区手工安装' : '确认后自动传输、安装并检查' },
    { key: 'accept', title: '验收结果', state: accept, summary: run?.acceptance_signed_at ? '已签验' : run?.state === 'SUCCEEDED' ? '等待业务验收' : reports.value.length ? '已有报告归档' : '验收与报告' },
  ]
})

const focus = computed(() => {
  const att = attempt.value
  const sb = sandbox.value
  const run = deployment.value
  if (!att) {
    return { tone: 'pending', title: '尚未确认部署方案', detail: '返回草稿完善目标环境、软件交付与安装方式，检查就绪后确认一次即可开始。', action: 'draft' }
  }
  const problem = ['precheck', 'plan', 'sandbox', 'repro', 'deploy', 'checks', 'endpoints'].map(key => stageMap.value[key]).find(row => row && ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY', 'CANCELLED'].includes(row.state))
  if (problem) {
    const cancelled = problem.state === 'CANCELLED'
    return {
      tone: cancelled ? 'pending' : 'error', title: `${STAGE_LABELS[problem.stage] || problem.stage}：${STAGE_STATES[problem.state]}`,
      detail: problem.error?.message || problem.recovery_hint || (cancelled ? '该验证已被取消；可新建尝试重新执行，当前环境与已上传文件保留供核对。' : '查看安装与日志标签了解具体原因。'),
      hint: problem.recovery_hint, action: cancelled ? 'new-attempt' : 'resume', problem,
    }
  }
  if (manualWaiting.value) {
    return {
      tone: 'manual', title: manual.value?.state === 'VERIFIED' ? '手工复检通过（仅探索/诊断记录）' : manual.value?.state === 'CHECK_FAILED' ? '手工复检未通过' : '等待手工安装',
      detail: manualWaiting.value ? '交付文件已准备在 Guest 的 /opt/vvp-app；打开「验收」标签的手工安装面板，或使用「终端」「文件」标签完成安装后执行检查。' : '',
      action: 'manual',
    }
  }
  if (jobActive.value || anyStageRunning.value) {
    const running = stages.value.find(row => row.state === 'RUNNING') || stages.value.find(row => row.state === 'PENDING')
    return {
      tone: 'active', title: `正在${STAGE_LABELS[running?.stage] || '执行'}…`,
      detail: jobDetail.value?.stage ? `后台任务 #${jobDetail.value.id} · ${jobDetail.value.stage}` : '平台正在后台推进，可关闭页面稍后返回继续查看。',
      progress: running?.progress ?? jobDetail.value?.progress ?? 0, action: 'progress',
    }
  }
  if (run?.state === 'CHECKS_FAILED') {
    return { tone: 'error', title: '自动检查未通过', detail: '修复后可在「验收」标签重新执行检查，不会重复安装。', action: 'checks' }
  }
  if (run?.state === 'SUCCEEDED') {
    const reject = endpoints.value.filter(ep => ep.probe_status !== 'REACHABLE')
    if (run.acceptance_signed_at) return { tone: 'done', title: '业务验收已签验', detail: '可在「证据与报告」生成并下载正式报告。', action: 'report' }
    return {
      tone: 'good', title: reject.length ? `部署已完成，${reject.length} 个应用入口待处理` : '应用已通过就绪探测（不是最终通过）',
      detail: reject.length ? '应用入口未完全就绪，请到「应用访问」查看分层探测结论与下一步。' : '可直接打开应用完成业务验收；最终结论仍以必测签验为准。', action: 'acceptance',
    }
  }
  if (sb && sb.state === 'RUNNING' && ['VERIFIED', 'DEGRADED'].includes(sb.repro_status)) {
    return { tone: 'active', title: '验证环境已就绪，等待部署', detail: `Guest #${sb.id} 复现结论 ${sb.repro_status}。`, action: 'progress' }
  }
  return { tone: 'active', title: '平台正在推进验证', detail: '阶段推进由后台任务执行。', action: 'progress' }
})

const subtitle = computed(() => {
  if (!task.value) return ''
  const parts = []
  if (binding.value.snapshot_alias) parts.push(binding.value.snapshot_alias)
  if (binding.value.product_name) parts.push(`${binding.value.product_name} ${binding.value.version_name || ''}`.trim())
  if (attempt.value) parts.push(`本次验证 #${attempt.value.id}`)
  return parts.join(' · ')
})

function shouldSwitchTab(key) {
  const target = tabDefs.value.find(item => item.key === key)
  if (target?.disabled) { tab.value = 'overview'; actionNotice.value = `${target.label}：${target.reason}`; return }
  tab.value = key
}

function newKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('')
}

async function loadJob(jobId) {
  if (!jobId) { jobDetail.value = null; return }
  try {
    jobDetail.value = await api.projectJob(props.projectId, jobId)
  } catch { /* 任务事件可能按权限受限，忽略 */ }
}

async function loadBundleInfo(bundleId) {
  if (!bundleId) { bundleInfo.value = null; return }
  try { bundleInfo.value = await api.bundle(props.projectId, bundleId) } catch { bundleInfo.value = null }
}

async function refreshWorkspace({ silent = false } = {}) {
  if (!silent) loading.value = true
  if (!silent) error.value = ''
  try {
    const data = await api.taskWorkspace(props.projectId, taskId)
    ws.value = data
    await loadJob(activeJobId.value)
    if (!silent) await loadBundleInfo(data.attempt?.binding?.bundle_id)
    if (tab.value === 'files' && sandboxRunning.value && !fileEntries.value.length) void loadFiles(filePath.value || bundleRoot.value)
  } catch (failure) {
    if (!silent && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (!silent) loading.value = false
    schedulePoll()
  }
}

function schedulePoll() {
  clearTimeout(pollTimer)
  if (disposed || !shouldPoll.value) return
  pollTimer = setTimeout(async () => {
    if (!extraJobId.value) await refreshWorkspace({ silent: true })
    else {
      await loadJob(extraJobId.value)
      if (!jobActive.value) { extraJobId.value = null; actionNotice.value = '后台检查任务已完成'; await refreshWorkspace({ silent: true }) }
      else schedulePoll()
    }
  }, 2500)
}

async function extendSandbox() {
  if (!sandbox.value || actionBusy.value) return
  actionBusy.value = 'extend'
  actionError.value = ''
  try {
    const updated = await api.extendSandbox(props.projectId, sandbox.value.id, { ttl_hours: 12 })
    actionNotice.value = `已延长环境有效期至 ${formatTime(updated.expires_at)}（+12 小时，需工程师权限）。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function resumeOrchestration() {
  if (actionBusy.value) return
  if (!isEngineer.value) return
  actionBusy.value = 'resume'
  actionError.value = ''
  actionNotice.value = ''
  try {
    await api.resumeOrchestration(props.projectId, taskId, { request_key: newKey() })
    actionNotice.value = '已提交恢复编排；平台按持久状态继续未完成阶段，不会重复已完成的安装。'
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function rerunChecks() {
  if (!deployment.value || actionBusy.value) return
  actionBusy.value = 'checks'
  actionError.value = ''
  actionNotice.value = ''
  try {
    const result = await api.rerunChecks(props.projectId, deployment.value.id)
    extraJobId.value = result.job_id
    await loadJob(result.job_id)
    actionNotice.value = `已提交重新检查任务 #${result.job_id}，不会重复安装。`
    schedulePoll()
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function generateReport() {
  if (!deployment.value || actionBusy.value) return
  actionBusy.value = 'report'
  actionError.value = ''
  actionNotice.value = ''
  try {
    const result = await api.createReport(props.projectId, deployment.value.id)
    actionNotice.value = `报告 v${result.version} 已生成（${result.verdict}）；未完成必测与签验时仅为未完成/诊断报告。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function downloadReportFile(row) {
  actionError.value = ''
  try {
    await downloadReport(props.projectId, row.id, row.version)
  } catch (failure) {
    actionError.value = failure.message
  }
}

// --- 应用访问 --------------------------------------------------------------
const accessBusy = ref('')
const suggested = ref([])
const endpointForm = ref({ name: '', port: 8080, protocol: 'http', path: '/' })
const showAddEndpoint = ref(false)

async function openAccess(endpoint) {
  if (accessBusy.value) return
  accessBusy.value = 'open-' + endpoint.id
  actionError.value = ''
  let win = null
  try { win = window.open('about:blank', '_blank') } catch { win = null }
  try {
    const data = await api.endpointAccess(props.projectId, endpoint.id, {})
    accessInfo.value = { ...accessInfo.value, [endpoint.id]: data }
    if (win) { win.opener = null; win.location.href = data.url }
    actionNotice.value = `已为「${endpoint.name}」签发${data.mode === 'origin' ? '独立站点域' : '路径预览'}访问地址，有效至 ${formatTime(data.expires_at)}。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    if (win) win.close()
    actionError.value = failure.message
  } finally {
    accessBusy.value = ''
  }
}

async function copyAccess(endpoint) {
  if (accessBusy.value) return
  accessBusy.value = 'copy-' + endpoint.id
  actionError.value = ''
  try {
    const data = await api.endpointAccess(props.projectId, endpoint.id, {})
    accessInfo.value = { ...accessInfo.value, [endpoint.id]: data }
    await navigator.clipboard.writeText(data.url)
    actionNotice.value = `已复制访问地址（有效至 ${formatTime(data.expires_at)}）；刷新后需要重新签发。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    accessBusy.value = ''
  }
}

async function probe(endpoint) {
  if (accessBusy.value) return
  accessBusy.value = 'probe-' + endpoint.id
  actionError.value = ''
  try {
    await api.probeEndpoint(props.projectId, endpoint.id)
    actionNotice.value = `已重新探测「${endpoint.name}」。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    accessBusy.value = ''
  }
}

async function revokeAccess(endpoint) {
  if (accessBusy.value) return
  accessBusy.value = 'revoke-' + endpoint.id
  actionError.value = ''
  try {
    const result = await api.revokeEndpointAccess(props.projectId, endpoint.id)
    const next = { ...accessInfo.value }
    delete next[endpoint.id]
    accessInfo.value = next
    actionNotice.value = `已撤销「${endpoint.name}」的 ${result.revoked} 个访问会话。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    accessBusy.value = ''
  }
}

async function discoverPorts() {
  if (!attempt.value || actionBusy.value) return
  actionBusy.value = 'suggest'
  actionError.value = ''
  try {
    const result = await api.suggestEndpoints(props.projectId, { attempt_id: attempt.value.id })
    suggested.value = result.candidates || []
    if (!suggested.value.length) actionNotice.value = '未发现新的业务监听端口；确认应用已启动并监听非管理端口。'
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function adoptSuggested(row) {
  if (!attempt.value) return
  actionError.value = ''
  try {
    await api.declareEndpoint(props.projectId, {
      attempt_id: attempt.value.id, name: row.name || `端口 ${row.port}`, port: row.port, protocol: 'http', path: '/',
    })
    suggested.value = suggested.value.filter(item => item.port !== row.port)
    actionNotice.value = `已声明应用入口：${row.name}（端口 ${row.port}）。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  }
}

async function declareEndpoint() {
  if (!attempt.value) return
  actionError.value = ''
  try {
    await api.declareEndpoint(props.projectId, {
      attempt_id: attempt.value.id, name: endpointForm.value.name || `应用 ${endpointForm.value.port}`,
      port: Number(endpointForm.value.port), protocol: endpointForm.value.protocol, path: endpointForm.value.path || '/',
    })
    showAddEndpoint.value = false
    endpointForm.value = { name: '', port: 8080, protocol: 'http', path: '/' }
    actionNotice.value = '已声明应用入口，可重新探测并打开。'
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  }
}

// --- 手工安装 --------------------------------------------------------------
const manualSteps = ref([])
const manualNotes = ref('')
const manualDirty = ref(false)
const newStep = ref({ name: '', command: '', note: '' })
const convertForm = ref({ name: '', service: '' })
const convertResult = ref(null)

function syncManual() {
  if (manualDirty.value) return
  syncingManual = true
  manualSteps.value = JSON.parse(JSON.stringify(manual.value?.steps || []))
  manualNotes.value = manual.value?.notes || ''
  nextTick(() => { syncingManual = false })
}

function addManualStep() {
  if (!newStep.value.name && !newStep.value.command) return
  manualSteps.value.push({ name: newStep.value.name || `步骤 ${manualSteps.value.length + 1}`, command: newStep.value.command, note: newStep.value.note })
  newStep.value = { name: '', command: '', note: '' }
  manualDirty.value = true
}

function removeManualStep(index) {
  manualSteps.value.splice(index, 1)
  manualDirty.value = true
}

async function saveManual() {
  if (!manual.value || actionBusy.value) return
  actionBusy.value = 'manual-save'
  actionError.value = ''
  try {
    await api.patchManual(props.projectId, manual.value.id, { steps: manualSteps.value, notes: manualNotes.value })
    manualDirty.value = false
    actionNotice.value = '已保存手工会话步骤与备注。'
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function verifyManual() {
  if (!manual.value || actionBusy.value) return
  actionBusy.value = 'manual-verify'
  actionError.value = ''
  actionNotice.value = ''
  try {
    await api.verifyManual(props.projectId, manual.value.id)
    actionNotice.value = '已执行复检（复采 + 应用入口真实探测）；结果仅为探索/诊断记录。'
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

async function convertManual() {
  if (!manual.value || actionBusy.value) return
  if (!isEngineer.value) { actionError.value = '转为可复用配方草稿需要工程师或管理员权限。'; return }
  actionBusy.value = 'manual-convert'
  actionError.value = ''
  try {
    const steps = manualSteps.value.filter(row => row.command).map(row => ({ name: row.name, command: row.command }))
    if (!steps.length) throw new Error('至少需要一条包含命令的步骤才能转为配方草稿。')
    convertResult.value = await api.convertManual(props.projectId, manual.value.id, {
      name: convertForm.value.name || `手工探索整理配方 #${manual.value.id}`, service: convertForm.value.service, steps,
    })
    actionNotice.value = `已生成配方草稿 #${convertResult.value.recipe_id}（需工程师审阅并在干净 Guest 重放后才可正式验证）。`
    await refreshWorkspace({ silent: true })
  } catch (failure) {
    actionError.value = failure.message
  } finally {
    actionBusy.value = ''
  }
}

// --- Guest 文件 ------------------------------------------------------------
const bundleRoot = computed(() => '/opt/vvp-app')
const filePath = ref('/opt/vvp-app')
const fileEntries = ref([])
const fileCrumbs = ref([])
const filesLoading = ref(false)
const fileError = ref('')
const fileBusy = ref('')
const openedFile = ref(null)
const editContent = ref('')
const guestUploadInput = ref(null)

async function loadFiles(path) {
  if (!sandboxRunning.value) return
  filesLoading.value = true
  fileError.value = ''
  try {
    const data = await api.listFiles(props.projectId, sandbox.value.id, path)
    fileEntries.value = data.entries || []
    fileCrumbs.value = data.breadcrumbs || []
    filePath.value = data.path
  } catch (failure) {
    fileError.value = failure.message
    if (failure.status === 404 && path !== '/home/vvp') { try { await loadFiles('/home/vvp') } catch { /* 已记录 */ } }
  } finally {
    filesLoading.value = false
  }
}

async function openGuestEntry(entry) {
  if (entry.is_dir) { openedFile.value = null; await loadFiles(entry.path); return }
  fileBusy.value = 'read'
  fileError.value = ''
  try {
    const data = await api.readFile(props.projectId, sandbox.value.id, entry.path)
    openedFile.value = data
    editContent.value = data.content
  } catch (failure) {
    fileError.value = failure.message
  } finally {
    fileBusy.value = ''
  }
}

async function saveGuestFile() {
  if (!openedFile.value || !isEngineer.value) return
  fileBusy.value = 'write'
  fileError.value = ''
  try {
    const receipt = await api.writeFile(props.projectId, sandbox.value.id, {
      path: openedFile.value.path, content: editContent.value, expected_sha256: openedFile.value.sha256,
    })
    openedFile.value = { path: openedFile.value.path, content: editContent.value, sha256: receipt.sha256 || openedFile.value.sha256 }
    actionNotice.value = `已保存 Guest 文件 ${openedFile.value.path}`
  } catch (failure) {
    fileError.value = failure.message
  } finally {
    fileBusy.value = ''
  }
}

async function downloadGuestEntry(entry) {
  fileError.value = ''
  try {
    const session = await openGuestDownload(props.projectId, sandbox.value.id, entry)
    await session.transfer(new AbortController().signal, () => {})
  } catch (failure) {
    if (failure.name !== 'AbortError') fileError.value = failure.message
  }
}

async function uploadToGuest(event) {
  const file = event.target.files?.[0]
  if (!file || !isEngineer.value) return
  fileBusy.value = 'upload'
  fileError.value = ''
  try {
    await api.uploadGuestFileInChunks(props.projectId, sandbox.value.id, file, `${filePath.value.replace(/\/$/, '')}/${file.name}`, true,
      { userId: props.user?.id, onProgress: () => {} })
    actionNotice.value = `已上传 ${file.name} 到 ${filePath.value}`
    await loadFiles(filePath.value)
  } catch (failure) {
    fileError.value = failure.message
  } finally {
    fileBusy.value = ''
    if (guestUploadInput.value) guestUploadInput.value.value = ''
  }
}

// --- 生命周期与同步 --------------------------------------------------------
watch(ws, () => { syncManual(); if (sandboxRunning.value && tab.value === 'files' && !fileEntries.value.length) void loadFiles(filePath.value) })
watch(tab, value => {
  if (value === 'files' && sandboxRunning.value && !fileEntries.value.length) void loadFiles(bundleRoot.value)
  if (value === 'logs') void loadJob(activeJobId.value)
})
watch(manualSteps, () => { if (ws.value && !syncingManual) manualDirty.value = true }, { deep: true })
watch(manualNotes, () => { if (ws.value && !syncingManual) manualDirty.value = true })

onMounted(() => { void refreshWorkspace() })
onBeforeUnmount(() => { disposed = true; clearTimeout(pollTimer) })
</script>

<template>
  <div class="ws">
    <PageHeader :title="task?.title || '验证工作区'" :description="subtitle || '在同一工作区完成环境创建、部署、应用访问、验收与报告。'">
      <template #actions>
        <RouterLink class="button" :to="{ name: 'dashboard', params: { projectId } }"><ArrowLeft :size="15" />返回工作台</RouterLink>
        <RouterLink v-if="task" class="button" :to="{ name: 'validation-new', params: { projectId }, query: { from: taskId } }">复验/新尝试</RouterLink>
        <button type="button" :disabled="loading" @click="refreshWorkspace()"><RefreshCw :size="15" />刷新</button>
      </template>
    </PageHeader>

    <StatePanel v-if="loading && !ws" kind="loading" title="正在读取验证工作区" />
    <StatePanel v-else-if="error" kind="error" title="无法读取验证工作区" :detail="error"><button type="button" @click="refreshWorkspace()">重试</button></StatePanel>

    <template v-if="ws && task">
      <p v-if="actionError" class="inline-error" role="alert">{{ actionError }} <button type="button" @click="actionError = ''">关闭</button></p>
      <p v-if="actionNotice" class="notice" role="status">{{ actionNotice }}</p>

      <ol class="biz-steps" aria-label="业务阶段">
        <li v-for="(stage, index) in businessStages" :key="stage.key" :data-state="stage.state">
          <span class="biz-index">
            <CircleCheck v-if="stage.state === 'done'" :size="18" aria-hidden="true" />
            <CircleAlert v-else-if="stage.state === 'error'" :size="18" aria-hidden="true" />
            <CircleDashed v-else :size="18" aria-hidden="true" />
            {{ index + 1 }}
          </span>
          <div><strong>{{ stage.title }}</strong><span>{{ stage.summary }}</span></div>
        </li>
      </ol>

      <section class="surface focus-card" :data-tone="focus.tone" aria-label="当前任务">
        <div class="focus-copy">
          <span class="muted small">当前任务</span>
          <h2>{{ focus.title }}</h2>
          <p>{{ focus.detail }}</p>
          <p v-if="focus.hint" class="muted small">建议：{{ focus.hint }}</p>
          <div v-if="typeof focus.progress === 'number'" class="progress-line" role="progressbar" :aria-valuenow="focus.progress" aria-valuemin="0" aria-valuemax="100">
            <span :style="{ width: focus.progress + '%' }"></span><em>{{ focus.progress }}%</em>
          </div>
        </div>
        <div class="focus-actions">
          <RouterLink v-if="focus.action === 'draft'" class="button primary" :to="{ name: 'validation-new', params: { projectId }, query: { task: taskId } }">继续完善草稿</RouterLink>
          <RouterLink v-if="focus.action === 'new-attempt'" class="button primary" :to="{ name: 'validation-new', params: { projectId }, query: { from: taskId } }">新建尝试重新执行</RouterLink>
          <button v-if="focus.action === 'resume' && isEngineer" type="button" class="primary" :disabled="actionBusy === 'resume'" @click="resumeOrchestration">
            <Play :size="15" />{{ actionBusy === 'resume' ? '正在提交恢复…' : '恢复/继续编排' }}
          </button>
          <button v-if="focus.action === 'manual'" type="button" class="primary" @click="shouldSwitchTab('acceptance')">打开手工安装面板</button>
          <button v-if="focus.action === 'checks' && canAccept" type="button" class="primary" :disabled="actionBusy === 'checks'" @click="rerunChecks">重新执行检查（不重装）</button>
          <button v-if="focus.action === 'acceptance'" type="button" class="primary" @click="shouldSwitchTab('acceptance')">开始业务验收</button>
          <button v-if="focus.action === 'report' && canAccept" type="button" class="primary" :disabled="actionBusy === 'report'" @click="generateReport">生成报告</button>
          <span v-if="(focus.action === 'resume' || focus.action === 'checks' || focus.action === 'report') && !isEngineer && !canAccept" class="muted small">当前角色仅可查看。</span>
        </div>
      </section>

      <nav class="ws-tabs" role="tablist" aria-label="验证工作区标签">
        <button v-for="item in tabDefs" :key="item.key" type="button" role="tab" :aria-selected="tab === item.key" :aria-controls="'ws-panel-' + item.key"
          :disabled="item.disabled" :title="item.disabled ? item.reason : undefined" @click="shouldSwitchTab(item.key)">
          {{ item.label }}<span v-if="item.badge" class="tab-badge">{{ item.badge }}</span>
        </button>
      </nav>

      <!-- 概览 -->
      <section v-if="tab === 'overview'" id="ws-panel-overview" class="surface ws-panel" role="tabpanel">
        <div class="overview-grid">
          <article class="info-card">
            <h3>本次验证绑定</h3>
            <dl>
              <div><dt>客户环境</dt><dd>{{ binding.snapshot_alias || '诊断模式（无客户快照）' }}<span v-if="binding.snapshot_id" class="muted small"> · 快照 #{{ binding.snapshot_id }}</span></dd></div>
              <div><dt>产品版本</dt><dd>{{ binding.product_name || '—' }} {{ binding.version_name || '' }}</dd></div>
              <div><dt>安装方式</dt><dd>{{ { docker_compose: 'Docker Compose', script: '安装脚本', commands: '命令步骤', manual: '手动安装' }[binding.deploy_mode] || binding.deploy_mode }}</dd></div>
              <div><dt>交付清单摘要</dt><dd><code v-if="binding.bundle_manifest_sha256">{{ binding.bundle_manifest_sha256.slice(0, 24) }}…</code><span v-else class="muted">历史单文件</span></dd></div>
              <div><dt>环境复现</dt><dd>{{ attempt?.reproduction || '未验证' }}<span v-if="sandbox?.backend"> · {{ sandbox.backend }}</span></dd></div>
              <div><dt>部署结果</dt><dd>{{ deployment ? `${DEPLOY_STATES[deployment.state] || deployment.state}（运行 #${deployment.id}）` : manualWaiting ? '等待手工安装' : '尚未部署' }}</dd></div>
              <div><dt>业务验收</dt><dd>{{ deployment?.acceptance_signed_at ? '已签验 ' + formatTime(deployment.acceptance_signed_at) : manualWaiting ? '手工记录不直接签正式' : deployment?.state === 'SUCCEEDED' ? '待业务验收' : '—' }}</dd></div>
            </dl>
            <div class="row wrap">
              <button v-if="sandboxRunning && isEngineer" type="button" :disabled="actionBusy === 'extend'" @click="extendSandbox">{{ actionBusy === 'extend' ? '正在续期…' : '延长环境有效期 12 小时' }}</button>
              <span v-if="sandbox?.expires_at" class="muted small">环境到期时间：{{ formatTime(sandbox.expires_at) }}（活动部署/未签验期间自动保护，不静默回收）</span>
            </div>
            <p class="muted small">诊断模式或 TCG 结果不能签发正式范围内通过结论。</p>
          </article>
          <article class="info-card">
            <h3>技术阶段时间线</h3>
            <ol class="stage-list">
              <li v-for="row in stages" :key="row.stage" :data-state="row.state">
                <StatusBadge :status="row.state" :label="STAGE_STATES[row.state] || row.state" />
                <div>
                  <strong>{{ STAGE_LABELS[row.stage] || row.stage }}</strong>
                  <span class="muted small">{{ row.progress }}% · {{ row.started_at ? formatTime(row.started_at) : '未开始' }}</span>
                  <p v-if="row.error?.message" class="inline-error">{{ row.error.message }}</p>
                  <p v-else-if="row.recovery_hint" class="muted small">{{ row.recovery_hint }}</p>
                </div>
              </li>
              <li v-if="!stages.length"><span class="muted small">尚未提交确认，确认方案后显示真实技术阶段。</span></li>
            </ol>
          </article>
        </div>
        <div v-if="jobDetail" class="job-inline">
          <JobActivity :project-id="projectId" :job="jobDetail" :title="'编排任务 #' + jobDetail.id" />
        </div>
        <p class="muted small">高级详情：
          <RouterLink v-if="attempt" :to="{ name: 'validation-attempt-detail', params: { projectId, taskId, attemptId: attempt.id } }">本次尝试 #{{ attempt.id }}</RouterLink>
          <template v-if="sandbox"> · <RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: sandbox.id } }">沙箱 #{{ sandbox.id }}（高级）</RouterLink></template>
          <template v-if="deployment"> · <RouterLink :to="{ name: 'deployment-detail', params: { projectId, runId: deployment.id } }">部署运行 #{{ deployment.id }}</RouterLink></template>
          · <RouterLink :to="{ name: 'validation-task', params: { projectId, taskId } }">旧版九步向导</RouterLink>
        </p>
      </section>

      <!-- 安装与日志 -->
      <section v-if="tab === 'logs'" id="ws-panel-logs" class="ws-panel" role="tabpanel">
        <section class="surface ws-panel">
          <header class="panel-head">
            <div><h3>后台任务与实时日志</h3><p class="muted small">进度来自 Worker 事件；断线后刷新可恢复当前状态。</p></div>
            <button v-if="deployment && canAccept" type="button" :disabled="actionBusy === 'checks'" @click="rerunChecks">重新执行检查（不重装）</button>
          </header>
          <JobActivity v-if="jobDetail" :project-id="projectId" :job="jobDetail" :title="'编排任务 #' + jobDetail.id" />
          <StatePanel v-else title="暂无编排任务" detail="确认方案后平台会提交后台编排任务。" />
          <ul v-if="stages.length" class="plain-stage-log">
            <li v-for="row in stages" :key="row.stage"><code>{{ row.stage }}</code> <StatusBadge :status="row.state" :label="STAGE_STATES[row.state] || row.state" /><span class="muted small">{{ row.recovery_hint || row.error?.message || '' }}</span></li>
          </ul>
        </section>
        <template v-if="deployment">
          <section class="surface ws-panel"><h3>部署步骤与日志</h3><DeploymentSteps :project-id="projectId" :run="deployment" /></section>
          <section class="surface ws-panel"><h3>自动检查</h3><DeploymentChecks :run="deployment" /></section>
        </template>
        <StatePanel v-else-if="!manualWaiting" title="尚无部署运行" detail="部署完成后此处显示真实步骤、退出码与脱敏日志。" />
      </section>

      <!-- 终端 -->
      <section v-if="tab === 'terminal'" id="ws-panel-terminal" class="ws-panel" role="tabpanel">
        <div class="surface ws-panel">
          <header class="panel-head">
            <div><h3>Guest 终端（真实 PTY）</h3><p class="muted small">会话绑定当前验证环境；关闭页面不保证停止进程，重新连接会建立新会话。</p></div>
          </header>
          <p v-if="!isEngineer" class="inline-error">终端需要工程师或管理员权限。</p>
          <GuestTerminal v-else-if="sandboxRunning" :project-id="projectId" :sandbox-id="sandbox.id" :enabled="true" />
          <StatePanel v-else title="验证环境未运行" detail="等待 Guest 创建完成后可使用终端。" />
        </div>
      </section>

      <!-- 文件 -->
      <section v-if="tab === 'files'" id="ws-panel-files" class="ws-panel" role="tabpanel">
        <div class="surface ws-panel">
          <header class="panel-head">
            <div><h3>Guest 文件</h3><p class="muted small">交付文件默认在 <code>/opt/vvp-app</code> 保持相对目录结构；可查看、编辑、上传与下载。</p></div>
            <div class="row">
              <button type="button" @click="loadFiles('/opt/vvp-app')">交付目录</button>
              <button type="button" @click="loadFiles('/home/vvp')">用户目录</button>
              <button type="button" @click="loadFiles('/tmp')">/tmp</button>
            </div>
          </header>
          <div class="row crumbs">
            <button v-for="crumb in fileCrumbs" :key="crumb.path" type="button" class="link-button" @click="loadFiles(crumb.path)">{{ crumb.name || crumb.path }}</button>
            <input v-model.trim="filePath" aria-label="Guest 目录路径" @keyup.enter="loadFiles(filePath)" />
            <button type="button" :disabled="filesLoading" @click="loadFiles(filePath)"><RefreshCw :size="14" />打开</button>
            <template v-if="isEngineer">
              <button type="button" :disabled="fileBusy === 'upload'" @click="guestUploadInput?.click()"><Upload :size="14" />{{ fileBusy === 'upload' ? '上传中…' : '上传文件到当前目录' }}</button>
              <input ref="guestUploadInput" type="file" hidden @change="uploadToGuest" />
            </template>
          </div>
          <p v-if="fileError" class="inline-error" role="alert">{{ fileError }}</p>
          <StatePanel v-if="filesLoading" kind="loading" title="正在读取 Guest 目录" />
          <table v-else-if="fileEntries.length" class="nv-table">
            <thead><tr><th>名称</th><th>类型</th><th>大小</th><th>修改时间</th><th>权限</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="entry in fileEntries" :key="entry.path">
                <td><component :is="entry.is_dir ? FolderOpen : FileText" :size="14" aria-hidden="true" /> {{ entry.name }}</td>
                <td>{{ entry.is_dir ? '目录' : '文件' }}</td>
                <td>{{ entry.is_dir ? '—' : formatBytes(entry.size) }}</td>
                <td>{{ entry.mtime ? formatTime(entry.mtime * 1000) : '—' }}</td>
                <td class="muted">{{ entry.mode }}</td>
                <td>
                  <button type="button" class="link-button" :disabled="!entry.is_dir && entry.size > 1048576" @click="openGuestEntry(entry)"><Eye :size="14" />{{ entry.is_dir ? '进入' : '查看' }}</button>
                  <button v-if="!entry.is_dir" type="button" class="link-button" @click="downloadGuestEntry(entry)">下载</button>
                </td>
              </tr>
            </tbody>
          </table>
          <StatePanel v-else title="目录为空" detail="可切换到其它目录或在该目录上传文件。" />
          <div v-if="openedFile" class="file-viewer">
            <header class="row between">
              <div><strong>{{ openedFile.path }}</strong><span class="muted small"> SHA-256 {{ openedFile.sha256.slice(0, 16) }}…</span></div>
              <div class="row">
                <button v-if="isEngineer" type="button" class="primary" :disabled="fileBusy === 'write'" @click="saveGuestFile">{{ fileBusy === 'write' ? '保存中…' : '保存修改' }}</button>
                <button type="button" @click="openedFile = null">关闭</button>
              </div>
            </header>
            <textarea v-model="editContent" rows="14" spellcheck="false" :readonly="!isEngineer" aria-label="Guest 文件内容"></textarea>
            <p v-if="!isEngineer" class="muted small">当前角色只读；修改 Guest 文件需要工程师或管理员权限。</p>
          </div>
        </div>
      </section>

      <!-- 应用访问 -->
      <section v-if="tab === 'access'" id="ws-panel-access" class="ws-panel" role="tabpanel">
        <div class="surface ws-panel">
          <header class="panel-head">
            <div>
              <h3>应用入口与访问</h3>
              <p class="muted small">入口来自你在方案中的声明、Compose 端口推荐或 Guest 真实监听发现；推荐不会自动暴露。</p>
            </div>
            <div class="row">
              <button type="button" :disabled="!sandboxRunning || actionBusy === 'suggest'" @click="discoverPorts">发现监听端口</button>
              <button type="button" :disabled="!attempt" @click="showAddEndpoint = !showAddEndpoint"><Plus :size="14" />声明入口</button>
            </div>
          </header>
          <p v-if="!sandboxRunning" class="muted small">验证环境尚未运行；创建完成并部署后此处显示应用入口探测结论。</p>
          <div v-else-if="deployment?.state === 'SUCCEEDED'" class="ready-line">
            <CircleCheck :size="16" aria-hidden="true" />应用已通过就绪探测（不是最终通过）；点击「打开应用」即可在浏览器访问。
          </div>
          <div v-if="showAddEndpoint" class="endpoint-form surface">
            <div><label for="ep-name">入口名称</label><input id="ep-name" v-model.trim="endpointForm.name" maxlength="80" placeholder="例如：前端页面" /></div>
            <div><label for="ep-port">Guest 端口</label><input id="ep-port" v-model.number="endpointForm.port" type="number" min="1" max="65535" /></div>
            <div><label for="ep-proto">协议</label><select id="ep-proto" v-model="endpointForm.protocol"><option value="http">http</option><option value="https">https</option></select></div>
            <div><label for="ep-path">路径</label><input id="ep-path" v-model.trim="endpointForm.path" maxlength="256" placeholder="/" /></div>
            <button type="button" class="primary" @click="declareEndpoint">保存入口</button>
          </div>

          <div v-if="endpoints.length" class="endpoint-cards">
            <article v-for="ep in endpoints" :key="ep.id" class="endpoint-card">
              <div class="endpoint-head">
                <div><strong>{{ ep.name }}</strong><span class="muted small"> · Guest 127.0.0.1:{{ ep.port }}{{ ep.path }}</span></div>
                <span class="probe" :data-tone="(PROBE_LABELS[ep.probe_status] || PROBE_LABELS.UNKNOWN)[0]">
                  {{ (PROBE_LABELS[ep.probe_status] || PROBE_LABELS.UNKNOWN)[1] }}
                </span>
              </div>
              <p v-if="ep.probe_detail?.next_step" class="muted small">下一步：{{ ep.probe_detail.next_step }}</p>
              <p class="muted small">来源：{{ { declared: '用户声明', compose: 'Compose 端口推荐', discovered: 'Guest 监听发现' }[ep.source] || ep.source }} · 访问状态：{{ { pending: '未授权暴露', active: '已授权', revoked: '已撤销' }[ep.access_state] || ep.access_state }}</p>
              <div class="endpoint-actions">
                <button type="button" class="primary" :disabled="Boolean(accessBusy) || !sandboxRunning" @click="openAccess(ep)">
                  {{ accessBusy === 'open-' + ep.id ? '正在签发…' : '打开应用' }}
                </button>
                <button type="button" :disabled="Boolean(accessBusy) || !sandboxRunning" @click="copyAccess(ep)"><Copy :size="14" />复制地址</button>
                <button type="button" :disabled="Boolean(accessBusy) || !sandboxRunning" @click="probe(ep)"><RefreshCw :size="14" />重新探测</button>
                <button type="button" :disabled="Boolean(accessBusy)" @click="revokeAccess(ep)">撤销访问</button>
                <button type="button" class="link-button" @click="openLayers = { ...openLayers, [ep.id]: !openLayers[ep.id] }">{{ openLayers[ep.id] ? '收起详情' : '探测详情' }}</button>
              </div>
              <div v-if="accessInfo[ep.id]" class="access-result">
                已签发{{ accessInfo[ep.id].mode === 'origin' ? '独立站点域' : '路径预览' }}访问地址，有效至 {{ formatTime(accessInfo[ep.id].expires_at) }}。
                <ul v-if="accessInfo[ep.id].warnings?.length" class="plain-list"><li v-for="(warn, i) in accessInfo[ep.id].warnings" :key="i" class="warn-text">{{ warn }}</li></ul>
              </div>
              <div v-if="openLayers[ep.id]" class="probe-layers">
                <table class="nv-table">
                  <thead><tr><th>分层</th><th>结论</th><th>说明</th></tr></thead>
                  <tbody>
                    <tr v-for="layer in (ep.probe_detail?.layers || [])" :key="layer.layer">
                      <td>{{ { sandbox: '验证环境', ssh: 'SSH 通道', guest_listen: 'Guest 监听', guest_http: 'Guest HTTP', relay: '中继端口', gateway: '网关/浏览器' }[layer.layer] || layer.layer }}</td>
                      <td>{{ layer.status }}</td><td class="muted">{{ layer.detail }}</td>
                    </tr>
                  </tbody>
                </table>
                <p v-if="ep.probe_detail?.checked_at" class="muted small">探测时间 {{ formatTime(ep.probe_detail.checked_at) }} · 耗时 {{ ep.probe_detail.duration_ms }} ms</p>
              </div>
            </article>
          </div>
          <StatePanel v-else title="尚未声明应用入口" detail="可在上方声明业务端口，或部署后点击「发现监听端口」从 Guest 实际监听中选择。">
            <button v-if="attempt" type="button" @click="showAddEndpoint = true">声明入口</button>
          </StatePanel>

          <div v-if="suggested.length" class="suggest-list">
            <h4>Guest 真实监听到的候选入口（选择后声明，不自动暴露）</h4>
            <div v-for="row in suggested" :key="row.port" class="suggest-row">
              <span>端口 {{ row.port }} <span class="muted small">{{ row.process || row.address }}</span></span>
              <button type="button" @click="adoptSuggested(row)">设为应用入口</button>
            </div>
          </div>

          <p class="muted small access-note">
            <template v-if="ws.access_mode === 'path'">当前未配置独立应用访问域：使用路径预览作为轻量诊断，Cookie 登录、根路径绝对资源与固定回调可能不可用（详见支持矩阵）。</template>
            <template v-else>独立站点域访问：每个应用入口使用独立 origin；网关凭据与应用 Cookie 分离，平台凭据不会透传到应用。</template>
            从第二台授权电脑访问时，请由管理员配置浏览器可达的应用访问域与端口/DNS（见部署指南）。
          </p>
        </div>
      </section>

      <!-- 验收 -->
      <section v-if="tab === 'acceptance'" id="ws-panel-acceptance" class="ws-panel" role="tabpanel">
        <div v-if="manualWaiting && manual" class="surface ws-panel manual-panel">
          <header class="panel-head">
            <div>
              <h3>手工安装与探索 <StatusBadge :status="manual.state === 'VERIFIED' ? 'VERIFIED' : manual.state === 'CHECK_FAILED' ? 'FAILED' : 'WAITING_USER'" :label="{ ACTIVE: '记录中', VERIFIED: '复检通过（探索记录）', CHECK_FAILED: '复检未通过', CONVERTED: '已转配方草稿', CLOSED: '已关闭' }[manual.state] || manual.state" /></h3>
              <p class="muted small">操作人 {{ manual.operator }} · 环境指纹 <code>{{ manual.environment_fingerprint }}</code></p>
            </div>
            <div class="row">
              <button type="button" @click="shouldSwitchTab('terminal')">打开终端</button>
              <button type="button" @click="shouldSwitchTab('files')">Guest 文件</button>
            </div>
          </header>
          <p class="notice-warn">手工安装结果仅作为探索/诊断记录，<strong>不能直接签正式结论</strong>；正式验证需审阅步骤并在干净 Guest 自动重放配方（另建验证尝试）。</p>
          <div class="row wrap">
            <button type="button" class="primary" :disabled="actionBusy === 'manual-verify' || !canAccept" @click="verifyManual"><RefreshCw :size="15" />{{ actionBusy === 'manual-verify' ? '正在复采与探测…' : '安装完成，检查当前应用' }}</button>
            <button type="button" :disabled="Boolean(actionBusy) || !canAccept" @click="saveManual">保存步骤与备注</button>
          </div>
          <h4>已记录的安装步骤（可编辑为可重放命令）</h4>
          <div v-if="manualSteps.length" class="manual-steps">
            <div v-for="(step, index) in manualSteps" :key="index" class="manual-step">
              <input v-model.trim="step.name" maxlength="160" placeholder="步骤名称" aria-label="步骤名称" />
              <textarea v-model="step.command" rows="2" maxlength="4000" placeholder="实际执行的命令（用于转为配方草稿）" aria-label="步骤命令"></textarea>
              <div class="row">
                <input v-model.trim="step.note" maxlength="1000" placeholder="备注（可选）" aria-label="步骤备注" />
                <button type="button" class="link-button" @click="removeManualStep(index)"><Trash2 :size="14" />移除</button>
              </div>
            </div>
          </div>
          <p v-else class="muted small">尚未记录步骤；在终端执行安装命令后，可把关键命令补充到下方。</p>
          <div class="manual-add">
            <input v-model.trim="newStep.name" maxlength="160" placeholder="步骤名称，如：安装依赖" aria-label="新步骤名称" />
            <input v-model.trim="newStep.command" maxlength="4000" placeholder="命令，如：sudo dpkg -i packages/*.deb" aria-label="新步骤命令" />
            <input v-model.trim="newStep.note" maxlength="1000" placeholder="备注" aria-label="新步骤备注" />
            <button type="button" @click="addManualStep"><Plus :size="14" />添加步骤</button>
          </div>
          <div class="field"><label for="manual-notes">安装备注（排查线索、配置改动）</label><textarea id="manual-notes" v-model="manualNotes" rows="3" maxlength="4000"></textarea></div>
          <div v-if="isEngineer" class="convert-panel">
            <h4>转为可复用配方草稿</h4>
            <div class="form-grid">
              <div><label for="convert-name">配方名称</label><input id="convert-name" v-model.trim="convertForm.name" maxlength="160" placeholder="默认：手工探索整理配方" /></div>
              <div><label for="convert-service">systemd 服务名（可选）</label><input id="convert-service" v-model.trim="convertForm.service" maxlength="120" /></div>
            </div>
            <button type="button" :disabled="actionBusy === 'manual-convert'" @click="convertManual">{{ actionBusy === 'manual-convert' ? '正在生成…' : '生成配方草稿（需在干净 Guest 重放）' }}</button>
            <p v-if="convertResult" class="notice-ok">已生成配方草稿 #{{ convertResult.recipe_id }}。请在高级向导/产品页审阅后用于新的清洁验证尝试。</p>
          </div>
          <div v-if="Object.keys(manual.conclusion || {}).length" class="manual-conclusion">
            <h4>最近复检结论</h4>
            <dl class="info-dl">
              <div><dt>检查时间</dt><dd>{{ formatTime(manual.conclusion.checked_at) }}</dd></div>
              <div><dt>Guest 状态</dt><dd>{{ manual.conclusion.sandbox_state }} · 复现 {{ manual.conclusion.repro_status || '—' }}</dd></div>
              <div><dt>Guest 复采快照</dt><dd>{{ manual.conclusion.guest_snapshot_id || '未取得' }}</dd></div>
              <div><dt>监听端口</dt><dd>{{ (manual.conclusion.listening_ports || []).map(p => p.port).join(', ') || '未发现' }}</dd></div>
              <div><dt>检查范围说明</dt><dd>{{ manual.conclusion.scope_note }}</dd></div>
            </dl>
            <table v-if="(manual.conclusion.endpoints || []).length" class="nv-table">
              <thead><tr><th>入口</th><th>探测结论</th><th>下一步</th></tr></thead>
              <tbody><tr v-for="row in manual.conclusion.endpoints" :key="row.endpoint_id"><td>{{ row.name }} (:{{ row.port }})</td><td>{{ (PROBE_LABELS[row.probe_status] || PROBE_LABELS.UNKNOWN)[1] }}</td><td>{{ row.next_step || '—' }}</td></tr></tbody>
            </table>
            <p v-if="manual.conclusion.collect_error" class="inline-error">复采失败：{{ manual.conclusion.collect_error }}</p>
          </div>
        </div>

        <div v-if="deployment" class="surface ws-panel">
          <header class="panel-head">
            <div><h3>业务验收</h3><p class="muted small">先通过真实应用入口完成业务操作，再逐项记录结论与证据；必测项完成前不可签验。</p></div>
            <button v-if="canAccept && ['SUCCEEDED', 'CHECKS_FAILED'].includes(deployment.state)" type="button" :disabled="actionBusy === 'checks'" @click="rerunChecks"><RefreshCw :size="14" />重新执行检查</button>
          </header>
          <AcceptancePanel :project-id="projectId" :run="deployment" :editable="canAccept" @updated="refreshWorkspace({ silent: true })" />
        </div>
        <StatePanel v-else-if="!manualWaiting" title="尚无可验收的部署" detail="确认方案并完成部署后，在此记录业务验收与签验。" />
      </section>

      <!-- 证据与报告 -->
      <section v-if="tab === 'evidence'" id="ws-panel-evidence" class="ws-panel" role="tabpanel">
        <div class="surface ws-panel">
          <header class="panel-head">
            <div><h3>验证报告与证据</h3><p class="muted small">正式归档要求清单必测全部结论并由授权人员签验；未完成时可生成未完成/诊断草稿报告，历史版本不会被覆盖。</p></div>
            <div class="row">
              <button v-if="deployment && canAccept" type="button" class="primary" :disabled="actionBusy === 'report'" @click="generateReport">{{ actionBusy === 'report' ? '正在生成…' : '生成报告（真实内容）' }}</button>
              <button v-if="deployment" type="button" :disabled="loading" @click="refreshWorkspace()"><RefreshCw :size="14" />刷新</button>
            </div>
          </header>
          <p v-if="!deployment" class="muted small">尚无部署运行；手工探索记录不生成正式验证报告。</p>
          <table v-if="reports.length" class="nv-table">
            <thead><tr><th>版本</th><th>结论</th><th>生成时间</th><th>摘要</th><th>操作</th></tr></thead>
            <tbody>
              <tr v-for="row in reports" :key="row.id">
                <td>v{{ row.version }} · #{{ row.id }}</td>
                <td><StatusBadge :status="row.verdict" /></td>
                <td>{{ formatTime(row.created_at) }}</td>
                <td><code>{{ row.sha256.slice(0, 16) }}…</code></td>
                <td><button type="button" class="link-button" @click="downloadReportFile(row)">下载 HTML</button>
                  <RouterLink class="link-button" :to="{ name: 'reports', params: { projectId }, query: { report: row.id } }">结果中心查看</RouterLink></td>
              </tr>
            </tbody>
          </table>
          <StatePanel v-else-if="deployment" title="尚未生成报告" detail="点击「生成报告」归档当前真实证据与结论。" />
        </div>

        <div v-if="bundleInfo" class="surface ws-panel">
          <h3>交付集合 <span class="muted small">{{ bundleInfo.name }} v{{ bundleInfo.version }} · manifest <code>{{ bundleInfo.manifest_sha256 }}</code></span></h3>
          <table class="nv-table">
            <thead><tr><th>相对路径</th><th>角色</th><th>类型</th><th>大小</th><th>SHA-256</th></tr></thead>
            <tbody><tr v-for="item in bundleInfo.files" :key="item.artifact_id + item.logical_path">
              <td><code>{{ item.logical_path }}</code></td><td>{{ item.role }}</td><td>{{ item.kind }}</td>
              <td>{{ formatBytes(item.size_bytes) }}</td><td><code>{{ item.sha256 }}</code></td>
            </tr></tbody>
          </table>
        </div>

        <div v-if="deployment" class="surface ws-panel">
          <h3>环境漂移与检查摘要</h3>
          <DeploymentDrift :drift="deployment.drift" />
          <p class="muted small">总耗时：{{ deployment.started_at ? formatTime(deployment.started_at) : '—' }} → {{ deployment.finished_at ? formatTime(deployment.finished_at) : '进行中' }}；步骤 {{ deployment.steps?.length || 0 }} 个；报告引用不包含访问令牌或业务凭据。</p>
        </div>

        <div class="surface ws-panel">
          <h3>历史尝试</h3>
          <ul class="plain-list">
            <li v-for="row in (ws.attempts || [])" :key="row.id">
              <RouterLink :to="{ name: 'validation-attempt-detail', params: { projectId, taskId, attemptId: row.id } }">尝试 #{{ row.id }}（修订 {{ row.revision }}）</RouterLink>
              <span class="muted small"> · {{ formatTime(row.created_at) }}</span>
            </li>
          </ul>
        </div>
      </section>
    </template>
  </div>
</template>

<style scoped>
.notice { padding: var(--space-2) var(--space-3); background: var(--pass-soft); color: var(--pass); border-radius: var(--r-sm); margin: var(--space-2) 0; }
.biz-steps { list-style: none; margin: var(--space-3) 0 0; padding: 0; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--space-2); }
.biz-steps li { display: flex; gap: 8px; align-items: center; padding: var(--space-2) var(--space-3); background: var(--panel); border: 1px solid var(--line); border-radius: var(--r); min-width: 0; }
.biz-steps li[data-state="done"] { border-color: #bfe3d0; }
.biz-steps li[data-state="active"] { border-color: var(--brand); background: var(--brand-soft); }
.biz-steps li[data-state="error"] { border-color: #f3c9ce; background: var(--fail-soft); }
.biz-index { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; gap: 2px; font-size: 12px; font-weight: 700; background: var(--panel-muted); color: var(--muted); }
.biz-steps li[data-state="done"] .biz-index { color: var(--pass); background: var(--pass-soft); }
.biz-steps li[data-state="active"] .biz-index { color: var(--brand-text); background: #fff; }
.biz-steps li[data-state="error"] .biz-index { color: var(--fail); background: #fff; }
.biz-steps li div { display: grid; min-width: 0; }
.biz-steps li strong { font-size: 13px; }
.biz-steps li span:not(.biz-index) { color: var(--muted); font-size: 11px; overflow-wrap: anywhere; }
.focus-card { margin-top: var(--space-3); padding: var(--space-4) var(--space-5); display: flex; gap: var(--space-4); justify-content: space-between; align-items: flex-start; flex-wrap: wrap; border-inline-start: 4px solid var(--brand); }
.focus-card[data-tone="error"] { border-inline-start-color: var(--fail); }
.focus-card[data-tone="good"], .focus-card[data-tone="done"] { border-inline-start-color: var(--pass); }
.focus-card[data-tone="manual"] { border-inline-start-color: var(--warn); }
.focus-copy { flex: 1; min-width: 240px; }
.focus-copy h2 { margin: 2px 0 4px; font-size: 19px; overflow-wrap: anywhere; }
.focus-copy p { margin: 0 0 4px; }
.focus-actions { display: flex; gap: var(--space-2); align-items: center; flex-wrap: wrap; }
.progress-line { display: flex; align-items: center; gap: 8px; margin-top: 6px; }
.progress-line span { display: block; height: 8px; background: var(--brand); border-radius: 999px; max-width: 420px; }
.progress-line { position: relative; width: min(420px, 100%); background: var(--panel-muted); border: 1px solid var(--line); border-radius: 999px; }
.progress-line em { position: absolute; right: -46px; font-style: normal; font-size: 12px; color: var(--muted); }
.ws-tabs { display: flex; gap: 4px; margin-top: var(--space-4); border-bottom: 1px solid var(--line); flex-wrap: wrap; }
.ws-tabs button { border: 0; border-bottom: 2px solid transparent; background: transparent; padding: 8px 12px; cursor: pointer; color: var(--muted); border-radius: 0; }
.ws-tabs button[aria-selected="true"] { color: var(--brand-text); border-bottom-color: var(--brand); font-weight: 650; }
.ws-tabs button:disabled { opacity: .45; cursor: not-allowed; }
.tab-badge { margin-inline-start: 6px; font-size: 11px; background: var(--warn-soft); color: var(--warn); border-radius: 999px; padding: 1px 6px; }
.ws-panel { margin-top: var(--space-3); padding: var(--space-4) var(--space-5); display: grid; gap: var(--space-3); }
.ws-panel h3 { margin: 0; font-size: 15px; }
.panel-head { display: flex; justify-content: space-between; gap: var(--space-3); align-items: flex-start; flex-wrap: wrap; }
.panel-head p { margin: 2px 0 0; }
.overview-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: var(--space-4); }
.info-card { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-3) var(--space-4); display: grid; gap: 8px; align-content: start; }
.info-card h3 { margin: 0; }
.info-card dl, .info-dl { display: grid; gap: 6px; margin: 0; }
.info-card dl > div, .info-dl > div { display: grid; grid-template-columns: minmax(84px, auto) minmax(0, 1fr); gap: 8px; font-size: 13px; }
.info-card dt, .info-dl dt { color: var(--muted); }
.info-card dd, .info-dl dd { margin: 0; overflow-wrap: anywhere; font-weight: 600; }
.stage-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.stage-list li { display: flex; gap: 10px; align-items: flex-start; }
.stage-list li > div { display: grid; gap: 2px; min-width: 0; }
.stage-list p { margin: 2px 0 0; }
.job-inline { margin-top: var(--space-2); }
.ws-panel .nv-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.nv-table th, .nv-table td { border-bottom: 1px solid var(--line); padding: 6px 8px; text-align: left; vertical-align: top; overflow-wrap: anywhere; }
.nv-table th { color: var(--muted); font-weight: 600; background: var(--panel-muted); }
.plain-stage-log { list-style: none; padding: 0; margin: 0; display: grid; gap: 6px; font-size: 13px; }
.plain-stage-log li { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.endpoint-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(300px, 100%), 1fr)); gap: var(--space-3); }
.endpoint-card { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-3) var(--space-4); display: grid; gap: 8px; }
.endpoint-head { display: flex; justify-content: space-between; gap: 8px; align-items: center; flex-wrap: wrap; }
.probe { font-size: 12px; font-weight: 650; padding: 2px 8px; border-radius: 999px; background: var(--panel-muted); }
.probe[data-tone="good"] { color: var(--pass); background: var(--pass-soft); }
.probe[data-tone="warn"] { color: var(--warn); background: var(--warn-soft); }
.probe[data-tone="bad"] { color: var(--fail); background: var(--fail-soft); }
.endpoint-actions { display: flex; gap: 8px; flex-wrap: wrap; }
.access-result { padding: var(--space-2) var(--space-3); background: var(--pass-soft); color: var(--pass); border-radius: var(--r-sm); font-size: 12px; }
.warn-text { color: var(--warn); }
.ready-line { display: flex; gap: 6px; align-items: center; color: var(--pass); font-weight: 600; }
.endpoint-form { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr)); gap: var(--space-3); align-items: end; padding: var(--space-3); }
.endpoint-form > div { display: grid; gap: 4px; }
.endpoint-form button { align-self: end; }
.suggest-list { border-top: 1px solid var(--line); padding-top: var(--space-3); display: grid; gap: 6px; }
.suggest-list h4 { margin: 0; font-size: 13px; }
.suggest-row { display: flex; justify-content: space-between; gap: var(--space-3); align-items: center; }
.crumbs { flex-wrap: wrap; align-items: center; }
.crumbs input { min-width: 220px; flex: 1; }
.file-viewer { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-3); display: grid; gap: 8px; }
.file-viewer textarea { width: 100%; font-family: var(--font-code); font-size: 12px; }
.between { justify-content: space-between; }
.manual-steps { display: grid; gap: 8px; }
.manual-step { border: 1px solid var(--line); border-radius: var(--r-sm); padding: var(--space-2); display: grid; gap: 6px; }
.manual-step textarea { font-family: var(--font-code); font-size: 12px; width: 100%; }
.manual-add { display: grid; grid-template-columns: minmax(120px, .8fr) minmax(160px, 1.5fr) minmax(100px, .8fr) auto; gap: 6px; align-items: center; }
.convert-panel { border-top: 1px solid var(--line); padding-top: var(--space-3); display: grid; gap: 8px; }
.manual-conclusion { border-top: 1px solid var(--line); padding-top: var(--space-3); display: grid; gap: 8px; }
.plain-list { margin: 0; padding-inline-start: 18px; display: grid; gap: 4px; font-size: 13px; }
.small { font-size: 12px; }
.row.wrap { flex-wrap: wrap; }
@media (max-width: 900px) {
  .overview-grid, .biz-steps { grid-template-columns: 1fr; }
  .manual-add { grid-template-columns: 1fr; }
}
</style>

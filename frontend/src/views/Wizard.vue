<script setup>
import AcceptancePanel from '../components/domain/AcceptancePanel.vue'
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onMounted, ref } from 'vue'
import { api, downloadReport, waitJob } from '../api'
import { RouterLink, useRoute } from 'vue-router'
import ValidationSteps from '../components/domain/ValidationSteps.vue'
import JobActivity from '../components/domain/JobActivity.vue'
import DeploymentSteps from '../components/domain/DeploymentSteps.vue'
import DeploymentChecks from '../components/domain/DeploymentChecks.vue'
import DeploymentDrift from '../components/domain/DeploymentDrift.vue'
import CompatibilityPrecheck from '../components/domain/CompatibilityPrecheck.vue'
import ReproductionControls from '../components/domain/ReproductionControls.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import { artifactArchitectures, errorMessage, formatTime, jobLabel } from '../app/presentation'
import { validationContext } from '../app/validation-context'
import { confirmAction } from '../app/confirm'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const canConfirmPlan = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))

const STEPS = [
  { key: 1, title: '选择客户快照' },
  { key: 2, title: '产品版本与制品' },
  { key: 3, title: '兼容性预检' },
  { key: 4, title: '复现计划' },
  { key: 5, title: '创建沙箱' },
  { key: 6, title: '执行部署' },
  { key: 7, title: '自动检查' },
  { key: 8, title: '人工验收' },
  { key: 9, title: '生成报告' }
]

const KEY_FACT_KEYS = [
  'cpu.arch',
  'os.id',
  'os.version_id',
  'os.kernel_release',
  'lib.glibc',
  'container.docker.version',
  'os.cgroup_mode'
]

const activeStep = ref(1)
const loading = ref(false)
const restoring = ref(true)
const busy = ref('')
const error = ref('')
const notice = ref('')
const job = ref(null)
const pendingOperation = ref(null)
const terminalJobs = new Set(['SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'])

const snapshots = ref([])
const snapshotsBusy = ref(false)
const snapshotFilters = ref({ input: '', q: '', page: 1, total: 0, size: 20 })
const products = ref([])
const versions = ref([])
const artifacts = ref([])
const retainedArtifact = ref(null)
const artifactLoading = ref(false)
const artifactFilters = ref({ input: '', q: '', page: 1, total: 0, size: 20 })
let artifactRequest = 0
const recipes = ref([])
const contracts = ref([])
const templates = ref([])
const images = ref([])

const sel = ref({
  snapshotId: '',
  productId: '',
  versionId: '',
  artifactId: '',
  recipeId: '',
  contractId: '',
  templateId: '',
  sandboxName: '',
  ttlHours: 4
})

const snapshotDetail = ref(null)
const retainedSnapshot = ref(null)
const snapshotOptions = computed(() => {
  const current = retainedSnapshot.value
  if (current?.id === sel.value.snapshotId && !snapshots.value.some(row => row.id === current.id)) return [current, ...snapshots.value]
  return snapshots.value
})
const compatRun = ref(null)
const plan = ref(null)
const confirmNote = ref('')
const sandbox = ref(null)
const deployRun = ref(null)
const reportInfo = ref(null)


const publishedContracts = computed(() => contracts.value.filter((c) => c.state === 'published'))
const factRows = computed(() => {
  const facts = (snapshotDetail.value && snapshotDetail.value.facts) || []
  const byKey = {}
  for (const fact of facts) byKey[fact.fact_key] = fact
  return KEY_FACT_KEYS.map((key) => ({ key, fact: byKey[key] || null }))
})
const versionArtifacts = computed(() => {
  const current = retainedArtifact.value
  if (current?.id === sel.value.artifactId && !artifacts.value.some(row => row.id === current.id)) return [current, ...artifacts.value]
  return artifacts.value
})
const selectedArtifact = computed(() => versionArtifacts.value.find(row => row.id === sel.value.artifactId))
const targetArch = computed(() => normalizeArchitecture(factValue(snapshotDetail.value, 'cpu.arch')))
const publishedRecipes = computed(() => recipes.value.filter(row => row.state === 'published'))
const applicableRecipes = computed(() => publishedRecipes.value.filter(row =>
  !selectedArtifact.value?.deployment_mode || row.mode === selectedArtifact.value.deployment_mode))
const selectedTemplate = computed(
  () => templates.value.find((t) => t.id === Number(sel.value.templateId)) || null
)
const compatibleTemplates = computed(() => templates.value.filter(row => {
  const fixed = plan.value?.plan?.selected_template_id
  const image = plan.value?.os_image_id
  const backend = plan.value?.plan?.backend
  return (!fixed || row.id === fixed) && (!image || row.os_image_id === image) && (!backend || row.backend === backend)
}))
const templateImage = computed(() => {
  if (!selectedTemplate.value) return null
  return images.value.find((i) => i.id === selectedTemplate.value.os_image_id) || null
})
const repro = computed(() => (sandbox.value && sandbox.value.detail && sandbox.value.detail.reproduction) || null)
const canDeploy = computed(() => ['delivery', 'engineer', 'admin'].includes(props.user?.role) &&
  ['delivery', 'engineer', 'admin'].includes(props.projectRole) &&
  (sandbox.value?.backend !== 'tcg' || props.user?.role === 'admin'))
const formalBlockers = computed(() => {
  if (!sandbox.value) return []
  const reasons = []
  if (sandbox.value.backend === 'tcg') reasons.push({ message: 'TCG 只支持隔离功能诊断。' })
  if (plan.value?.state !== 'CONFIRMED') reasons.push({ message: '请核对并确认当前复现计划。', step: 4, action: '查看计划' })
  if ((plan.value?.plan?.blocking_reasons || []).length || !['PASS', 'PASS_WITH_RISK'].includes(compatRun.value?.summary?.conclusion)) {
    reasons.push({ message: '关键预检项仍有阻断或未知证据。', step: 3, action: '查看预检' })
  }
  if (!['VERIFIED', 'DEGRADED'].includes(sandbox.value.repro_status) || !sandbox.value.detail?.guest_snapshot_id) {
    reasons.push({ message: '当前沙箱缺少可用于正式部署的 Guest 实测结论。', step: 5, action: '查看实测' })
  }
  if (!recipes.value.find(recipe => recipe.id === Number(sel.value.recipeId))?.spec?.checks?.length) {
    reasons.push({ message: '所选配方需要登记自动检查。', step: 2, action: '查看配方' })
  }
  return reasons
})
const latestCheckRun = computed(() => {
  if (!deployRun.value || !deployRun.value.check_runs || !deployRun.value.check_runs.length) return null
  return deployRun.value.check_runs[0]
})
const step2Ready = computed(
  () => Boolean(sel.value.versionId && selectedArtifact.value &&
    applicableRecipes.value.some(row => row.id === sel.value.recipeId) && publishedContracts.value.some(row => row.id === sel.value.contractId))
)

const task = ref(null)
const attempt = ref(null)
let bindingRequestKey = null
const taskId = Number(route.params.taskId)
function storeKey() {
  return 'vvp_validation_view:' + (props.user?.id || 'unknown') + ':' + props.projectId + ':' + taskId
}

function persist() {
  sessionStorage.setItem(storeKey(), JSON.stringify({ step: activeStep.value, attemptId: attempt.value?.id }))
}

async function bindAttempt() {
  if (attempt.value) return attempt.value
  if (!task.value || !snapshotDetail.value || !step2Ready.value) throw new Error('请先完成客户与软件资产选择。')
  if (!bindingRequestKey) {
    bindingRequestKey = Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('')
  }
  attempt.value = await api.createValidationAttempt(props.projectId, taskId, {
    revision: task.value.revision,
    request_key: bindingRequestKey,
    snapshot_id: Number(sel.value.snapshotId),
    product_version_id: Number(sel.value.versionId),
    artifact_id: Number(sel.value.artifactId),
    contract_version_id: Number(sel.value.contractId),
    recipe_id: Number(sel.value.recipeId),
  })
  task.value = { ...task.value, revision: attempt.value.revision, attempts: [attempt.value, ...task.value.attempts] }
  bindingRequestKey = null
  persist()
  return attempt.value
}

function factValue(snapshot, key) {
  const item = snapshot && snapshot.summary && snapshot.summary.key_facts ? snapshot.summary.key_facts[key] : null
  return item && item.value !== undefined && item.value !== null ? item.value : ''
}

function normalizeArchitecture(architecture) {
  return { amd64: 'x86_64', arm64: 'aarch64' }[architecture] || architecture
}

function architectureHint(artifact) {
  const architectures = artifactArchitectures(artifact).map(normalizeArchitecture)
  if (!architectures.length) return '架构待确认'
  const names = architectures.join('、')
  if (targetArch.value && !architectures.includes(targetArch.value)) return `${names} · 与目标架构不同，待预检`
  return names
}

function onArtifactChange() {
  retainedArtifact.value = versionArtifacts.value.find(row => row.id === sel.value.artifactId) || null
  if (!applicableRecipes.value.some(row => row.id === sel.value.recipeId)) sel.value.recipeId = ''
  clearDerived()
}

function jobErrorText(target) {
  if (!target || !target.error) return ''
  return errorMessage(target.error)
}

function jobFailed(target) {
  return Boolean(target && ['FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'].includes(target.status))
}

function stepDone(key) {
  if (key === 1) return Boolean(sel.value.snapshotId)
  if (key === 2) return step2Ready.value
  if (key === 3) return Boolean(compatRun.value)
  if (key === 4) return Boolean(plan.value && plan.value.state === 'CONFIRMED')
  if (key === 5) return Boolean(sandbox.value)
  if (key === 6) return Boolean(deployRun.value)
  if (key === 7) return Boolean(latestCheckRun.value)
  if (key === 8) return Boolean(deployRun.value?.acceptance_signed_at)
  if (key === 9) return Boolean(reportInfo.value)
  return false
}

function go(key) {
  if (busy.value || pendingOperation.value) return
  activeStep.value = key
  persist()
}

function clearDerived(stage = 'analysis') {
  if (stage === 'analysis') {
    attempt.value = null
    bindingRequestKey = null
    compatRun.value = null
    plan.value = null
    confirmNote.value = ''
  }
  sandbox.value = null
  deployRun.value = null
  reportInfo.value = null
  job.value = null
  persist()
}

function snapshotChanged() {
  retainedSnapshot.value = snapshots.value.find(row => row.id === sel.value.snapshotId) || retainedSnapshot.value
  snapshotDetail.value = null
  clearDerived()
}

async function recoverWorkflowConflict(failure) {
  if (!['STALE_ATTEMPT', 'STALE_REVISION', 'IDEMPOTENCY_CONFLICT', 'ATTEMPT_RUNNING'].includes(failure.code)) {
    error.value = failure.message
    return
  }
  pendingOperation.value = null
  clearDerived()
  await restore()
  if (!error.value) notice.value = '任务状态已更新，已载入当前尝试。可从验证任务查看历史运行。'
}

async function followOperation(data, kind, resourceId, options) {
  pendingOperation.value = { id: data.job_id, kind, resourceId }
  job.value = { id: data.job_id, ...(kind === 'sandbox' ? { type: 'sandbox.create' } : {}) }
  persist()
  let lastDeploymentEvent = -1
  const state = await waitJob(data.job_id, { ...options, onTick: async row => {
    if (row.project_id !== props.projectId) throw new Error('任务不属于当前项目。')
    job.value = row
    if (kind === 'deploy' && !terminalJobs.has(row.status) && row.event_seq !== lastDeploymentEvent) {
      try {
        deployRun.value = await api.deploymentRun(props.projectId, resourceId)
        lastDeploymentEvent = row.event_seq
      } catch (failure) {
        if (failure.name === 'AbortError') throw failure
      }
    }
  } })
  if (!state || !terminalJobs.has(state.status)) {
    throw new Error('任务仍由服务端执行，请在任务中心查看或刷新跟踪。')
  }
  return state
}

function finishOperation() {
  pendingOperation.value = null
  persist()
}

async function resumeOperation() {
  const pending = pendingOperation.value
  if (!pending || busy.value) return
  busy.value = '正在恢复任务跟踪…'
  try {
    const state = await followOperation({ job_id: pending.id }, pending.kind, pending.resourceId,
      { timeoutMs: 3600000, intervalMs: 2500 })
    job.value = state
    if (pending.kind === 'sandbox') sandbox.value = await api.sandbox(props.projectId, pending.resourceId)
    if (pending.kind === 'deploy' || pending.kind === 'checks') {
      deployRun.value = await api.deploymentRun(props.projectId, pending.resourceId)
    }
    if (pending.kind === 'compatibility' && pending.resourceId) compatRun.value = await api.compatRun(props.projectId, pending.resourceId)
    finishOperation()
    if (jobFailed(state)) error.value = jobErrorText(state) || state.status
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function loadLists() {
  loading.value = true
  error.value = ''
  try {
    await loadSnapshots(snapshotFilters.value.page)
    products.value = await api.products(props.projectId)
    if (sel.value.versionId) await loadVersionArtifacts(artifactFilters.value.page)
    templates.value = await api.templates(props.projectId)
    images.value = await api.images(props.projectId)
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

async function loadSnapshots(page) {
  if (snapshotsBusy.value) return
  snapshotsBusy.value = true
  try {
    const filters = snapshotFilters.value
    const data = await api.snapshots(props.projectId, { page, page_size: filters.size, q: filters.q, origin: 'customer' })
    snapshots.value = data.items
    Object.assign(filters, { page: data.page, total: data.total })
  } catch (failure) {
    error.value = failure.message
  } finally {
    snapshotsBusy.value = false
  }
}

function searchSnapshots() {
  if (snapshotsBusy.value) return
  error.value = ''
  snapshotFilters.value.q = snapshotFilters.value.input.trim()
  loadSnapshots(1)
}

async function loadVersionArtifacts(page) {
  const versionId = Number(sel.value.versionId)
  if (!versionId) return
  const requestId = ++artifactRequest
  artifactLoading.value = true
  const filters = artifactFilters.value
  try {
    const data = await api.artifacts(props.projectId, { versionId, page, page_size: filters.size, q: filters.q })
    if (requestId !== artifactRequest) return
    artifacts.value = data.items
    Object.assign(filters, { page: data.page, total: data.total })
  } catch (failure) {
    if (requestId === artifactRequest) error.value = failure.message
  } finally {
    if (requestId === artifactRequest) artifactLoading.value = false
  }
}

function resetArtifactSelection() {
  artifactRequest++
  artifacts.value = []
  retainedArtifact.value = null
  artifactLoading.value = false
  Object.assign(artifactFilters.value, { input: '', q: '', page: 1, total: 0 })
  sel.value.artifactId = ''
}

function searchArtifacts() {
  if (artifactLoading.value) return
  error.value = ''
  artifactFilters.value.q = artifactFilters.value.input.trim()
  loadVersionArtifacts(1)
}

async function openSnapshot() {
  error.value = ''
  notice.value = ''
  const snapshot = Number(sel.value.snapshotId)
  if (!snapshot) return
  try {
    const data = await api.snapshot(props.projectId, snapshot)
    if (snapshot !== Number(sel.value.snapshotId)) return
    snapshotDetail.value = data
    retainedSnapshot.value = snapshotDetail.value
    notice.value = `已加载快照 #${snapshotDetail.value.id}`
    persist()
  } catch (e) {
    if (snapshot === Number(sel.value.snapshotId)) error.value = e.message
  }
}

async function onProductChange() {
  versions.value = []
  recipes.value = []
  contracts.value = []
  sel.value.versionId = ''
  resetArtifactSelection()
  sel.value.recipeId = ''
  sel.value.contractId = ''
  clearDerived()
  if (!sel.value.productId) return persist()
  try {
    const product = await api.product(props.projectId, Number(sel.value.productId), { includeArtifacts: false })
    if (sel.value.productId === product.id) versions.value = product.versions || []
  } catch (e) {
    error.value = e.message
  }
  persist()
}

async function onVersionChange() {
  recipes.value = []
  contracts.value = []
  sel.value.recipeId = ''
  sel.value.contractId = ''
  resetArtifactSelection()
  clearDerived()
  if (!sel.value.versionId) return persist()
  try {
    const versionId = Number(sel.value.versionId)
    const [nextContracts, nextRecipes] = await Promise.all([
      api.contracts(props.projectId, versionId), api.recipes(props.projectId, versionId), loadVersionArtifacts(1),
    ])
    if (versionId !== Number(sel.value.versionId)) return
    contracts.value = nextContracts
    recipes.value = nextRecipes
    if (publishedContracts.value.length === 1) sel.value.contractId = publishedContracts.value[0].id
  } catch (e) {
    error.value = e.message
  }
  persist()
}

async function runCompatibility() {
  if (busy.value || pendingOperation.value) return
  error.value = ''
  notice.value = ''
  if (!sel.value.snapshotId || !sel.value.versionId || !sel.value.contractId) {
    error.value = '请先选择客户快照、产品版本与已发布契约'
    return
  }
  busy.value = '正在执行静态兼容性预检…'
  try {
    const current = await bindAttempt()
    const body = {
      validation_attempt_id: current.id,
      snapshot_id: Number(sel.value.snapshotId),
      contract_version_id: Number(sel.value.contractId),
      product_version_id: Number(sel.value.versionId)
    }
    if (sel.value.artifactId) body.artifact_id = Number(sel.value.artifactId)
    const data = await api.createCompatRun(props.projectId, body)
    if (data.job_id) {
      job.value = await followOperation(data, 'compatibility', data.id, { intervalMs: 1500 })
      if (jobFailed(job.value)) {
        finishOperation()
        error.value = `兼容性分析任务失败：${jobErrorText(job.value) || job.value.status}`
        return
      }
    }
    compatRun.value = data.id ? await api.compatRun(props.projectId, data.id) : data
    if (data.job_id) finishOperation()
    notice.value = `兼容性分析 #${compatRun.value.id} 完成，结论 ${compatRun.value.summary.conclusion}`
    persist()
  } catch (e) {
    await recoverWorkflowConflict(e)
  } finally {
    busy.value = ''
  }
}

async function makePlan() {
  if (busy.value || pendingOperation.value) return
  error.value = ''
  notice.value = ''
  if (!compatRun.value) {
    error.value = '请先执行兼容性预检'
    return
  }
  if (compatRun.value.summary.conclusion === 'BLOCKED') {
    error.value = '存在 BLOCKER 硬性不满足项，不能生成目标环境复现计划；请另建诊断/整改任务'
    return
  }
  busy.value = '正在生成复现计划…'
  try {
    plan.value = await api.createPlan(props.projectId, { run_id: compatRun.value.id, validation_attempt_id: attempt.value?.id })
    confirmNote.value = ''
    notice.value = `复现计划 #${plan.value.id} 已生成，路由 ${plan.value.route}`
    persist()
  } catch (e) {
    await recoverWorkflowConflict(e)
  } finally {
    busy.value = ''
  }
}

async function confirmPlan() {
  if (busy.value || pendingOperation.value) return
  error.value = ''
  notice.value = ''
  if (!plan.value) return
  const blocking = plan.value.plan?.blocking_reasons || []
  if ((blocking.length || Object.keys(plan.value.plan?.controlled_adjustments || {}).length) && !confirmNote.value.trim()) {
    error.value = '计划存在阻断项/偏离项，确认时必须填写确认说明'
    return
  }
  busy.value = '正在确认复现计划…'
  try {
    plan.value = await api.confirmPlan(props.projectId, plan.value.id, confirmNote.value, attempt.value?.id)
    if (plan.value.plan?.selected_template_id) sel.value.templateId = plan.value.plan.selected_template_id
    notice.value = `计划 #${plan.value.id} 已确认（${plan.value.confirmed_at}）`
    persist()
  } catch (e) {
    await recoverWorkflowConflict(e)
  } finally {
    busy.value = ''
  }
}

async function revisePlan(values) {
  if (busy.value || pendingOperation.value || !plan.value) return
  error.value = ''
  notice.value = ''
  busy.value = '正在核对节点与模板并重新生成计划…'
  try {
    const revised = await api.revisePlan(props.projectId, plan.value.id, { ...values, validation_attempt_id: attempt.value?.id })
    clearDerived('sandbox')
    plan.value = revised
    confirmNote.value = ''
    sel.value.templateId = revised.plan?.selected_template_id || ''
    notice.value = `复现计划 #${revised.id} 已生成，请核对并确认当前版本。`
  } catch (failure) {
    await recoverWorkflowConflict(failure)
  } finally {
    busy.value = ''
  }
}

async function createSandbox() {
  if (busy.value || pendingOperation.value) return
  error.value = ''
  notice.value = ''
  if (!plan.value || plan.value.state !== 'CONFIRMED') {
    error.value = '复现计划尚未确认，不能创建沙箱'
    return
  }
  if (!sel.value.templateId) {
    error.value = '请选择沙箱环境模板'
    return
  }
  if (templateImage.value && !templateImage.value.verified) {
    error.value = `镜像 ${templateImage.value.name} 尚未在本平台实测验证，禁止用于沙箱`
    return
  }
  busy.value = '正在创建沙箱（预留 → 创建域 → 等待 SSH → Guest 采集）…'
  try {
    const body = {
      name: sel.value.sandboxName || `wizard-plan${plan.value.id}-${Date.now()}`,
      template_id: Number(sel.value.templateId),
      plan_id: plan.value.id,
      validation_attempt_id: attempt.value?.id,
      ttl_hours: Number(sel.value.ttlHours) || 4
    }
    const data = await api.createSandbox(props.projectId, body)
    job.value = await followOperation(data, 'sandbox', data.sandbox.id, { timeoutMs: 1800000, intervalMs: 3000 })
    sandbox.value = await api.sandbox(props.projectId, data.sandbox.id)
    finishOperation()
    if (jobFailed(job.value)) {
      error.value = `沙箱创建任务失败：${jobErrorText(job.value) || job.value.status}`
    } else {
      notice.value = `沙箱 #${sandbox.value.id} 创建完成，复现门禁 ${sandbox.value.repro_status}`
    }
  } catch (e) {
    await recoverWorkflowConflict(e)
  } finally {
    busy.value = ''
  }
}

async function createDeployment(diagnostic = false) {
  if (busy.value || pendingOperation.value || !canDeploy.value || deployRun.value) return
  error.value = ''
  notice.value = ''
  if (!sandbox.value || sandbox.value.state !== 'RUNNING') {
    error.value = '沙箱未运行，不能部署'
    return
  }
  if (!step2Ready.value) {
    error.value = '缺少制品或部署配方，无法部署'
    return
  }
  if (diagnostic) {
    const guestId = sandbox.value.id
    const currentAttempt = attempt.value?.id
    const accepted = await confirmAction('本次运行仅验证沙箱内的实际部署和功能检查。报告将保留诊断范围，无法提交正式签验。', {
      title: '确认诊断运行', confirmLabel: '确认并运行',
    })
    if (!accepted || sandbox.value?.id !== guestId || attempt.value?.id !== currentAttempt || busy.value || pendingOperation.value || deployRun.value) return
  } else if (formalBlockers.value.length) {
    error.value = '请先处理正式部署的阻断项。'
    return
  }
  busy.value = '正在执行部署（步骤在 Guest 内真实执行）…'
  try {
    const body = {
      sandbox_id: sandbox.value.id,
      validation_attempt_id: attempt.value?.id,
      artifact_id: Number(sel.value.artifactId),
      recipe_id: Number(sel.value.recipeId),
      plan_id: plan.value ? plan.value.id : undefined,
      contract_version_id: sel.value.contractId ? Number(sel.value.contractId) : undefined,
      diagnostic_mode: diagnostic
    }
    const data = await api.createDeployment(props.projectId, body)
    deployRun.value = data.deployment_run
    job.value = await followOperation(data, 'deploy', data.deployment_run.id, { timeoutMs: 3600000, intervalMs: 3000 })
    deployRun.value = await api.deploymentRun(props.projectId, data.deployment_run.id)
    finishOperation()
    if (jobFailed(job.value)) {
      const failedStep = (deployRun.value.result && deployRun.value.result.failed_step) || ''
      error.value = `部署任务失败：${jobErrorText(job.value) || job.value.status}${failedStep ? ` · 失败步骤 ${failedStep}` : ''}`
    } else {
      notice.value = `部署运行 #${deployRun.value.id} 结束，状态 ${deployRun.value.state}`
    }
  } catch (e) {
    await recoverWorkflowConflict(e)
  } finally {
    busy.value = ''
  }
}

async function reloadDeployRun() {
  if (!deployRun.value) return
  deployRun.value = await api.deploymentRun(props.projectId, deployRun.value.id)
  persist()
}

async function rerunChecks() {
  if (busy.value || pendingOperation.value) return
  error.value = ''
  notice.value = ''
  if (!deployRun.value) return
  busy.value = '正在重新执行自动检查…'
  try {
    const data = await api.rerunChecks(props.projectId, deployRun.value.id)
    if (data.job_id) {
      job.value = await followOperation(data, 'checks', deployRun.value.id, { timeoutMs: 1800000, intervalMs: 2000 })
      if (jobFailed(job.value)) {
        error.value = `检查任务失败：${jobErrorText(job.value) || job.value.status}`
      }
    }
    await reloadDeployRun()
    if (data.job_id) finishOperation()
    notice.value = '自动检查结果已刷新'
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function makeReport() {
  if (busy.value || pendingOperation.value) return
  error.value = ''
  notice.value = ''
  if (!deployRun.value) {
    error.value = '尚未产生部署运行，无法生成报告'
    return
  }
  busy.value = '正在生成报告…'
  try {
    reportInfo.value = await api.createReport(props.projectId, deployRun.value.id)
    persist()
    notice.value = `报告 v${reportInfo.value.version} 已生成，结论 ${reportInfo.value.verdict}`
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function openReport() {
  if (!reportInfo.value) return
  try {
    await downloadReport(props.projectId, reportInfo.value.report_id, reportInfo.value.version)
  } catch (failure) {
    error.value = failure.message
  }
}

const REPRO_HINT = {
  VERIFIED: '关键事实一致，可用于正式部署验证；自动检查与人工验收仍需完成',
  DEGRADED: '存在受控/非关键差异，必须人工确认影响，不得宣称与目标环境完全一致',
  BLOCKED: '存在关键 EXACT 差异，禁止在该环境宣称合格；仅可做诊断',
  UNVERIFIED: '至少一侧未实测成功或未绑定目标快照，结论未验证'
}

async function restore() {
  if (!taskId) return
  try {
    task.value = await api.validationTask(props.projectId, taskId)
    attempt.value = task.value.current_attempt
    if (!attempt.value) {
      const context = validationContext(route.query)
      if (context.snapshot) {
        try {
          const candidate = snapshots.value.find(row => row.id === context.snapshot) || await api.snapshot(props.projectId, context.snapshot)
          if (candidate.origin === 'customer') {
            retainedSnapshot.value = candidate
            sel.value.snapshotId = candidate.id
          }
        } catch (failure) {
          if (failure.status !== 404) throw failure
        }
      }
      if (context.source_product && products.value.some(row => row.id === context.source_product)) {
        sel.value.productId = context.source_product
        await onProductChange()
        if (context.source_version && versions.value.some(row => row.id === context.source_version)) {
          sel.value.versionId = context.source_version
          await onVersionChange()
        }
      }
      if ((context.snapshot && !sel.value.snapshotId) || (context.source_version && !sel.value.versionId)) {
        notice.value = '部分来源资产在当前项目不可用，请重新选择。'
      } else if (sel.value.snapshotId || sel.value.versionId) {
        notice.value = '已带入来源快照或产品版本，请逐项核对后执行预检。'
      }
      return
    }
    const current = attempt.value
    const binding = current.binding
    Object.assign(sel.value, { productId: binding.product_id, snapshotId: binding.snapshot_id,
      versionId: binding.product_version_id, artifactId: binding.artifact_id,
      contractId: binding.contract_version_id, recipeId: binding.recipe_id })
    const loaded = await Promise.all([
      api.product(props.projectId, binding.product_id, { includeArtifacts: false }), api.contracts(props.projectId, binding.product_version_id),
      api.recipes(props.projectId, binding.product_version_id), api.snapshot(props.projectId, binding.snapshot_id),
      current.compatibility_run_id ? api.compatRun(props.projectId, current.compatibility_run_id) : null,
      current.plan_id ? api.plan(props.projectId, current.plan_id) : null,
      current.sandbox_id ? api.sandbox(props.projectId, current.sandbox_id) : null,
      current.deployment_run_id ? api.deploymentRun(props.projectId, current.deployment_run_id) : null,
      current.report_id ? api.report(props.projectId, current.report_id) : null,
      api.artifact(props.projectId, binding.artifact_id).catch(failure => {
        if (failure.status === 404) return null
        throw failure
      }), loadVersionArtifacts(1),
    ])
    versions.value = loaded[0].versions || []
    ;[contracts.value, recipes.value, snapshotDetail.value, compatRun.value, plan.value,
      sandbox.value, deployRun.value] = loaded.slice(1, 8)
    retainedSnapshot.value = snapshotDetail.value
    retainedArtifact.value = loaded[9]
    if (sandbox.value || plan.value?.plan?.selected_template_id) sel.value.templateId = sandbox.value?.template_id || plan.value.plan.selected_template_id
    if (loaded[8]) {
      const report = loaded[8]
      reportInfo.value = { report_id: report.id, version: report.version, verdict: report.verdict, sha256: report.sha256 }
    }
    const latestJob = current.jobs.at(-1)
    if (latestJob) {
      job.value = latestJob
      if (!terminalJobs.has(latestJob.status)) {
        pendingOperation.value = { id: latestJob.id, kind: current.deployment_run_id ? 'deploy' : 'sandbox',
          resourceId: current.deployment_run_id || current.sandbox_id }
      }
    }
    const suggested = reportInfo.value ? 9 : deployRun.value ? 7 : sandbox.value ? 5 : plan.value ? 4 : compatRun.value ? 3 : 2
    let view = null
    try { view = JSON.parse(sessionStorage.getItem(storeKey()) || 'null') } catch { /* use server stage */ }
    activeStep.value = view?.attemptId === current.id && Number.isInteger(view.step) && view.step >= 1 && view.step <= 9 ? view.step : suggested
    if (Number(route.query.attempt) === current.id && route.query.stage === 'acceptance' && deployRun.value) activeStep.value = 8
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = '恢复验证任务失败：' + failure.message
  }
}

function startNewAttempt() {
  if (restoring.value || busy.value || pendingOperation.value) return
  clearDerived()
  activeStep.value = 2
  notice.value = '再次运行预检时会固定新的资产版本，历史尝试仍在任务中。'
}

onMounted(async () => {
  try {
    await loadLists()
    await restore()
  } finally {
    restoring.value = false
  }
  if (pendingOperation.value) void resumeOperation()
})
</script>

<template>
  <div>
    <PageHeader :title="task?.title || '验证工作区'" description="以客户快照和软件版本为起点，分阶段完成分析、部署和验收。">
      <template #actions>
        <RouterLink class="button" :to="{ name: 'wizard', params: { projectId } }">返回验证任务</RouterLink>
        <button v-if="attempt" type="button" :disabled="Boolean(restoring || busy || pendingOperation)" @click="startNewAttempt">准备新尝试</button>
        <button :disabled="loading || !!busy" @click="loadLists">刷新资产</button>
      </template>
    </PageHeader>
    <p v-if="error" class="inline-error" role="alert">错误：{{ error }}</p>
    <p v-if="notice" class="muted">{{ notice }}</p>
    <p v-if="busy" class="muted">{{ busy }}</p>

    <JobActivity v-if="job" :job="job" :project-id="projectId" :title="jobLabel(job.type)" :show-trace="activeStep === 5" />
    <div v-if="pendingOperation && !busy" class="operation-summary">
      <span>任务 #{{ pendingOperation.id }} 已提交，请从任务中心查看或恢复跟踪。</span>
      <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: pendingOperation.id } }">查看任务事件</RouterLink>
      <button type="button" @click="resumeOperation">刷新任务状态</button>
    </div>
    <ValidationSteps :steps="STEPS" :active="activeStep" :done="stepDone"
      :blocked="Boolean(restoring || busy || pendingOperation)" @select="go" />
    <div class="validation-workspace">
      <div class="validation-stage">
    <div v-if="loading" class="card"><p class="muted">加载中…</p></div>

    <div v-if="activeStep === 1" class="card">
      <h3>1. 选择客户环境快照</h3>
      <p class="muted">快照来自真实采集报告导入，兼容性预检与复现计划都基于该快照的目标事实。</p>
      <form class="row" @submit.prevent="searchSnapshots">
        <input v-model="snapshotFilters.input" aria-label="查找客户快照" placeholder="快照编号或主机别名" maxlength="160" />
        <button :disabled="snapshotsBusy">搜索快照</button>
        <span class="muted" aria-live="polite">{{ snapshotsBusy ? '正在搜索' : `共 ${snapshotFilters.total} 条客户快照` }}</span>
      </form>
      <div class="row">
        <select v-model.number="sel.snapshotId" aria-label="客户环境快照" :disabled="Boolean(busy || pendingOperation)" @change="snapshotChanged">
          <option value="">请选择快照</option>
          <option v-for="s in snapshotOptions" :key="s.id" :value="s.id">
            #{{ s.id }} · {{ s.anonymous_host_alias }} · {{ factValue(s, 'os.id') }} {{ factValue(s, 'os.version_id') }} · {{ factValue(s, 'cpu.arch') }} · {{ s.collected_at }}
          </option>
        </select>
        <button :disabled="!sel.snapshotId" @click="openSnapshot">加载快照事实</button>
        <button :disabled="!snapshotDetail" @click="go(2)">下一步：产品与制品</button>
      </div>
      <div v-if="snapshotFilters.total > snapshotFilters.size" class="row" aria-label="客户快照分页">
        <button :disabled="snapshotsBusy || snapshotFilters.page === 1" @click="loadSnapshots(snapshotFilters.page - 1)">上一页快照</button>
        <span class="muted">第 {{ snapshotFilters.page }} 页</span>
        <button :disabled="snapshotsBusy || snapshotFilters.page * snapshotFilters.size >= snapshotFilters.total" @click="loadSnapshots(snapshotFilters.page + 1)">下一页快照</button>
      </div>
      <p v-if="!snapshotsBusy && !snapshots.length" class="muted">{{ snapshotFilters.q ? '没有匹配的客户快照。' : '暂无环境快照，请先在“客户环境”导入真实采集报告。' }}</p>
      <div v-if="snapshotDetail">
        <h4>关键事实</h4>
        <div style="overflow-x: auto">
          <table>
            <tr><th>事实</th><th>状态</th><th>值</th></tr>
            <tr v-for="row in factRows" :key="row.key">
              <td>{{ row.key }}</td>
              <td>
                <span class="badge" :class="row.fact && row.fact.status === 'COLLECTED' ? 'VERIFIED' : 'DEGRADED'">
                  {{ row.fact ? row.fact.status : 'MISSING' }}
                </span>
              </td>
              <td>{{ row.fact && row.fact.value !== null && row.fact.value !== undefined ? row.fact.value : '未采集' }}</td>
            </tr>
          </table>
        </div>
      </div>
    </div>

    <div v-if="activeStep === 2" class="card">
      <h3>2. 选择产品版本、制品与部署模式</h3>
      <p class="muted">部署模式来自所选部署配方（docker / native）；兼容性预检要求该产品版本存在已发布契约。</p>
      <div class="row">
        <select v-model.number="sel.productId" aria-label="产品" :disabled="Boolean(busy || pendingOperation)" @change="onProductChange">
          <option value="">选择产品</option>
          <option v-for="p in products" :key="p.id" :value="p.id">{{ p.name }}</option>
        </select>
        <select v-model.number="sel.versionId" style="min-width: 160px" aria-label="产品版本" :disabled="!versions.length || Boolean(busy || pendingOperation)" @change="onVersionChange">
          <option value="">选择版本</option>
          <option v-for="v in versions" :key="v.id" :value="v.id">{{ v.version }}</option>
        </select>
        <select v-model.number="sel.artifactId" aria-label="软件制品" :disabled="!sel.versionId || artifactLoading || Boolean(busy || pendingOperation)"
          @change="onArtifactChange">
          <option value="">选择制品</option>
          <option v-for="a in versionArtifacts" :key="a.id" :value="a.id">{{ a.name }} · {{ a.kind }} · {{ architectureHint(a) }}</option>
        </select>
        <select v-model.number="sel.recipeId" aria-label="部署配方" :disabled="!sel.versionId || Boolean(busy || pendingOperation)" @change="clearDerived()">
          <option value="">选择部署配方（部署模式）</option>
          <option v-for="r in applicableRecipes" :key="r.id" :value="r.id">{{ r.name }} · {{ r.mode }} · v{{ r.version }}</option>
        </select>
      </div>
      <form v-if="sel.versionId" class="row" @submit.prevent="searchArtifacts">
        <input v-model="artifactFilters.input" aria-label="查找软件制品" placeholder="制品名称或编号" maxlength="160" />
        <button :disabled="artifactLoading">搜索制品</button>
        <span class="muted" aria-live="polite">{{ artifactLoading ? '正在搜索' : `共 ${artifactFilters.total} 个版本制品` }}</span>
        <template v-if="artifactFilters.total > artifactFilters.size">
          <button type="button" :disabled="artifactLoading || artifactFilters.page === 1" @click="loadVersionArtifacts(artifactFilters.page - 1)">上一页制品</button>
          <button type="button" :disabled="artifactLoading || artifactFilters.page * artifactFilters.size >= artifactFilters.total" @click="loadVersionArtifacts(artifactFilters.page + 1)">下一页制品</button>
        </template>
      </form>
      <p v-if="targetArch" class="muted">客户目标架构 {{ targetArch }}<template v-if="selectedArtifact"> · 制品架构 {{ architectureHint(selectedArtifact) }}</template></p>
      <p v-if="sel.versionId && !artifactLoading && !artifactFilters.total && !artifactFilters.q" class="muted">此版本还没有已登记制品。</p>
      <div class="row" style="margin-top: 8px">
        <span class="muted">已发布契约</span>
        <select v-model.number="sel.contractId" aria-label="已发布契约" :disabled="Boolean(busy || pendingOperation)" @change="clearDerived()">
          <option value="">选择已发布契约</option>
          <option v-for="c in publishedContracts" :key="c.id" :value="c.id">契约 v{{ c.version }} · {{ (c.content_sha256 || '').slice(0, 12) }}</option>
        </select>
        <button :disabled="!step2Ready" @click="go(3)">下一步：兼容性预检</button>
      </div>
      <p v-if="sel.versionId && !publishedContracts.length" style="color: var(--warn)">
        该版本没有已发布契约，无法执行兼容性预检；请先在“产品与制品”创建并发布契约。
      </p>
      <p v-if="sel.versionId && !publishedRecipes.length" class="muted">该版本暂无已发布配方。</p>
      <p v-else-if="selectedArtifact && !applicableRecipes.length" class="muted">没有与此制品部署方式匹配的已发布配方。</p>
    </div>

    <div v-if="activeStep === 3" class="card">
      <h3>3. 静态兼容性预检</h3>
      <p class="muted">根据客户快照和已发布契约执行 L1 静态预检。</p>
      <div class="row">
        <button :class="{ primary: !compatRun }" :disabled="!sel.snapshotId || !sel.versionId || !sel.contractId || !!busy" @click="runCompatibility">
          执行兼容性预检
        </button>
        <span class="muted" v-if="compatRun">分析 #{{ compatRun.id }} · 引擎 {{ compatRun.engine_version }} · {{ formatTime(compatRun.created_at, { includeSeconds: true }) }}</span>
      </div>
      <CompatibilityPrecheck v-if="compatRun" :run="compatRun">
        <button class="primary" :disabled="compatRun.summary.conclusion === 'BLOCKED' || !!busy" @click="go(4)">下一步：生成复现计划</button>
      </CompatibilityPrecheck>
      <p v-else class="muted">尚未执行预检。</p>
    </div>

    <div v-if="activeStep === 4" class="card">
      <h3>4. 复现计划与确认</h3>
      <div class="row">
        <button class="primary" :disabled="!compatRun || !!busy" @click="makePlan">生成复现计划</button>
        <span v-if="plan" class="row">计划 #{{ plan.id }} <StatusBadge :status="plan.state" /></span>
      </div>
      <div v-if="plan">
        <h4>目标环境差异</h4>
        <div style="overflow-x: auto">
          <table>
            <tr><th>项</th><th>目标</th><th>说明</th></tr>
            <tr><td>验证路由</td><td>{{ plan.route }}</td><td class="muted">{{ (plan.plan || {}).route_reason }}</td></tr>
            <tr><td>虚拟化后端</td><td>{{ (plan.plan || {}).backend || '未确定' }}</td><td class="muted">同架构优先 KVM，跨架构仅能 TCG 功能验证</td></tr>
            <tr><td>目标架构</td><td>{{ (plan.plan || {}).target_arch }}</td><td class="muted">来自客户快照 cpu.arch 实测</td></tr>
            <tr>
              <td>目标操作系统</td>
              <td>{{ (((plan.plan || {}).target_os || {}).id) }} {{ (((plan.plan || {}).target_os || {}).version_id) }}</td>
              <td class="muted">目标内核 <code>{{ plan.plan?.target_os?.kernel_release || '未采集' }}</code></td>
            </tr>
            <tr>
              <td>系统镜像</td>
              <td>{{ ((plan.plan || {}).image || {}).name || '无可用镜像' }}</td>
              <td class="muted">
                <template v-if="(plan.plan || {}).image">
                  架构 {{ ((plan.plan || {}).image).arch }} · 已登记验证 {{ ((plan.plan || {}).image).verified ? '是' : '否' }} ·
                  节点已登记 {{ ((plan.plan || {}).image).registered_on_node === null ? '未上报' : (((plan.plan || {}).image).registered_on_node ? '是' : '否') }}
                </template>
              </td>
            </tr>
            <tr v-if="plan.plan?.image?.match">
              <td>镜像匹配</td>
              <td>{{ { EXACT: '系统和内核实测匹配', APPROXIMATE: '内核有差异', MISMATCH: '系统不匹配', UNVERIFIED: '精确性待复核' }[plan.plan.image.match.grade] }}</td>
              <td class="muted">
                实测 {{ plan.plan.image.match.measured.id || '未知' }} {{ plan.plan.image.match.measured.version_id }} ·
                <code>{{ plan.plan.image.match.measured.kernel_release || '内核未知' }}</code>
                <template v-if="plan.plan.image.match.verified_node_id"> · 节点 #{{ plan.plan.image.match.verified_node_id }}</template>
              </td>
            </tr>
            <tr>
              <td>CPU 基线</td>
              <td>{{ (((plan.plan || {}).cpu || {}).baseline_required) || '未识别' }} → {{ (((plan.plan || {}).cpu || {}).baseline_selected) || '未选择' }}</td>
              <td class="muted">{{ (((plan.plan || {}).cpu || {}).baseline_reason) }}（exact={{ (((plan.plan || {}).cpu || {}).baseline_exact) }}）</td>
            </tr>
            <tr>
              <td>资源容量</td>
              <td>在线节点 {{ (((plan.plan || {}).capacity || {}).online_nodes) }} · 最大域数 {{ (((plan.plan || {}).capacity || {}).max_domains) }}</td>
              <td class="muted">节点能力同步时间 {{ plan.plan?.capacity?.capabilities_synced_at ? formatTime(plan.plan.capacity.capabilities_synced_at, { includeSeconds: true }) : '未同步' }}</td>
            </tr>
          </table>
        </div>

        <h4 v-if="plan.plan?.deviations?.length">偏离项</h4>
        <div v-if="plan.plan?.deviations?.length" style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>等级</th><th>说明</th></tr>
            <tr v-for="(d, idx) in (plan.plan || {}).deviations" :key="idx">
              <td>{{ d.id }}</td>
              <td><span class="badge" :class="d.severity === 'blocker' ? 'BLOCKED' : 'DEGRADED'">{{ d.severity }}</span></td>
              <td class="muted">{{ d.message }}</td>
            </tr>
          </table>
        </div>
        <div v-if="plan.plan?.blocking_reasons?.length" class="surface">
          <h4>阻断原因</h4>
          <ul class="evidence-list">
            <li v-for="reason in plan.plan.blocking_reasons" :key="reason">{{ reason }}</li>
          </ul>
        </div>

        <h4 v-if="plan.items?.length">不可复现与待确认项</h4>
        <div v-if="plan.items?.length" style="overflow-x: auto">
          <table>
            <tr><th>规则</th><th>结论</th><th>保真度</th><th>目标值</th><th>实际值</th><th>不可复现说明</th></tr>
            <tr v-for="item in plan.items" :key="item.rule_id">
              <td>{{ item.rule_id }}<br /><span class="muted">{{ item.title }}</span></td>
              <td><span class="badge" :class="item.result">{{ item.result }}</span></td>
              <td>{{ item.fidelity }}</td>
              <td class="muted">{{ item.target_value }}</td>
              <td class="muted">{{ item.actual }}</td>
              <td class="muted">{{ item.not_reproducible || '—' }}</td>
            </tr>
          </table>
        </div>

        <h4>节点与 Guest 系统配置</h4>
        <dl class="resource-strip">
          <div><dt>选定节点</dt><dd>{{ plan.plan?.selected_node_id ? '#' + plan.plan.selected_node_id : '未选定' }}</dd></div>
          <div><dt>允许执行的节点</dt><dd>{{ plan.plan?.compatible_node_ids?.map(id => '#' + id).join(', ') || '无满足记录' }}</dd></div>
          <div><dt>目标时区</dt><dd>{{ plan.plan?.environment_spec?.system_profile?.timezone || '未请求' }}</dd></div>
          <div><dt>vm.swappiness</dt><dd>{{ plan.plan?.environment_spec?.system_profile?.vm_swappiness ?? '未请求' }}</dd></div>
        </dl>
        <ReproductionControls :plan="plan" :busy="Boolean(busy || pendingOperation)" :editable="canConfirmPlan" @revise="revisePlan" />
        <h4>确认计划</h4>
        <div v-if="plan.state !== 'CONFIRMED' && canConfirmPlan">
          <p class="muted">存在阻断原因或受控参数调整时，请填写确认说明。</p>
          <div class="row">
            <input v-model="confirmNote" aria-label="确认说明" placeholder="确认说明" style="flex: 1 1 14rem; min-width: 0" />
            <button class="primary" :disabled="!!busy" @click="confirmPlan">确认计划</button>
          </div>
        </div>
        <div v-else-if="plan.state === 'CONFIRMED'">
          <p>已确认 · {{ plan.confirmed_at }}</p>
          <p class="muted">确认说明：{{ plan.confirm_note || '（未填写）' }}</p>
          <button @click="go(5)">下一步：创建沙箱</button>
        </div>
        <p v-else class="muted">等待项目工程师确认计划。</p>
      </div>
      <p v-else class="muted">尚未生成复现计划。</p>
    </div>

    <div v-if="activeStep === 5" class="card">
      <h3>5. 创建沙箱并查看复现门禁</h3>
      <p class="muted">沙箱创建会绑定已确认的复现计划，并在 Guest 内运行同一采集器做实测对比。</p>
      <div class="row">
        <select v-model.number="sel.templateId" aria-label="沙箱模板" :disabled="Boolean(busy || pendingOperation || sandbox)" @change="clearDerived('sandbox')" style="min-width: 320px">
          <option value="">选择环境模板</option>
          <option v-for="t in compatibleTemplates" :key="t.id" :value="t.id">{{ t.name }} · {{ t.backend }} · {{ t.vcpu }}c/{{ t.memory_mb }}MiB/{{ t.disk_gb }}GiB · {{ t.cpu_model || '自动基线' }}</option>
        </select>
        <input v-model="sel.sandboxName" :disabled="Boolean(busy || pendingOperation || sandbox)" placeholder="沙箱名称（可选）" />
        <input v-model.number="sel.ttlHours" :disabled="Boolean(busy || pendingOperation || sandbox)" type="number" min="1" max="720" style="width: 90px" />
        <span class="muted">TTL（小时）</span>
        <button v-if="!sandbox" class="primary" :disabled="!!busy || !plan || plan.state !== 'CONFIRMED'" @click="createSandbox">创建沙箱</button>
      </div>
      <p v-if="templateImage && !templateImage.verified" style="color: var(--fail)">
        该模板镜像 {{ templateImage.name }} 尚未实测验证，后端会拒绝创建；请先在“系统管理 → 系统镜像”完成实机验证。
      </p>
      <details v-if="selectedTemplate?.init?.offline_packages">
        <summary>{{ selectedTemplate.init.offline_packages.rocky_release ? 'Rocky Linux ' + selectedTemplate.init.offline_packages.rocky_release : 'Ubuntu ' + selectedTemplate.init.offline_packages.ubuntu_release }} 离线依赖</summary>
        <ul>
          <li v-for="item in selectedTemplate.init.offline_packages.packages" :key="item.artifact_id">
            项目制品 #{{ item.artifact_id }} · {{ item.license }} · <code>{{ item.sha256 }}</code>
          </li>
        </ul>
      </details>
      <div v-if="sandbox">
        <p style="margin-top: 12px">
          沙箱 #{{ sandbox.id }} · 状态 <span class="badge" :class="sandbox.state">{{ sandbox.state }}</span>
          · 复现门禁 <span class="badge" :class="sandbox.repro_status">{{ sandbox.repro_status }}</span>
          · 后端 {{ sandbox.backend }} · SSH relay {{ sandbox.ssh_port }}
        </p>
        <p class="muted">{{ REPRO_HINT[sandbox.repro_status] }}</p>
        <div v-if="repro">
          <p class="muted" v-if="repro.reason">{{ repro.reason }}</p>
          <div class="row">
            <span class="badge BLOCKED" v-if="(repro.blocked_facts || []).length">阻断事实：{{ (repro.blocked_facts || []).join(', ') }}</span>
            <span class="badge DEGRADED" v-if="(repro.degraded_facts || []).length">差异事实：{{ (repro.degraded_facts || []).join(', ') }}</span>
            <span class="badge INCOMPLETE" v-if="(repro.unverified_facts || []).length">未验证事实：{{ (repro.unverified_facts || []).join(', ') }}</span>
          </div>
          <div v-if="(repro.differences || []).length" style="overflow-x: auto; margin-top: 8px">
            <table>
              <tr><th>事实</th><th>保真度</th><th>目标</th><th>Guest</th><th>结论</th><th>原因</th></tr>
              <tr v-for="(d, idx) in repro.differences" :key="idx">
                <td>{{ d.fact_key }}</td>
                <td>{{ d.fidelity }}</td>
                <td class="muted">{{ d.target }} <span class="muted">({{ d.target_status }})</span></td>
                <td class="muted">{{ d.guest }} <span class="muted">({{ d.guest_status }})</span></td>
                <td><span class="badge" :class="d.status === 'DIFFERENT' ? 'FAIL' : d.status">{{ d.status }}</span></td>
                <td class="muted">{{ d.reason }}</td>
              </tr>
            </table>
          </div>
        </div>
        <button :disabled="sandbox.state !== 'RUNNING'" style="margin-top: 8px" @click="go(6)">下一步：执行部署</button>
      </div>
      <p v-else class="muted">尚未创建沙箱。</p>
    </div>

    <div v-if="activeStep === 6" class="card">
      <h3>6. 执行部署</h3>
      <p class="muted">部署按配方在实际 Guest 内执行。步骤结束后可查看其脱敏输出。</p>
      <div v-if="sandbox" class="row">
        <span>沙箱 #{{ sandbox.id }}</span><StatusBadge :status="sandbox.state" /><StatusBadge :status="sandbox.repro_status" />
      </div>
      <div v-if="!deployRun && sandbox" class="deployment-mode">
        <p v-if="sandbox.state !== 'RUNNING'" class="muted">沙箱运行后可提交部署。</p>
        <template v-else-if="formalBlockers.length">
          <section class="surface" aria-labelledby="formal-blockers-title">
            <header class="section-heading"><h4 id="formal-blockers-title">正式部署受限</h4></header>
            <ul class="evidence-list">
              <li v-for="reason in formalBlockers" :key="reason.message">{{ reason.message }}
                <button v-if="reason.step" type="button" class="text-button" @click="go(reason.step)">{{ reason.action }}</button>
              </li>
            </ul>
          </section>
          <button v-if="canDeploy" type="button" :disabled="Boolean(busy || pendingOperation)" @click="createDeployment(true)">仅运行诊断</button>
        </template>
        <template v-else>
          <p v-if="sandbox.repro_status === 'DEGRADED'" class="muted">已记录复现差异。正式部署开始前会再次核对 Guest，报告将保留差异证据。</p>
          <button v-if="canDeploy" type="button" class="primary" :disabled="Boolean(busy || pendingOperation)" @click="createDeployment(false)">执行部署</button>
        </template>
        <p v-if="!canDeploy" class="muted">当前账号没有本次部署权限。</p>
      </div>
      <div v-if="deployRun">
        <p style="margin-top: 12px">
          部署运行 #{{ deployRun.id }} · 模式 {{ deployRun.mode }} · 状态 <span class="badge" :class="deployRun.state">{{ deployRun.state }}</span>
          · 漂移 <span class="badge" :class="(deployRun.drift || {}).status">{{ (deployRun.drift || {}).status }}</span>
        </p>
        <p v-if="deployRun.result && deployRun.result.diagnostic_mode" style="color: var(--warn)">本次为诊断模式运行</p>
        <DeploymentSteps :project-id="projectId" :run="deployRun"
          :can-inspect-recovery="['delivery', 'engineer', 'admin'].includes(user?.role) && ['delivery', 'engineer', 'admin'].includes(projectRole)" />
        <button style="margin-top: 8px" :disabled="!!busy || !!pendingOperation" @click="go(7)">下一步：查看自动检查</button>
      </div>
      <p v-else class="muted">尚未执行部署。</p>
    </div>

    <div v-if="activeStep === 7" class="card">
      <h3>7. 自动检查结果</h3>
      <div class="row">
        <button :disabled="!!busy || !deployRun || deployRun.sandbox_state !== 'RUNNING'" @click="rerunChecks">重新执行检查</button>
        <span v-if="deployRun && deployRun.sandbox_state !== 'RUNNING'" class="muted">自动检查需要运行中的沙箱。</span>
      </div>
      <div v-if="deployRun">
        <DeploymentChecks :run="deployRun" />
        <h4>漂移明细</h4>
        <DeploymentDrift :drift="deployRun.drift" />
        <button @click="go(8)">下一步：人工验收</button>
      </div>
      <p v-else class="muted">部署结束后可查看自动检查。</p>
    </div>

    <div v-if="activeStep === 8" class="card">
      <h3>8. 人工验收</h3>
      <AcceptancePanel :project-id="projectId" :run="deployRun"
        :editable="['delivery', 'engineer', 'admin'].includes(user?.role) && ['delivery', 'engineer', 'admin'].includes(projectRole)"
        @updated="reloadDeployRun" />
      <button style="margin-top: 8px" @click="go(9)">下一步：生成报告</button>
    </div>

    <div v-if="activeStep === 9" class="card">
      <h3>9. 生成报告</h3>
      <div class="row">
        <button class="primary" :disabled="!!busy || !deployRun" @click="makeReport">生成报告</button>
        <button v-if="reportInfo" @click="openReport">打开报告</button>
        <RouterLink v-if="reportInfo" :to="{ name: 'reports', params: { projectId }, query: { report: reportInfo.report_id } }">打开报告详情</RouterLink>
      </div>
      <div v-if="reportInfo" style="margin-top: 8px">
        <p>报告 #{{ reportInfo.report_id }} · v{{ reportInfo.version }} · 结论 <span class="badge" :class="reportInfo.verdict">{{ reportInfo.verdict }}</span></p>
        <p class="muted">SHA-256：{{ reportInfo.sha256 }}</p>
        <p class="muted" v-if="reportInfo.path">存储路径：{{ reportInfo.path }}</p>
      </div>
      <p v-else class="muted">尚未生成报告。</p>
    </div>
      </div>
      <aside class="surface task-context" aria-label="任务关联对象">
        <header class="section-heading"><h2>关联对象</h2></header>
        <dl>
          <div><dt>环境快照</dt><dd v-if="snapshotDetail"><RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: snapshotDetail.id } }">#{{ snapshotDetail.id }}</RouterLink></dd><dd v-else>未选择</dd></div>
          <div><dt>制品</dt><dd>{{ sel.artifactId ? '#' + sel.artifactId : '未绑定' }}</dd></div>
          <div><dt>契约</dt><dd>{{ sel.contractId ? '#' + sel.contractId : '未绑定' }}</dd></div>
          <div><dt>配方</dt><dd>{{ sel.recipeId ? '#' + sel.recipeId : '未绑定' }}</dd></div>
          <div><dt>复现计划</dt><dd>{{ plan ? '#' + plan.id : '待生成' }}</dd></div>
          <div><dt>沙箱</dt><dd v-if="sandbox"><RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: sandbox.id } }">#{{ sandbox.id }}</RouterLink></dd><dd v-else>待创建</dd></div>
          <div v-if="sandbox"><dt>复现状态</dt><dd><StatusBadge :status="sandbox.repro_status" /></dd></div>
          <div v-if="attempt"><dt>当前尝试</dt><dd>v{{ attempt.revision }}</dd></div>
          <div v-if="reportInfo"><dt>报告</dt><dd><RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: reportInfo.report_id } }">#{{ reportInfo.report_id }}</RouterLink></dd></div>
        </dl>
        <details v-if="task?.attempts.length" class="validation-history" :open="Boolean(route.query.attempt)">
          <summary>尝试历史（{{ task.attempts.length }}）</summary>
          <ul><li v-for="row in task.attempts" :key="row.id" :aria-current="Number(route.query.attempt) === row.id ? 'true' : undefined">
            <RouterLink :to="{ name: 'validation-attempt-detail', params: { projectId, taskId, attemptId: row.id } }">v{{ row.revision }} · {{ row.binding.version_name }}</RouterLink>
            <RouterLink v-if="row.deployment_run_id" :to="{ name: 'deployment-detail', params: { projectId, runId: row.deployment_run_id } }">部署 #{{ row.deployment_run_id }}</RouterLink>
            <RouterLink v-if="row.report_id" :to="{ name: 'reports', params: { projectId }, query: { report: row.report_id } }">报告 #{{ row.report_id }}</RouterLink>
          </li></ul>
        </details>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.deployment-mode { display: grid; gap: var(--space-3); margin-block: var(--space-3); }
.deployment-mode > button { justify-self: start; }
.deployment-mode .evidence-list .text-button { margin-inline-start: var(--space-2); }
</style>

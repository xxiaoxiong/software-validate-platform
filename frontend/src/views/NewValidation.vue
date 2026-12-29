<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Check, Copy, Info } from '@lucide/vue'
import { api, newRequestKey } from '../api'
import { validationContext } from '../app/validation-context'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import DiagnosticId from '../components/ui/DiagnosticId.vue'
import EnvTargetStep from '../features/validation/EnvTargetStep.vue'
import DeliveryStep from '../features/validation/DeliveryStep.vue'
import DeployConfirmStep from '../features/validation/DeployConfirmStep.vue'
import {
  buildOrchestrateBody, computeDraftDiff, defaultDraftShape, runSingleConfirmFlow,
  type DraftShape,
} from '../features/validation/flowHelpers'
import { preflightIsFresh } from '../features/validation/preflightModel'

const props = defineProps<{ projectId: number; user?: { id: number; role: string }; projectRole?: string }>()
const route = useRoute()
const router = useRouter()

const roleAllowed = (role?: string) => ['admin', 'engineer', 'delivery'].includes(role || '')
const canDraft = computed(() => roleAllowed(props.user?.role) && roleAllowed(props.projectRole || props.user?.role))
const canConfirmRole = computed(() => ['admin', 'engineer'].includes(props.user?.role || '') && ['admin', 'engineer'].includes(props.projectRole || props.user?.role || ''))

const task = ref<Record<string, unknown> | null>(null)
const titleInput = ref('')
const draft = reactive<DraftShape>(defaultDraftShape())
const draftRevision = ref(0)
const ready = ref(false)
const initializing = ref(true)
const initError = ref('')
const initRequestId = ref('')

const currentStep = ref<number>(1)
const saveState = ref<'idle' | 'dirty' | 'saving' | 'saved' | 'error' | 'conflict'>('idle')
const saveError = ref('')
const saveRequestId = ref('')
const lastSavedAt = ref('')

// STALE_DRAFT 冲突恢复（B14）：保存冲突对象、远端草稿与差异
const conflictRemote = ref<Record<string, unknown> | null>(null)
const conflictRemoteRevision = ref(0)
const showConflictDetails = ref(false)

const preflight = ref<Record<string, unknown> | null>(null)
const preflightBusy = ref(false)
const preflightStale = ref(false)
const preflightError = ref('')
const preflightRequestId = ref('')
let preflightSeq = 0
let preflightTimer: ReturnType<typeof setTimeout> | null = null
let preflightTriggeredDraftSig = ''

const confirmNote = ref('')
const acknowledgeRisks = ref(false)
const starting = ref(false)
const startError = ref('')
const startRequestId = ref('')

// 确认幂等键：同一草稿修订 + 同一次提交意图复用同一 key，双击/重试/刷新后服务端幂等去重
const confirmKeys = new Map<string, string>()
function confirmRequestKey(): string {
  const k = `${props.projectId}:${task.value?.id}:${draftRevision.value}`
  if (!confirmKeys.has(k)) confirmKeys.set(k, newRequestKey('cfm'))
  return confirmKeys.get(k)!
}

const bundleFiles = ref<Array<Record<string, unknown>>>([])
const recipesList = ref<Array<Record<string, unknown>>>([])
const recipeBusy = ref(false)
const bundleDetail = ref<Record<string, unknown> | null>(null)

const saveText = computed(() => {
  const map = {
    idle: '草稿未修改', dirty: '有未保存修改', saving: '正在自动保存…',
    saved: `已保存（草稿修订 ${draftRevision.value}）`, error: '保存失败', conflict: '草稿版本冲突（需选择处理）',
  }
  return map[saveState.value]
})

const stepStates = computed(() => [
  { n: 1, label: '目标环境', done: Boolean(draft.snapshot_id || draft.diagnostic), hint: draft.diagnostic ? '诊断模式' : (draft.snapshot_id ? `快照 #${draft.snapshot_id}` : '未选择') },
  { n: 2, label: '软件交付', done: Boolean(draft.bundle_id), hint: draft.bundle_id ? `交付 #${draft.bundle_id}` : '未选择' },
  { n: 3, label: '部署与验证（预检与确认）', done: Boolean(preflight.value?.ready && !preflightStale.value), hint: preflight.value ? (preflight.value.ready && !preflightStale.value ? '预检就绪' : '待处理预检项') : '未预检' },
])

const envLabel = computed(() => {
  if (draft.diagnostic) return '诊断模式（无客户画像）'
  const env = preflight.value?.environment as { os?: string; os_version?: string; arch?: string; snapshot_id?: number } | undefined
  if (env?.os || env?.snapshot_id) return `${env.os || 'OS'} ${env.os_version || ''} · ${env.arch || ''}（快照 #${env.snapshot_id || draft.snapshot_id}）`.trim()
  return draft.snapshot_id ? `客户快照 #${draft.snapshot_id}` : ''
})
const productLabel = computed(() => {
  if (bundleDetail.value) return `${bundleDetail.value.product_name || bundleDetail.value.name || ''} ${bundleDetail.value.version_name || ''}`.trim()
  return ''
})
const unacknowledgedRiskCount = computed(() => {
  const pf = preflight.value
  if (!pf) return 0
  const g = pf.groups as { risks?: unknown[] } | undefined
  const risks = Array.isArray(g?.risks) ? g!.risks.length : 0
  const checks = Array.isArray(pf.checks) ? (pf.checks as Array<{ status?: string }>).filter(c => c.status === 'needs_review').length : 0
  return Math.max(risks, risks ? risks : checks)
})

let saveTimer: ReturnType<typeof setTimeout> | null = null
let draining = false
let activeSave: Promise<void> | null = null
let dirtyAgain = false
let suppressWatch = false
let restoringDraft = false

function snapshotDraft(): DraftShape {
  return JSON.parse(JSON.stringify(draft)) as DraftShape
}

function replaceDraft(next: Record<string, unknown>, title?: string) {
  suppressWatch = true
  const base = defaultDraftShape()
  const merged = { ...base, ...(next || {}) }
  for (const k of Object.keys(draft)) {
    if (!(k in merged)) delete draft[k]
  }
  Object.assign(draft, merged)
  if (title !== undefined) titleInput.value = title || ''
  queueMicrotask(() => { suppressWatch = false })
}

function scheduleSave() {
  if (!ready.value || suppressWatch || restoringDraft) return
  saveState.value = 'dirty'
  invalidatePreflight()
  if (saveTimer !== null) { clearTimeout(saveTimer); saveTimer = null }
  saveTimer = setTimeout(() => { void forceSave() }, 1000)
}

function invalidatePreflight() {
  preflightStale.value = true
  if (currentStep.value === 3 && ready.value) scheduleAutoPreflight()
}

function scheduleAutoPreflight() {
  if (preflightTimer !== null) { clearTimeout(preflightTimer); preflightTimer = null }
  preflightTimer = setTimeout(() => { void runPreflightInternal(true) }, 1100)
}

async function forceSave(forceRebase = false): Promise<boolean> {
  if (!task.value || !ready.value) return true
  if (saveTimer !== null) { clearTimeout(saveTimer); saveTimer = null }
  dirtyAgain = true
  if (draining && !forceRebase) {
    await activeSave
    return saveState.value === 'saved'
  }
  draining = true
  const job = (async () => {
    try {
      while (dirtyAgain) {
        dirtyAgain = false
        const attemptRev = draftRevision.value
        saveState.value = 'saving'
        saveError.value = ''
        saveRequestId.value = ''
        const payload = snapshotDraft()
        try {
          const result = await api.patchDraft(props.projectId, Number(task.value!.id), {
            draft_revision: attemptRev, draft: payload, title: titleInput.value || String(task.value!.title || '') || undefined,
          })
          if (draftRevision.value === attemptRev) {
            draftRevision.value = Number(result.draft_revision || attemptRev + 1)
            task.value = { ...task.value, ...result }
            lastSavedAt.value = result.draft_updated_at || new Date().toISOString()
            saveState.value = 'saved'
            preflightRequestId.value = ''
          }
        } catch (failure: unknown) {
          const e = failure as { code?: string; message?: string; status?: number; requestId?: string; details?: { draft_revision?: number } }
          if (e?.code === 'STALE_DRAFT' || e?.status === 409) {
            saveState.value = 'conflict'
            saveError.value = e.message || '草稿已被其他页面更新'
            saveRequestId.value = e.requestId || ''
            dirtyAgain = false
            await loadConflictRemote()
            return
          }
          saveError.value = e?.message || '草稿自动保存失败'
          saveRequestId.value = e?.requestId || ''
          saveState.value = 'error'
          dirtyAgain = false
          return
        }
      }
    } finally {
      draining = false
      activeSave = null
    }
  })()
  activeSave = job
  await job
  return saveState.value === 'saved'
}

async function loadConflictRemote() {
  if (!task.value) return
  try {
    const fresh = await api.validationTask(props.projectId, Number(task.value.id))
    conflictRemote.value = (fresh?.draft || {}) as Record<string, unknown>
    conflictRemoteRevision.value = Number(fresh?.draft_revision || draftRevision.value)
  } catch {
    conflictRemote.value = null
  }
}

const conflictDiff = computed(() => conflictRemote.value ? computeDraftDiff(snapshotDraft() as unknown as Record<string, unknown>, conflictRemote.value) : [])
const changedConflictDiff = computed(() => conflictDiff.value.filter(r => r.changed))

async function resolveConflictReloadRemote() {
  if (!task.value) return
  const fresh = await api.validationTask(props.projectId, Number(task.value.id))
  replaceDraft(fresh.draft || {}, fresh.title || titleInput.value)
  draftRevision.value = Number(fresh.draft_revision || 0)
  saveState.value = 'saved'
  saveError.value = ''
  conflictRemote.value = null
  await loadBundleDetail(draft.bundle_id)
  await runPreflightInternal(true)
}

async function resolveConflictKeepLocal() {
  if (!task.value || !conflictRemoteRevision.value) return
  // 用户明确选择保留本地修改：将乐观锁基准推进到服务端最新修订后再保存，绝不静默覆盖
  draftRevision.value = conflictRemoteRevision.value
  conflictRemote.value = null
  saveState.value = 'dirty'
  await forceSave(true)
}

async function loadBundleDetail(bundleId: number | null) {
  bundleDetail.value = null
  bundleFiles.value = []
  if (!bundleId) return
  try {
    const detail = await api.bundle(props.projectId, bundleId)
    bundleDetail.value = detail
    bundleFiles.value = Array.isArray(detail?.files) ? detail.files : []
    if (detail?.product_version_id) void loadRecipes(Number(detail.product_version_id))
  } catch {
    bundleFiles.value = []
  }
}

async function loadRecipes(versionId: number | null) {
  recipesList.value = []
  if (!versionId) return
  recipeBusy.value = true
  try {
    recipesList.value = await api.recipes(props.projectId, versionId)
  } catch { recipesList.value = [] } finally { recipeBusy.value = false }
}

async function runPreflightInternal(silent = false): Promise<Record<string, unknown> | null> {
  if (!task.value || preflightBusy.value) {
    if (preflightBusy.value) return preflight.value
    return null
  }
  preflightBusy.value = true
  preflightError.value = ''
  preflightRequestId.value = ''
  const mySeq = ++preflightSeq
  try {
    const saved = await forceSave()
    if (!saved) {
      preflightError.value = saveState.value === 'conflict' ? '草稿版本冲突尚未解决，请先处理冲突再预检。' : (saveError.value || '草稿保存失败，无法预检')
      return null
    }
    const revAtRequest = draftRevision.value
    const result = await api.preflight(props.projectId, Number(task.value.id), { draft_revision: revAtRequest })
    // 若请求期间草稿又被编辑，丢弃过期结果并标 stale 触发重检
    if (mySeq !== preflightSeq || draftRevision.value !== revAtRequest) {
      preflightStale.value = true
      return null
    }
    preflight.value = result
    preflightStale.value = false
    preflightTriggeredDraftSig = JSON.stringify(snapshotDraft())
    if (!draft.template_id && result?.estimate?.selected_template_id) {
      suppressWatch = true
      draft.template_id = result.estimate.selected_template_id
      queueMicrotask(() => { suppressWatch = false })
    }
    applyBundleHints()
    return result
  } catch (failure: unknown) {
    const e = failure as { message?: string; code?: string; requestId?: string }
    preflightError.value = e?.message || '预检执行失败'
    preflightRequestId.value = e?.requestId || ''
    if (e?.code === 'STALE_DRAFT') await reloadLatestTask()
    return null
  } finally {
    preflightBusy.value = false
    void silent
  }
}

async function reloadLatestTask() {
  if (!task.value) return
  try {
    const fresh = await api.validationTask(props.projectId, Number(task.value.id))
    replaceDraft(fresh.draft || {}, fresh.title || titleInput.value)
    draftRevision.value = Number(fresh.draft_revision || 0)
    preflight.value = null
    preflightStale.value = true
  } catch {
    // 忽略单次刷新失败
  }
}

function applyBundleHints() {
  const files = bundleFiles.value
  if (!files.length) return
  if (draft.deploy_mode === 'docker_compose' && !draft.compose_file) {
    const c = files.find(f => f.role === 'compose' || /compose\.ya?ml$/i.test(String(f.logical_path || '')))
    if (c) draft.compose_file = String(c.logical_path || '')
  }
  if (draft.deploy_mode === 'script' && !draft.script_path) {
    const s = files.find(f => f.role === 'script' || /\.(sh|bash|py)$/i.test(String(f.logical_path || '')))
    if (s) draft.script_path = String(s.logical_path || '')
  }
}

async function selectBundle(bundleId: number | null) {
  if (draft.bundle_id === bundleId && bundleDetail.value) return
  draft.bundle_id = bundleId
  await loadBundleDetail(bundleId)
  applyBundleHints()
  scheduleSave()
}

function onRecipeSelected(recipeId: number | null) {
  draft.recipe_id = recipeId
  const recipe = recipesList.value.find(r => Number(r.id) === Number(recipeId))
  if (recipe) {
    const spec = (recipe.spec || {}) as Record<string, unknown>
    if (recipe.mode === 'docker') draft.deploy_mode = 'docker_compose'
    else if (recipe.mode === 'native') draft.deploy_mode = spec.install_strategy === 'script' ? 'script' : 'commands'
    if (!draft.compose_file && spec.compose_file) {
      const match = bundleFiles.value.find(f => String(f.logical_path).endsWith(String(spec.compose_file)))
      if (match) draft.compose_file = String(match.logical_path)
    }
    if (!draft.script_path && spec.script_path) {
      const match = bundleFiles.value.find(f => String(f.logical_path).endsWith(String(spec.script_path)))
      if (match) draft.script_path = String(match.logical_path)
    }
    if (!draft.service && spec.service) draft.service = String(spec.service)
  }
  scheduleSave()
  if (currentStep.value === 3) scheduleAutoPreflight()
}

async function init() {
  initializing.value = true
  initError.value = ''
  initRequestId.value = ''
  try {
    if (!canDraft.value) throw new Error('当前角色不可创建验证草稿，请联系项目管理员。')
    const queryTaskId = Number(route.query.task || route.query.task_id || 0)
    let current: Record<string, unknown> | null = null
    if (queryTaskId > 0) {
      const existingTask: Record<string, unknown> = await api.validationTask(props.projectId, queryTaskId)
      current = existingTask
      if (existingTask.current_attempt && !Object.keys((existingTask.draft || {}) as Record<string, unknown>).length) {
        await router.replace({ name: 'validation-workspace', params: { projectId: props.projectId, taskId: queryTaskId } })
        return
      }
    } else if (route.query.from) {
      const source = await api.validationTask(props.projectId, Number(route.query.from))
      const binding = (source.current_attempt?.binding || {}) as Record<string, unknown>
      const initial = defaultDraftShape()
      initial.snapshot_id = (binding.snapshot_id as number | null) || null
      initial.bundle_id = (binding.bundle_id as number | null) || null
      initial.deploy_mode = String(binding.deploy_mode || '')
      initial.entrypoints = Array.isArray(binding.endpoints) ? binding.endpoints.map(ep => {
        const e = ep as Record<string, unknown>
        return { name: String(e.name || '应用入口'), port: Number(e.port), protocol: String(e.protocol || 'http'), path: String(e.path || '/'), required: e.required !== false }
      }) : []
      initial.template_id = (binding.template_id as number | null) || null
      initial.recipe_id = (binding.recipe_id as number | null) || null
      initial.non_web = Boolean(binding.non_web || binding.endpoint_policy === 'none')
      initial.endpoint_policy = String(binding.endpoint_policy || (initial.non_web ? 'none' : 'required'))
      if (binding.recipe_id) {
        try {
          const recipe = await api.recipe(props.projectId, Number(binding.recipe_id))
          initial.compose_file = String(recipe.spec?.compose_file || '')
          initial.env_file = String(recipe.spec?.env_file || '')
          initial.compose_project_name = String(recipe.spec?.project_name || '')
        } catch { /* 历史配方不可读时由用户选择 */ }
      }
      current = await api.createValidationTask(props.projectId, {
        title: `复验：${source.title}`.slice(0, 160), request_key: newRequestKey('rvw'), mode: 'reverify', draft: initial,
      })
    } else {
      const context: { snapshot?: number | null; source_product?: number | null; source_version?: number | null } = validationContext(route.query)
      const initial = defaultDraftShape()
      if (context.snapshot) initial.snapshot_id = context.snapshot
      if (context.source_product && context.source_version) {
        try {
          const bundles = await api.bundles(props.projectId, { state: 'published' })
          const list = Array.isArray(bundles) ? bundles : (bundles?.items || [])
          const match = list.find((b: { product_version_id?: number }) => b.product_version_id === context.source_version)
          if (match) initial.bundle_id = match.id
        } catch { /* 忽略建议绑定失败 */ }
      }
      current = await api.createValidationTask(props.projectId, {
        title: '', request_key: newRequestKey('crt'), mode: 'standard', draft: initial,
      })
    }
    task.value = current
    titleInput.value = String(current?.title || '')
    replaceDraft((current?.draft || {}) as Record<string, unknown>, String(current?.title || ''))
    draftRevision.value = Number(current?.draft_revision || 0)
    if (current?.bundle_id || draft.bundle_id) {
      await loadBundleDetail(draft.bundle_id)
      applyBundleHints()
    }
    // 根据已有字段决定首次停留步骤（已有完整草稿恢复到第 3 步预检，否则第 1 步）
    currentStep.value = Number(route.query.step) || (draft.bundle_id && (draft.deploy_mode || draft.recipe_id) ? 3 : 1)
    ready.value = true
    await router.replace({ name: 'validation-new', params: { projectId: props.projectId }, query: { ...route.query, task: String(current!.id) } })
    restoringDraft = true
    queueMicrotask(() => { restoringDraft = false })
    if (currentStep.value === 3 || (draft.snapshot_id && draft.bundle_id)) {
      setTimeout(() => { void runPreflightInternal(true) }, 150)
    }
  } catch (failure: unknown) {
    const e = failure as { message?: string; requestId?: string }
    initError.value = e?.message || '无法初始化验证草稿'
    initRequestId.value = e?.requestId || ''
  } finally {
    initializing.value = false
  }
}

function goStep(n: number) {
  currentStep.value = n
  if (n === 3 && ready.value && (!preflight.value || preflightStale.value)) {
    const sig = JSON.stringify(snapshotDraft())
    if (sig !== preflightTriggeredDraftSig) scheduleAutoPreflight()
  }
}

async function onConfirmSubmit() {
  if (starting.value || !task.value) return
  starting.value = true
  startError.value = ''
  startRequestId.value = ''
  const bodyOptions = {
    draftRevision: draftRevision.value,
    requestKey: confirmRequestKey(),
    confirmNote: confirmNote.value,
    acknowledgeRisks: acknowledgeRisks.value,
    templateId: draft.template_id || null,
    nodeId: draft.node_id || null,
    ttlHours: draft.ttl_hours || 12,
    diagnostic: Boolean(draft.diagnostic),
  }
  try {
    const result = await runSingleConfirmFlow({
      isDirty: () => saveState.value === 'dirty' || saveState.value === 'saving',
      isPreflightFreshAndReady: () => Boolean(preflight.value?.ready && !preflightStale.value && preflightIsFresh(preflight.value, draftRevision.value)),
      saveDraft: () => forceSave(),
      runPreflight: () => runPreflightInternal(true),
      submitOrchestrate: async (ack, note) => {
        // 每次保存/preflight 后 draftRevision 可能变化：以最新已保存修订生成编排参数，但保持 requestKey 不变以便幂等
        bodyOptions.draftRevision = draftRevision.value
        bodyOptions.confirmNote = note
        bodyOptions.acknowledgeRisks = ack
        return api.orchestrate(props.projectId, Number(task.value!.id), buildOrchestrateBody(bodyOptions))
      },
      getSaveError: () => saveError.value,
    }, {
      acknowledgeRisks: acknowledgeRisks.value,
      confirmNote: confirmNote.value,
      hasUnacknowledgedRisks: unacknowledgedRiskCount.value > 0,
    })
    if (result.submitted) {
      await router.push({ name: 'validation-workspace', params: { projectId: props.projectId, taskId: Number(task.value.id) } })
    } else if (result.message) {
      startError.value = result.message
      if (result.stage === 'risk_ack') {
        document.querySelector('.risk-group')?.scrollIntoView({ behavior: 'auto', block: 'center' })
      }
    }
  } catch (failure: unknown) {
    const e = failure as { message?: string; requestId?: string; code?: string }
    startError.value = e?.message || '提交验证任务失败'
    startRequestId.value = e?.requestId || ''
    if (['STALE_DRAFT', 'NOT_READY'].includes(e?.code || '')) {
      await reloadLatestTask()
      await runPreflightInternal(true)
    }
  } finally {
    starting.value = false
  }
}

const linkCopied = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null
async function copyDraftLink() {
  const url = new URL(window.location.href)
  if (task.value?.id) url.searchParams.set('task', String(task.value.id))
  try { await navigator.clipboard.writeText(url.toString()) } catch { /* 忽略 */ }
  linkCopied.value = true
  if (copyTimer !== null) clearTimeout(copyTimer)
  copyTimer = setTimeout(() => { linkCopied.value = false; copyTimer = null }, 2000)
}

watch(draft, () => { scheduleSave() }, { deep: true })
watch(titleInput, () => {
  if (!ready.value || suppressWatch || restoringDraft) return
  saveState.value = 'dirty'
  if (saveTimer !== null) { clearTimeout(saveTimer); saveTimer = null }
  saveTimer = setTimeout(() => { void forceSave() }, 1000)
})

onMounted(() => { void init() })
onBeforeUnmount(() => {
  if (copyTimer !== null) { clearTimeout(copyTimer); copyTimer = null }
  if (saveTimer !== null) { clearTimeout(saveTimer); saveTimer = null }
  if (preflightTimer !== null) { clearTimeout(preflightTimer); preflightTimer = null }
  preflightSeq += 1
})
</script>

<template>
  <div class="nv-page v4-page-stack" data-testid="new-validation-page">
    <PageHeader title="新建部署验证" description="三步完成：选择客户环境 → 导入软件交付 → 确认部署验证。技术契约与清单由平台自动生成。">
      <template #actions>
        <RouterLink class="button" :to="{ name: 'dashboard', params: { projectId } }"><ArrowLeft :size="15" />返回工作台</RouterLink>
        <button v-if="task" type="button" class="small-btn" @click="copyDraftLink"><Copy :size="13" />{{ linkCopied ? '已复制草稿链接' : '复制草稿链接' }}</button>
        <StatusBadge class="save-badge" :data-state="saveState" :status="saveState === 'saved' ? 'SUCCEEDED' : (saveState === 'saving' ? 'RUNNING' : (saveState === 'dirty' ? 'PENDING' : 'FAILED'))" :label="saveState === 'saved' ? '草稿已持久化' : (saveState === 'saving' ? '正在保存草稿…' : (saveState === 'error' || saveState === 'conflict' ? '需处理保存状态' : '有未保存修改，将自动保存'))" />
      </template>
    </PageHeader>

    <StatePanel v-if="initializing" kind="loading" title="正在准备验证草稿" detail="正在读取或创建持久化草稿，刷新页面可凭链接恢复。" />
    <StatePanel v-else-if="initError" kind="error" title="无法进入验证流程" :detail="initError">
      <DiagnosticId v-if="initRequestId" :request-id="initRequestId" />
      <RouterLink class="button" :to="{ name: 'dashboard', params: { projectId } }">返回工作台</RouterLink>
    </StatePanel>

    <template v-else-if="task">
      <section class="v4-card stepper-card" aria-label="验证步骤导航">
        <div class="stepper">
          <button
            v-for="s in stepStates" :key="s.n" type="button" class="step-tab"
            :class="{ active: currentStep === s.n, done: s.done }"
            :aria-current="currentStep === s.n ? 'step' : undefined"
            :data-status="currentStep === s.n ? 'current' : (s.done ? 'done' : 'todo')"
            :data-testid="'step-tab-' + s.n" @click="goStep(s.n)"
          >
            <span class="step-num"><Check v-if="s.done && currentStep !== s.n" :size="14" aria-hidden="true" /><template v-else>{{ s.n }}</template></span>
            <span class="step-text"><strong>{{ s.label }}</strong><small>{{ s.hint }} · {{ currentStep === s.n ? '当前步骤' : (s.done ? '已完成' : '待完善（可直接前往）') }}</small></span>
          </button>
        </div>
        <p class="step-condition muted small" role="note" data-testid="step-next-condition">
          {{ currentStep === 1 ? '下一步条件：选择客户环境画像快照（或勾选诊断模式）。步骤可随时前往，提交前系统会复核真实阻塞项。'
            : currentStep === 2 ? '下一步条件：上传交付文件或选择已有交付集合。步骤可切换，已选文件与参数在返回时保留。'
            : '下一步条件：预检就绪且无阻断项；涉及风险时需显式勾选风险确认后提交。' }}
        </p>
        <div class="title-line">
          <label for="nv-title">验证名称</label>
          <input id="nv-title" v-model="titleInput" maxlength="160" placeholder="例如：客户 A · 资产系统 2.1 交付验证（可留空自动生成）" data-testid="task-title-input" />
          <span class="muted small">草稿 #{{ task.id }} · 修订 {{ draftRevision }} · 深链刷新自动恢复</span>
        </div>
      </section>

      <!-- STALE_DRAFT 冲突处理（B14） -->
      <section v-if="saveState === 'conflict' || saveState === 'error'" class="v4-card conflict-banner" :data-kind="saveState" role="alert" data-testid="draft-conflict-banner">
        <div class="conf-head">
          <strong>{{ saveState === 'conflict' ? '草稿已在其他标签页/同事处更新（乐观锁冲突）' : '自动保存失败' }}</strong>
          <DiagnosticId v-if="saveRequestId" :request-id="saveRequestId" />
        </div>
        <p>{{ saveError }}</p>
        <div v-if="saveState === 'conflict'" class="conf-actions">
          <button type="button" class="primary" @click="resolveConflictReloadRemote">放弃本地未保存修改，加载服务端最新版本</button>
          <button type="button" @click="resolveConflictKeepLocal">保留我的本地修改，基于服务端最新修订重新保存</button>
          <button type="button" class="text-button" @click="showConflictDetails = !showConflictDetails">{{ showConflictDetails ? '收起字段差异' : `查看字段差异（${changedConflictDiff.length} 处不同）` }}</button>
        </div>
        <div v-else class="conf-actions">
          <button type="button" @click="forceSave()">立即重试保存</button>
        </div>
        <div v-if="showConflictDetails && saveState === 'conflict'" class="diff-table data-table v4-local-scroll">
          <table>
            <thead><tr><th>草稿字段</th><th>本地值</th><th>服务端最新值</th></tr></thead>
            <tbody>
              <tr v-for="row in changedConflictDiff" :key="row.key"><td><code>{{ row.key }}</code></td><td><code>{{ row.local }}</code></td><td><code>{{ row.remote }}</code></td></tr>
            </tbody>
          </table>
          <p v-if="!changedConflictDiff.length" class="muted small">当前本地内容与远端草稿一致（仅修订号不同），可直接选择加载服务端版本。</p>
        </div>
      </section>

      <EnvTargetStep
        v-show="currentStep === 1"
        :project-id="projectId" :snapshot-id="draft.snapshot_id" :diagnostic="draft.diagnostic"
        :disabled="!canDraft" :preflight-env="(preflight?.environment as Record<string, unknown>) || null"
        @select="id => { draft.snapshot_id = id; if (id) draft.diagnostic = false }"
        @diagnostic="v => { draft.diagnostic = v }"
      />

      <DeliveryStep
        v-show="currentStep === 2"
        :project-id="projectId" :bundle-id="draft.bundle_id" :user-id="user?.id" :disabled="user?.role === 'viewer'"
        @select="selectBundle"
      />

      <div v-show="currentStep === 3">
        <p class="preflight-tip" role="note"><Info :size="14" aria-hidden="true" /> 本页会在草稿保存后自动执行预检；下方任何草稿修改都会立即使旧预检标为过期并触发新预检。</p>
        <DeployConfirmStep
          :draft="draft" :preflight="preflight" :preflight-busy="preflightBusy" :preflight-stale="preflightStale"
          :preflight-error="preflightError" :starting="starting" :start-error="startError"
          :confirm-note="confirmNote" :acknowledge-risks="acknowledgeRisks" :can-confirm-role="canConfirmRole"
          :recipes="recipesList" :recipe-busy="recipeBusy" :bundle-files="bundleFiles"
          :env-label="envLabel" :product-label="productLabel"
          @patch="partial => Object.assign(draft, partial)"
          @update:confirm-note="v => confirmNote = v"
          @update:acknowledge-risks="v => acknowledgeRisks = v"
          @run-preflight="runPreflightInternal(false)" @submit="onConfirmSubmit"
          @recipe-selected="onRecipeSelected" @go-step="goStep"
        />
      </div>

      <div class="step-footer v4-card">
        <button v-if="currentStep > 1" type="button" @click="goStep(currentStep - 1)">← 上一步</button>
        <span v-else class="muted small">第 1 步 · 目标环境准备</span>
        <div class="footer-right">
          <StatusBadge :status="saveState === 'saved' ? 'SUCCEEDED' : (saveState === 'saving' ? 'RUNNING' : (saveState === 'dirty' ? 'PENDING' : 'FAILED'))" :label="saveText" />
          <button v-if="currentStep < 3" type="button" class="primary" data-testid="next-step-btn" @click="goStep(currentStep + 1)">
            下一步：{{ stepStates[currentStep].label }} →
          </button>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.stepper-card { padding: 12px 14px; display: grid; gap: 12px; }
.stepper { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
@media (max-width: 860px) { .stepper { grid-template-columns: 1fr; } }
.step-tab { display: flex; align-items: center; gap: 10px; text-align: left; padding: 10px 12px; background: var(--panel-muted); border: 1px solid var(--line); border-radius: 6px; cursor: pointer; }
.step-tab.active { background: var(--brand-soft); border-color: var(--brand); box-shadow: inset 0 0 0 1px var(--brand); }
.step-tab.done:not(.active) { border-color: var(--pass-line); background: var(--pass-soft); }
.step-num { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center; background: var(--panel); border: 1px solid var(--line); font-weight: 700; color: var(--brand-text); font-variant-numeric: tabular-nums; }
.step-tab.active .step-num { background: var(--btn-primary-bg); color: var(--btn-primary-text); border-color: var(--btn-primary-bg); }
.step-text { display: grid; gap: 2px; }
.step-text strong { font-size: 13.5px; }
.step-text small { font-size: 12px; color: var(--muted); }
.title-line { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; font-size: 12.5px; }
.title-line label { font-weight: 600; }
.title-line input { flex: 1; min-width: 260px; min-height: 36px; }
.save-badge { align-self: center; }
.step-condition { margin: 0; line-height: 1.45; }
.small-btn { min-height: 32px; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; padding: 3px 10px; }
.conflict-banner { border-color: var(--fail-line); background: var(--fail-soft); display: grid; gap: 8px; }
.conflict-banner[data-kind="conflict"] { border-left: 4px solid var(--fail); }
.conf-head { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; color: var(--fail); }
.conflict-banner p { margin: 0; font-size: 13px; }
.conf-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.conf-actions button { font-size: 12.5px; min-height: 32px; }
.diff-table table code { font-size: 11.5px; word-break: break-all; }
.preflight-tip { display: flex; align-items: center; gap: 6px; font-size: 12.5px; color: var(--muted); margin: 0 0 10px; }
.step-footer { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; padding: 10px 14px; position: sticky; bottom: 0; z-index: var(--z-sticky, 10); box-shadow: var(--shadow-md); }
.footer-right { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
</style>

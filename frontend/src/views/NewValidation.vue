<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft, CircleAlert, CircleCheck, Eye, FileText, FolderOpen, Loader, Play, Plus, RefreshCw, Trash2, Upload, X,
} from '@lucide/vue'
import { api } from '../api'
import { confirmAction } from '../app/confirm'
import { formatTime } from '../app/presentation'
import { validationContext } from '../app/validation-context'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import Pagination from '../components/ui/Pagination.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const router = useRouter()
const allowed = role => ['admin', 'engineer', 'delivery'].includes(role)
const engineer = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const canDraft = computed(() => allowed(props.user?.role) && allowed(props.projectRole))

function defaultDraft() {
  return {
    snapshot_id: null, diagnostic: false, bundle_id: null, deploy_mode: '',
    compose_file: '', env_file: '', compose_project_name: '',
    entrypoints: [],
    script_path: '', interpreter: 'bash', script_args: '', script_cwd: '', script_run_as: 'guest', script_timeout_seconds: 1800,
    commands: [], variables: {}, checks: null, service: '',
    template_id: null, node_id: null, contract_version_id: null, recipe_id: null, ttl_hours: 12,
  }
}

const task = ref(null)
const titleInput = ref('')
const draft = ref(defaultDraft())
const draftRevision = ref(0)
const ready = ref(false)
const modeChoice = ref('standard')
const saveState = ref('idle')
const saveError = ref('')
const lastSavedAt = ref('')
const initializing = ref(true)
const initError = ref('')

const snapshots = ref([])
const snapshotBusy = ref(false)
const snapshotQuery = ref('')
const importingEnv = ref(false)
const envNotice = ref('')
const envError = ref('')
const envInput = ref(null)

const bundles = ref([])
const bundleDetail = ref(null)
const bundleLoading = ref(false)
const productName = ref('')
const versionName = ref('')
const bundleName = ref('')
const bundleError = ref('')
const bundleSaving = ref(false)
const recipesList = ref([])
const recipeBusy = ref(false)
const fileInput = ref(null)
const folderInput = ref(null)
const uploadQueue = ref([])
const uploading = ref(false)
const dragging = ref(false)
let uploadSeq = 0

const previewDialog = ref(null)
const previewData = ref(null)
const previewLoading = ref(false)
const previewError = ref('')

const preflight = ref(null)
const preflightBusy = ref(false)
const preflightError = ref('')
const confirmNote = ref('')
const starting = ref(false)
const startError = ref('')

const KINDS = ['docker-archive', 'compose', 'tar', 'offline-bundle', 'deb', 'rpm', 'script', 'config', 'binary', 'oci-image']
const ROLES = ['image', 'compose', 'env', 'script', 'package', 'config', 'data', 'docs', 'binary', 'other']
const MODE_LABELS = { docker_compose: '使用 Docker Compose', script: '运行安装脚本', commands: '执行命令步骤', manual: '手动安装' }
const ITEM_TONES = {
  ready: ['good', CircleCheck], missing: ['bad', CircleAlert], blocked: ['bad', CircleAlert], needs_review: ['warn', CircleAlert],
}
const stageText = { ready: '就绪', missing: '缺少', blocked: '阻断', needs_review: '待确认' }

function newKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, '0')).join('')
}

function inferKind(name) {
  const lower = (name || '').toLowerCase()
  const base = lower.split('/').pop() || ''
  if (/^(docker-)?compose([.-][^/]*)?\.ya?ml$/.test(base)) return 'compose'
  if (/\.(sh|bash|py)$/.test(lower)) return 'script'
  if (/\.deb$/.test(lower)) return 'deb'
  if (/\.rpm$/.test(lower)) return 'rpm'
  if (/\.(tar|tar\.gz|tgz)$/.test(lower)) {
    return /(^|\/)(image|images|docker|imgs)(\/|$)|docker|image|save/i.test(lower) ? 'docker-archive' : 'tar'
  }
  if (/\.(yml|yaml|json|conf|cfg|ini|properties|css|js|html|md|txt)$/.test(lower)) return 'config'
  return 'binary'
}

function inferRole(kind, name) {
  const lower = (name || '').toLowerCase()
  if (kind === 'docker-archive' || kind === 'oci-image') return 'image'
  if (kind === 'compose') return 'compose'
  if (kind === 'script') return 'script'
  if (kind === 'deb' || kind === 'rpm') return 'package'
  if (/(^|\/)\.env(\.|$)/.test(lower) || lower.endsWith('.env')) return 'env'
  if (/\.(md|txt|pdf)$/.test(lower)) return 'docs'
  if (/(^|\/)data(\/|$)/.test(lower)) return 'data'
  if (kind === 'config') return 'config'
  if (kind === 'binary') return 'binary'
  return 'other'
}

function formatBytes(bytes) {
  if (bytes == null) return '—'
  const value = Number(bytes)
  if (value < 1024) return value + ' B'
  if (value < 1024 ** 2) return (value / 1024).toFixed(1) + ' KiB'
  if (value < 1024 ** 3) return (value / 1024 ** 2).toFixed(1) + ' MiB'
  return (value / 1024 ** 3).toFixed(2) + ' GiB'
}

function clone(value) {
  return JSON.parse(JSON.stringify(value))
}

const saveText = computed(() => ({
  idle: '草稿已保存', dirty: '有更改待保存', saving: '正在保存草稿…', saved: '草稿已保存', error: '草稿保存失败',
}[saveState.value] || '草稿'))
const selectedSnapshot = computed(() => snapshots.value.find(row => row.id === draft.value.snapshot_id)
  || (retainedSnapshot.value?.id === draft.value.snapshot_id ? retainedSnapshot.value : null))
const snapshotOptions = computed(() => selectedSnapshot.value && !snapshots.value.some(row => row.id === selectedSnapshot.value.id)
  ? [selectedSnapshot.value, ...snapshots.value]
  : snapshots.value)
function scriptRank(path) {
  const base = String(path).split('/').pop().toLowerCase()
  if (/^(install|setup|deploy|bootstrap)[^/]*\.(sh|bash)$/.test(base)) return 0
  if (/\.(sh|bash)$/.test(base)) return 1
  if (/^(start|run|entrypoint)[^/]*\.(sh|py|bash)$/.test(base)) return 2
  return 3
}

const bundleHints = computed(() => {
  const fromPreflight = preflight.value?.bundle?.deploy_hints
  if (fromPreflight) return fromPreflight
  const files = (bundleDetail.value?.files || []).map(item => ({ logical_path: item.logical_path, role: item.role, kind: item.kind }))
  const compose = files.filter(f => f.role === 'compose' || f.kind === 'compose' || /compose\.ya?ml$/i.test(f.logical_path))
  compose.sort((a, b) => (a.logical_path.includes('/') - b.logical_path.includes('/')) || a.logical_path.localeCompare(b.logical_path))
  const scripts = files.filter(f => f.role === 'script' || f.kind === 'script' || /\.(sh|py|bash)$/i.test(f.logical_path))
  scripts.sort((a, b) => scriptRank(a.logical_path) - scriptRank(b.logical_path) || a.logical_path.localeCompare(b.logical_path))
  return {
    compose,
    scripts,
    env: files.filter(f => f.role === 'env' || /(^|\/)\.env(\.|$)/i.test(f.logical_path)),
  }
})
const bundleFiles = computed(() => bundleDetail.value?.files || preflight.value?.bundle?.files || [])
const canUseAssets = engineer
const uploadableCount = computed(() => uploadQueue.value.filter(row => row.artifact_id && !row.error).length)
const uploadsPending = computed(() => uploadQueue.value.filter(row => ['queued', 'hash', 'upload', 'verify'].includes(row.phase)).length)
const selectedTemplate = computed(() => {
  const rows = preflight.value?.estimate?.template_candidates || []
  return rows.find(row => row.id === draft.value.template_id) || rows.find(row => row.id === preflight.value?.estimate?.selected_template_id) || null
})
const candidateEndpoints = computed(() => {
  const suggested = preflight.value?.endpoints?.suggested || []
  const declared = draft.value.entrypoints || []
  return suggested.filter(ep => !declared.some(row => row.port === ep.port))
})

let saveTimer = null
let draining = false
let activeSave = null
let dirtyAgain = false

function scheduleSave() {
  if (!ready.value) return
  saveState.value = 'dirty'
  clearTimeout(saveTimer)
  saveTimer = setTimeout(() => { void forceSave() }, 900)
}

async function forceSave() {
  if (!task.value || !ready.value) return true
  clearTimeout(saveTimer)
  dirtyAgain = true
  if (draining) {
    await activeSave
    return saveState.value !== 'error'
  }
  draining = true
  activeSave = (async () => {
    try {
      while (dirtyAgain) {
        dirtyAgain = false
        saveState.value = 'saving'
        const payload = clone(draft.value)
        try {
          const result = await api.patchDraft(props.projectId, task.value.id, {
            draft_revision: draftRevision.value, draft: payload, title: titleInput.value || task.value.title,
          })
          draftRevision.value = result.draft_revision
          task.value = { ...task.value, ...result }
          lastSavedAt.value = result.draft_updated_at || new Date().toISOString()
          saveError.value = ''
          saveState.value = 'saved'
        } catch (failure) {
          saveError.value = failure.code === 'STALE_DRAFT'
            ? '草稿已在其它页面更新，请刷新本页后继续，避免覆盖他人修改。'
            : failure.message
          saveState.value = 'error'
          return
        }
      }
    } finally {
      draining = false
    }
  })()
  await activeSave
  return saveState.value !== 'error'
}

const snapshotPage = ref(1)
const snapshotPageSize = ref(20)
const snapshotTotal = ref(0)
const snapshotSearchInput = ref('')
const retainedSnapshot = ref(null)

async function loadSnapshots(page = snapshotPage.value) {
  const targetPage = Number.isInteger(page) && page > 0 ? page : 1
  snapshotBusy.value = true
  try {
    const data = await api.snapshots(props.projectId, { page: targetPage, page_size: snapshotPageSize.value, q: snapshotQuery.value.trim(), origin: 'customer' })
    snapshots.value = data.items
    snapshotPage.value = data.page || targetPage
    snapshotTotal.value = data.total || 0
    if (draft.value.snapshot_id && data.items.some(row => row.id === draft.value.snapshot_id)) {
      retainedSnapshot.value = data.items.find(row => row.id === draft.value.snapshot_id)
    }
  } catch (failure) {
    envError.value = failure.message
  } finally {
    snapshotBusy.value = false
  }
}

function searchSnapshots() {
  snapshotQuery.value = snapshotSearchInput.value.trim()
  return loadSnapshots(1)
}

function clearSnapshotSearch() {
  snapshotSearchInput.value = ''
  snapshotQuery.value = ''
  return loadSnapshots(1)
}

async function ensureSelectedSnapshotLoaded() {
  const id = Number(draft.value.snapshot_id)
  if (!id) return
  if (snapshots.value.some(row => row.id === id)) {
    retainedSnapshot.value = snapshots.value.find(row => row.id === id)
    return
  }
  try {
    const data = await api.snapshots(props.projectId, { page: 1, page_size: 50, q: String(id), origin: 'customer' })
    const found = (data.items || []).find(row => row.id === id)
    if (found) retainedSnapshot.value = found
  } catch { /* 下拉仍可凭 id 保留当前草稿值 */ }
}

async function loadBundles() {
  try {
    const data = await api.bundles(props.projectId, { state: 'published' })
    bundles.value = data.items
  } catch { /* 列表加载失败不阻塞草稿 */ }
}

async function loadRecipes(versionId) {
  recipesList.value = []
  if (!versionId) return
  recipeBusy.value = true
  try {
    const rows = await api.recipes(props.projectId, versionId)
    recipesList.value = Array.isArray(rows) ? rows : (rows.items || [])
    if (draft.value.recipe_id && !recipesList.value.some(row => row.id === draft.value.recipe_id)) {
      recipesList.value = [...recipesList.value, { id: draft.value.recipe_id, name: `已选方案 #${draft.value.recipe_id}`, version: '', mode: '', spec: {} }]
    }
  } catch {
    recipesList.value = []
  } finally {
    recipeBusy.value = false
  }
}

async function loadBundleDetail(bundleId) {
  if (!bundleId) { bundleDetail.value = null; recipesList.value = []; return }
  bundleLoading.value = true
  bundleError.value = ''
  try {
    bundleDetail.value = await api.bundle(props.projectId, bundleId)
    if (draft.value.bundle_id !== bundleId) draft.value.bundle_id = bundleId
    if (bundleDetail.value.product_name && !productName.value) productName.value = bundleDetail.value.product_name
    if (bundleDetail.value.version_name && !versionName.value) versionName.value = bundleDetail.value.version_name
    await loadRecipes(bundleDetail.value.product_version_id)
  } catch (failure) {
    bundleError.value = failure.message
    bundleDetail.value = null
  } finally {
    bundleLoading.value = false
  }
}

function applyRecipeDefaults() {
  const recipe = recipesList.value.find(row => row.id === draft.value.recipe_id)
  if (!recipe) return
  const spec = recipe.spec || {}
  if (recipe.mode === 'docker') {
    draft.value.deploy_mode = 'docker_compose'
    const composeName = spec.compose_file || ''
    const hint = bundleHints.value.compose.find(row => !composeName || row.logical_path.endsWith(composeName))
    if (hint) draft.value.compose_file = hint.logical_path
  } else if (recipe.mode === 'native') {
    draft.value.deploy_mode = spec.install_strategy === 'script' ? 'script' : 'commands'
    if (!draft.value.service && spec.service) draft.value.service = spec.service
  }
  if (!draft.value.entrypoints.length) {
    const ports = []
    for (const check of spec.checks || []) {
      if (check.type === 'port' && check.port && !ports.includes(Number(check.port))) ports.push(Number(check.port))
      if (check.type === 'http' && check.url) {
        try {
          const parsed = new URL(check.url)
          const port = Number(parsed.port || (parsed.protocol === 'https:' ? 443 : 80))
          if (port && !ports.includes(port)) ports.push(port)
        } catch { /* 忽略无法解析的历史 URL */ }
      }
    }
    for (const port of ports) addEntrypoint({ name: `应用 ${port}`, port, protocol: 'http', path: '/' })
  }
  preflight.value = null
}

async function init() {
  initializing.value = true
  initError.value = ''
  try {
    if (!canDraft.value) throw new Error('当前角色不可创建验证任务，请联系项目管理员。')
    await loadSnapshots()
    await loadBundles()
    let current = null
    if (route.query.task) {
      current = await api.validationTask(props.projectId, Number(route.query.task))
      if (current.current_attempt && !Object.keys(current.draft || {}).length) {
        throw new Error('该任务已进入验证尝试，请直接打开验证工作区。')
      }
    } else if (route.query.from) {
      const source = await api.validationTask(props.projectId, Number(route.query.from))
      const binding = source.current_attempt?.binding || {}
      const initial = defaultDraft()
      initial.snapshot_id = binding.snapshot_id || null
      initial.bundle_id = binding.bundle_id || null
      initial.deploy_mode = binding.deploy_mode || ''
      initial.entrypoints = (binding.endpoints || []).map(ep => ({ name: ep.name, port: ep.port, protocol: ep.protocol || 'http', path: ep.path || '/' }))
      initial.template_id = binding.template_id || null
      initial.recipe_id = binding.recipe_id || null
      if (binding.deploy_mode === 'docker_compose' && binding.recipe_id) {
        try {
          const recipe = await api.recipe(props.projectId, binding.recipe_id)
          initial.compose_file = recipe.spec?.compose_file || ''
          initial.env_file = recipe.spec?.env_file || ''
          initial.compose_project_name = recipe.spec?.project_name || ''
        } catch { /* 历史配方不可读时由用户重新选择 */ }
      }
      const created = await api.createValidationTask(props.projectId, {
        title: `复验：${source.title}`.slice(0, 160), request_key: newKey(), mode: 'reverify', draft: initial,
      })
      current = created
    } else {
      const context = validationContext(route.query)
      const initial = defaultDraft()
      if (context.snapshot) initial.snapshot_id = context.snapshot
      if (context.source_product && context.source_version) {
        const match = bundles.value.find(row => row.product_version_id === context.source_version)
        if (match) initial.bundle_id = match.id
      }
      current = await api.createValidationTask(props.projectId, { title: '', request_key: newKey(), mode: 'standard', draft: initial })
    }
    task.value = current
    titleInput.value = current.title || ''
    modeChoice.value = current.mode || 'standard'
    draft.value = { ...defaultDraft(), ...(current.draft || {}) }
    draftRevision.value = current.draft_revision || 0
    if (current.product_name) productName.value = current.product_name
    if (!route.query.task && task.value) {
      await router.replace({ name: 'validation-new', params: { projectId: props.projectId }, query: { ...route.query, task: String(task.value.id) } })
    }
    if (draft.value.bundle_id) await loadBundleDetail(draft.value.bundle_id)
    await ensureSelectedSnapshotLoaded()
    applyBundleHints()
    ready.value = true
    scheduleSave()
    if (current.draft_revision > 0 || Object.keys(current.draft || {}).length) {
      setTimeout(() => { void refreshPreflight() }, 50)
    }
  } catch (failure) {
    initError.value = failure.message
  } finally {
    initializing.value = false
  }
}

function applyBundleHints() {
  if (!draft.value.bundle_id) return
  const hints = bundleHints.value
  if (!hints) return
  if (draft.value.deploy_mode === 'docker_compose') {
    if (!draft.value.compose_file && hints.compose?.length) draft.value.compose_file = hints.compose[0].logical_path
    if (!draft.value.env_file && hints.env?.length && hints.env[0].logical_path.toLowerCase().endsWith('example')) {
      draft.value.env_file = hints.env[0].logical_path
    }
  }
  if (draft.value.deploy_mode === 'script' && !draft.value.script_path && hints.scripts?.length) {
    draft.value.script_path = hints.scripts[0].logical_path
  }
}

function chooseMode(mode) {
  if (mode === 'script_commands') {
    if (!['script', 'commands'].includes(draft.value.deploy_mode)) {
      draft.value.deploy_mode = (bundleHints.value.scripts?.length ? 'script' : 'commands')
    }
  } else {
    draft.value.deploy_mode = mode
  }
  applyBundleHints()
}

function scriptSubChoice(value) {
  draft.value.deploy_mode = value
  applyBundleHints()
}

function onSnapshotSelect() {
  envError.value = ''
  preflight.value = null
}

async function importEnvFile(event) {
  const file = event.target.files?.[0]
  if (!file) return
  importingEnv.value = true
  envNotice.value = ''
  envError.value = ''
  try {
    const snapshot = await api.importReport(props.projectId, file, '')
    await loadSnapshots()
    draft.value.snapshot_id = snapshot.id
    draft.value.diagnostic = false
    envNotice.value = `已导入客户环境采集报告：${snapshot.anonymous_host_alias || snapshot.report_id}（快照 #${snapshot.id}${snapshot.duplicate ? '，已存在同摘要报告' : ''}）`
    preflight.value = null
    scheduleSave()
  } catch (failure) {
    envError.value = failure.message
  } finally {
    importingEnv.value = false
    if (envInput.value) envInput.value.value = ''
  }
}

function onBundleSelect() {
  bundleError.value = ''
  if (draft.value.bundle_id) void loadBundleDetail(draft.value.bundle_id)
  else bundleDetail.value = null
  preflight.value = null
  scheduleSave()
}

function chooseFiles(files) {
  const list = Array.from(files || [])
  if (!list.length) return
  bundleError.value = ''
  for (const file of list) {
    const relative = file.webkitRelativePath && file.webkitRelativePath.includes('/') ? file.webkitRelativePath : ''
    const logical = relative || file.name
    uploadSeq += 1
    uploadQueue.value.push({
      key: uploadSeq, file, name: file.name, logical_path: logical, size: file.size,
      kind: inferKind(logical), role: inferRole(inferKind(logical), logical),
      phase: 'queued', percent: 0, bytes: 0, artifact_id: null, error: '',
    })
    if (!productName.value && relative) productName.value = relative.split('/')[0].slice(0, 160)
  }
  if (!productName.value) productName.value = '交付软件'
  if (!versionName.value) versionName.value = '1.0'
}

function onDiagnosticChange() {
  if (draft.value.diagnostic) draft.value.snapshot_id = null
  preflight.value = null
}

function onFilePick(event) {
  chooseFiles(event.target.files)
  event.target.value = ''
}
function onFolderPick(event) {
  chooseFiles(event.target.files)
  event.target.value = ''
}
function onDrop(event) {
  dragging.value = false
  chooseFiles(event.dataTransfer?.files)
}
function removeQueued(row) {
  uploadQueue.value = uploadQueue.value.filter(item => item.key !== row.key)
}

async function uploadAll() {
  if (uploading.value || !uploadQueue.value.length) return
  if (!canUseAssets.value) { bundleError.value = '上传交付文件需要工程师或管理员权限。'; return }
  uploading.value = true
  bundleError.value = ''
  try {
    for (const row of uploadQueue.value) {
      if (row.artifact_id || row.error) continue
      row.phase = 'hash'
      row.error = ''
      try {
        const artifact = await api.uploadArtifact(props.projectId, row.file, {
          kind: row.kind, productVersionId: null, deploymentMode: '', userId: props.user?.id,
          onProgress: update => {
            if (update.phase === 'hash') { row.phase = 'hash'; row.percent = update.total ? Math.round((update.bytes / update.total) * 100) : 0 }
            else if (update.phase === 'upload') { row.phase = 'upload'; row.bytes = update.bytes; row.percent = update.total ? Math.round((update.bytes / update.total) * 100) : 0 }
            else if (update.phase === 'verify') { row.phase = 'verify' }
          },
        })
        row.artifact_id = artifact.id
        row.phase = 'done'
        row.percent = 100
        row.bytes = row.size
        row.role = inferRole(artifact.kind, row.logical_path)
      } catch (failure) {
        row.phase = 'error'
        row.error = failure.message
      }
    }
    await persistBundleFromQueue()
  } finally {
    uploading.value = false
  }
}

function normalizeLogicalPath(value) {
  return String(value || '').replace(/\\/g, '/').replace(/^\/+/, '').trim()
}

function queuedEntries() {
  return uploadQueue.value.filter(row => row.artifact_id).map(row => ({
    artifact_id: row.artifact_id, logical_path: normalizeLogicalPath(row.logical_path) || row.name, role: row.role,
  }))
}

async function persistBundleFromQueue() {
  const entries = queuedEntries()
  if (!entries.length) return
  if (!productName.value.trim() || !versionName.value.trim()) {
    bundleError.value = '请填写产品名称与版本名称（用于绑定交付集合）；随后会自动保存交付包。'
    return
  }
  bundleSaving.value = true
  bundleError.value = ''
  try {
    let saved
    if (draft.value.bundle_id && bundleDetail.value?.state === 'draft') {
      saved = await api.updateBundle(props.projectId, draft.value.bundle_id, {
        expected_revision: bundleDetail.value.revision, files: entries,
      })
    } else {
      saved = await api.createBundle(props.projectId, {
        name: bundleName.value.trim() || `${productName.value.trim()} ${versionName.value.trim()}`.slice(0, 160),
        notes: '', product_name: productName.value.trim(), version_name: versionName.value.trim(), files: entries,
      })
    }
    draft.value.bundle_id = saved.id
    await loadBundleDetail(saved.id)
    await loadBundles()
    applyBundleHints()
    preflight.value = null
    scheduleSave()
  } catch (failure) {
    bundleError.value = failure.message
  } finally {
    bundleSaving.value = false
  }
}

async function deleteBundleDraft() {
  const detail = bundleDetail.value
  if (!detail || detail.state !== 'draft' || bundleSaving.value) return
  if (!await confirmAction(`删除草稿交付包「${detail.name}」？仅可删除草稿，已发布交付包会被保留。`, {
    title: '删除草稿交付包', confirmLabel: '确认删除',
  })) return
  bundleSaving.value = true
  bundleError.value = ''
  try {
    await api.deleteBundle(props.projectId, detail.id)
    draft.value.bundle_id = null
    bundleDetail.value = null
    preflight.value = null
    await loadBundles()
  } catch (failure) {
    bundleError.value = failure.message
  } finally {
    bundleSaving.value = false
  }
}

async function saveBundleMeta() {
  if (!draft.value.bundle_id || !bundleDetail.value) return
  const entries = bundleDetail.value.state === 'draft'
    ? (queuedEntries().length ? queuedEntries() : bundleDetail.value.files.map(item => ({ artifact_id: item.artifact_id, logical_path: item.logical_path, role: item.role })))
    : null
  if (bundleDetail.value.state !== 'draft') {
    bundleError.value = '已发布交付包不可直接修改；如需调整文件请使用高级资产页创建修订版本。'
    return
  }
  if (!productName.value.trim() || !versionName.value.trim()) { bundleError.value = '请填写产品名称与版本名称。'; return }
  bundleSaving.value = true
  bundleError.value = ''
  try {
    const saved = await api.updateBundle(props.projectId, draft.value.bundle_id, {
      expected_revision: bundleDetail.value.revision, files: entries, name: bundleName.value.trim() || undefined,
    })
    await loadBundleDetail(saved.id)
    preflight.value = null
    scheduleSave()
  } catch (failure) {
    bundleError.value = failure.message
  } finally {
    bundleSaving.value = false
  }
}

function addEntrypoint(template = {}) {
  const ep = { name: template.name || '应用入口', port: template.port || 8080, protocol: template.protocol || 'http', path: template.path || '/' }
  if (draft.value.entrypoints.some(row => row.port === Number(ep.port))) return
  draft.value.entrypoints.push(ep)
}
function removeEntrypoint(index) {
  draft.value.entrypoints.splice(index, 1)
}
function adoptEndpoint(ep) {
  addEntrypoint({ name: ep.name, port: ep.port, protocol: ep.protocol || 'http', path: ep.path || '/' })
}
function addCommand() {
  draft.value.commands.push({ name: `步骤 ${draft.value.commands.length + 1}`, command: '', cwd: '', run_as: 'guest', timeout_seconds: 600, expected_exit_code: 0, required: true })
}
function removeCommand(index) { draft.value.commands.splice(index, 1) }
function moveCommand(index, delta) {
  const list = draft.value.commands
  const target = index + delta
  if (target < 0 || target >= list.length) return
  const [row] = list.splice(index, 1)
  list.splice(target, 0, row)
}

async function previewFile(entry) {
  previewData.value = null
  previewError.value = ''
  previewLoading.value = true
  previewDialog.value?.showModal()
  try {
    previewData.value = await api.artifactPreview(props.projectId, entry.artifact_id)
  } catch (failure) {
    previewError.value = failure.message
  } finally {
    previewLoading.value = false
  }
}

async function refreshPreflight() {
  if (!task.value || preflightBusy.value) return
  preflightBusy.value = true
  preflightError.value = ''
  try {
    const saved = await forceSave()
    if (!saved) { preflightError.value = saveError.value || '草稿尚未保存，无法检查就绪状态。'; return }
    if (!draft.value.deploy_mode && bundleHints.value.compose?.length) { /* 保留用户选择 */ }
    preflight.value = await api.preflight(props.projectId, task.value.id, { draft_revision: draftRevision.value })
    applyBundleHints()
    if (!draft.value.template_id && preflight.value.estimate?.selected_template_id) {
      draft.value.template_id = preflight.value.estimate.selected_template_id
    }
  } catch (failure) {
    preflightError.value = failure.message
    if (failure.code === 'STALE_DRAFT') await reloadTask()
  } finally {
    preflightBusy.value = false
  }
}

async function reloadTask() {
  if (!task.value) return
  try {
    const fresh = await api.validationTask(props.projectId, task.value.id)
    task.value = fresh
    draftRevision.value = fresh.draft_revision
    draft.value = { ...defaultDraft(), ...(fresh.draft || {}) }
    titleInput.value = fresh.title
    preflight.value = null
  } catch (failure) {
    preflightError.value = failure.message
  }
}

async function startValidation() {
  if (starting.value || !task.value || !preflight.value?.ready) return
  if (!engineer.value) { startError.value = '确认方案并启动编排需要工程师或管理员权限，请联系有权限的同事确认。'; return }
  starting.value = true
  startError.value = ''
  try {
    const saved = await forceSave()
    if (!saved) throw new Error(saveError.value || '草稿保存失败')
    await api.orchestrate(props.projectId, task.value.id, {
      draft_revision: draftRevision.value, request_key: newKey(),
      confirm_note: confirmNote.value || '', acknowledge_risks: false,
      template_id: draft.value.template_id || null, ttl_hours: draft.value.ttl_hours || 12,
      diagnostic: draft.value.diagnostic ? true : undefined,
    })
    await router.push({ name: 'validation-workspace', params: { projectId: props.projectId, taskId: task.value.id } })
  } catch (failure) {
    startError.value = failure.message
    if (failure.code === 'STALE_DRAFT' || failure.code === 'NOT_READY') { await reloadTask(); await refreshPreflight() }
  } finally {
    starting.value = false
  }
}

watch(draft, scheduleSave, { deep: true })
watch(titleInput, scheduleSave)
onBeforeUnmount(() => { clearTimeout(saveTimer) })
onMounted(init)
</script>

<template>
  <div class="nv">
    <PageHeader title="新建部署验证" description="选择目标环境、软件交付与安装方式，平台检查就绪后只需确认一次即可开始自动编排。">
      <template #actions>
        <RouterLink class="button" :to="{ name: 'dashboard', params: { projectId } }"><ArrowLeft :size="15" />返回工作台</RouterLink>
        <span class="save-state" :data-state="saveState" role="status">{{ saveText }}</span>
      </template>
    </PageHeader>

    <StatePanel v-if="initializing" kind="loading" title="正在准备验证草稿" />
    <StatePanel v-else-if="initError" kind="error" title="无法创建验证草稿" :detail="initError">
      <RouterLink class="button" :to="{ name: 'dashboard', params: { projectId } }">返回工作台</RouterLink>
    </StatePanel>

    <template v-else-if="task">
      <p v-if="saveState === 'error'" class="inline-error" role="alert">{{ saveError }} <button type="button" @click="forceSave">重试保存</button></p>
      <section class="surface draft-head">
        <div class="draft-title">
          <label for="nv-title">验证名称</label>
          <input id="nv-title" v-model.trim="titleInput" maxlength="160" placeholder="例如：A客户 · 产品 2.1 交付验证" />
          <span class="muted small">草稿 #{{ task.id }} · 修订 {{ draftRevision }} · 自动保存，可随时返回继续</span>
        </div>
        <div class="mode-pick">
          <span class="muted small">模式：{{ { standard: '标准验证', reverify: '复验历史', explore: '探索安装（诊断）' }[task.mode] || task.mode }}</span>
          <label class="diag-toggle"><input type="checkbox" v-model="draft.diagnostic" @change="onDiagnosticChange" />诊断模式（无客户快照，不能签发正式结论）</label>
        </div>
      </section>

      <!-- 1. 目标环境 -->
      <section class="surface nv-block" aria-labelledby="nv-env">
        <header class="nv-block-head">
          <span class="nv-step">1</span>
          <div><h2 id="nv-env">目标环境</h2><p class="muted small">选择已采集的客户环境画像，或就地导入一份采集报告 JSON。</p></div>
        </header>
        <div class="env-grid">
          <div class="field">
            <label for="nv-snapshot">客户环境画像</label>
            <div class="row">
              <select id="nv-snapshot" v-model.number="draft.snapshot_id" :disabled="draft.diagnostic" @change="onSnapshotSelect">
                <option :value="null">请选择已导入的客户环境快照</option>
                <option v-for="row in snapshotOptions" :key="row.id" :value="row.id">
                  #{{ row.id }} {{ row.anonymous_host_alias || row.report_id }} · {{ formatTime(row.collected_at) }}
                </option>
              </select>
              <button type="button" :disabled="snapshotBusy" @click="loadSnapshots()"><RefreshCw :size="14" />刷新</button>
            </div>
            <div class="row snapshot-search-row">
              <input v-model="snapshotSearchInput" aria-label="搜索客户快照" placeholder="按快照编号或主机别名查找" maxlength="160" @keyup.enter.prevent="searchSnapshots" />
              <button type="button" :disabled="snapshotBusy" @click="searchSnapshots">搜索</button>
              <button v-if="snapshotQuery || snapshotSearchInput" type="button" class="text-button" @click="clearSnapshotSearch">清除</button>
            </div>
            <Pagination v-if="snapshotTotal > 0" compact framed label="客户快照选项分页" :total="snapshotTotal" :page="snapshotPage" :page-size="snapshotPageSize" :page-sizes="[10, 20, 50, 100]" :disabled="snapshotBusy" @update:page="page => loadSnapshots(page)" @update:page-size="size => { snapshotPageSize = size; loadSnapshots(1) }" />
            <p v-if="selectedSnapshot" class="muted small">已选：{{ selectedSnapshot.anonymous_host_alias }} · 采集于 {{ formatTime(selectedSnapshot.collected_at) }} · 报告 {{ selectedSnapshot.report_id }}</p>
            <p v-else class="muted small">没有客户报告？可在下方直接导入 JSON，或下载采集器到客户环境采集（环境页提供采集器与说明）。</p>
          </div>
          <div class="field import-box" @dragover.prevent @drop.prevent="onDrop">
            <label>就地导入客户采集报告</label>
            <div class="row">
              <button type="button" :disabled="importingEnv || !canDraft" @click="envInput?.click()">
                <Upload :size="15" />{{ importingEnv ? '正在导入…' : '选择采集报告 JSON' }}
              </button>
              <RouterLink v-if="!snapshots.length" class="button" :to="{ name: 'environments', params: { projectId } }">采集器与历史环境</RouterLink>
              <input ref="envInput" type="file" accept=".json,application/json" hidden @change="importEnvFile" />
            </div>
            <p v-if="envNotice" class="notice-ok" role="status">{{ envNotice }}</p>
            <p v-if="envError" class="inline-error" role="alert">{{ envError }}</p>
          </div>
        </div>
        <div v-if="preflight?.environment?.snapshot_id" class="facts-strip">
          <span><strong>OS</strong> {{ preflight.environment.os }} {{ preflight.environment.os_version }}</span>
          <span><strong>架构</strong> {{ preflight.environment.arch || '未知' }}</span>
          <span><strong>内核</strong> {{ preflight.environment.kernel || '未知' }}</span>
          <span><strong>CPU 基线</strong> {{ preflight.environment.cpu_baseline || '未识别' }}</span>
          <span><strong>采集时间</strong> {{ formatTime(preflight.environment.collected_at) }}</span>
        </div>
      </section>

      <!-- 2. 软件交付 -->
      <section class="surface nv-block" aria-labelledby="nv-bundle">
        <header class="nv-block-head">
          <span class="nv-step">2</span>
          <div><h2 id="nv-bundle">软件交付</h2><p class="muted small">选择已有已发布交付版本，或拖入/选择真实交付文件（可多文件、目录或单归档）。</p></div>
        </header>
        <div class="field">
          <label for="nv-existing-bundle">已有交付版本</label>
          <div class="row">
            <select id="nv-existing-bundle" v-model.number="draft.bundle_id" @change="onBundleSelect">
              <option :value="null">不使用已有版本，导入新交付文件</option>
              <option v-for="row in bundles" :key="row.id" :value="row.id">
                #{{ row.id }} {{ row.name }} v{{ row.version }} · {{ row.product_name || '未绑定产品' }} {{ row.version_name || '' }} · {{ row.files.length }} 个文件
              </option>
            </select>
            <span v-if="bundleLoading" class="muted small">读取交付包…</span>
          </div>
        </div>
        <div v-if="bundleDetail" class="bundle-panel">
          <div class="bundle-head">
            <div>
              <strong>{{ bundleDetail.name }} v{{ bundleDetail.version }}</strong>
              <StatusBadge :status="bundleDetail.state === 'published' ? 'VERIFIED' : 'DRAFT'" :label="bundleDetail.state === 'published' ? '已发布' : '草稿'" />
              <span class="muted small">manifest {{ bundleDetail.manifest_sha256 ? bundleDetail.manifest_sha256.slice(0, 16) + '…' : '确认时冻结' }} · 共 {{ formatBytes(bundleDetail.total_bytes) }}</span>
            </div>
            <div class="row">
              <button v-if="bundleDetail.state === 'draft'" type="button" :disabled="bundleSaving" @click="saveBundleMeta">保存交付包信息</button>
              <button v-if="bundleDetail.state === 'draft'" type="button" class="danger-outline" :disabled="bundleSaving" @click="deleteBundleDraft">删除草稿</button>
              <button type="button" @click="draft.bundle_id = null; bundleDetail = null; preflight = null">改选其它交付</button>
            </div>
          </div>
          <table class="nv-table">
            <thead><tr><th>相对路径</th><th>角色</th><th>类型</th><th>大小</th><th>分析</th><th></th></tr></thead>
            <tbody>
              <tr v-for="item in bundleFiles" :key="item.artifact_id + item.logical_path">
                <td><code>{{ item.logical_path }}</code></td>
                <td>{{ item.role }}</td>
                <td>{{ item.kind }}</td>
                <td>{{ formatBytes(item.size_bytes) }}</td>
                <td><StatusBadge :status="item.analysis_status || 'READY'" /></td>
                <td><button type="button" class="link-button" @click="previewFile(item)"><Eye :size="14" />查看</button></td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="!bundleDetail || bundleDetail.state === 'draft'" class="upload-area">
          <div class="dropzone" :data-active="dragging" @dragover.prevent="dragging = true" @dragleave.prevent="dragging = false" @drop.prevent="onDrop">
            <Upload :size="20" aria-hidden="true" />
            <div><strong>拖拽交付文件到此处</strong><span class="muted small">支持多文件、目录或单个归档；文件先上传到持久草稿，不要求一次传完才保存任务</span></div>
            <div class="row">
              <button type="button" :disabled="!canUseAssets" @click="fileInput?.click()"><FileText :size="15" />选择文件</button>
              <button type="button" :disabled="!canUseAssets" @click="folderInput?.click()"><FolderOpen :size="15" />选择目录</button>
              <input ref="fileInput" type="file" multiple hidden @change="onFilePick" />
              <input ref="folderInput" type="file" webkitdirectory directory multiple hidden @change="onFolderPick" />
            </div>
            <p v-if="!canUseAssets" class="inline-error">上传交付文件需要工程师或管理员权限；当前账号可以查看草稿与就绪检查。</p>
          </div>
          <div v-if="uploadQueue.length" class="queue">
            <div class="queue-head">
              <strong>待上传文件 {{ uploadQueue.length }} 个</strong>
              <button type="button" class="primary" :disabled="uploading || !canUseAssets || uploadsPending === 0" @click="uploadAll">
                <Loader v-if="uploading" :size="15" class="spin" /><Upload v-else :size="15" />{{ uploading ? '正在上传与解析…' : '上传并解析所选文件' }}
              </button>
            </div>
            <table class="nv-table">
              <thead><tr><th>相对路径（可修改）</th><th>类型</th><th>角色</th><th>大小</th><th>进度</th><th></th></tr></thead>
              <tbody>
                <tr v-for="row in uploadQueue" :key="row.key" :data-error="row.phase === 'error'">
                  <td><input v-model.trim="row.logical_path" :disabled="!!row.artifact_id" maxlength="512" aria-label="交付文件相对路径" /></td>
                  <td>
                    <select v-model="row.kind" :disabled="!!row.artifact_id" aria-label="交付文件类型">
                      <option v-for="kind in KINDS" :key="kind" :value="kind">{{ kind }}</option>
                    </select>
                  </td>
                  <td>
                    <select v-model="row.role" :disabled="!!row.artifact_id" aria-label="交付文件角色">
                      <option v-for="role in ROLES" :key="role" :value="role">{{ role }}</option>
                    </select>
                  </td>
                  <td>{{ formatBytes(row.size) }}</td>
                  <td>
                    <template v-if="row.phase === 'error'"><span class="inline-error">{{ row.error }}</span></template>
                    <template v-else-if="row.artifact_id"><StatusBadge status="SUCCEEDED" label="已解析" /></template>
                    <template v-else>
                      <progress :value="row.percent" max="100"></progress>
                      <span class="muted small">{{ { queued: '待上传', hash: '计算哈希', upload: '上传分片', verify: '校验完成' }[row.phase] }} {{ row.percent }}%</span>
                    </template>
                  </td>
                  <td><button type="button" class="link-button" :disabled="uploading" aria-label="移除文件" @click="removeQueued(row)"><Trash2 :size="14" />移除</button></td>
                </tr>
              </tbody>
            </table>
            <div class="bundle-fields">
              <div><label for="nv-product">产品名称</label><input id="nv-product" v-model.trim="productName" maxlength="160" placeholder="例如：资产登记系统" /></div>
              <div><label for="nv-version">版本名称</label><input id="nv-version" v-model.trim="versionName" maxlength="64" placeholder="例如：2.1" /></div>
              <div><label for="nv-bundle-name">交付包名称（可选）</label><input id="nv-bundle-name" v-model.trim="bundleName" maxlength="160" placeholder="默认：产品名称 版本" /></div>
              <div class="bundle-save"><button type="button" :disabled="bundleSaving || uploadsPending > 0 || !uploadableCount || !canUseAssets" @click="persistBundleFromQueue">
                {{ bundleSaving ? '正在保存交付包…' : '保存为交付集合草稿' }}
              </button></div>
            </div>
            <p class="muted small">确认方案时平台会冻结以上文件的 SHA-256 清单并绑定产品版本；已发布的历史版本不会被改写。</p>
          </div>
          <p v-if="bundleError" class="inline-error" role="alert">{{ bundleError }}</p>
        </div>
        <p v-else-if="bundleError" class="inline-error" role="alert">{{ bundleError }}</p>
      </section>

      <!-- 3. 安装方式 -->
      <section class="surface nv-block" aria-labelledby="nv-deploy">
        <header class="nv-block-head">
          <span class="nv-step">3</span>
          <div><h2 id="nv-deploy">安装方式</h2><p class="muted small">自动分析给出建议，由你确认；已有已验证配方会优先推荐，不重复询问已有资料。</p></div>
        </header>
        <div class="mode-cards" role="group" aria-label="安装方式选择">
          <button type="button" class="mode-card" :aria-pressed="draft.deploy_mode === 'docker_compose'" @click="chooseMode('docker_compose')">
            <strong>使用 Docker Compose</strong><span>交付包含镜像归档与 Compose 文件；平台离线加载全部镜像并启动。</span>
          </button>
          <button type="button" class="mode-card" :aria-pressed="['script', 'commands'].includes(draft.deploy_mode)" @click="chooseMode('script_commands')">
            <strong>运行安装脚本 / 命令</strong><span>公司 install.sh 或明确的命令步骤；脚本自管 Docker 或原生包时平台不重复安装。</span>
          </button>
          <button type="button" class="mode-card" :aria-pressed="draft.deploy_mode === 'manual'" @click="chooseMode('manual')">
            <strong>手动安装 / 探索</strong><span>进入同一任务终端与文件工作区，记录步骤；手工结果不直接签正式结论。</span>
          </button>
        </div>
        <p v-if="preflight?.deploy?.suggested_mode && !draft.deploy_mode" class="muted small">根据交付文件建议：{{ MODE_LABELS[preflight.deploy.suggested_mode] || preflight.deploy.suggested_mode }}</p>
        <div v-if="recipesList.length || draft.recipe_id" class="field recipe-pick">
          <label for="nv-recipe">复用已发布部署方案（可选）</label>
          <div class="row">
            <select id="nv-recipe" v-model="draft.recipe_id" @change="applyRecipeDefaults">
              <option :value="null">不套用已有方案（按下方选择自动生成）</option>
              <option v-for="recipe in recipesList" :key="recipe.id" :value="recipe.id">
                #{{ recipe.id }} {{ recipe.name }}<template v-if="recipe.version"> v{{ recipe.version }}</template> · {{ recipe.mode }}/{{ recipe.spec?.install_strategy || '—' }}
              </option>
            </select>
            <span v-if="recipeBusy" class="muted small">读取方案…</span>
          </div>
          <p class="muted small">已发布方案将原样重放（固定步骤与自动检查），确认时不会重新生成配方；历史发布版本永久保留。</p>
        </div>

        <div v-if="draft.deploy_mode === 'docker_compose'" class="mode-form">
          <div class="form-grid">
            <div><label for="nv-compose">Compose 文件</label>
              <select id="nv-compose" v-model="draft.compose_file">
                <option value="">请选择交付包内 Compose 文件</option>
                <option v-for="row in bundleHints.compose" :key="row.logical_path" :value="row.logical_path">{{ row.logical_path }}</option>
                <option v-if="draft.compose_file && !bundleHints.compose.some(row => row.logical_path === draft.compose_file)" :value="draft.compose_file">{{ draft.compose_file }}</option>
              </select>
            </div>
            <div><label for="nv-envfile">环境变量文件（可选）</label>
              <select id="nv-envfile" v-model="draft.env_file">
                <option value="">不使用 .env 文件</option>
                <option v-for="row in bundleHints.env" :key="row.logical_path" :value="row.logical_path">{{ row.logical_path }}</option>
                <option v-if="draft.env_file && !bundleHints.env.some(row => row.logical_path === draft.env_file)" :value="draft.env_file">{{ draft.env_file }}</option>
              </select>
            </div>
            <div><label for="nv-project">Compose 项目名（可选）</label><input id="nv-project" v-model.trim="draft.compose_project_name" maxlength="48" placeholder="默认由 Compose 目录推导" /></div>
          </div>
          <p class="muted small">平台将以 <code>--pull never --no-build</code> 离线启动，逐个核对镜像架构；缺失镜像会先阻断，不会隐式联网拉取。</p>
        </div>

        <div v-if="['script', 'commands'].includes(draft.deploy_mode)" class="mode-form">
          <div class="sub-tabs" role="tablist" aria-label="脚本或命令">
            <button type="button" :aria-pressed="draft.deploy_mode === 'script'" @click="scriptSubChoice('script')">运行安装脚本</button>
            <button type="button" :aria-pressed="draft.deploy_mode === 'commands'" @click="scriptSubChoice('commands')">执行命令步骤</button>
          </div>
          <template v-if="draft.deploy_mode === 'script'">
            <div class="form-grid">
              <div><label for="nv-script">安装脚本文件</label>
                <select id="nv-script" v-model="draft.script_path">
                  <option value="">请选择交付包内脚本</option>
                  <option v-for="row in bundleHints.scripts" :key="row.logical_path" :value="row.logical_path">{{ row.logical_path }}</option>
                  <option v-if="draft.script_path && !bundleHints.scripts.some(row => row.logical_path === draft.script_path)" :value="draft.script_path">{{ draft.script_path }}</option>
                </select>
              </div>
              <div><label for="nv-interp">解释器</label>
                <select id="nv-interp" v-model="draft.interpreter">
                  <option value="bash">bash</option><option value="sh">sh</option><option value="python3">python3</option><option value="direct">直接执行（校验可执行权限与 shebang）</option>
                </select>
              </div>
              <div><label for="nv-args">参数（可选）</label><input id="nv-args" v-model.trim="draft.script_args" maxlength="1000" placeholder="例如：--mode silent" /></div>
              <div><label for="nv-cwd">相对工作目录（可选）</label><input id="nv-cwd" v-model.trim="draft.script_cwd" maxlength="256" placeholder="交付包内子目录，如 install" /></div>
              <div><label for="nv-runas">执行身份</label><select id="nv-runas" v-model="draft.script_run_as"><option value="guest">guest（推荐，按需 sudo）</option><option value="root">Guest root</option></select></div>
              <div><label for="nv-timeout">超时（秒）</label><input id="nv-timeout" v-model.number="draft.script_timeout_seconds" type="number" min="1" max="7200" /></div>
              <div><label for="nv-service">systemd 服务名（可选）</label><input id="nv-service" v-model.trim="draft.service" maxlength="120" placeholder="如 myapp.service" /></div>
            </div>
          </template>
          <template v-else>
            <div class="commands">
              <div v-for="(row, index) in draft.commands" :key="index" class="command-row">
                <div class="row">
                  <input v-model.trim="row.name" maxlength="128" placeholder="步骤名称" aria-label="步骤名称" />
                  <select v-model="row.run_as" aria-label="执行身份"><option value="guest">guest</option><option value="root">root</option></select>
                  <input v-model.number="row.timeout_seconds" type="number" min="1" max="7200" class="narrow" aria-label="超时秒" />
                  <button type="button" class="link-button" :disabled="index === 0" @click="moveCommand(index, -1)">上移</button>
                  <button type="button" class="link-button" :disabled="index === draft.commands.length - 1" @click="moveCommand(index, 1)">下移</button>
                  <button type="button" class="link-button" @click="removeCommand(index)"><Trash2 :size="14" />删除</button>
                </div>
                <textarea v-model="row.command" rows="2" maxlength="8000" placeholder="在 Guest 中执行的命令（用户授权）" aria-label="命令内容"></textarea>
                <div class="row">
                  <input v-model.trim="row.cwd" maxlength="256" placeholder="相对工作目录（可选，如 /opt/vvp-app）" aria-label="相对工作目录" />
                  <label class="inline-check"><input type="checkbox" v-model="row.required" />必须成功</label>
                  <span class="muted small">期望退出码 {{ row.expected_exit_code }}</span>
                </div>
              </div>
              <button type="button" @click="addCommand"><Plus :size="15" />添加命令步骤</button>
            </div>
            <div class="form-grid">
              <div><label for="nv-service2">systemd 服务名（可选）</label><input id="nv-service2" v-model.trim="draft.service" maxlength="120" placeholder="如 myapp.service" /></div>
            </div>
          </template>
        </div>

        <div v-if="draft.deploy_mode === 'manual'" class="mode-form">
          <p class="muted">确认后平台会创建验证环境、复采并准备好交付文件目录，然后停在「等待手工安装」。你将在本任务的终端与文件标签中安装、配置和启动服务；完成后执行检查，手工结果仅作探索/诊断记录。</p>
        </div>

        <div v-if="draft.deploy_mode && draft.deploy_mode !== 'manual'" class="endpoints-editor">
          <div class="row between">
            <strong>应用入口（部署后自动探测与打开）</strong>
            <button type="button" @click="addEntrypoint()"><Plus :size="15" />添加入口</button>
          </div>
          <div v-for="row in candidateEndpoints" :key="'sug' + row.port" class="suggest-row">
            <span class="muted small">建议入口：{{ row.name }} · 端口 {{ row.port }} {{ row.path }}</span>
            <button type="button" class="link-button" @click="adoptEndpoint(row)">采用</button>
          </div>
          <div v-for="(ep, index) in draft.entrypoints" :key="index" class="endpoint-row">
            <input v-model.trim="ep.name" maxlength="80" placeholder="入口名称" aria-label="入口名称" />
            <input v-model.number="ep.port" type="number" min="1" max="65535" placeholder="端口" aria-label="入口端口" class="narrow" />
            <select v-model="ep.protocol" aria-label="协议"><option value="http">http</option><option value="https">https</option></select>
            <input v-model.trim="ep.path" maxlength="256" placeholder="/" aria-label="入口路径" />
            <button type="button" class="link-button" aria-label="移除入口" @click="removeEntrypoint(index)"><Trash2 :size="14" /></button>
          </div>
          <p v-if="!draft.entrypoints.length" class="muted small">尚未声明入口；声明端口或服务后平台会在部署后自动检查并生成访问卡片。</p>
        </div>
        <div v-if="draft.deploy_mode" class="form-grid extras">
          <div><label for="nv-ttl">环境有效期（小时）</label><input id="nv-ttl" v-model.number="draft.ttl_hours" type="number" min="1" max="720" /></div>
        </div>
      </section>

      <!-- 4. 就绪检查与确认 -->
      <section class="surface nv-block" aria-labelledby="nv-ready">
        <header class="nv-block-head">
          <span class="nv-step">4</span>
          <div><h2 id="nv-ready">就绪检查与确认</h2><p class="muted small">逐项检查环境、文件、部署步骤、候选规则与推荐资源；全部就绪后由工程师确认一次，后台自动编排。</p></div>
          <button type="button" class="primary" :disabled="preflightBusy || starting" @click="refreshPreflight">
            <RefreshCw :size="15" :class="{ spin: preflightBusy }" />{{ preflightBusy ? '正在检查…' : '检查就绪状态' }}
          </button>
        </header>
        <p v-if="preflightError" class="inline-error" role="alert">{{ preflightError }}</p>
        <StatePanel v-if="!preflight && !preflightBusy" title="尚未执行就绪检查" detail="填写以上信息后点击「检查就绪状态」，平台会读取真实快照、交付文件与兼容性引擎给出阻断与推荐。" />
        <StatePanel v-else-if="preflightBusy && !preflight" kind="loading" title="正在计算就绪状态" detail="正在读取客户画像、交付文件分析与执行资源。" />

        <template v-if="preflight">
          <div class="ready-banner" :data-ready="preflight.ready">
            <component :is="preflight.ready ? CircleCheck : CircleAlert" :size="20" aria-hidden="true" />
            <div>
              <strong>{{ preflight.ready ? '就绪：可以确认并开始部署验证' : `尚有 ${preflight.blockers.length} 个阻断项需要处理` }}</strong>
              <p class="muted small">确认后平台按已冻结的交付清单、契约、部署方案与检查清单依次执行；执行阶段在后台推进，关闭页面不中断。</p>
            </div>
          </div>

          <ul class="check-list" aria-label="就绪检查项">
            <li v-for="item in preflight.checks" :key="item.key + item.label" :data-status="item.status">
              <component :is="(ITEM_TONES[item.status] || ITEM_TONES.needs_review)[1]" :size="16" aria-hidden="true" />
              <div class="check-copy">
                <strong>{{ item.label }} <span class="check-state">{{ stageText[item.status] || item.status }}</span></strong>
                <p v-if="item.detail" class="muted small">{{ item.detail }}</p>
              </div>
            </li>
          </ul>

          <div v-if="preflight.blockers.length" class="blocker-list" role="alert">
            <h3>需要处理</h3>
            <div v-for="(row, index) in preflight.blockers" :key="index" class="blocker">
              <div><strong>{{ row.message }}</strong><code>{{ row.code }}</code></div>
              <RouterLink v-if="row.action && row.action.startsWith('admin_') && user?.role === 'admin'" class="button" :to="{ name: 'admin', params: { projectId } }">前往系统管理</RouterLink>
              <span v-else-if="row.action && row.action.startsWith('admin_')" class="muted small">该缺项由平台管理员在「系统管理」补齐后，回到本任务重新检查即可。</span>
              <span v-else-if="row.action === 'complete_bundle' && !engineer" class="muted small">需要工程师补充交付包。</span>
              <span v-else-if="row.action === 'complete_bundle'" class="muted small">请在上方「软件交付」补齐产品/版本或重新保存交付集合。</span>
            </div>
          </div>

          <div v-if="preflight.plan" class="preview-grid">
            <article class="preview-card">
              <h3>推荐环境与复现计划</h3>
              <dl>
                <div><dt>复现路线</dt><dd>{{ preflight.plan.route }} · {{ preflight.plan.backend || '未匹配' }}</dd></div>
                <div><dt>系统镜像</dt><dd>{{ preflight.plan.image?.name || '缺少合法镜像' }}{{ preflight.plan.image?.verified ? '（已实测）' : '（未实测）' }}</dd></div>
                <div><dt>执行节点</dt><dd>#{{ preflight.plan.selected_node_id || '—' }}</dd></div>
                <div><dt>目标架构</dt><dd>{{ preflight.plan.target_arch || '未知' }}</dd></div>
              </dl>
              <div v-if="(preflight.estimate?.template_candidates || []).length" class="template-pick">
                <label for="nv-template">环境模板</label>
                <select id="nv-template" v-model.number="draft.template_id" @change="refreshPreflight">
                  <option v-for="row in preflight.estimate.template_candidates" :key="row.id" :value="row.id" :disabled="!row.eligible || !row.disk_ok">
                    #{{ row.id }} {{ row.name }} · {{ row.vcpu }} vCPU / {{ row.memory_mb }} MiB / {{ row.disk_gb }} GiB{{ row.disk_ok ? '' : '（磁盘不足）' }}
                  </option>
                </select>
              </div>
            </article>
            <article class="preview-card">
              <h3>容量估算（真实依据，非固定倍率）</h3>
              <dl>
                <div><dt>交付集合大小</dt><dd>{{ formatBytes(preflight.estimate?.bundle_bytes) }}</dd></div>
                <div><dt>镜像归档</dt><dd>{{ formatBytes(preflight.estimate?.image_archive_bytes) }}</dd></div>
                <div><dt>预计 Guest 需要</dt><dd>{{ formatBytes(preflight.estimate?.estimated_guest_need_bytes) }}（含数据/日志/余量）</dd></div>
                <div><dt>所选模板磁盘</dt><dd>{{ selectedTemplate ? selectedTemplate.disk_gb + ' GiB' : '—' }}</dd></div>
              </dl>
              <p class="muted small">{{ preflight.estimate?.note }}</p>
            </article>
          </div>

          <details v-if="preflight.contract?.rules?.length" class="preview-details">
            <summary>候选基础兼容性规则（{{ preflight.contract.rules.length }} 条，确认时发布）</summary>
            <table class="nv-table">
              <thead><tr><th>规则</th><th>事实</th><th>判定</th><th>期望</th><th>级别</th><th>来源/理由</th></tr></thead>
              <tbody>
                <tr v-for="rule in preflight.contract.rules" :key="rule.id">
                  <td>{{ rule.title || rule.id }}</td><td><code>{{ rule.fact_key }}</code></td><td>{{ rule.operator }}</td>
                  <td><code>{{ JSON.stringify(rule.expected) }}</code></td><td>{{ rule.severity }}</td><td class="muted small">{{ rule.rationale }}</td>
                </tr>
              </tbody>
            </table>
          </details>
          <details v-if="(preflight.deploy?.checks || []).length" class="preview-details">
            <summary>自动检查（{{ preflight.deploy.checks.length }} 项）</summary>
            <ul class="plain-list">
              <li v-for="(check, index) in preflight.deploy.checks" :key="index"><code>{{ check.type }}</code> {{ check.name }}<span class="muted small"> {{ check.port ? '端口 ' + check.port : '' }}{{ check.url ? ' ' + check.url : '' }}{{ check.service ? ' 服务 ' + check.service : '' }}</span></li>
            </ul>
          </details>
          <details v-if="(preflight.checklist || []).length" class="preview-details">
            <summary>候选业务验收清单（{{ preflight.checklist.length }} 项，确认时固定）</summary>
            <ul class="plain-list">
              <li v-for="item in preflight.checklist" :key="item.id"><strong>{{ item.title }}</strong><span class="muted small"> {{ item.procedure }} 预期：{{ item.expected }}</span></li>
            </ul>
          </details>

          <div class="confirm-row">
            <div class="confirm-note">
              <label for="nv-note">确认说明（可选，记录本次方案确认依据）</label>
              <input id="nv-note" v-model.trim="confirmNote" maxlength="2000" placeholder="例如：按客户环境与交付包确认使用 Compose 离线方案" />
            </div>
            <div class="confirm-action">
              <button v-if="engineer" type="button" class="primary big" :disabled="!preflight.ready || starting || preflightBusy || uploading" @click="startValidation">
                <Play :size="16" aria-hidden="true" />{{ starting ? '正在提交…' : '确认方案并开始部署验证' }}
              </button>
              <p v-else class="muted small">当前角色可以保存草稿并查看就绪检查；确认方案与启动编排需要工程师或管理员权限。</p>
              <p v-if="startError" class="inline-error" role="alert">{{ startError }}</p>
            </div>
          </div>
        </template>
      </section>
    </template>

    <dialog ref="previewDialog" class="confirm-dialog preview-dialog" aria-labelledby="nv-preview-title">
      <div class="dialog-form">
        <h2 id="nv-preview-title">{{ previewData?.name || '交付文件预览' }}</h2>
        <p v-if="previewLoading" class="muted">正在读取文件内容…</p>
        <p v-else-if="previewError" class="inline-error" role="alert">{{ previewError }}</p>
        <template v-else-if="previewData">
          <p class="muted small">{{ previewData.kind }} · {{ formatBytes(previewData.size_bytes) }} · SHA-256 <code>{{ previewData.sha256 }}</code>{{ previewData.truncated ? '（仅显示前 64 KiB）' : '' }}</p>
          <p v-if="previewData.sensitive" class="notice-warn">{{ previewData.message }}<template v-if="previewData.keys?.length"> 键名：<code>{{ previewData.keys.join(', ') }}</code></template></p>
          <pre v-else-if="previewData.text !== null" class="preview-text">{{ previewData.text }}</pre>
          <p v-else class="muted">{{ previewData.message }}</p>
        </template>
        <div class="dialog-actions"><button type="button" @click="previewDialog?.close()"><X :size="15" />关闭</button></div>
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.save-state { font-size: 12px; color: var(--muted); align-self: center; }
.save-state[data-state="error"] { color: var(--fail); }
.save-state[data-state="saved"] { color: var(--pass); }
.draft-head { padding: var(--space-4); display: grid; gap: var(--space-3); }
.draft-title { display: grid; gap: 4px; }
.draft-title input { font-size: 17px; font-weight: 600; max-width: 640px; }
.mode-pick { display: flex; flex-wrap: wrap; gap: var(--space-3); align-items: center; }
.mode-pick label { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; }
.diag-toggle { margin-inline-start: auto; }
.nv-block { margin-top: var(--space-4); padding: var(--space-4) var(--space-5); display: grid; gap: var(--space-3); }
.nv-block-head { display: flex; gap: var(--space-3); align-items: flex-start; }
.nv-block-head > div { flex: 1; }
.nv-block-head h2 { margin: 0; font-size: 17px; }
.nv-block-head p { margin: 2px 0 0; }
.nv-step { flex: 0 0 auto; width: 28px; height: 28px; border-radius: 50%; display: grid; place-items: center; background: var(--brand-soft); color: var(--brand-text); font-weight: 700; }
.env-grid { display: grid; grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr); gap: var(--space-4); }
.field { display: grid; gap: 6px; min-width: 0; }
.import-box { padding: var(--space-3); border: 1px dashed var(--control-line); border-radius: var(--r); background: var(--panel-muted); }
.facts-strip { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-5); padding: var(--space-2) var(--space-3); background: var(--panel-muted); border-radius: var(--r-sm); font-size: 13px; }
.facts-strip strong { color: var(--muted); font-weight: 600; margin-inline-end: 4px; }
.notice-ok { margin: 0; color: var(--pass); font-size: 12px; }
.notice-warn { margin: 0; padding: var(--space-2) var(--space-3); background: var(--warn-soft); color: var(--warn); border-radius: var(--r-sm); font-size: 13px; }
.bundle-panel { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-3); display: grid; gap: var(--space-2); }
.bundle-head { display: flex; justify-content: space-between; gap: var(--space-3); flex-wrap: wrap; align-items: center; }
.bundle-head > div { display: flex; gap: var(--space-2); align-items: center; flex-wrap: wrap; }
.nv-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.nv-table th, .nv-table td { border-bottom: 1px solid var(--line); padding: 10px 12px; text-align: left; vertical-align: middle; overflow-wrap: break-word; }
.nv-table th { color: var(--muted); font-weight: 650; background: var(--panel-muted); white-space: nowrap; }
.nv-table input, .nv-table select { width: 100%; min-width: 90px; }
.upload-area { display: grid; gap: var(--space-3); }
.dropzone { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); padding: var(--space-4); border: 1px dashed var(--control-line); border-radius: var(--r); background: var(--panel-muted); }
.dropzone[data-active="true"] { border-color: var(--brand); background: var(--brand-soft); }
.dropzone > div:nth-child(2) { display: grid; gap: 2px; flex: 1; min-width: 200px; }
.queue { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-3); display: grid; gap: var(--space-2); }
.queue-head { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); flex-wrap: wrap; }
.bundle-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(170px, 100%), 1fr)); gap: var(--space-3); align-items: end; }
.bundle-fields > div { display: grid; gap: 6px; }
.bundle-save button { width: 100%; }
.mode-cards { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--space-3); }
.mode-card { text-align: left; display: grid; gap: 4px; padding: var(--space-3) var(--space-4); min-height: 92px; background: var(--panel); border: 1px solid var(--line); border-radius: var(--r); cursor: pointer; }
.mode-card strong { font-size: 14px; }
.mode-card span { color: var(--muted); font-size: 12px; line-height: 1.45; }
.mode-card[aria-pressed="true"] { border-color: var(--brand); background: var(--brand-soft); box-shadow: inset 0 0 0 1px var(--brand); }
.mode-form { border-top: 1px solid var(--line); padding-top: var(--space-3); display: grid; gap: var(--space-3); }
.sub-tabs { display: inline-flex; gap: 4px; background: var(--panel-muted); border: 1px solid var(--line); border-radius: var(--r-sm); padding: 3px; width: fit-content; }
.sub-tabs button { border: 0; background: transparent; padding: 5px 10px; border-radius: 5px; }
.sub-tabs button[aria-pressed="true"] { background: var(--panel); color: var(--brand-text); box-shadow: 0 1px 2px #0001; font-weight: 600; }
.commands { display: grid; gap: var(--space-2); }
.command-row { border: 1px solid var(--line); border-radius: var(--r-sm); padding: var(--space-2); display: grid; gap: 6px; }
.command-row textarea { width: 100%; font-family: var(--font-code); font-size: 12px; }
.narrow { max-width: 110px; }
.endpoints-editor { border-top: 1px solid var(--line); padding-top: var(--space-3); display: grid; gap: 8px; }
.between { justify-content: space-between; }
.endpoint-row { display: grid; grid-template-columns: minmax(100px, 1.2fr) 90px 90px minmax(80px, 1fr) auto; gap: 6px; align-items: center; }
.suggest-row { display: flex; align-items: center; gap: var(--space-2); }
.extras { max-width: 260px; }
.link-button { display: inline-flex; align-items: center; gap: 4px; border: 0; background: transparent; color: var(--brand-text); padding: 4px 6px; min-height: 30px; cursor: pointer; }
.link-button:hover { text-decoration: underline; }
.spin { animation: nv-spin 1s linear infinite; }
@keyframes nv-spin { to { transform: rotate(360deg); } }
.ready-banner { display: flex; gap: var(--space-3); align-items: flex-start; padding: var(--space-3) var(--space-4); border-radius: var(--r); background: var(--fail-soft); color: var(--fail); border: 1px solid #f3c9ce; }
.ready-banner[data-ready="true"] { background: var(--pass-soft); color: var(--pass); border-color: #bfe3d0; }
.ready-banner p { margin: 2px 0 0; color: var(--text); }
.check-list { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr)); gap: var(--space-2); }
.check-list li { display: flex; gap: 8px; padding: var(--space-2) var(--space-3); border: 1px solid var(--line); border-radius: var(--r-sm); background: var(--panel); }
.check-list li[data-status="ready"] > svg { color: var(--pass); }
.check-list li[data-status="missing"] > svg, .check-list li[data-status="blocked"] > svg { color: var(--fail); }
.check-list li[data-status="needs_review"] > svg { color: var(--warn); }
.check-copy { min-width: 0; }
.check-state { font-size: 11px; font-weight: 600; margin-inline-start: 4px; padding: 1px 6px; border-radius: 999px; background: var(--panel-muted); color: var(--muted); }
.check-copy p { margin: 2px 0 0; overflow-wrap: anywhere; }
.blocker-list { border: 1px solid #f3c9ce; background: var(--fail-soft); border-radius: var(--r); padding: var(--space-3) var(--space-4); display: grid; gap: 8px; }
.blocker-list h3 { margin: 0; font-size: 14px; color: var(--fail); }
.blocker { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); flex-wrap: wrap; }
.blocker code { margin-inline-start: 8px; font-size: 11px; color: var(--muted); }
.preview-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(280px, 100%), 1fr)); gap: var(--space-3); }
.preview-card { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-3) var(--space-4); display: grid; gap: 8px; }
.preview-card h3 { margin: 0; font-size: 14px; }
.preview-card dl { display: grid; gap: 6px; margin: 0; }
.preview-card dl > div { display: flex; justify-content: space-between; gap: var(--space-3); font-size: 13px; }
.preview-card dt { color: var(--muted); }
.preview-card dd { margin: 0; text-align: right; font-weight: 600; overflow-wrap: anywhere; }
.template-pick { display: grid; gap: 4px; }
.preview-details { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-2) var(--space-3); }
.preview-details summary { cursor: pointer; color: var(--brand-text); font-weight: 600; }
.plain-list { margin: 8px 0 0; padding-inline-start: 20px; display: grid; gap: 4px; font-size: 13px; }
.confirm-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--space-4); align-items: end; border-top: 1px solid var(--line); padding-top: var(--space-3); }
.confirm-note { display: grid; gap: 4px; }
.confirm-action { display: grid; gap: 6px; justify-items: end; }
.confirm-action .big { padding: 10px 18px; font-weight: 650; }
.preview-dialog { width: min(760px, calc(100% - 32px)); }
.preview-text { max-height: 52vh; overflow: auto; background: var(--code-bg); color: var(--code-text); padding: var(--space-3); border-radius: var(--r-sm); font-family: var(--font-code); font-size: 12px; white-space: pre-wrap; overflow-wrap: anywhere; }
.small { font-size: 12px; }
@media (max-width: 900px) {
  .env-grid, .mode-cards, .confirm-row { grid-template-columns: 1fr; }
  .endpoint-row { grid-template-columns: 1fr 80px 80px 1fr auto; }
  .diag-toggle { margin-inline-start: 0; }
}
</style>

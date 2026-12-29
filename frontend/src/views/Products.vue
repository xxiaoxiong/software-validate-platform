<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, downloadArtifact, downloadContractRules } from '../api'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { Plus } from '@lucide/vue'
import { useAutoRefresh } from '../app/useAutoRefresh'
import ContractEditor from '../components/domain/ContractEditor.vue'
import ContractVersionDiff from '../components/domain/ContractVersionDiff.vue'
import { confirmAction } from '../app/confirm'
import ChecklistEditor from '../components/domain/ChecklistEditor.vue'
import RecipeEditor from '../components/domain/RecipeEditor.vue'
import ArtifactAnalysis from '../components/domain/ArtifactAnalysis.vue'
import ModalDialog from '../components/ui/ModalDialog.vue'
import ArtifactFilePicker from '../components/domain/ArtifactFilePicker.vue'
import ProductValidationHistory from '../components/domain/ProductValidationHistory.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import MotionProgress from '../components/ui/MotionProgress.vue'
import { deriveUploadProgress } from '../app/progressModel'
import Pagination from '../components/ui/Pagination.vue'
import { artifactArchitectures, formatTime, relativeTime, validationPhaseLabel } from '../app/presentation'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const tabs = [{ id: 'versions', label: '产品版本' }, { id: 'artifacts', label: '制品' }, { id: 'contracts', label: '部署契约' }, { id: 'recipes', label: '部署配方' },
  { id: 'acceptance', label: '人工验收清单' }, { id: 'history', label: '历史验证' }]
const canEdit = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const canValidate = computed(() => ['admin', 'engineer', 'delivery'].includes(props.user?.role) &&
  ['admin', 'engineer', 'delivery'].includes(props.projectRole))
const tab = ref(tabFromRoute())
const productDialog = ref(null)
const versionDialog = ref(null)
const recipeEditor = ref(null)
const contractEditor = ref(null)
const contractDiff = ref(null)
async function onContractSaved(contract) {
  message.value = '契约 v' + contract.version + ' 已保存为草稿'
  await loadContracts()
}
async function onRecipeSaved(recipe) {
  message.value = (recipe.state === 'draft' ? '已保存配方草稿 #' : '已发布配方 #') + recipe.id + ' · v' + recipe.version
  await loadRecipes()
}

const KINDS = [
  'docker-archive',
  'oci-image',
  'compose',
  'rpm',
  'deb',
  'tar',
  'binary',
  'script',
  'config',
  'offline-bundle'
]

const selectedProductId = computed(() => Number(route.params.productId) || 0)
const productDetail = ref(null)
const productLoading = ref(false)
const activeVersionId = ref(String(route.query.version || ''))
const inventory = computed(() => {
  if (!selectedProductId.value) return tab.value === 'artifacts' ? 'artifact' : 'product'
  return productDetail.value && activeVersionId.value && tab.value === 'artifacts' ? 'artifact' : ''
})
const inventoryLabel = computed(() => inventory.value === 'product' ? '产品' : '制品')
const queryValue = key => route.query[`${inventory.value}_${key}`]
const pageSizes = [10, 20, 50, 100]
const page = computed(() => {
  const value = queryValue('page')
  return typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value) && Number(value) <= 2147483647 ? Number(value) : 1
})
const size = computed(() => pageSizes.includes(Number(queryValue('size'))) ? Number(queryValue('size')) : 20)
const term = computed(() => typeof queryValue('q') === 'string' ? queryValue('q').trim().slice(0, 160) : '')
const defaultSort = computed(() => inventory.value === 'product' ? 'oldest' : 'newest')
const sort = computed(() => ['oldest', 'newest'].includes(queryValue('sort')) ? queryValue('sort') : defaultSort.value)
const modeFilter = computed(() => inventory.value === 'artifact' && ['docker', 'native'].includes(queryValue('mode')) ? queryValue('mode') : '')
const filter = ref(term.value)
const inventoryRows = ref([])
const deletingArtifactId = ref(null)
const selectedArtifacts = ref([])
const batchDeletingArtifacts = ref(false)
const inventoryTotal = ref(0)
const inventoryLoading = ref(false)
const inventoryError = ref('')
const copied = ref('')
const inventorySection = ref(null)
let inventoryRequest
let detailRequest
let pendingInventoryQuery
const contracts = ref([])
const contractsLoading = ref(false)
let contractRequest = 0
const recipes = ref([])
const recipesLoading = ref(false)
let recipeRequest = 0

const productForm = ref({ name: '', description: '' })
const editingProduct = ref(false)
const savingProduct = ref(false)
const versionForm = ref({ version: '', notes: '' })

const upload = ref({ file: null, kind: '', deploymentMode: '', productVersionId: '' })
const uploadProgress = ref(null)
const uploadPaused = ref(false)
const uploadFailure = ref('')
const uploadNotice = ref('')
const uploadSession = ref(null)
const cancellingUpload = ref(false)
let uploadController
let uploadOperation
const transferPhases = { hash: '本地计算 SHA-256', upload: '发送缺失分片', verify: '服务端校验与分析', finalize: '服务端校验与分析', done: '已完成（已归档）' }
const replacementMessages = { EXPIRED: '上次上传会话已过期，已开启新的上传。', ABORTED: '上次上传已取消，已开启新的上传。',
  MISSING: '上次暂存不可用，已开启新的上传。' }
const uploading = ref(false)
const uploadResult = ref(null)
const uploadProgressModel = computed(() => deriveUploadProgress({

  phase: uploadPaused.value ? 'paused' : uploadProgress.value?.phase || (uploadFailure.value ? 'failed' : 'upload'),
  bytes: uploadProgress.value?.bytes,
  total: uploadProgress.value?.total,
  percent: uploadProgress.value?.percent,
  paused: uploadPaused.value,
  failed: Boolean(uploadFailure.value),
}))
const uploadLocked = computed(() => uploading.value || cancellingUpload.value)
const canCancelUpload = computed(() => !cancellingUpload.value && uploadProgress.value?.phase !== 'verify' &&
  (uploading.value || Boolean(uploadSession.value)))

const analyzingId = ref(null)
const analysisOpen = ref(false)
const analysisArtifact = ref(null)
const requestedAnalysis = ref(null)
const analysisError = ref('')
const analysisModalTitle = computed(() => {
  if (analysisArtifact.value) return `制品分析 · #${analysisArtifact.value.id} ${analysisArtifact.value.name || ''}`.trim()
  return `制品分析${requestedAnalysis.value ? ' · #' + requestedAnalysis.value : ''}`
})
let analysisRequest
let analysisTrigger

const contractBusy = ref(false)
const contractError = ref('')

const error = ref('')
const message = ref('')
const permissionDenied = ref(false)

function describeError(e) {
  if (e && e.status === 403) {
    return `权限不足：该操作需要 engineer 及以上角色。${e.message}`
  }
  return (e && e.message) || '请求失败'
}

function handleError(e) {
  error.value = describeError(e)
  permissionDenied.value = Boolean(e && e.status === 403)
}

function fmtSize(bytes) {
  const value = Number(bytes || 0)
  if (value < 1024) return `${value} B`
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KiB`
  if (value < 1024 * 1024 * 1024) return `${(value / 1024 / 1024).toFixed(1)} MiB`
  return `${(value / 1024 / 1024 / 1024).toFixed(2)} GiB`
}

function tabFromRoute() {
  return tabs.some(item => item.id === route.query.tab && (route.params.productId || item.id === 'artifacts')) ? route.query.tab : 'versions'
}

function chooseTab(id) {
  tab.value = id
  return router.replace({ query: { ...route.query, tab: id === 'versions' ? undefined : id } })
}

async function showAnalysis(artifact, trigger) {
  analysisRequest?.abort()
  const request = new AbortController()
  analysisRequest = request
  analysisOpen.value = true
  requestedAnalysis.value = artifact.id
  analysisArtifact.value = null
  analysisError.value = ''
  if (trigger) analysisTrigger = trigger
  try {
    const detail = await api.artifact(props.projectId, artifact.id, request.signal)
    if (!request.signal.aborted && analysisOpen.value && requestedAnalysis.value === artifact.id) analysisArtifact.value = detail
  } catch (e) {
    if (!request.signal.aborted && analysisOpen.value && requestedAnalysis.value === artifact.id) analysisError.value = e.message
  }
}

function clearAnalysis() {
  analysisRequest?.abort()
  analysisOpen.value = false
  analysisArtifact.value = null
  requestedAnalysis.value = null
  analysisError.value = ''
}

function closeAnalysis() {
  const t = analysisTrigger
  clearAnalysis()
  analysisTrigger = null
  if (t?.isConnected && typeof t.focus === 'function') t.focus({ preventScroll: true })
}

function versionOptions() {
  return productDetail.value ? productDetail.value.versions || [] : []
}

function versionName(versionId) {
  return productDetail.value?.versions.find(v => String(v.id) === String(versionId))?.version || (versionId ? `#${versionId}` : '未绑定')
}

function returnQuery() {
  const prefix = route.query.from_artifacts === '1' ? 'artifact_' : 'product_'
  const query = Object.fromEntries(Object.entries(route.query).filter(([key]) => key.startsWith(prefix)))
  return prefix === 'artifact_' ? { ...query, tab: 'artifacts' } : { ...query, return_product: selectedProductId.value }
}

async function changeInventory(patch) {
  const query = { ...(pendingInventoryQuery || route.query) }
  for (const [key, value] of Object.entries(patch)) query[`${inventory.value}_${key}`] = value || undefined
  pendingInventoryQuery = query
  try {
    return await router.replace({ query })
  } finally {
    if (pendingInventoryQuery === query) pendingInventoryQuery = null
  }
}

async function loadInventory() {
  inventoryRequest?.abort()
  if (!inventory.value || productLoading.value) return
  const request = new AbortController()
  inventoryRequest = request
  inventoryLoading.value = true
  inventoryError.value = ''
  copied.value = ''
  const query = { page: page.value, page_size: size.value, sort: sort.value }
  if (term.value) query.q = term.value
  try {
    const data = inventory.value === 'product'
      ? await api.products(props.projectId, query, request.signal)
      : await api.artifacts(props.projectId, { ...query, versionId: selectedProductId.value ? activeVersionId.value : undefined,
        deploymentMode: modeFilter.value, summary: true }, request.signal)
    if (request.signal.aborted) return
    const lastPage = Math.max(1, Math.ceil(data.total / data.page_size))
    if (page.value > lastPage) {
      await changeInventory({ page: lastPage > 1 ? lastPage : undefined })
      return
    }
    inventoryRows.value = data.items
    selectedArtifacts.value = selectedArtifacts.value.filter(id => data.items.some(row => row.id === id))
    inventoryTotal.value = data.total
  } catch (e) {
    if (!request.signal.aborted) inventoryError.value = e.message
  } finally {
    if (!request.signal.aborted) {
      inventoryLoading.value = false
      const returnId = Number(route.query.return_product)
      if (inventory.value === 'product' && returnId && !inventoryError.value && !request.signal.aborted) {
        await nextTick()
        if (!request.signal.aborted) {
          if (document.activeElement === document.body) {
            const trigger = inventorySection.value?.querySelector(`[data-product-link="${returnId}"]`)
            ;(trigger || inventorySection.value)?.focus()
          }
          await router.replace({ query: { ...route.query, return_product: undefined } })
        }
      }
    }
  }
}

async function copyInventoryId(id) {
  try {
    await navigator.clipboard.writeText(String(id))
    copied.value = `已复制${inventoryLabel.value}编号 #${id}`
  } catch {
    copied.value = '复制失败，请手动记录编号。'
  }
}

async function loadProductDetail() {
  if (!selectedProductId.value) {
    productDetail.value = null
    return
  }
  detailRequest?.abort()
  const request = new AbortController()
  detailRequest = request
  productLoading.value = true
  try {
    const selected = selectedProductId.value
    const detail = await api.product(props.projectId, selected, { includeArtifacts: false, includeAssetSummary: true }, request.signal)
    if (request.signal.aborted) return
    productDetail.value = detail
    const versions = productDetail.value.versions || []
    const hasVersion = versions.some((v) => String(v.id) === String(activeVersionId.value))
    if (!hasVersion) activeVersionId.value = versions.length ? String(versions.at(-1).id) : ''
    await Promise.all([loadContracts(), loadRecipes()])
  } catch (e) {
    if (!request.signal.aborted) handleError(e)
  } finally {
    if (!request.signal.aborted) productLoading.value = false
  }
}

async function loadContracts() {
  const version = Number(activeVersionId.value)
  const request = ++contractRequest
  contracts.value = []
  contractError.value = ''
  if (!version) {
    contractsLoading.value = false
    return
  }
  contractsLoading.value = true
  try {
    const data = await api.contracts(props.projectId, version)
    if (request === contractRequest) contracts.value = data
  } catch (e) {
    if (request === contractRequest) contractError.value = e.message
  } finally {
    if (request === contractRequest) contractsLoading.value = false
  }
}

async function loadRecipes() {
  const version = Number(activeVersionId.value)
  const request = ++recipeRequest
  recipes.value = []
  if (!version) {
    recipesLoading.value = false
    return
  }
  recipesLoading.value = true
  try {
    const rows = await api.recipes(props.projectId, version, { includeDrafts: canEdit.value })
    if (request === recipeRequest) recipes.value = rows
  } catch (e) {
    if (request === recipeRequest) handleError(e)
  } finally {
    if (request === recipeRequest) recipesLoading.value = false
  }
}

async function loadAll() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  if (selectedProductId.value) await loadProductDetail()
  await loadInventory()
}

useAutoRefresh(() => { if (inventory.value) return loadInventory() }, { interval: 15000 })

function openProductForm(product = null) {
  error.value = ''
  editingProduct.value = Boolean(product)
  productForm.value = { name: product?.name || '', description: product?.description || '' }
  productDialog.value.showModal()
}

async function saveProduct() {
  if (savingProduct.value) return
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  if (!productForm.value.name.trim()) {
    error.value = '请填写产品名称'
    return
  }
  savingProduct.value = true
  try {
    const payload = {
      name: productForm.value.name.trim(),
      description: productForm.value.description.trim()
    }
    const data = editingProduct.value
      ? await api.editProduct(props.projectId, selectedProductId.value, payload)
      : await api.createProduct(props.projectId, payload)
    message.value = `${editingProduct.value ? '已更新' : '已创建'}产品 #${data.id} ${data.name}`
    productDialog.value.close()
    if (selectedProductId.value) await loadProductDetail()
    else await loadInventory()
  } catch (e) {
    handleError(e)
  } finally {
    savingProduct.value = false
  }
}

async function createVersion() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  if (!selectedProductId.value) {
    error.value = '请先选择产品'
    return
  }
  if (!versionForm.value.version.trim()) {
    error.value = '请填写版本号'
    return
  }
  try {
    const data = await api.createVersion(props.projectId, Number(selectedProductId.value), {
      version: versionForm.value.version.trim(),
      notes: versionForm.value.notes.trim()
    })
    message.value = `已创建版本 #${data.id} ${data.version}`
    versionForm.value = { version: '', notes: '' }
    activeVersionId.value = String(data.id)
    await loadProductDetail()
  } catch (e) {
    handleError(e)
  }
}

async function chooseVersion(versionId) {
  activeVersionId.value = String(versionId)
  await router.replace({ query: { ...route.query, version: versionId, artifact_page: undefined } })
  await Promise.all([loadContracts(), loadRecipes()])
}

function onFileSelected(file) {
  upload.value.file = file
  upload.value.productVersionId = selectedProductId.value ? activeVersionId.value : upload.value.productVersionId
  uploadProgress.value = null
  uploadResult.value = null
  uploadPaused.value = false
  uploadSession.value = null
  uploadFailure.value = ''
  uploadNotice.value = ''
}

async function submitUpload() {
  if (uploadLocked.value) return
  uploadPaused.value = false
  uploadFailure.value = ''
  uploadNotice.value = ''
  const controller = new AbortController()
  uploadController = controller
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  uploadResult.value = null
  if (!upload.value.file) {
    uploadFailure.value = '请选择要上传的制品文件。'
    return
  }
  uploading.value = true
  uploadProgress.value = null
  try {
    uploadOperation = api.uploadArtifact(props.projectId, upload.value.file, {
      kind: upload.value.kind,
      userId: props.user?.id,
      signal: controller.signal,
      productVersionId: upload.value.productVersionId ? Number(upload.value.productVersionId) : null,
      deploymentMode: upload.value.deploymentMode,
      onSession: session => { uploadSession.value = session },
      onProgress: (progress) => {
        uploadProgress.value = progress
      }
    })
    const result = await uploadOperation
    uploadSession.value = null
    uploadResult.value = result
    message.value = `上传完成：${result.name}`
    upload.value.file = null
    if (selectedProductId.value) await loadProductDetail()
    await loadInventory()
  } catch (e) {
    if (controller.signal.aborted) uploadPaused.value = true
    else uploadFailure.value = e.message
  } finally {
    uploadOperation = null
    uploading.value = false
  }
}

async function cancelUpload() {
  if (!canCancelUpload.value || !await confirmAction('取消后，服务端将清理本次上传的已接收分片。', {
    title: '取消上传', confirmLabel: '确认取消',
  })) return
  if (!canCancelUpload.value) return
  cancellingUpload.value = true
  uploadFailure.value = ''
  try {
    uploadController?.abort()
    await uploadOperation?.catch(() => {})
    const result = uploadSession.value ? await api.abandonArtifactUpload(props.projectId, uploadSession.value) : null
    uploadSession.value = null
    uploadProgress.value = null
    uploadPaused.value = false
    uploadNotice.value = result?.cleanupPending ? '上传已取消，服务端仍在清理暂存。' : '上传已取消。'
  } catch (failure) {
    uploadFailure.value = failure.message
  } finally {
    cancellingUpload.value = false
  }
}

onBeforeUnmount(() => {
  uploadController?.abort()
  inventoryRequest?.abort()
  detailRequest?.abort()
  analysisRequest?.abort()
  contractRequest++
  recipeRequest++
})

async function analyze(artifact, trigger) {
  if (analyzingId.value) return
  analysisRequest?.abort()
  const request = new AbortController()
  analysisRequest = request
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  analyzingId.value = artifact.id
  analysisOpen.value = true
  requestedAnalysis.value = artifact.id
  analysisArtifact.value = null
  analysisError.value = ''
  if (trigger) analysisTrigger = trigger
  try {
    const result = await api.analyzeArtifact(props.projectId, artifact.id)
    const index = inventoryRows.value.findIndex((a) => a.id === result.id)
    if (inventory.value === 'artifact' && index >= 0) inventoryRows.value[index] = { ...inventoryRows.value[index], ...result }
    if (analysisOpen.value && requestedAnalysis.value === artifact.id) analysisArtifact.value = result
    message.value = `制品 #${result.id} 分析完成：${result.state}`
  } catch (e) {
    if (analysisOpen.value && requestedAnalysis.value === artifact.id) analysisError.value = e.message || '制品重新分析失败'
    else handleError(e)
  } finally {
    analyzingId.value = null
  }
}

async function removeArtifact(artifact) {
  if (deletingArtifactId.value) return
  if (!await confirmAction(`删除制品「${artifact.name}」？将同时删除平台存储中的文件；被交付包、部署运行或验收引用的制品会被拒绝。`, {
    title: '删除制品', confirmLabel: '确认删除',
  })) return
  deletingArtifactId.value = artifact.id
  error.value = ''
  message.value = ''
  try {
    await api.deleteArtifact(props.projectId, artifact.id)
    message.value = `已删除制品 #${artifact.id} ${artifact.name}`
    await loadInventory()
    await loadProductDetail()
  } catch (e) {
    handleError(e)
  } finally {
    deletingArtifactId.value = null
  }
}

function toggleArtifact(id) {
  selectedArtifacts.value = selectedArtifacts.value.includes(id) ? selectedArtifacts.value.filter(value => value !== id) : [...selectedArtifacts.value, id]
}

function toggleAllArtifacts() {
  const all = inventoryRows.value.length > 0 && inventoryRows.value.every(a => selectedArtifacts.value.includes(a.id))
  selectedArtifacts.value = all ? [] : inventoryRows.value.map(a => a.id)
}

async function removeSelectedArtifacts() {
  if (batchDeletingArtifacts.value || !selectedArtifacts.value.length) return
  const ids = [...selectedArtifacts.value]
  if (!await confirmAction(`删除所选的 ${ids.length} 个制品及平台存储文件？被交付包、部署运行或验收引用的制品会被跳过。`, {
    title: '批量删除制品', confirmLabel: `确认删除 ${ids.length} 项`,
  })) return
  batchDeletingArtifacts.value = true
  error.value = ''
  message.value = ''
  let deleted = 0
  const failures = []
  for (const id of ids) {
    try { await api.deleteArtifact(props.projectId, id); deleted += 1 }
    catch (e) { failures.push(`#${id}：${e.message}`) }
  }
  batchDeletingArtifacts.value = false
  selectedArtifacts.value = []
  message.value = `制品批量删除完成：成功 ${deleted} 个${failures.length ? `，失败 ${failures.length} 个（${failures.slice(0, 3).join('；')}）` : ''}`
  await loadInventory()
  await loadProductDetail()
}

async function download(artifact) {
  error.value = ''
  try {
    await downloadArtifact(props.projectId, artifact)
  } catch (e) {
    if (e.name !== 'AbortError') handleError(e)
  }
}

async function publishContract(contract) {
  if (contractBusy.value || !await confirmAction('已发布规则用于静态预检和任务绑定。修改规则时需要新草稿。', {
    title: '发布契约 v' + contract.version, confirmLabel: '发布契约',
  })) return
  contractError.value = ''
  error.value = ''
  message.value = ''
  contractBusy.value = true
  try {
    const data = await api.publishContract(props.projectId, contract.id)
    message.value = `契约 v${data.version} 已发布，内容 SHA-256 ${data.content_sha256}`
    await loadContracts()
  } catch (e) {
    contractError.value = `发布失败：${describeError(e)}`
  } finally {
    contractBusy.value = false
  }
}

function checkExpectation(check) {
  const type = check.type
  if (type === 'systemd') return `systemd 服务 ${check.service || '—'} 处于 active`
  if (type === 'process') return `进程存在：${check.pattern || '—'}`
  if (type === 'port') return `监听端口 ${check.port ?? '—'}`
  if (type === 'http') return `${check.url || '—'} 返回 HTTP ${check.status ?? 200}`
  if (type === 'file') return `文件 ${check.path || '—'} 存在${check.contains ? ` 且包含 “${check.contains}”` : ''}`
  if (type === 'disk') return `可用空间 ≥ ${check.min_free_mb ?? 1024} MiB`
  if (type === 'log') return `日志满足：${check.pattern || check.contains || '—'}`
  if (type === 'external') return `外部依赖 ${check.url || check.name || '—'} 可用`
  const rest = { ...check }
  delete rest.name
  delete rest.type
  return Object.keys(rest).length ? JSON.stringify(rest) : '（无附加参数）'
}

watch(() => route.query.tab, () => { tab.value = tabFromRoute() })
watch([inventory, term], () => { filter.value = term.value })
watch([inventory, term, page, size, sort, modeFilter, activeVersionId], () => {
  clearAnalysis()
  analysisTrigger = null
  return loadInventory()
})
onMounted(loadAll)
</script>

<template>
  <div :class="{ 'fit-page': !route.params.productId }">
    <PageHeader :title="route.params.productId ? (productDetail?.name || '产品详情') : '产品与制品'"
      :description="route.params.productId ? (productDetail?.description || '') : '为产品版本维护制品、部署契约、配方与验证记录。'">
      <template #actions>
        <RouterLink v-if="route.params.productId" class="button" :to="{ name: 'products', params: { projectId }, query: returnQuery() }">
          {{ route.query.from_artifacts === '1' ? '返回项目制品' : '返回产品列表' }}
        </RouterLink>
        <span class="muted auto-refresh-hint">每 15 秒自动刷新</span>
        <button v-if="!route.params.productId && canEdit" class="primary" @click="openProductForm()"><Plus :size="16" />新建产品</button>
        <button v-if="route.params.productId && productDetail && canEdit" type="button" @click="openProductForm(productDetail)">编辑产品</button>
        <button v-if="route.params.productId && productDetail && canEdit" :class="{ primary: !activeVersionId }" @click="versionDialog.showModal()"><Plus :size="16" />新增版本</button>
        <RouterLink v-if="productDetail && activeVersionId && canValidate" class="button primary"
          :to="{ name: 'validation-new', params: { projectId }, query: { source_product: selectedProductId, source_version: activeVersionId } }">用此版本发起验证</RouterLink>
      </template>
    </PageHeader>
    <dialog v-if="canEdit" ref="productDialog" class="confirm-dialog" aria-labelledby="product-dialog-title" @cancel.prevent="!savingProduct && productDialog.close()">
      <form class="dialog-form" @submit.prevent="saveProduct">
        <h2 id="product-dialog-title">{{ editingProduct ? '编辑产品' : '新建产品' }}</h2>
        <label for="product-name">产品名称</label><input id="product-name" v-model.trim="productForm.name" required maxlength="160" autofocus />
        <label for="product-description">描述（可选）</label><textarea id="product-description" v-model.trim="productForm.description" rows="3" />
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions">
          <button type="button" :disabled="savingProduct" @click="productDialog.close()">取消</button>
          <button class="primary" :disabled="savingProduct">{{ savingProduct ? '保存中…' : editingProduct ? '保存产品' : '新建产品' }}</button>
        </div>
      </form>
    </dialog>
    <dialog v-if="canEdit" ref="versionDialog" class="confirm-dialog" aria-labelledby="version-dialog-title">
      <form class="dialog-form" @submit.prevent="async () => { await createVersion(); if (!error) versionDialog.close() }">
        <h2 id="version-dialog-title">新增版本</h2>
        <label for="version-name">版本号</label><input id="version-name" v-model.trim="versionForm.version" required maxlength="64" autofocus />
        <label for="version-note">备注（可选）</label><textarea id="version-note" v-model.trim="versionForm.notes" rows="3" />
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions"><button type="button" @click="versionDialog.close()">取消</button><button class="primary">新增版本</button></div>
      </form>
    </dialog>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="message" class="muted">{{ message }}</p>
    <p v-if="permissionDenied" class="muted">
      仅 engineer 及以上角色可创建产品/版本、上传与重新分析制品、维护契约；请切换账号或联系管理员授权。
    </p>

    <nav v-if="!route.params.productId" class="section-nav" aria-label="产品资产分类">
      <button :aria-pressed="tab === 'versions'" @click="chooseTab('versions')">产品列表</button>
      <button :aria-pressed="tab === 'artifacts'" @click="chooseTab('artifacts')">项目制品</button>
    </nav>

    <div v-if="route.params.productId && productLoading" class="card"><p class="muted">产品详情加载中…</p></div>
    <nav v-if="route.params.productId && productDetail" class="section-nav" aria-label="产品版本资产">
      <button v-for="item in tabs" :key="item.id" :aria-pressed="tab === item.id" :disabled="item.id !== 'versions' && !activeVersionId" @click="chooseTab(item.id)">{{ item.label }}</button>
      <label for="active-version" class="muted">当前版本</label>
      <select id="active-version" :value="activeVersionId" @change="chooseVersion(Number($event.target.value))">
        <option v-if="!productDetail.versions.length" value="">暂无版本</option>
        <option v-for="item in productDetail.versions" :key="item.id" :value="item.id">{{ item.version }}</option>
      </select>
    </nav>
    <div v-if="route.params.productId && productDetail && tab === 'versions'" class="card">
      <h3>产品版本</h3>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>版本</th><th>备注</th><th>制品数</th><th>制品架构</th><th>部署模式</th><th>操作</th></tr>
          <tr v-for="v in productDetail.versions" :key="v.id">
            <td>{{ v.id }}</td>
            <td>{{ v.version }}</td>
            <td class="muted">{{ v.notes || '—' }}</td>
            <td>{{ v.artifact_count }}</td>
            <td class="muted">{{ v.architectures?.join(', ') || '—' }}</td>
            <td class="muted">{{ v.deployment_modes?.join(', ') || '—' }}</td>
            <td>
              <button :disabled="String(v.id) === String(activeVersionId)" @click="chooseVersion(v.id)">
                {{ String(v.id) === String(activeVersionId) ? '已选中' : '选择' }}
              </button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="!productDetail.versions.length" class="muted">该产品暂无版本</p>
      <p class="muted">产品版本本身不存储架构/部署模式，二者随制品记录并按版本汇总展示。</p>
    </div>

    <div v-if="inventory === 'artifact' && canEdit" class="card artifact-upload">
      <h3>上传制品</h3>
      <ArtifactFilePicker :filename="upload.file?.name" :size="upload.file ? fmtSize(upload.file.size) : ''" :disabled="uploadLocked"
        @selected="onFileSelected" @invalid="uploadFailure = $event" />
      <div class="upload-options">
        <div><label for="upload-artifact-kind">制品类型</label><select id="upload-artifact-kind" v-model="upload.kind" :disabled="uploadLocked">
          <option value="">自动识别类型</option><option v-for="k in KINDS" :key="k" :value="k">{{ k }}</option>
        </select></div>
        <div><label for="upload-artifact-mode">部署方式</label><select id="upload-artifact-mode" v-model="upload.deploymentMode" :disabled="uploadLocked">
          <option value="">未指定</option><option value="docker">Docker</option><option value="native">原生</option>
        </select></div>
        <div><label for="upload-artifact-version">绑定产品版本</label><select id="upload-artifact-version" v-model="upload.productVersionId" :disabled="uploadLocked">
          <option value="">不绑定产品版本</option><option v-for="v in versionOptions()" :key="v.id" :value="String(v.id)">{{ v.version }}</option>
        </select></div>
        <div class="row">
          <button type="button" class="primary" :disabled="uploadLocked || !upload.file" @click="submitUpload">{{ uploading ? '上传中…' : uploadFailure ? '重试上传' : uploadPaused ? '继续上传' : '上传' }}</button>
          <button v-if="canCancelUpload" type="button" @click="cancelUpload">取消上传</button>
        </div>
      </div>
      <div v-if="uploadProgress || uploadPaused || uploadFailure" class="transfer-progress upload-progress-panel" role="status" :data-phase="uploadProgressModel.phaseKey">
        <div class="upload-progress-head">
          <strong data-testid="upload-phase-title">{{ uploadProgressModel.phaseLabel }}</strong>
          <span v-if="uploadProgress?.resumed" class="muted">从服务端已收分片续传</span>
          <button v-if="uploading && ['hash', 'upload'].includes(uploadProgress?.phase)" type="button" class="small-pause-btn" title="中止当前本地传输并保留服务端已接收分片，之后可续传" @click="uploadController.abort()">暂停传输</button>
        </div>
        <MotionProgress
          :value="uploadProgressModel.value" :max="uploadProgressModel.max" :indeterminate="uploadProgressModel.indeterminate"
          :tone="uploadProgressModel.tone" :instant="uploadPaused || Boolean(uploadFailure) || uploadProgressModel.complete"
          :reset-key="uploadSession?.id || uploadProgress?.digest || null" label="当前阶段进度"
        />
        <p class="upload-progress-detail muted" data-testid="upload-progress-detail">
          <template v-if="uploadProgressModel.phaseKey === 'verify' || uploadProgressModel.phaseKey === 'finalize'">
            字节已传完（{{ fmtSize(uploadProgress?.bytes || uploadProgressModel.bytesReceived) }}<template v-if="uploadProgressModel.bytesTotal"> / {{ fmtSize(uploadProgressModel.bytesTotal) }}</template>），服务端正在哈希核验、安全分析与归档，全部通过后才会显示完成。<template v-if="uploadProgressModel.finalizePercentText">（{{ uploadProgressModel.finalizePercentText }}）</template>
          </template>
          <template v-else-if="uploadProgressModel.phaseKey === 'hash'">正在本地分块计算 SHA-256（续传前核对）：{{ fmtSize(uploadProgressModel.bytesReceived) }}<template v-if="uploadProgressModel.bytesTotal"> / {{ fmtSize(uploadProgressModel.bytesTotal) }}</template><template v-if="uploadProgressModel.percentText">（{{ uploadProgressModel.percentText }}）</template></template>
          <template v-else-if="uploadProgressModel.bytesTotal">已传 {{ fmtSize(uploadProgressModel.bytesReceived) }} / {{ fmtSize(uploadProgressModel.bytesTotal) }}<template v-if="uploadProgressModel.percentText">（{{ uploadProgressModel.percentText }}）</template><template v-if="uploadProgress?.speedBps"> · 速率约 {{ fmtSize(uploadProgress.speedBps) }}/s</template></template>
        </p>
      </div>
      <p v-if="uploadProgress?.digest && !uploadResult" class="muted upload-digest">SHA-256 <code>{{ uploadProgress.digest }}</code></p>
      <p v-if="uploadProgress?.replacement && replacementMessages[uploadProgress.replacement]" class="muted" role="status">{{ replacementMessages[uploadProgress.replacement] }}</p>
      <p v-if="uploadPaused" class="muted">本地传输已暂停，服务端已接收分片已保留。点击「继续上传」时会先重新计算本地文件 SHA-256，再跳过服务端已确认分片继续传输。</p>
      <p v-if="uploadNotice" class="muted" role="status">{{ uploadNotice }}</p>
      <p v-if="uploadFailure" class="inline-error" role="alert">{{ uploadFailure }}</p>
      <div v-if="uploadResult" style="margin-top: 8px">
        <p>
          制品 #{{ uploadResult.id }} · {{ uploadResult.name }}
          <StatusBadge :status="uploadResult.state" />
        </p>
        <p class="muted">
          类型 {{ uploadResult.kind }} · 架构 {{ artifactArchitectures(uploadResult).join('、') || '未识别' }} · OS {{ uploadResult.os_family || '未识别' }}
          · 部署模式 {{ uploadResult.deployment_mode || '未指定' }} · 大小 {{ fmtSize(uploadResult.size_bytes) }}
        </p>
        <p class="muted" style="word-break: break-all">SHA-256 {{ uploadResult.sha256 }}</p>
        <p class="muted">创建时间 {{ uploadResult.created_at }}</p>
      </div>
    </div>

    <ModalDialog v-model:open="analysisOpen" :title="analysisModalTitle" close-text="关闭分析" data-testid="artifact-analysis-modal" @close="closeAnalysis">
      <StatePanel v-if="analysisError" kind="error" title="制品分析加载失败" :detail="analysisError">
        <button type="button" @click="showAnalysis({ id: requestedAnalysis }, analysisTrigger)">重试分析读取</button>
      </StatePanel>
      <StatePanel v-else-if="!analysisArtifact" kind="loading" title="正在读取制品分析…" />
      <ArtifactAnalysis v-else :artifact="analysisArtifact" />
    </ModalDialog>
    <section v-if="inventory" ref="inventorySection" class="surface list-card" :aria-label="inventory === 'product' ? '产品清单' : '制品清单'" tabindex="-1">
      <header class="section-heading">
        <h2>{{ inventoryLabel }}列表</h2>
        <button v-if="inventory === 'artifact' && canEdit && selectedArtifacts.length" type="button" class="danger-outline" :disabled="batchDeletingArtifacts" @click="removeSelectedArtifacts">
          {{ batchDeletingArtifacts ? '批量删除中…' : `批量删除所选（${selectedArtifacts.length}）` }}
        </button>
      </header>
      <form class="toolbar" @submit.prevent="changeInventory({ q: filter.trim(), page: undefined })">
        <div class="row"><label for="inventory-filter">查找{{ inventoryLabel }}</label>
          <input id="inventory-filter" v-model="filter" maxlength="160" :placeholder="inventory === 'product' ? '名称、描述或 #产品编号' : '名称或 #制品编号'" />
        </div>
        <div class="row">
          <button type="submit">搜索{{ inventoryLabel }}</button>
          <button v-if="term || modeFilter || sort !== defaultSort || page > 1" type="button"
            @click="filter = ''; changeInventory({ q: undefined, mode: undefined, sort: undefined, page: undefined })">清除筛选</button>
        </div>
        <div v-if="inventory === 'artifact'" class="row"><label for="inventory-mode">筛选部署方式</label>
          <select id="inventory-mode" :value="modeFilter" @change="changeInventory({ mode: $event.target.value, page: undefined })">
            <option value="">全部</option><option value="docker">Docker</option><option value="native">原生</option>
          </select>
        </div>
        <div class="row"><label for="inventory-sort">创建顺序</label>
          <select id="inventory-sort" :value="sort" @change="changeInventory({ sort: $event.target.value, page: undefined })">
            <option value="oldest">最早优先</option><option value="newest">最新优先</option>
          </select>
        </div>
      </form>
      <div v-if="copied" class="toolbar" role="status">{{ copied }}</div>
      <StatePanel v-if="inventoryError && !inventoryRows.length" kind="error" :title="`${inventoryLabel}列表加载失败`" :detail="inventoryError"><button type="button" @click="loadInventory">重试</button></StatePanel>
      <StatePanel v-else-if="inventoryLoading && !inventoryRows.length" kind="loading" :title="`正在读取${inventoryLabel}`" />
      <StatePanel v-else-if="!inventoryRows.length" :title="term || modeFilter ? `没有匹配的${inventoryLabel}` : `暂无${inventoryLabel}`" />
      <DataTable v-else-if="inventory === 'product'" class="product-table" label="产品及最近版本">
        <thead><tr><th scope="col">产品编号</th><th scope="col">产品</th><th scope="col">版本数</th><th scope="col">最近版本</th><th scope="col">架构</th><th scope="col">部署方式</th><th scope="col">验证状态</th><th scope="col">操作</th></tr></thead>
        <tbody>
          <tr v-for="p in inventoryRows" :key="p.id">
            <td class="id-col"><button type="button" class="text-button" :aria-label="`复制产品编号 ${p.id}`" @click="copyInventoryId(p.id)">#{{ p.id }}</button></td>
            <td class="row-title">{{ p.name }}<div v-if="p.description" class="muted product-description">{{ p.description }}</div></td>
            <td>{{ p.version_count }}</td>
            <td>
              <div class="version-cell">
                <strong>{{ p.latest_version?.version || '暂无版本' }}</strong>
                <time v-if="p.latest_version" class="muted inventory-date" :datetime="p.latest_version.created_at">{{ formatTime(p.latest_version.created_at) }}</time>
              </div>
            </td>
            <td class="nowrap">{{ p.architectures?.join('、') || '未识别' }}</td>
            <td>{{ p.deployment_modes?.map(mode => ({ docker: 'Docker', native: '原生' })[mode] || mode).join('、') || '—' }}</td>
            <td>
              <div class="status-with-phase">
                <StatusBadge :status="p.validation_status || 'UNVERIFIED'" />
                <span v-if="p.validation_phase" class="muted">阶段：{{ validationPhaseLabel[p.validation_phase] || p.validation_phase }}</span>
              </div>
            </td>
            <td><RouterLink :data-product-link="p.id" :to="{ name: 'product-detail', params: { projectId, productId: p.id }, query: { ...route.query, version: p.latest_version?.id } }">管理产品</RouterLink></td>
          </tr>
        </tbody>
      </DataTable>
      <DataTable v-else class="artifact-table" label="制品列表">
        <thead><tr>
            <th v-if="canEdit" scope="col" class="select-col"><input type="checkbox" aria-label="选择全部制品" :checked="inventoryRows.length > 0 && inventoryRows.every(a => selectedArtifacts.includes(a.id))" :indeterminate="selectedArtifacts.length > 0 && !inventoryRows.every(a => selectedArtifacts.includes(a.id))" @change="toggleAllArtifacts" /></th>
            <th scope="col">制品编号</th><th scope="col">名称</th><th scope="col">类型</th><th scope="col">架构</th><th scope="col">部署方式</th><th scope="col">大小</th>
            <th scope="col">SHA-256</th><th scope="col">状态</th><th scope="col">产品版本</th><th scope="col">创建时间</th><th scope="col">操作</th>
        </tr></thead>
        <tbody>
          <tr v-for="a in inventoryRows" :key="a.id">
            <td v-if="canEdit" class="select-col"><input type="checkbox" :aria-label="`选择制品 #${a.id}`" :checked="selectedArtifacts.includes(a.id)" @change="toggleArtifact(a.id)" /></td>
            <td class="id-col"><button type="button" class="text-button" :aria-label="`复制制品编号 ${a.id}`" @click="copyInventoryId(a.id)">#{{ a.id }}</button></td>
            <td class="row-title" :title="a.name">{{ a.name }}</td>
            <td>{{ a.kind }}</td>
            <td>{{ artifactArchitectures(a).join('、') || '未识别' }}</td>
            <td>{{ { docker: 'Docker', native: '原生' }[a.deployment_mode] || '—' }}</td>
            <td>{{ fmtSize(a.size_bytes) }}</td>
            <td><code class="artifact-hash" :title="a.sha256">{{ a.sha256 }}</code></td>
            <td><StatusBadge :status="a.state" /></td>
            <td class="muted asset-version">
              <RouterLink v-if="!selectedProductId && a.product_id"
                :to="{ name: 'product-detail', params: { projectId, productId: a.product_id },
                  query: { ...route.query, tab: 'versions', from_artifacts: '1', version: a.product_version_id } }">{{ a.product_name }} · {{ a.product_version }}</RouterLink>
              <template v-else>{{ a.product_version || versionName(a.product_version_id) }}</template>
            </td>
            <td class="inventory-date"><time v-if="a.created_at" :datetime="a.created_at" :title="formatTime(a.created_at)">{{ relativeTime(a.created_at) }}</time></td>
            <td>
              <div class="row inventory-actions">
              <button v-if="canEdit" :disabled="analyzingId !== null" @click="analyze(a, $event.currentTarget)">
                {{ analyzingId === a.id ? '分析中…' : '重新分析' }}
              </button>
              <button @click="showAnalysis(a, $event.currentTarget)">查看分析</button>
              <button @click="download(a)">下载</button>
              <button v-if="canEdit" type="button" class="text-button danger-text" :disabled="deletingArtifactId === a.id" @click="removeArtifact(a)">{{ deletingArtifactId === a.id ? '删除中…' : '删除' }}</button>
              </div>
            </td>
          </tr>
        </tbody>
      </DataTable>
      <Pagination
        v-if="!inventoryError"
        label="产品分页"
        :total="inventoryTotal"
        :page="page"
        :page-size="size"
        :page-sizes="pageSizes"
        :disabled="inventoryLoading"
        @update:page="next => changeInventory({ page: next > 1 ? next : undefined })"
        @update:page-size="count => changeInventory({ size: count === 20 ? undefined : String(count), page: undefined })"
      />
    </section>

    <section v-if="route.params.productId && tab === 'contracts'" class="surface">
      <header class="section-heading"><h2>契约规则</h2>
        <div class="row">
          <button v-if="contracts.length > 1" type="button" :disabled="contractsLoading" @click="contractDiff.open()">比较契约版本</button>
          <button v-if="canEdit" type="button" class="primary" :disabled="!activeVersionId" @click="contractEditor.open()"><Plus :size="15" />新建草稿</button>
        </div>
      </header>
      <ContractEditor v-if="canEdit" ref="contractEditor" :project-id="projectId" :version-id="Number(activeVersionId)" @saved="onContractSaved" />
      <ContractVersionDiff ref="contractDiff" :contracts="contracts" />
      <div class="toolbar">
        <label for="contract-product-version">产品版本</label>
        <select id="contract-product-version" v-model="activeVersionId" @change="chooseVersion(activeVersionId)">
          <option value="">选择产品版本</option>
          <option v-for="v in versionOptions()" :key="v.id" :value="String(v.id)">{{ v.version }}</option>
        </select>
      </div>
      <p v-if="contractError" style="color: var(--fail)">{{ contractError }}</p>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>版本</th><th>状态</th><th>规则数</th><th>内容 SHA-256</th><th>发布时间</th><th>操作</th></tr>
          <tr v-for="c in contracts" :key="c.id">
            <td>{{ c.id }}</td>
            <td>v{{ c.version }}</td>
            <td><StatusBadge :status="c.state === 'published' ? 'PASS' : 'DRAFT'" :label="c.state === 'published' ? '已发布' : '草稿'" /></td>
            <td>{{ (c.rules || []).length }}</td>
            <td class="muted" style="word-break: break-all; max-width: 220px">{{ c.content_sha256 || '—' }}</td>
            <td class="muted">{{ formatTime(c.published_at) }}</td>
            <td>
              <button v-if="canEdit && c.state === 'draft'" :disabled="contractBusy" @click="contractEditor.open(c)">编辑草稿</button>
              <button v-if="canEdit && c.state === 'published'" :disabled="contractBusy" @click="contractEditor.open(c, true)">复制为草稿</button>
              <button v-if="canEdit && c.state !== 'published'" style="margin-left: 6px" :disabled="contractBusy" @click="publishContract(c)">
                发布
              </button>
              <button type="button" class="text-button" @click="downloadContractRules(c)">下载规则 JSON</button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="contractsLoading" class="muted">加载中…</p>
      <p v-else-if="!contracts.length" class="muted">该版本暂无契约</p>

    </section>

    <ChecklistEditor v-if="route.params.productId && tab === 'acceptance'" :project-id="projectId" :version-id="Number(activeVersionId)" :editable="canEdit" />
    <ProductValidationHistory v-if="route.params.productId && activeVersionId && tab === 'history'"
      :project-id="projectId" :product-id="selectedProductId" :version-id="Number(activeVersionId)" />
    <RecipeEditor v-if="canEdit" ref="recipeEditor" :project-id="projectId" :version-id="Number(activeVersionId)" @saved="onRecipeSaved" />
    <div v-if="route.params.productId && tab === 'recipes'" class="card">
      <div class="row"><h3>部署配方与自动检查</h3>
        <button v-if="canEdit" type="button" class="primary" :disabled="!activeVersionId" @click="recipeEditor.open()"><Plus :size="15" />新建配方</button>
      </div>
      <p class="muted">当前版本：{{ versionName(activeVersionId) }}</p>
      <p v-if="recipesLoading" class="muted">加载中…</p>
      <p v-else-if="!recipes.length" class="muted">该版本暂无配方</p>
      <div v-for="recipe in recipes" :key="recipe.id" style="margin-bottom: 14px">
        <h4>
          配方 #{{ recipe.id }} · {{ recipe.name }}
          <StatusBadge :status="recipe.state === 'draft' ? 'DRAFT' : recipe.state" :label="recipe.state === 'published' ? '已发布' : '草稿'" />
        </h4>
        <p class="muted">
          模式 {{ recipe.mode }} · 版本 v{{ recipe.version }} · 步骤 {{ ((recipe.spec || {}).steps || []).length }}
        </p>
        <div v-if="canEdit" class="toolbar">
          <button type="button" @click="recipeEditor.open(recipe)">{{ recipe.state === 'draft' ? '编辑草稿' : '编辑为新版本' }}</button>
          <button type="button" @click="recipeEditor.open(recipe, true)">复制配方</button>
        </div>
        <div v-if="((recipe.spec || {}).checks || []).length" style="overflow-x: auto">
          <table>
            <tr><th>名称</th><th>类型</th><th>期望</th></tr>
            <tr v-for="(check, index) in (recipe.spec || {}).checks" :key="index">
              <td>{{ check.name || `check-${index}` }}</td>
              <td>{{ check.type }}</td>
              <td class="muted">{{ checkExpectation(check) }}</td>
            </tr>
          </table>
        </div>
        <p v-else class="muted">该配方未定义自动检查项</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.row-title { font-weight: 600; color: var(--text); overflow-wrap: break-word; }
.id-col :deep(.text-button), .id-col .text-button { padding-inline: 0; min-height: 28px; }
.version-cell { display: flex; flex-direction: column; gap: 3px; white-space: nowrap; }
.version-cell strong { font-weight: 620; }
.status-with-phase { display: flex; flex-direction: column; align-items: flex-start; gap: 5px; font-size: 12px; }
.product-description { margin-block-start: var(--space-1); font-weight: normal; max-width: 32ch; overflow-wrap: break-word; }
.product-table :deep(table) { min-width: 50rem; }
.artifact-table :deep(table) { min-width: 78rem; }
:is(.product-table, .artifact-table) :deep(thead th),
:is(.product-table, .artifact-table) :deep(.status-badge),
.inventory-date { white-space: nowrap; }
.artifact-table :deep(th[scope="row"]) { min-width: 8rem; }
.artifact-table :deep(.asset-version) { min-width: 8rem; }
.artifact-table :deep(td:nth-child(-n+6)) { white-space: nowrap; }
.artifact-table .row-title { max-width: 16rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.artifact-table .inventory-date { white-space: nowrap; }
.select-col { width: 42px; padding-inline: 12px; }
.select-col input { margin: 0; }
.inventory-actions { flex-wrap: nowrap; min-width: auto; }
.artifact-hash { display: block; max-width: 11rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
#inventory-filter { width: min(16rem, 100%); }
.artifact-upload { display: grid; gap: var(--space-3); }
.artifact-upload > :is(h3, p) { margin: 0; }
.upload-options { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(10rem, 100%), 1fr)); gap: var(--space-3); align-items: end; }
.upload-options > :not(.row) { display: grid; gap: var(--space-2); }
.upload-options :is(label, select) { min-width: 0; width: 100%; }
.upload-digest { overflow-wrap: anywhere; }
.upload-progress-panel { display: grid; gap: 6px; padding: 10px 12px; background: var(--panel-muted); border: 1px solid var(--line); border-radius: var(--r-sm); margin: 0; }
.upload-progress-head { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.upload-progress-detail { margin: 0; font-size: 12px; line-height: 1.45; }
.small-pause-btn { margin-left: auto; min-height: 28px; padding: 3px 10px; font-size: 12px; }
</style>

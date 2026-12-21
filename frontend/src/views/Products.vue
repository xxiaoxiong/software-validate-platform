<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, downloadArtifact, downloadContractRules } from '../api'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { Plus, RefreshCw } from '@lucide/vue'
import ContractEditor from '../components/domain/ContractEditor.vue'
import ContractVersionDiff from '../components/domain/ContractVersionDiff.vue'
import { confirmAction } from '../app/confirm'
import ChecklistEditor from '../components/domain/ChecklistEditor.vue'
import RecipeEditor from '../components/domain/RecipeEditor.vue'
import ArtifactAnalysis from '../components/domain/ArtifactAnalysis.vue'
import ArtifactFilePicker from '../components/domain/ArtifactFilePicker.vue'
import ProductValidationHistory from '../components/domain/ProductValidationHistory.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import { artifactArchitectures, formatTime, validationPhaseLabel } from '../app/presentation'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const tabs = [{ id: 'versions', label: '产品版本' }, { id: 'artifacts', label: '制品' }, { id: 'contracts', label: '部署契约' }, { id: 'recipes', label: '部署配方' },
  { id: 'acceptance', label: '人工验收清单' }, { id: 'history', label: '历史验证' }]
const canEdit = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const canValidate = computed(() => ['admin', 'engineer', 'delivery'].includes(props.user?.role) &&
  ['admin', 'engineer', 'delivery'].includes(props.projectRole))
const tab = ref(tabFromRoute())
const productFilter = ref('')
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

const products = ref([])
const productsLoading = ref(false)
const selectedProductId = computed(() => Number(route.params.productId) || 0)
const filteredProducts = computed(() => {
  const query = productFilter.value.trim().toLowerCase()
  return products.value.filter(product => !query || [product.name, product.description, product.id]
    .some(value => String(value || '').toLowerCase().includes(query)))
})
const productDetail = ref(null)
const productLoading = ref(false)

const artifacts = ref([])
const artifactsLoading = ref(false)
const displayedArtifacts = computed(() => route.params.productId
  ? (versionArtifacts.value[activeVersionId.value] || [])
  : artifacts.value)

const activeVersionId = ref(String(route.query.version || ''))
const contracts = ref([])
const contractsLoading = ref(false)
let contractRequest = 0
const recipes = ref([])
const recipesLoading = ref(false)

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
const transferPhases = { hash: '计算文件 SHA-256', upload: '发送缺失分片', verify: '服务端校验与分析', done: '已归档' }
const replacementMessages = { EXPIRED: '上次上传会话已过期，已开启新的上传。', ABORTED: '上次上传已取消，已开启新的上传。',
  MISSING: '上次暂存不可用，已开启新的上传。' }
const uploading = ref(false)
const uploadResult = ref(null)
const uploadLocked = computed(() => uploading.value || cancellingUpload.value)
const canCancelUpload = computed(() => !cancellingUpload.value && uploadProgress.value?.phase !== 'verify' &&
  (uploading.value || Boolean(uploadSession.value)))

const analyzingId = ref(null)
const analysisArtifact = ref(null)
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

function showAnalysis(artifact, trigger) {
  analysisTrigger = trigger
  analysisArtifact.value = artifact
}

function closeAnalysis() {
  analysisArtifact.value = null
  analysisTrigger?.focus()
  analysisTrigger = null
}

function versionOptions() {
  return productDetail.value ? productDetail.value.versions || [] : []
}

const versionArtifacts = computed(() => {
  const map = {}
  for (const artifact of productDetail.value?.artifacts || artifacts.value) {
    const key = artifact.product_version_id
    if (!key) continue
    if (!map[key]) map[key] = []
    map[key].push(artifact)
  }
  return map
})

function versionArches(versionId) {
  const rows = versionArtifacts.value[versionId] || []
  const set = new Set(rows.flatMap(artifactArchitectures))
  return set.size ? Array.from(set).join(', ') : '—'
}

function versionModes(versionId) {
  const rows = versionArtifacts.value[versionId] || []
  const set = new Set(rows.map((a) => a.deployment_mode).filter(Boolean))
  return set.size ? Array.from(set).join(', ') : '—'
}

function versionName(versionId) {
  for (const product of products.value) {
    if (product.id === selectedProductId.value && productDetail.value) {
      const hit = (productDetail.value.versions || []).find((v) => String(v.id) === String(versionId))
      if (hit) return hit.version
    }
  }
  return versionId ? `#${versionId}` : '未绑定'
}

async function loadProducts() {
  productsLoading.value = true
  try {
    products.value = await api.products(props.projectId)
  } catch (e) {
    handleError(e)
  } finally {
    productsLoading.value = false
  }
}

async function loadProductDetail() {
  if (!selectedProductId.value) {
    productDetail.value = null
    return
  }
  productLoading.value = true
  try {
    const selected = selectedProductId.value
    const detail = await api.product(props.projectId, selected)
    if (selected !== selectedProductId.value) return
    productDetail.value = detail
    const versions = productDetail.value.versions || []
    const hasVersion = versions.some((v) => String(v.id) === String(activeVersionId.value))
    if (!hasVersion) activeVersionId.value = versions.length ? String(versions.at(-1).id) : ''
    await Promise.all([loadContracts(), loadRecipes()])
  } catch (e) {
    handleError(e)
  } finally {
    productLoading.value = false
  }
}

async function loadArtifacts() {
  artifactsLoading.value = true
  try {
    const data = await api.artifacts(props.projectId)
    artifacts.value = data.items || data || []
  } catch (e) {
    handleError(e)
  } finally {
    artifactsLoading.value = false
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
  if (!activeVersionId.value) {
    recipes.value = []
    return
  }
  recipesLoading.value = true
  try {
    recipes.value = await api.recipes(props.projectId, Number(activeVersionId.value), { includeDrafts: canEdit.value })
  } catch (e) {
    handleError(e)
  } finally {
    recipesLoading.value = false
  }
}

async function loadAll() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  await Promise.all([loadProducts(), selectedProductId.value ? loadProductDetail() : loadArtifacts()])
}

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
    await Promise.all([loadProducts(), selectedProductId.value ? loadProductDetail() : Promise.resolve()])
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
  analysisArtifact.value = null
  analysisTrigger = null
  await router.replace({ query: { ...route.query, version: versionId } })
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
    message.value = `上传完成：${result.name}（状态 ${result.state}）`
    upload.value.file = null
    await Promise.all([loadArtifacts(), loadProductDetail()])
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

onBeforeUnmount(() => uploadController?.abort())

async function analyze(artifact) {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  analyzingId.value = artifact.id
  try {
    const result = await api.analyzeArtifact(props.projectId, artifact.id)
    analysisArtifact.value = result
    const index = artifacts.value.findIndex((a) => a.id === result.id)
    if (index >= 0) artifacts.value[index] = result
    if (productDetail.value) productDetail.value.artifacts = productDetail.value.artifacts.map(item => item.id === result.id ? result : item)
    message.value = `制品 #${result.id} 分析完成：${result.state}`
  } catch (e) {
    handleError(e)
  } finally {
    analyzingId.value = null
  }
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
watch(selectedProductId, () => {
  activeVersionId.value = String(route.query.version || '')
  productDetail.value = null
  analysisArtifact.value = null
  analysisTrigger = null
  loadAll()
})
onMounted(loadAll)
</script>

<template>
  <div>
    <PageHeader :title="route.params.productId ? (productDetail?.name || '产品详情') : '产品与制品'"
      :description="route.params.productId ? (productDetail?.description || '') : '为产品版本维护制品、部署契约、配方与验证记录。'">
      <template #actions>
        <RouterLink v-if="route.params.productId" class="button" :to="{ name: 'products', params: { projectId } }">返回产品列表</RouterLink>
        <button type="button" @click="loadAll"><RefreshCw :size="15" />刷新</button>
        <button v-if="!route.params.productId && canEdit" class="primary" @click="openProductForm()"><Plus :size="16" />新建产品</button>
        <button v-if="route.params.productId && productDetail && canEdit" type="button" @click="openProductForm(productDetail)">编辑产品</button>
        <button v-if="route.params.productId && productDetail && canEdit" :class="{ primary: !activeVersionId }" @click="versionDialog.showModal()"><Plus :size="16" />新增版本</button>
        <RouterLink v-if="productDetail && activeVersionId && canValidate" class="button primary"
          :to="{ name: 'wizard', params: { projectId }, query: { new: '1', source_product: selectedProductId, source_version: activeVersionId } }">用此版本发起验证</RouterLink>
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
    <section v-if="!route.params.productId && tab === 'versions'" class="card" aria-label="产品清单">
      <div class="toolbar"><label for="product-filter">查找产品</label><input id="product-filter" v-model="productFilter" placeholder="名称、描述或 ID" /></div>
      <StatePanel v-if="productsLoading" kind="loading" title="正在读取产品" />
      <StatePanel v-else-if="!filteredProducts.length" :title="products.length ? '没有匹配的产品' : '暂无产品'" />
      <DataTable v-else label="产品及最近版本">
        <thead><tr><th scope="col">产品</th><th scope="col">版本数</th><th scope="col">最近版本</th><th scope="col">架构</th><th scope="col">部署方式</th><th scope="col">验证状态</th><th scope="col">操作</th></tr></thead>
        <tbody>
          <tr v-for="p in filteredProducts" :key="p.id">
            <th scope="row">{{ p.name }}<div v-if="p.description" class="muted product-description">{{ p.description }}</div></th>
            <td>{{ p.version_count }}</td>
            <td>{{ p.latest_version?.version || '暂无版本' }}
              <div v-if="p.latest_version" class="muted"><time :datetime="p.latest_version.created_at">{{ formatTime(p.latest_version.created_at) }}</time></div>
            </td>
            <td>{{ p.architectures?.join('、') || '未识别' }}</td>
            <td>{{ p.deployment_modes?.map(mode => ({ docker: 'Docker', native: '原生' })[mode] || mode).join('、') || '—' }}</td>
            <td><StatusBadge :status="p.validation_status || 'UNVERIFIED'" /><div v-if="p.validation_phase" class="muted">{{ validationPhaseLabel[p.validation_phase] }}</div></td>
            <td>
              <RouterLink :to="{ name: 'product-detail', params: { projectId, productId: p.id }, query: { version: p.latest_version?.id } }">管理产品</RouterLink>
            </td>
          </tr>
        </tbody>
      </DataTable>
    </section>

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
            <td>{{ (versionArtifacts[v.id] || []).length }}</td>
            <td class="muted">{{ versionArches(v.id) }}</td>
            <td class="muted">{{ versionModes(v.id) }}</td>
            <td>
              <button @click="chooseVersion(v.id)">
                {{ String(v.id) === String(activeVersionId) ? '已选中' : '选择' }}
              </button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="!productDetail.versions.length" class="muted">该产品暂无版本</p>
      <p class="muted">产品版本本身不存储架构/部署模式，二者随制品记录并按版本汇总展示。</p>
    </div>

    <div v-if="tab === 'artifacts' && canEdit" class="card artifact-upload">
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
          <button type="button" class="primary" :disabled="uploadLocked || !upload.file" @click="submitUpload">{{ uploading ? '上传中…' : uploadFailure ? '重试上传' : '上传' }}</button>
          <button v-if="canCancelUpload" type="button" @click="cancelUpload">取消上传</button>
        </div>
      </div>
      <div v-if="uploadProgress" class="transfer-progress" role="status">
        <strong>{{ transferPhases[uploadProgress.phase] }}</strong>
        <span v-if="uploadProgress.resumed" class="muted">从服务端已收分片继续</span>
        <progress v-if="uploadProgress.phase !== 'verify'" :value="uploadProgress.bytes" :max="uploadProgress.total" aria-label="当前阶段进度"></progress>
        <progress v-else aria-label="等待服务端检验"></progress>
        <span v-if="uploadProgress.phase !== 'verify'" class="muted">{{ fmtSize(uploadProgress.bytes) }} / {{ fmtSize(uploadProgress.total) }}</span>
        <button v-if="uploading && uploadProgress.phase !== 'verify'" type="button" @click="uploadController.abort()">暂停</button>
      </div>
      <p v-if="uploadProgress?.digest && !uploadResult" class="muted upload-digest">SHA-256 <code>{{ uploadProgress.digest }}</code></p>
      <p v-if="uploadProgress?.replacement && replacementMessages[uploadProgress.replacement]" class="muted" role="status">{{ replacementMessages[uploadProgress.replacement] }}</p>
      <p v-if="uploadPaused" class="muted">上传已暂停，可用同一文件及相同绑定继续。</p>
      <p v-if="uploadNotice" class="muted" role="status">{{ uploadNotice }}</p>
      <p v-if="uploadFailure" class="inline-error" role="alert">{{ uploadFailure }}</p>
      <div v-if="uploadResult" style="margin-top: 8px">
        <p>
          制品 #{{ uploadResult.id }} · {{ uploadResult.name }}
          <span class="badge" :class="uploadResult.state" style="margin-left: 8px">{{ uploadResult.state }}</span>
        </p>
        <p class="muted">
          类型 {{ uploadResult.kind }} · 架构 {{ artifactArchitectures(uploadResult).join('、') || '未识别' }} · OS {{ uploadResult.os_family || '未识别' }}
          · 部署模式 {{ uploadResult.deployment_mode || '未指定' }} · 大小 {{ fmtSize(uploadResult.size_bytes) }}
        </p>
        <p class="muted" style="word-break: break-all">SHA-256 {{ uploadResult.sha256 }}</p>
        <p class="muted">创建时间 {{ uploadResult.created_at }}</p>
      </div>
    </div>

    <ArtifactAnalysis v-if="tab === 'artifacts' && analysisArtifact" :artifact="analysisArtifact" @close="closeAnalysis" />
    <div v-if="tab === 'artifacts'" class="card">
      <h3>制品列表</h3>
      <div style="overflow-x: auto">
        <table>
          <tr>
            <th>ID</th><th>名称</th><th>类型</th><th>架构</th><th>部署模式</th><th>大小</th>
            <th>SHA-256</th><th>状态</th><th>产品版本</th><th>创建时间</th><th>操作</th>
          </tr>
          <tr v-for="a in displayedArtifacts" :key="a.id">
            <td>{{ a.id }}</td>
            <td>{{ a.name }}</td>
            <td>{{ a.kind }}</td>
            <td>{{ artifactArchitectures(a).join('、') || '未识别' }}</td>
            <td>{{ a.deployment_mode || '—' }}</td>
            <td>{{ fmtSize(a.size_bytes) }}</td>
            <td class="muted" style="word-break: break-all; max-width: 240px">{{ a.sha256 }}</td>
            <td><span class="badge" :class="a.state">{{ a.state }}</span></td>
            <td class="muted">{{ versionName(a.product_version_id) }}</td>
            <td class="muted">{{ a.created_at }}</td>
            <td>
              <button v-if="canEdit" :disabled="analyzingId === a.id" @click="analyze(a)">
                {{ analyzingId === a.id ? '分析中…' : '重新分析' }}
              </button>
              <button style="margin-left: 6px" @click="showAnalysis(a, $event.currentTarget)">查看分析</button>
              <button style="margin-left: 6px" @click="download(a)">下载</button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="artifactsLoading" class="muted">加载中…</p>
      <p v-else-if="!displayedArtifacts.length" class="muted">暂无制品</p>
    </div>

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
.product-description { margin-block-start: var(--space-1); font-weight: normal; max-width: 28ch; overflow-wrap: anywhere; }
.artifact-upload { display: grid; gap: var(--space-3); }
.artifact-upload > :is(h3, p) { margin: 0; }
.upload-options { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(10rem, 100%), 1fr)); gap: var(--space-3); align-items: end; }
.upload-options > :not(.row) { display: grid; gap: var(--space-1); }
.upload-options :is(label, select) { min-width: 0; width: 100%; }
.upload-digest { overflow-wrap: anywhere; }
</style>

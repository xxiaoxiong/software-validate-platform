<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, downloadArtifact, downloadContractRules } from '../api'
import { RouterLink, useRoute } from 'vue-router'
import { Plus, RefreshCw } from '@lucide/vue'
import ContractEditor from '../components/domain/ContractEditor.vue'
import ContractVersionDiff from '../components/domain/ContractVersionDiff.vue'
import { confirmAction } from '../app/confirm'
import ChecklistEditor from '../components/domain/ChecklistEditor.vue'
import RecipeEditor from '../components/domain/RecipeEditor.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import { formatTime } from '../app/presentation'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const canEdit = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const tab = ref(route.query.tab === 'artifacts' ? 'artifacts' : 'versions')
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
  message.value = '已发布配方 #' + recipe.id + ' · v' + recipe.version
  await loadRecipes()
}
const tabs = [{ id: 'versions', label: '产品版本' }, { id: 'artifacts', label: '制品' }, { id: 'contracts', label: '部署契约' }, { id: 'recipes', label: '部署配方' }, { id: 'acceptance', label: '人工验收清单' }]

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
const selectedProductId = ref('')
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

const activeVersionId = ref('')
const contracts = ref([])
const contractsLoading = ref(false)
let contractRequest = 0
const recipes = ref([])
const recipesLoading = ref(false)

const productForm = ref({ name: '', description: '' })
const versionForm = ref({ version: '', notes: '' })

const upload = ref({ file: null, kind: '', deploymentMode: '', productVersionId: '' })
const uploadProgress = ref(null)
const uploadPaused = ref(false)
let uploadController
const transferPhases = { hash: '计算文件 SHA-256', upload: '发送缺失分片', verify: '服务端校验与分析', done: '已归档' }
const uploading = ref(false)
const uploadResult = ref(null)

const analyzingId = ref(null)
const analysisArtifact = ref(null)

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

function versionOptions() {
  return productDetail.value ? productDetail.value.versions || [] : []
}

const versionArtifacts = computed(() => {
  const map = {}
  for (const artifact of artifacts.value) {
    const key = artifact.product_version_id
    if (!key) continue
    if (!map[key]) map[key] = []
    map[key].push(artifact)
  }
  return map
})

function versionArches(versionId) {
  const rows = versionArtifacts.value[versionId] || []
  const set = new Set(rows.map((a) => a.arch).filter(Boolean))
  return set.size ? Array.from(set).join(', ') : '—'
}

function versionModes(versionId) {
  const rows = versionArtifacts.value[versionId] || []
  const set = new Set(rows.map((a) => a.deployment_mode).filter(Boolean))
  return set.size ? Array.from(set).join(', ') : '—'
}

function versionName(versionId) {
  for (const product of products.value) {
    if (String(product.id) === String(selectedProductId.value) && productDetail.value) {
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
    if (!selectedProductId.value && products.value.length) {
      selectedProductId.value = String(products.value[0].id)
    }
    const exists = products.value.some((p) => String(p.id) === String(selectedProductId.value))
    if (!exists) {
      selectedProductId.value = products.value.length ? String(products.value[0].id) : ''
      productDetail.value = null
      activeVersionId.value = ''
      contracts.value = []
      recipes.value = []
    }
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
    productDetail.value = await api.product(props.projectId, Number(selectedProductId.value))
    const versions = productDetail.value.versions || []
    const hasVersion = versions.some((v) => String(v.id) === String(activeVersionId.value))
    if (!hasVersion) activeVersionId.value = versions.length ? String(versions[0].id) : ''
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
    recipes.value = await api.recipes(props.projectId, Number(activeVersionId.value))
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
  await loadProducts()
  await Promise.all([loadProductDetail(), loadArtifacts()])
}

async function selectProduct(product) {
  selectedProductId.value = String(product.id)
  activeVersionId.value = ''
  await loadProductDetail()
}

async function createProduct() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  if (!productForm.value.name.trim()) {
    error.value = '请填写产品名称'
    return
  }
  try {
    const data = await api.createProduct(props.projectId, {
      name: productForm.value.name.trim(),
      description: productForm.value.description.trim()
    })
    message.value = `已创建产品 #${data.id} ${data.name}`
    productForm.value = { name: '', description: '' }
    selectedProductId.value = String(data.id)
    await loadProducts()
    await Promise.all([loadProductDetail(), loadArtifacts()])
  } catch (e) {
    handleError(e)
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
  await Promise.all([loadContracts(), loadRecipes()])
}

function onFileChange(event) {
  upload.value.file = event.target.files && event.target.files[0] ? event.target.files[0] : null
  uploadProgress.value = null
  uploadResult.value = null
}

async function submitUpload() {
  if (uploading.value) return
  uploadPaused.value = false
  const controller = new AbortController()
  uploadController = controller
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  uploadResult.value = null
  if (!upload.value.file) {
    error.value = '请选择要上传的制品文件'
    return
  }
  uploading.value = true
  uploadProgress.value = null
  try {
    const result = await api.uploadArtifact(props.projectId, upload.value.file, {
      kind: upload.value.kind,
      userId: props.user?.id,
      signal: controller.signal,
      productVersionId: upload.value.productVersionId ? Number(upload.value.productVersionId) : null,
      deploymentMode: upload.value.deploymentMode,
      onProgress: (progress) => {
        uploadProgress.value = progress
      }
    })
    uploadResult.value = result
    message.value = `上传完成：${result.name}（状态 ${result.state}）`
    upload.value.file = null
    await Promise.all([loadArtifacts(), loadProductDetail()])
  } catch (e) {
    if (controller.signal.aborted) uploadPaused.value = true
    else handleError(e)
  } finally {
    uploading.value = false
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

onMounted(async () => {
  await loadAll()
  const productId = Number(route.params.productId)
  if (productId) await selectProduct({ id: productId })
})
</script>

<template>
  <div>
    <PageHeader :title="route.params.productId ? (productDetail?.name || '产品详情') : '产品与制品'"
      description="为产品版本维护制品、部署契约、配方与分析证据。">
      <template #actions>
        <RouterLink v-if="route.params.productId" class="button" :to="{ name: 'products', params: { projectId } }">返回产品列表</RouterLink>
        <button type="button" @click="loadAll"><RefreshCw :size="15" />刷新</button>
        <button v-if="!route.params.productId && canEdit" class="primary" @click="productDialog.showModal()"><Plus :size="16" />新建产品</button>
        <button v-if="route.params.productId && productDetail && canEdit" class="primary" @click="versionDialog.showModal()"><Plus :size="16" />新增版本</button>
      </template>
    </PageHeader>
    <dialog v-if="canEdit" ref="productDialog" class="confirm-dialog" aria-labelledby="product-dialog-title">
      <form class="dialog-form" @submit.prevent="async () => { await createProduct(); if (!error) productDialog.close() }">
        <h2 id="product-dialog-title">新建产品</h2>
        <label for="product-name">产品名称</label><input id="product-name" v-model.trim="productForm.name" required maxlength="160" autofocus />
        <label for="product-description">描述（可选）</label><textarea id="product-description" v-model.trim="productForm.description" rows="3" />
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions"><button type="button" @click="productDialog.close()">取消</button><button class="primary">新建产品</button></div>
      </form>
    </dialog>
    <dialog v-if="canEdit" ref="versionDialog" class="confirm-dialog" aria-labelledby="version-dialog-title">
      <form class="dialog-form" @submit.prevent="async () => { await createVersion(); if (!error) versionDialog.close() }">
        <h2 id="version-dialog-title">新增版本</h2>
        <label for="version-name">版本号</label><input id="version-name" v-model.trim="versionForm.version" required maxlength="100" autofocus />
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
      <button :aria-pressed="tab === 'versions'" @click="tab = 'versions'">产品列表</button>
      <button :aria-pressed="tab === 'artifacts'" @click="tab = 'artifacts'">项目制品</button>
    </nav>
    <div v-if="!route.params.productId && tab === 'versions'" class="card">
      <div class="toolbar"><label for="product-filter">查找产品</label><input id="product-filter" v-model="productFilter" placeholder="名称、描述或 ID" /></div>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>名称</th><th>描述</th><th>创建时间</th><th>操作</th></tr>
          <tr v-for="p in filteredProducts" :key="p.id">
            <td>{{ p.id }}</td>
            <td>{{ p.name }}</td>
            <td class="muted">{{ p.description || '—' }}</td>
            <td class="muted"><time :datetime="p.created_at">{{ formatTime(p.created_at) }}</time></td>
            <td>
              <RouterLink :to="{ name: 'product-detail', params: { projectId, productId: p.id } }">管理产品</RouterLink>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="productsLoading" class="muted">加载中…</p>
      <p v-else-if="!products.length" class="muted">暂无产品</p>
    </div>

    <div v-if="route.params.productId && productLoading" class="card"><p class="muted">产品详情加载中…</p></div>
    <nav v-if="route.params.productId && productDetail" class="section-nav" aria-label="产品版本资产">
      <button v-for="item in tabs" :key="item.id" :aria-pressed="tab === item.id" :disabled="item.id !== 'versions' && !activeVersionId" @click="tab = item.id">{{ item.label }}</button>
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

    <div v-if="tab === 'artifacts' && canEdit" class="card">
      <h3>上传制品</h3>
      <div class="row" style="margin-bottom: 8px">
        <input type="file" aria-label="选择制品文件" :disabled="uploading" @change="onFileChange" />
        <select v-model="upload.kind">
          <option value="">类型（自动推断）</option>
          <option v-for="k in KINDS" :key="k" :value="k">{{ k }}</option>
        </select>
        <select v-model="upload.deploymentMode">
          <option value="">部署模式（未指定）</option>
          <option value="docker">docker</option>
          <option value="native">native</option>
        </select>
        <select v-model="upload.productVersionId">
          <option value="">不绑定产品版本</option>
          <option v-for="v in versionOptions()" :key="v.id" :value="String(v.id)">{{ v.version }}</option>
        </select>
        <button class="primary" :disabled="uploading" @click="submitUpload">
          {{ uploading ? '上传中…' : '上传' }}
        </button>
      </div>
      <div v-if="uploadProgress" class="transfer-progress" role="status">
        <strong>{{ transferPhases[uploadProgress.phase] }}</strong>
        <span v-if="uploadProgress.resumed" class="muted">从服务端已收分片继续</span>
        <progress v-if="uploadProgress.phase !== 'verify'" :value="uploadProgress.bytes" :max="uploadProgress.total" aria-label="当前阶段进度"></progress>
        <progress v-else aria-label="等待服务端检验"></progress>
        <span v-if="uploadProgress.phase !== 'verify'" class="muted">{{ fmtSize(uploadProgress.bytes) }} / {{ fmtSize(uploadProgress.total) }}</span>
        <button v-if="uploading && uploadProgress.phase !== 'verify'" type="button" @click="uploadController.abort()">暂停</button>
      </div>
      <p class="muted" v-if="uploadPaused">上传已暂停，可用同一文件及相同绑定继续。</p>
      <p class="muted">刷新后重新选择同一文件和相同绑定。平台核对摘要后，仅发送服务端未收到的分片。</p>
      <div v-if="uploadResult" style="margin-top: 8px">
        <p>
          制品 #{{ uploadResult.id }} · {{ uploadResult.name }}
          <span class="badge" :class="uploadResult.state" style="margin-left: 8px">{{ uploadResult.state }}</span>
        </p>
        <p class="muted">
          kind {{ uploadResult.kind }} · 架构 {{ uploadResult.arch || '未识别' }} · OS {{ uploadResult.os_family || '未识别' }}
          · 部署模式 {{ uploadResult.deployment_mode || '未指定' }} · 大小 {{ fmtSize(uploadResult.size_bytes) }}
        </p>
        <p class="muted" style="word-break: break-all">SHA-256 {{ uploadResult.sha256 }}</p>
        <p class="muted">创建时间 {{ uploadResult.created_at }}</p>
      </div>
    </div>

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
            <td>{{ a.arch || '—' }}</td>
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
              <button style="margin-left: 6px" @click="analysisArtifact = a">查看分析</button>
              <button style="margin-left: 6px" @click="download(a)">下载</button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="artifactsLoading" class="muted">加载中…</p>
      <p v-else-if="!displayedArtifacts.length" class="muted">暂无制品</p>
    </div>

    <div v-if="tab === 'artifacts' && analysisArtifact" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>制品分析 · #{{ analysisArtifact.id }} {{ analysisArtifact.name }}</h3>
        <button @click="analysisArtifact = null">关闭</button>
      </div>
      <p>
        分析状态
        <span class="badge" :class="(analysisArtifact.analysis || {}).status === 'OK' ? 'VERIFIED' : 'PENDING'">
          {{ (analysisArtifact.analysis || {}).status || '—' }}
        </span>
        <span class="muted">
          · 架构 {{ (analysisArtifact.analysis || {}).architecture || '未识别' }}
          · OS {{ (analysisArtifact.analysis || {}).os || '未识别' }}
          · 分析器 {{ (analysisArtifact.analysis || {}).analyzer_version || '—' }}
        </span>
      </p>
      <div v-if="((analysisArtifact.analysis || {}).errors || []).length">
        <h4 style="color: var(--fail)">错误</h4>
        <ul>
          <li v-for="(item, i) in (analysisArtifact.analysis || {}).errors" :key="i">{{ item }}</li>
        </ul>
      </div>
      <div v-if="((analysisArtifact.analysis || {}).warnings || []).length">
        <h4 style="color: var(--warn)">警告</h4>
        <ul>
          <li v-for="(item, i) in (analysisArtifact.analysis || {}).warnings" :key="i">{{ item }}</li>
        </ul>
      </div>
      <p v-if="!((analysisArtifact.analysis || {}).errors || []).length && !((analysisArtifact.analysis || {}).warnings || []).length" class="muted">
        无错误与警告
      </p>
      <h4>解析明细</h4>
      <pre>{{ JSON.stringify((analysisArtifact.analysis || {}).details || {}, null, 2) }}</pre>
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
          <StatusBadge :status="recipe.state" :label="recipe.state === 'published' ? '已发布' : recipe.state" />
        </h4>
        <p class="muted">
          模式 {{ recipe.mode }} · 版本 v{{ recipe.version }} · 步骤 {{ ((recipe.spec || {}).steps || []).length }}
        </p>
        <div v-if="canEdit" class="toolbar">
          <button type="button" @click="recipeEditor.open(recipe)">编辑为新版本</button>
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

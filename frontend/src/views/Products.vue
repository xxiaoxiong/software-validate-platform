<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, getToken } from '../api'

const props = defineProps({ projectId: Number })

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
const productDetail = ref(null)
const productLoading = ref(false)

const artifacts = ref([])
const artifactsLoading = ref(false)

const activeVersionId = ref('')
const contracts = ref([])
const contractsLoading = ref(false)
const recipes = ref([])
const recipesLoading = ref(false)

const productForm = ref({ name: '', description: '' })
const versionForm = ref({ version: '', notes: '' })

const upload = ref({ file: null, kind: '', deploymentMode: '', productVersionId: '' })
const uploadProgress = ref(0)
const uploading = ref(false)
const uploadResult = ref(null)

const analyzingId = ref(null)
const analysisArtifact = ref(null)

const newRules = ref('')
const editContractId = ref(null)
const editContractVersion = ref('')
const editRules = ref('')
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
  if (!activeVersionId.value) {
    contracts.value = []
    return
  }
  contractsLoading.value = true
  try {
    contracts.value = await api.contracts(props.projectId, Number(activeVersionId.value))
  } catch (e) {
    handleError(e)
  } finally {
    contractsLoading.value = false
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
  editContractId.value = null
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
  editContractId.value = null
  await Promise.all([loadContracts(), loadRecipes()])
}

function onFileChange(event) {
  upload.value.file = event.target.files && event.target.files[0] ? event.target.files[0] : null
  uploadProgress.value = 0
  uploadResult.value = null
}

async function submitUpload() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  uploadResult.value = null
  if (!upload.value.file) {
    error.value = '请选择要上传的制品文件'
    return
  }
  uploading.value = true
  uploadProgress.value = 0
  try {
    const result = await api.uploadArtifact(props.projectId, upload.value.file, {
      kind: upload.value.kind,
      productVersionId: upload.value.productVersionId ? Number(upload.value.productVersionId) : null,
      deploymentMode: upload.value.deploymentMode,
      onProgress: (percent) => {
        uploadProgress.value = percent
      }
    })
    uploadProgress.value = 100
    uploadResult.value = result
    message.value = `上传完成：${result.name}（状态 ${result.state}）`
    upload.value.file = null
    await Promise.all([loadArtifacts(), loadProductDetail()])
  } catch (e) {
    handleError(e)
  } finally {
    uploading.value = false
  }
}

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
    const resp = await fetch(api.artifactDownloadUrl(props.projectId, artifact.id), {
      headers: { Authorization: `Bearer ${getToken()}` }
    })
    if (!resp.ok) throw new Error(`${resp.status} 下载失败`)
    const blob = await resp.blob()
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = artifact.name
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch (e) {
    handleError(e)
  }
}

function parseRules(text, label) {
  if (!text.trim()) throw new Error(`${label}：请填写规则 JSON 数组`)
  let parsed
  try {
    parsed = JSON.parse(text)
  } catch (e) {
    throw new Error(`${label}：JSON 解析失败 - ${e.message}`)
  }
  if (!Array.isArray(parsed) || !parsed.length) throw new Error(`${label}：规则必须是非空数组`)
  return parsed
}

async function createContract() {
  contractError.value = ''
  error.value = ''
  message.value = ''
  if (!activeVersionId.value) {
    contractError.value = '请先选择产品版本'
    return
  }
  contractBusy.value = true
  try {
    const rules = parseRules(newRules.value, '创建契约')
    const data = await api.createContract(props.projectId, Number(activeVersionId.value), { rules })
    message.value = `已创建契约 v${data.version}（${data.state}）`
    newRules.value = ''
    await loadContracts()
  } catch (e) {
    contractError.value = describeError(e)
  } finally {
    contractBusy.value = false
  }
}

function startEdit(contract) {
  contractError.value = ''
  editContractId.value = contract.id
  editContractVersion.value = contract.version
  editRules.value = JSON.stringify(contract.rules || [], null, 2)
}

function cancelEdit() {
  editContractId.value = null
  editContractVersion.value = ''
  editRules.value = ''
}

async function saveContract() {
  contractError.value = ''
  error.value = ''
  message.value = ''
  if (!editContractId.value) return
  contractBusy.value = true
  try {
    const rules = parseRules(editRules.value, '保存契约')
    await api.saveContract(props.projectId, editContractId.value, { rules })
    message.value = `契约 v${editContractVersion.value} 已保存`
    editContractId.value = null
    editContractVersion.value = ''
    editRules.value = ''
    await loadContracts()
  } catch (e) {
    contractError.value = describeError(e)
  } finally {
    contractBusy.value = false
  }
}

async function publishContract(contract) {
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

onMounted(loadAll)
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>产品与制品</h2>
      <button @click="loadAll">刷新</button>
    </div>
    <p v-if="error" style="color: var(--fail)">{{ error }}</p>
    <p v-if="message" class="muted">{{ message }}</p>
    <p v-if="permissionDenied" class="muted">
      仅 engineer 及以上角色可创建产品/版本、上传与重新分析制品、维护契约；请切换账号或联系管理员授权。
    </p>

    <div class="card">
      <h3>产品</h3>
      <div class="row" style="margin-bottom: 8px">
        <input v-model="productForm.name" placeholder="产品名称（必填）" />
        <input v-model="productForm.description" placeholder="描述（可选）" style="min-width: 240px" />
        <button class="primary" @click="createProduct">新建产品</button>
      </div>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>名称</th><th>描述</th><th>创建时间</th><th>操作</th></tr>
          <tr v-for="p in products" :key="p.id">
            <td>{{ p.id }}</td>
            <td>{{ p.name }}</td>
            <td class="muted">{{ p.description || '—' }}</td>
            <td class="muted">{{ p.created_at }}</td>
            <td>
              <button :disabled="String(p.id) === String(selectedProductId)" @click="selectProduct(p)">
                {{ String(p.id) === String(selectedProductId) ? '已选中' : '选中' }}
              </button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="productsLoading" class="muted">加载中…</p>
      <p v-else-if="!products.length" class="muted">暂无产品</p>
    </div>

    <div v-if="productLoading" class="card"><p class="muted">产品详情加载中…</p></div>
    <div v-else-if="productDetail" class="card">
      <h3>版本 · {{ productDetail.name }}</h3>
      <div class="row" style="margin-bottom: 8px">
        <input v-model="versionForm.version" placeholder="版本号（必填）" />
        <input v-model="versionForm.notes" placeholder="备注（可选）" style="min-width: 240px" />
        <button class="primary" @click="createVersion">新增版本</button>
      </div>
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
                {{ String(v.id) === String(activeVersionId) ? '管理契约/配方' : '选择' }}
              </button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="!productDetail.versions.length" class="muted">该产品暂无版本</p>
      <p class="muted">产品版本本身不存储架构/部署模式，二者随制品记录并按版本汇总展示。</p>
    </div>

    <div class="card">
      <h3>上传制品</h3>
      <div class="row" style="margin-bottom: 8px">
        <input type="file" @change="onFileChange" />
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
      <div v-if="uploading || uploadProgress" class="row">
        <div style="flex: 1; height: 10px; background: #e2e8f0; border-radius: 999px; overflow: hidden">
          <div
            :style="{ width: `${uploadProgress}%`, height: '100%', background: 'var(--brand)', transition: 'width .2s' }"
          ></div>
        </div>
        <span class="muted">{{ uploadProgress }}%</span>
      </div>
      <p class="muted">上传采用分片会话（按服务端 chunk_size 切分），完成后服务端校验 SHA-256 并做静态分析。</p>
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

    <div class="card">
      <h3>制品列表</h3>
      <div style="overflow-x: auto">
        <table>
          <tr>
            <th>ID</th><th>名称</th><th>类型</th><th>架构</th><th>部署模式</th><th>大小</th>
            <th>SHA-256</th><th>状态</th><th>产品版本</th><th>创建时间</th><th>操作</th>
          </tr>
          <tr v-for="a in artifacts" :key="a.id">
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
              <button :disabled="analyzingId === a.id" @click="analyze(a)">
                {{ analyzingId === a.id ? '分析中…' : '重新分析' }}
              </button>
              <button style="margin-left: 6px" @click="analysisArtifact = a">查看分析</button>
              <button style="margin-left: 6px" @click="download(a)">下载</button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="artifactsLoading" class="muted">加载中…</p>
      <p v-else-if="!artifacts.length" class="muted">暂无制品</p>
    </div>

    <div v-if="analysisArtifact" class="card">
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

    <div class="card">
      <h3>契约规则</h3>
      <div class="row" style="margin-bottom: 8px">
        <select v-model="activeVersionId" @change="chooseVersion(activeVersionId)">
          <option value="">选择产品版本</option>
          <option v-for="v in versionOptions()" :key="v.id" :value="String(v.id)">{{ v.version }}</option>
        </select>
        <span class="muted">契约按产品版本维护，发布后不可原位修改。</span>
      </div>
      <p v-if="contractError" style="color: var(--fail)">{{ contractError }}</p>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>版本</th><th>状态</th><th>规则数</th><th>内容 SHA-256</th><th>发布时间</th><th>操作</th></tr>
          <tr v-for="c in contracts" :key="c.id">
            <td>{{ c.id }}</td>
            <td>v{{ c.version }}</td>
            <td><span class="badge" :class="c.state === 'published' ? 'VERIFIED' : 'PENDING'">{{ c.state }}</span></td>
            <td>{{ (c.rules || []).length }}</td>
            <td class="muted" style="word-break: break-all; max-width: 220px">{{ c.content_sha256 || '—' }}</td>
            <td class="muted">{{ c.published_at || '—' }}</td>
            <td>
              <button v-if="c.state === 'draft'" :disabled="contractBusy" @click="startEdit(c)">编辑</button>
              <button style="margin-left: 6px" :disabled="contractBusy || c.state === 'published'" @click="publishContract(c)">
                {{ c.state === 'published' ? '已发布' : '发布' }}
              </button>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="contractsLoading" class="muted">加载中…</p>
      <p v-else-if="!contracts.length" class="muted">该版本暂无契约</p>

      <div v-if="editContractId" style="margin-top: 12px">
        <h4>编辑契约 #{{ editContractId }}（仅草稿可编辑）</h4>
        <textarea v-model="editRules" rows="8" style="width: 100%; font-family: Consolas, monospace; font-size: 12px"></textarea>
        <div class="row" style="margin-top: 6px">
          <button class="primary" :disabled="contractBusy" @click="saveContract">保存</button>
          <button @click="cancelEdit">取消</button>
        </div>
      </div>

      <div style="margin-top: 12px">
        <h4>创建契约草稿</h4>
        <textarea
          v-model="newRules"
          rows="8"
          style="width: 100%; font-family: Consolas, monospace; font-size: 12px"
          placeholder='[{"id":"GLIBC-MIN","title":"glibc 最低版本","fact_key":"lib.glibc","operator":"gte_version","expected":"2.28","severity":"blocker"}]'
        ></textarea>
        <div class="row" style="margin-top: 6px">
          <button class="primary" :disabled="contractBusy || !activeVersionId" @click="createContract">创建草稿</button>
          <span class="muted">规则字段：id / fact_key 或 builtin / operator / severity / expected。</span>
        </div>
      </div>
    </div>

    <div class="card">
      <h3>部署配方与检查清单</h3>
      <p class="muted">当前版本：{{ versionName(activeVersionId) }}</p>
      <p v-if="recipesLoading" class="muted">加载中…</p>
      <p v-else-if="!recipes.length" class="muted">该版本暂无配方</p>
      <div v-for="recipe in recipes" :key="recipe.id" style="margin-bottom: 14px">
        <h4>
          配方 #{{ recipe.id }} · {{ recipe.name }}
          <span class="badge" :class="recipe.state === 'published' ? 'VERIFIED' : 'PENDING'" style="margin-left: 6px">
            {{ recipe.state }}
          </span>
        </h4>
        <p class="muted">
          模式 {{ recipe.mode }} · 版本 v{{ recipe.version }} · 步骤 {{ ((recipe.spec || {}).steps || []).length }}
        </p>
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

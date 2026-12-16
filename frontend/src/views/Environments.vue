<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { FileUp, Plus, RefreshCw } from '@lucide/vue'
import StatePanel from '../components/ui/StatePanel.vue'
import { formatTime } from '../app/presentation'
import { api } from '../api'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const detailId = Number(route.params.snapshotId) || null
const editingRoles = new Set(['admin', 'engineer', 'delivery'])
const canEdit = computed(() => editingRoles.has(props.projectRole) && editingRoles.has(props.user?.role))
const section = ref('snapshots')
const customerDialog = ref(null)
const importDialog = ref(null)
const snapshotFilter = ref('')
const tabs = [{ id: 'snapshots', label: '环境快照' }, { id: 'profiles', label: '环境档案' },
  { id: 'customers', label: '客户' }, { id: 'diff', label: '快照差异' }]

const DOMAINS = [
  { key: 'cpu', label: 'CPU 与内存' },
  { key: 'os', label: '操作系统' },
  { key: 'lib', label: '运行库' },
  { key: 'container', label: '容器运行时' },
  { key: 'storage', label: '存储' },
  { key: 'network', label: '网络' },
  { key: 'security', label: '安全' },
  { key: 'param', label: '系统参数' },
  { key: 'external', label: '外部依赖' }
]

const customers = ref([])
const customersLoading = ref(false)
const customerForm = ref({ name: '', code: '' })

const profiles = ref([])
const profilesLoading = ref(false)
const profileDetail = ref(null)
const profileFacts = ref([])
const profileLoading = ref(false)
const profileError = ref('')
const factSearch = ref('')

const snapshots = ref([])
const snapshotTotal = ref(0)
const snapshotsLoading = ref(false)
const snapshotDetail = ref(null)
const snapshotRawText = ref('')
const snapshotRawLoading = ref(false)
const snapshotDetailError = ref('')
const snapshotSearch = ref('')
const filteredSnapshots = computed(() => {
  const query = snapshotFilter.value.trim().toLowerCase()
  return snapshots.value.filter(row => !query || [row.id, row.anonymous_host_alias, row.report_id]
    .some(value => String(value || '').toLowerCase().includes(query)))
})
const domainFilter = ref('')

const importFile = ref(null)
const importHostAlias = ref('')
const importCustomerId = ref('')
const importing = ref(false)
const importResult = ref(null)

const diffBaseId = ref('')
const diffTargetId = ref('')
const diffResult = ref(null)
const diffLoading = ref(false)
const diffError = ref('')
const diffMode = ref('')
const diffStatus = ref('')
const diffQuery = ref('')

const error = ref('')
const message = ref('')
const permissionDenied = ref(false)

function handleError(e) {
  error.value = describeError(e)
  permissionDenied.value = e && e.status === 403
}

function describeError(e) {
  if (e && e.status === 403) {
    return `权限不足：当前账号没有该操作所需的项目权限（需要 delivery 角色）。${e.message}`
  }
  return (e && e.message) || '请求失败'
}

function fmtValue(value) {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'boolean') return value ? '是' : '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function domainOf(factKey) {
  const prefix = String(factKey || '').split('.')[0]
  if (prefix === 'mem' || prefix === 'device') return 'cpu'
  return prefix || 'other'
}

function domainLabel(key) {
  const hit = DOMAINS.find((item) => item.key === key)
  return hit ? hit.label : key
}

function factStatusClass(status) {
  if (status === 'COLLECTED') return 'VERIFIED'
  if (status === 'ERROR' || status === 'NO_PERMISSION') return 'FAILED'
  return 'PENDING'
}

async function loadCustomers() {
  customersLoading.value = true
  try {
    customers.value = await api.customers(props.projectId)
  } catch (e) {
    handleError(e)
  } finally {
    customersLoading.value = false
  }
}

async function loadProfiles() {
  profilesLoading.value = true
  try {
    profiles.value = await api.profiles(props.projectId)
  } catch (e) {
    handleError(e)
  } finally {
    profilesLoading.value = false
  }
}

async function loadSnapshots() {
  snapshotsLoading.value = true
  try {
    const data = await api.snapshots(props.projectId)
    snapshots.value = data.items || data || []
    snapshotTotal.value = data.total ?? snapshots.value.length
  } catch (e) {
    handleError(e)
  } finally {
    snapshotsLoading.value = false
  }
}

async function loadAll() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  await Promise.all([loadCustomers(), loadProfiles(), loadSnapshots()])
}

async function createCustomer() {
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  if (!customerForm.value.name.trim()) {
    error.value = '请填写客户名称'
    return
  }
  try {
    const data = await api.createCustomer(props.projectId, {
      name: customerForm.value.name.trim(),
      code: customerForm.value.code.trim()
    })
    message.value = `已创建客户 #${data.id} ${data.name}`
    customerForm.value = { name: '', code: '' }
    await loadCustomers()
  } catch (e) {
    handleError(e)
  }
}

async function submitImport() {
  error.value = ''
  message.value = ''
  importResult.value = null
  permissionDenied.value = false
  if (!importFile.value) {
    error.value = '请选择本地 JSON 报告文件'
    return
  }
  importing.value = true
  try {
    const customerId = importCustomerId.value ? Number(importCustomerId.value) : null
    importResult.value = await api.importReport(
      props.projectId,
      importFile.value,
      importHostAlias.value.trim(),
      customerId
    )
    message.value = importResult.value.duplicate
      ? `报告已存在（内容一致），复用快照 #${importResult.value.id}`
      : `导入成功：快照 #${importResult.value.id}`
    await Promise.all([loadProfiles(), loadSnapshots(), loadCustomers()])
  } catch (e) {
    handleError(e)
  } finally {
    importing.value = false
  }
}

function onImportFileChange(event) {
  importFile.value = event.target.files && event.target.files[0] ? event.target.files[0] : null
}

async function openProfile(profile) {
  profileError.value = ''
  profileLoading.value = true
  profileDetail.value = null
  profileFacts.value = []
  factSearch.value = ''
  try {
    const detail = await api.profile(props.projectId, profile.id)
    profileDetail.value = detail
    const latest = (detail.snapshots || [])[0]
    if (latest) {
      const snapshot = await api.snapshot(props.projectId, latest.id)
      profileFacts.value = snapshot.facts || []
    }
  } catch (e) {
    profileError.value = describeError(e)
  } finally {
    profileLoading.value = false
  }
}

const profileGroups = computed(() => {
  const query = factSearch.value.trim().toLowerCase()
  const facts = profileFacts.value.filter((fact) => {
    if (!query) return true
    return (
      String(fact.fact_key || '').toLowerCase().includes(query) ||
      String(fact.subject_id || '').toLowerCase().includes(query) ||
      fmtValue(fact.value).toLowerCase().includes(query)
    )
  })
  const buckets = new Map()
  for (const fact of facts) {
    const key = domainOf(fact.fact_key)
    if (!buckets.has(key)) buckets.set(key, [])
    buckets.get(key).push(fact)
  }
  const ordered = DOMAINS.filter((d) => buckets.has(d.key)).map((d) => ({
    key: d.key,
    label: d.label,
    facts: buckets.get(d.key)
  }))
  for (const [key, items] of buckets.entries()) {
    if (!DOMAINS.some((d) => d.key === key)) {
      ordered.push({ key, label: domainLabel(key), facts: items })
    }
  }
  return ordered
})

const profileFactCount = computed(() => profileFacts.value.length)

async function openSnapshot(row) {
  snapshotDetailError.value = ''
  snapshotRawText.value = ''
  snapshotDetail.value = null
  try {
    snapshotDetail.value = await api.snapshot(props.projectId, row.id)
  } catch (e) {
    snapshotDetailError.value = describeError(e)
  }
}

async function loadRaw() {
  if (!snapshotDetail.value) return
  snapshotRawLoading.value = true
  snapshotDetailError.value = ''
  try {
    const raw = await api.snapshotRaw(props.projectId, snapshotDetail.value.id)
    snapshotRawText.value = JSON.stringify(raw, null, 2)
  } catch (e) {
    snapshotDetailError.value = describeError(e)
  } finally {
    snapshotRawLoading.value = false
  }
}

const filteredSnapshotFacts = computed(() => {
  const query = snapshotSearch.value.trim().toLowerCase()
  const facts = (snapshotDetail.value && snapshotDetail.value.facts) || []
  const domainFacts = domainFilter.value ? facts.filter(fact => domainOf(fact.fact_key) === domainFilter.value) : facts
  if (!query) return domainFacts
  return domainFacts.filter(
    (fact) =>
      String(fact.fact_key || '').toLowerCase().includes(query) ||
      fmtValue(fact.value).toLowerCase().includes(query)
  )
})

const diffRows = computed(() => {
  if (!diffResult.value) return []
  const map = (items, category) => (items || []).map((item) => ({ ...item, _category: category }))
  return [
    ...map(diffResult.value.added, 'added'),
    ...map(diffResult.value.removed, 'removed'),
    ...map(diffResult.value.changed, 'changed'),
    ...map(diffResult.value.unknown, 'unknown')
  ]
})

const diffCategories = {
  added: '新增',
  removed: '缺失（目标不存在）',
  changed: '变更',
  unknown: '无法判定'
}

const diffStatusOptions = computed(() => {
  const set = new Set()
  for (const row of diffRows.value) {
    if (row.status) set.add(row.status)
    if (row.base_status) set.add(row.base_status)
    if (row.target_status) set.add(row.target_status)
  }
  return Array.from(set).sort()
})

function diffBaseValue(row) {
  if (row._category === 'added' || row._category === 'unknown') return '—'
  if (row._category === 'changed') return row.base_value
  return row.value
}

function diffTargetValue(row) {
  if (row._category === 'removed' || row._category === 'unknown') return '—'
  return row.value
}

function isMissingRow(row) {
  if (row._category === 'removed') return true
  const status = row.status || row.target_status || row.base_status
  return Boolean(status) && status !== 'COLLECTED'
}

function isRiskRow(row) {
  return row._category === 'changed' || row._category === 'unknown'
}

const filteredDiffRows = computed(() => {
  const query = diffQuery.value.trim().toLowerCase()
  return diffRows.value.filter((row) => {
    if (diffMode.value === 'missing' && !isMissingRow(row)) return false
    if (diffMode.value === 'risk' && !isRiskRow(row)) return false
    if (diffStatus.value) {
      const statuses = [row.status, row.base_status, row.target_status].filter(Boolean)
      if (!statuses.includes(diffStatus.value)) return false
    }
    if (query) {
      const haystack = `${row.fact_key || ''} ${row.subject_id || ''} ${fmtValue(row.value)} ${fmtValue(row.base_value)}`
      if (!haystack.toLowerCase().includes(query)) return false
    }
    return true
  })
})

async function runDiff() {
  diffError.value = ''
  diffResult.value = null
  if (!diffBaseId.value || !diffTargetId.value) {
    diffError.value = '请选择基准快照与目标快照'
    return
  }
  if (diffBaseId.value === diffTargetId.value) {
    diffError.value = '请选择两个不同快照'
    return
  }
  diffLoading.value = true
  try {
    diffResult.value = await api.envDiff(props.projectId, {
      base_snapshot_id: Number(diffBaseId.value),
      target_snapshot_id: Number(diffTargetId.value)
    })
  } catch (e) {
    diffError.value = describeError(e)
  } finally {
    diffLoading.value = false
  }
}

async function refresh() {
  if (detailId) await openSnapshot({ id: detailId })
  else await loadAll()
}

onMounted(refresh)
</script>

<template>
  <div>
    <PageHeader :title="detailId ? '环境快照 #' + detailId : '客户环境'" description="从脱敏报告建立环境档案，查看快照与环境差异。">
      <template #actions>
        <RouterLink v-if="detailId" class="button" :to="{ name: 'environments', params: { projectId } }">返回环境列表</RouterLink>
        <button type="button" @click="refresh"><RefreshCw :size="15" />刷新</button>
        <button v-if="!detailId && canEdit" type="button" @click="customerDialog.showModal()"><Plus :size="15" />新建客户</button>
        <button v-if="!detailId && canEdit" type="button" class="primary" @click="importDialog.showModal()"><FileUp :size="15" />导入报告</button>
      </template>
    </PageHeader>
    <nav v-if="!detailId" class="section-nav" aria-label="环境资料分类">
      <button v-for="tab in tabs" :key="tab.id" :aria-pressed="section === tab.id" @click="section = tab.id">{{ tab.label }}</button>
    </nav>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="message" class="muted">{{ message }}</p>
    <p v-if="permissionDenied" class="muted">
      仅具备 delivery 及以上角色的项目成员可导入报告或维护客户；请切换账号或联系管理员授权。
    </p>

    <div v-if="!detailId && section === 'customers'" class="card">
      <h3>客户</h3>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>名称</th><th>编码</th></tr>
          <tr v-for="c in customers" :key="c.id">
            <td>{{ c.id }}</td>
            <td>{{ c.name }}</td>
            <td class="muted">{{ c.code || '—' }}</td>
          </tr>
        </table>
      </div>
      <p v-if="customersLoading" class="muted">加载中…</p>
      <p v-else-if="!customers.length" class="muted">暂无客户</p>
    </div>

    <dialog v-if="canEdit" ref="customerDialog" class="confirm-dialog" aria-labelledby="env-customer-title">
      <form class="dialog-form" @submit.prevent="async () => { await createCustomer(); if (!error) { section = 'customers'; customerDialog.close() } }">
        <h2 id="env-customer-title">新建客户</h2>
        <label for="customer-name">客户名称</label>
        <input id="customer-name" v-model.trim="customerForm.name" required autofocus />
        <label for="customer-code">客户编码（可选）</label>
        <input id="customer-code" v-model.trim="customerForm.code" />
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions"><button type="button" @click="customerDialog.close()">取消</button><button class="primary">新建客户</button></div>
      </form>
    </dialog>
    <dialog v-if="canEdit" ref="importDialog" class="confirm-dialog" aria-labelledby="env-import-title">
      <form class="dialog-form" @submit.prevent="async () => { await submitImport(); if (!error && importResult) { section = 'snapshots'; importDialog.close() } }">
        <h2 id="env-import-title">导入环境报告</h2>
        <p class="muted">选择采集器生成的脱敏 JSON，导入后保留同内容重复记录的提示。</p>
        <label for="report-json">环境报告 JSON</label>
        <input id="report-json" type="file" accept="application/json,.json" required @change="onImportFileChange" />
        <label for="report-host">主机别名（可选）</label>
        <input id="report-host" v-model="importHostAlias" />
        <label for="report-customer">关联客户</label>
        <select id="report-customer" v-model="importCustomerId">
          <option value="">归入未分类客户</option>
          <option v-for="item in customers" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select>
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions">
          <button type="button" :disabled="importing" @click="importDialog.close()">取消</button>
          <button class="primary" :disabled="importing">{{ importing ? '导入中…' : '导入报告' }}</button>
        </div>
      </form>
    </dialog>
    <div v-if="importResult && !detailId" class="state-panel" role="status">
      <div>
        <strong>{{ importResult.duplicate ? '已存在相同报告' : '报告已导入' }}</strong>
        <p>主机 {{ importResult.anonymous_host_alias }} · 快照 #{{ importResult.id }} · {{ importResult.warnings?.length || 0 }} 条警告</p>
      </div>
      <RouterLink class="button" :to="{ name: 'environment-detail', params: { projectId, snapshotId: importResult.id } }">查看快照</RouterLink>
    </div>
    <div v-if="!detailId && section === 'profiles'" class="card">
      <h3>环境档案</h3>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>主机别名</th><th>客户</th><th>快照数</th><th>说明</th><th>操作</th></tr>
          <tr v-for="p in profiles" :key="p.id">
            <td>{{ p.id }}</td>
            <td>{{ p.host_alias }}</td>
            <td>{{ (p.customer || {}).name || '—' }}</td>
            <td>{{ p.snapshot_count }}</td>
            <td class="muted">{{ p.description || '—' }}</td>
            <td><button @click="openProfile(p)">查看画像</button></td>
          </tr>
        </table>
      </div>
      <p v-if="profilesLoading" class="muted">加载中…</p>
      <p v-else-if="!profiles.length" class="muted">暂无环境档案，请先导入报告</p>
    </div>

    <div v-if="section === 'profiles' && profileLoading" class="card"><p class="muted">画像加载中…</p></div>
    <div v-else-if="section === 'profiles' && profileError" class="card"><p style="color: var(--fail)">{{ profileError }}</p></div>
    <div v-else-if="section === 'profiles' && profileDetail" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>九域画像 · {{ profileDetail.host_alias }}</h3>
        <span class="muted">
          档案 #{{ profileDetail.id }} · 快照 {{ (profileDetail.snapshots || []).length }} 个
          <template v-if="(profileDetail.snapshots || [])[0]">
            · 画像基于最新快照 #{{ profileDetail.snapshots[0].id }}（{{ profileDetail.snapshots[0].collected_at }}）
          </template>
        </span>
      </div>
      <div class="row" style="margin-bottom: 8px">
        <input v-model="factSearch" placeholder="按 fact_key / 值搜索" style="width: 280px" />
        <span class="muted">共 {{ profileFactCount }} 条事实，命中 {{ profileGroups.reduce((n, g) => n + g.facts.length, 0) }} 条</span>
      </div>
      <p v-if="!profileDetail.snapshots || !profileDetail.snapshots.length" class="muted">该档案暂无快照</p>
      <div v-for="group in profileGroups" :key="group.key" style="margin-bottom: 14px">
        <h4>{{ group.label }} <span class="muted">（{{ group.facts.length }}）</span></h4>
        <div style="overflow-x: auto">
          <table>
            <tr><th>事实键</th><th>主体</th><th>值</th><th>状态</th><th>单位</th><th>来源</th></tr>
            <tr v-for="fact in group.facts" :key="`${fact.scope}-${fact.subject_id}-${fact.fact_key}`">
              <td>{{ fact.fact_key }}</td>
              <td class="muted">{{ fact.subject_id || 'host' }}</td>
              <td style="word-break: break-all">{{ fmtValue(fact.value) }}</td>
              <td><span class="badge" :class="factStatusClass(fact.status)">{{ fact.status }}</span></td>
              <td class="muted">{{ fact.unit || '—' }}</td>
              <td class="muted">{{ fact.source || '—' }}</td>
            </tr>
          </table>
        </div>
      </div>
      <p v-if="!profileGroups.length" class="muted">无匹配事实</p>
    </div>

    <div v-if="!detailId && section === 'snapshots'" class="card">
      <h3>环境快照</h3>
      <div class="toolbar"><label for="snapshot-filter">查找快照</label><input id="snapshot-filter" v-model="snapshotFilter" placeholder="主机别名、快照 ID 或报告 ID" /></div>
      <p class="muted">共 {{ snapshotTotal }} 个（最多展示最近 50 个）</p>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>report_id</th><th>主机别名</th><th>采集时间</th><th>深度模式</th><th>事实数</th><th>警告</th><th>操作</th></tr>
          <tr v-for="s in filteredSnapshots" :key="s.id">
            <td>{{ s.id }}</td>
            <td class="muted" style="word-break: break-all">{{ s.report_id }}</td>
            <td>{{ s.anonymous_host_alias }}</td>
            <td class="muted"><time :datetime="s.collected_at">{{ formatTime(s.collected_at) }}</time></td>
            <td>{{ s.deep_mode ? '是' : '否' }}</td>
            <td>{{ (s.summary || {}).fact_count ?? '—' }}</td>
            <td>{{ (s.warnings || []).length }}</td>
            <td><RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: s.id } }">查看快照</RouterLink></td>
          </tr>
        </table>
      </div>
      <p v-if="snapshotsLoading" class="muted">加载中…</p>
      <p v-else-if="!snapshots.length" class="muted">暂无快照</p>
    </div>

    <StatePanel v-if="detailId && snapshotDetailError && !snapshotDetail" kind="error" title="快照加载失败" :detail="snapshotDetailError"><button @click="refresh">重试</button></StatePanel>
    <div v-if="snapshotDetail" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>快照 #{{ snapshotDetail.id }} · {{ snapshotDetail.anonymous_host_alias }}</h3>
        <RouterLink class="button primary" v-if="canEdit" :to="{ name: 'wizard', params: { projectId }, query: { snapshot: detailId } }">用此快照发起验证</RouterLink>
        <button :disabled="snapshotRawLoading" @click="loadRaw">
          {{ snapshotRawLoading ? '加载中…' : '查看原始报告' }}
        </button>
      </div>
      <p class="muted">
        report_id {{ snapshotDetail.report_id }} · 采集 {{ snapshotDetail.collected_at }} · schema
        {{ snapshotDetail.schema_version }} · 采集器 {{ snapshotDetail.tool_version }} · SHA-256
        {{ snapshotDetail.raw_sha256 }}
      </p>
      <div class="row" style="margin-bottom: 8px">
        <label for="domain-filter">事实领域</label>
        <select id="domain-filter" v-model="domainFilter"><option value="">全部领域</option><option v-for="item in DOMAINS" :key="item.key" :value="item.key">{{ item.label }}</option></select>
        <input v-model="snapshotSearch" aria-label="搜索事实键或值" placeholder="按事实键或值搜索" />
        <span class="muted">事实 {{ filteredSnapshotFacts.length }} / {{ (snapshotDetail.facts || []).length }}</span>
      </div>
      <div style="overflow-x: auto; max-height: 420px">
        <table>
          <tr><th>事实键</th><th>域</th><th>主体</th><th>值</th><th>状态</th><th>类型</th><th>敏感级别</th></tr>
          <tr v-for="fact in filteredSnapshotFacts" :key="fact.id">
            <td>{{ fact.fact_key }}</td>
            <td class="muted">{{ domainLabel(domainOf(fact.fact_key)) }}</td>
            <td class="muted">{{ fact.subject_id || 'host' }}</td>
            <td style="word-break: break-all">{{ fmtValue(fact.value) }}</td>
            <td><span class="badge" :class="factStatusClass(fact.status)">{{ fact.status }}</span></td>
            <td class="muted">{{ fact.value_type }}</td>
            <td class="muted">{{ fact.sensitivity }}</td>
          </tr>
        </table>
      </div>
      <p v-if="!(snapshotDetail.facts || []).length" class="muted">无事实数据</p>
      <div v-if="snapshotRawText">
        <h4>原始报告</h4>
        <pre>{{ snapshotRawText }}</pre>
      </div>
      <p v-if="snapshotDetailError" style="color: var(--fail)">{{ snapshotDetailError }}</p>
    </div>

    <div v-if="!detailId && section === 'diff'" class="card">
      <h3>快照差异</h3>
      <div class="row" style="margin-bottom: 8px">
        <label for="snapshot-diff-base">基准快照</label>
        <select id="snapshot-diff-base" v-model="diffBaseId">
          <option value="">选择基准快照</option>
          <option v-for="s in snapshots" :key="`base-${s.id}`" :value="String(s.id)">
            #{{ s.id }} · {{ s.anonymous_host_alias }} · {{ s.collected_at }}
          </option>
        </select>
        <label for="snapshot-diff-target">目标快照</label>
        <select id="snapshot-diff-target" v-model="diffTargetId">
          <option value="">选择目标快照</option>
          <option v-for="s in snapshots" :key="`target-${s.id}`" :value="String(s.id)">
            #{{ s.id }} · {{ s.anonymous_host_alias }} · {{ s.collected_at }}
          </option>
        </select>
        <button class="primary" :disabled="diffLoading" @click="runDiff">
          {{ diffLoading ? '比较中…' : '比较' }}
        </button>
      </div>
      <p v-if="diffError" style="color: var(--fail)">{{ diffError }}</p>
      <template v-if="diffResult">
        <p>
          基准 #{{ diffResult.base_snapshot_id }} → 目标 #{{ diffResult.target_snapshot_id }}
          <span class="muted">（{{ diffResult.base_collected_at }} → {{ diffResult.target_collected_at }}）</span>
        </p>
        <div class="grid" style="margin-bottom: 12px">
          <div class="kpi"><span class="muted">新增</span><b>{{ diffResult.summary.added }}</b></div>
          <div class="kpi"><span class="muted">移除</span><b>{{ diffResult.summary.removed }}</b></div>
          <div class="kpi"><span class="muted">变更</span><b>{{ diffResult.summary.changed }}</b></div>
          <div class="kpi"><span class="muted">无法判定</span><b>{{ diffResult.summary.unknown }}</b></div>
          <div class="kpi"><span class="muted">未变</span><b>{{ diffResult.summary.unchanged }}</b></div>
        </div>
        <div class="row" style="margin-bottom: 8px">
          <select v-model="diffMode">
            <option value="">全部条目</option>
            <option value="missing">仅缺失/未成功采集</option>
            <option value="risk">仅风险（变更/无法判定）</option>
          </select>
          <select v-model="diffStatus">
            <option value="">全部状态</option>
            <option v-for="s in diffStatusOptions" :key="s" :value="s">{{ s }}</option>
          </select>
          <input v-model="diffQuery" placeholder="按 fact_key / 主体 / 值搜索" style="width: 260px" />
          <span class="muted">命中 {{ filteredDiffRows.length }} / {{ diffRows.length }}</span>
        </div>
        <div style="overflow-x: auto; max-height: 480px">
          <table>
            <tr><th>类别</th><th>事实键</th><th>主体</th><th>基准值</th><th>目标值</th><th>状态</th><th>说明</th></tr>
            <tr v-for="(row, index) in filteredDiffRows" :key="`${row._category}-${row.fact_key}-${row.subject_id}-${index}`">
              <td>{{ diffCategories[row._category] }}</td>
              <td>{{ row.fact_key }}</td>
              <td class="muted">{{ row.subject_id || 'host' }}</td>
              <td style="word-break: break-all">{{ fmtValue(diffBaseValue(row)) }}</td>
              <td style="word-break: break-all">{{ fmtValue(diffTargetValue(row)) }}</td>
              <td class="muted">
                <span v-if="row.status">{{ row.status }}</span>
                <span v-else>{{ row.base_status || '—' }} → {{ row.target_status || '—' }}</span>
              </td>
              <td class="muted">{{ row.reason || '' }}</td>
            </tr>
          </table>
        </div>
        <p v-if="!filteredDiffRows.length" class="muted">当前筛选条件下无差异条目</p>
      </template>
      <p v-else-if="!diffLoading" class="muted">选择两个快照后点击比较；未采集事实不会被当作相同。</p>
    </div>
  </div>
</template>

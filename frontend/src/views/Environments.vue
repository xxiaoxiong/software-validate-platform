<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { FileUp, Plus, RefreshCw } from '@lucide/vue'
import StatePanel from '../components/ui/StatePanel.vue'
import CollectorDownload from '../components/domain/CollectorDownload.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import { formatTime } from '../app/presentation'
import { api } from '../api'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const detailId = Number(route.params.snapshotId) || null
const editingRoles = new Set(['admin', 'engineer', 'delivery'])
const canEdit = computed(() => editingRoles.has(props.projectRole) && editingRoles.has(props.user?.role))
const section = ref('snapshots')
const customerDialog = ref(null)
const importDialog = ref(null)
const snapshotQuery = computed(() => typeof route.query.q === 'string' ? route.query.q : '')
const snapshotPage = computed(() => {
  const value = Number(route.query.page)
  return Number.isSafeInteger(value) && value > 0 ? value : 1
})
const snapshotFilter = ref(snapshotQuery.value)
const snapshotListQuery = computed(() => ({ q: snapshotQuery.value || undefined, page: snapshotPage.value > 1 ? String(snapshotPage.value) : undefined }))
const snapshotPageSize = 20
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
const customerFilter = ref('')
const customerForm = ref({ name: '', code: '' })

const profiles = ref([])
const profilesLoading = ref(false)
const profileFilter = ref('')
const profileDetail = ref(null)
const profileFacts = ref([])
const profileLoading = ref(false)
const profileError = ref('')
const factSearch = ref('')
const visibleCustomers = computed(() => customers.value.filter(row => matches(customerFilter.value, [row.id, row.name, row.code])))
const visibleProfiles = computed(() => profiles.value.filter(row => matches(profileFilter.value, [row.id, row.host_alias, row.customer?.name])))

function matches(input, values) {
  const term = input.trim().toLowerCase()
  return !term || values.some(value => String(value ?? '').toLowerCase().includes(term))
}

const snapshots = ref([])
const snapshotTotal = ref(0)
const snapshotsLoading = ref(false)
const snapshotListError = ref('')
let snapshotRequest = 0
const snapshotDetail = ref(null)
const snapshotRawText = ref('')
const snapshotRawLoading = ref(false)
const snapshotDetailError = ref('')
const snapshotSearch = ref('')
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
const diffMode = ref('focus')
const diffStatus = ref('')
const diffQuery = ref('')
const diffDomain = ref('')
const diffImpact = ref('')
const comparisonLookup = ref('')
const comparisonOptions = ref([])
const comparisonLoading = ref(false)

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
  if (['filesystem', 'disk', 'mount'].includes(prefix)) return 'storage'
  return DOMAINS.some(domain => domain.key === prefix) ? prefix : 'other'
}

function domainLabel(key) {
  const hit = DOMAINS.find((item) => item.key === key)
  return hit ? hit.label : '其他'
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
  const request = ++snapshotRequest
  snapshotsLoading.value = true
  snapshotListError.value = ''
  try {
    const data = await api.snapshots(props.projectId, { page: snapshotPage.value, page_size: snapshotPageSize, q: snapshotQuery.value })
    if (request !== snapshotRequest) return
    snapshots.value = data.items
    snapshotTotal.value = data.total
  } catch (e) {
    if (request === snapshotRequest && e.name !== 'AbortError') snapshotListError.value = describeError(e)
  } finally {
    if (request === snapshotRequest) snapshotsLoading.value = false
  }
}

async function goToSnapshots(page, query = snapshotQuery.value) {
  const next = { q: query.trim() || undefined, page: page > 1 ? String(page) : undefined }
  if (route.fullPath === router.resolve({ query: next }).fullPath) await loadSnapshots()
  else await router.push({ query: next })
}

async function loadComparisonOptions() {
  if (comparisonLoading.value) return
  comparisonLoading.value = true
  diffError.value = ''
  try {
    const selected = comparisonOptions.value.filter(item => [diffBaseId.value, diffTargetId.value].includes(String(item.id)))
    const data = await api.snapshots(props.projectId, { page_size: 50, q: comparisonLookup.value.trim() })
    comparisonOptions.value = [...new Map([...data.items, ...selected].map(item => [item.id, item])).values()]
  } catch (failure) {
    if (failure.name !== 'AbortError') diffError.value = describeError(failure)
  } finally {
    comparisonLoading.value = false
  }
}

function openSection(id) {
  section.value = id
  if (id === 'diff') loadComparisonOptions()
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
    await Promise.all([loadProfiles(), goToSnapshots(1, ''), loadCustomers()])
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
    ...map(diffResult.value.changed, 'changed'),
    ...map(diffResult.value.unknown, 'unknown'),
    ...map(diffResult.value.added, 'added'),
    ...map(diffResult.value.removed, 'removed'),
    ...map(diffResult.value.unchanged_critical, 'unchanged'),
  ].sort((left, right) => Number(right.critical) - Number(left.critical))
})

const diffCategories = {
  added: { label: '新增', status: 'RISK' }, removed: { label: '目标报告缺项', status: 'RISK' },
  changed: { label: '值已变化', status: 'RISK' }, unknown: { label: '无法判定', status: 'UNVERIFIED' },
  unchanged: { label: '实测一致', status: 'STABLE' },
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

function diffValue(row, side) {
  if (side === 'base' && row._category === 'added') return '基准报告无此项'
  if (side === 'target' && row._category === 'removed') return '目标报告无此项'
  const value = side === 'base' && row._category !== 'removed' ? row.base_value : row.value
  return value == null ? '无实测值' : fmtValue(value)
}

function isMissingRow(row) {
  return ['removed', 'unknown'].includes(row._category) || [row.base_evidence?.status, row.target_evidence?.status]
    .some(status => status && status !== 'COLLECTED')
}

const filteredDiffRows = computed(() => {
  const query = diffQuery.value.trim().toLowerCase()
  return diffRows.value.filter((row) => {
    if (diffMode.value === 'focus' && !row.critical && !['changed', 'unknown'].includes(row._category)) return false
    if (diffMode.value === 'missing' && !isMissingRow(row)) return false
    if (diffDomain.value && domainOf(row.fact_key) !== diffDomain.value) return false
    if (diffImpact.value && row.critical !== (diffImpact.value === 'critical')) return false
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
  else await Promise.all([loadAll(), section.value === 'diff' ? loadComparisonOptions() : null])
}

onMounted(refresh)
watch([snapshotQuery, snapshotPage], () => {
  if (detailId || route.name !== 'environments') return
  snapshotFilter.value = snapshotQuery.value
  loadSnapshots()
})
</script>

<template>
  <div>
    <PageHeader :title="detailId ? '环境快照 #' + detailId : '客户环境'" description="从脱敏报告建立环境档案，查看快照与环境差异。">
      <template #actions>
        <RouterLink v-if="detailId" class="button" :to="{ name: 'environments', params: { projectId }, query: snapshotListQuery }">返回环境列表</RouterLink>
        <button type="button" @click="refresh"><RefreshCw :size="15" />刷新</button>
        <CollectorDownload v-if="!detailId" :project-id="projectId" />
        <button v-if="!detailId && canEdit" type="button" @click="customerDialog.showModal()"><Plus :size="15" />新建客户</button>
        <button v-if="!detailId && canEdit" type="button" class="primary" @click="importDialog.showModal()"><FileUp :size="15" />导入报告</button>
      </template>
    </PageHeader>
    <nav v-if="!detailId" class="section-nav" aria-label="环境资料分类">
      <button v-for="tab in tabs" :key="tab.id" :aria-pressed="section === tab.id" @click="openSection(tab.id)">{{ tab.label }}</button>
    </nav>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="message" class="muted">{{ message }}</p>
    <p v-if="permissionDenied" class="muted">
      仅具备 delivery 及以上角色的项目成员可导入报告或维护客户；请切换账号或联系管理员授权。
    </p>

    <section v-if="!detailId && section === 'customers'" class="surface" aria-labelledby="customers-heading">
      <header class="section-heading"><h2 id="customers-heading">客户</h2></header>
      <div class="toolbar"><label for="environment-customer-filter">查找客户</label><input id="environment-customer-filter" v-model="customerFilter" placeholder="名称、编码或 ID" /></div>
      <StatePanel v-if="customersLoading" kind="loading" title="正在读取客户" />
      <DataTable v-else-if="visibleCustomers.length" label="客户列表">
        <thead><tr><th scope="col">ID</th><th scope="col">名称</th><th scope="col">编码</th></tr></thead>
        <tbody><tr v-for="c in visibleCustomers" :key="c.id">
            <td>{{ c.id }}</td>
            <td>{{ c.name }}</td>
            <td class="muted">{{ c.code || '—' }}</td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else :title="customerFilter ? '没有匹配的客户' : '暂无客户'" />
    </section>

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
    <section v-if="!detailId && section === 'profiles'" class="surface" aria-labelledby="profiles-heading">
      <header class="section-heading"><h2 id="profiles-heading">环境档案</h2></header>
      <div class="toolbar"><label for="environment-profile-filter">查找主机</label><input id="environment-profile-filter" v-model="profileFilter" placeholder="主机别名、客户或档案 ID" /></div>
      <StatePanel v-if="profilesLoading" kind="loading" title="正在读取环境档案" />
      <DataTable v-else-if="visibleProfiles.length" label="环境档案列表">
        <thead><tr><th scope="col">ID</th><th scope="col">主机别名</th><th scope="col">客户</th><th scope="col">快照数</th><th scope="col">说明</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="p in visibleProfiles" :key="p.id">
            <td>{{ p.id }}</td>
            <td>{{ p.host_alias }}</td>
            <td>{{ (p.customer || {}).name || '—' }}</td>
            <td>{{ p.snapshot_count }}</td>
            <td class="muted">{{ p.description || '—' }}</td>
            <td><button type="button" @click="openProfile(p)">查看画像</button></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else :title="profileFilter ? '没有匹配的主机' : '暂无环境档案'" />
    </section>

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

    <section v-if="!detailId && section === 'snapshots'" class="surface" aria-labelledby="snapshots-heading">
      <header class="section-heading"><h2 id="snapshots-heading">环境快照</h2><span class="muted">共 {{ snapshotTotal }} 份</span></header>
      <form class="toolbar" @submit.prevent="goToSnapshots(1, snapshotFilter)">
        <label for="snapshot-filter">查找快照</label><input id="snapshot-filter" v-model="snapshotFilter" maxlength="160" placeholder="主机别名、快照 ID 或报告 ID" />
        <button type="submit" :disabled="snapshotsLoading">搜索快照</button>
        <button v-if="snapshotQuery" type="button" @click="goToSnapshots(1, '')">清除搜索</button>
      </form>
      <StatePanel v-if="snapshotListError" kind="error" title="环境快照加载失败" :detail="snapshotListError"><button type="button" @click="loadSnapshots">重试</button></StatePanel>
      <StatePanel v-else-if="snapshotsLoading" kind="loading" title="正在读取环境快照" />
      <DataTable v-else-if="snapshots.length" label="环境快照列表">
        <thead><tr><th scope="col">快照</th><th scope="col">主机别名</th><th scope="col">报告 ID</th><th scope="col">采集时间</th>
          <th scope="col">模式</th><th scope="col">事实数</th><th scope="col">警告</th></tr></thead>
        <tbody><tr v-for="item in snapshots" :key="item.id">
          <td><RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: item.id }, query: snapshotListQuery }">快照 #{{ item.id }}</RouterLink></td>
          <td>{{ item.anonymous_host_alias }}</td><td class="muted"><code>{{ item.report_id }}</code></td>
          <td><time :datetime="item.collected_at">{{ formatTime(item.collected_at) }}</time></td>
          <td>{{ item.deep_mode ? '深度' : '基础' }}</td><td>{{ item.summary?.fact_count ?? '—' }}</td><td>{{ item.warnings?.length || 0 }}</td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else :title="snapshotQuery ? '没有匹配的环境快照' : '暂无环境快照'" />
      <nav v-if="snapshotTotal > snapshotPageSize" class="pagination" aria-label="环境快照分页">
        <button type="button" :disabled="snapshotsLoading || snapshotPage === 1" @click="goToSnapshots(snapshotPage - 1)">上一页</button>
        <span>第 {{ snapshotPage }} / {{ Math.ceil(snapshotTotal / snapshotPageSize) }} 页</span>
        <button type="button" :disabled="snapshotsLoading || snapshotPage * snapshotPageSize >= snapshotTotal" @click="goToSnapshots(snapshotPage + 1)">下一页</button>
      </nav>
    </section>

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
      <form class="toolbar" @submit.prevent="loadComparisonOptions">
        <label for="comparison-lookup">查找比较快照</label><input id="comparison-lookup" v-model="comparisonLookup" maxlength="160" placeholder="主机别名、快照 ID 或报告 ID" />
        <button type="submit" :disabled="comparisonLoading">搜索候选</button>
      </form>
      <div class="comparison-selection">
        <div class="diff-field"><label for="snapshot-diff-base">基准快照</label>
        <select id="snapshot-diff-base" v-model="diffBaseId">
          <option value="">选择基准快照</option>
          <option v-for="s in comparisonOptions" :key="`base-${s.id}`" :value="String(s.id)">
            #{{ s.id }} · {{ s.anonymous_host_alias }} · {{ formatTime(s.collected_at) }}
          </option>
        </select></div>
        <div class="diff-field"><label for="snapshot-diff-target">目标快照</label>
        <select id="snapshot-diff-target" v-model="diffTargetId">
          <option value="">选择目标快照</option>
          <option v-for="s in comparisonOptions" :key="`target-${s.id}`" :value="String(s.id)">
            #{{ s.id }} · {{ s.anonymous_host_alias }} · {{ formatTime(s.collected_at) }}
          </option>
        </select></div>
        <button class="primary" :disabled="diffLoading || comparisonLoading" @click="runDiff">
          {{ diffLoading ? '比较中…' : '比较' }}
        </button>
      </div>
      <p v-if="diffError" style="color: var(--fail)">{{ diffError }}</p>
      <template v-if="diffResult">
        <p>
          <RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: diffResult.base_snapshot_id } }">基准 #{{ diffResult.base_snapshot_id }}</RouterLink>
          <span class="muted"> {{ formatTime(diffResult.base_collected_at) }} → </span>
          <RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: diffResult.target_snapshot_id } }">目标 #{{ diffResult.target_snapshot_id }}</RouterLink>
          <span class="muted"> {{ formatTime(diffResult.target_collected_at) }}</span>
        </p>
        <div class="grid" style="margin-bottom: 12px">
          <div class="kpi"><span class="muted">新增</span><b>{{ diffResult.summary.added }}</b></div>
          <div class="kpi"><span class="muted">移除</span><b>{{ diffResult.summary.removed }}</b></div>
          <div class="kpi"><span class="muted">变更</span><b>{{ diffResult.summary.changed }}</b></div>
          <div class="kpi"><span class="muted">无法判定</span><b>{{ diffResult.summary.unknown }}</b></div>
          <div class="kpi"><span class="muted">未变</span><b>{{ diffResult.summary.unchanged }}</b></div>
        </div>
        <div class="diff-filter-grid" aria-label="差异筛选">
          <div class="diff-field"><label for="diff-mode">比较范围</label><select id="diff-mode" v-model="diffMode">
            <option value="focus">变化、未知与关键事实</option><option value="">全部已列条目</option>
            <option value="missing">缺失或未成功采集</option></select></div>
          <div class="diff-field"><label for="diff-domain">领域</label><select id="diff-domain" v-model="diffDomain">
            <option value="">全部领域</option><option v-for="domain in DOMAINS" :key="domain.key" :value="domain.key">{{ domain.label }}</option>
            <option value="other">其他</option></select></div>
          <div class="diff-field"><label for="diff-impact">影响</label><select id="diff-impact" v-model="diffImpact">
            <option value="">全部</option><option value="critical">关键影响</option><option value="normal">一般影响</option></select></div>
          <div class="diff-field"><label for="diff-status">采集状态</label><select id="diff-status" v-model="diffStatus">
            <option value="">全部状态</option><option v-for="s in diffStatusOptions" :key="s" :value="s">{{ s }}</option></select></div>
          <div class="diff-field"><label for="diff-search">搜索事实</label><input id="diff-search" v-model="diffQuery" placeholder="事实键、主体或值" /></div>
        </div>
        <p class="muted" role="status">命中 {{ filteredDiffRows.length }} / {{ diffRows.length }}</p>
        <DataTable v-if="filteredDiffRows.length" class="diff-table" label="快照差异明细">
          <thead><tr><th scope="col">字段</th><th scope="col">基准值</th><th scope="col">目标值</th><th scope="col">状态</th><th scope="col">影响</th><th scope="col">证据</th></tr></thead>
          <tbody><tr v-for="row in filteredDiffRows" :key="`${row.scope}-${row.subject_id}-${row.fact_key}`">
            <th scope="row"><code>{{ row.fact_key }}</code><div class="muted">{{ row.subject_id || '主机' }}</div></th>
            <td>{{ diffValue(row, 'base') }}</td><td>{{ diffValue(row, 'target') }}</td>
            <td><StatusBadge :status="diffCategories[row._category].status" :label="diffCategories[row._category].label" /></td>
            <td>{{ row.critical ? '关键影响' : '一般影响' }}</td>
            <td><details><summary>原始证据</summary>
              <div v-if="row.reason">{{ row.reason }}</div>
              <div v-if="row.base_evidence">基准 {{ row.base_evidence.status }} · {{ row.base_evidence.reference || row.base_evidence.source || '来源未记录' }}</div>
              <div v-if="row.target_evidence">目标 {{ row.target_evidence.status }} · {{ row.target_evidence.reference || row.target_evidence.source || '来源未记录' }}</div>
            </details></td>
          </tr></tbody>
        </DataTable>
        <StatePanel v-else title="当前筛选下没有差异条目" />
      </template>
      <p v-else-if="!diffLoading" class="muted">选择两个快照后点击比较；未采集事实不会被当作相同。</p>
    </div>
  </div>
</template>

<style scoped>
.comparison-selection { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto; align-items: end; gap: var(--space-3); }
.diff-field, .diff-filter-grid { display: grid; min-width: 0; gap: var(--space-2); }
.diff-field :is(input, select) { min-width: 0; width: 100%; }
.diff-filter-grid { grid-template-columns: repeat(auto-fit, minmax(min(156px, 100%), 1fr)); }
.diff-table { max-height: 31rem; }
.diff-table td, .diff-table th { overflow-wrap: anywhere; }
.diff-table td:nth-child(-n+3) { min-width: 100px; }
.diff-table summary { white-space: nowrap; cursor: pointer; }
@media (max-width: 600px) { .comparison-selection { grid-template-columns: minmax(0, 1fr); } }
</style>

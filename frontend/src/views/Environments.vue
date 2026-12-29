<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { timeoutSignal } from '../app/request-scope'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { FileUp, Plus } from '@lucide/vue'
import { useAutoRefresh } from '../app/useAutoRefresh'
import StatePanel from '../components/ui/StatePanel.vue'
import CollectorDownload from '../components/domain/CollectorDownload.vue'
import EnvironmentSnapshotFacts from '../components/domain/EnvironmentSnapshotFacts.vue'
import DataTable from '../components/ui/DataTable.vue'
import Pagination from '../components/ui/Pagination.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import { formatTime, relativeTime } from '../app/presentation'
import { confirmAction } from '../app/confirm'
import { api, downloadSnapshot } from '../api'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const detailId = Number(route.params.snapshotId) || null
const editingRoles = new Set(['admin', 'engineer', 'delivery'])
const canEdit = computed(() => editingRoles.has(props.projectRole) && editingRoles.has(props.user?.role))
const customerDialog = ref(null)
const importDialog = ref(null)
const snapshotQuery = computed(() => typeof route.query.q === 'string' ? route.query.q : '')
const snapshotPage = computed(() => {
  const value = Number(route.query.page)
  return Number.isSafeInteger(value) && value > 0 ? value : 1
})
const snapshotFilter = ref(snapshotQuery.value)
const pageSizes = [10, 20, 50, 100]
const snapshotPageSize = computed(() => pageSizes.includes(Number(route.query.size)) ? Number(route.query.size) : 20)
const snapshotListQuery = computed(() => ({
  q: snapshotQuery.value || undefined,
  page: snapshotPage.value > 1 ? String(snapshotPage.value) : undefined,
  size: snapshotPageSize.value !== 20 ? String(snapshotPageSize.value) : undefined,
}))
const tabs = [{ id: 'snapshots', label: '环境快照' }, { id: 'profiles', label: '环境档案' },
  { id: 'customers', label: '客户' }, { id: 'diff', label: '快照差异' }]
const section = computed(() => tabs.find(tab => tab.id === route.query.tab)?.id || 'snapshots')

function queryId(key) {
  const value = route.query[key]
  return typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value) && Number(value) <= 2147483647 ? value : ''
}

const profileId = computed(() => section.value === 'profiles' ? queryId('profile') : '')
const profilePage = computed(() => Number(queryId('profile_page')) || 1)
const profileQuery = computed(() => typeof route.query.profile_q === 'string' ? route.query.profile_q.trim().slice(0, 160) : '')
const profileCustomer = computed(() => queryId('profile_customer'))
const profileSort = computed(() => route.query.profile_sort === 'newest' ? 'newest' : 'oldest')
const profileRouteQuery = computed(() => ({
  ...snapshotListQuery.value,
  tab: 'profiles',
  profile_q: profileQuery.value || undefined,
  profile_customer: profileCustomer.value || undefined,
  profile_sort: profileSort.value === 'newest' ? 'newest' : undefined,
  profile_page: profilePage.value > 1 ? String(profilePage.value) : undefined,
  profile_size: profilePageSize.value !== 20 ? String(profilePageSize.value) : undefined,
}))
const environmentReturnQuery = computed(() => profileId.value
  ? { ...profileRouteQuery.value, profile: profileId.value }
  : snapshotListQuery.value)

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
const profileTotal = ref(0)
const profilePageSize = computed(() => pageSizes.includes(Number(route.query.profile_size)) ? Number(route.query.profile_size) : 20)
const profileListError = ref('')
const profileFilter = ref(profileQuery.value)
const profileCopied = ref('')
const profileList = ref(null)
const profileHeading = ref(null)
const profileDetail = ref(null)
const profileFacts = ref([])
const profileFactsError = ref('')
const profileLoading = ref(false)
const profileError = ref('')
let profileListRequest
let profileDetailRequest
let pendingProfileQuery
let returnToProfile
let focusProfile = false
const visibleCustomers = computed(() => customers.value.filter(row => matches(customerFilter.value, [row.id, row.name, row.code])))
const customerPage = ref(1)
const customerPageSize = ref(20)
const pagedCustomers = computed(() => visibleCustomers.value.slice((customerPage.value - 1) * customerPageSize.value, customerPage.value * customerPageSize.value))
watch(customerFilter, () => { customerPage.value = 1 })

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
const snapshotDownloading = ref(false)
const snapshotDetailError = ref('')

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
const deleting = ref('')
const selectedSnapshots = ref([])
const selectedProfiles = ref([])
const batchDeleting = ref('')
const batchNotice = ref('')

async function deleteCustomerRow(row) {
  if (deleting.value || !await confirmAction(`删除客户「${row.name}」？仅可删除没有环境档案的客户。`, { title: '删除客户', confirmLabel: '确认删除' })) return
  deleting.value = `customer-${row.id}`
  error.value = ''
  try {
    await api.deleteCustomer(props.projectId, row.id)
    message.value = `已删除客户 #${row.id}`
    await loadCustomers()
  } catch (e) { handleError(e) } finally { deleting.value = '' }
}

async function deleteProfileRow(row) {
  if (deleting.value || !await confirmAction(`删除环境档案 #${row.id}「${row.host_alias}」？仅可删除没有快照的空档案。`, { title: '删除环境档案', confirmLabel: '确认删除' })) return
  deleting.value = `profile-${row.id}`
  error.value = ''
  try {
    await api.deleteProfile(props.projectId, row.id)
    message.value = `已删除环境档案 #${row.id}`
    await loadProfiles()
  } catch (e) { handleError(e) } finally { deleting.value = '' }
}

async function deleteSnapshotRow(row) {
  if (deleting.value || !await confirmAction(`删除环境快照 #${row.id}（${row.anonymous_host_alias}）及其原始报告？已被任务或报告引用的快照会被拒绝。`, { title: '删除环境快照', confirmLabel: '确认删除' })) return
  deleting.value = `snapshot-${row.id}`
  error.value = ''
  try {
    await api.deleteSnapshot(props.projectId, row.id)
    message.value = `已删除环境快照 #${row.id}`
    await loadSnapshots()
  } catch (e) { handleError(e) } finally { deleting.value = '' }
}

function toggleSnapshot(id) {
  selectedSnapshots.value = selectedSnapshots.value.includes(id)
    ? selectedSnapshots.value.filter(value => value !== id)
    : [...selectedSnapshots.value, id]
}

function toggleProfile(id) {
  selectedProfiles.value = selectedProfiles.value.includes(id)
    ? selectedProfiles.value.filter(value => value !== id)
    : [...selectedProfiles.value, id]
}

function toggleAllSnapshots() {
  const all = snapshots.value.length > 0 && snapshots.value.every(row => selectedSnapshots.value.includes(row.id))
  selectedSnapshots.value = all ? [] : snapshots.value.map(row => row.id)
}

function toggleAllProfiles() {
  const all = profiles.value.length > 0 && profiles.value.every(row => selectedProfiles.value.includes(row.id))
  selectedProfiles.value = all ? [] : profiles.value.map(row => row.id)
}

async function deleteSelectedSnapshots() {
  if (batchDeleting.value || !selectedSnapshots.value.length) return
  const ids = [...selectedSnapshots.value]
  if (!await confirmAction(`删除所选的 ${ids.length} 份环境快照及原始报告？被任务或报告引用的快照会被跳过。`, {
    title: '批量删除环境快照', confirmLabel: `确认删除 ${ids.length} 项`,
  })) return
  batchDeleting.value = 'snapshot'
  error.value = ''
  batchNotice.value = ''
  let deleted = 0
  const failures = []
  for (const id of ids) {
    try { await api.deleteSnapshot(props.projectId, id); deleted += 1 }
    catch (e) { failures.push(`#${id}：${e.message}`) }
  }
  batchDeleting.value = ''
  selectedSnapshots.value = []
  batchNotice.value = `快照批量删除完成：成功 ${deleted} 份${failures.length ? `，失败 ${failures.length} 份（${failures.slice(0, 3).join('；')}）` : ''}`
  await loadSnapshots()
}

async function deleteSelectedProfiles() {
  if (batchDeleting.value || !selectedProfiles.value.length) return
  const ids = [...selectedProfiles.value]
  if (!await confirmAction(`删除所选的 ${ids.length} 个环境档案？仅空档案可删除，有快照的档案会被跳过。`, {
    title: '批量删除环境档案', confirmLabel: `确认删除 ${ids.length} 项`,
  })) return
  batchDeleting.value = 'profile'
  error.value = ''
  batchNotice.value = ''
  let deleted = 0
  const failures = []
  for (const id of ids) {
    try { await api.deleteProfile(props.projectId, id); deleted += 1 }
    catch (e) { failures.push(`#${id}：${e.message}`) }
  }
  batchDeleting.value = ''
  selectedProfiles.value = []
  batchNotice.value = `档案批量删除完成：成功 ${deleted} 个${failures.length ? `，失败 ${failures.length} 个（${failures.slice(0, 3).join('；')}）` : ''}`
  await loadProfiles()
}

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
  profileListRequest?.abort()
  const request = new AbortController()
  profileListRequest = request
  profilesLoading.value = true
  profileListError.value = ''
  profileCopied.value = ''
  try {
    const query = { page: profilePage.value, page_size: profilePageSize.value, sort: profileSort.value }
    if (profileCustomer.value) query.customer_id = profileCustomer.value
    if (profileQuery.value) query.q = profileQuery.value
    const result = await api.profiles(props.projectId, query, request.signal)
    if (request.signal.aborted) return
    const lastPage = Math.max(1, Math.ceil(result.total / result.page_size))
    if (profilePage.value > lastPage) {
      await changeProfileQuery({ profile_page: lastPage > 1 ? String(lastPage) : undefined })
      return
    }
    profiles.value = result.items
    selectedProfiles.value = selectedProfiles.value.filter(id => result.items.some(row => row.id === id))
    profileTotal.value = result.total
  } catch (e) {
    if (!request.signal.aborted) profileListError.value = e.message
  } finally {
    if (!request.signal.aborted) {
      profilesLoading.value = false
      await nextTick()
      if (!request.signal.aborted && !profileListError.value && returnToProfile) {
        if (document.activeElement === document.body) {
          const trigger = profileList.value?.querySelector(`[data-profile-link="${returnToProfile}"]`)
          ;(trigger || profileList.value)?.focus()
        }
        returnToProfile = null
      }
    }
  }
}

async function changeProfileQuery(patch) {
  const query = { ...(pendingProfileQuery || profileRouteQuery.value), ...patch }
  pendingProfileQuery = query
  try {
    return await router.replace({ query })
  } finally {
    if (pendingProfileQuery === query) pendingProfileQuery = null
  }
}

async function copyProfileId(id) {
  try {
    await navigator.clipboard.writeText(String(id))
    profileCopied.value = `已复制档案编号 #${id}`
  } catch {
    profileCopied.value = '复制失败，请手动记录档案编号。'
  }
}

async function loadSnapshots() {
  const request = ++snapshotRequest
  snapshotsLoading.value = true
  snapshotListError.value = ''
  try {
    const data = await api.snapshots(props.projectId, { page: snapshotPage.value, page_size: snapshotPageSize.value, q: snapshotQuery.value })
    if (request !== snapshotRequest) return
    snapshots.value = data.items
    selectedSnapshots.value = selectedSnapshots.value.filter(id => data.items.some(row => row.id === id))
    snapshotTotal.value = data.total
  } catch (e) {
    if (request === snapshotRequest && e.name !== 'AbortError') snapshotListError.value = describeError(e)
  } finally {
    if (request === snapshotRequest) snapshotsLoading.value = false
  }
}

async function goToSnapshots(page, query = snapshotQuery.value, size = snapshotPageSize.value) {
  const next = { ...route.query, tab: undefined, profile: undefined,
    q: query.trim() || undefined, page: page > 1 ? String(page) : undefined,
    size: size === 20 ? undefined : String(size) }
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
  if (id !== section.value || profileId.value) {
    return router.push({ query: { ...route.query, profile: undefined, tab: id === 'snapshots' ? undefined : id } })
  }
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
    await Promise.all([goToSnapshots(1, ''), loadCustomers()])
  } catch (e) {
    handleError(e)
  } finally {
    importing.value = false
  }
}

function onImportFileChange(event) {
  importFile.value = event.target.files && event.target.files[0] ? event.target.files[0] : null
}

async function loadProfile(id, silent = false) {
  profileDetailRequest?.abort()
  const request = new AbortController()
  profileDetailRequest = request
  const project = props.projectId
  profileError.value = ''
  profileFactsError.value = ''
  profileLoading.value = true
  if (!silent) {
    profileDetail.value = null
    profileFacts.value = []
  }
  try {
    const detail = await api.profile(project, id, request.signal)
    if (request.signal.aborted) return
    profileDetail.value = detail
    if (focusProfile) {
      await nextTick()
      if (request.signal.aborted) return
      profileHeading.value?.focus()
      focusProfile = false
    }
    const latest = (detail.snapshots || [])[0]
    if (latest) {
      const snapshot = await api.snapshot(project, latest.id, request.signal)
      if (request.signal.aborted) return
      profileFacts.value = snapshot.facts || []
    }
  } catch (e) {
    if (!request.signal.aborted) {
      if (profileDetail.value) profileFactsError.value = e.message
      else profileError.value = e.message
    }
  } finally {
    if (!request.signal.aborted) profileLoading.value = false
  }
}

async function openSnapshot(row, silent = false) {
  snapshotDetailError.value = ''
  if (!silent) {
    snapshotRawText.value = ''
    snapshotDetail.value = null
  }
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

async function saveSnapshot() {
  if (!snapshotDetail.value || snapshotDownloading.value) return
  snapshotDetailError.value = ''
  snapshotDownloading.value = true
  try {
    await downloadSnapshot(props.projectId, snapshotDetail.value, timeoutSignal(45000))
  } catch (failure) {
    snapshotDetailError.value = describeError(failure)
  } finally {
    snapshotDownloading.value = false
  }
}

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
const diffPage = ref(1)
const diffPageSize = ref(50)
const pagedDiffRows = computed(() => filteredDiffRows.value.slice((diffPage.value - 1) * diffPageSize.value, diffPage.value * diffPageSize.value))
watch([diffMode, diffStatus, diffQuery, diffDomain, diffImpact], () => { diffPage.value = 1 })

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
  if (detailId) return openSnapshot({ id: detailId })
  error.value = ''
  message.value = ''
  permissionDenied.value = false
  const loaders = { snapshots: loadSnapshots, diff: loadComparisonOptions,
    profiles: () => profileId.value ? loadProfile(profileId.value) : loadProfiles() }
  return Promise.all([loadCustomers(), loaders[section.value]?.()])
}

function autoRefreshCurrent() {
  if (detailId) return openSnapshot({ id: detailId }, true)
  if (section.value === 'snapshots') return loadSnapshots()
  if (section.value === 'profiles') return profileId.value ? loadProfile(profileId.value, true) : loadProfiles()
  if (section.value === 'customers') return loadCustomers()
  return undefined
}

onMounted(refresh)
useAutoRefresh(autoRefreshCurrent, { interval: 15000 })
watch([section, snapshotQuery, snapshotPage, snapshotPageSize], () => {
  if (detailId || route.name !== 'environments' || section.value !== 'snapshots') return
  snapshotFilter.value = snapshotQuery.value
  return loadSnapshots()
})
watch(section, value => {
  if (!detailId && value === 'diff') return loadComparisonOptions()
})
watch(profileQuery, value => { profileFilter.value = value })
watch([() => props.projectId, section, profileId, profileQuery, profileCustomer, profilePage, profilePageSize, profileSort],
  ([project, tab, id], [priorProject, priorTab, priorId]) => {
    profileListRequest?.abort()
    profileDetailRequest?.abort()
    if (detailId || route.name !== 'environments' || tab !== 'profiles') {
      returnToProfile = null
      focusProfile = false
      return
    }
    if (project === priorProject && tab === priorTab && id !== priorId) {
      returnToProfile = id ? null : priorId
      focusProfile = !!id
    }
    return id ? loadProfile(id) : loadProfiles()
  })
onBeforeUnmount(() => { profileListRequest?.abort(); profileDetailRequest?.abort() })
</script>

<template>
  <div :class="{ 'fit-page': !detailId && !profileId && ['snapshots', 'profiles', 'customers'].includes(section) }">
    <PageHeader :title="detailId ? '环境快照 #' + detailId : '客户环境'"
      :description="detailId ? snapshotDetail?.anonymous_host_alias : '从脱敏报告建立环境档案，查看快照与环境差异。'">
      <template #actions>
        <RouterLink v-if="detailId" class="button" :to="{ name: 'environments', params: { projectId }, query: environmentReturnQuery }">{{ profileId ? '返回环境档案' : '返回环境列表' }}</RouterLink>
        <span class="muted auto-refresh-hint">每 15 秒自动刷新</span>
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

    <section v-if="!detailId && section === 'customers'" class="surface list-card customer-list-card" aria-labelledby="customers-heading">
      <header class="section-heading"><h2 id="customers-heading">客户</h2></header>
      <div class="toolbar"><label for="environment-customer-filter">查找客户</label><input id="environment-customer-filter" v-model="customerFilter" placeholder="名称、编码或 ID" /></div>
      <StatePanel v-if="customersLoading && !customers.length" kind="loading" title="正在读取客户" />
      <DataTable v-else-if="pagedCustomers.length" label="客户列表">
        <thead><tr><th scope="col">ID</th><th scope="col">名称</th><th scope="col">编码</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="c in pagedCustomers" :key="c.id">
            <td>{{ c.id }}</td>
            <td>{{ c.name }}</td>
            <td class="muted">{{ c.code || '—' }}</td>
            <td><button v-if="canEdit" type="button" class="text-button danger-text" :disabled="deleting === `customer-${c.id}`" @click="deleteCustomerRow(c)">{{ deleting === `customer-${c.id}` ? '删除中…' : '删除' }}</button></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else :title="customerFilter ? '没有匹配的客户' : '暂无客户'" />
      <Pagination label="客户分页" :total="visibleCustomers.length" :page="customerPage" :page-size="customerPageSize" :disabled="customersLoading" @update:page="customerPage = $event" @update:page-size="size => { customerPageSize = size; customerPage = 1 }" />
    </section>

    <dialog v-if="canEdit" ref="customerDialog" class="confirm-dialog" aria-labelledby="env-customer-title">
      <form class="dialog-form" @submit.prevent="async () => { await createCustomer(); if (!error) { openSection('customers'); customerDialog.close() } }">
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
      <form class="dialog-form" @submit.prevent="async () => { await submitImport(); if (!error && importResult) importDialog.close() }">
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
    <section v-if="!detailId && section === 'profiles' && !profileId" ref="profileList" class="surface list-card" tabindex="-1" aria-labelledby="profiles-heading">
      <header class="section-heading">
        <h2 id="profiles-heading">环境档案</h2>
        <button v-if="canEdit && selectedProfiles.length" type="button" class="danger-outline" :disabled="Boolean(batchDeleting)" @click="deleteSelectedProfiles">{{ batchDeleting === 'profile' ? '批量删除中…' : `批量删除所选（${selectedProfiles.length}）` }}</button>
      </header>
      <p v-if="batchNotice" class="toolbar muted" role="status">{{ batchNotice }}</p>
      <form class="toolbar" @submit.prevent="changeProfileQuery({ profile_q: profileFilter.trim() || undefined, profile_page: undefined })">
        <div class="row"><label for="environment-profile-filter">查找主机</label>
          <input id="environment-profile-filter" v-model="profileFilter" maxlength="160" placeholder="主机别名、客户或 #档案编号" />
        </div>
        <div class="row">
          <button type="submit">搜索档案</button>
          <button v-if="profileQuery || profileCustomer || profileSort === 'newest' || profilePage > 1" type="button"
            @click="profileFilter = ''; changeProfileQuery({ profile_q: undefined, profile_customer: undefined, profile_sort: undefined, profile_page: undefined })">清除筛选</button>
        </div>
        <div class="row"><label for="environment-profile-customer">关联客户</label>
          <select id="environment-profile-customer" :value="profileCustomer" @change="changeProfileQuery({ profile_customer: $event.target.value || undefined, profile_page: undefined })">
            <option value="">全部客户</option><option v-for="row in customers" :key="row.id" :value="row.id">{{ row.name }}</option>
          </select>
        </div>
        <div class="row"><label for="environment-profile-order">建档顺序</label>
          <select id="environment-profile-order" :value="profileSort" @change="changeProfileQuery({ profile_sort: $event.target.value === 'newest' ? 'newest' : undefined, profile_page: undefined })">
            <option value="oldest">最早优先</option><option value="newest">最新优先</option>
          </select>
        </div>
      </form>
      <div v-if="profileCopied" class="toolbar" role="status">{{ profileCopied }}</div>
      <StatePanel v-if="profileListError && !profiles.length" kind="error" title="环境档案加载失败" :detail="profileListError"><button type="button" @click="loadProfiles">重试</button></StatePanel>
      <StatePanel v-else-if="profilesLoading && !profiles.length" kind="loading" title="正在读取环境档案" />
      <DataTable v-else-if="profiles.length" class="profile-table" label="环境档案列表">
        <thead><tr>
          <th v-if="canEdit" scope="col" class="select-col"><input type="checkbox" aria-label="选择全部环境档案" :checked="profiles.length > 0 && profiles.every(p => selectedProfiles.includes(p.id))" :indeterminate="selectedProfiles.length > 0 && !profiles.every(p => selectedProfiles.includes(p.id))" @change="toggleAllProfiles" /></th>
          <th scope="col">档案编号</th><th scope="col">主机别名</th><th scope="col">客户</th><th scope="col">快照数</th><th scope="col">建档时间</th><th scope="col">说明</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="p in profiles" :key="p.id">
            <td v-if="canEdit" class="select-col"><input type="checkbox" :aria-label="`选择环境档案 #${p.id}`" :checked="selectedProfiles.includes(p.id)" @change="toggleProfile(p.id)" /></td>
            <td><button type="button" class="text-button" :aria-label="`复制档案编号 ${p.id}`" @click="copyProfileId(p.id)">#{{ p.id }}</button></td>
            <td>{{ p.host_alias }}</td>
            <td>{{ (p.customer || {}).name || '—' }}</td>
            <td>{{ p.snapshot_count }}</td>
            <td class="profile-date nowrap"><time :datetime="p.created_at" :title="relativeTime(p.created_at)">{{ formatTime(p.created_at) }}</time></td>
            <td class="muted">{{ p.description || '—' }}</td>
            <td><div class="cell-actions"><button type="button" :data-profile-link="p.id" @click="router.push({ query: { ...profileRouteQuery, profile: p.id } })">查看画像</button>
              <button v-if="canEdit" type="button" class="text-button danger-text" :disabled="deleting === `profile-${p.id}`" @click="deleteProfileRow(p)">{{ deleting === `profile-${p.id}` ? '删除中…' : '删除' }}</button></div></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else :title="profileQuery || profileCustomer ? '没有匹配的主机' : '暂无环境档案'" />
      <Pagination
        v-if="!profileListError"
        label="环境档案分页"
        :total="profileTotal"
        :page="profilePage"
        :page-size="profilePageSize"
        :page-sizes="pageSizes"
        :disabled="profilesLoading"
        @update:page="next => changeProfileQuery({ profile_page: next > 1 ? String(next) : undefined })"
        @update:page-size="size => changeProfileQuery({ profile_size: size === 20 ? undefined : String(size), profile_page: undefined })"
      />
    </section>

    <template v-if="!detailId && profileId">
      <div class="row profile-back"><RouterLink class="button" :to="{ query: profileRouteQuery }">返回环境档案列表</RouterLink></div>
      <StatePanel v-if="profileLoading && !profileDetail" kind="loading" title="正在读取环境画像" />
      <StatePanel v-else-if="profileError" kind="error" title="环境画像加载失败" :detail="profileError"><button @click="loadProfile(profileId)">重试</button></StatePanel>
      <template v-else-if="profileDetail">
        <section class="surface environment-record">
          <header class="section-heading">
            <div><h2 ref="profileHeading" tabindex="-1">九域画像 · {{ profileDetail.host_alias }}</h2><p>档案 #{{ profileDetail.id }}</p></div>
            <RouterLink v-if="profileDetail.snapshots?.[0]" class="button"
              :to="{ name: 'environment-detail', params: { projectId, snapshotId: profileDetail.snapshots[0].id }, query: environmentReturnQuery }">
              打开最新快照 #{{ profileDetail.snapshots[0].id }}
            </RouterLink>
          </header>
          <StatePanel v-if="!profileDetail.snapshots?.length" title="该档案暂无快照" />
        </section>
        <StatePanel v-if="profileFactsError" kind="error" title="最新快照事实加载失败" :detail="profileFactsError"><button @click="loadProfile(profileId)">重试</button></StatePanel>
        <StatePanel v-else-if="profileLoading" kind="loading" title="正在读取最新快照事实" />
        <EnvironmentSnapshotFacts v-else-if="profileDetail.snapshots?.length" :key="profileDetail.id" :facts="profileFacts" :domains="DOMAINS" :domain-of="domainOf" />
      </template>
    </template>

    <section v-if="!detailId && section === 'snapshots'" class="surface list-card" aria-labelledby="snapshots-heading">
      <header class="section-heading">
        <h2 id="snapshots-heading">环境快照</h2>
        <div class="row"><span class="muted">共 {{ snapshotTotal }} 份</span>
          <button v-if="canEdit && selectedSnapshots.length" type="button" class="danger-outline" :disabled="Boolean(batchDeleting)" @click="deleteSelectedSnapshots">{{ batchDeleting === 'snapshot' ? '批量删除中…' : `批量删除所选（${selectedSnapshots.length}）` }}</button>
        </div>
      </header>
      <p v-if="batchNotice" class="toolbar muted" role="status">{{ batchNotice }}</p>
      <form class="toolbar" @submit.prevent="goToSnapshots(1, snapshotFilter)">
        <label for="snapshot-filter">查找快照</label><input id="snapshot-filter" v-model="snapshotFilter" maxlength="160" placeholder="主机别名、快照 ID 或报告 ID" />
        <button type="submit" :disabled="snapshotsLoading">搜索快照</button>
        <button v-if="snapshotQuery" type="button" @click="goToSnapshots(1, '')">清除搜索</button>
      </form>
      <StatePanel v-if="snapshotListError && !snapshots.length" kind="error" title="环境快照加载失败" :detail="snapshotListError"><button type="button" @click="loadSnapshots">重试</button></StatePanel>
      <StatePanel v-else-if="snapshotsLoading && !snapshots.length" kind="loading" title="正在读取环境快照" />
      <DataTable v-else-if="snapshots.length" label="环境快照列表">
        <thead><tr>
          <th v-if="canEdit" scope="col" class="select-col"><input type="checkbox" aria-label="选择全部环境快照" :checked="snapshots.length > 0 && snapshots.every(s => selectedSnapshots.includes(s.id))" :indeterminate="selectedSnapshots.length > 0 && !snapshots.every(s => selectedSnapshots.includes(s.id))" @change="toggleAllSnapshots" /></th>
          <th scope="col">快照</th><th scope="col">主机别名</th><th scope="col">报告 ID</th><th scope="col">采集时间</th>
          <th scope="col">模式</th><th scope="col">事实数</th><th scope="col">警告</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="item in snapshots" :key="item.id">
          <td v-if="canEdit" class="select-col"><input type="checkbox" :aria-label="`选择环境快照 #${item.id}`" :checked="selectedSnapshots.includes(item.id)" @change="toggleSnapshot(item.id)" /></td>
          <td><RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: item.id }, query: snapshotListQuery }">快照 #{{ item.id }}</RouterLink></td>
          <td>{{ item.anonymous_host_alias }}</td><td class="muted"><code>{{ item.report_id }}</code></td>
          <td><time :datetime="item.collected_at">{{ formatTime(item.collected_at) }}</time></td>
          <td>{{ item.deep_mode ? '深度' : '基础' }}</td><td>{{ item.summary?.fact_count ?? '—' }}</td><td>{{ item.warnings?.length || 0 }}</td>
          <td><button v-if="canEdit" type="button" class="text-button danger-text" :disabled="deleting === `snapshot-${item.id}`" @click="deleteSnapshotRow(item)">{{ deleting === `snapshot-${item.id}` ? '删除中…' : '删除' }}</button></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else :title="snapshotQuery ? '没有匹配的环境快照' : '暂无环境快照'" />
      <Pagination
        v-if="!snapshotListError"
        label="环境快照分页"
        :total="snapshotTotal"
        :page="snapshotPage"
        :page-size="snapshotPageSize"
        :page-sizes="pageSizes"
        :disabled="snapshotsLoading"
        @update:page="next => goToSnapshots(next, snapshotFilter, snapshotPageSize)"
        @update:page-size="size => goToSnapshots(1, snapshotFilter, size)"
      />
    </section>

    <StatePanel v-if="detailId && snapshotDetailError && !snapshotDetail" kind="error" title="快照加载失败" :detail="snapshotDetailError"><button @click="refresh">重试</button></StatePanel>
    <StatePanel v-else-if="detailId && !snapshotDetail" kind="loading" title="正在读取环境快照" />
    <template v-if="snapshotDetail">
      <section class="surface environment-record" aria-label="报告归档">
        <header class="section-heading">
          <div><h2>报告归档</h2><p><time :datetime="snapshotDetail.collected_at">{{ formatTime(snapshotDetail.collected_at) }}</time>
            · {{ snapshotDetail.deep_mode ? '深度采集' : '基础采集' }} · 采集器 {{ snapshotDetail.tool_version || '未知' }}</p></div>
          <div class="row">
            <button v-if="!snapshotRawText" :disabled="snapshotRawLoading" @click="loadRaw">{{ snapshotRawLoading ? '读取中…' : '查看原始报告' }}</button>
            <button v-else @click="snapshotRawText = ''">关闭原始报告</button>
            <button :disabled="snapshotDownloading" @click="saveSnapshot">{{ snapshotDownloading ? '正在校验摘要…' : '下载报告 JSON' }}</button>
            <RouterLink class="button primary" v-if="canEdit" :to="{ name: 'validation-new', params: { projectId }, query: { snapshot: detailId } }">用此快照发起验证</RouterLink>
          </div>
        </header>
        <details><summary>报告标识与 SHA-256</summary>
          <dl class="snapshot-identifiers"><dt>报告 ID</dt><dd>{{ snapshotDetail.report_id }}</dd>
            <dt>Schema</dt><dd>{{ snapshotDetail.schema_version }}</dd>
            <dt>SHA-256</dt><dd><code>{{ snapshotDetail.raw_sha256 }}</code></dd></dl>
        </details>
        <pre v-if="snapshotRawText" class="raw-environment-report" aria-label="原始报告预览" tabindex="0">{{ snapshotRawText }}</pre>
        <p v-if="snapshotDetailError" class="inline-error" role="alert">{{ snapshotDetailError }}</p>
      </section>
      <EnvironmentSnapshotFacts :key="snapshotDetail.id" :facts="snapshotDetail.facts || []" :domains="DOMAINS" :domain-of="domainOf" />
    </template>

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
        <DataTable v-if="pagedDiffRows.length" class="diff-table" label="快照差异明细">
          <thead><tr><th scope="col">字段</th><th scope="col">基准值</th><th scope="col">目标值</th><th scope="col">状态</th><th scope="col">影响</th><th scope="col">证据</th></tr></thead>
          <tbody><tr v-for="row in pagedDiffRows" :key="`${row.scope}-${row.subject_id}-${row.fact_key}`">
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
        <Pagination v-if="filteredDiffRows.length" label="快照差异分页" framed :total="filteredDiffRows.length" :page="diffPage" :page-size="diffPageSize" :page-sizes="[20, 50, 100]" @update:page="diffPage = $event" @update:page-size="size => { diffPageSize = size; diffPage = 1 }" />
      </template>
      <p v-else-if="!diffLoading" class="muted">选择两个快照后点击比较；未采集事实不会被当作相同。</p>
    </div>
  </div>
</template>

<style scoped>
.environment-record { padding: var(--space-4); min-width: 0; }
.environment-record summary { cursor: pointer; }
.profile-back { margin-bottom: var(--space-3); }
.profile-table :deep(table) { min-width: 50rem; }
.profile-table :deep(th),
.profile-table :deep(td:last-child),
.profile-date { white-space: nowrap; }
#environment-profile-filter { width: min(18rem, 100%); }
.snapshot-identifiers { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: var(--space-2) var(--space-3); }
.snapshot-identifiers dt { color: var(--muted); }
.snapshot-identifiers dd { margin: 0; overflow-wrap: anywhere; }
.raw-environment-report { max-height: 26rem; overflow: auto; }
.comparison-selection { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) auto; align-items: end; gap: var(--space-3); }
.diff-field, .diff-filter-grid { display: grid; min-width: 0; gap: var(--space-2); }
.diff-field :is(input, select) { min-width: 0; width: 100%; }
.diff-filter-grid { grid-template-columns: repeat(auto-fit, minmax(min(156px, 100%), 1fr)); }
.diff-table { max-height: 31rem; }
.diff-table td, .diff-table th { overflow-wrap: break-word; }
.diff-table td:nth-child(-n+3) { min-width: 100px; }
.diff-table summary { white-space: nowrap; cursor: pointer; }
@media (max-width: 600px) { .comparison-selection { grid-template-columns: minmax(0, 1fr); } }
</style>

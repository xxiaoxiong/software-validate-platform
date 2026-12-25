<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { useAutoRefresh } from '../app/useAutoRefresh'
import { confirmAction } from '../app/confirm'
import { formatTime } from '../app/presentation'
import { validationTaskRoute } from '../app/task-routes'
import DataTable from '../components/ui/DataTable.vue'
import Pagination from '../components/ui/Pagination.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const allowed = role => ['delivery', 'engineer', 'admin'].includes(role)
const editable = computed(() => allowed(props.projectRole) && allowed(props.user?.role))
const error = ref('')
const loading = ref(false)
const deletingId = ref(null)
const selectedIds = ref([])
const batchDeleting = ref(false)
const notice = ref('')
const allSelected = computed(() => data.value.items.length > 0 && data.value.items.every(item => selectedIds.value.includes(item.id)))
const page = ref(1)
const pageSizes = [10, 20, 50, 100]
const pageSize = computed(() => pageSizes.includes(Number(route.query.size)) ? Number(route.query.size) : 20)
const data = ref({ items: [], total: 0 })
const phases = {
  prepare: '选择资产', assets: '已固定资产', precheck: '静态预检', plan: '复现计划',
  sandbox: '分析与复现', deployment: '部署与检查', acceptance: '人工验收', report: '已归档报告',
}
const statuses = {
  UNVERIFIED: '未验证', DRAFT: '待确认', DRAFT_MANUAL_REVIEW: '需人工核对', CONFIRMED: '已确认',
  RUNNING: '运行中', QUEUED: '等待执行', CREATING: '创建中', WAITING_USER: '等待操作', SIGNED: '已签验',
  VERIFIED: '复现已验证', PASS: '通过', PASS_IN_SCOPE: '范围内通过', CONDITIONAL: '有条件通过',
  DEGRADED: '存在复现差异', RISK: '有风险', INCOMPLETE: '未完成', BLOCKED: '阻断',
  FAILED: '失败', FAIL: '检查未通过', CHECKS_FAILED: '自动检查失败', ERROR: '错误', CANCELLED: '已取消',
  NEEDS_MANUAL_RECOVERY: '需人工恢复', STOPPED: '已停止', DELETED: '已删除',
}
const filterKeys = ['q', 'customer', 'product', 'phase', 'status', 'pending_acceptance', 'from', 'to']
const applied = computed(() => Object.fromEntries(filterKeys.map(key => [key, typeof route.query[key] === 'string' ? route.query[key] : ''])))
const filters = ref({ ...applied.value })
const hasFilters = computed(() => Object.values(applied.value).some(Boolean))
const advanced = computed(() => filterKeys.slice(1).some(key => applied.value[key]))
const filterError = ref('')
let queryNumber = 0

function dayBoundary(value, nextDay = false) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return ''
  const day = new Date(`${value}T00:00:00`)
  if (!Number.isFinite(day.getTime())) return ''
  if (nextDay) day.setDate(day.getDate() + 1)
  return day.toISOString()
}

async function load() {
  const request = ++queryNumber
  const wantedPage = Number(route.query.page || 1)
  page.value = Number.isSafeInteger(wantedPage) && wantedPage > 0 ? wantedPage : 1
  loading.value = true
  error.value = ''
  const { from, to, ...terms } = applied.value
  const params = { ...terms, page: page.value, page_size: pageSize.value, created_from: dayBoundary(from), created_before: dayBoundary(to, true) }
  try {
    const result = await api.validationTasks(props.projectId, Object.fromEntries(Object.entries(params).filter(([, value]) => value !== '')))
    if (request === queryNumber) {
      if (!result.items.length && result.total > 0 && page.value > 1) {
        const last = Math.max(1, Math.ceil(result.total / (result.page_size || pageSize.value)))
        if (last < page.value) {
          loading.value = false
          await navigate(last)
          return
        }
      }
      data.value = result
      selectedIds.value = selectedIds.value.filter(id => result.items.some(item => item.id === id))
    }
  } catch (failure) {
    if (request === queryNumber && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (request === queryNumber) loading.value = false
  }
}

async function navigate(next, values = applied.value, size = pageSize.value) {
  filterError.value = ''
  if (values.from && values.to && values.from > values.to) {
    filterError.value = '结束日期不能早于开始日期。'
    return
  }
  const query = { ...route.query }
  for (const key of [...filterKeys, 'page', 'size']) delete query[key]
  for (const key of filterKeys) {
    if (values[key]?.trim()) query[key] = values[key].trim()
  }
  if (size !== 20) query.size = String(size)
  if (next > 1) query.page = String(next)
  if (router.resolve({ query }).fullPath === route.fullPath) await load()
  else await router.push({ query })
}

function resetFilters() {
  filters.value = Object.fromEntries(filterKeys.map(key => [key, '']))
  navigate(1, filters.value)
}

async function deleteTask(item) {
  if (deletingId.value || batchDeleting.value) return
  if (!await confirmAction(`删除验证任务「${item.title}」及其关联验证环境？历史部署运行与报告会保留。`, {
    title: '删除验证任务', confirmLabel: '确认删除',
  })) return
  deletingId.value = item.id
  error.value = ''
  notice.value = ''
  try {
    await api.deleteValidationTask(props.projectId, item.id)
    if (route.query.task === String(item.id)) await router.replace({ query: {} })
    await load()
  } catch (failure) {
    error.value = failure.message
  } finally {
    deletingId.value = null
  }
}

function toggleAll() {
  selectedIds.value = allSelected.value ? [] : data.value.items.map(item => item.id)
}

function toggleSelected(id) {
  selectedIds.value = selectedIds.value.includes(id) ? selectedIds.value.filter(value => value !== id) : [...selectedIds.value, id]
}

async function deleteSelected() {
  if (batchDeleting.value || !selectedIds.value.length) return
  const ids = [...selectedIds.value]
  const tasks = data.value.items.filter(item => ids.includes(item.id))
  if (!await confirmAction(`删除所选的 ${ids.length} 个验证任务及关联验证环境？历史部署运行与报告会保留。`, {
    title: '批量删除验证任务', confirmLabel: `确认删除 ${ids.length} 项`,
  })) return
  batchDeleting.value = true
  error.value = ''
  notice.value = ''
  let deleted = 0
  const failures = []
  for (const item of tasks) {
    try {
      await api.deleteValidationTask(props.projectId, item.id)
      deleted += 1
    } catch (failure) {
      failures.push(`#${item.id} ${item.title}：${failure.message}`)
    }
  }
  batchDeleting.value = false
  selectedIds.value = []
  notice.value = `批量删除完成：成功 ${deleted} 项${failures.length ? `，失败 ${failures.length} 项` : ''}。${failures.length ? failures.slice(0, 3).join('；') : ''}`
  await load()
}

watch(() => route.fullPath, () => {
  if (route.name === 'dashboard') {
    filters.value = { ...applied.value }
    load()
  }
})

onMounted(() => {
  load()
})
useAutoRefresh(() => { if (route.name === 'dashboard' && route.query.view === 'tasks') return load() }, { interval: 15000 })
</script>

<template>
  <section class="surface list-card task-table-surface">
      <form class="validation-filters" @submit.prevent="navigate(1, filters)">
        <div class="toolbar">
          <label for="validation-search">查找任务</label><input id="validation-search" v-model.trim="filters.q" maxlength="160" placeholder="按任务名称搜索" />
          <button :disabled="loading">搜索</button>
          <button v-if="hasFilters" type="button" @click="resetFilters">清除筛选</button>
          <span class="toolbar-spacer"></span>
          <span class="muted auto-refresh-hint">每 15 秒自动刷新</span>
          <button v-if="editable && selectedIds.length" type="button" class="danger-outline" :disabled="batchDeleting || Boolean(deletingId)" @click="deleteSelected">
            {{ batchDeleting ? '批量删除中…' : `批量删除所选（${selectedIds.length}）` }}
          </button>
        </div>
        <details :open="advanced || undefined">
          <summary>更多筛选</summary>
          <div class="validation-filter-grid">
            <div><label for="validation-customer">客户或主机</label><input id="validation-customer" v-model.trim="filters.customer" maxlength="128" /></div>
            <div><label for="validation-product">产品</label><input id="validation-product" v-model.trim="filters.product" maxlength="160" /></div>
            <div><label for="validation-phase">阶段</label><select id="validation-phase" v-model="filters.phase"><option value="">全部阶段</option><option v-for="(label, value) in phases" :key="value" :value="value">{{ label }}</option></select></div>
            <div><label for="validation-status">状态</label><select id="validation-status" v-model="filters.status"><option value="">全部状态</option><option v-for="(label, value) in statuses" :key="value" :value="value">{{ label }}</option></select></div>
            <div><label for="validation-acceptance">验收</label><select id="validation-acceptance" v-model="filters.pending_acceptance"><option value="">不限</option><option value="true">待业务签验</option></select></div>
            <div class="validation-dates">
              <div><label for="validation-from">开始日期</label><input id="validation-from" v-model="filters.from" type="date" /></div>
              <div><label for="validation-to">结束日期</label><input id="validation-to" v-model="filters.to" type="date" /></div>
            </div>
          </div>
        </details>
        <p v-if="filterError" class="inline-error" role="alert">{{ filterError }}</p>
      </form>
      <p v-if="notice" class="toolbar muted" role="status">{{ notice }}</p>
      <StatePanel v-if="error && !data.items.length" kind="error" title="无法读取验证任务" :detail="error"><button type="button" @click="load()">重试</button></StatePanel>
      <StatePanel v-else-if="loading && !data.items.length" kind="loading" title="正在载入验证任务" />
      <DataTable v-else-if="data.items.length" label="验证任务列表" :aria-busy="loading">
        <thead><tr>
          <th v-if="editable" scope="col" class="select-col"><input type="checkbox" aria-label="选择全部任务" :checked="allSelected" :indeterminate="selectedIds.length > 0 && !allSelected" @change="toggleAll" /></th>
          <th scope="col">验证任务</th><th scope="col">环境与产品</th><th scope="col">阶段</th><th scope="col">当前结论</th><th scope="col">创建时间</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="item in data.items" :key="item.id">
          <td v-if="editable" class="select-col"><input type="checkbox" :aria-label="`选择任务 #${item.id}`" :checked="selectedIds.includes(item.id)" @change="toggleSelected(item.id)" /></td>
          <td><RouterLink :to="validationTaskRoute(projectId, item.id, { draft: !item.current_attempt })">{{ item.title }} <code>#{{ item.id }}</code></RouterLink></td>
          <td v-if="item.current_attempt">
            <span v-if="item.customer_name">{{ item.customer_name }} · </span>{{ item.current_attempt.binding.snapshot_alias }}
            <div class="muted">{{ item.current_attempt.binding.product_name }} {{ item.current_attempt.binding.version_name }}</div>
          </td><td v-else>未绑定</td>
          <td>{{ phases[item.phase] }}</td><td><StatusBadge :status="item.status"
            :label="item.pending_acceptance && item.status === 'WAITING_USER' ? '待签验' : undefined" />
            <span v-if="item.pending_acceptance && item.status !== 'WAITING_USER'" class="muted acceptance-pending">待签验</span></td><td><time :datetime="item.created_at">{{ formatTime(item.created_at) }}</time></td>
          <td><button v-if="editable" type="button" class="text-button danger-text" :disabled="deletingId === item.id" @click="deleteTask(item)">{{ deletingId === item.id ? '删除中…' : '删除' }}</button></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else-if="hasFilters" title="暂无匹配任务" detail="调整客户、产品、阶段、状态或创建时间筛选。" />
      <StatePanel v-else title="暂无验证任务" detail="点击「新建部署验证」，在同一任务中完成目标环境、软件交付、安装方式选择与就绪检查。" />
      <Pagination
        v-if="!error"
        label="任务分页"
        :total="data.total"
        :page="page"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :disabled="loading"
        @update:page="next => navigate(next)"
        @update:page-size="size => navigate(1, applied.value, size)"
      />
  </section>
</template>

<style scoped>
.task-table-surface { flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; margin-bottom: 0; }
.task-table-surface > .data-table { flex: 1 1 auto; min-height: 0; overflow: auto; }
.validation-filters { padding: 8px 12px; }
.validation-filters .toolbar { padding: 0; }
.validation-filters summary { cursor: pointer; color: var(--brand-text); margin-top: var(--space-2); }
.validation-filter-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr)); gap: var(--space-3); margin-top: var(--space-3); }
.validation-filter-grid > div { display: grid; gap: var(--space-1); min-width: 0; }
.validation-filter-grid :is(input, select) { width: 100%; min-width: 0; }
.validation-filter-grid .validation-dates { grid-column: span 2; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); }
.acceptance-pending { display: block; margin-block-start: var(--space-1); }
.select-col { width: 42px; padding-inline: 12px; }
.select-col input { margin: 0; }
.toolbar:empty { display: none; }
.toolbar-spacer { margin-inline-start: auto; }
@media (max-width: 520px) { .validation-filter-grid .validation-dates { grid-column: 1 / -1; } }
</style>

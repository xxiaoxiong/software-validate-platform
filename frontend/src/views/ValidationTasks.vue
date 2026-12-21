<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { Plus, RefreshCw } from '@lucide/vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { formatTime } from '../app/presentation'
import { validationContext } from '../app/validation-context'
import PageHeader from '../components/ui/PageHeader.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const allowed = role => ['delivery', 'engineer', 'admin'].includes(role)
const editable = computed(() => allowed(props.projectRole) && allowed(props.user?.role))
const context = computed(() => validationContext(route.query))
const dialog = ref(null)
const title = ref('')
const error = ref('')
const formError = ref('')
const loading = ref(false)
const creating = ref(false)
const page = ref(1)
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
let requestKey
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
  const params = { ...terms, page: page.value, created_from: dayBoundary(from), created_before: dayBoundary(to, true) }
  try {
    const result = await api.validationTasks(props.projectId, Object.fromEntries(Object.entries(params).filter(([, value]) => value !== '')))
    if (request === queryNumber) data.value = result
  } catch (failure) {
    if (request === queryNumber && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (request === queryNumber) loading.value = false
  }
}

async function navigate(next, values = applied.value) {
  filterError.value = ''
  if (values.from && values.to && values.from > values.to) {
    filterError.value = '结束日期不能早于开始日期。'
    return
  }
  const query = { ...route.query }
  for (const key of [...filterKeys, 'page']) delete query[key]
  for (const key of filterKeys) {
    if (values[key]?.trim()) query[key] = values[key].trim()
  }
  if (next > 1) query.page = String(next)
  if (router.resolve({ query }).fullPath === route.fullPath) await load()
  else await router.push({ query })
}

function resetFilters() {
  filters.value = Object.fromEntries(filterKeys.map(key => [key, '']))
  navigate(1, filters.value)
}

function open() {
  if (!editable.value) return
  title.value = ''
  formError.value = ''
  requestKey = crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
  dialog.value?.showModal()
}

async function create() {
  if (creating.value || !title.value.trim()) return
  creating.value = true
  formError.value = ''
  try {
    const task = await api.createValidationTask(props.projectId, { title: title.value, request_key: requestKey })
    dialog.value.close()
    await router.push({ name: 'validation-task', params: { projectId: props.projectId, taskId: task.id },
      query: context.value })
  } catch (failure) {
    formError.value = failure.message
  } finally {
    creating.value = false
  }
}

watch(() => route.fullPath, () => {
  if (route.name === 'wizard') {
    filters.value = { ...applied.value }
    load()
  }
})

onMounted(() => {
  load()
  if ((context.value.snapshot || context.value.source_product || route.query.new === '1') && editable.value) open()
})
</script>

<template>
  <div>
    <PageHeader title="验证任务" description="管理验证任务及历史尝试。绑定的资产、虚机任务和报告可在重新登录后恢复。">
      <template #actions><button type="button" :disabled="loading" @click="load()"><RefreshCw :size="15" />刷新</button>
        <button v-if="editable" type="button" class="primary" @click="open"><Plus :size="15" />新建验证任务</button>
      </template>
    </PageHeader>
    <section class="surface">
      <form class="validation-filters" @submit.prevent="navigate(1, filters)">
        <div class="toolbar">
          <label for="validation-search">查找任务</label><input id="validation-search" v-model.trim="filters.q" maxlength="160" placeholder="按任务名称搜索" />
          <button :disabled="loading">搜索</button>
          <button v-if="hasFilters" type="button" @click="resetFilters">清除筛选</button>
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
      <StatePanel v-if="error" kind="error" title="无法读取验证任务" :detail="error"><button @click="load()">重试</button></StatePanel>
      <StatePanel v-else-if="loading" kind="loading" title="正在载入验证任务" />
      <DataTable v-else-if="data.items.length" label="验证任务列表">
        <thead><tr><th scope="col">验证任务</th><th scope="col">环境与产品</th><th scope="col">阶段</th><th scope="col">当前结论</th><th scope="col">创建时间</th></tr></thead>
        <tbody><tr v-for="item in data.items" :key="item.id">
          <td><RouterLink :to="{ name: 'validation-task', params: { projectId, taskId: item.id } }">{{ item.title }} <code>#{{ item.id }}</code></RouterLink></td>
          <td v-if="item.current_attempt">
            <span v-if="item.customer_name">{{ item.customer_name }} · </span>{{ item.current_attempt.binding.snapshot_alias }}
            <div class="muted">{{ item.current_attempt.binding.product_name }} {{ item.current_attempt.binding.version_name }}</div>
          </td><td v-else>未绑定</td>
          <td>{{ phases[item.phase] }}</td><td><StatusBadge :status="item.status"
            :label="item.pending_acceptance && item.status === 'WAITING_USER' ? '待签验' : undefined" />
            <span v-if="item.pending_acceptance && item.status !== 'WAITING_USER'" class="muted acceptance-pending">待签验</span></td><td><time :datetime="item.created_at">{{ formatTime(item.created_at) }}</time></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else-if="hasFilters" title="暂无匹配任务" detail="调整客户、产品、阶段、状态或创建时间筛选。" />
      <StatePanel v-else title="暂无验证任务" detail="新建任务并固定客户快照和软件资产后，即可开始验证。" />
      <footer v-if="data.total > data.page_size" class="pagination"><span>共 {{ data.total }} 条 · 第 {{ page }} 页</span>
        <button :disabled="page === 1 || loading" @click="navigate(page - 1)">上一页</button>
        <button :disabled="page * data.page_size >= data.total || loading" @click="navigate(page + 1)">下一页</button>
      </footer>
    </section>

    <dialog ref="dialog" class="confirm-dialog" aria-labelledby="validation-dialog-title">
      <form class="dialog-form" @submit.prevent="create">
        <h2 id="validation-dialog-title">新建验证任务</h2>
        <p v-if="context.snapshot" class="muted">将带入快照 #{{ context.snapshot }}，请在准备阶段核对。</p>
        <p v-if="context.source_version" class="muted">将带入产品版本 #{{ context.source_version }}，请核对后选择制品、配方及契约。</p>
        <label for="validation-title">任务名称</label><input id="validation-title" v-model.trim="title" maxlength="160" required autofocus />
        <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p>
        <div class="dialog-actions"><button type="button" :disabled="creating" @click="dialog.close()">取消</button>
          <button class="primary" :disabled="creating || !title">创建并准备资产</button></div>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.validation-filters { padding: var(--space-3) var(--space-4); }
.validation-filters .toolbar { padding: 0; }
.validation-filters summary { cursor: pointer; color: var(--brand-text); margin-top: var(--space-2); }
.validation-filter-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(150px, 100%), 1fr)); gap: var(--space-3); margin-top: var(--space-3); }
.validation-filter-grid > div { display: grid; gap: var(--space-1); min-width: 0; }
.validation-filter-grid :is(input, select) { width: 100%; min-width: 0; }
.validation-filter-grid .validation-dates { grid-column: span 2; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); }
.acceptance-pending { display: block; margin-block-start: var(--space-1); }
@media (max-width: 520px) { .validation-filter-grid .validation-dates { grid-column: 1 / -1; } }
</style>

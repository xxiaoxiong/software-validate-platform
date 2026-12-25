<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { Plus } from '@lucide/vue'
import { useAutoRefresh } from '../app/useAutoRefresh'
import PageHeader from '../components/ui/PageHeader.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import DataTable from '../components/ui/DataTable.vue'
import Pagination from '../components/ui/Pagination.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import { api, waitJob } from '../api'
import { confirmAction } from '../app/confirm'
import { formatTime, jobLabel, remainingTime } from '../app/presentation'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const router = useRouter()
const allow = roles => roles.includes(props.user?.role) && roles.includes(props.projectRole)
const canCreate = computed(() => allow(['admin', 'engineer']))
const canControl = computed(() => allow(['admin', 'engineer', 'delivery']))
const query = computed(() => ({ q: String(route.query.q || ''), state: String(route.query.state || ''),
  backend: String(route.query.backend || ''), page: Math.max(1, Number.parseInt(route.query.page, 10) || 1) }))
const states = { CREATING: '创建中', RUNNING: '运行中', STOPPED: '已停止', ERROR: '错误', DELETING: '清理中', DELETED: '已删除' }
const pageSizes = [10, 20, 50, 100]
const pageSize = computed(() => pageSizes.includes(Number(route.query.size)) ? Number(route.query.size) : 20)

const list = ref([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const filters = ref({ ...query.value })
const clock = ref(Date.now())
const createForm = ref(null)
const createError = ref('')
const optionsLoading = ref(false)
const creating = ref(false)
const templates = ref([])
const plans = ref([])
const planInput = ref('')
const planLoading = ref(false)
const form = ref({ name: '', template_id: null, plan_id: '', ttl_hours: 2, mode: 'diagnostic' })
const task = ref(null)
const operations = ref({})
let listRequest
let timer
let disposed = false

const activePlan = computed(() => plans.value.find(item => item.id === Number(form.value.plan_id)))
const availableTemplates = computed(() => templates.value.filter(template =>
  (template.backend !== 'tcg' || props.user?.role === 'admin') &&
  (form.value.mode === 'diagnostic' || activePlan.value &&
    (!activePlan.value.os_image_id || activePlan.value.os_image_id === template.os_image_id) &&
    (!activePlan.value.plan?.backend || activePlan.value.plan.backend === template.backend))))
const formReady = computed(() => availableTemplates.value.some(item => item.id === form.value.template_id) &&
  Number.isInteger(form.value.ttl_hours) && form.value.ttl_hours >= 1 && form.value.ttl_hours <= 720 &&
  (form.value.mode === 'diagnostic' || Boolean(activePlan.value)))
watch(availableTemplates, choices => {
  if (!choices.some(item => item.id === form.value.template_id)) form.value.template_id = choices[0]?.id || null
})

async function load() {
  if (disposed) return
  listRequest?.abort()
  const request = new AbortController()
  listRequest = request
  loading.value = true
  error.value = ''
  try {
    const result = await api.sandboxes(props.projectId, { ...query.value, page_size: pageSize.value, summary: true }, request.signal)
    if (listRequest === request) {
      list.value = result.items
      total.value = result.total
      clock.value = Date.now()
    }
  } catch (failure) {
    if (listRequest === request && !request.signal.aborted) error.value = failure.message
  } finally {
    if (listRequest === request) loading.value = false
  }
}

function go(page = 1, values = filters.value, size = pageSize.value) {
  const q = (values.q || '').trim()
  return router.push({ query: { q: q || undefined, state: values.state || undefined, backend: values.backend || undefined,
    size: size === 20 ? undefined : String(size), page: page === 1 ? undefined : String(page) } })
}

function clearFilters() {
  filters.value = { ...filters.value, q: '', state: '', backend: '' }
  return go(1, { q: '', state: '', backend: '' })
}

async function openCreate() {
  createError.value = ''
  optionsLoading.value = true
  createForm.value.showModal()
  try {
    const [loadedTemplates, loadedPlans] = await Promise.all([api.templates(props.projectId), api.plans(props.projectId)])
    templates.value = loadedTemplates
    const items = Array.isArray(loadedPlans) ? loadedPlans : loadedPlans.items
    plans.value = items.filter(plan => plan.state === 'CONFIRMED')
  } catch (failure) {
    createError.value = failure.message
  } finally {
    optionsLoading.value = false
  }
}

async function lookupPlan() {
  if (!planInput.value || planLoading.value) return
  planLoading.value = true
  createError.value = ''
  try {
    const plan = await api.plan(props.projectId, Number(planInput.value))
    if (plan.state !== 'CONFIRMED') throw new Error('该计划尚未确认。')
    if (!plans.value.some(item => item.id === plan.id)) plans.value.unshift(plan)
    form.value.plan_id = plan.id
  } catch (failure) {
    createError.value = failure.message
  } finally {
    planLoading.value = false
  }
}

async function create() {
  if (creating.value || optionsLoading.value || !formReady.value) return
  creating.value = true
  createError.value = ''
  try {
    const fallback = form.value.mode === 'plan' ? '复现-' : '诊断-'
    const body = { name: form.value.name || (fallback + Date.now()), template_id: form.value.template_id, ttl_hours: form.value.ttl_hours }
    if (form.value.mode === 'plan') body.plan_id = activePlan.value.id
    const result = await api.createSandbox(props.projectId, body)
    task.value = { id: result.job_id, label: '创建沙箱', sandbox: result.sandbox.id }
    createForm.value.close()
    form.value.name = ''
    await load()
  } catch (failure) {
    createError.value = failure.message
  } finally {
    creating.value = false
  }
}

const actions = {
  start: { allow: row => canControl.value && row.state === 'STOPPED', call: api.startSandbox },
  stop: { allow: row => canControl.value && row.state === 'RUNNING', call: api.stopSandbox,
    detail: '停止后沙箱内服务会中断，预览链接会失效。' },
  reset: { allow: row => canCreate.value && ['RUNNING', 'STOPPED'].includes(row.state), call: api.resetSandbox,
    detail: '重置会清除当前 Guest 的改动，并使用模板重新初始化。' },
  delete: { allow: row => canCreate.value && ['RUNNING', 'STOPPED', 'ERROR'].includes(row.state), call: api.deleteSandbox,
    detail: '删除会销毁该虚拟机及其磁盘和网络。' },
}

function availableActions(row) {
  return row.cleanup_status === 'DONE' ? [] : Object.keys(actions).filter(key => actions[key].allow(row))
}

async function operate(row, key, menu) {
  if (operations.value[row.id]) return
  const action = actions[key]
  const label = jobLabel('sandbox.' + key)
  operations.value[row.id] = true
  try {
    if (action.detail && !await confirmAction(action.detail, { title: label, confirmLabel: label })) return
    error.value = ''
    const result = await action.call(props.projectId, row.id)
    task.value = { id: result.job_id, label, sandbox: row.id }
    menu.open = false
    menu.querySelector('summary')?.focus()
    const ended = await waitJob(result.job_id)
    if (ended?.status !== 'SUCCEEDED') throw new Error(ended?.error?.message || '操作尚未成功结束，请查看任务详情。')
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  } finally {
    delete operations.value[row.id]
    load()
  }
}

watch([query, pageSize], ([value]) => { filters.value = { ...value }; load() })
onMounted(() => { load(); timer = setInterval(() => { clock.value = Date.now() }, 30000) })
useAutoRefresh(() => { clock.value = Date.now(); return load() }, { interval: 15000 })
onBeforeUnmount(() => { disposed = true; listRequest?.abort(); clearInterval(timer) })
</script>

<template>
  <div class="fit-page">
    <PageHeader title="沙箱与终端" description="按项目查看验证沙箱、复现状态和任务。">
      <template #actions>
        <span class="muted auto-refresh-hint">每 15 秒自动刷新</span>
        <button v-if="canCreate" type="button" class="primary" @click="openCreate"><Plus :size="15" />创建沙箱</button>
      </template>
    </PageHeader>
    <StatePanel v-if="error" kind="error" title="沙箱请求未完成" :detail="error"><button type="button" @click="load">重试</button></StatePanel>
    <div v-if="task" class="operation-summary" role="status">
      <span>{{ task.label }}已提交 · 沙箱 #{{ task.sandbox }}</span>
      <span class="muted">任务 #{{ task.id }}</span>
    </div>
    <section class="surface list-card" aria-label="沙箱管理">
      <form class="toolbar filter-toolbar" @submit.prevent="go()">
        <div class="filter-field filter-search">
          <label for="sandbox-search">查找沙箱</label>
          <input id="sandbox-search" v-model="filters.q" maxlength="160" placeholder="名称或沙箱编号" />
        </div>
        <div class="filter-field">
          <label for="sandbox-state">运行状态</label>
          <select id="sandbox-state" v-model="filters.state">
            <option value="">全部状态</option><option v-for="(label, state) in states" :key="state" :value="state">{{ label }}</option>
          </select>
        </div>
        <div class="filter-field">
          <label for="sandbox-backend">虚拟化后端</label>
          <select id="sandbox-backend" v-model="filters.backend">
            <option value="">全部后端</option><option value="kvm">KVM</option><option value="tcg">TCG</option>
          </select>
        </div>
        <div class="filter-actions">
          <button type="submit" class="primary-soft">筛选</button>
          <button v-if="filters.q || filters.state || filters.backend" type="button" class="text-button" @click="clearFilters">清除筛选</button>
        </div>
      </form>
      <StatePanel v-if="loading && !list.length" kind="loading" title="正在读取沙箱" />
      <DataTable v-else-if="list.length" class="sandbox-table" label="沙箱列表" :aria-busy="loading">
        <thead><tr><th scope="col">沙箱</th><th scope="col">环境</th><th scope="col">状态</th>
          <th scope="col">绑定任务</th><th scope="col">配置资源</th><th scope="col">剩余有效期</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="row in list" :key="row.id">
          <td><RouterLink class="sandbox-name-link" :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: row.id } }">{{ row.name }} #{{ row.id }}</RouterLink></td>
          <td><span>{{ row.os_description || row.image_name || '系统未实测' }}</span><small class="muted cell-sub">{{ row.image_arch || '未知架构' }} · {{ row.backend.toUpperCase() }}</small></td>
          <td><div class="status-stack"><StatusBadge :status="row.state" /><StatusBadge :status="row.repro_status" /></div></td>
          <td><RouterLink v-if="row.validation_task_id" class="nowrap" :to="{ name: 'validation-workspace', params: { projectId, taskId: row.validation_task_id } }">验证工作区 #{{ row.validation_task_id }}</RouterLink>
            <span v-else-if="row.plan_id" class="nowrap">复现计划 #{{ row.plan_id }}</span>
            <span v-else class="muted">未绑定计划</span>
          </td>
          <td v-if="row.resources?.vcpu"><div class="nowrap">{{ row.resources.vcpu }} vCPU · {{ row.resources.memory_mb }} MiB</div><small class="muted cell-sub">磁盘 {{ row.resources.disk_gb }} GiB</small></td>
          <td v-else>—</td>
          <td class="nowrap"><time :datetime="row.expires_at" :title="formatTime(row.expires_at)">{{ row.cleanup_status === 'DONE' ? '已回收' : remainingTime(row.expires_at, clock) }}</time></td>
          <td>
            <div class="sandbox-actions">
              <RouterLink v-if="row.state === 'RUNNING'" class="preview-quick-link" :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: row.id }, query: { panel: 'preview' } }">应用预览</RouterLink>
              <details v-if="availableActions(row).length" class="row-actions">
                <summary>生命周期</summary>
                <div class="row-action-menu">
                  <button v-for="key in availableActions(row)" :key="key" type="button" class="text-button"
                    :disabled="!!operations[row.id]" @click="operate(row, key, $event.currentTarget.closest('details'))">{{ jobLabel('sandbox.' + key) }}</button>
                </div>
              </details>
              <span v-if="row.state !== 'RUNNING' && !availableActions(row).length" class="muted">—</span>
            </div>
          </td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else-if="!error" :title="query.q || query.state || query.backend ? '暂无匹配沙箱' : '暂无沙箱'" />
      <Pagination
        v-if="!error"
        label="沙箱分页"
        :total="total"
        :page="query.page"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :disabled="loading"
        @update:page="next => go(next, query, pageSize)"
        @update:page-size="size => go(1, query, size)"
      />
    </section>
    <dialog v-if="canCreate" ref="createForm" class="confirm-dialog" aria-labelledby="sandbox-create-title" @cancel.prevent="!creating && createForm.close()">
      <form class="dialog-form" @submit.prevent="create">
        <h2 id="sandbox-create-title">创建沙箱</h2>
        <label for="sandbox-mode">创建用途</label>
        <select id="sandbox-mode" v-model="form.mode" :disabled="optionsLoading"><option value="diagnostic">无计划诊断</option><option value="plan">按已确认计划复现</option></select>
        <p v-if="form.mode === 'diagnostic'" class="muted">无计划沙箱用于诊断，复现结论保持未验证。</p>
        <template v-else>
          <label for="sandbox-plan">复现计划</label>
          <select id="sandbox-plan" v-model="form.plan_id" required>
            <option value="">选择已确认计划</option>
            <option v-for="item in plans" :key="item.id" :value="item.id">已确认计划 #{{ item.id }}</option>
          </select>
          <div class="row"><input v-model.number="planInput" type="number" min="1" aria-label="计划编号" placeholder="查找已确认计划" />
            <button type="button" :disabled="!planInput || planLoading" @click="lookupPlan">查找计划</button></div>
        </template>
        <label for="sandbox-name">名称（可选）</label><input id="sandbox-name" v-model.trim="form.name" maxlength="160" autofocus />
        <label for="sandbox-template">环境模板</label>
        <select id="sandbox-template" v-model="form.template_id" required :disabled="optionsLoading">
          <option :value="null" disabled>{{ optionsLoading ? '正在加载模板' : '暂无匹配模板' }}</option>
          <option v-for="item in availableTemplates" :key="item.id" :value="item.id">{{ item.name }} · {{ item.backend.toUpperCase() }} · {{ item.vcpu }} vCPU / {{ item.memory_mb }} MiB</option>
        </select>
        <label for="sandbox-ttl">有效期（小时）</label>
        <input id="sandbox-ttl" v-model.number="form.ttl_hours" type="number" min="1" max="720" required />
        <p v-if="createError" class="inline-error" role="alert">{{ createError }}</p>
        <div class="dialog-actions"><button type="button" :disabled="creating" @click="createForm.close()">取消</button>
          <button class="primary" :disabled="creating || optionsLoading || !formReady">创建沙箱</button></div>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.filter-toolbar { align-items: center; gap: 10px 16px; }
.filter-field { display: flex; align-items: center; gap: 8px; min-width: 0; }
.filter-field label { font-size: 13px; font-weight: 550; color: var(--muted); white-space: nowrap; }
.filter-search input { width: 14rem; max-width: 100%; }
.filter-actions { display: flex; align-items: center; gap: 6px; }
.sandbox-table :deep(table) { min-width: 1020px; table-layout: fixed; }
.sandbox-table :deep(th:nth-child(1)) { width: 24%; }
.sandbox-table :deep(th:nth-child(2)) { width: 16%; }
.sandbox-table :deep(th:nth-child(3)) { width: 13%; }
.sandbox-table :deep(th:nth-child(4)) { width: 13%; }
.sandbox-table :deep(th:nth-child(5)) { width: 15%; }
.sandbox-table :deep(th:nth-child(6)) { width: 11%; }
.sandbox-table :deep(th:nth-child(7)) { width: 8%; }
.sandbox-table :deep(td) { overflow-wrap: break-word; vertical-align: middle; }
.sandbox-name-link { font-weight: 600; text-decoration: none; }
.sandbox-name-link:hover { text-decoration: underline; }
.cell-sub { display: block; margin-top: 4px; font-size: 12px; white-space: nowrap; }
.status-stack { display: flex; flex-direction: column; align-items: flex-start; gap: 5px; }
.sandbox-actions { display: flex; flex-direction: column; align-items: flex-start; gap: 6px; }
.preview-quick-link { font-weight: 600; text-decoration: none; white-space: nowrap; font-size: 12px; }
.row-actions summary { cursor: pointer; color: var(--muted); font-size: 12px; list-style: none; padding: 3px 8px; border-radius: 6px; border: 1px solid var(--line); background: var(--panel); white-space: nowrap; }
.row-actions summary::-webkit-details-marker { display: none; }
.row-actions[open] summary { color: var(--brand-text); border-color: var(--brand); }
.row-action-menu { display: grid; gap: 2px; margin-top: 4px; min-width: 96px; }
.row-action-menu button { justify-content: flex-start; min-height: 28px; padding: 2px 6px; font-size: 12px; }
@media (max-width: 900px) {
  .filter-search { width: 100%; }
  .filter-search input { flex: 1; width: auto; }
}
</style>

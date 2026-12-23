<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import CompatibilityGrid from '../components/domain/CompatibilityGrid.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { formatTime, relativeTime } from '../app/presentation'
import { confirmAction } from '../app/confirm'

const props = defineProps({ projectId: Number, projectRole: String })

const route = useRoute()
const router = useRouter()
const section = computed(() => ['runs', 'plans'].includes(route.query.tab) ? route.query.tab : 'matrix')
const grid = ref(null)
const canConfirm = computed(() => ['delivery', 'engineer', 'admin'].includes(props.projectRole))

const runs = ref([])
const runDetail = ref(null)
const runDetailLoading = ref(false)

const plans = ref([])
const listLoading = ref(false)
const listError = ref('')
const listTotal = ref(0)
const pageSize = 20
const page = computed(() => /^\d+$/.test(route.query.page) ? Math.max(1, Math.min(1000000, Number(route.query.page))) : 1)
const number = computed(() => /^\d+$/.test(route.query.number) && Number(route.query.number) > 0 && Number(route.query.number) <= 2147483647
  ? String(Number(route.query.number)) : '')
const numberInput = ref('')
const sort = computed(() => route.query.sort === 'oldest' ? 'oldest' : 'newest')
const runFilters = { PASS: '通过', PASS_WITH_RISK: '有风险通过', BLOCKED: '阻断', UNVERIFIED: '未验证', UNKNOWN: '未知' }
const planFilters = { DRAFT: '待确认', CONFIRMED: '已确认', SUPERSEDED: '已替换' }
const filterOptions = computed(() => section.value === 'runs' ? runFilters : planFilters)
const status = computed(() => Object.hasOwn(filterOptions.value, route.query.status) ? route.query.status : '')
const copied = ref('')
let listRequest
let detailRequest
let detailTrigger
const detailTitle = ref(null)
let pendingQuery
const planNotes = reactive({})
const planBusyId = ref(null)
const planMessage = ref('')

const error = ref('')

const CONCLUSION_CATEGORY = {
  PASS: 'VERIFIED',
  PASS_WITH_RISK: 'CONDITIONAL',
  BLOCKED: 'FAILED',
  UNVERIFIED: 'UNVERIFIED',
  UNKNOWN: 'UNVERIFIED'
}

const CATEGORY_LABEL = {
  VERIFIED: '已验证',
  CONDITIONAL: '条件通过',
  FAILED: '失败',
  UNVERIFIED: '未验证'
}

function describeError(e) {
  if (e && e.status === 403) {
    return `权限不足：当前账号无权访问该项目数据（HTTP 403）。${e.message}`
  }
  return (e && e.message) || '请求失败'
}

function handleError(e) {
  error.value = describeError(e)
}

function categoryOf(conclusion) {
  return CONCLUSION_CATEGORY[conclusion] || 'UNVERIFIED'
}

function categoryText(conclusion) {
  const category = categoryOf(conclusion)
  return `${category} · ${CATEGORY_LABEL[category]}`
}

function formatList(value) {
  if (!value) return '无'
  if (Array.isArray(value)) return value.length ? value.join(', ') : '无'
  return String(value)
}

function planBaseline(plan) {
  const cpu = ((plan || {}).plan || {}).cpu || {}
  if (!cpu.baseline_required && !cpu.baseline_selected) return '未识别'
  const exact = cpu.baseline_exact
  const suffix = exact === true ? '（精确）' : exact === false ? '（降级）' : '（待确认）'
  return `${cpu.baseline_required || '—'} → ${cpu.baseline_selected || '—'}${suffix}`
}

function planTargetOs(plan) {
  const target = ((plan || {}).plan || {}).target_os || {}
  if (!target.id && !target.version_id) return '—'
  return `${target.id || '—'} ${target.version_id || ''}`.trim()
}

function planBlocking(plan) {
  return formatList(((plan || {}).plan || {}).blocking_reasons)
}

async function loadHistory() {
  const currentSection = section.value
  if (currentSection === 'matrix') return
  listRequest?.abort()
  const controller = new AbortController()
  listRequest = controller
  listLoading.value = true
  listError.value = ''
  const query = { page: page.value, page_size: pageSize, sort: sort.value }
  if (number.value) query.number = number.value
  if (status.value) query[currentSection === 'runs' ? 'conclusion' : 'state'] = status.value
  try {
    const data = await (currentSection === 'runs' ? api.compatRuns : api.plans)(props.projectId, query, controller.signal)
    if (controller.signal.aborted) return
    if (page.value > 1 && !data.items.length) {
      const lastPage = Math.max(1, Math.ceil(data.total / pageSize))
      if (lastPage < page.value) {
        await changeQuery({ page: lastPage === 1 ? undefined : lastPage })
        return
      }
    }
    ;(currentSection === 'runs' ? runs : plans).value = data.items
    listTotal.value = data.total
  } catch (e) {
    if (!controller.signal.aborted) listError.value = describeError(e)
  } finally {
    if (!controller.signal.aborted) listLoading.value = false
  }
}

async function changeQuery(next) {
  const query = { ...(pendingQuery || route.query), ...next }
  pendingQuery = query
  try {
    return await router.replace({ query })
  } finally {
    if (pendingQuery === query) pendingQuery = null
  }
}

function selectSection(tab) {
  if (tab !== section.value) return changeQuery({ tab: tab === 'matrix' ? undefined : tab, page: undefined, number: undefined, sort: undefined, status: undefined })
}

function searchNumber() {
  const next = String(numberInput.value).trim()
  return changeQuery({ number: next || undefined, page: undefined })
}

async function copyId(id) {
  try {
    await navigator.clipboard.writeText(String(id))
    copied.value = `已复制编号 #${id}`
  } catch {
    copied.value = '复制失败，可手动选择表格中的编号。'
  }
}

async function loadAll() {
  error.value = ''
  if (section.value === 'matrix') await grid.value?.load()
  else await loadHistory()
}

function closeRun(restoreFocus = false) {
  detailRequest?.abort()
  runDetail.value = null
  runDetailLoading.value = false
  if (restoreFocus) detailTrigger?.focus()
  detailTrigger = null
}

async function openRun(row, trigger) {
  closeRun()
  detailTrigger = trigger
  const controller = new AbortController()
  detailRequest = controller
  error.value = ''
  runDetailLoading.value = true
  runDetail.value = null
  try {
    const detail = await api.compatRun(props.projectId, row.id, controller.signal)
    if (controller.signal.aborted) return
    runDetail.value = detail
  } catch (e) {
    if (!controller.signal.aborted) handleError(e)
  } finally {
    if (!controller.signal.aborted) {
      runDetailLoading.value = false
      await nextTick()
      detailTitle.value?.focus()
    }
  }
}

function isDraft(plan) {
  return plan.state === 'DRAFT' || plan.state === 'DRAFT_MANUAL_REVIEW'
}

async function confirmPlan(plan) {
  if (planBusyId.value || !canConfirm.value || !isDraft(plan)) return
  const project = props.projectId
  const note = String(planNotes[plan.id] || '').trim()
  if (!note) return
  error.value = ''
  planMessage.value = ''
  if (!await confirmAction(`确认复现计划 #${plan.id}？`, { title: '确认复现计划', confirmLabel: '确认计划' })) return
  if (project !== props.projectId || !canConfirm.value || planBusyId.value) return
  planBusyId.value = plan.id
  try {
    const data = await api.confirmPlan(project, plan.id, note)
    if (project !== props.projectId) return
    planMessage.value = `计划 #${data.id} 已确认`
    await loadHistory()
    await grid.value?.load()
  } catch (e) {
    if (project === props.projectId) planMessage.value = `确认计划 #${plan.id} 失败：${describeError(e)}`
  } finally {
    planBusyId.value = null
  }
}

async function showRun(row) {
  await selectSection('runs')
  return openRun(row)
}

watch([() => props.projectId, section, page, number, sort, status], () => {
  listRequest?.abort()
  closeRun()
  copied.value = ''
  return loadHistory()
}, { immediate: true })
watch([() => props.projectId, section, number], () => { numberInput.value = number.value }, { immediate: true })
watch(() => props.projectId, () => { planMessage.value = '' })
onBeforeUnmount(() => { listRequest?.abort(); detailRequest?.abort() })
</script>

<template>
  <div>
    <PageHeader title="兼容性矩阵" description="按软件制品与实际环境查看预检、执行和验收证据。">
      <template #actions><button @click="loadAll">刷新</button></template>
    </PageHeader>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <nav class="section-nav" aria-label="兼容性栏目">
      <button :aria-pressed="section === 'matrix'" @click="selectSection('matrix')">矩阵</button>
      <button :aria-pressed="section === 'runs'" @click="selectSection('runs')">预检历史</button>
      <button :aria-pressed="section === 'plans'" @click="selectSection('plans')">复现计划</button>
    </nav>
    <div v-show="section === 'matrix'">
      <CompatibilityGrid ref="grid" :project-id="projectId" @open-run="showRun" />
    </div>

    <section v-if="section !== 'matrix'" class="card" aria-label="历史筛选">
      <form class="row" @submit.prevent="searchNumber">
        <label for="compat-history-number">{{ section === 'runs' ? '预检编号' : '计划编号' }}</label>
        <input id="compat-history-number" v-model="numberInput" type="number" min="1" max="2147483647" step="1" />
        <button type="submit">查找</button>
        <button v-if="number || status || sort === 'oldest'" type="button"
          @click="changeQuery({ number: undefined, status: undefined, sort: undefined, page: undefined })">重置筛选</button>
        <label for="compat-history-status">{{ section === 'runs' ? '预检结论' : '计划状态' }}</label>
        <select id="compat-history-status" :value="status" @change="changeQuery({ status: $event.target.value || undefined, page: undefined })">
          <option value="">全部</option>
          <option v-for="(label, value) in filterOptions" :key="value" :value="value">{{ label }}</option>
        </select>
        <label for="compat-history-sort">创建顺序</label>
        <select id="compat-history-sort" :value="sort" @change="changeQuery({ sort: $event.target.value, page: undefined })">
          <option value="newest">最新优先</option><option value="oldest">最早优先</option>
        </select>
      </form>
      <p v-if="copied" role="status">{{ copied }}</p>
      <p v-if="section === 'plans' && planMessage" role="status">{{ planMessage }}</p>
    </section>
    <StatePanel v-if="section !== 'matrix' && listError" kind="error" title="无法读取历史" :detail="listError">
      <button @click="loadHistory">重试</button>
    </StatePanel>
    <StatePanel v-else-if="section !== 'matrix' && listLoading" kind="loading" title="正在读取历史" />
    <StatePanel v-else-if="section !== 'matrix' && !listTotal" title="没有符合条件的记录" />
    <nav v-if="section !== 'matrix' && !listLoading && !listError && listTotal" class="row card" aria-label="历史分页">
      <span>共 {{ listTotal }} 条 · 第 {{ page }} 页</span>
      <button :disabled="page === 1" @click="changeQuery({ page: page - 1 })">上一页</button>
      <button :disabled="page * pageSize >= listTotal" @click="changeQuery({ page: page + 1 })">下一页</button>
    </nav>

    <div v-if="section === 'runs' && !listLoading && !listError && runs.length" class="card">
      <DataTable class="history-table run-history" label="预检运行历史">
        <thead>
          <tr><th>ID</th><th>状态</th><th>结论</th><th>快照</th><th>产品版本</th><th>制品</th><th>引擎</th><th>创建时间</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="run in runs" :key="run.id">
            <td><button class="text-button" :aria-label="`复制预检编号 ${run.id}`" @click="copyId(run.id)">#{{ run.id }}</button></td>
            <td><StatusBadge :status="run.state" /></td>
            <td><StatusBadge :status="run.summary?.conclusion" /></td>
            <td>#{{ run.snapshot_id }}</td>
            <td>{{ run.product_version_id }}</td>
            <td>{{ run.artifact_id ? `#${run.artifact_id}` : '未关联' }}</td>
            <td class="muted">{{ run.engine_version }}</td>
            <td class="muted"><time :datetime="run.created_at">{{ relativeTime(run.created_at) }}</time><div>{{ formatTime(run.created_at) }}</div></td>
            <td><button @click="openRun(run, $event.currentTarget)">详情</button></td>
          </tr>
        </tbody>
      </DataTable>
    </div>

    <div v-if="section === 'runs' && runDetailLoading" class="card"><p class="muted">运行详情加载中…</p></div>
    <div v-else-if="section === 'runs' && runDetail" class="card">
      <div class="row" style="justify-content: space-between">
        <h3 ref="detailTitle" tabindex="-1">运行 #{{ runDetail.id }}</h3>
        <button @click="closeRun(true)">关闭</button>
      </div>
      <p>
        结论
        <StatusBadge :status="runDetail.summary?.conclusion" />
        <span class="muted">
          · 分类 {{ categoryText((runDetail.summary || {}).conclusion) }}
          · 条目 {{ (runDetail.summary || {}).total ?? (runDetail.items || []).length }}
          · 引擎 {{ runDetail.engine_version }}
        </span>
      </p>
      <div class="grid" style="margin-bottom: 12px">
        <div class="kpi"><span class="muted">通过</span><b>{{ ((runDetail.summary || {}).counts || {}).PASS || 0 }}</b></div>
        <div class="kpi"><span class="muted">失败</span><b>{{ ((runDetail.summary || {}).counts || {}).FAIL || 0 }}</b></div>
        <div class="kpi"><span class="muted">风险</span><b>{{ ((runDetail.summary || {}).counts || {}).RISK || 0 }}</b></div>
        <div class="kpi"><span class="muted">未验证</span><b>{{ ((runDetail.summary || {}).counts || {}).UNVERIFIED || 0 }}</b></div>
        <div class="kpi"><span class="muted">不适用</span><b>{{ ((runDetail.summary || {}).counts || {}).NOT_APPLICABLE || 0 }}</b></div>
      </div>
      <h4 style="color: var(--fail)">阻断项</h4>
      <p class="muted">硬性失败：{{ formatList((runDetail.summary || {}).blocker_failed) }}</p>
      <p class="muted">关键未知：{{ formatList((runDetail.summary || {}).blocker_unverified) }}</p>
      <p class="muted">建议项失败：{{ formatList((runDetail.summary || {}).warnings_failed) }}</p>
      <h4>判定明细</h4>
      <div style="overflow-x: auto">
        <table>
          <tr><th>规则</th><th>标题</th><th>结果</th><th>级别</th><th>期望</th><th>实际</th><th>说明</th><th>整改建议</th></tr>
          <tr v-for="item in runDetail.items || []" :key="item.rule_id">
            <td>{{ item.rule_id }}</td>
            <td>{{ item.title }}</td>
            <td>
              <span class="badge" :class="item.result">{{ item.result }}</span>
            </td>
            <td class="muted">{{ item.severity }}</td>
            <td class="muted" style="word-break: break-all">{{ item.expected === null || item.expected === undefined ? '—' : JSON.stringify(item.expected) }}</td>
            <td class="muted" style="word-break: break-all">{{ item.actual === null || item.actual === undefined ? '—' : JSON.stringify(item.actual) }}</td>
            <td class="muted">{{ item.reason || '—' }}</td>
            <td class="muted">{{ item.remediation || '—' }}</td>
          </tr>
        </table>
      </div>
      <p v-if="!(runDetail.items || []).length" class="muted">无判定条目</p>
      <p v-if="(runDetail.summary || {}).note" class="muted">{{ runDetail.summary.note }}</p>
    </div>

    <div v-if="section === 'plans' && !listLoading && !listError && plans.length" class="card">
      <h3>复现计划</h3>
      <p class="muted">确认前请填写说明。阻断项仍需处理。</p>
      <DataTable class="history-table plan-history" label="复现计划历史">
        <thead>
          <tr>
            <th>ID</th><th>运行</th><th>状态</th><th>路由</th><th>目标架构</th><th>目标 OS</th>
            <th>CPU 基线</th><th>阻断项</th><th>创建时间</th><th>确认说明</th><th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="plan in plans" :key="plan.id">
            <td><button class="text-button" :aria-label="`复制计划编号 ${plan.id}`" @click="copyId(plan.id)">#{{ plan.id }}</button></td>
            <td>#{{ plan.run_id }}</td>
            <td><StatusBadge :status="plan.state" /></td>
            <td>{{ ((plan.plan || {}).route || '') }} <span class="muted">{{ ((plan.plan || {}).backend || '') }}</span></td>
            <td>{{ ((plan.plan || {}).target_arch || '—') }}</td>
            <td>{{ planTargetOs(plan) }}</td>
            <td class="muted">{{ planBaseline(plan) }}</td>
            <td class="muted history-copy">{{ planBlocking(plan) }}</td>
            <td class="muted"><time :datetime="plan.created_at">{{ relativeTime(plan.created_at) }}</time><div>{{ formatTime(plan.created_at) }}</div></td>
            <td class="muted history-copy">{{ plan.confirm_note || '—' }}</td>
            <td>
              <template v-if="canConfirm && isDraft(plan)">
                <input v-model="planNotes[plan.id]" :aria-label="`计划 #${plan.id} 确认说明`" placeholder="确认说明（必填）" style="width: 180px" />
                <button
                  class="primary"
                  style="margin-left: 6px"
                  :disabled="planBusyId !== null || !String(planNotes[plan.id] || '').trim()"
                  @click="confirmPlan(plan)"
                >
                  {{ planBusyId === plan.id ? '提交中…' : '确认计划' }}
                </button>
              </template>
              <span v-else-if="plan.state === 'CONFIRMED'" class="muted">已确认 {{ formatTime(plan.confirmed_at) }}</span>
              <span v-else-if="plan.state === 'SUPERSEDED'" class="muted">请确认当前版本</span>
              <span v-else class="muted">待具备权限的成员确认</span>
            </td>
          </tr>
        </tbody>
      </DataTable>
    </div>
  </div>
</template>

<style scoped>
.run-history :deep(table) { min-width: 780px; }
.plan-history :deep(table) { min-width: 1120px; }
.history-table :deep(th),
.history-table :deep(td:not(.history-copy)) { white-space: nowrap; }
.history-copy { min-width: 110px; max-width: 220px; }
</style>

<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import CompatibilityGrid from '../components/domain/CompatibilityGrid.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import Pagination from '../components/ui/Pagination.vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { formatTime, relativeTime } from '../app/presentation'
import { useAutoRefresh } from '../app/useAutoRefresh'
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
const detailDialog = ref(null)

const plans = ref([])
const listLoading = ref(false)
const listError = ref('')
const listTotal = ref(0)
const pageSizes = [10, 20, 50, 100]
const pageSize = computed(() => pageSizes.includes(Number(route.query.size)) ? Number(route.query.size) : 20)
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
  const query = { page: page.value, page_size: pageSize.value, sort: sort.value }
  if (number.value) query.number = number.value
  if (status.value) query[currentSection === 'runs' ? 'conclusion' : 'state'] = status.value
  try {
    const data = await (currentSection === 'runs' ? api.compatRuns : api.plans)(props.projectId, query, controller.signal)
    if (controller.signal.aborted) return
    if (page.value > 1 && !data.items.length) {
      const lastPage = Math.max(1, Math.ceil(data.total / pageSize.value))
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
  if (tab !== section.value) return changeQuery({ tab: tab === 'matrix' ? undefined : tab, page: undefined, size: undefined, number: undefined, sort: undefined, status: undefined })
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

function closeRun() {
  detailRequest?.abort()
  if (detailDialog.value?.open) detailDialog.value.close()
  runDetail.value = null
  runDetailLoading.value = false
  detailTrigger = null
}

function onDetailClosed() {
  detailRequest?.abort()
  runDetail.value = null
  runDetailLoading.value = false
  detailTrigger?.focus()
  detailTrigger = null
}

async function openRun(row, trigger) {
  detailRequest?.abort()
  detailTrigger = trigger || detailTrigger
  const controller = new AbortController()
  detailRequest = controller
  error.value = ''
  runDetail.value = null
  runDetailLoading.value = true
  if (!detailDialog.value.open) detailDialog.value.showModal()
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

watch([() => props.projectId, section, page, pageSize, number, sort, status], () => {
  listRequest?.abort()
  closeRun()
  copied.value = ''
  return loadHistory()
}, { immediate: true })
watch([() => props.projectId, section, number], () => { numberInput.value = number.value }, { immediate: true })
watch(() => props.projectId, () => { planMessage.value = '' })
useAutoRefresh(() => loadAll(), { interval: 15000 })
onBeforeUnmount(() => { listRequest?.abort(); detailRequest?.abort() })
</script>

<template>
  <div class="fit-page compat-page">
    <!-- 内容区通过内部表格/详情滚动，页面不产生全局滚动条 -->
    <PageHeader title="兼容性矩阵" description="按软件制品与实际环境查看预检、执行和验收证据。">
      <template #actions><span class="muted auto-refresh-hint">每 15 秒自动刷新</span></template>
    </PageHeader>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <nav class="section-nav" aria-label="兼容性栏目">
      <button :aria-pressed="section === 'matrix'" @click="selectSection('matrix')">矩阵</button>
      <button :aria-pressed="section === 'runs'" @click="selectSection('runs')">预检历史</button>
      <button :aria-pressed="section === 'plans'" @click="selectSection('plans')">复现计划</button>
    </nav>
    <div v-show="section === 'matrix'" class="compat-matrix">
      <CompatibilityGrid ref="grid" :project-id="projectId" @open-run="showRun" />
    </div>

    <section v-if="section !== 'matrix'" class="surface list-card compat-history-card" :aria-label="section === 'runs' ? '预检历史列表' : '复现计划列表'">
      <form class="toolbar" aria-label="历史筛选" @submit.prevent="searchNumber">
        <label for="compat-history-number">{{ section === 'runs' ? '预检编号' : '计划编号' }}</label>
        <input id="compat-history-number" v-model="numberInput" type="number" min="1" max="2147483647" step="1" class="number-filter" />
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
        <span v-if="copied || planMessage" class="muted toolbar-hint" role="status">{{ copied || planMessage }}</span>
        <span v-else-if="section === 'plans'" class="muted toolbar-hint">确认前请填写说明，阻断项仍需处理。</span>
      </form>
      <StatePanel v-if="listError && !(section === 'runs' ? runs.length : plans.length)" kind="error" title="无法读取历史" :detail="listError">
        <button type="button" @click="loadHistory">重试</button>
      </StatePanel>
      <StatePanel v-else-if="listLoading && !(section === 'runs' ? runs.length : plans.length)" kind="loading" title="正在读取历史" />
      <DataTable v-else-if="section === 'runs' && runs.length" class="history-table run-history" label="预检运行历史" :aria-busy="listLoading">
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
            <td class="muted nowrap"><time :datetime="run.created_at" :title="relativeTime(run.created_at)">{{ formatTime(run.created_at) }}</time></td>
            <td><button @click="openRun(run, $event.currentTarget)">详情</button></td>
          </tr>
        </tbody>
      </DataTable>
      <DataTable v-else-if="section === 'plans' && plans.length" class="history-table plan-history" label="复现计划历史" :aria-busy="listLoading">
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
            <td class="muted nowrap"><time :datetime="plan.created_at" :title="relativeTime(plan.created_at)">{{ formatTime(plan.created_at) }}</time></td>
            <td class="muted history-copy">{{ plan.confirm_note || '—' }}</td>
            <td>
              <div v-if="canConfirm && isDraft(plan)" class="plan-actions">
                <input v-model="planNotes[plan.id]" :aria-label="`计划 #${plan.id} 确认说明`" placeholder="确认说明（必填）" />
                <button
                  type="button"
                  class="primary"
                  :disabled="planBusyId !== null || !String(planNotes[plan.id] || '').trim()"
                  @click="confirmPlan(plan)"
                >
                  {{ planBusyId === plan.id ? '提交中…' : '确认计划' }}
                </button>
              </div>
              <span v-else-if="plan.state === 'CONFIRMED'" class="muted">已确认 {{ formatTime(plan.confirmed_at) }}</span>
              <span v-else-if="plan.state === 'SUPERSEDED'" class="muted">请确认当前版本</span>
              <span v-else class="muted">待具备权限的成员确认</span>
            </td>
          </tr>
        </tbody>
      </DataTable>
      <StatePanel v-else title="没有符合条件的记录" />
      <Pagination
        v-if="!listError || listTotal > 0"
        label="历史分页"
        :total="listTotal"
        :page="page"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :disabled="listLoading"
        @update:page="next => changeQuery({ page: next > 1 ? next : undefined })"
        @update:page-size="size => changeQuery({ size: size === 20 ? undefined : size, page: undefined })"
      />
    </section>

    <dialog ref="detailDialog" class="confirm-dialog compat-detail-dialog" aria-labelledby="compat-run-detail-title" @close="onDetailClosed">
      <div v-if="runDetailLoading" class="dialog-form"><h3 id="compat-run-detail-title">运行详情加载中…</h3></div>
      <div v-else-if="runDetail" class="dialog-form">
        <div class="row" style="justify-content: space-between">
          <h3 id="compat-run-detail-title" ref="detailTitle" tabindex="-1">预检运行 #{{ runDetail.id }}</h3>
          <button type="button" @click="detailDialog.close()">关闭</button>
        </div>
        <p>
          结论 <StatusBadge :status="runDetail.summary?.conclusion" />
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
        <div class="data-table detail-table">
          <table>
            <thead><tr><th>规则</th><th>标题</th><th>结果</th><th>级别</th><th>期望</th><th>实际</th><th>说明</th><th>整改建议</th></tr></thead>
            <tbody>
              <tr v-for="item in runDetail.items || []" :key="item.rule_id">
                <td>{{ item.rule_id }}</td>
                <td>{{ item.title }}</td>
                <td><span class="badge" :class="item.result">{{ item.result }}</span></td>
                <td class="muted">{{ item.severity }}</td>
                <td class="muted" style="word-break: break-all">{{ item.expected === null || item.expected === undefined ? '—' : JSON.stringify(item.expected) }}</td>
                <td class="muted" style="word-break: break-all">{{ item.actual === null || item.actual === undefined ? '—' : JSON.stringify(item.actual) }}</td>
                <td class="muted">{{ item.reason || '—' }}</td>
                <td class="muted">{{ item.remediation || '—' }}</td>
              </tr>
            </tbody>
          </table>
          <p v-if="!(runDetail.items || []).length" class="muted">无判定条目</p>
        </div>
        <p v-if="(runDetail.summary || {}).note" class="muted">{{ runDetail.summary.note }}</p>
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.run-history :deep(table) { min-width: 860px; }
.plan-history :deep(table) { min-width: 1280px; }
.history-table :deep(th),
.history-table :deep(td:not(.history-copy)) { white-space: nowrap; }
.history-copy { min-width: 110px; max-width: 220px; }
.fit-page.compat-page { flex: 1 1 0; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.compat-page > .page-header, .compat-page > .section-nav, .compat-page > .inline-error { flex: none; }
.compat-matrix { flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.compat-matrix :deep(.surface) { flex: 1 1 auto; min-height: 0; display: flex; flex-direction: column; margin-bottom: 0; overflow: hidden; }
.compat-matrix :deep(.matrix-grid) { flex: 1 1 auto; min-height: 0; overflow: auto; }
.compat-matrix :deep(.matrix-pagination) { flex: none; }
.compat-history-card { flex: 1 1 auto; margin-bottom: 0; }
.number-filter { width: 9rem; }
.toolbar-hint { margin-inline-start: auto; }
.plan-actions { display: flex; align-items: center; flex-wrap: nowrap; gap: 6px; }
.plan-actions input { width: 12rem; min-height: 30px; }
.compat-detail-dialog { width: min(1080px, calc(100vw - 32px)); }
.compat-detail-dialog .dialog-form { max-height: calc(100dvh - 96px); overflow-y: auto; }
.detail-table { max-height: 320px; overflow: auto; border: 1px solid var(--line); border-radius: var(--r-sm); }
</style>

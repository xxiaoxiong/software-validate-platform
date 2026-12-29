<script setup>
import AcceptancePanel from '../components/domain/AcceptancePanel.vue'
import PageHeader from '../components/ui/PageHeader.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowLeft, Copy, Search } from '@lucide/vue'
import { useAutoRefresh } from '../app/useAutoRefresh'
import { api, waitJob } from '../api'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { delay } from '../app/request-scope'
import { formatTime, relativeTime } from '../app/presentation'
import JobActivity from '../components/domain/JobActivity.vue'
import DeploymentSteps from '../components/domain/DeploymentSteps.vue'
import DeploymentChecks from '../components/domain/DeploymentChecks.vue'
import DeploymentDrift from '../components/domain/DeploymentDrift.vue'
import DataTable from '../components/ui/DataTable.vue'
import Pagination from '../components/ui/Pagination.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import ApplicationAccessPanel from '../components/domain/ApplicationAccessPanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const router = useRouter()
const tabs = [
  ['steps', '步骤与日志'], ['access', '应用访问'], ['checks', '自动检查'], ['drift', '环境漂移'], ['acceptance', '人工验收'], ['events', '执行事件'],
]
const states = { CREATED: '已创建', QUEUED: '等待执行', RUNNING: '运行中', SUCCEEDED: '执行成功',
  FAILED: '失败', CHECKS_FAILED: '检查失败', CANCELLED: '已取消', UNKNOWN: '未知' }
const modes = { docker: 'Docker', native: '原生' }
const ended = new Set(['SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'])
const runId = computed(() => Number(route.params.runId || route.query.run) || 0)
const selectedTab = computed(() => tabs.some(([name]) => name === route.query.tab) ? route.query.tab : 'steps')
const mode = computed(() => Object.hasOwn(modes, route.query.mode) ? route.query.mode : '')
const state = computed(() => Object.hasOwn(states, route.query.state) ? route.query.state : '')
function validDeploymentId(value) {
  return typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value) && Number(value) <= 2147483647
}
const deploymentId = computed(() => validDeploymentId(route.query.deployment_id) ? route.query.deployment_id : '')
const sort = computed(() => route.query.sort === 'oldest' ? 'oldest' : 'newest')
const lookup = ref(deploymentId.value)
const lookupError = ref('')
const copyNotice = ref('')
const hasFilters = computed(() => !!(mode.value || state.value || deploymentId.value))
const requestedPage = computed(() => {
  const value = Number(route.query.page)
  return Number.isSafeInteger(value) && value > 1 ? value : 1
})
const pageSizes = [10, 20, 50, 100]
const pageSize = computed(() => pageSizes.includes(Number(route.query.size)) ? Number(route.query.size) : 20)
const listQuery = computed(() => ({ mode: mode.value || undefined, state: state.value || undefined,
  deployment_id: deploymentId.value || undefined, sort: sort.value === 'oldest' ? 'oldest' : undefined,
  size: pageSize.value !== 20 ? String(pageSize.value) : undefined,
  page: requestedPage.value > 1 ? String(requestedPage.value) : undefined }))
const runs = ref([])
const currentPage = ref(1)
const total = ref(0)
const loading = ref(false)
const loadingDetail = ref(false)
let listRequest = null
const operators = ['delivery', 'engineer', 'admin']
const canOperate = computed(() => operators.includes(props.projectRole) && operators.includes(props.user?.role))
const detail = ref(null)
const error = ref('')
const events = ref([])
const busy = ref('')
let selection = null
const reportInfo = ref(null)
const streamNotice = ref('')
const activeJob = ref(null)
const checkJob = ref(null)
const deploymentInProgress = computed(() => ['CREATED', 'QUEUED', 'RUNNING'].includes(detail.value?.state))
const checkDisabledReason = computed(() => {
  if (deploymentInProgress.value) return '等待当前部署结束。'
  if (detail.value?.sandbox_state !== 'RUNNING') return '自动检查需要运行中的沙箱。'
  return ''
})

function updateList(next) {
  return router.replace({ name: 'deployments', params: { projectId: props.projectId }, query: { ...listQuery.value, ...next } })
}

function searchDeployment() {
  const value = lookup.value.trim()
  if (value && !validDeploymentId(value)) {
    lookupError.value = '请输入 1 至 2147483647 之间的部署编号。'
    return
  }
  lookupError.value = ''
  updateList({ deployment_id: value || undefined, page: undefined })
}

function resetList() {
  lookup.value = ''
  lookupError.value = ''
  updateList({ state: undefined, mode: undefined, deployment_id: undefined, sort: undefined, page: undefined })
}

async function copyRunId() {
  const id = String(runId.value)
  try {
    await navigator.clipboard.writeText(id)
    copyNotice.value = '部署编号已复制。'
  } catch {
    copyNotice.value = `可以从标题复制部署编号 ${id}。`
  }
}

async function load() {
  listRequest?.abort()
  const request = new AbortController()
  listRequest = request
  loading.value = true
  error.value = ''
  try {
    const data = await api.deploymentRuns(props.projectId, {
      state: state.value, mode: mode.value, deployment_id: deploymentId.value, sort: sort.value,
      page: requestedPage.value, page_size: pageSize.value,
    }, request.signal)
    if (request.signal.aborted) return
    runs.value = data.items
    total.value = data.total
    currentPage.value = data.page
  } catch (e) {
    if (!request.signal.aborted) error.value = e.message
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}

async function select(id) {
  stopStream()
  detail.value = null
  events.value = []
  activeJob.value = null
  checkJob.value = null
  reportInfo.value = null
  streamNotice.value = ''
  error.value = ''
  if (!id) return
  loadingDetail.value = true
  const controller = new AbortController()
  selection = controller
  try {
    const run = await api.deploymentRun(props.projectId, id, controller.signal)
    if (controller.signal.aborted) return
    detail.value = run
    if (run.job_id) followEvents(run.job_id, run.id, controller.signal)
  } catch (failure) {
    if (!controller.signal.aborted && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (!controller.signal.aborted) loadingDetail.value = false
  }
}

async function followEvents(jobId, runId, signal) {
  let cursor = 0
  let refresh = false
  while (!signal.aborted) {
    try {
      const page = await api.jobEvents(jobId, { signal, lastSeq: cursor })
      if (signal.aborted) return
      cursor = page.last_seq
      events.value.push(...page.items.filter(event => event.type !== 'step_output' && event.type !== 'step_progress'))
      activeJob.value = { id: jobId, status: page.job_status }
      streamNotice.value = ''
      const finished = ended.has(page.job_status)
      refresh ||= finished || page.items.some(event => event.type === 'step_finished')
      if (refresh) {
        const run = await api.deploymentRun(props.projectId, runId, signal)
        if (signal.aborted) return
        detail.value = run
        refresh = false
      }
      if (finished && !page.items.length) return
      if (finished) continue
    } catch {
      if (signal.aborted) return
      streamNotice.value = '事件暂不可读取，正在按上次序号恢复。'
    }
    try { await delay(3000, signal) } catch { return }
  }
}

async function reloadDetail() {
  if (!detail.value) return
  const signal = selection?.signal
  const run = await api.deploymentRun(props.projectId, detail.value.id, signal)
  if (!signal?.aborted) detail.value = run
}

function stopStream() {
  selection?.abort()
  selection = null
}

async function rerun() {
  if (!detail.value || busy.value || checkDisabledReason.value) return
  const signal = selection?.signal
  busy.value = 'checks'
  error.value = ''
  try {
    const result = await api.rerunChecks(props.projectId, detail.value.id)
    if (signal?.aborted) return
    checkJob.value = { id: result.job_id }
    const job = await waitJob(result.job_id, { signal, onTick: row => { checkJob.value = row } })
    if (job.status !== 'SUCCEEDED') error.value = job.error?.message || '检查未成功，请查看部署详情日志。'
    await reloadDetail()
  } catch (e) {
    if (!signal?.aborted) error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function makeReport() {
  if (!detail.value) return
  busy.value = 'report'
  try {
    reportInfo.value = await api.createReport(props.projectId, detail.value.id)
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

watch(runId, id => {
  listRequest?.abort()
  select(id)
  if (!id) load()
}, { immediate: true })
watch(deploymentId, value => { lookup.value = value; lookupError.value = '' })
watch([mode, state, requestedPage, deploymentId, sort, pageSize], () => { if (!runId.value) load() })
useAutoRefresh(() => runId.value ? reloadDetail() : load(), { interval: 15000 })
onBeforeUnmount(() => { listRequest?.abort(); stopStream() })
</script>

<template>
  <div :class="{ 'fit-page': !runId }">
    <PageHeader :title="runId ? `部署 #${runId}` : '部署与检查'"
      :description="runId ? (modes[detail?.mode] || '') : '跟踪安装任务，复核自动检查与环境漂移。'">
      <template #actions>
        <template v-if="runId">
          <RouterLink class="button" :to="{ name: 'deployments', params: { projectId }, query: listQuery }"><ArrowLeft :size="16" />返回部署列表</RouterLink>
          <button v-if="detail" type="button" @click="copyRunId"><Copy :size="15" />复制部署编号</button>
          <button v-if="canOperate && detail" type="button" :disabled="!!busy || deploymentInProgress" @click="makeReport">生成报告</button>
          <span class="muted auto-refresh-hint">每 15 秒自动刷新</span>
        </template>
        <span v-else class="muted auto-refresh-hint">每 15 秒自动刷新</span>
      </template>
    </PageHeader>
    <StatePanel v-if="error" kind="error" :title="runId ? '操作未完成' : '部署列表加载失败'" :detail="error">
      <button v-if="!detail" type="button" @click="runId ? select(runId) : load()">重试</button>
    </StatePanel>
    <p v-if="streamNotice" class="muted" role="status">{{ streamNotice }}</p>
    <p v-if="copyNotice" class="operation-summary" role="status">{{ copyNotice }}</p>
    <JobActivity v-if="activeJob" :job="activeJob" :project-id="projectId" title="部署任务" />
    <div v-if="reportInfo" class="operation-summary" role="status">报告已生成
      <RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: reportInfo.report_id } }">打开报告 #{{ reportInfo.report_id }}</RouterLink>
    </div>

    <section v-if="!runId" class="surface list-card" aria-labelledby="deployment-list-title">
      <header class="section-heading"><h2 id="deployment-list-title">部署运行</h2><span class="muted">{{ total }} 条</span></header>
      <div class="toolbar">
        <div class="row"><label for="deployment-mode">执行模式</label><select id="deployment-mode" :value="mode"
          @change="updateList({ mode: $event.target.value || undefined, page: undefined })"><option value="">全部模式</option>
          <option v-for="(label, value) in modes" :key="value" :value="value">{{ label }}</option></select></div>
        <div class="row"><label for="deployment-state">部署状态</label><select id="deployment-state" :value="state"
          @change="updateList({ state: $event.target.value || undefined, page: undefined })"><option value="">全部状态</option>
          <option v-for="(label, value) in states" :key="value" :value="value">{{ label }}</option></select></div>
        <div class="row"><label for="deployment-sort">排序</label><select id="deployment-sort" :value="sort"
          @change="updateList({ sort: $event.target.value === 'oldest' ? 'oldest' : undefined, page: undefined })">
          <option value="newest">最新优先</option><option value="oldest">最早优先</option>
        </select></div>
        <form class="row deployment-search" @submit.prevent="searchDeployment">
          <label for="deployment-number">部署编号</label>
          <input id="deployment-number" v-model="lookup" inputmode="numeric" maxlength="10" :aria-invalid="!!lookupError"
            :aria-describedby="lookupError ? 'deployment-number-error' : undefined" @input="lookupError = ''" />
          <button type="submit"><Search :size="15" />查找部署</button>
        </form>
        <button v-if="hasFilters || sort === 'oldest' || lookup" type="button" @click="resetList">清除筛选</button>
      </div>
      <p v-if="lookupError" id="deployment-number-error" class="inline-error" role="alert">{{ lookupError }}</p>
      <StatePanel v-if="loading && !runs.length" kind="loading" title="正在读取部署运行" />
      <StatePanel v-else-if="!error && !runs.length" :title="hasFilters ? '暂无匹配的部署运行' : '暂无部署运行'" />
      <DataTable v-else-if="!error" class="deployment-list" label="部署运行列表">
        <thead><tr><th scope="col">运行</th><th scope="col">模式</th><th scope="col">状态</th><th scope="col">漂移</th><th scope="col">沙箱</th><th scope="col">创建时间</th></tr></thead>
        <tbody>
        <tr v-for="r in runs" :key="r.id">
          <td><RouterLink :to="{ name: 'deployment-detail', params: { projectId, runId: r.id }, query: listQuery }">运行 #{{ r.id }}</RouterLink></td>
          <td>{{ modes[r.mode] || r.mode }}</td>
          <td><StatusBadge :status="r.state" /></td>
          <td><StatusBadge v-if="r.drift?.status" :status="r.drift.status" /><span v-else class="muted">—</span></td>
          <td><RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: r.sandbox_id } }">沙箱 #{{ r.sandbox_id }}</RouterLink></td>
          <td class="nowrap"><time :datetime="r.created_at" :title="formatTime(r.created_at, { includeSeconds: true })">{{ formatTime(r.created_at) }}</time></td>
        </tr>
        </tbody>
      </DataTable>
      <Pagination
        v-if="!error"
        label="部署分页"
        :total="total"
        :page="currentPage"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :disabled="loading"
        @update:page="next => updateList({ page: next > 1 ? String(next) : undefined })"
        @update:page-size="size => updateList({ size: size === 20 ? undefined : String(size), page: undefined })"
      />
    </section>

    <StatePanel v-else-if="loadingDetail" kind="loading" title="正在读取部署详情" />
    <div v-else-if="detail" class="deployment-detail">
      <div class="surface toolbar" aria-label="运行状态与关联">
        <StatusBadge :status="detail.state" />
        <StatusBadge v-if="detail.result?.diagnostic_mode" status="DIAGNOSTIC" />
        <span v-if="detail.started_at" class="muted">开始 <time :datetime="detail.started_at">{{ formatTime(detail.started_at) }}</time></span>
        <RouterLink v-if="detail.validation_task_id" :to="{ name: 'validation-workspace', params: { projectId, taskId: detail.validation_task_id } }">验证工作区 #{{ detail.validation_task_id }}</RouterLink>
        <RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: detail.sandbox_id }, query: { panel: 'preview' } }">沙箱 #{{ detail.sandbox_id }}</RouterLink>
      </div>
      <ApplicationAccessPanel v-if="detail.sandbox_id && selectedTab !== 'access'" :project-id="projectId"
        :sandbox-id="detail.sandbox_id" :sandbox-state="detail.sandbox_state || ''" :can-manage="canOperate"
        compact :auto-discover="false" @show-all="router.replace({ query: { ...route.query, tab: 'access' } })" />
      <nav class="toolbar deployment-tabs" aria-label="部署工作区">
        <RouterLink v-for="[id, label] in tabs" :key="id" v-slot="{ href, navigate }" custom
          :to="{ query: { ...route.query, tab: id !== 'steps' ? id : undefined } }">
          <a class="button" :href="href" :aria-current="selectedTab === id ? 'page' : undefined" @click="navigate">{{ label }}</a>
        </RouterLink>
      </nav>
      <section class="surface deployment-panel" :aria-label="tabs.find(([id]) => id === selectedTab)?.[1]">
        <DeploymentSteps v-if="selectedTab === 'steps'" :project-id="projectId" :run="detail" :can-inspect-recovery="canOperate" />
        <ApplicationAccessPanel v-else-if="selectedTab === 'access'" :project-id="projectId"
          :sandbox-id="detail.sandbox_id" :sandbox-state="detail.sandbox_state || ''" :can-manage="canOperate" />
        <template v-else-if="selectedTab === 'checks'">
          <div class="toolbar">
            <button v-if="canOperate" type="button" :disabled="!!busy || !!checkDisabledReason" @click="rerun">重新执行检查</button>
            <span v-if="canOperate && checkDisabledReason" class="muted">{{ checkDisabledReason }}</span>
            <JobActivity v-if="checkJob" :job="checkJob" :project-id="projectId" title="检查任务" />
          </div>
          <DeploymentChecks :run="detail" />
        </template>
        <DeploymentDrift v-else-if="selectedTab === 'drift'" :drift="detail.drift" />
        <AcceptancePanel v-else-if="selectedTab === 'acceptance'" :project-id="projectId" :run="detail" :editable="canOperate" @updated="reloadDetail" />
        <template v-else>
          <ol v-if="events.length" class="timeline">
            <li v-for="event in events" :key="event.seq">
              <div class="row"><strong>{{ event.message || event.type }}</strong><time :datetime="event.created_at">{{ formatTime(event.created_at, { includeSeconds: true }) }}</time></div>
              <div class="muted">事件 #{{ event.seq }}<span v-if="event.payload?.step_seq"> · 步骤 {{ event.payload.step_seq }}<span v-if="event.payload.exit_code != null"> · 退出码 {{ event.payload.exit_code }}</span></span></div>
            </li>
          </ol>
          <StatePanel v-else title="暂无部署事件" />
        </template>
      </section>
    </div>
  </div>
</template>

<style scoped>
.deployment-detail { display: grid; gap: var(--space-4); min-width: 0; }
.deployment-detail > .app-access { margin-bottom: 0; }
.deployment-tabs { padding: 0; gap: 4px; border-bottom: 1px solid var(--line); background: transparent; border-top: 0; border-inline: 0; border-radius: 0; margin-bottom: calc(-1 * var(--space-4)); }
.deployment-tabs a.button { border: 0; border-bottom: 2px solid transparent; border-radius: 6px 6px 0 0; background: transparent; min-height: 40px; }
.deployment-tabs a, .deployment-tabs button { font-weight: 600; transition: color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1), background-color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1), border-color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1); }
.deployment-tabs [aria-current='page'] { background: transparent; color: var(--brand-text); border-bottom-color: var(--brand); font-weight: 600; }
.deployment-panel { padding: var(--space-5); margin-bottom: 0; }
.deployment-search input { width: 8rem; }
.deployment-list :deep(table) { min-width: 42rem; }
.deployment-list :deep(.status-badge) { white-space: nowrap; }
#deployment-number-error { margin: 0 var(--space-4) var(--space-3); }
</style>

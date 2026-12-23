<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeft, Copy, RefreshCw } from '@lucide/vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api, streamJobEvents } from '../api'
import { confirmAction } from '../app/confirm'
import { errorMessage, formatTime, jobLabel, jobStage, jobTypes, relativeTime } from '../app/presentation'
import { jobStatusLabels } from '../app/job-status'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, user: Object })
const route = useRoute()
const router = useRouter()
const jobId = Number(route.params.jobId) || null
const visibleTypes = computed(() => props.user?.role === 'admin'
  ? jobTypes
  : Object.fromEntries(Object.entries(jobTypes).filter(([type]) => !['node.reconcile', 'sandbox.reap'].includes(type))))
const positiveNumber = (value, limit = Number.MAX_SAFE_INTEGER) => {
  if (typeof value !== 'string' || !/^\d+$/.test(value)) return null
  const number = Number(value)
  return Number.isSafeInteger(number) && number > 0 && number <= limit ? number : null
}
const currentPage = computed(() => positiveNumber(route.query.page) || 1)
const filters = computed(() => ({
  status: typeof route.query.status === 'string' && Object.hasOwn(jobStatusLabels, route.query.status) ? route.query.status : '',
  type: typeof route.query.type === 'string' && Object.hasOwn(visibleTypes.value, route.query.type) ? route.query.type : '',
  jobId: positiveNumber(route.query.job, 2147483647) || '',
  sort: route.query.sort === 'oldest' ? 'oldest' : 'newest',
}))
const listQuery = computed(() => ({
  page: currentPage.value === 1 ? undefined : currentPage.value,
  status: filters.value.status || undefined,
  type: filters.value.type || undefined,
  job: filters.value.jobId || undefined,
  sort: filters.value.sort === 'oldest' ? 'oldest' : undefined,
}))
const idInput = ref(String(filters.value.jobId))
const searchError = ref('')
const filtered = computed(() => Boolean(filters.value.status || filters.value.type || filters.value.jobId))
const list = ref(null)
const detail = ref(null)
const events = ref([])
const eventCursor = ref(0)
const streamState = ref('idle')
const error = ref('')
const feedback = ref('')
const busy = ref(false)
const cancelling = ref(false)
const membership = ref('')
const pageSize = 20
const totalPages = computed(() => Math.max(1, Math.ceil((list.value?.total ?? 0) / pageSize)))
const permitted = new Set(['admin', 'engineer', 'delivery'])
const canCancel = computed(() => permitted.has(props.user?.role) && permitted.has(membership.value) &&
  ['QUEUED', 'CLAIMED', 'RUNNING', 'WAITING_USER'].includes(detail.value?.status))
const controller = new AbortController()
let listController
let timer
const active = new Set(['QUEUED', 'CLAIMED', 'RUNNING', 'WAITING_USER', 'CANCEL_REQUESTED'])
const terminalEvents = { succeeded: 'SUCCEEDED', failed: 'FAILED', timed_out: 'TIMED_OUT', cancelled: 'CANCELLED',
  needs_manual_recovery: 'NEEDS_MANUAL_RECOVERY' }
let streaming = false

function addEvents(rows) {
  for (const row of rows) {
    if (row.seq <= eventCursor.value) continue
    if (row.type !== 'step_output' && row.type !== 'step_progress') events.value.push(row)
    eventCursor.value = row.seq
    const status = terminalEvents[row.type]
    if (status && detail.value && detail.value.event_seq < row.seq) {
      detail.value = { ...detail.value, status, event_seq: row.seq, finished_at: row.created_at,
        progress: status === 'SUCCEEDED' ? 100 : detail.value.progress }
    }
  }
}

async function followEvents() {
  if (streaming || controller.signal.aborted || !active.has(detail.value?.status)) return
  streaming = true
  streamState.value = 'live'
  let outcome
  try {
    outcome = await streamJobEvents(props.projectId, jobId, {
      lastSeq: eventCursor.value, signal: controller.signal, onEvent: event => addEvents([event]),
    })
  } catch {
    // Subsequent list polling resumes from the last accepted sequence.
  } finally {
    streaming = false
  }
  if (controller.signal.aborted) return
  streamState.value = outcome ? 'idle' : 'retry'
  if (outcome === 'end' || outcome === 'reconnect') await load()
}

async function load() {
  listController?.abort()
  const request = new AbortController()
  listController = request
  const signal = AbortSignal.any([request.signal, controller.signal])
  error.value = ''
  busy.value = true
  try {
    if (jobId) {
      const job = await api.projectJob(props.projectId, jobId, signal)
      if (signal.aborted) return
      if (!detail.value || job.event_seq >= detail.value.event_seq) detail.value = job
      if (!streaming) {
        const page = await api.jobEvents(jobId, { lastSeq: eventCursor.value, signal })
        if (signal.aborted) return
        addEvents(page.items)
        followEvents()
      }
    } else {
      const result = await api.jobs(props.projectId, { page: currentPage.value, pageSize, ...filters.value, signal })
      if (!signal.aborted) list.value = result
    }
  } catch (failure) {
    if (!signal.aborted) error.value = failure.message
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

async function cancelJob() {
  if (cancelling.value || !canCancel.value || !await confirmAction('系统将请求取消当前任务。资源与执行状态以任务事件为准。', { title: '取消任务', confirmLabel: '请求取消' })) return
  cancelling.value = true
  try {
    await api.cancelJob(jobId)
    await load()
  } catch (failure) {
    error.value = failure.message
  } finally {
    cancelling.value = false
  }
}

function changeQuery(values) {
  return router.push({ name: 'jobs', params: { projectId: props.projectId }, query: { ...listQuery.value, ...values } })
}

function selectFilter(field, value) {
  return changeQuery({ [field]: value || undefined, page: undefined })
}

function searchById() {
  const value = idInput.value.trim()
  const id = positiveNumber(value, 2147483647)
  if (value && !id) {
    searchError.value = '请输入有效的正整数任务编号。'
    return
  }
  searchError.value = ''
  idInput.value = id ? String(id) : ''
  return selectFilter('job', id)
}

function clearFilters() {
  idInput.value = ''
  searchError.value = ''
  return changeQuery({ status: undefined, type: undefined, job: undefined, sort: undefined, page: undefined })
}

async function copyJobId() {
  try {
    await navigator.clipboard.writeText(String(jobId))
    feedback.value = '任务编号已复制。'
  } catch {
    feedback.value = `请手动复制任务编号 ${jobId}。`
  }
}

watch(() => route.query, (query, previous) => {
  if (jobId || route.name !== 'jobs' || Number(route.params.projectId) !== props.projectId || route.params.jobId) return
  if (query.job !== previous.job) {
    idInput.value = String(filters.value.jobId)
    searchError.value = ''
  }
  list.value = null
  load()
})

onMounted(async () => {
  if (jobId) {
    api.projects(controller.signal).then(rows => {
      membership.value = rows.find(row => row.id === props.projectId)?.role || ''
    }).catch(() => { membership.value = '' })
  }
  await load()
  if (controller.signal.aborted) return
  timer = setInterval(() => {
    if (!document.hidden && !busy.value && (!jobId || !detail.value || active.has(detail.value.status))) load()
  }, 6000)
})
onBeforeUnmount(() => {
  controller.abort()
  clearInterval(timer)
})
</script>

<template>
  <div>
    <PageHeader :title="jobId ? '任务 #' + jobId : '任务中心'"
      :description="jobId ? '查看执行阶段、实际事件与取消结果。' : '查看当前项目的队列、运行状态与历史任务。'">
      <template #actions>
        <RouterLink v-if="jobId" class="button" :to="{ name: 'jobs', params: { projectId }, query: listQuery }"><ArrowLeft :size="15" />返回列表</RouterLink>
        <button v-if="detail" type="button" @click="copyJobId"><Copy :size="15" />复制任务编号</button>
        <button type="button" :disabled="busy" @click="load"><RefreshCw :size="15" />刷新</button>
        <button v-if="canCancel" type="button" :disabled="cancelling" class="danger-outline" @click="cancelJob">取消任务</button>
      </template>
    </PageHeader>
    <StatePanel v-if="error" kind="error" title="任务请求未完成" :detail="error"><button type="button" @click="load">重试</button></StatePanel>
    <p v-if="feedback" class="operation-summary" role="status">{{ feedback }}</p>
    <template v-if="jobId && detail">
      <section class="surface job-summary" aria-label="任务摘要">
        <div><span class="muted">任务类型</span><strong>{{ jobLabel(detail.type) }}</strong></div>
        <div v-if="detail.source"><span class="muted">触发方式</span><strong>{{ detail.source === 'scheduled' ? '定期对账' : '手动对账' }}</strong></div>
        <div><span class="muted">状态</span><StatusBadge :status="detail.status" /></div>
        <div><span class="muted">阶段</span><strong>{{ jobStage(detail) }}</strong></div>
        <div><span class="muted">开始时间</span><strong>{{ formatTime(detail.started_at) }}</strong></div>
        <div><span class="muted">完成时间</span><strong>{{ formatTime(detail.finished_at) }}</strong></div>
        <div v-if="Number.isFinite(detail.progress)"><span class="muted">服务端进度</span><progress :value="detail.progress" max="100" :aria-label="'任务进度 ' + detail.progress + '%'">{{ detail.progress }}%</progress></div>
      </section>
      <p v-if="errorMessage(detail.error)" class="inline-error" role="status">{{ errorMessage(detail.error) }}</p>
      <div v-if="detail.result?.sandbox_id" class="related-link"><RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: detail.result.sandbox_id } }">打开关联沙箱 #{{ detail.result.sandbox_id }}</RouterLink></div>
      <section class="surface">
        <header class="section-heading"><h2>事件时间线</h2><p v-if="streamState === 'retry'">实时连接中断，正在补取事件。</p></header>
        <ol v-if="events.length" class="timeline">
          <li v-for="event in events" :key="event.seq">
            <div class="timeline-time"><time :datetime="event.created_at">{{ formatTime(event.created_at) }}</time><code>#{{ event.seq }}</code></div>
            <strong>{{ event.message || event.type }}</strong>
            <div class="muted">{{ event.type }}</div>
          </li>
        </ol>
        <StatePanel v-else title="暂无任务事件" detail="服务端产生事件后会在此显示。" />
      </section>
    </template>
    <template v-else-if="!jobId">
      <section class="surface" aria-label="项目任务" :aria-busy="busy">
        <div class="toolbar job-filters">
          <div class="row">
            <label for="job-status">任务状态</label>
            <select id="job-status" :value="filters.status" @change="selectFilter('status', $event.target.value)">
              <option value="">全部状态</option>
              <option v-for="(label, value) in jobStatusLabels" :key="value" :value="value">{{ label }}</option>
            </select>
          </div>
          <div class="row">
            <label for="job-type">任务类型</label>
            <select id="job-type" :value="filters.type" @change="selectFilter('type', $event.target.value)">
              <option value="">全部类型</option>
              <option v-for="(label, value) in visibleTypes" :key="value" :value="value">{{ label }}</option>
            </select>
          </div>
          <div class="row">
            <label for="job-sort">排序</label>
            <select id="job-sort" :value="filters.sort" @change="selectFilter('sort', $event.target.value === 'oldest' ? 'oldest' : '')">
              <option value="newest">最新优先</option><option value="oldest">最早优先</option>
            </select>
          </div>
          <form class="row job-search" role="search" @submit.prevent="searchById">
            <label for="job-number">任务编号</label>
            <input id="job-number" v-model="idInput" inputmode="numeric" maxlength="10" :aria-invalid="Boolean(searchError)"
              :aria-describedby="searchError ? 'job-search-error' : undefined" />
            <button type="submit">查找任务</button>
          </form>
          <button v-if="filters.status || filters.type || filters.jobId || filters.sort === 'oldest'" type="button" class="text-button" @click="clearFilters">清除筛选</button>
        </div>
        <p v-if="searchError" id="job-search-error" class="inline-error" role="alert">{{ searchError }}</p>
        <DataTable v-if="list?.items.length" class="job-table" label="项目任务列表">
          <thead><tr><th scope="col">任务</th><th scope="col">状态</th><th scope="col">执行阶段</th><th scope="col">创建时间</th></tr></thead>
          <tbody><tr v-for="item in list.items" :key="item.id">
            <td><RouterLink :to="{ name: 'jobs', params: { projectId, jobId: item.id }, query: listQuery }">{{ jobLabel(item.type) }} <code>#{{ item.id }}</code></RouterLink></td>
            <td><StatusBadge :status="item.status" /></td><td>{{ jobStage(item) }}</td>
            <td><time :datetime="item.created_at">{{ formatTime(item.created_at) }}</time><div class="muted">{{ relativeTime(item.created_at) }}</div></td>
          </tr></tbody>
        </DataTable>
        <StatePanel v-else-if="busy" kind="loading" title="正在载入任务" />
        <StatePanel v-else-if="!error" :title="currentPage > 1 ? '该页没有任务' : '暂无匹配任务'"
          :detail="currentPage > 1 ? '返回第一页查看现有任务。' : filtered ? '调整筛选条件或核对任务编号。' : '当前项目的执行记录将在此显示。'">
          <button v-if="currentPage > 1" type="button" @click="changeQuery({ page: undefined })">返回第一页</button>
          <button v-else-if="filtered" type="button" @click="clearFilters">重置筛选</button>
        </StatePanel>
        <footer v-if="list && list.total > pageSize" class="pagination">
          <span>共 {{ list.total }} 条 · 第 {{ currentPage }} / {{ totalPages }} 页</span>
          <button :disabled="currentPage <= 1 || busy" @click="changeQuery({ page: currentPage > 2 ? currentPage - 1 : undefined })">上一页</button>
          <button :disabled="currentPage >= totalPages || busy" @click="changeQuery({ page: currentPage + 1 })">下一页</button>
        </footer>
      </section>
    </template>
    <StatePanel v-else-if="busy" kind="loading" title="正在载入任务" />
  </div>
</template>

<style scoped>
.job-search input { width: 9rem; max-width: 100%; }
.job-filters { column-gap: var(--space-4); }
.job-filters :is(.row, .job-search) { min-width: 0; }
.job-filters select { max-width: 100%; }
.job-table :deep(table) { min-width: 39rem; }
.job-table :deep(.status-badge) { white-space: nowrap; }
@media (max-width: 620px) {
  .job-filters > .row { display: grid; width: 100%; grid-template-columns: 5rem minmax(0, 1fr); }
  .job-filters > .job-search { grid-template-columns: 5rem minmax(0, 1fr) auto; }
  .job-search input { width: 100%; min-width: 0; }
}
</style>

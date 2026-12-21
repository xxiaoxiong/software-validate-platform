<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { ArrowLeft, RefreshCw } from '@lucide/vue'
import { RouterLink, useRoute } from 'vue-router'
import { api, streamJobEvents } from '../api'
import { confirmAction } from '../app/confirm'
import { errorMessage, formatTime, jobLabel, jobStage } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, user: Object })
const route = useRoute()
const jobId = Number(route.params.jobId) || null
const status = ref(typeof route.query.status === 'string' ? route.query.status : '')
const currentPage = ref(1)
const list = ref(null)
const detail = ref(null)
const events = ref([])
const eventCursor = ref(0)
const streamState = ref('idle')
const error = ref('')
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
      const job = await api.job(jobId, signal)
      if (job.project_id !== props.projectId) {
        detail.value = null
        error.value = '该任务不在当前项目中。'
        return
      }
      if (!detail.value || job.event_seq >= detail.value.event_seq) detail.value = job
      if (!streaming) {
        const page = await api.jobEvents(jobId, { lastSeq: eventCursor.value, signal })
        if (signal.aborted) return
        addEvents(page.items)
        followEvents()
      }
    } else {
      list.value = await api.jobs(props.projectId, { page: currentPage.value, pageSize, status: status.value, signal })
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

function pageTo(page) {
  currentPage.value = page
  load()
}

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
        <RouterLink v-if="jobId" class="button" :to="{ name: 'jobs', params: { projectId } }"><ArrowLeft :size="15" />返回列表</RouterLink>
        <button type="button" :disabled="busy" @click="load"><RefreshCw :size="15" />刷新</button>
        <button v-if="canCancel" type="button" :disabled="cancelling" class="danger-outline" @click="cancelJob">取消任务</button>
      </template>
    </PageHeader>
    <StatePanel v-if="error" kind="error" title="任务请求未完成" :detail="error"><button type="button" @click="load">重试</button></StatePanel>
    <template v-if="jobId && detail">
      <section class="surface job-summary" aria-label="任务摘要">
        <div><span class="muted">任务类型</span><strong>{{ jobLabel(detail.type) }}</strong></div>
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
      <section class="surface">
        <div class="toolbar">
          <label for="job-status">任务状态</label>
          <select id="job-status" v-model="status" @change="pageTo(1)">
            <option value="">全部状态</option>
            <option v-for="item in ['QUEUED', 'RUNNING', 'WAITING_USER', 'SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY']" :key="item" :value="item">{{ item }}</option>
          </select>
        </div>
        <DataTable v-if="list?.items.length" label="项目任务列表">
          <thead><tr><th scope="col">任务</th><th scope="col">状态</th><th scope="col">执行阶段</th><th scope="col">创建时间</th></tr></thead>
          <tbody><tr v-for="item in list.items" :key="item.id">
            <td><RouterLink :to="{ name: 'jobs', params: { projectId, jobId: item.id } }">{{ jobLabel(item.type) }} <code>#{{ item.id }}</code></RouterLink></td>
            <td><StatusBadge :status="item.status" /></td><td>{{ jobStage(item) }}</td><td><time :datetime="item.created_at">{{ formatTime(item.created_at) }}</time></td>
          </tr></tbody>
        </DataTable>
        <StatePanel v-else-if="busy" kind="loading" title="正在载入任务" />
        <StatePanel v-else-if="!error" title="暂无匹配任务" detail="当前项目执行的任务会在此列出。" />
        <footer v-if="list && list.total > pageSize" class="pagination">
          <span>共 {{ list.total }} 条 · 第 {{ currentPage }} / {{ totalPages }} 页</span>
          <button :disabled="currentPage <= 1 || busy" @click="pageTo(currentPage - 1)">上一页</button>
          <button :disabled="currentPage >= totalPages || busy" @click="pageTo(currentPage + 1)">下一页</button>
        </footer>
      </section>
    </template>
    <StatePanel v-else-if="busy" kind="loading" title="正在载入任务" />
  </div>
</template>

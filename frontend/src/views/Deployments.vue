<script setup>
import AcceptancePanel from '../components/domain/AcceptancePanel.vue'
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import { RouterLink, useRoute } from 'vue-router'
import { delay } from '../app/request-scope'
import JobActivity from '../components/domain/JobActivity.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const runs = ref([])
const filters = reactive({ state: '', mode: '' })
const currentPage = ref(1)
const total = ref(0)
const loading = ref(false)
const limit = 20
let listRequest = 0
const canOperate = computed(() => ['delivery', 'engineer', 'admin'].includes(props.projectRole))
const detail = ref(null)
const error = ref('')
const events = ref([])
const busy = ref(false)
let selection = null
const reportInfo = ref(null)
const streamNotice = ref('')
const activeJob = ref(null)

async function load(target = currentPage.value) {
  const request = ++listRequest
  loading.value = true
  error.value = ''
  try {
    const data = await api.deploymentRuns(props.projectId, { ...filters, page: target, page_size: limit })
    if (request !== listRequest) return
    runs.value = data.items
    total.value = data.total
    currentPage.value = data.page
  } catch (e) {
    if (request === listRequest) error.value = e.message
  } finally {
    if (request === listRequest) loading.value = false
  }
}

async function select(row) {
  stopStream()
  detail.value = null
  events.value = []
  activeJob.value = null
  reportInfo.value = null
  streamNotice.value = ''
  error.value = ''
  const controller = new AbortController()
  selection = controller
  try {
    const run = await api.deploymentRun(props.projectId, row.id)
    if (controller.signal.aborted) return
    detail.value = run
    if (run.job_id) followEvents(run.job_id, run.id, controller.signal)
  } catch (failure) {
    if (!controller.signal.aborted && failure.name !== 'AbortError') error.value = failure.message
  }
}

async function followEvents(jobId, runId, signal) {
  const ended = new Set(['SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'])
  let cursor = 0
  while (!signal.aborted) {
    try {
      const page = await api.jobEvents(jobId, { signal, lastSeq: cursor })
      if (signal.aborted) return
      cursor = page.last_seq
      events.value.push(...page.items)
      activeJob.value = { id: jobId, status: page.job_status }
      streamNotice.value = ''
      if (ended.has(page.job_status)) {
        const run = await api.deploymentRun(props.projectId, runId)
        if (signal.aborted) return
        detail.value = run
        return
      }
    } catch {
      if (signal.aborted) return
      streamNotice.value = '事件暂不可读取，正在按上次序号恢复。'
    }
    try { await delay(3000, signal) } catch { return }
  }
}

async function reloadDetail() {
  if (!detail.value) return
  detail.value = await api.deploymentRun(props.projectId, detail.value.id)
}

function stopStream() {
  selection?.abort()
  selection = null
}

async function rerun() {
  if (!detail.value) return
  busy.value = true
  try {
    await api.rerunChecks(props.projectId, detail.value.id)
    await new Promise((r) => setTimeout(r, 4000))
    await select(detail.value)
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

async function makeReport() {
  if (!detail.value) return
  busy.value = true
  try {
    reportInfo.value = await api.createReport(props.projectId, detail.value.id)
    error.value = ''
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

onMounted(() => load())
watch(() => route.query.run, (value) => {
  const id = Number(value)
  if (Number.isInteger(id) && id > 0) select({ id })
}, { immediate: true })
onBeforeUnmount(() => { listRequest++; stopStream() })
</script>

<template>
  <div>
    <PageHeader title="部署与检查" description="跟踪真实安装任务，复核自动检查与环境漂移。">
      <template #actions><button @click="load()">刷新</button></template>
    </PageHeader>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="streamNotice" class="muted" role="status">{{ streamNotice }}</p>
    <JobActivity v-if="activeJob" :job="activeJob" :project-id="projectId" title="部署任务" />
    <div v-if="reportInfo" class="operation-summary" role="status">报告已生成
      <RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: reportInfo.report_id } }">打开报告 #{{ reportInfo.report_id }}</RouterLink>
    </div>

    <section class="surface" aria-labelledby="deployment-list-title">
      <header class="section-heading"><h2 id="deployment-list-title">部署运行</h2><span class="muted">{{ total }} 条</span></header>
      <div class="toolbar">
        <label>执行模式<select v-model="filters.mode" @change="load(1)"><option value="">全部模式</option><option value="docker">Docker</option><option value="native">原生</option></select></label>
        <label>部署状态<select v-model="filters.state" @change="load(1)"><option value="">全部状态</option>
          <option v-for="value in ['CREATED', 'QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'CHECKS_FAILED', 'CANCELLED', 'UNKNOWN']" :key="value" :value="value">{{ value }}</option>
        </select></label>
      </div>
      <StatePanel v-if="loading" kind="loading" title="正在读取部署运行" />
      <StatePanel v-else-if="!runs.length" title="暂无匹配的部署运行" />
      <DataTable v-else label="部署运行列表">
        <thead><tr><th scope="col">运行</th><th scope="col">模式</th><th scope="col">状态</th><th scope="col">漂移</th><th scope="col">沙箱</th></tr></thead>
        <tbody>
        <tr v-for="r in runs" :key="r.id">
          <td><RouterLink :to="{ query: { run: r.id } }">运行 #{{ r.id }}</RouterLink></td>
          <td>{{ r.mode }}</td>
          <td><StatusBadge :status="r.state" /></td>
          <td><StatusBadge v-if="r.drift?.status" :status="r.drift.status" /><span v-else class="muted">—</span></td>
          <td><RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: r.sandbox_id } }">沙箱 #{{ r.sandbox_id }}</RouterLink></td>
        </tr>
        </tbody>
      </DataTable>
      <nav v-if="total > limit" class="pagination" aria-label="部署分页">
        <button :disabled="loading || currentPage === 1" @click="load(currentPage - 1)">上一页</button>
        <span>第 {{ currentPage }} / {{ Math.ceil(total / limit) }} 页</span>
        <button :disabled="loading || currentPage * limit >= total" @click="load(currentPage + 1)">下一页</button>
      </nav>
    </section>

    <div v-if="detail" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>运行 #{{ detail.id }} · {{ detail.mode }}</h3>
        <div v-if="canOperate" class="row">
          <button :disabled="busy" @click="rerun">重新执行检查</button>
          <button :disabled="busy" @click="makeReport">生成报告</button>
        </div>
      </div>
      <div class="row">
        <RouterLink v-if="detail.validation_task_id" :to="{ name: 'validation-task', params: { projectId, taskId: detail.validation_task_id }, query: { attempt: detail.validation_attempt_id } }">验证任务 #{{ detail.validation_task_id }}</RouterLink>
        <RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: detail.sandbox_id } }">沙箱 #{{ detail.sandbox_id }}</RouterLink>
      </div>
      <p>
        状态 <span class="badge" :class="detail.state">{{ detail.state }}</span>
        漂移 <span class="badge" :class="(detail.drift || {}).status">{{ (detail.drift || {}).status }}</span>
        <span class="muted" v-if="detail.started_at">开始 {{ detail.started_at }}</span>
      </p>
      <pre v-if="detail.result && detail.result.failed_step" style="color: #fca5a5">失败步骤：{{ detail.result.failed_step }} · {{ detail.result.error }}</pre>

      <h4>步骤</h4>
      <table>
        <tr><th>#</th><th>步骤</th><th>退出码</th><th>耗时</th><th>命令</th></tr>
        <tr v-for="s in detail.steps" :key="s.id">
          <td>{{ s.seq }}</td>
          <td>{{ s.name }}</td>
          <td>{{ s.exit_code }}</td>
          <td>{{ Math.round(s.duration_seconds || 0) }}s</td>
          <td class="muted">{{ (s.command || '').slice(0, 120) }}</td>
        </tr>
      </table>

      <h4>自动检查（最近一轮）</h4>
      <table v-if="detail.check_runs && detail.check_runs.length">
        <tr><th>检查项</th><th>结果</th><th>说明</th></tr>
        <tr
          v-for="item in detail.check_runs[0].items"
          :key="item.id"
        >
          <td>{{ item.name }}</td>
          <td><span class="badge" :class="item.status">{{ item.status }}</span></td>
          <td class="muted">{{ (item.detail || '').slice(0, 160) }}</td>
        </tr>
      </table>
      <p v-else class="muted">无检查记录</p>

      <h4>人工验收</h4>
      <AcceptancePanel :project-id="projectId" :run="detail"
        :editable="canOperate"
        @updated="reloadDetail" />
      <h4>漂移明细</h4>
      <pre v-if="detail.drift">{{ JSON.stringify(detail.drift, null, 2) }}</pre>

      <h4>执行事件</h4>
      <pre v-if="events.length">{{ JSON.stringify(events, null, 2) }}</pre>
      <p v-else class="muted">运行已结束或未订阅</p>
    </div>
  </div>
</template>

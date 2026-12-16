<script setup>
import AcceptancePanel from '../components/domain/AcceptancePanel.vue'
import PageHeader from "../components/ui/PageHeader.vue"
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api'
import { RouterLink } from 'vue-router'
import { delay } from '../app/request-scope'
import JobActivity from '../components/domain/JobActivity.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const runs = ref([])
const detail = ref(null)
const error = ref('')
const events = ref([])
const busy = ref(false)
let selection = null
const reportInfo = ref(null)
const streamNotice = ref('')
const activeJob = ref(null)

async function load() {
  error.value = ''
  try {
    const data = await api.deploymentRuns(props.projectId)
    runs.value = data.items || data
  } catch (e) {
    error.value = e.message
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

onMounted(async () => {
  await load()
})
onBeforeUnmount(stopStream)
</script>

<template>
  <div>
    <PageHeader title="部署与检查" description="跟踪真实安装任务，复核自动检查与环境漂移。">
      <template #actions><button @click="load">刷新</button></template>
    </PageHeader>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="streamNotice" class="muted" role="status">{{ streamNotice }}</p>
    <JobActivity v-if="activeJob" :job="activeJob" :project-id="projectId" title="部署任务" />
    <div v-if="reportInfo" class="operation-summary" role="status">报告已生成
      <RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: reportInfo.report_id } }">打开报告 #{{ reportInfo.report_id }}</RouterLink>
    </div>

    <div class="card">
      <table>
        <tr><th>ID</th><th>模式</th><th>状态</th><th>漂移</th><th>报告</th><th>操作</th></tr>
        <tr v-for="r in runs" :key="r.id">
          <td>{{ r.id }}</td>
          <td>{{ r.mode }}</td>
          <td><span class="badge" :class="r.state">{{ r.state }}</span></td>
          <td><span class="badge" :class="(r.drift || {}).status">{{ (r.drift || {}).status }}</span></td>
          <td>{{ r.report_id || '-' }}</td>
          <td><button @click="select(r)">查看</button></td>
        </tr>
      </table>
      <p v-if="!runs.length" class="muted">暂无部署运行</p>
    </div>

    <div v-if="detail" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>运行 #{{ detail.id }} · {{ detail.mode }}</h3>
        <div class="row">
          <button :disabled="busy" @click="rerun">重新执行检查</button>
          <button :disabled="busy" @click="makeReport">生成报告</button>
        </div>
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
        :editable="['delivery', 'engineer', 'admin'].includes(user?.role) && ['delivery', 'engineer', 'admin'].includes(projectRole)"
        @updated="reloadDetail" />
      <h4>漂移明细</h4>
      <pre v-if="detail.drift">{{ JSON.stringify(detail.drift, null, 2) }}</pre>

      <h4>执行事件</h4>
      <pre v-if="events.length">{{ JSON.stringify(events, null, 2) }}</pre>
      <p v-else class="muted">运行已结束或未订阅</p>
    </div>
  </div>
</template>

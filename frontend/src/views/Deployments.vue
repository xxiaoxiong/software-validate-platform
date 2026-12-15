<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api'

const props = defineProps({ projectId: Number })
const runs = ref([])
const detail = ref(null)
const error = ref('')
const events = ref([])
const busy = ref(false)
const me = ref(null)
const acceptanceList = ref([])
const acceptanceForm = ref({ item: '', status: 'PASS', note: '' })
const accepting = ref(false)
const ACCEPTANCE_STATUSES = ['PASS', 'FAIL', 'BLOCKED', 'NOT_TESTED']
let source = null

async function load() {
  error.value = ''
  try {
    const data = await api.deploymentRuns(props.projectId)
    runs.value = data.items || data
  } catch (e) {
    error.value = e.message
  }
}

async function loadMe() {
  try {
    me.value = await api.me()
  } catch (e) {
    me.value = null
  }
}

async function select(row) {
  stopStream()
  detail.value = await api.deploymentRun(props.projectId, row.id)
  acceptanceList.value = detail.value.acceptance || []
  events.value = []
  const jobId = detail.value.job_id || detail.value.run?.job_id
  if (jobId && !['SUCCEEDED', 'FAILED', 'CHECKS_FAILED', 'CANCELLED'].includes(detail.value.state)) {
    const token = localStorage.getItem('vvp_token')
    source = new EventSource(`/api/v1/jobs/${jobId}/stream?token=${encodeURIComponent(token)}`)
    source.addEventListener('job-event', (ev) => events.value.push(JSON.parse(ev.data)))
    source.addEventListener('end', () => stopStream())
  }
}

async function reloadDetail() {
  if (!detail.value) return
  detail.value = await api.deploymentRun(props.projectId, detail.value.id)
  acceptanceList.value = detail.value.acceptance || []
}

async function submitAcceptance() {
  if (!detail.value) return
  error.value = ''
  if (!acceptanceForm.value.item.trim()) {
    error.value = '请填写检查项名称'
    return
  }
  accepting.value = true
  try {
    await api.submitAcceptance(props.projectId, detail.value.id, {
      items: [
        {
          item: acceptanceForm.value.item.trim(),
          status: acceptanceForm.value.status,
          note: acceptanceForm.value.note
        }
      ]
    })
    acceptanceForm.value = { item: '', status: 'PASS', note: '' }
    await reloadDetail()
  } catch (e) {
    error.value = e.message
  } finally {
    accepting.value = false
  }
}

function stopStream() {
  if (source) {
    source.close()
    source = null
  }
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
    const data = await api.createReport(props.projectId, detail.value.id)
    error.value = ''
    alert(`报告已生成：${data.path}（verdict=${data.verdict}）`)
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

onMounted(async () => {
  await load()
  await loadMe()
})
onBeforeUnmount(stopStream)
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>部署与检查</h2>
      <button @click="load">刷新</button>
    </div>
    <p v-if="error" style="color: var(--fail)">{{ error }}</p>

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
          v-for="item in detail.check_runs[detail.check_runs.length - 1].items"
          :key="item.id"
        >
          <td>{{ item.name }}</td>
          <td><span class="badge" :class="item.status">{{ item.status }}</span></td>
          <td class="muted">{{ (item.detail || '').slice(0, 160) }}</td>
        </tr>
      </table>
      <p v-else class="muted">无检查记录</p>

      <h4>人工验收</h4>
      <p class="muted">自动检查通过不代表业务验收完成；请按真实业务场景逐项记录结论，验收人取当前登录用户。</p>
      <div class="row">
        <input v-model="acceptanceForm.item" placeholder="检查项名称（如：核心业务登录）" style="min-width: 220px" />
        <select v-model="acceptanceForm.status">
          <option v-for="s in ACCEPTANCE_STATUSES" :key="s" :value="s">{{ s }}</option>
        </select>
        <input v-model="acceptanceForm.note" placeholder="备注（复现步骤/现象/证据）" style="flex: 1; min-width: 240px" />
        <span class="muted">验收人：{{ me ? me.username : '未获取到当前用户' }}</span>
        <button :disabled="accepting" @click="submitAcceptance">提交验收</button>
      </div>
      <div style="overflow-x: auto; margin-top: 8px">
        <table v-if="acceptanceList.length">
          <tr><th>检查项</th><th>结论</th><th>备注</th><th>验收人</th><th>时间</th></tr>
          <tr v-for="(a, idx) in acceptanceList" :key="idx">
            <td>{{ a.item }}</td>
            <td><span class="badge" :class="a.status">{{ a.status }}</span></td>
            <td class="muted">{{ a.note }}</td>
            <td>{{ a.reviewer }}</td>
            <td class="muted">{{ a.created_at }}</td>
          </tr>
        </table>
        <p v-else class="muted">暂无人工验收记录</p>
      </div>

      <h4>漂移明细</h4>
      <pre v-if="detail.drift">{{ JSON.stringify(detail.drift, null, 2) }}</pre>

      <h4>实时事件（SSE）</h4>
      <pre v-if="events.length">{{ JSON.stringify(events, null, 2) }}</pre>
      <p v-else class="muted">运行已结束或未订阅</p>
    </div>
  </div>
</template>

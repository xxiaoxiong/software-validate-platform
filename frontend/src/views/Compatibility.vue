<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'

const props = defineProps({ projectId: Number })

const matrix = ref(null)
const matrixLoading = ref(false)

const runs = ref([])
const runsLoading = ref(false)
const runDetail = ref(null)
const runDetailLoading = ref(false)

const plans = ref([])
const plansLoading = ref(false)
const planNotes = reactive({})
const planBusyId = ref(null)
const planMessage = ref('')

const error = ref('')
const message = ref('')

const CONCLUSION_CATEGORY = {
  PASS: 'VERIFIED',
  PASS_WITH_RISK: 'CONDITIONAL',
  BLOCKED: 'FAILED',
  UNVERIFIED: 'UNVERIFIED',
  UNKNOWN: 'UNVERIFIED'
}

const CATEGORY_COLOR = {
  VERIFIED: 'var(--pass)',
  CONDITIONAL: 'var(--warn)',
  FAILED: 'var(--fail)',
  UNVERIFIED: '#64748b'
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

function categoryStyle(conclusion) {
  const category = categoryOf(conclusion)
  return { background: CATEGORY_COLOR[category] || '#64748b' }
}

function categoryText(conclusion) {
  const category = categoryOf(conclusion)
  return `${category} · ${CATEGORY_LABEL[category]}`
}

function countText(counts) {
  const data = counts || {}
  return `PASS ${data.PASS || 0} / FAIL ${data.FAIL || 0} / RISK ${data.RISK || 0} / UNVERIFIED ${
    data.UNVERIFIED || 0
  } / N/A ${data.NOT_APPLICABLE || 0}`
}

const planByRun = computed(() => {
  const map = {}
  for (const plan of plans.value) {
    map[plan.run_id] = plan
  }
  return map
})

function matrixBackend(entry) {
  return entry.backend || '—'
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

async function loadMatrix() {
  matrixLoading.value = true
  try {
    matrix.value = await api.compatibilityMatrix(props.projectId)
  } catch (e) {
    handleError(e)
  } finally {
    matrixLoading.value = false
  }
}

async function loadRuns() {
  runsLoading.value = true
  try {
    const data = await api.compatRuns(props.projectId)
    runs.value = data.items || data || []
  } catch (e) {
    handleError(e)
  } finally {
    runsLoading.value = false
  }
}

async function loadPlans() {
  plansLoading.value = true
  try {
    const data = await api.plans(props.projectId)
    plans.value = data.items || data || []
  } catch (e) {
    handleError(e)
  } finally {
    plansLoading.value = false
  }
}

async function loadAll() {
  error.value = ''
  message.value = ''
  await Promise.all([loadMatrix(), loadRuns(), loadPlans()])
}

async function openRun(row) {
  error.value = ''
  runDetailLoading.value = true
  runDetail.value = null
  try {
    runDetail.value = await api.compatRun(props.projectId, row.id)
  } catch (e) {
    handleError(e)
  } finally {
    runDetailLoading.value = false
  }
}

async function confirmPlan(plan) {
  error.value = ''
  planMessage.value = ''
  planBusyId.value = plan.id
  try {
    const note = planNotes[plan.id] || ''
    const data = await api.confirmPlan(props.projectId, plan.id, note)
    planMessage.value = `计划 #${data.id} 已确认为 ${data.state}`
    await loadPlans()
    await loadMatrix()
  } catch (e) {
    planMessage.value = `确认计划 #${plan.id} 失败：${describeError(e)}`
  } finally {
    planBusyId.value = null
  }
}

onMounted(loadAll)
</script>

<template>
  <div>
    <PageHeader title="兼容性矩阵" description="按软件制品与实际环境查看预检、执行和验收证据。">
      <template #actions><button @click="loadAll">刷新</button></template>
    </PageHeader>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="message" class="muted">{{ message }}</p>

    <div class="card">
      <h3>矩阵</h3>
      <p class="muted">
        状态含义：已验证（VERIFIED）、条件通过（CONDITIONAL）、失败（FAILED）、未验证（UNVERIFIED）。
        按制品、环境和实际后端查看预检与验收结果。
      </p>
      <div style="overflow-x: auto">
        <table>
          <tr>
            <th>运行</th><th>产品版本</th><th>制品</th><th>制品架构</th><th>环境</th>
            <th>目标架构</th><th>预检</th><th>最新报告</th><th>计数</th><th>后端</th><th>时间</th><th>操作</th>
          </tr>
          <tr v-for="entry in (matrix || {}).entries || []" :key="entry.compatibility_run_id">
            <td>#{{ entry.compatibility_run_id }}</td>
            <td>{{ entry.product_version_id }}</td>
            <td :title="entry.artifact_sha256">{{ entry.artifact || '未关联' }}</td>
            <td class="muted">{{ entry.artifact_arch || '—' }}</td>
            <td>{{ entry.environment || '—' }}</td>
            <td>{{ entry.target_arch || '—' }}</td>
            <td><span class="badge" :style="categoryStyle(entry.conclusion)">{{ entry.conclusion }}</span></td>
            <td><span class="badge" :class="entry.verdict">{{ entry.verdict }}</span>
              <small v-if="entry.report_id"> #{{ entry.report_id }}</small></td>
            <td class="muted">{{ countText(entry.counts) }}</td>
            <td>{{ matrixBackend(entry) }}</td>
            <td class="muted">{{ entry.created_at }}</td>
            <td><button @click="openRun({ id: entry.compatibility_run_id })">查看</button></td>
          </tr>
        </table>
      </div>
      <p v-if="matrixLoading" class="muted">加载中…</p>
      <p v-else-if="!((matrix || {}).entries || []).length" class="muted">暂无兼容性结论，请先执行兼容性分析</p>
      <p v-if="(matrix || {}).note" class="muted">{{ matrix.note }}</p>
    </div>

    <div class="card">
      <h3>运行历史</h3>
      <div style="overflow-x: auto">
        <table>
          <tr><th>ID</th><th>状态</th><th>结论</th><th>快照</th><th>产品版本</th><th>制品</th><th>引擎</th><th>创建时间</th><th>操作</th></tr>
          <tr v-for="run in runs" :key="run.id">
            <td>#{{ run.id }}</td>
            <td><span class="badge" :class="run.state">{{ run.state }}</span></td>
            <td>
              <span class="badge" :style="categoryStyle((run.summary || {}).conclusion)">
                {{ (run.summary || {}).conclusion || '—' }}
              </span>
            </td>
            <td>#{{ run.snapshot_id }}</td>
            <td>{{ run.product_version_id }}</td>
            <td>{{ run.artifact_id ? `#${run.artifact_id}` : '未关联' }}</td>
            <td class="muted">{{ run.engine_version }}</td>
            <td class="muted">{{ run.created_at }}</td>
            <td><button @click="openRun(run)">详情</button></td>
          </tr>
        </table>
      </div>
      <p v-if="runsLoading" class="muted">加载中…</p>
      <p v-else-if="!runs.length" class="muted">暂无兼容性运行记录</p>
    </div>

    <div v-if="runDetailLoading" class="card"><p class="muted">运行详情加载中…</p></div>
    <div v-else-if="runDetail" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>运行 #{{ runDetail.id }}</h3>
        <button @click="runDetail = null">关闭</button>
      </div>
      <p>
        结论
        <span class="badge" :style="categoryStyle((runDetail.summary || {}).conclusion)">
          {{ (runDetail.summary || {}).conclusion || '—' }}
        </span>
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

    <div class="card">
      <h3>复现计划</h3>
      <p class="muted">确认计划需填写确认说明；存在阻断项/偏离项时说明为必填，确认不代表阻断项消失。</p>
      <p v-if="planMessage" class="muted">{{ planMessage }}</p>
      <div style="overflow-x: auto">
        <table>
          <tr>
            <th>ID</th><th>运行</th><th>状态</th><th>路由</th><th>目标架构</th><th>目标 OS</th>
            <th>CPU 基线</th><th>阻断项</th><th>确认说明</th><th>操作</th>
          </tr>
          <tr v-for="plan in plans" :key="plan.id">
            <td>#{{ plan.id }}</td>
            <td>#{{ plan.run_id }}</td>
            <td><span class="badge" :class="plan.state === 'CONFIRMED' ? 'VERIFIED' : 'PENDING'">{{ plan.state }}</span></td>
            <td>{{ ((plan.plan || {}).route || '') }} <span class="muted">{{ ((plan.plan || {}).backend || '') }}</span></td>
            <td>{{ ((plan.plan || {}).target_arch || '—') }}</td>
            <td>{{ planTargetOs(plan) }}</td>
            <td class="muted">{{ planBaseline(plan) }}</td>
            <td class="muted" style="word-break: break-all; max-width: 220px">{{ planBlocking(plan) }}</td>
            <td class="muted">{{ plan.confirm_note || '—' }}</td>
            <td>
              <template v-if="plan.state !== 'CONFIRMED'">
                <input v-model="planNotes[plan.id]" placeholder="确认说明（必填）" style="width: 180px" />
                <button
                  class="primary"
                  style="margin-left: 6px"
                  :disabled="planBusyId === plan.id || !String(planNotes[plan.id] || '').trim()"
                  @click="confirmPlan(plan)"
                >
                  {{ planBusyId === plan.id ? '提交中…' : '确认计划' }}
                </button>
              </template>
              <span v-else class="muted">已确认 {{ plan.confirmed_at || '' }}</span>
            </td>
          </tr>
        </table>
      </div>
      <p v-if="plansLoading" class="muted">加载中…</p>
      <p v-else-if="!plans.length" class="muted">暂无复现计划</p>
      <p v-if="plans.length" class="muted">后端字段取自计划实际生成的路由后端；未生成计划时矩阵中显示为 “—”。</p>
    </div>
  </div>
</template>

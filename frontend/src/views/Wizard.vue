<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, waitJob } from '../api'

const props = defineProps({ projectId: Number })

const STEPS = [
  { key: 1, title: '选择客户快照' },
  { key: 2, title: '产品版本与制品' },
  { key: 3, title: '兼容性预检' },
  { key: 4, title: '复现计划' },
  { key: 5, title: '创建沙箱' },
  { key: 6, title: '执行部署' },
  { key: 7, title: '自动检查' },
  { key: 8, title: '人工验收' },
  { key: 9, title: '生成报告' }
]

const ACCEPTANCE_STATUSES = ['PASS', 'FAIL', 'BLOCKED', 'NOT_TESTED']
const KEY_FACT_KEYS = [
  'cpu.arch',
  'os.id',
  'os.version_id',
  'os.kernel_release',
  'lib.glibc',
  'container.docker.version',
  'os.cgroup_mode'
]

const activeStep = ref(1)
const loading = ref(false)
const busy = ref('')
const error = ref('')
const notice = ref('')
const job = ref(null)

const snapshots = ref([])
const products = ref([])
const versions = ref([])
const artifacts = ref([])
const recipes = ref([])
const contracts = ref([])
const templates = ref([])
const images = ref([])

const sel = ref({
  snapshotId: '',
  productId: '',
  versionId: '',
  artifactId: '',
  recipeId: '',
  contractId: '',
  templateId: '',
  sandboxName: '',
  ttlHours: 4
})

const snapshotDetail = ref(null)
const compatRun = ref(null)
const plan = ref(null)
const confirmNote = ref('')
const sandbox = ref(null)
const deployRun = ref(null)
const reportInfo = ref(null)
const diagnosticOk = ref(false)
const me = ref(null)

const acceptanceList = ref([])
const acceptanceForm = ref({ item: '', status: 'PASS', note: '' })

const publishedContracts = computed(() => contracts.value.filter((c) => c.state === 'published'))
const factRows = computed(() => {
  const facts = (snapshotDetail.value && snapshotDetail.value.facts) || []
  const byKey = {}
  for (const fact of facts) byKey[fact.fact_key] = fact
  return KEY_FACT_KEYS.map((key) => ({ key, fact: byKey[key] || null }))
})
const versionArtifacts = computed(() =>
  artifacts.value.filter((a) => !a.product_version_id || a.product_version_id === Number(sel.value.versionId))
)
const selectedTemplate = computed(
  () => templates.value.find((t) => t.id === Number(sel.value.templateId)) || null
)
const templateImage = computed(() => {
  if (!selectedTemplate.value) return null
  return images.value.find((i) => i.id === selectedTemplate.value.os_image_id) || null
})
const repro = computed(() => (sandbox.value && sandbox.value.detail && sandbox.value.detail.reproduction) || null)
const latestCheckRun = computed(() => {
  if (!deployRun.value || !deployRun.value.check_runs || !deployRun.value.check_runs.length) return null
  return deployRun.value.check_runs[0]
})
const step2Ready = computed(
  () => Boolean(sel.value.versionId && sel.value.artifactId && sel.value.recipeId && sel.value.contractId)
)

function storeKey() {
  return `vvp_wizard_${props.projectId}`
}

function persist() {
  const payload = {
    sel: { ...sel.value },
    compatRunId: compatRun.value ? compatRun.value.id : null,
    planId: plan.value ? plan.value.id : null,
    sandboxId: sandbox.value ? sandbox.value.id : null,
    deployRunId: deployRun.value ? deployRun.value.id : null,
    reportId: reportInfo.value ? reportInfo.value.report_id : null,
    activeStep: activeStep.value
  }
  sessionStorage.setItem(storeKey(), JSON.stringify(payload))
}

function factValue(snapshot, key) {
  const item = snapshot && snapshot.summary && snapshot.summary.key_facts ? snapshot.summary.key_facts[key] : null
  return item && item.value !== undefined && item.value !== null ? item.value : ''
}

function jobErrorText(target) {
  if (!target || !target.error) return ''
  return typeof target.error === 'string' ? target.error : JSON.stringify(target.error)
}

function jobFailed(target) {
  return Boolean(target && ['FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'].includes(target.status))
}

function stepDone(key) {
  if (key === 1) return Boolean(sel.value.snapshotId)
  if (key === 2) return step2Ready.value
  if (key === 3) return Boolean(compatRun.value)
  if (key === 4) return Boolean(plan.value && plan.value.state === 'CONFIRMED')
  if (key === 5) return Boolean(sandbox.value)
  if (key === 6) return Boolean(deployRun.value)
  if (key === 7) return Boolean(latestCheckRun.value)
  if (key === 8) return acceptanceList.value.length > 0
  if (key === 9) return Boolean(reportInfo.value)
  return false
}

function go(key) {
  activeStep.value = key
  persist()
}

async function loadLists() {
  loading.value = true
  error.value = ''
  try {
    const snap = await api.snapshots(props.projectId)
    snapshots.value = snap.items || snap
    products.value = await api.products(props.projectId)
    const arts = await api.artifacts(props.projectId)
    artifacts.value = arts.items || arts
    templates.value = await api.templates(props.projectId)
    images.value = await api.images(props.projectId)
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

async function openSnapshot() {
  error.value = ''
  notice.value = ''
  if (!sel.value.snapshotId) return
  try {
    snapshotDetail.value = await api.snapshot(props.projectId, Number(sel.value.snapshotId))
    notice.value = `已加载快照 #${snapshotDetail.value.id}`
    persist()
  } catch (e) {
    error.value = e.message
  }
}

async function onProductChange() {
  versions.value = []
  recipes.value = []
  contracts.value = []
  sel.value.versionId = ''
  sel.value.artifactId = ''
  sel.value.recipeId = ''
  sel.value.contractId = ''
  compatRun.value = null
  plan.value = null
  if (!sel.value.productId) return persist()
  try {
    const product = await api.product(props.projectId, Number(sel.value.productId))
    versions.value = product.versions || []
  } catch (e) {
    error.value = e.message
  }
  persist()
}

async function onVersionChange() {
  recipes.value = []
  contracts.value = []
  sel.value.recipeId = ''
  sel.value.contractId = ''
  compatRun.value = null
  plan.value = null
  if (!sel.value.versionId) return persist()
  try {
    const versionId = Number(sel.value.versionId)
    contracts.value = await api.contracts(props.projectId, versionId)
    recipes.value = await api.recipes(props.projectId, versionId)
    const published = contracts.value.find((c) => c.state === 'published')
    if (published) sel.value.contractId = published.id
  } catch (e) {
    error.value = e.message
  }
  persist()
}

async function runCompatibility() {
  error.value = ''
  notice.value = ''
  if (!sel.value.snapshotId || !sel.value.versionId || !sel.value.contractId) {
    error.value = '请先选择客户快照、产品版本与已发布契约'
    return
  }
  busy.value = '正在执行静态兼容性预检…'
  try {
    const body = {
      snapshot_id: Number(sel.value.snapshotId),
      contract_version_id: Number(sel.value.contractId),
      product_version_id: Number(sel.value.versionId)
    }
    if (sel.value.artifactId) body.artifact_id = Number(sel.value.artifactId)
    const data = await api.createCompatRun(props.projectId, body)
    if (data.job_id) {
      job.value = await waitJob(data.job_id, { intervalMs: 1500 })
      if (jobFailed(job.value)) {
        error.value = `兼容性分析任务失败：${jobErrorText(job.value) || job.value.status}`
        return
      }
    }
    compatRun.value = data.id ? await api.compatRun(props.projectId, data.id) : data
    plan.value = null
    notice.value = `兼容性分析 #${compatRun.value.id} 完成，结论 ${compatRun.value.summary.conclusion}`
    persist()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function makePlan() {
  error.value = ''
  notice.value = ''
  if (!compatRun.value) {
    error.value = '请先执行兼容性预检'
    return
  }
  if (compatRun.value.summary.conclusion === 'BLOCKED') {
    error.value = '存在 BLOCKER 硬性不满足项，不能生成目标环境复现计划；请另建诊断/整改任务'
    return
  }
  busy.value = '正在生成复现计划…'
  try {
    plan.value = await api.createPlan(props.projectId, { run_id: compatRun.value.id })
    confirmNote.value = ''
    notice.value = `复现计划 #${plan.value.id} 已生成，路由 ${plan.value.route}`
    persist()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function confirmPlan() {
  error.value = ''
  notice.value = ''
  if (!plan.value) return
  const blocking = (plan.value.plan && plan.value.plan.blocking_reasons) || []
  if (blocking.length && !confirmNote.value.trim()) {
    error.value = '计划存在阻断项/偏离项，确认时必须填写确认说明'
    return
  }
  busy.value = '正在确认复现计划…'
  try {
    plan.value = await api.confirmPlan(props.projectId, plan.value.id, confirmNote.value)
    notice.value = `计划 #${plan.value.id} 已确认（${plan.value.confirmed_at}）`
    persist()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function createSandbox() {
  error.value = ''
  notice.value = ''
  if (!plan.value || plan.value.state !== 'CONFIRMED') {
    error.value = '复现计划尚未确认，不能创建沙箱'
    return
  }
  if (!sel.value.templateId) {
    error.value = '请选择沙箱环境模板'
    return
  }
  if (templateImage.value && !templateImage.value.verified) {
    error.value = `镜像 ${templateImage.value.name} 尚未在本平台实测验证，禁止用于沙箱`
    return
  }
  busy.value = '正在创建沙箱（预留 → 创建域 → 等待 SSH → Guest 采集）…'
  try {
    const body = {
      name: sel.value.sandboxName || `wizard-plan${plan.value.id}-${Date.now()}`,
      template_id: Number(sel.value.templateId),
      plan_id: plan.value.id,
      ttl_hours: Number(sel.value.ttlHours) || 4
    }
    const data = await api.createSandbox(props.projectId, body)
    job.value = await waitJob(data.job_id, { timeoutMs: 1800000, intervalMs: 3000 })
    sandbox.value = await api.sandbox(props.projectId, data.sandbox.id)
    persist()
    if (jobFailed(job.value)) {
      error.value = `沙箱创建任务失败：${jobErrorText(job.value) || job.value.status}`
    } else {
      notice.value = `沙箱 #${sandbox.value.id} 创建完成，复现门禁 ${sandbox.value.repro_status}`
    }
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function createDeployment() {
  error.value = ''
  notice.value = ''
  if (!sandbox.value || sandbox.value.state !== 'RUNNING') {
    error.value = '沙箱未运行，不能部署'
    return
  }
  if (!step2Ready.value) {
    error.value = '缺少制品或部署配方，无法部署'
    return
  }
  const gate = sandbox.value.repro_status
  if (gate !== 'VERIFIED' && !diagnosticOk.value) {
    error.value = `复现门禁为 ${gate}，如需继续请勾选“以诊断模式执行”`
    return
  }
  busy.value = '正在执行部署（步骤在 Guest 内真实执行）…'
  try {
    const body = {
      sandbox_id: sandbox.value.id,
      artifact_id: Number(sel.value.artifactId),
      recipe_id: Number(sel.value.recipeId),
      plan_id: plan.value ? plan.value.id : undefined,
      contract_version_id: sel.value.contractId ? Number(sel.value.contractId) : undefined,
      diagnostic_mode: gate !== 'VERIFIED'
    }
    const data = await api.createDeployment(props.projectId, body)
    job.value = await waitJob(data.job_id, { timeoutMs: 3600000, intervalMs: 3000 })
    deployRun.value = await api.deploymentRun(props.projectId, data.deployment_run.id)
    acceptanceList.value = deployRun.value.acceptance || []
    persist()
    if (jobFailed(job.value)) {
      const failedStep = (deployRun.value.result && deployRun.value.result.failed_step) || ''
      error.value = `部署任务失败：${jobErrorText(job.value) || job.value.status}${failedStep ? ` · 失败步骤 ${failedStep}` : ''}`
    } else {
      notice.value = `部署运行 #${deployRun.value.id} 结束，状态 ${deployRun.value.state}`
    }
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function reloadDeployRun() {
  if (!deployRun.value) return
  deployRun.value = await api.deploymentRun(props.projectId, deployRun.value.id)
  acceptanceList.value = deployRun.value.acceptance || []
  persist()
}

async function rerunChecks() {
  error.value = ''
  notice.value = ''
  if (!deployRun.value) return
  busy.value = '正在重新执行自动检查…'
  try {
    const data = await api.rerunChecks(props.projectId, deployRun.value.id)
    if (data.job_id) {
      job.value = await waitJob(data.job_id, { timeoutMs: 1800000, intervalMs: 2000 })
      if (jobFailed(job.value)) {
        error.value = `检查任务失败：${jobErrorText(job.value) || job.value.status}`
      }
    }
    await reloadDeployRun()
    notice.value = '自动检查结果已刷新'
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function loadMe() {
  try {
    me.value = await api.me()
  } catch (e) {
    me.value = null
  }
}

async function submitAcceptance() {
  error.value = ''
  notice.value = ''
  if (!deployRun.value) {
    error.value = '尚未产生部署运行，无法提交人工验收'
    return
  }
  if (!acceptanceForm.value.item.trim()) {
    error.value = '请填写检查项名称'
    return
  }
  busy.value = '正在提交人工验收…'
  try {
    await api.submitAcceptance(props.projectId, deployRun.value.id, {
      items: [
        {
          item: acceptanceForm.value.item.trim(),
          status: acceptanceForm.value.status,
          note: acceptanceForm.value.note
        }
      ]
    })
    acceptanceForm.value = { item: '', status: 'PASS', note: '' }
    await reloadDeployRun()
    notice.value = '人工验收已提交'
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function makeReport() {
  error.value = ''
  notice.value = ''
  if (!deployRun.value) {
    error.value = '尚未产生部署运行，无法生成报告'
    return
  }
  busy.value = '正在生成报告…'
  try {
    reportInfo.value = await api.createReport(props.projectId, deployRun.value.id)
    persist()
    notice.value = `报告 v${reportInfo.value.version} 已生成，结论 ${reportInfo.value.verdict}`
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

function reportUrl(id) {
  const token = localStorage.getItem('vvp_token') || ''
  return `${api.reportDownloadUrl(props.projectId, id)}?token=${encodeURIComponent(token)}`
}

function openReport() {
  if (!reportInfo.value) return
  window.open(reportUrl(reportInfo.value.report_id), '_blank')
}

const REPRO_HINT = {
  VERIFIED: '关键事实一致，可用于正式部署验证；自动检查与人工验收仍需完成',
  DEGRADED: '存在受控/非关键差异，必须人工确认影响，不得宣称与目标环境完全一致',
  BLOCKED: '存在关键 EXACT 差异，禁止在该环境宣称合格；仅可做诊断',
  UNVERIFIED: '至少一侧未实测成功或未绑定目标快照，结论未验证'
}

async function restore() {
  const raw = sessionStorage.getItem(storeKey())
  if (!raw) return
  let saved = null
  try {
    saved = JSON.parse(raw)
  } catch (e) {
    sessionStorage.removeItem(storeKey())
    return
  }
  if (saved && saved.sel) Object.assign(sel.value, saved.sel)
  try {
    if (sel.value.productId) {
      const product = await api.product(props.projectId, Number(sel.value.productId))
      versions.value = product.versions || []
    }
    if (sel.value.versionId) {
      contracts.value = await api.contracts(props.projectId, Number(sel.value.versionId))
      recipes.value = await api.recipes(props.projectId, Number(sel.value.versionId))
    }
    if (sel.value.snapshotId) {
      snapshotDetail.value = await api.snapshot(props.projectId, Number(sel.value.snapshotId))
    }
    if (saved.compatRunId) compatRun.value = await api.compatRun(props.projectId, saved.compatRunId)
    if (saved.planId) plan.value = await api.plan(props.projectId, saved.planId)
    if (saved.sandboxId) sandbox.value = await api.sandbox(props.projectId, saved.sandboxId)
    if (saved.deployRunId) {
      deployRun.value = await api.deploymentRun(props.projectId, saved.deployRunId)
      acceptanceList.value = deployRun.value.acceptance || []
    }
    if (saved.reportId) {
      const report = await api.report(props.projectId, saved.reportId)
      reportInfo.value = {
        report_id: report.id,
        version: report.version,
        verdict: report.verdict,
        path: '',
        sha256: report.sha256
      }
    }
    if (saved.activeStep) activeStep.value = saved.activeStep
    notice.value = '已根据上次记录的 ID 重新查询并恢复向导进度'
  } catch (e) {
    sessionStorage.removeItem(storeKey())
    error.value = `恢复向导进度失败：${e.message}`
  }
}

onMounted(async () => {
  await loadLists()
  await loadMe()
  if (props.projectId) await restore()
})
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>验证向导</h2>
      <button :disabled="loading || !!busy" @click="loadLists">刷新列表</button>
    </div>
    <p v-if="error" style="color: var(--fail)">错误：{{ error }}</p>
    <p v-if="notice" class="muted">{{ notice }}</p>
    <p v-if="busy" class="muted">{{ busy }}</p>

    <div v-if="job" class="card" style="padding: 10px 16px">
      <div class="row">
        <span class="muted">任务 #{{ job.id }} · {{ job.type }}</span>
        <span class="badge" :class="job.status">{{ job.status }}</span>
        <span class="muted" v-if="job.stage">{{ job.stage }}</span>
        <span class="muted" v-if="job.progress !== undefined && job.progress !== null">{{ job.progress }}%</span>
        <span class="muted" v-if="job.attempts">尝试 {{ job.attempts }}/{{ job.max_attempts }}</span>
      </div>
      <pre v-if="jobErrorText(job)" style="color: #fca5a5">{{ jobErrorText(job) }}</pre>
    </div>

    <div class="card">
      <div class="row">
        <button
          v-for="s in STEPS"
          :key="s.key"
          :class="{ primary: activeStep === s.key }"
          @click="go(s.key)"
        >
          {{ s.key }}. {{ s.title }}<span v-if="stepDone(s.key)" style="color: #15803d"> ✓</span>
        </button>
      </div>
      <p class="muted" style="margin-bottom: 0">步骤可随时回退查看；关键 ID 会记录在浏览器会话中，刷新后按 ID 重新查询恢复。</p>
    </div>

    <div v-if="loading" class="card"><p class="muted">加载中…</p></div>

    <div v-if="activeStep === 1" class="card">
      <h3>1. 选择客户环境快照</h3>
      <p class="muted">快照来自真实采集报告导入，兼容性预检与复现计划都基于该快照的目标事实。</p>
      <div class="row">
        <select v-model.number="sel.snapshotId" style="min-width: 420px">
          <option value="">请选择快照</option>
          <option v-for="s in snapshots" :key="s.id" :value="s.id">
            #{{ s.id }} · {{ s.anonymous_host_alias }} · {{ factValue(s, 'os.id') }} {{ factValue(s, 'os.version_id') }} · {{ factValue(s, 'cpu.arch') }} · {{ s.collected_at }}
          </option>
        </select>
        <button :disabled="!sel.snapshotId" @click="openSnapshot">加载快照事实</button>
        <button :disabled="!snapshotDetail" @click="go(2)">下一步：产品与制品</button>
      </div>
      <p v-if="!snapshots.length" class="muted">暂无环境快照，请先在“客户环境”导入真实采集报告。</p>
      <div v-if="snapshotDetail">
        <h4>关键事实</h4>
        <div style="overflow-x: auto">
          <table>
            <tr><th>事实</th><th>状态</th><th>值</th></tr>
            <tr v-for="row in factRows" :key="row.key">
              <td>{{ row.key }}</td>
              <td>
                <span class="badge" :class="row.fact && row.fact.status === 'COLLECTED' ? 'VERIFIED' : 'DEGRADED'">
                  {{ row.fact ? row.fact.status : 'MISSING' }}
                </span>
              </td>
              <td>{{ row.fact && row.fact.value !== null && row.fact.value !== undefined ? row.fact.value : '未采集' }}</td>
            </tr>
          </table>
        </div>
      </div>
    </div>

    <div v-if="activeStep === 2" class="card">
      <h3>2. 选择产品版本、制品与部署模式</h3>
      <p class="muted">部署模式来自所选部署配方（docker / native）；兼容性预检要求该产品版本存在已发布契约。</p>
      <div class="row">
        <select v-model.number="sel.productId" style="min-width: 200px" @change="onProductChange">
          <option value="">选择产品</option>
          <option v-for="p in products" :key="p.id" :value="p.id">{{ p.name }}</option>
        </select>
        <select v-model.number="sel.versionId" style="min-width: 160px" :disabled="!versions.length" @change="onVersionChange">
          <option value="">选择版本</option>
          <option v-for="v in versions" :key="v.id" :value="v.id">{{ v.version }}</option>
        </select>
        <select v-model.number="sel.artifactId" style="min-width: 240px" :disabled="!sel.versionId">
          <option value="">选择制品</option>
          <option v-for="a in versionArtifacts" :key="a.id" :value="a.id">{{ a.name }} · {{ a.kind }} · {{ a.arch }}</option>
        </select>
        <select v-model.number="sel.recipeId" style="min-width: 220px" :disabled="!sel.versionId">
          <option value="">选择部署配方（部署模式）</option>
          <option v-for="r in recipes" :key="r.id" :value="r.id">{{ r.name }} · {{ r.mode }} · v{{ r.version }}</option>
        </select>
      </div>
      <div class="row" style="margin-top: 8px">
        <span class="muted">已发布契约</span>
        <select v-model.number="sel.contractId" style="min-width: 260px">
          <option value="">选择已发布契约</option>
          <option v-for="c in publishedContracts" :key="c.id" :value="c.id">契约 v{{ c.version }} · {{ (c.content_sha256 || '').slice(0, 12) }}</option>
        </select>
        <button :disabled="!step2Ready" @click="go(3)">下一步：兼容性预检</button>
      </div>
      <p v-if="sel.versionId && !publishedContracts.length" style="color: var(--warn)">
        该版本没有已发布契约，无法执行兼容性预检；请先在“产品与制品”创建并发布契约。
      </p>
      <p v-if="sel.versionId && !recipes.length" class="muted">该版本暂无部署配方，无法执行真实部署。</p>
    </div>

    <div v-if="activeStep === 3" class="card">
      <h3>3. 静态兼容性预检</h3>
      <p class="muted">预检基于客户快照事实与已发布契约规则，结论为 L1 静态预检，不等于部署通过。</p>
      <div class="row">
        <button class="primary" :disabled="!sel.snapshotId || !sel.versionId || !sel.contractId || !!busy" @click="runCompatibility">
          执行兼容性预检
        </button>
        <span class="muted" v-if="compatRun">分析 #{{ compatRun.id }} · 引擎 {{ compatRun.engine_version }} · {{ compatRun.created_at }}</span>
      </div>
      <div v-if="compatRun">
        <p style="margin-top: 12px">
          结论 <span class="badge" :class="compatRun.summary.conclusion">{{ compatRun.summary.conclusion }}</span>
          <span class="muted">共 {{ compatRun.summary.total }} 条规则</span>
        </p>
        <div class="grid">
          <div class="kpi" v-for="(count, key) in compatRun.summary.counts" :key="key">
            <span class="muted">{{ key }}</span><b>{{ count }}</b>
          </div>
        </div>
        <p v-if="(compatRun.summary.blocker_failed || []).length" style="color: var(--fail)">
          阻断项：{{ compatRun.summary.blocker_failed.join(', ') }}
        </p>
        <p v-if="(compatRun.summary.blocker_unverified || []).length" style="color: var(--warn)">
          关键未验证项：{{ compatRun.summary.blocker_unverified.join(', ') }}
        </p>
        <p v-if="(compatRun.summary.warnings_failed || []).length" style="color: var(--warn)">
          告警失败项：{{ compatRun.summary.warnings_failed.join(', ') }}
        </p>
        <p class="muted">
          验证路由：
          <template v-if="compatRun.summary.conclusion === 'BLOCKED'">静态预检阻断，禁止进入目标环境复现与部署，只能另建诊断/整改任务</template>
          <template v-else-if="compatRun.summary.conclusion === 'UNVERIFIED'">关键项未验证，需人工复核后才能生成复现计划</template>
          <template v-else>可生成复现计划，具体 L2/L3/L4 路由由执行节点真实能力计算</template>
        </p>
        <div style="overflow-x: auto">
          <table>
            <tr><th>规则</th><th>结论</th><th>严重度</th><th>期望</th><th>实测</th><th>判定器</th><th>原因</th><th>整改建议</th></tr>
            <tr v-for="item in compatRun.items" :key="item.rule_id">
              <td>{{ item.rule_id }}<br /><span class="muted">{{ item.title }}</span></td>
              <td><span class="badge" :class="item.result">{{ item.result }}</span></td>
              <td>{{ item.severity }}</td>
              <td class="muted">{{ item.expected }}</td>
              <td class="muted">{{ item.actual }}</td>
              <td class="muted">{{ item.comparator }}</td>
              <td class="muted">{{ item.reason }}</td>
              <td class="muted">{{ item.remediation }}</td>
            </tr>
          </table>
        </div>
        <div class="row" style="margin-top: 12px">
          <button :disabled="compatRun.summary.conclusion === 'BLOCKED'" @click="go(4)">下一步：生成复现计划</button>
        </div>
      </div>
      <p v-else class="muted">尚未执行预检。</p>
    </div>

    <div v-if="activeStep === 4" class="card">
      <h3>4. 复现计划与确认</h3>
      <div class="row">
        <button class="primary" :disabled="!compatRun || !!busy" @click="makePlan">生成复现计划</button>
        <span class="muted" v-if="plan">计划 #{{ plan.id }} · 状态 {{ plan.state }} · 路由 {{ plan.route }}</span>
      </div>
      <div v-if="plan">
        <h4>目标环境差异</h4>
        <div style="overflow-x: auto">
          <table>
            <tr><th>项</th><th>目标</th><th>说明</th></tr>
            <tr><td>验证路由</td><td>{{ plan.route }}</td><td class="muted">{{ (plan.plan || {}).route_reason }}</td></tr>
            <tr><td>虚拟化后端</td><td>{{ (plan.plan || {}).backend || '未确定' }}</td><td class="muted">同架构优先 KVM，跨架构仅能 TCG 功能验证</td></tr>
            <tr><td>目标架构</td><td>{{ (plan.plan || {}).target_arch }}</td><td class="muted">来自客户快照 cpu.arch 实测</td></tr>
            <tr>
              <td>目标操作系统</td>
              <td>{{ (((plan.plan || {}).target_os || {}).id) }} {{ (((plan.plan || {}).target_os || {}).version_id) }}</td>
              <td class="muted">来自客户快照 os.id / os.version_id</td>
            </tr>
            <tr>
              <td>系统镜像</td>
              <td>{{ ((plan.plan || {}).image || {}).name || '无可用镜像' }}</td>
              <td class="muted">
                <template v-if="(plan.plan || {}).image">
                  架构 {{ ((plan.plan || {}).image).arch }} · 已实测验证 {{ ((plan.plan || {}).image).verified ? '是' : '否' }} ·
                  节点已登记 {{ ((plan.plan || {}).image).registered_on_node === null ? '未上报' : (((plan.plan || {}).image).registered_on_node ? '是' : '否') }}
                </template>
              </td>
            </tr>
            <tr>
              <td>CPU 基线</td>
              <td>{{ (((plan.plan || {}).cpu || {}).baseline_required) || '未识别' }} → {{ (((plan.plan || {}).cpu || {}).baseline_selected) || '未选择' }}</td>
              <td class="muted">{{ (((plan.plan || {}).cpu || {}).baseline_reason) }}（exact={{ (((plan.plan || {}).cpu || {}).baseline_exact) }}）</td>
            </tr>
            <tr>
              <td>资源容量</td>
              <td>在线节点 {{ (((plan.plan || {}).capacity || {}).online_nodes) }} · 最大域数 {{ (((plan.plan || {}).capacity || {}).max_domains) }}</td>
              <td class="muted">节点能力同步时间 {{ (((plan.plan || {}).capacity || {}).capabilities_synced_at) || '未同步' }}</td>
            </tr>
          </table>
        </div>

        <h4>偏离项</h4>
        <div v-if="((plan.plan || {}).deviations || []).length" style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>等级</th><th>说明</th></tr>
            <tr v-for="(d, idx) in (plan.plan || {}).deviations" :key="idx">
              <td>{{ d.id }}</td>
              <td><span class="badge" :class="d.severity === 'blocker' ? 'BLOCKED' : 'DEGRADED'">{{ d.severity }}</span></td>
              <td class="muted">{{ d.message }}</td>
            </tr>
          </table>
        </div>
        <p v-else class="muted">无偏离项</p>

        <h4>阻断原因</h4>
        <p v-if="((plan.plan || {}).blocking_reasons || []).length" style="color: var(--fail)">
          {{ ((plan.plan || {}).blocking_reasons || []).join(', ') }}
        </p>
        <p v-else class="muted">无阻断原因</p>

        <h4>不可复现/待确认项</h4>
        <div style="overflow-x: auto">
          <table>
            <tr><th>规则</th><th>结论</th><th>保真度</th><th>目标值</th><th>实际值</th><th>不可复现说明</th></tr>
            <tr v-for="item in plan.items" :key="item.rule_id">
              <td>{{ item.rule_id }}<br /><span class="muted">{{ item.title }}</span></td>
              <td><span class="badge" :class="item.result">{{ item.result }}</span></td>
              <td>{{ item.fidelity }}</td>
              <td class="muted">{{ item.target_value }}</td>
              <td class="muted">{{ item.actual }}</td>
              <td class="muted">{{ item.not_reproducible || '—' }}</td>
            </tr>
          </table>
        </div>

        <h4>确认计划</h4>
        <div v-if="plan.state !== 'CONFIRMED'">
          <p class="muted">存在阻断项/偏离项时，确认说明为必填（说明为何仍继续以及后续处理）。</p>
          <div class="row">
            <input v-model="confirmNote" placeholder="确认说明" style="flex: 1; min-width: 320px" />
            <button class="primary" :disabled="!!busy" @click="confirmPlan">确认计划</button>
          </div>
        </div>
        <div v-else>
          <p>已确认 · {{ plan.confirmed_at }}</p>
          <p class="muted">确认说明：{{ plan.confirm_note || '（未填写）' }}</p>
          <button @click="go(5)">下一步：创建沙箱</button>
        </div>
      </div>
      <p v-else class="muted">尚未生成复现计划。</p>
    </div>

    <div v-if="activeStep === 5" class="card">
      <h3>5. 创建沙箱并查看复现门禁</h3>
      <p class="muted">沙箱创建会绑定已确认的复现计划，并在 Guest 内运行同一采集器做实测对比。</p>
      <div class="row">
        <select v-model.number="sel.templateId" style="min-width: 320px">
          <option value="">选择环境模板</option>
          <option v-for="t in templates" :key="t.id" :value="t.id">{{ t.name }} · {{ t.backend }} · {{ t.vcpu }}c/{{ t.memory_mb }}MiB/{{ t.disk_gb }}GiB · {{ t.cpu_model || '自动基线' }}</option>
        </select>
        <input v-model="sel.sandboxName" placeholder="沙箱名称（可选）" />
        <input v-model.number="sel.ttlHours" type="number" min="1" max="720" style="width: 90px" />
        <span class="muted">TTL（小时）</span>
        <button class="primary" :disabled="!!busy || !plan || plan.state !== 'CONFIRMED'" @click="createSandbox">创建沙箱</button>
      </div>
      <p v-if="templateImage && !templateImage.verified" style="color: var(--fail)">
        该模板镜像 {{ templateImage.name }} 尚未实测验证，后端会拒绝创建；请先在“系统管理 → 系统镜像”完成实机验证。
      </p>
      <div v-if="sandbox">
        <p style="margin-top: 12px">
          沙箱 #{{ sandbox.id }} · 状态 <span class="badge" :class="sandbox.state">{{ sandbox.state }}</span>
          · 复现门禁 <span class="badge" :class="sandbox.repro_status">{{ sandbox.repro_status }}</span>
          · 后端 {{ sandbox.backend }} · SSH relay {{ sandbox.ssh_port }}
        </p>
        <p class="muted">{{ REPRO_HINT[sandbox.repro_status] }}</p>
        <div v-if="repro">
          <p class="muted" v-if="repro.reason">{{ repro.reason }}</p>
          <div class="row">
            <span class="badge BLOCKED" v-if="(repro.blocked_facts || []).length">阻断事实：{{ (repro.blocked_facts || []).join(', ') }}</span>
            <span class="badge DEGRADED" v-if="(repro.degraded_facts || []).length">差异事实：{{ (repro.degraded_facts || []).join(', ') }}</span>
            <span class="badge INCOMPLETE" v-if="(repro.unverified_facts || []).length">未验证事实：{{ (repro.unverified_facts || []).join(', ') }}</span>
          </div>
          <div v-if="(repro.differences || []).length" style="overflow-x: auto; margin-top: 8px">
            <table>
              <tr><th>事实</th><th>保真度</th><th>目标</th><th>Guest</th><th>结论</th><th>原因</th></tr>
              <tr v-for="(d, idx) in repro.differences" :key="idx">
                <td>{{ d.fact_key }}</td>
                <td>{{ d.fidelity }}</td>
                <td class="muted">{{ d.target }} <span class="muted">({{ d.target_status }})</span></td>
                <td class="muted">{{ d.guest }} <span class="muted">({{ d.guest_status }})</span></td>
                <td><span class="badge" :class="d.status === 'DIFFERENT' ? 'FAIL' : d.status">{{ d.status }}</span></td>
                <td class="muted">{{ d.reason }}</td>
              </tr>
            </table>
          </div>
        </div>
        <button :disabled="sandbox.state !== 'RUNNING'" style="margin-top: 8px" @click="go(6)">下一步：执行部署</button>
      </div>
      <p v-else class="muted">尚未创建沙箱。</p>
    </div>

    <div v-if="activeStep === 6" class="card">
      <h3>6. 执行部署</h3>
      <p class="muted">部署在沙箱 Guest 内按配方步骤真实执行；失败时保留失败步骤与错误原文。</p>
      <div class="row">
        <span v-if="sandbox">沙箱 #{{ sandbox.id }} · {{ sandbox.state }} · 门禁 {{ sandbox.repro_status }}</span>
        <label class="row" v-if="sandbox && sandbox.repro_status !== 'VERIFIED'">
          <input v-model="diagnosticOk" type="checkbox" />
          <span class="muted">我确认以诊断模式执行（该结论不可作为目标环境合格依据）</span>
        </label>
        <button class="primary" :disabled="!!busy || !sandbox || sandbox.state !== 'RUNNING'" @click="createDeployment">执行部署</button>
      </div>
      <div v-if="deployRun">
        <p style="margin-top: 12px">
          部署运行 #{{ deployRun.id }} · 模式 {{ deployRun.mode }} · 状态 <span class="badge" :class="deployRun.state">{{ deployRun.state }}</span>
          · 漂移 <span class="badge" :class="(deployRun.drift || {}).status">{{ (deployRun.drift || {}).status }}</span>
        </p>
        <p v-if="deployRun.result && deployRun.result.diagnostic_mode" style="color: var(--warn)">本次为诊断模式运行</p>
        <div v-if="deployRun.result && deployRun.result.failed_step" class="card" style="border-color: #fca5a5">
          <p style="color: var(--fail)">失败步骤：{{ deployRun.result.failed_step }}</p>
          <pre>{{ deployRun.result.error }}</pre>
        </div>
        <div style="overflow-x: auto">
          <table>
            <tr><th>#</th><th>步骤</th><th>状态</th><th>退出码</th><th>耗时</th><th>命令</th></tr>
            <tr v-for="s in deployRun.steps" :key="s.seq">
              <td>{{ s.seq }}</td>
              <td>{{ s.name }}</td>
              <td><span class="badge" :class="s.status">{{ s.status }}</span></td>
              <td>{{ s.exit_code }}</td>
              <td>{{ Math.round(s.duration_seconds || 0) }}s</td>
              <td class="muted">{{ (s.command || '').slice(0, 140) }}</td>
            </tr>
          </table>
        </div>
        <button style="margin-top: 8px" @click="go(7)">下一步：查看自动检查</button>
      </div>
      <p v-else class="muted">尚未执行部署。</p>
    </div>

    <div v-if="activeStep === 7" class="card">
      <h3>7. 自动检查结果</h3>
      <div class="row">
        <button :disabled="!!busy || !deployRun" @click="rerunChecks">重新执行检查</button>
        <span class="muted" v-if="latestCheckRun">最近一轮 {{ latestCheckRun.state }} · {{ latestCheckRun.started_at }}</span>
      </div>
      <div v-if="latestCheckRun">
        <div style="overflow-x: auto; margin-top: 8px">
          <table>
            <tr><th>检查项</th><th>结果</th><th>期望</th><th>实际</th><th>说明</th></tr>
            <tr v-for="(item, idx) in latestCheckRun.items" :key="idx">
              <td>{{ item.name }}</td>
              <td><span class="badge" :class="item.status">{{ item.status }}</span></td>
              <td class="muted">{{ item.expected }}</td>
              <td class="muted">{{ item.actual }}</td>
              <td class="muted">{{ (item.detail || '').slice(0, 200) }}</td>
            </tr>
          </table>
        </div>
        <p class="muted">自动检查通过仅代表脚本检查项通过，不代表业务验收完成。</p>
      </div>
      <p v-else class="muted">暂无自动检查记录（配方未定义 checks 或部署尚未结束）。</p>
      <div v-if="deployRun">
        <h4>漂移明细</h4>
        <pre v-if="deployRun.drift">{{ JSON.stringify(deployRun.drift, null, 2) }}</pre>
        <p v-else class="muted">无漂移记录</p>
        <button @click="go(8)">下一步：人工验收</button>
      </div>
    </div>

    <div v-if="activeStep === 8" class="card">
      <h3>8. 人工验收</h3>
      <p class="muted">自动检查通过不代表业务验收完成；这里记录人工实测结论，验收人取当前登录用户。</p>
      <div class="row">
        <input v-model="acceptanceForm.item" placeholder="检查项名称（如：核心业务登录）" style="min-width: 240px" />
        <select v-model="acceptanceForm.status">
          <option v-for="s in ACCEPTANCE_STATUSES" :key="s" :value="s">{{ s }}</option>
        </select>
        <input v-model="acceptanceForm.note" placeholder="备注（复现步骤/现象/证据）" style="flex: 1; min-width: 260px" />
        <button class="primary" :disabled="!!busy || !deployRun" @click="submitAcceptance">提交验收</button>
      </div>
      <p class="muted">验收人：{{ me ? me.username : '未获取到当前用户' }}（由后端按登录用户记录）</p>
      <div style="overflow-x: auto; margin-top: 8px">
        <table>
          <tr><th>检查项</th><th>结论</th><th>备注</th><th>验收人</th><th>时间</th></tr>
          <tr v-for="(a, idx) in acceptanceList" :key="idx">
            <td>{{ a.item }}</td>
            <td><span class="badge" :class="a.status">{{ a.status }}</span></td>
            <td class="muted">{{ a.note }}</td>
            <td>{{ a.reviewer }}</td>
            <td class="muted">{{ a.created_at }}</td>
          </tr>
        </table>
        <p v-if="!acceptanceList.length" class="muted">暂无人工验收记录</p>
      </div>
      <button style="margin-top: 8px" @click="go(9)">下一步：生成报告</button>
    </div>

    <div v-if="activeStep === 9" class="card">
      <h3>9. 生成报告</h3>
      <div class="row">
        <button class="primary" :disabled="!!busy || !deployRun" @click="makeReport">生成报告</button>
        <button v-if="reportInfo" @click="openReport">打开报告</button>
        <a v-if="reportInfo" :href="reportUrl(reportInfo.report_id)" target="_blank">下载链接</a>
      </div>
      <div v-if="reportInfo" style="margin-top: 8px">
        <p>报告 #{{ reportInfo.report_id }} · v{{ reportInfo.version }} · 结论 <span class="badge" :class="reportInfo.verdict">{{ reportInfo.verdict }}</span></p>
        <p class="muted">SHA-256：{{ reportInfo.sha256 }}</p>
        <p class="muted" v-if="reportInfo.path">存储路径：{{ reportInfo.path }}</p>
      </div>
      <p v-else class="muted">尚未生成报告。</p>
    </div>
  </div>
</template>

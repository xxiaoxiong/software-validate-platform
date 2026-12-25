<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowLeft, Download } from '@lucide/vue'
import { useAutoRefresh } from '../app/useAutoRefresh'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api, downloadReport } from '../api'
import { confirmAction } from '../app/confirm'
import { formatTime, relativeTime } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import Pagination from '../components/ui/Pagination.vue'
import DeploymentDrift from '../components/domain/DeploymentDrift.vue'

const props = defineProps({ projectId: Number })
const route = useRoute()
const router = useRouter()
const verdicts = ['PASS_IN_SCOPE', 'CONDITIONAL', 'FAILED', 'BLOCKED', 'INCOMPLETE', 'UNVERIFIED']
const verdictLabels = { PASS_IN_SCOPE: '范围内通过', CONDITIONAL: '有条件通过', FAILED: '执行失败', BLOCKED: '阻断',
  INCOMPLETE: '未完成', UNVERIFIED: '未验证' }
const fidelityLabels = { EXACT: '精确比对', EQUIVALENT: '允许等价', CONTROLLED: '受控差异', EXCLUDED: '不纳入校验' }
function idQuery(key) {
  const value = route.query[key]
  return typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value) && Number(value) <= 2147483647 ? value : ''
}
const selection = computed(() => Number(idQuery('report')) || null)
const page = computed(() => Number(idQuery('page')) || 1)
const sort = computed(() => route.query.sort === 'oldest' ? 'oldest' : '')
const filters = computed(() => ({
  customer_id: idQuery('customer_id'),
  product_id: idQuery('product_id'),
  version_id: idQuery('product_id') ? idQuery('version_id') : '',
  verdict: verdicts.includes(route.query.verdict) ? route.query.verdict : '',
  report_id: idQuery('report_id'),
  sort: sort.value,
}))
const pageSizes = [10, 20, 50, 100]
const pageSize = computed(() => pageSizes.includes(Number(route.query.size)) ? Number(route.query.size) : 20)
const listQuery = computed(() => ({
  ...Object.fromEntries(Object.entries(filters.value).filter(([, value]) => value)),
  ...(page.value > 1 ? { page: String(page.value) } : {}),
  ...(pageSize.value !== 20 ? { size: String(pageSize.value) } : {}),
}))
const rows = ref([])
const total = ref(0)
const current = ref(null)
const error = ref('')
const busy = ref(false)
const deletingReport = ref(false)
const downloading = ref(false)
const downloadError = ref('')
const reportNumber = ref('')
const numberError = ref('')
const copied = ref('')
const listSection = ref(null)
const reportSummary = ref(null)
const customers = ref([])
const products = ref([])
const versions = ref([])
const optionsError = ref('')
const versionsError = ref('')
const hasFilters = computed(() => !!(filters.value.report_id || filters.value.customer_id || filters.value.product_id
  || filters.value.verdict || filters.value.version_id))
const archivedChecks = computed(() => current.value?.content?.checks || [])
const checklistTitles = computed(() => new Map((current.value?.content?.checklist?.items || []).map(item => [item.id, item.title])))
const checkSummary = computed(() => {
  const counts = { passed: 0, failed: 0, skipped: 0, unknown: 0 }
  for (const { status } of archivedChecks.value) {
    if (status === 'PASS') counts.passed++
    else if (status === 'FAIL' || status === 'ERROR') counts.failed++
    else if (status === 'SKIP') counts.skipped++
    else counts.unknown++
  }
  return `通过 ${counts.passed} · 失败 ${counts.failed} · 跳过 ${counts.skipped} · 未知 ${counts.unknown}`
})
function valueText(value) {
  if (value == null || value === '') return '未记录'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
let listRequest
let pendingQuery
let productRequest = 0
let optionsRequest = 0
let returnToReport
let focusSummary = false

async function load() {
  listRequest?.abort()
  const request = new AbortController()
  listRequest = request
  const id = selection.value
  error.value = ''
  downloadError.value = ''
  copied.value = ''
  busy.value = true
  if (!id || current.value?.id !== Number(id)) current.value = null
  try {
    if (id) {
      const result = await api.report(props.projectId, id, request.signal)
      if (!request.signal.aborted) current.value = result
    } else {
      const data = await api.reports(props.projectId, page.value, { ...filters.value, page_size: pageSize.value }, request.signal)
      if (request.signal.aborted) return
      const lastPage = Math.max(1, Math.ceil(data.total / data.page_size))
      if (page.value > lastPage) {
        await changeListQuery({ page: lastPage > 1 ? String(lastPage) : undefined })
        return
      }
      rows.value = data.items
      total.value = data.total
    }
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure.message
  } finally {
    if (!request.signal.aborted) {
      busy.value = false
      await nextTick()
      if (!request.signal.aborted && !error.value) {
        if (id && focusSummary) {
          reportSummary.value?.focus()
          focusSummary = false
        } else if (!id && returnToReport) {
          if (document.activeElement === document.body) {
            const trigger = listSection.value?.querySelector(`[data-report-link="${returnToReport}"]`)
            ;(trigger || listSection.value)?.focus()
          }
          returnToReport = null
        }
      }
    }
  }
}

async function removeReport() {
  if (!current.value || deletingReport.value) return
  if (!await confirmAction(`删除归档报告「${current.value.title}」及其 HTML 文件？删除后不可恢复。`, {
    title: '删除报告', confirmLabel: '确认删除',
  })) return
  deletingReport.value = true
  error.value = ''
  try {
    await api.deleteReport(props.projectId, current.value.id)
    await router.replace({ name: 'reports', params: { projectId: props.projectId }, query: listQuery.value })
    await load()
  } catch (failure) {
    error.value = failure.message
  } finally {
    deletingReport.value = false
  }
}

async function download() {
  if (!current.value || downloading.value) return
  downloading.value = true
  downloadError.value = ''
  const project = props.projectId
  const { id, version } = current.value
  try {
    await downloadReport(project, id, version)
  } catch (failure) {
    if (project === props.projectId && id === selection.value) downloadError.value = failure.message
  } finally {
    downloading.value = false
  }
}

async function copyNumber(id) {
  try {
    await navigator.clipboard.writeText(String(id))
    copied.value = `已复制报告编号 #${id}`
  } catch {
    copied.value = '复制失败，请手动记录报告编号。'
  }
}

async function changeListQuery(patch) {
  const base = pendingQuery || listQuery.value
  const query = { ...base, ...patch }
  pendingQuery = query
  try {
    return await router.replace({ query })
  } finally {
    if (pendingQuery === query) pendingQuery = null
  }
}

function go(next) {
  router.push({ query: { ...listQuery.value, page: next > 1 ? String(next) : undefined } })
}

function selectFilter(name, value) {
  const query = { page: undefined, [name]: value || undefined }
  if (name === 'product_id') query.version_id = undefined
  changeListQuery(query)
}

function searchNumber() {
  const number = reportNumber.value.trim()
  if (number && (!/^[1-9]\d{0,9}$/.test(number) || Number(number) > 2147483647)) {
    numberError.value = '请输入 1 至 2147483647 之间的报告编号。'
    return
  }
  selectFilter('report_id', number)
}

function resetFilters() {
  reportNumber.value = ''
  numberError.value = ''
  return changeListQuery({ page: undefined, report_id: undefined, customer_id: undefined, product_id: undefined,
    version_id: undefined, verdict: undefined, sort: undefined })
}

async function loadOptions(projectId) {
  const request = ++optionsRequest
  customers.value = []
  products.value = []
  optionsError.value = ''
  try {
    const [customerRows, productRows] = await Promise.all([api.customers(projectId), api.products(projectId)])
    if (request === optionsRequest) {
      customers.value = customerRows
      products.value = productRows
    }
  } catch (failure) {
    if (request === optionsRequest) optionsError.value = failure.message
  }
}

async function loadVersions(projectId, productId) {
  const capture = ++productRequest
  versions.value = []
  versionsError.value = ''
  if (!productId) return
  try {
    const product = await api.product(projectId, Number(productId), { includeArtifacts: false })
    if (capture === productRequest) versions.value = product.versions || []
  } catch (failure) {
    if (capture === productRequest) versionsError.value = failure.message
  }
}

watch(() => props.projectId, project => {
  returnToReport = null
  focusSummary = false
  return loadOptions(project)
}, { immediate: true })
watch(() => [props.projectId, filters.value.product_id], ([project, product]) => loadVersions(project, product), { immediate: true })
watch([() => props.projectId, () => filters.value.report_id], () => {
  reportNumber.value = filters.value.report_id
  numberError.value = ''
}, { immediate: true })
watch(() => [props.projectId, selection.value, page.value, pageSize.value, filters.value], ([project, id], [priorProject, priorId] = []) => {
  if (project === priorProject && id !== priorId) {
    focusSummary = !!id
    returnToReport = id ? null : priorId
  }
  return load()
}, { immediate: true })
onBeforeUnmount(() => listRequest?.abort())
useAutoRefresh(() => load(), { interval: 15000 })
</script>

<template>
  <div :class="{ 'fit-page': !selection }">
    <PageHeader :title="selection ? '报告 #' + selection : '报告与验收'"
      :description="selection ? current?.title : '查看已归档报告的结论、版本及生成时间。'">
      <template #actions>
        <RouterLink v-if="selection" class="button" :to="{ name: 'reports', params: { projectId }, query: listQuery }"><ArrowLeft :size="16" />返回报告</RouterLink>
        <button v-if="current" type="button" class="danger-outline" :disabled="deletingReport" @click="removeReport">{{ deletingReport ? '删除中…' : '删除报告' }}</button>
        <button v-if="current" class="primary" type="button" :disabled="downloading" @click="download"><Download :size="16" />{{ downloading ? '正在校验归档…' : '下载 HTML' }}</button>
        <span class="muted auto-refresh-hint">每 15 秒自动刷新</span>
      </template>
    </PageHeader>
    <StatePanel v-if="error && selection" kind="error" title="操作未完成" :detail="error"><button @click="load">重试</button></StatePanel>
    <StatePanel v-if="downloadError" kind="error" title="报告下载失败" :detail="downloadError">
      <button type="button" @click="download">重试下载</button>
    </StatePanel>
    <StatePanel v-if="busy && selection && !current" kind="loading" title="正在读取报告" />
    <template v-if="current">
      <section ref="reportSummary" class="surface job-summary" aria-label="归档信息" tabindex="-1">
        <div><span class="muted">最终结论</span><StatusBadge :status="current.verdict" /></div>
        <div><span class="muted">版本</span><strong>v{{ current.version }}</strong></div>
        <div><span class="muted">生成时间</span><time :datetime="current.created_at">{{ formatTime(current.created_at) }}</time></div>
        <div><span class="muted">SHA-256</span><code>{{ current.sha256 || '—' }}</code></div>
      </section>
      <section v-if="current.content?.acceptance_coverage" class="surface">
        <header class="section-heading"><div><h2>人工验收</h2>
          <p v-if="current.content.acceptance_coverage.legacy">历史报告未绑定版本化验收清单。</p>
          <p v-else>{{ current.content.acceptance_coverage.completed_count }} / {{ current.content.acceptance_coverage.required_count }} 项必测 · {{ current.content.acceptance_signed_at ? '已签验' : '尚未签验' }}</p></div>
          <RouterLink v-if="current.validation_task_id && !current.content.acceptance_signed_at"
            :to="{ name: 'validation-workspace', params: { projectId, taskId: current.validation_task_id }, query: { tab: 'acceptance' } }">打开验收步骤</RouterLink>
        </header>
        <ul v-if="current.content.acceptance_coverage.missing?.length" class="evidence-list">
          <li v-for="item in current.content.acceptance_coverage.missing" :key="item">{{ checklistTitles.get(item) || item }} · 待完成</li>
        </ul>
        <details v-if="current.content.acceptance?.length" class="archive-detail">
          <summary>查看归档验收记录</summary>
          <DataTable label="归档验收记录">
            <thead><tr><th scope="col">验收项</th><th scope="col">结论</th><th scope="col">签验记录</th><th scope="col">证据</th></tr></thead>
            <tbody><tr v-for="entry in current.content.acceptance" :key="entry.item">
              <th scope="row">{{ checklistTitles.get(entry.item) || entry.item }}</th>
              <td><StatusBadge :status="entry.status" /></td>
              <td>{{ entry.note || '未记录' }}<div v-if="entry.reviewer || entry.at" class="muted">{{ entry.reviewer }} · {{ formatTime(entry.at) }}</div></td>
              <td><template v-if="entry.evidence_artifact_id || entry.evidence_sha256">
                <div v-if="entry.evidence_artifact_id">制品 #{{ entry.evidence_artifact_id }}</div>
                <code v-if="entry.evidence_sha256">{{ entry.evidence_sha256 }}</code>
              </template><span v-else>{{ entry.attachment || '未关联证据' }}</span></td>
            </tr></tbody>
          </DataTable>
        </details>
      </section>
      <section class="surface">
        <header class="section-heading"><div><h2>归档内容</h2><p>{{ current.content?.verdict_reason }}</p></div></header>
        <DataTable v-if="current.content?.conclusions?.length" label="各阶段验证结论">
          <thead><tr><th scope="col">验证阶段</th><th scope="col">结论</th><th scope="col">依据</th></tr></thead>
          <tbody><tr v-for="row in current.content.conclusions" :key="row.stage">
            <th scope="row">{{ row.stage }}</th><td><StatusBadge :status="row.result" /></td>
            <td>{{ row.stage === '自动检查' ? (archivedChecks.length ? checkSummary : row.note === '{}' ? '该版本未记录检查明细' : row.note) : row.note }}</td>
          </tr></tbody>
        </DataTable>
        <StatePanel v-else title="未读取到归档内容" detail="可以尝试下载已归档 HTML。" />
        <details v-if="archivedChecks.length" class="archive-detail">
          <summary>查看归档自动检查</summary>
          <DataTable label="归档自动检查">
            <thead><tr><th scope="col">检查项</th><th scope="col">结论</th><th scope="col">预期</th><th scope="col">实测</th></tr></thead>
            <tbody><tr v-for="(entry, index) in archivedChecks" :key="index">
              <th scope="row">{{ entry.name }}</th><td><StatusBadge :status="entry.status" /></td>
              <td>{{ valueText(entry.expected) }}</td><td>{{ valueText(entry.actual) }}</td>
            </tr></tbody>
          </DataTable>
        </details>
      </section>
      <section v-if="current.content?.reproduction?.differences?.length" class="surface">
        <header class="section-heading"><h2>复现差异</h2></header>
        <DataTable label="报告复现差异">
          <thead><tr><th scope="col">事实</th><th scope="col">目标环境</th><th scope="col">Guest 实测</th><th scope="col">精度</th><th scope="col">结论</th></tr></thead>
          <tbody><tr v-for="(row, index) in current.content.reproduction.differences" :key="index">
            <th scope="row"><code>{{ row.fact_key }}</code></th><td>{{ row.target ?? '未知' }}</td><td>{{ row.guest ?? '未知' }}</td>
            <td>{{ fidelityLabels[row.fidelity] || row.fidelity || '未记录' }}</td><td><StatusBadge :status="row.status" /></td>
          </tr></tbody>
        </DataTable>
      </section>
      <section v-if="current.content?.drift?.status" class="surface">
        <header class="section-heading"><h2>环境漂移</h2></header>
        <DeploymentDrift :drift="current.content.drift" />
      </section>
      <section v-if="current.content?.limitations?.length" class="surface">
        <header class="section-heading"><h2>未验证范围</h2></header>
        <ul class="evidence-list"><li v-for="(item, index) in current.content.limitations" :key="index">{{ item }}</li></ul>
      </section>
      <section v-if="current.deployment_run_id || current.revisions?.length" class="surface">
        <header class="section-heading"><h2>关联运行与归档版本</h2></header>
        <div class="toolbar">
          <RouterLink v-if="current.deployment_run_id" :to="{ name: 'deployment-detail', params: { projectId, runId: current.deployment_run_id } }">部署 #{{ current.deployment_run_id }}</RouterLink>
          <RouterLink v-if="current.validation_task_id" :to="{ name: 'validation-workspace', params: { projectId, taskId: current.validation_task_id } }">验证任务 #{{ current.validation_task_id }}</RouterLink>
          <RouterLink v-for="row in current.revisions" :key="row.id" class="button" :aria-current="row.id === current.id ? 'page' : undefined"
            :to="{ query: { ...listQuery, report: row.id } }">v{{ row.version }} · <StatusBadge :status="row.verdict" /></RouterLink>
        </div>
      </section>
    </template>
    <section v-else-if="!selection" ref="listSection" class="surface list-card" aria-label="归档报告" tabindex="-1">
      <form class="toolbar report-filter-bar" aria-label="报告筛选" @submit.prevent="searchNumber">
        <div class="row"><label for="report-number">报告编号</label>
          <input id="report-number" v-model="reportNumber" type="text" inputmode="numeric"
            :aria-invalid="numberError ? 'true' : undefined" :aria-describedby="numberError ? 'report-number-error' : undefined"
            @input="numberError = ''" />
        </div>
        <button type="submit">查找</button>
        <div class="row"><label for="report-customer">客户</label><select id="report-customer" :value="filters.customer_id" @change="selectFilter('customer_id', $event.target.value)"><option value="">全部客户</option><option v-for="row in customers" :key="row.id" :value="row.id">{{ row.name }}</option></select></div>
        <div class="row"><label for="report-product">产品</label><select id="report-product" :value="filters.product_id" @change="selectFilter('product_id', $event.target.value)"><option value="">全部产品</option><option v-for="row in products" :key="row.id" :value="row.id">{{ row.name }}</option></select></div>
        <div class="row"><label for="report-product-version">产品版本</label><select id="report-product-version" :value="filters.version_id" :disabled="!versions.length" @change="selectFilter('version_id', $event.target.value)"><option value="">全部版本</option><option v-for="row in versions" :key="row.id" :value="row.id">{{ row.version }}</option></select></div>
        <div class="row"><label for="report-verdict">最终结论</label><select id="report-verdict" :value="filters.verdict" @change="selectFilter('verdict', $event.target.value)"><option value="">全部结论</option><option v-for="value in verdicts" :key="value" :value="value">{{ verdictLabels[value] }}</option></select></div>
        <div class="row"><label for="report-sort">生成顺序</label><select id="report-sort" :value="sort" @change="selectFilter('sort', $event.target.value)">
          <option value="">最新优先</option><option value="oldest">最早优先</option>
        </select></div>
        <button v-if="hasFilters || sort || page > 1" type="button" @click="resetFilters">清除筛选</button>
      </form>
      <p v-if="numberError" id="report-number-error" class="inline-error" role="alert">{{ numberError }}</p>
      <StatePanel v-if="optionsError || versionsError" kind="error" title="部分筛选项不可用" :detail="[optionsError, versionsError].filter(Boolean).join(' ')">
        <button v-if="optionsError" type="button" @click="loadOptions(projectId)">重试读取客户与产品</button>
        <button v-if="versionsError" type="button" @click="loadVersions(projectId, filters.product_id)">重试读取产品版本</button>
      </StatePanel>
      <p v-if="copied" class="toolbar report-notice" role="status">{{ copied }}</p>
      <StatePanel v-if="error" kind="error" title="报告列表加载失败" :detail="error"><button type="button" @click="load">重试</button></StatePanel>
      <StatePanel v-else-if="busy && !rows.length" kind="loading" title="正在读取报告" />
      <DataTable v-else-if="rows.length" class="report-table" label="报告列表" :aria-busy="busy">
        <thead><tr><th scope="col">报告编号</th><th scope="col">报告</th><th scope="col">客户与产品</th><th scope="col">最终结论</th><th scope="col">版本</th><th scope="col">生成时间</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id">
          <td><button type="button" class="text-button" :aria-label="`复制报告编号 ${row.id}`" @click="copyNumber(row.id)">#{{ row.id }}</button></td>
          <td><RouterLink :data-report-link="row.id" :to="{ name: 'reports', params: { projectId }, query: { ...listQuery, report: row.id } }">{{ row.title || '报告 #' + row.id }}</RouterLink></td>
          <td>{{ row.customer || '—' }}<div class="muted">{{ row.product || '—' }} {{ row.product_version || '' }}</div></td>
          <td><StatusBadge :status="row.verdict" /></td><td>v{{ row.version }}</td>
          <td class="report-date nowrap"><time :datetime="row.created_at" :title="relativeTime(row.created_at)">{{ formatTime(row.created_at) }}</time></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else title="暂无归档报告" :detail="hasFilters ? '当前筛选条件下没有匹配的报告，可调整筛选条件。' : undefined">
        <RouterLink v-if="!hasFilters" class="button" :to="{ name: 'dashboard', params: { projectId }, query: { view: 'tasks' } }">查看全部任务</RouterLink>
      </StatePanel>
      <Pagination
        v-if="!error"
        label="报告分页"
        :total="total"
        :page="page"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :disabled="busy"
        @update:page="go"
        @update:page-size="size => changeListQuery({ size: size === 20 ? undefined : String(size), page: undefined })"
      />
    </section>
  </div>
</template>

<style scoped>
.report-filter-bar { row-gap: 8px; gap: 6px 8px; }
.report-filter-bar .row { gap: 6px; flex-wrap: nowrap; }
.report-filter-bar label { font-size: 12px; color: var(--muted); white-space: nowrap; margin: 0; }
.report-filter-bar select { width: 7.4rem; text-overflow: ellipsis; }
.report-filter-bar > button { min-height: 34px; }
#report-number { width: 7rem; }
.report-notice { border-bottom: 1px solid var(--line); }
.report-table :deep(table) { min-width: 48rem; }
.report-table :deep(th),
.report-table :deep(.status-badge),
.report-date { white-space: nowrap; }
.archive-detail { margin: var(--space-3) var(--space-4); }
.archive-detail > summary { cursor: pointer; width: fit-content; margin-block: var(--space-3); font-weight: 600; }
.archive-detail :deep(table) { min-width: 35rem; }
.archive-detail :deep(th[scope="row"]) { min-width: 8rem; }
.archive-detail :deep(.status-badge) { white-space: nowrap; }
.archive-detail :deep(td) { overflow-wrap: break-word; }
.archive-detail code { font-size: .8rem; }
</style>

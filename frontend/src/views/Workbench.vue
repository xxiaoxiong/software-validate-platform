<script setup>
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import { ArrowRight, CircleAlert, ExternalLink, Plus, RefreshCw } from '@lucide/vue'
import { api } from '../api'
import { formatTime } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const router = useRouter()
const data = ref(null)
const loading = ref(false)
const error = ref('')
const replayTask = ref('')
const allowed = role => ['admin', 'engineer', 'delivery'].includes(role)
const canStart = computed(() => allowed(props.user?.role) && allowed(props.projectRole))
const stageLabels = {
  RUNNING: '正在执行', PENDING: '等待中', WAITING_MANUAL: '等待手工安装', FAILED: '失败', BLOCKED: '阻断',
  NEEDS_MANUAL_RECOVERY: '需人工恢复', SUCCEEDED: '已完成', SKIPPED: '已跳过',
}
const columns = computed(() => {
  if (!data.value) return []
  return [
    { key: 'needs_action', title: '待我处理', hint: '阻断、失败、待验收或尚未完成的草稿', items: data.value.needs_action || [] },
    { key: 'in_progress', title: '正在验证', hint: '平台正在后台推进的任务', items: data.value.in_progress || [] },
    { key: 'recent_done', title: '最近已完成', hint: '已签验或已归档报告的验证', items: data.value.recent_done || [] },
  ]
})

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    data.value = await api.workbench(props.projectId)
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  } finally {
    loading.value = false
  }
}

function taskRoute(item) {
  if (item.action?.kind === 'draft') return { name: 'validation-new', params: { projectId: props.projectId }, query: { task: item.id } }
  return { name: 'validation-workspace', params: { projectId: props.projectId, taskId: item.id } }
}

function badge(item) {
  if (item.pending_acceptance) return { status: 'WAITING_USER', label: '待业务验收' }
  if (item.action?.kind === 'draft') return { status: 'DRAFT', label: '草稿' }
  if (item.active_job) return { status: 'RUNNING', label: '正在执行' }
  if (item.stage_state && ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY', 'WAITING_MANUAL'].includes(item.stage_state)) {
    return { status: item.stage_state, label: stageLabels[item.stage_state] }
  }
  return { status: item.status, label: undefined }
}

function subline(item) {
  const parts = []
  if (item.customer_name) parts.push(item.customer_name)
  else if (item.snapshot_alias) parts.push(item.snapshot_alias)
  if (item.product_name) parts.push(`${item.product_name} ${item.version_name || ''}`.trim())
  return parts.join(' · ')
}

function replay() {
  if (!replayTask.value) return
  router.push({ name: 'validation-new', params: { projectId: props.projectId }, query: { from: replayTask.value } })
}

function storageText(bytes) {
  if (bytes == null) return '不可见'
  return (bytes / 1024 ** 3).toFixed(1) + ' GiB'
}

onMounted(load)
</script>

<template>
  <div>
    <PageHeader title="验证工作台" description="从客户环境画像和真实交付文件开始，在同一任务中完成环境复现、部署、应用访问与验收。">
      <template #actions>
        <button type="button" :disabled="loading" @click="load"><RefreshCw :size="15" />刷新</button>
      </template>
    </PageHeader>

    <p v-if="error" class="inline-error" role="alert">无法读取工作台：{{ error }} <button type="button" @click="load">重试</button></p>
    <StatePanel v-else-if="!data && loading" kind="loading" title="正在读取项目状态" />
    <StatePanel v-else-if="!data" kind="error" title="暂无工作台数据" detail="请刷新重试。"><button type="button" @click="load">刷新</button></StatePanel>

    <template v-if="data">
      <section class="surface platform-card" :data-ready="data.platform.ready" aria-label="平台就绪状态">
        <div class="platform-head">
          <div>
            <h2>平台就绪状态</h2>
            <p v-if="data.platform.ready" class="muted">执行资源已准备，可以直接创建部署验证。</p>
            <p v-else class="inline-error">
              <CircleAlert :size="15" aria-hidden="true" />
              平台尚未就绪：缺少{{ data.platform.missing.join('、') }}。请由{{ data.platform.responsible }}在系统管理中完成节点、合法镜像与环境模板准备。
            </p>
          </div>
          <StatusBadge :status="data.platform.ready ? 'ONLINE' : 'ERROR'" :label="data.platform.ready ? '平台已就绪' : '平台尚未就绪'" />
        </div>
        <dl class="platform-metrics">
          <div><dt>可用执行节点</dt><dd>{{ data.platform.online_nodes }} 台</dd></div>
          <div><dt>已实测系统镜像</dt><dd>{{ data.platform.verified_images }} 个</dd></div>
          <div><dt>环境模板</dt><dd>{{ data.platform.templates }} 个</dd></div>
          <div><dt>平台存储剩余</dt><dd>{{ storageText(data.platform.storage_free_bytes) }}</dd></div>
        </dl>
        <p v-if="!data.platform.ready" class="muted small">
          当前任务仍可填写草稿并查看缺项；<RouterLink v-if="user?.role === 'admin'" :to="{ name: 'admin', params: { projectId } }">前往系统管理准备资源</RouterLink>
          <span v-else>资源准备由平台管理员负责，补齐后原任务可即时复核。</span>
        </p>
      </section>

      <section class="surface hero-card" aria-labelledby="hero-heading">
        <div>
          <h2 id="hero-heading">在客户环境中验证你的软件</h2>
          <p class="muted">选择或导入客户环境画像，导入真实交付文件，确认安装方式与就绪检查后，平台自动创建验证环境、部署并检查；你只需处理必要的业务决策。</p>
        </div>
        <div class="hero-actions">
          <RouterLink v-if="canStart" class="button primary" :to="{ name: 'validation-new', params: { projectId } }">
            <Plus :size="16" aria-hidden="true" />新建部署验证
          </RouterLink>
          <span v-else class="muted">当前角色可以查看工作台；创建验证需要交付/工程师权限。</span>
          <div class="replay-control">
            <select v-model="replayTask" aria-label="选择历史任务复验" :disabled="!data.recent_tasks.length">
              <option value="">{{ data.recent_tasks.length ? '选择历史任务…' : '暂无可复验历史任务' }}</option>
              <option v-for="row in data.recent_tasks" :key="row.id" :value="String(row.id)">
                #{{ row.id }} {{ row.title }}<template v-if="row.product_name"> · {{ row.product_name }} {{ row.version_name }}</template>
              </option>
            </select>
            <button type="button" :disabled="!replayTask || !canStart" @click="replay">从历史任务复验</button>
          </div>
        </div>
        <p class="muted small">首次使用：目标环境 → 软件交付 → 安装方式 → 确认方案。普通复验不超过 6 次主动作。</p>
      </section>

      <div class="wb-columns">
        <section v-for="column in columns" :key="column.key" class="surface wb-column" :aria-label="column.title">
          <header class="wb-column-head">
            <div><h2>{{ column.title }} <span class="count">{{ column.items.length }}</span></h2><p class="muted small">{{ column.hint }}</p></div>
          </header>
          <div class="wb-column-body">
          <StatePanel v-if="!column.items.length" :title="column.key === 'needs_action' ? '当前没有待处理事项' : '暂无任务'" :detail="column.key === 'needs_action' ? '新建部署验证后，需要确认或修复的事项会出现在这里。' : ''" />
          <ul v-else class="wb-list">
            <li v-for="item in column.items" :key="item.id" class="wb-item">
              <div class="wb-item-head">
                <RouterLink class="wb-item-title" :to="taskRoute(item)">{{ item.title || '未命名任务' }} <code>#{{ item.id }}</code></RouterLink>
                <StatusBadge :status="badge(item).status" :label="badge(item).label" />
              </div>
              <p v-if="subline(item)" class="wb-item-meta">{{ subline(item) }}</p>
              <p v-if="item.hint" class="wb-item-hint">{{ item.hint }}</p>
              <p v-if="item.stage" class="wb-item-meta">
                当前阶段：{{ stageLabels[item.stage_state] || item.stage_state }}<template v-if="item.active_job"> · {{ item.stage_progress }}%</template>
              </p>
              <div v-if="item.active_job" class="wb-progress" role="progressbar" :aria-valuenow="item.stage_progress" aria-valuemin="0" aria-valuemax="100">
                <span :style="{ width: item.stage_progress + '%' }"></span>
              </div>
              <div class="wb-item-foot">
                <time class="muted small" :datetime="item.updated_at">{{ formatTime(item.updated_at) }}</time>
                <div class="wb-item-actions">
                  <a v-if="item.app_url" class="button primary" :href="item.app_url" target="_blank" rel="noopener noreferrer">
                    <ExternalLink :size="14" aria-hidden="true" />打开应用
                  </a>
                  <RouterLink class="button" :class="{ primary: !item.app_url }" :to="taskRoute(item)">{{ item.action?.label || '查看' }} <ArrowRight :size="14" aria-hidden="true" /></RouterLink>
                </div>
              </div>
            </li>
          </ul>
          </div>
        </section>
      </div>
      <p class="page-footnote muted small">工作台更新时间 <time :datetime="data.generated_at">{{ formatTime(data.generated_at) }}</time></p>
    </template>
  </div>
</template>

<style scoped>
.platform-card { padding: var(--space-4) var(--space-5); border-inline-start: 4px solid var(--pass); }
.platform-card[data-ready="false"] { border-inline-start-color: var(--fail); }
.platform-head { display: flex; justify-content: space-between; gap: var(--space-4); align-items: flex-start; flex-wrap: wrap; }
.platform-head h2 { margin: 0 0 4px; font-size: 16px; }
.platform-head p { margin: 0; }
.platform-head .inline-error { display: inline-flex; gap: 6px; align-items: center; }
.platform-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(140px, 100%), 1fr)); gap: var(--space-3); margin: var(--space-3) 0 var(--space-2); }
.platform-metrics dt { color: var(--muted); font-size: 12px; }
.platform-metrics dd { margin: 2px 0 0; font-weight: 650; font-variant-numeric: tabular-nums; }
.hero-card { margin-top: var(--space-4); padding: var(--space-5); display: grid; gap: var(--space-3); background: linear-gradient(120deg, var(--hero-bg), #1d3a63); color: var(--hero-text); border: 0; }
.hero-card h2 { margin: 0 0 6px; font-size: 21px; color: var(--hero-text); }
.hero-card .muted { color: var(--hero-muted); }
.hero-actions { display: flex; flex-wrap: wrap; gap: var(--space-3); align-items: center; }
.replay-control { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
.replay-control select { min-width: 220px; max-width: 100%; background: #fff; color: var(--text); }
.hero-card .button.primary { background: var(--hero-accent); color: #10233d; border-color: transparent; font-weight: 650; }
.hero-card .button.primary:hover { background: #c4dcff; }
.wb-columns { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--space-4); margin-top: var(--space-4); align-items: start; }
.wb-column { min-width: 0; overflow: hidden; }
.wb-column-body { max-height: 680px; overflow-y: auto; overscroll-behavior: contain; }
.wb-column-body > .state-panel { margin: var(--space-3); }
.wb-column-head { padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--line); background: var(--panel); position: sticky; top: 0; z-index: 1; }
.wb-column-head h2 { margin: 0; font-size: 15px; display: flex; align-items: center; gap: 8px; }
.count { font-size: 12px; font-weight: 600; color: var(--brand-text); background: var(--brand-soft); border-radius: 999px; padding: 1px 8px; }
.wb-list { list-style: none; margin: 0; padding: 0; }
.wb-item { padding: var(--space-3) var(--space-4); display: grid; gap: 6px; }
.wb-item + .wb-item { border-top: 1px solid var(--line); }
.wb-item-head { display: flex; gap: 8px; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; }
.wb-item-title { font-weight: 650; text-decoration: none; overflow-wrap: anywhere; }
.wb-item-meta { margin: 0; color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.wb-item-hint { margin: 0; color: var(--warn); font-size: 12px; overflow-wrap: anywhere; }
.wb-progress { height: 6px; background: var(--panel-muted); border-radius: 999px; overflow: hidden; border: 1px solid var(--line); }
.wb-progress span { display: block; height: 100%; background: var(--brand); }
.wb-item-foot { display: flex; justify-content: space-between; align-items: center; gap: 10px 12px; flex-wrap: wrap; padding-top: 4px; }
.wb-item-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.small { font-size: 12px; }
@media (max-width: 1100px) { .wb-columns { grid-template-columns: 1fr; } }
</style>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowRight, CircleAlert, ExternalLink, Plus } from '@lucide/vue'
import { useAutoRefresh } from '../app/useAutoRefresh'
import { api } from '../api'
import { formatTime } from '../app/presentation'
import { validationTaskRoute } from '../app/task-routes'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import MotionProgress from '../components/ui/MotionProgress.vue'
import Pagination from '../components/ui/Pagination.vue'
import ValidationTasks from './ValidationTasks.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const router = useRouter()
const data = ref(null)
const loading = ref(false)
const error = ref('')
const replayTask = ref('')
const COLUMN_PAGE_SIZE = 5
const COLUMN_PAGE_SIZES = [5, 10, 20, 50]
const columnPages = ref({})
const columnSizes = ref({})
const TASK_FILTER_KEYS = ['q', 'customer', 'product', 'phase', 'status', 'pending_acceptance', 'from', 'to', 'page', 'size']
const view = computed({
  get: () => route.query.view === 'tasks' ? 'tasks' : 'board',
  set: value => {
    const query = { ...route.query }
    if (value === 'tasks') {
      query.view = 'tasks'
    } else {
      delete query.view
      for (const key of TASK_FILTER_KEYS) delete query[key]
    }
    router.replace({ query })
  },
})

function setView(value) {
  if (view.value !== value) view.value = value
}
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
  return validationTaskRoute(props.projectId, item.id, { draft: item.action?.kind === 'draft' })
}

const openingAppId = ref(null)
async function openBoardApp(item, event) {
  // 修饰键点击保留浏览器原生打开新标签行为；普通左键通过 sessionTicket 换取一次性会话票据避免落在未授权页
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) return
  event.preventDefault()
  if (openingAppId.value) return
  openingAppId.value = item.id
  try {
    const query = item.attempt_id ? { attempt_id: item.attempt_id } : (item.sandbox_id ? { sandbox_id: item.sandbox_id } : {})
    const list = await api.endpoints(props.projectId, query)
    const target = (list || []).find(e => e.entry_ready || e.probe_status === 'REACHABLE' || e.access?.url) || (list || [])[0]
    let targetUrl = item.app_url
    if (target) {
      try {
        const access = await api.sessionTicket(props.projectId, target.id, {})
        targetUrl = access.launch_url || access.url || item.app_url
      } catch {
        try {
          const access = await api.endpointAccess(props.projectId, target.id, {})
          targetUrl = access.launch_url || access.url || item.app_url
        } catch { /* 回退到稳定 origin URL，由代理页自动跳转授权 */ }
      }
    }
    if (targetUrl) window.open(targetUrl, '_blank', 'noopener,noreferrer')
  } catch {
    if (item.app_url) window.open(item.app_url, '_blank', 'noopener,noreferrer')
  } finally {
    openingAppId.value = null
  }
}

function badge(item) {
  if (item.pending_acceptance) return { status: 'WAITING_USER', label: '待业务验收' }
  if (item.action?.kind === 'draft') return { status: 'DRAFT', label: '草稿' }
  if (item.active_job) return { status: 'RUNNING', label: item.stage_progress ? `正在执行 ${item.stage_progress}%` : '正在执行' }
  if (item.stage_state && ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY', 'WAITING_MANUAL'].includes(item.stage_state)) {
    return { status: item.stage_state, label: stageLabels[item.stage_state] }
  }
  return { status: item.status, label: undefined }
}

function pagedItems(column) {
  const size = columnSizes.value[column.key] || COLUMN_PAGE_SIZE
  const maxPage = Math.max(1, Math.ceil(column.items.length / size))
  const page = Math.min(columnPages.value[column.key] || 1, maxPage)
  return column.items.slice((page - 1) * size, page * size)
}

function setColumnPage(key, page) {
  columnPages.value = { ...columnPages.value, [key]: page }
}

function setColumnSize(key, size) {
  columnSizes.value = { ...columnSizes.value, [key]: size }
  columnPages.value = { ...columnPages.value, [key]: 1 }
}

function shortTime(value) {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return ''
  const pad = number => String(number).padStart(2, '0')
  const now = new Date()
  if (date.getFullYear() === now.getFullYear()) {
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
  }
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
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
useAutoRefresh(() => { if (view.value === 'board') return load() }, { interval: 15000 })
</script>

<template>
  <div class="wb-page" :class="view === 'tasks' ? 'is-tasks' : 'is-board'">
    <PageHeader title="验证工作台" description="查看验证任务状态，或切换到全部任务进行筛选、删除与批量清理。">
      <template #actions>
        <div class="wb-view-switch" role="tablist" aria-label="工作台视图">
          <button type="button" role="tab" :aria-selected="view === 'board'" :class="{ active: view === 'board' }" @click="setView('board')">状态看板</button>
          <button type="button" role="tab" :aria-selected="view === 'tasks'" :class="{ active: view === 'tasks' }" @click="setView('tasks')">全部任务</button>
        </div>
        <span v-if="view === 'board'" class="muted auto-refresh-hint">每 15 秒自动刷新</span>
      </template>
    </PageHeader>

    <ValidationTasks v-if="view === 'tasks'" :project-id="projectId" :project-role="projectRole" :user="user" />

    <template v-else>
    <p v-if="error" class="inline-error" role="alert">无法读取工作台：{{ error }} <button type="button" @click="load">重试</button></p>
    <StatePanel v-else-if="!data && loading" kind="loading" title="正在读取项目状态" />
    <StatePanel v-else-if="!data" kind="error" title="暂无工作台数据" detail="请刷新重试。"><button type="button" @click="load">刷新</button></StatePanel>

    <template v-if="data">
      <section class="surface wb-command" :data-ready="data.platform.ready" aria-label="平台就绪状态">
        <div class="wb-command-status">
          <StatusBadge :status="data.platform.ready ? 'ONLINE' : 'ERROR'" :label="data.platform.ready ? '平台已就绪' : '平台尚未就绪'" />
          <dl class="wb-metrics" aria-label="平台资源">
            <div><dt>执行节点</dt><dd>{{ data.platform.online_nodes }} 台</dd></div>
            <div><dt>实测镜像</dt><dd>{{ data.platform.verified_images }} 个</dd></div>
            <div><dt>环境模板</dt><dd>{{ data.platform.templates }} 个</dd></div>
            <div><dt>存储剩余</dt><dd>{{ storageText(data.platform.storage_free_bytes) }}</dd></div>
          </dl>
          <p v-if="!data.platform.ready" class="inline-error wb-missing">
            <CircleAlert :size="15" aria-hidden="true" />缺少{{ data.platform.missing.join('、') }}
            <RouterLink v-if="user?.role === 'admin'" :to="{ name: 'admin', params: { projectId } }">前往系统管理</RouterLink>
            <span v-else>（由{{ data.platform.responsible }}处理）</span>
          </p>
        </div>
        <div class="wb-command-actions">
          <RouterLink v-if="canStart" class="button primary" :to="{ name: 'validation-new', params: { projectId } }">
            <Plus :size="16" aria-hidden="true" />新建部署验证
          </RouterLink>
          <span v-else class="muted small">只读角色：创建验证需交付/工程师权限</span>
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
      </section>

      <div class="wb-columns">
        <section v-for="column in columns" :key="column.key" class="surface wb-column" :aria-label="column.title">
          <header class="wb-column-head">
            <h2>{{ column.title }} <span class="count">{{ column.items.length }}</span></h2>
            <p class="muted small">{{ column.hint }}</p>
          </header>
          <div class="wb-column-body">
          <StatePanel v-if="!column.items.length" :title="column.key === 'needs_action' ? '当前没有待处理事项' : '暂无任务'" :detail="column.key === 'needs_action' ? '新建部署验证后，需要确认或修复的事项会出现在这里。' : ''" />
          <ul v-else class="wb-list">
            <li v-for="item in pagedItems(column)" :key="item.id" class="wb-item">
              <div class="wb-item-head">
                <RouterLink class="wb-item-title" :to="taskRoute(item)" :title="`${item.title || '未命名任务'} #${item.id}`">{{ item.title || '未命名任务' }} <code>#{{ item.id }}</code></RouterLink>
                <StatusBadge :status="badge(item).status" :label="badge(item).label" />
              </div>
              <p class="wb-item-meta" :title="[subline(item), formatTime(item.updated_at)].filter(Boolean).join(' · ')">
                <span v-if="subline(item)" class="wb-meta-sub">{{ subline(item) }}</span>
                <time class="wb-time" :datetime="item.updated_at">{{ shortTime(item.updated_at) }}</time>
              </p>
              <p v-if="item.hint" class="wb-item-hint" :title="item.hint">{{ item.hint }}</p>
              <MotionProgress
                v-if="item.active_job" size="sm" label="当前任务执行进度"
                :value="typeof item.stage_progress === 'number' && Number.isFinite(item.stage_progress) ? item.stage_progress : 0"
                :max="100" :indeterminate="!(typeof item.stage_progress === 'number' && Number.isFinite(item.stage_progress))"
              />
              <a v-if="item.app_url" class="wb-fixed-url" :href="item.app_url" target="_blank" rel="noopener noreferrer" :title="item.app_url">固定入口（授权隔离）</a>
              <div class="wb-item-actions">
                <a v-if="item.app_url" class="button primary" :href="item.app_url" :data-busy="openingAppId === item.id" target="_blank" rel="noopener noreferrer" @click="openBoardApp(item, $event)">
                  <ExternalLink :size="13" aria-hidden="true" />{{ openingAppId === item.id ? '正在授权…' : '打开应用' }}
                </a>
                <RouterLink class="button" :class="{ primary: !item.app_url }" :to="taskRoute(item)">{{ item.action?.label || '查看' }} <ArrowRight :size="13" aria-hidden="true" /></RouterLink>
              </div>
            </li>
          </ul>
          </div>
          <Pagination v-if="column.items.length" compact label="看板列分页" :total="column.items.length"
            :page="columnPages[column.key] || 1" :page-size="columnSizes[column.key] || COLUMN_PAGE_SIZE"
            :page-sizes="COLUMN_PAGE_SIZES"
            @update:page="page => setColumnPage(column.key, page)"
            @update:page-size="size => setColumnSize(column.key, size)" />
        </section>
      </div>
      <p class="page-footnote muted small">工作台更新时间 <time :datetime="data.generated_at">{{ formatTime(data.generated_at) }}</time></p>
    </template>
    </template>
  </div>
</template>

<style scoped>
.wb-page { display: flex; flex-direction: column; min-height: 0; }
.wb-view-switch { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--line); border-radius: var(--r-sm); background: var(--panel-muted); }
.wb-view-switch button { min-height: 28px; padding: 2px 10px; border-color: transparent; background: transparent; box-shadow: none; font-size: 12px; color: var(--muted); font-weight: 600; transition: background-color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1), color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1), border-color var(--motion-dur-tab, 130ms) cubic-bezier(.2, .8, .2, 1); }
.wb-view-switch button.active { background: var(--panel); color: var(--brand-text); border-color: var(--line); font-weight: 600; }
.wb-page :deep(.page-header) { margin-bottom: 10px; }
.wb-page :deep(.page-header h1) { font-size: 22px; }
.wb-page :deep(.page-header p) { margin-top: 2px; }
.wb-command { margin-bottom: var(--space-3); padding: 9px 14px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 16px; border-inline-start: 4px solid var(--pass); flex: none; }
.wb-command[data-ready="false"] { border-inline-start-color: var(--fail); }
.wb-command-status { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 14px; min-width: 0; }
.wb-metrics { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 14px; margin: 0; }
.wb-metrics > div { display: flex; align-items: baseline; gap: 5px; white-space: nowrap; }
.wb-metrics dt { color: var(--muted); font-size: 12px; }
.wb-metrics dd { margin: 0; font-weight: 650; font-size: 13px; font-variant-numeric: tabular-nums; }
.wb-missing { display: inline-flex; align-items: center; gap: 6px; margin: 0; font-size: 12px; }
.wb-command-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.wb-command-actions .button, .wb-command-actions button { min-height: 32px; padding-block: 4px; }
.replay-control { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.replay-control select { width: 230px; max-width: 100%; min-height: 32px; padding-block: 4px; }
.wb-columns { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--space-3); align-items: stretch; flex: 1 1 auto; min-height: 0; }
.wb-column { min-width: 0; margin-bottom: 0; display: flex; flex-direction: column; min-height: 0; overflow: hidden; }
.wb-column-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; scrollbar-color: var(--scrollbar-thumb) transparent; }
.wb-column-body::-webkit-scrollbar { width: 8px; }
.wb-column-body::-webkit-scrollbar-thumb { background: var(--scrollbar-thumb); border-radius: 999px; }
.wb-column-body::-webkit-scrollbar-track { background: transparent; }
.wb-column-body > .state-panel { margin: var(--space-2); }
.wb-column-head { flex: none; display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 8px; padding: 8px 12px; border-bottom: 1px solid var(--line); background: var(--panel-muted); border-radius: var(--r) var(--r) 0 0; }
.wb-column-head h2 { margin: 0; font-size: 14px; display: flex; align-items: center; gap: 6px; }
.wb-column-head p { margin: 0; }
.count { font-size: 12px; font-weight: 600; color: var(--brand-text); background: var(--brand-soft); border-radius: 999px; padding: 1px 8px; font-variant-numeric: tabular-nums; }
.wb-list { list-style: none; margin: 0; padding: 0; }
.wb-item { padding: 10px 12px; display: grid; gap: 5px; }
.wb-item + .wb-item { border-top: 1px solid var(--line); }
.wb-item:hover { background: var(--panel-muted); }
.wb-item-head { display: flex; gap: 8px; justify-content: space-between; align-items: center; min-width: 0; }
.wb-item-head .status-badge { flex: none; }
.wb-item-title { flex: 1 1 auto; min-width: 0; font-weight: 650; font-size: 13px; text-decoration: none; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wb-item-meta { margin: 0; color: var(--muted); font-size: 12px; line-height: 1.45; display: flex; align-items: baseline; gap: 6px; min-width: 0; white-space: nowrap; overflow: hidden; }
.wb-meta-sub { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.wb-time { flex: none; color: var(--muted); margin-inline-start: auto; }
.wb-item-hint { margin: 0; color: var(--warn); font-size: 12px; line-height: 1.4; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.wb-item-actions { display: flex; align-items: center; justify-content: flex-end; gap: 8px; padding-top: 3px; }
.wb-item-actions .button { min-height: 28px; padding: 3px 10px; font-size: 12px; gap: 5px; }
.wb-fixed-url { display: inline-block; font-size: 11px; color: var(--muted); text-decoration: none; padding: 0 0 2px; }
.wb-fixed-url:hover { color: var(--brand-text); text-decoration: underline; }
.small { font-size: 12px; }
.wb-page.is-board, .wb-page.is-tasks { flex: 1 1 0; min-height: 0; overflow: hidden; }
.wb-page.is-board .page-footnote { flex: none; margin-top: 8px; }
@media (max-width: 1100px) { .wb-columns { grid-template-columns: 1fr; } }
</style>

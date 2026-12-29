<script setup>
import { computed, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { ArrowLeft, Download, ExternalLink, RefreshCw } from '@lucide/vue'
import { api } from '../api'
import { useFreshnessPoller } from '../app/useFreshness'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import ConfirmDialog from '../components/ui/ConfirmDialog.vue'
import { vMenuDismiss } from '../app/dismissibleMenu'
import DiagnosticId from '../components/ui/DiagnosticId.vue'
import FreshnessBar from '../components/ui/FreshnessBar.vue'
import Skeleton from '../components/ui/Skeleton.vue'
import ApplicationAccessPanel from '../components/domain/ApplicationAccessPanel.vue'
import GuestTerminal from '../components/domain/GuestTerminal.vue'
import DiagnosticsCenter from './DiagnosticsCenter.vue'
import ExportPanel from '../features/diagnostics/ExportPanel.vue'
import WorkspaceOverview from '../features/workspace/WorkspaceOverview.vue'
import WorkspaceLogs from '../features/workspace/WorkspaceLogs.vue'
import WorkspaceFiles from '../features/workspace/WorkspaceFiles.vue'
import WorkspaceManual from '../features/workspace/WorkspaceManual.vue'
import WorkspaceAcceptance from '../features/workspace/WorkspaceAcceptance.vue'
import WorkspaceEvidence from '../features/workspace/WorkspaceEvidence.vue'
import WorkspaceStageStrip from '../features/workspace/WorkspaceStageStrip.vue'
import WorkspaceFailureCard from '../features/workspace/WorkspaceFailureCard.vue'
import {
  canQuickOpenApp, normalizeActionId, primaryActionDescriptor, secondaryActionDescriptors,
} from '../features/workspace/actions'
import { buildFailureViewModel } from '../features/workspace/diagnostics'
import { buildBusinessStageStrip } from '../features/workspace/stageTiming'
import { fetchLatestFailureEvent } from '../features/workspace/wsApi'
import { useWorkspaceActions } from '../features/workspace/useWorkspaceActions'
import '../features/workspace/workspace.css'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const route = useRoute()
const router = useRouter()

const taskId = computed(() => Number(route.params.taskId) || Number(route.query.task_id) || 0)
const tabKeys = new Set(['overview', 'logs', 'terminal', 'files', 'access', 'acceptance', 'diagnostics', 'evidence'])
const tab = computed({
  get: () => (tabKeys.has(route.query.tab) ? route.query.tab : 'overview'),
  set: value => router.replace({ query: { ...route.query, tab: value === 'overview' ? undefined : value } }),
})

const ws = ref(null)
const loadError = ref('')
const lastErrorRequestId = ref('')
const nowMs = ref(Date.now())
const jobDetail = ref(null)
const extraJobId = ref(null)
const bundleInfo = ref(null)
const failureEvent = ref(null)
const loadedBundleId = ref(null)

// useFreshnessPoller：切换 key 自动取消旧请求与乱序丢弃、后台暂停前台恢复、失败标 stale，卸载自动 stop()
const poller = useFreshnessPoller({
  key: () => `${props.projectId}:${taskId.value}`,
  intervalMs: 2500,
  loader: ({ signal }) => api.taskWorkspace(props.projectId, taskId.value, signal),
  onData: data => {
    ws.value = data
    loadError.value = ''
    nowMs.value = Date.now()
  },
  onError: err => {
    if (err?.name === 'AbortError') return
    loadError.value = err?.message || '读取工作区失败'
    if (err?.requestId) lastErrorRequestId.value = err.requestId
  },
})
const freshness = poller.state
const refreshNow = poller.refreshNow

const stateObj = computed(() => ws.value?.state || null)
const task = computed(() => ws.value?.task || null)
const attempt = computed(() => ws.value?.attempt || null)
const deployment = computed(() => ws.value?.deployment || null)
const sandbox = computed(() => ws.value?.sandbox || null)
const sandboxRunning = computed(() => sandbox.value?.state === 'RUNNING')
const stages = computed(() => ws.value?.stages || [])
const endpoints = computed(() => ws.value?.endpoints || [])
const reports = computed(() => ws.value?.reports || [])
const manual = computed(() => ws.value?.manual_session || null)
const manualWaiting = computed(() => stages.value.some(s => s.stage === 'deploy' && s.state === 'WAITING_MANUAL') || Boolean(manual.value))

const effectiveRole = computed(() => props.projectRole || props.user?.role || '')
const canAccept = computed(() => ['admin', 'engineer', 'delivery'].includes(effectiveRole.value))
const isEngineer = computed(() => ['admin', 'engineer'].includes(effectiveRole.value))
const canUseTerminal = computed(() => ['admin', 'engineer'].includes(effectiveRole.value))

const diagnosticsAttemptId = computed(() => {
  const q = Number(route.query.attemptId || route.query.attempt_id)
  return Number.isInteger(q) && q > 0 ? q : (attempt.value?.id || null)
})

const activeJobId = computed(() => {
  if (extraJobId.value) return extraJobId.value
  const jobs = attempt.value?.jobs || []
  if (jobs.length) return jobs[jobs.length - 1].id
  const ids = stages.value.map(row => row.job_id).filter(Boolean)
  return ids.length ? Math.max(...ids) : null
})

const subtitle = computed(() => {
  const parts = []
  const binding = attempt.value?.binding || {}
  if (binding.snapshot_alias) parts.push(binding.snapshot_alias)
  if (binding.product_name) parts.push(`${binding.product_name} ${binding.version_name || ''}`.trim())
  if (attempt.value) parts.push(`当前尝试 #${attempt.value.id}（第 ${attempt.value.revision} 次）`)
  return parts.join(' · ')
})

const primary = computed(() => primaryActionDescriptor(stateObj.value, ws.value, {
  sandboxRunning: sandboxRunning.value, manualWaiting: manualWaiting.value, canAccept: canAccept.value, isEngineer: isEngineer.value,
}))
const visibleSecondary = computed(() => {
  const list = secondaryActionDescriptors(stateObj.value, ws.value, primary.value)
  if (stateObj.value) return list
  const hasProblem = stages.value.some(s => ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(s.state))
  return list.filter(item => item.canonicalId !== 'resume' || hasProblem)
})
const directSecondary = computed(() => visibleSecondary.value.filter(item => item.canonicalId !== 'cancel').slice(0, 3))
const moreSecondary = computed(() => {
  const direct = new Set(directSecondary.value.map(i => i.canonicalId))
  return visibleSecondary.value.filter(item => !direct.has(item.canonicalId))
})

const allowedSet = computed(() => new Set(
  (stateObj.value ? (stateObj.value.allowed_actions || []) : (ws.value?.available_actions || [])).map(normalizeActionId),
))
const canNewAttempt = computed(() => stateObj.value ? allowedSet.value.has('new-attempt') : true)
const canCancelTask = computed(() => stateObj.value ? allowedSet.value.has('cancel') : Boolean(attempt.value))

const stageStrip = computed(() => buildBusinessStageStrip(stages.value, stateObj.value?.phase || '', nowMs.value))
const stageDoneCount = computed(() => stageStrip.value.filter(s => s.state === 'SUCCEEDED').length)
const primaryBarTone = computed(() => {
  const agg = stateObj.value?.aggregate_state || ''
  if (['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(agg)) return 'error'
  if (['WAITING_MANUAL', 'WAITING_ACCEPTANCE', 'NEEDS_REVIEW'].includes(agg)) return 'warn'
  if (['SIGNED', 'COMPLETED', 'SUCCEEDED'].includes(agg)) return 'good'
  return 'default'
})

const failureVm = computed(() => buildFailureViewModel({
  state: stateObj.value, stages: stages.value, failureEvent: failureEvent.value,
}))
const failureSignature = computed(() => failureVm.value.visible
  ? `${taskId.value}:${attempt.value?.id || ''}:${failureVm.value.stage}:${failureVm.value.errorCode}:${failureVm.value.requestId}` : '')
const showQuickOpen = computed(() => canQuickOpenApp(stateObj.value, endpoints.value, sandbox.value?.state || ''))

const tabDefs = computed(() => [
  { key: 'overview', label: '概览' },
  { key: 'logs', label: '安装与检查日志' },
  { key: 'terminal', label: '终端', disabled: !sandboxRunning.value, reason: '等待验证环境运行' },
  { key: 'files', label: '文件', disabled: !sandboxRunning.value, reason: '等待验证环境运行' },
  { key: 'access', label: '应用访问' },
  { key: 'acceptance', label: '验收与签验', badge: stateObj.value?.signoff?.state === 'NEEDS_REVIEW' ? '待复核' : manualWaiting.value ? '手工安装' : '' },
  { key: 'diagnostics', label: '诊断' },
  { key: 'evidence', label: '证据与报告' },
])

function shouldSwitchTab(key) {
  const target = tabDefs.value.find(item => item.key === key)
  if (target?.disabled) {
    tab.value = 'overview'
    actions.actionNotice.value = `${target.label}：${target.reason}`
    return
  }
  tab.value = key
}

async function loadJob(jobId) {
  if (!jobId) { jobDetail.value = null; return }
  try {
    jobDetail.value = await api.projectJob(props.projectId, jobId)
  } catch { /* 部分角色对 Job 详情权限受限 */ }
}

const actions = useWorkspaceActions({
  projectId: computed(() => props.projectId),
  taskId,
  deployment, attempt, sandbox, manual, reports, endpoints, stateObj, failureVm,
  taskTitle: computed(() => task.value?.title || ''),
  activeJobId,
  isEngineer, canAccept,
  refreshNow, switchTab: shouldSwitchTab, loadJob,
  setExtraJobId: id => { extraJobId.value = id },
})
const {
  actionBusy, actionError, actionErrorRequestId, actionNotice, copiedFeedback,
  recoveryAckRequired, rerunInstallBlocked, popupFallback, convertResult,
  confirmState, onConfirmAnswer, newAttemptDialog, newAttemptNote,
  exportDialog, exportDialogMounted, exportCurrentOnly, exportPanelKey, openExportDialog, closeExportDialog,
  actionDesc, executeAction, executeTaskAction, runApiAction, openApplication, generateReport,
  extendSandbox, verifyManual, saveManual, convertManual, copyDiagnosticsInfo, resetForTaskSwitch,
} = actions

async function loadBundleInfo(bundleId) {
  if (!bundleId) { bundleInfo.value = null; loadedBundleId.value = null; return }
  if (loadedBundleId.value === bundleId && bundleInfo.value) return
  loadedBundleId.value = bundleId
  try { bundleInfo.value = await api.bundle(props.projectId, bundleId) } catch { bundleInfo.value = null }
}

// 生命周期同步：只替换数据，不重置标签、滚动、终端连接或勾选状态
watch(taskId, (next, prev) => {
  if (next === prev) return
  ws.value = null
  jobDetail.value = null
  extraJobId.value = null
  bundleInfo.value = null
  loadedBundleId.value = null
  failureEvent.value = null
  lastErrorRequestId.value = ''
  resetForTaskSwitch()
})

watch(() => [activeJobId.value, stages.value.map(s => s.state).join(',')], () => {
  void loadJob(activeJobId.value)
})

watch(() => jobDetail.value?.status, status => {
  if (extraJobId.value && status && !['QUEUED', 'CLAIMED', 'RUNNING', 'CANCEL_REQUESTED'].includes(status)) {
    extraJobId.value = null
    actionNotice.value = '后台检查任务已完成'
    void refreshNow()
  }
})

watch(() => attempt.value?.binding?.bundle_id, bid => { void loadBundleInfo(bid) }, { immediate: true })

watch(failureSignature, async sig => {
  failureEvent.value = null
  if (!sig || failureVm.value.requestId) return
  const tid = taskId.value
  const aid = attempt.value?.id
  const ev = await fetchLatestFailureEvent(props.projectId, tid, aid)
  if (taskId.value === tid && sig === failureSignature.value) failureEvent.value = ev
})
</script>

<template>
  <div class="ws-v4">
    <PageHeader :title="task?.title || '验证工作区'" :description="subtitle || '在同一工作区完成环境创建、部署、应用访问、验收、诊断与报告。'">
      <template #actions>
        <RouterLink class="button" :to="{ name: 'dashboard', params: { projectId } }"><ArrowLeft :size="15" />返回工作台</RouterLink>
        <RouterLink v-if="task" class="button" :to="{ name: 'validation-new', params: { projectId }, query: { task: taskId } }">编辑草稿</RouterLink>
        <button type="button" @click="refreshNow"><RefreshCw :size="15" />刷新</button>
      </template>
    </PageHeader>

    <Skeleton v-if="!ws && !loadError" :lines="6" label="正在加载验证工作区" />
    <StatePanel v-else-if="!ws && loadError" kind="error" title="无法读取验证工作区" :detail="loadError">
      <DiagnosticId v-if="lastErrorRequestId" :request-id="lastErrorRequestId" />
      <button type="button" class="primary" @click="refreshNow">重试</button>
    </StatePanel>

    <template v-if="ws && task">
      <FreshnessBar :stale="freshness.stale" :reconnecting="freshness.reconnecting" :offline="freshness.offline"
        :last-success-at="freshness.lastSuccessAt" :error="freshness.lastError" @retry="refreshNow" />

      <section class="surface ws-topbar" aria-label="任务身份与快捷操作">
        <div class="ws-head-meta" style="margin-top: 0">
          <span>任务 #{{ taskId }}</span>
          <span v-if="attempt">当前尝试 #{{ attempt.id }}（第 {{ attempt.revision }} 次）</span>
          <StatusBadge :status="stateObj?.aggregate_state || attempt?.status || 'UNKNOWN'" :label="stateObj?.state_label" />
          <StatusBadge v-if="stateObj?.signoff?.state" :status="stateObj.signoff.state" :label="{ SIGNED: '已签验', NEEDS_REVIEW: '签验待复核', UNSIGNED: '未签验' }[stateObj.signoff.state] || stateObj.signoff.state" />
        </div>
        <div class="ws-quick-actions">
          <button v-if="showQuickOpen" type="button" class="primary-soft" data-testid="quick-open-app" :disabled="Boolean(actionBusy)" @click="openApplication()">
            <ExternalLink :size="14" />打开应用
          </button>
          <button v-if="canAccept" type="button" data-testid="top-export-diag" @click="openExportDialog(true)"><Download :size="14" />导出诊断</button>
          <RouterLink class="button" :to="{ name: 'diagnostics', params: { projectId }, query: { task_id: taskId, attempt_id: attempt?.id || undefined } }">日志与诊断中心</RouterLink>
          <details v-menu-dismiss class="ws-more-menu">
            <summary>任务操作</summary>
            <div class="ws-more-items">
              <button v-if="canNewAttempt" type="button" :disabled="Boolean(actionBusy)" @click="executeAction(actionDesc('new-attempt'))">新建尝试</button>
              <RouterLink class="button" :to="{ name: 'validation-new', params: { projectId }, query: { from: taskId } }">复验（带原参数草稿）</RouterLink>
              <button v-if="canCancelTask" type="button" class="danger-outline" :disabled="Boolean(actionBusy)" @click="executeAction(actionDesc('cancel'))">取消任务</button>
            </div>
          </details>
        </div>
      </section>

      <div v-if="actionError" class="inline-error" role="alert" data-testid="ws-action-error">
        <span>{{ actionError }}</span>
        <span v-if="actionErrorRequestId">request_id：<code>{{ actionErrorRequestId }}</code></span>
        <DiagnosticId v-if="actionErrorRequestId" :request-id="actionErrorRequestId" />
        <button type="button" class="text-button" @click="actionError = ''">关闭</button>
      </div>
      <p v-if="actionNotice" class="notice-ok-box" role="status">{{ actionNotice }}</p>

      <p v-if="popupFallback" class="notice-warn-box" role="status">
        浏览器拦截了新标签页，请点击下方链接打开「{{ popupFallback.name }}」：
        <a class="link-button" :href="popupFallback.url" target="_blank" rel="noopener noreferrer">点击此处打开应用</a>
      </p>

      <div v-if="recoveryAckRequired" class="ws-signoff-banner" data-tone="warn" role="alert">
        <strong>恢复前需核对现场</strong>
        <p>存在执行结果不确定的步骤，为避免重复执行非幂等操作，请先在「终端/文件」核对现场状态，确认后再继续恢复（将携带 acknowledge_recovery=true）。</p>
        <button type="button" class="primary" :disabled="Boolean(actionBusy)" @click="runApiAction(actionDesc('resume'), { acknowledge_recovery: true })">我已核对现场，确认继续恢复</button>
      </div>

      <div v-if="rerunInstallBlocked" class="ws-signoff-banner" data-tone="warn" role="alert">
        当前环境已发生非幂等安装副作用，不能原位重跑安装。请新建干净尝试重放，或前往「诊断」定位问题。
        <div class="ws-action-row" style="margin-top: 6px">
          <button type="button" class="primary" @click="executeAction(actionDesc('new-attempt'))">新建干净尝试</button>
          <button type="button" @click="shouldSwitchTab('diagnostics')">查看诊断</button>
        </div>
      </div>

      <section class="surface ws-primary-bar" :data-tone="primaryBarTone" aria-label="当前状态与主操作">
        <div>
          <h2>{{ stateObj?.state_label || primary.label }}</h2>
          <p v-if="primary.reason">{{ primary.reason }}</p>
          <p v-else-if="!stateObj">当前阶段进度按后台持久化状态推进，关闭页面后任务仍会执行。</p>
        </div>
        <div class="ws-action-row">
          <button type="button" class="primary" data-testid="ws-primary-cta" :disabled="Boolean(actionBusy)" @click="executeAction(primary)">
            {{ actionBusy && primary.kind !== 'tab' ? '正在提交…' : primary.label }}
          </button>
          <button v-for="item in directSecondary" :key="item.canonicalId" type="button" :disabled="Boolean(actionBusy)" @click="executeAction(item)">{{ item.label }}</button>
          <details v-if="moreSecondary.length" v-menu-dismiss class="ws-more-menu">
            <summary>更多操作</summary>
            <div class="ws-more-items">
              <button v-for="item in moreSecondary" :key="item.canonicalId" type="button" :disabled="Boolean(actionBusy)" @click="executeAction(item)">{{ item.label }}</button>
            </div>
          </details>
        </div>
      </section>

      <WorkspaceStageStrip :items="stageStrip" :done-count="stageDoneCount" :progress-note="stateObj?.progress?.note || ''" @view-diagnostics="shouldSwitchTab('diagnostics')" />

      <WorkspaceFailureCard v-if="failureVm.visible" :vm="failureVm" :can-export="canAccept" :copied-feedback="copiedFeedback"
        @copy="copyDiagnosticsInfo" @view-diagnostics="shouldSwitchTab('diagnostics')" @export="openExportDialog(true)" />

      <div v-if="stateObj?.signoff?.state === 'NEEDS_REVIEW'" class="ws-signoff-banner" data-tone="warn" role="status" data-testid="global-signoff-review">
        <strong>检查或入口配置已变更，当前签验需复核</strong> —— 原签验代次 #{{ stateObj.signoff.signed_check_generation ?? '—' }} 快照保留不可覆盖；请复检并到「验收与签验」对当前代次 #{{ stateObj.signoff.check_generation ?? '—' }} 重新签验。
      </div>

      <nav class="ws-tabs" role="tablist" aria-label="验证工作区标签">
        <button v-for="item in tabDefs" :key="item.key" type="button" role="tab" :data-testid="'ws-tab-' + item.key"
          :aria-selected="tab === item.key" :aria-controls="'ws-panel-' + item.key"
          :disabled="item.disabled" :title="item.disabled ? item.reason : undefined" @click="shouldSwitchTab(item.key)">
          {{ item.label }}<span v-if="item.badge" class="tab-badge">{{ item.badge }}</span>
        </button>
      </nav>

      <WorkspaceOverview v-if="tab === 'overview'"
        :project-id="projectId" :task-id="taskId" :task="task" :attempt="attempt" :deployment="deployment"
        :sandbox="sandbox" :stages="stages" :endpoints="endpoints" :job-detail="jobDetail" :manual="manual"
        :manual-waiting="manualWaiting" :is-engineer="isEngineer" :can-accept="canAccept" :busy="actionBusy"
        :signoff="stateObj?.signoff" :entry-policy="stateObj?.endpoint_summary?.policy || ''"
        :no-web="Boolean(stateObj?.endpoint_summary?.no_web)" :now-ms="nowMs"
        @switch-tab="shouldSwitchTab" @extend-sandbox="extendSandbox" @refresh="refreshNow" />

      <WorkspaceLogs v-else-if="tab === 'logs'"
        :project-id="projectId" :deployment="deployment" :stages="stages" :active-job="jobDetail"
        :can-operate="canAccept" :busy="actionBusy"
        @retry-check="executeAction(actionDesc('retry-check'))" @open-diagnostics="shouldSwitchTab('diagnostics')" />

      <section v-else-if="tab === 'terminal'" id="ws-panel-terminal" class="surface ws-panel" role="tabpanel" aria-label="Guest 终端">
        <header class="panel-head">
          <div><h3>Guest 终端（真实 PTY）</h3><p class="muted small">会话绑定当前验证环境；终端可断开重连，命令经审计与敏感脱敏，关闭页面后后台任务不受影响。</p></div>
          <button v-if="manualWaiting || manual" type="button" class="primary-soft" @click="shouldSwitchTab('acceptance')">打开手工安装记录面板</button>
        </header>
        <p v-if="!canUseTerminal" class="inline-error">终端需要工程师或管理员权限。</p>
        <GuestTerminal v-else-if="sandboxRunning" :project-id="projectId" :sandbox-id="sandbox.id" :enabled="true" />
        <StatePanel v-else title="验证环境未运行" detail="等待 Guest 创建完成后可使用终端。" />
      </section>

      <WorkspaceFiles v-else-if="tab === 'files'" :project-id="projectId" :sandbox="sandbox" :can-write="isEngineer" :user-id="user?.id" />

      <section v-else-if="tab === 'access'" id="ws-panel-access" class="surface ws-panel" role="tabpanel" aria-label="应用访问">
        <ApplicationAccessPanel :project-id="projectId" :sandbox-id="sandbox?.id || null" :sandbox-state="sandbox?.state || ''"
          :attempt-id="attempt?.id || null" :task-id="taskId" :project-role="projectRole || user?.role" :can-manage="canAccept"
          :endpoints="endpoints.length ? endpoints : undefined" :no-web="Boolean(stateObj?.endpoint_summary?.no_web)"
          :entry-policy="stateObj?.endpoint_summary?.policy || ''"
          title="应用入口与访问" description="查看入口分层健康、固定访问地址、本人会话签发与分享授权；HTTP 500/404 不视为健康。"
          @updated="refreshNow" />
      </section>

      <section v-else-if="tab === 'acceptance'" id="ws-panel-acceptance" class="ws-panel" role="tabpanel" aria-label="验收与签验">
        <WorkspaceManual v-if="manualWaiting && manual" :manual="manual" :can-accept="canAccept" :is-engineer="isEngineer"
          :busy="actionBusy" :sandbox-running="sandboxRunning" :convert-result="convertResult"
          @verify="verifyManual" @save="saveManual" @convert="convertManual" @switch-tab="shouldSwitchTab" />
        <WorkspaceAcceptance :project-id="projectId" :deployment="deployment" :signoff="stateObj?.signoff"
          :can-accept="canAccept" :is-engineer="isEngineer" :busy="actionBusy"
          @rerun-checks="executeAction(actionDesc('retry-check'))" @updated="refreshNow" @open-access="openApplication()" @switch-tab="shouldSwitchTab" />
      </section>

      <section v-else-if="tab === 'diagnostics'" id="ws-panel-diagnostics" class="ws-panel" role="tabpanel" aria-label="诊断" data-testid="ws-diagnostics-panel">
        <DiagnosticsCenter :project-id="projectId" :user="user" :project-role="projectRole || user?.role"
          :embedded-task-id="taskId" :embedded-attempt-id="diagnosticsAttemptId" />
      </section>

      <WorkspaceEvidence v-else-if="tab === 'evidence'" :project-id="projectId" :task-id="taskId" :deployment="deployment"
        :reports="reports" :bundle-info="bundleInfo" :attempts="ws.attempts || []" :signoff="stateObj?.signoff"
        :can-accept="canAccept" :busy="actionBusy" @generate-report="generateReport" @refresh="refreshNow" />
    </template>

    <ConfirmDialog v-if="confirmState.message" v-bind="confirmState" @answer="onConfirmAnswer" />

    <dialog ref="newAttemptDialog" class="confirm-dialog" aria-labelledby="ws-new-attempt-title">
      <form class="dialog-form" @submit.prevent="executeTaskAction(actionDesc('new-attempt'), { confirmed: true })">
        <h2 id="ws-new-attempt-title">新建干净验证尝试</h2>
        <p class="muted">将复用已冻结的交付与绑定参数创建独立的新修订（新 attempt）与干净验证环境；旧尝试、历史报告与签验快照均保留不可变。</p>
        <label for="ws-new-attempt-note">确认说明（可选，便于团队理解本次重试原因）</label>
        <input id="ws-new-attempt-note" v-model.trim="newAttemptNote" maxlength="200" placeholder="例如：修复了 HTTP 500 配置后重新验证" />
        <div class="dialog-actions">
          <button type="button" :disabled="actionBusy === 'new-attempt'" @click="newAttemptDialog.close()">取消</button>
          <button type="submit" class="primary" :disabled="Boolean(actionBusy)">确认新建尝试</button>
        </div>
      </form>
    </dialog>

    <dialog ref="exportDialog" class="confirm-dialog ws-modal" aria-labelledby="ws-export-title" @close="exportDialogMounted = false" @cancel.prevent="closeExportDialog">
      <div class="dialog-form">
        <div class="row between">
          <h2 id="ws-export-title">导出任务诊断包</h2>
          <button type="button" class="text-button" @click="closeExportDialog">关闭</button>
        </div>
        <p class="muted">导出内容经过脱敏，下载时会重新校验你的项目权限；创建前请确认分享范围。</p>
        <label v-if="attempt" class="row" style="font-size: 13px">
          <input v-model="exportCurrentOnly" type="checkbox" @change="exportPanelKey += 1" />
          仅导出当前尝试 #{{ attempt.id }}（取消勾选则包含本任务全部尝试）
        </label>
        <ExportPanel v-if="exportDialogMounted" :key="exportPanelKey" :project-id="projectId" :can-export="canAccept"
          initial-mode="task" :initial-task-id="taskId"
          :initial-attempt-ids="exportCurrentOnly && attempt ? [attempt.id] : []" compact />
      </div>
    </dialog>
  </div>
</template>

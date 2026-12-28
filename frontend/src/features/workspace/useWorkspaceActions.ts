import { nextTick, ref, type ComputedRef, type Ref } from 'vue'
import { useRouter } from 'vue-router'
import { api, downloadReport } from '../../api'
import { formatTime } from '../../app/presentation'
import {
  createIdempotentActionExecutor, normalizeActionId, quickOpenTarget,
} from './actions'
import { formatDiagnosticCopyText, type FailureViewModel } from './diagnostics'
import {
  errorCodeOf, isEndpointUnsupported, openEndpointSession, runTaskAction,
} from './wsApi'
import type { ActionDescriptor, EndpointRow, WorkspaceState } from './types'

export interface WorkspaceActionsContext {
  projectId: Ref<number> | ComputedRef<number> | number
  taskId: ComputedRef<number>
  deployment: ComputedRef<Record<string, any> | null>
  attempt: ComputedRef<Record<string, any> | null>
  sandbox: ComputedRef<Record<string, any> | null>
  manual: ComputedRef<Record<string, any> | null>
  reports: ComputedRef<Array<Record<string, any>>>
  endpoints: ComputedRef<EndpointRow[]>
  stateObj: ComputedRef<WorkspaceState | null>
  failureVm: ComputedRef<FailureViewModel>
  taskTitle: ComputedRef<string>
  activeJobId: ComputedRef<number | null>
  isEngineer: ComputedRef<boolean>
  canAccept: ComputedRef<boolean>
  refreshNow: () => Promise<unknown>
  switchTab: (key: string) => void
  loadJob: (jobId: number) => Promise<void>
  setExtraJobId: (jobId: number | null) => void
  canUseDiagnosisRoute?: boolean
}

export function actionDesc(id: string): ActionDescriptor {
  return { id, canonicalId: normalizeActionId(id), kind: 'api-task-action', label: id, reason: '', tab: null, known: true, isFallback: false }
}

export function useWorkspaceActions(ctx: WorkspaceActionsContext) {
  const router = useRouter()
  const projectId = () => (typeof ctx.projectId === 'number' ? ctx.projectId : ctx.projectId.value)

  const actionBusy = ref('')
  const actionError = ref('')
  const actionErrorRequestId = ref('')
  const actionNotice = ref('')
  const copiedFeedback = ref('')
  const recoveryAckRequired = ref(false)
  const rerunInstallBlocked = ref(false)
  const popupFallback = ref<{ url: string; name: string } | null>(null)
  const convertResult = ref<Record<string, any> | null>(null)

  const confirmState = ref({ message: '', title: '', confirmLabel: '' })
  let pendingConfirmDesc: ActionDescriptor | null = null
  const newAttemptDialog = ref<HTMLDialogElement | null>(null)
  const newAttemptNote = ref('')

  const exportDialog = ref<HTMLDialogElement | null>(null)
  const exportDialogMounted = ref(false)
  const exportCurrentOnly = ref(true)
  const exportPanelKey = ref(0)

  const executors = new Map<string, ReturnType<typeof createIdempotentActionExecutor<[Record<string, any>], any>>>()

  async function invokeTaskAction(actionName: string, body: Record<string, any>): Promise<any> {
    try {
      return await runTaskAction(projectId(), ctx.taskId.value, actionName, body)
    } catch (err: any) {
      if (!isEndpointUnsupported(err)) throw err
      // 旧后端未上线统一 /actions 端点（404/405）时回退原接口，沿用同一 request_key
      if (actionName === 'retry-check' && ctx.deployment.value) return api.rerunChecks(projectId(), ctx.deployment.value.id)
      if (actionName === 'resume') return api.resumeOrchestration(projectId(), ctx.taskId.value, body)
      if (actionName === 'orchestrate' || actionName === 'new-attempt') return api.orchestrate(projectId(), ctx.taskId.value, body)
      if (actionName === 'cancel' && ctx.activeJobId.value) return api.cancelJob(ctx.activeJobId.value)
      throw err
    }
  }

  function getExecutor(actionName: string) {
    if (!executors.has(actionName)) {
      executors.set(actionName, createIdempotentActionExecutor<[Record<string, any>], any>((requestKey, extra = {}) => {
        const body: Record<string, any> = { request_key: requestKey }
        if (typeof ctx.stateObj.value?.state_revision === 'number') body.expected_state_revision = ctx.stateObj.value.state_revision
        if (extra.acknowledge_recovery) body.acknowledge_recovery = true
        return invokeTaskAction(actionName, body)
      }))
    }
    return executors.get(actionName)!
  }

  function askConfirm(desc: ActionDescriptor, message: string, title: string, confirmLabel: string) {
    pendingConfirmDesc = desc
    confirmState.value = { message, title, confirmLabel }
  }

  async function onConfirmAnswer(confirmed: boolean) {
    const desc = pendingConfirmDesc
    confirmState.value = { message: '', title: '', confirmLabel: '' }
    pendingConfirmDesc = null
    if (confirmed && desc) await runApiAction(desc, { confirmed: true })
  }

  async function openExportDialog(currentOnly = true) {
    exportCurrentOnly.value = currentOnly
    exportPanelKey.value += 1
    exportDialogMounted.value = true
    await nextTick()
    if (exportDialog.value && !exportDialog.value.open) exportDialog.value.showModal()
  }

  function closeExportDialog() {
    exportDialog.value?.close()
    exportDialogMounted.value = false
  }

  function executeAction(desc: ActionDescriptor, opts: Record<string, any> = {}) {
    if (!desc || actionBusy.value) return
    actionError.value = ''
    actionErrorRequestId.value = ''
    actionNotice.value = ''
    popupFallback.value = null

    switch (desc.kind) {
      case 'open-app':
        return void openApplication()
      case 'export-diagnostics':
        return void openExportDialog(true)
      case 'external-diagnostics':
        return void router.push({
          name: 'diagnostics', params: { projectId: projectId() },
          query: { task_id: ctx.taskId.value, attempt_id: ctx.attempt.value?.id || undefined },
        })
      case 'generate-report':
        return void generateReport()
      case 'download-report':
        return void downloadLatestReport()
      case 'manual-verify':
        return void verifyManual()
      case 'convert-recipe':
        ctx.switchTab('acceptance')
        actionNotice.value = '请在下方「转为可复用配方草稿」审阅命令步骤后保存生成配方。'
        return
      case 'orchestrate':
      case 'api-task-action':
        return void executeTaskAction(desc, opts)
      default:
        break
    }

    if (desc.tab) {
      if (!desc.known) actionNotice.value = '该动作暂未在本页直接映射，请前往诊断中心查看处理建议。'
      ctx.switchTab(desc.tab)
      return
    }
    if (desc.canonicalId === 'preflight') {
      actionBusy.value = 'preflight'
      api.preflight(projectId(), ctx.taskId.value, {})
        .then(() => { actionNotice.value = '已触发静态兼容性预检。'; return ctx.refreshNow() })
        .catch(() => router.push({ name: 'validation-new', params: { projectId: projectId() }, query: { task: ctx.taskId.value } }))
        .finally(() => { actionBusy.value = '' })
      return
    }
    actionNotice.value = '请前往诊断中心查看该动作的处理建议。'
    ctx.switchTab('diagnostics')
  }

  async function executeTaskAction(desc: ActionDescriptor, opts: Record<string, any> = {}) {
    const action = desc.canonicalId
    if (action === 'rerun-install' && !opts.confirmed) {
      askConfirm(desc, '重跑安装只在环境干净、尚未执行不可逆安装时允许；已安装失败的现场请新建干净尝试（new-attempt）。确认在当前尝试重跑安装？', '确认重跑安装', '确认重跑安装')
      return
    }
    if (action === 'new-attempt' && !opts.confirmed) {
      newAttemptNote.value = ''
      await nextTick()
      newAttemptDialog.value?.showModal()
      return
    }
    if (action === 'cancel' && !opts.confirmed) {
      askConfirm(desc, '确认取消当前任务？正在执行的 Job 将收到取消请求，已上传文件与历史记录保留供追溯。', '确认取消任务', '确认取消')
      return
    }
    await runApiAction(desc, opts)
  }

  async function runApiAction(desc: ActionDescriptor, opts: Record<string, any> = {}) {
    const action = desc.canonicalId
    if (actionBusy.value) return
    actionBusy.value = action
    actionError.value = ''
    actionErrorRequestId.value = ''
    try {
      if (action === 'resume') {
        await getExecutor('resume').run({ acknowledge_recovery: Boolean(opts.acknowledge_recovery) })
        recoveryAckRequired.value = false
        actionNotice.value = '已提交恢复编排；平台按持久状态继续未完成阶段，不重复已完成的安装。'
      } else if (action === 'retry-check') {
        const res = await getExecutor('retry-check').run({})
        if (res?.job_id) { ctx.setExtraJobId(res.job_id); await ctx.loadJob(res.job_id) }
        actionNotice.value = res?.job_id ? `已提交重新检查任务 #${res.job_id}（新代次），不会重复安装。` : '已提交检查复检（新检查代次），不会重复安装。'
      } else if (action === 'retry-endpoint') {
        await getExecutor('retry-endpoint').run({})
        actionNotice.value = '已提交应用入口重新探测与访问检查。'
      } else if (action === 'rerun-install') {
        await getExecutor('rerun-install').run({})
        rerunInstallBlocked.value = false
        actionNotice.value = '已提交干净环境重跑安装。'
      } else if (action === 'new-attempt') {
        await getExecutor('new-attempt').run({})
        newAttemptDialog.value?.close()
        actionNotice.value = '已提交新建尝试（独立修订与干净环境），历史尝试与报告保持不变。'
        ctx.switchTab('overview')
      } else if (action === 'cancel') {
        await getExecutor('cancel').run({})
        actionNotice.value = '已提交取消请求，后台将逐步停止执行。'
      } else if (action === 'orchestrate') {
        await getExecutor('orchestrate').run({})
        actionNotice.value = '已提交验证编排执行。'
        ctx.switchTab('overview')
      }
      await ctx.refreshNow()
    } catch (err: any) {
      const code = errorCodeOf(err)
      const status = err?.status
      actionErrorRequestId.value = err?.requestId || ''
      if (code === 'NOTHING_TO_RESUME') {
        actionNotice.value = '当前尝试已完成，无需恢复。'
      } else if (code === 'ATTEMPT_RUNNING') {
        actionNotice.value = '已有任务正在执行中，请勿重复提交，可稍后刷新查看进度。'
        await ctx.refreshNow()
      } else if (code === 'ACKNOWLEDGE_RECOVERY_REQUIRED') {
        recoveryAckRequired.value = true
        actionNotice.value = '存在执行结果不确定的步骤：请核对现场后点击确认，再继续恢复。'
      } else if (code === 'RERUN_INSTALL_REQUIRES_NEW_ATTEMPT') {
        rerunInstallBlocked.value = true
        actionError.value = `${err?.message || '当前环境已执行非幂等安装，不能直接重跑安装。'} 建议新建干净尝试。`
      } else {
        actionError.value = err?.message || '动作执行失败'
      }
      if (status === 409 || code === 'STALE_STATE_REVISION') {
        executors.get(action)?.reset()
        await ctx.refreshNow()
      }
    } finally {
      actionBusy.value = ''
    }
  }

  async function openApplication(ep?: EndpointRow | null) {
    const target = ep || quickOpenTarget(ctx.stateObj.value, ctx.endpoints.value, ctx.sandbox.value?.state || '') || ctx.endpoints.value[0] || null
    if (!target) {
      ctx.switchTab('access')
      actionNotice.value = '请先在「应用访问」添加或确认应用入口。'
      return
    }
    actionBusy.value = 'open-application'
    actionError.value = ''
    try {
      const ticket = await openEndpointSession(projectId(), target.id)
      const url = ticket.launchUrl || ticket.stableUrl
      const win = url ? window.open(url, '_blank', 'noopener,noreferrer') : null
      if (!win && url) popupFallback.value = { url, name: target.name || `端口 ${target.port}` }
      else actionNotice.value = `已为本人建立「${target.name}」应用会话。`
    } catch (failure: any) {
      actionError.value = failure.message || '打开应用失败'
      actionErrorRequestId.value = failure.requestId || ''
    } finally {
      actionBusy.value = ''
    }
  }

  async function generateReport() {
    if (!ctx.deployment.value || actionBusy.value) return
    actionBusy.value = 'report'
    actionError.value = ''
    actionErrorRequestId.value = ''
    try {
      const result = await api.createReport(projectId(), ctx.deployment.value.id)
      actionNotice.value = `报告 v${result.version} 已生成（${result.verdict}）；未完成必测与当前代次签验时仅为未完成/诊断报告。`
      await ctx.refreshNow()
      ctx.switchTab('evidence')
    } catch (failure: any) {
      actionError.value = failure.message
      actionErrorRequestId.value = failure.requestId || ''
    } finally { actionBusy.value = '' }
  }

  async function downloadLatestReport() {
    const row = ctx.reports.value[0]
    if (!row) { ctx.switchTab('evidence'); actionNotice.value = '尚未生成可下载的报告。'; return }
    actionError.value = ''
    try { await downloadReport(projectId(), row.id, row.version) }
    catch (failure: any) { actionError.value = failure.message; actionErrorRequestId.value = failure.requestId || '' }
  }

  async function extendSandbox() {
    if (!ctx.sandbox.value || actionBusy.value) return
    actionBusy.value = 'extend'
    actionError.value = ''
    try {
      const updated = await api.extendSandbox(projectId(), ctx.sandbox.value.id, { ttl_hours: 12 })
      actionNotice.value = `已延长环境有效期至 ${formatTime(updated.expires_at)}（+12 小时，需工程师权限）。`
      await ctx.refreshNow()
    } catch (failure: any) {
      actionError.value = failure.message
      actionErrorRequestId.value = failure.requestId || ''
    } finally { actionBusy.value = '' }
  }

  async function verifyManual() {
    if (!ctx.manual.value || actionBusy.value) return
    actionBusy.value = 'manual-verify'
    actionError.value = ''
    actionErrorRequestId.value = ''
    try {
      await api.verifyManual(projectId(), ctx.manual.value.id)
      actionNotice.value = '已执行复检（复采 + 应用入口真实探测）；结果仅为探索/诊断记录。'
      await ctx.refreshNow()
    } catch (failure: any) {
      actionError.value = failure.message
      actionErrorRequestId.value = failure.requestId || ''
    } finally { actionBusy.value = '' }
  }

  async function saveManual(payload: { steps: Array<Record<string, any>>; notes: string }) {
    if (!ctx.manual.value || actionBusy.value) return
    actionBusy.value = 'manual-save'
    actionError.value = ''
    try {
      await api.patchManual(projectId(), ctx.manual.value.id, { steps: payload.steps, notes: payload.notes })
      actionNotice.value = '已保存手工会话步骤与备注。'
      await ctx.refreshNow()
    } catch (failure: any) {
      actionError.value = failure.message
      actionErrorRequestId.value = failure.requestId || ''
    } finally { actionBusy.value = '' }
  }

  async function convertManual(payload: { name: string; service: string; steps: Array<{ name: string; command: string }> }) {
    if (!ctx.manual.value || actionBusy.value) return
    if (!ctx.isEngineer.value) { actionError.value = '转为可复用配方草稿需要工程师或管理员权限。'; return }
    actionBusy.value = 'manual-convert'
    actionError.value = ''
    try {
      const created = await api.convertManual(projectId(), ctx.manual.value.id, payload)
      convertResult.value = created
      actionNotice.value = `已生成配方草稿 #${created?.recipe_id}（需审阅并在干净 Guest 重放）。`
    } catch (failure: any) {
      actionError.value = failure.message
      actionErrorRequestId.value = failure.requestId || ''
    } finally { actionBusy.value = '' }
  }

  async function copyDiagnosticsInfo() {
    const vm = ctx.failureVm.value
    const text = formatDiagnosticCopyText({
      taskId: ctx.taskId.value, taskTitle: ctx.taskTitle.value,
      attemptId: ctx.attempt.value?.id ?? null, attemptRevision: ctx.attempt.value?.revision ?? null,
      stage: vm.stage, errorCode: vm.errorCode, requestId: vm.requestId,
      failureClass: vm.failureClass, message: vm.message, traceId: vm.traceId,
    })
    try {
      if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text)
      else throw new Error('no clipboard')
      copiedFeedback.value = '已复制诊断信息'
    } catch {
      try {
        const area = document.createElement('textarea')
        area.value = text
        document.body.appendChild(area)
        area.select()
        document.execCommand('copy')
        area.remove()
        copiedFeedback.value = '已复制诊断信息'
      } catch { copiedFeedback.value = '剪贴板不可用，请手动复制上方 request_id' }
    }
  }

  function resetForTaskSwitch() {
    actionError.value = ''
    actionErrorRequestId.value = ''
    actionNotice.value = ''
    recoveryAckRequired.value = false
    rerunInstallBlocked.value = false
    popupFallback.value = null
    executors.forEach(ex => ex.reset())
  }

  return {
    actionBusy, actionError, actionErrorRequestId, actionNotice, copiedFeedback,
    recoveryAckRequired, rerunInstallBlocked, popupFallback, convertResult,
    confirmState, onConfirmAnswer, newAttemptDialog, newAttemptNote,
    exportDialog, exportDialogMounted, exportCurrentOnly, exportPanelKey, openExportDialog, closeExportDialog,
    actionDesc, executeAction, executeTaskAction, runApiAction, openApplication, generateReport,
    extendSandbox, verifyManual, saveManual, convertManual, copyDiagnosticsInfo, resetForTaskSwitch,
  }
}

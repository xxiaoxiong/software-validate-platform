import { STAGE_FULL_LABELS } from './actions'
import type { FailureInfo, StageRow, WorkspaceState } from './types'

export interface DiagnosticCopyContext {
  taskId: number | null | undefined
  taskTitle?: string
  attemptId?: number | null
  attemptRevision?: number | null
  stage?: string | null
  errorCode?: string | null
  requestId?: string | null
  failureClass?: string | null
  message?: string | null
  traceId?: string | null
  jobId?: number | null
}

export interface FailureViewModel {
  visible: boolean
  failureClass: string
  failureClassLabel: string
  errorCode: string
  stage: string
  stageLabel: string
  message: string
  recoveryHint: string
  recoverable: boolean
  requestId: string
  traceId: string
}

function pickString(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value.trim()
  }
  return ''
}

export function extractRequestId(...sources: unknown[]): string {
  for (const source of sources) {
    if (!source || typeof source !== 'object') continue
    const obj = source as Record<string, unknown>
    const direct = pickString(obj.request_id, obj.requestId)
    if (direct) return direct
    if (obj.error && typeof obj.error === 'object') {
      const nested = pickString((obj.error as Record<string, unknown>).request_id, (obj.error as Record<string, unknown>).requestId)
      if (nested) return nested
    }
    if (obj.details && typeof obj.details === 'object') {
      const nested = pickString((obj.details as Record<string, unknown>).request_id)
      if (nested) return nested
    }
  }
  return ''
}

export function extractStageErrorMessage(stage: StageRow | null | undefined): string {
  if (!stage?.error) return ''
  if (typeof stage.error === 'string') return stage.error
  return stage.error.message || ''
}

export function extractStageErrorCode(stage: StageRow | null | undefined): string {
  if (!stage?.error || typeof stage.error === 'string') return ''
  return stage.error.error_code || ''
}

const FAILURE_AGGREGATES = new Set(['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'])

export function buildFailureViewModel(input: {
  state?: WorkspaceState | null
  stages?: StageRow[]
  failureEvent?: Record<string, unknown> | null
  actionErrorRequestId?: string
}): FailureViewModel {
  const { state, stages = [], failureEvent } = input
  const failure: FailureInfo | null | undefined = state?.failure
  const problemStage = stages.find(row => ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(row.state))
    || stages.find(row => row.state === 'CANCELLED' && row.stage !== 'precheck')
  const aggregateFailed = Boolean(state?.aggregate_state && FAILURE_AGGREGATES.has(state.aggregate_state))

  const requestId = extractRequestId(
    failure,
    problemStage?.error && typeof problemStage.error === 'object' ? problemStage.error : null,
    problemStage,
    failureEvent,
    input.actionErrorRequestId ? { request_id: input.actionErrorRequestId } : null,
  )
  const stageKey = failure?.stage || problemStage?.stage || ''
  const errorCode = failure?.error_code || extractStageErrorCode(problemStage)
    || (typeof failureEvent?.error_code === 'string' ? failureEvent.error_code : '')
  const failureClass = failure?.failure_class || ''
  const message = failure?.message || extractStageErrorMessage(problemStage)
    || (typeof failureEvent?.message === 'string' ? failureEvent.message : '')

  return {
    visible: Boolean(failure?.error_code || failure?.failure_class || failure?.message || problemStage || aggregateFailed),
    failureClass,
    failureClassLabel: failureClass ? (failureClassLabel(failureClass)) : '执行失败/阻断',
    errorCode,
    stage: stageKey,
    stageLabel: stageKey ? (STAGE_FULL_LABELS[stageKey] || stageKey) : '',
    message,
    recoveryHint: failure?.recovery_hint || problemStage?.recovery_hint || '',
    recoverable: failure?.recoverable !== undefined ? Boolean(failure.recoverable) : Boolean(problemStage && problemStage.state !== 'CANCELLED'),
    requestId,
    traceId: typeof failureEvent?.trace_id === 'string' ? failureEvent.trace_id : '',
  }
}

function failureClassLabel(code: string): string {
  const map: Record<string, string> = {
    environment: '环境/沙箱问题', capacity: '容量或配额不足', transfer: '交付传输或校验问题',
    dependency: '缺少运行依赖', install: '软件安装失败', health: '自动检查未通过',
    endpoint: '应用入口未就绪', gateway: '网关或中继通道异常', auth: '认证或会话问题',
    permission: '权限不足', storage: '存储读写异常', platform: '平台执行异常', business: '业务验收未通过',
  }
  return map[code] || code
}

/** 一键复制的诊断关联信息（脱敏 JSON，含任务/尝试/阶段/错误码/request_id） */
export function buildDiagnosticCopyPayload(ctx: DiagnosticCopyContext): Record<string, unknown> {
  return {
    task_id: ctx.taskId ?? null,
    task_title: ctx.taskTitle || undefined,
    attempt_id: ctx.attemptId ?? null,
    attempt_revision: ctx.attemptRevision ?? undefined,
    stage: ctx.stage || '',
    stage_label: ctx.stage ? (STAGE_FULL_LABELS[ctx.stage] || ctx.stage) : '',
    failure_class: ctx.failureClass || '',
    error_code: ctx.errorCode || '',
    request_id: ctx.requestId || '',
    trace_id: ctx.traceId || undefined,
    job_id: ctx.jobId ?? undefined,
    message: ctx.message || '',
    copied_at: new Date().toISOString(),
  }
}

export function formatDiagnosticCopyText(ctx: DiagnosticCopyContext): string {
  const payload = buildDiagnosticCopyPayload(ctx)
  const clean = Object.fromEntries(Object.entries(payload).filter(([, v]) => v !== undefined))
  return JSON.stringify(clean, null, 2)
}

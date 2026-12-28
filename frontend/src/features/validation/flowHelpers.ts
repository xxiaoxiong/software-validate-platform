export interface EntrypointItem {
  name: string
  port: number
  protocol: string
  path: string
  required?: boolean
  expect_status?: number[]
  health_path?: string
}

export interface CommandItem {
  name: string
  command: string
  cwd: string
  run_as: string
  timeout_seconds: number
  expected_exit_code: number
  required: boolean
}

export interface DraftShape {
  snapshot_id: number | null
  diagnostic: boolean
  bundle_id: number | null
  deploy_mode: string
  compose_file: string
  env_file: string
  compose_project_name: string
  entrypoints: EntrypointItem[]
  script_path: string
  interpreter: string
  script_args: string
  script_cwd: string
  script_run_as: string
  script_timeout_seconds: number
  commands: CommandItem[]
  variables: Record<string, unknown>
  checks: unknown
  service: string
  template_id: number | null
  node_id: number | null
  contract_version_id: number | null
  recipe_id: number | null
  ttl_hours: number
  non_web: boolean
  endpoint_policy: string
  [key: string]: unknown
}

export function defaultDraftShape(): DraftShape {
  return {
    snapshot_id: null, diagnostic: false, bundle_id: null, deploy_mode: '',
    compose_file: '', env_file: '', compose_project_name: '',
    entrypoints: [],
    script_path: '', interpreter: 'bash', script_args: '', script_cwd: '', script_run_as: 'guest', script_timeout_seconds: 1800,
    commands: [], variables: {}, checks: null, service: '',
    template_id: null, node_id: null, contract_version_id: null, recipe_id: null, ttl_hours: 12,
    non_web: false, endpoint_policy: 'required',
  }
}

export interface DraftDiffRow {
  key: string
  local: string
  remote: string
  changed: boolean
}

export function computeDraftDiff(local: Record<string, unknown>, remote: Record<string, unknown>): DraftDiffRow[] {
  const keys = new Set([...Object.keys(local || {}), ...Object.keys(remote || {})])
  const rows: DraftDiffRow[] = []
  for (const key of [...keys].sort()) {
    const l = JSON.stringify(local?.[key] ?? null)
    const r = JSON.stringify(remote?.[key] ?? null)
    rows.push({ key, local: l, remote: r, changed: l !== r })
  }
  return rows
}

export interface ConfirmFlowDeps {
  isDirty: () => boolean
  isPreflightFreshAndReady: () => boolean
  saveDraft: () => Promise<boolean>
  runPreflight: () => Promise<Record<string, unknown> | null>
  submitOrchestrate: (acknowledgeRisks: boolean, confirmNote: string) => Promise<unknown>
  getSaveError: () => string
}

/**
 * B09 “一次确认”且绝不跳过有效预检：
 * 若本地草稿有未保存改动或预检已过期/未就绪检查，自动先保存→预检；只有预检 ready 才立即提交编排。
 * 同一次提交使用调用方提供的持久 confirmRequestKey（由父级按草稿修订缓存），重复点击/网络重试由服务端幂等返回同一 attempt/job。
 */
export async function runSingleConfirmFlow(
  deps: ConfirmFlowDeps,
  options: { acknowledgeRisks: boolean; confirmNote: string; hasUnacknowledgedRisks: boolean },
): Promise<{ submitted: boolean; stage: string; message?: string }> {
  if (!deps.isDirty() && deps.isPreflightFreshAndReady()) {
    await deps.submitOrchestrate(options.acknowledgeRisks, options.confirmNote)
    return { submitted: true, stage: 'submitted' }
  }
  const saved = await deps.saveDraft()
  if (!saved) {
    return { submitted: false, stage: 'save', message: deps.getSaveError() || '草稿保存失败，请处理后重试。' }
  }
  const preflight = await deps.runPreflight()
  if (!preflight) {
    return { submitted: false, stage: 'preflight', message: '未能获取最新预检结果，请稍后重试。' }
  }
  const ready = Boolean(preflight.ready || preflight.can_confirm) && preflight.stale !== true
  if (!ready) {
    const count = Array.isArray(preflight.blockers) ? preflight.blockers.length : 0
    return { submitted: false, stage: 'preflight_blocked', message: `最新预检仍有 ${count} 个阻断项，请处理后再确认。` }
  }
  if (options.hasUnacknowledgedRisks && !options.acknowledgeRisks) {
    return { submitted: false, stage: 'risk_ack', message: '预检存在风险项，请先勾选确认已知悉风险后再提交。' }
  }
  await deps.submitOrchestrate(options.acknowledgeRisks, options.confirmNote)
  return { submitted: true, stage: 'submitted_after_recheck' }
}

export function buildOrchestrateBody(options: {
  draftRevision: number
  requestKey: string
  confirmNote: string
  acknowledgeRisks: boolean
  templateId: number | null
  nodeId?: number | null
  ttlHours: number
  diagnostic: boolean
}) {
  const body: Record<string, unknown> = {
    draft_revision: options.draftRevision,
    request_key: options.requestKey,
    confirm_note: options.confirmNote || '',
    acknowledge_risks: Boolean(options.acknowledgeRisks),
    template_id: options.templateId || null,
    ttl_hours: options.ttlHours || 12,
  }
  if (options.nodeId) body.node_id = options.nodeId
  if (options.diagnostic) body.diagnostic = true
  return body
}

import { describe, expect, it, vi } from 'vitest'
import { buildOrchestrateBody, computeDraftDiff, runSingleConfirmFlow } from './flowHelpers'

describe('一次确认流程与草稿冲突辅助（B09/B14）', () => {
  it('预检新鲜且就绪时直接提交一次，不重复多余保存', async () => {
    const order: string[] = []
    const res = await runSingleConfirmFlow({
      isDirty: () => false,
      isPreflightFreshAndReady: () => true,
      saveDraft: async () => { order.push('save'); return true },
      runPreflight: async () => { order.push('preflight'); return { ready: true } },
      submitOrchestrate: async () => { order.push('submit') },
      getSaveError: () => '',
    }, { acknowledgeRisks: false, confirmNote: '确认', hasUnacknowledgedRisks: false })
    expect(res.submitted).toBe(true)
    expect(order).toEqual(['submit'])
  })

  it('草稿 dirty 时一次点击自动按顺序执行 保存→预检→提交；预检有阻断或风险未确认不提交', async () => {
    const order: string[] = []
    const deps = {
      isDirty: () => true,
      isPreflightFreshAndReady: () => false,
      saveDraft: async () => { order.push('save'); return true },
      runPreflight: async () => { order.push('preflight'); return { ready: true, blockers: [] } },
      submitOrchestrate: async () => { order.push('submit') },
      getSaveError: () => '',
    }
    const ok = await runSingleConfirmFlow(deps, { acknowledgeRisks: false, confirmNote: '', hasUnacknowledgedRisks: false })
    expect(ok.submitted).toBe(true)
    expect(order).toEqual(['save', 'preflight', 'submit'])

    order.length = 0
    const riskBlocked = await runSingleConfirmFlow(deps, { acknowledgeRisks: false, confirmNote: '', hasUnacknowledgedRisks: true })
    expect(riskBlocked.submitted).toBe(false)
    expect(riskBlocked.stage).toBe('risk_ack')
    expect(order).toEqual(['save', 'preflight'])

    const blockedDeps = { ...deps, runPreflight: async () => ({ ready: false, blockers: [{ code: 'x' }] }) }
    const blocked = await runSingleConfirmFlow(blockedDeps, { acknowledgeRisks: true, confirmNote: '', hasUnacknowledgedRisks: false })
    expect(blocked.submitted).toBe(false)
    expect(blocked.stage).toBe('preflight_blocked')
  })

  it('编排请求体严格只含后端 OrchestrateBody 允许字段', () => {
    const body = buildOrchestrateBody({
      draftRevision: 5, requestKey: 'cfm_12345678', confirmNote: 'ok', acknowledgeRisks: true,
      templateId: 3, nodeId: 4, ttlHours: 12, diagnostic: true,
    })
    const allowed = new Set(['draft_revision', 'request_key', 'confirm_note', 'acknowledge_risks', 'template_id', 'node_id', 'ttl_hours', 'diagnostic'])
    for (const key of Object.keys(body)) expect(allowed.has(key)).toBe(true)
    expect(/^[A-Za-z0-9_-]{8,64}$/.test(String(body.request_key))).toBe(true)
  })

  it('字段差异计算准确挑出本地与远端不同的键', () => {
    const rows = computeDraftDiff({ snapshot_id: 1, ttl_hours: 12 }, { snapshot_id: 2, ttl_hours: 12 })
    expect(rows.filter(r => r.changed).map(r => r.key)).toEqual(['snapshot_id'])
  })
})

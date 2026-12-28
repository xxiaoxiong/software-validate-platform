import { describe, expect, it, vi } from 'vitest'
import {
  createIdempotentActionExecutor,
  formatEndpointLayerSummary,
  normalizeActionId,
  primaryActionDescriptor,
  resolveActionHandlerKind,
  secondaryActionDescriptors,
} from './actions'
import type { WorkspaceState } from './types'

describe('幂等动作执行器 createIdempotentActionExecutor（A04/A05）', () => {
  it('网络超时/断开错误重试复用同一 request_key，成功后新意图使用不同 key', async () => {
    let seq = 0
    const keyFactory = () => `ws_key_${String(++seq).padStart(8, '0')}`
    const seenKeys: string[] = []
    let calls = 0
    const executor = createIdempotentActionExecutor(async key => {
      calls += 1
      seenKeys.push(key)
      if (calls === 1) {
        const err = new TypeError('network timeout') as TypeError & { status?: number }
        throw err
      }
      if (calls === 2) {
        throw Object.assign(new Error('服务暂不可用'), { status: 503 })
      }
      return { ok: true, duplicate: calls === 3 }
    }, { keyFactory })

    await expect(executor.run()).rejects.toThrow('network timeout')
    expect(executor.currentKey()).toBe(seenKeys[0])

    await expect(executor.run()).rejects.toThrow('服务暂不可用')
    expect(seenKeys[0]).toBe(seenKeys[1])

    await expect(executor.run()).resolves.toEqual({ ok: true, duplicate: true })
    expect(seenKeys).toHaveLength(3)
    expect(seenKeys[2]).toBe(seenKeys[0])
    expect(executor.currentKey()).toBeNull()

    await executor.run()
    expect(seenKeys[3]).not.toBe(seenKeys[0])
  })

  it('业务 4xx/409 明确拒绝后清除 key，下一次点击使用新 key', async () => {
    let seq = 0
    let calls = 0
    const keys: string[] = []
    const executor = createIdempotentActionExecutor(async key => {
      calls += 1
      keys.push(key)
      if (calls === 1) throw Object.assign(new Error('已有任务正在执行中'), { status: 409, code: 'ATTEMPT_RUNNING' })
      return { ok: true }
    }, { keyFactory: () => `ws_biz_${String(++seq).padStart(8, '0')}` })

    await expect(executor.run()).rejects.toMatchObject({ status: 409 })
    expect(executor.currentKey()).toBeNull()
    await executor.run()
    expect(keys).toHaveLength(2)
    expect(keys[1]).not.toBe(keys[0])
  })

  it('默认生成的 key 符合 ^[A-Za-z0-9_-]{8,64}$ 契约', async () => {
    const keys: string[] = []
    const executor = createIdempotentActionExecutor(async key => { keys.push(key); return null })
    await executor.run()
    expect(keys[0]).toMatch(/^[A-Za-z0-9_-]{8,64}$/)
  })
})

describe('入口分层摘要 formatEndpointLayerSummary（B12/F03/F04/D14）', () => {
  it('HTTP 200 且 REACHABLE、环境运行、未撤销时可打开', () => {
    const s = formatEndpointLayerSummary({
      id: 1, probe_status: 'REACHABLE', access_state: 'active', entry_ready: true,
      access: { url: 'http://app.verify.local/' },
      probe_detail: { http_status: 200, next_step: '', layers: [{ layer: 'guest_http', status: 'PASS', detail: 'HTTP 200' }] },
    }, { sandboxState: 'RUNNING' })
    expect(s.canOpen).toBe(true)
    expect(s.entryReady).toBe(true)
    expect(s.httpStatus).toBe(200)
    expect(s.stableUrl).toBe('http://app.verify.local/')
    expect(s.statusLabel).not.toContain('可直接访问')
  })

  it('HTTP 500 HTTP_UNHEALTHY 不可打开，即使旧后端误标 REACHABLE 也拦截', () => {
    for (const status of ['HTTP_UNHEALTHY', 'REACHABLE']) {
      const s = formatEndpointLayerSummary({
        id: 2, probe_status: status, access_state: 'active',
        access: { url: 'http://app.verify.local/' },
        probe_detail: { http_status: 500, layers: [{ layer: 'guest_http', status: 'PASS', detail: '返回 HTTP 500' }, { layer: 'health', status: 'FAIL', detail: 'HTTP 500 不健康' }] },
      }, { sandboxState: 'RUNNING' })
      expect(s.canOpen).toBe(false)
      expect(s.entryReady).toBe(false)
      expect(s.tone).toBe('bad')
      expect(s.statusLabel).toContain('HTTP 不健康')
      expect(s.statusLabel).not.toContain('可直接访问')
      expect(s.failedLayers).toContain('健康策略')
    }
  })

  it('HTTP 404 不健康不可打开', () => {
    const s = formatEndpointLayerSummary({
      id: 3, probe_status: 'HTTP_UNHEALTHY', access_state: 'active',
      probe_detail: { http_status: 404, next_step: '检查入口路径' },
    }, { sandboxState: 'RUNNING' })
    expect(s.canOpen).toBe(false)
    expect(s.httpStatus).toBe(404)
    expect(s.nextStep).toBe('检查入口路径')
  })

  it('HTTP 302 / AUTH_OR_REDIRECT 提示需认证跳转，不当成健康可访问', () => {
    const s = formatEndpointLayerSummary({
      id: 4, probe_status: 'AUTH_OR_REDIRECT', access_state: 'active', entry_ready: false,
      probe_detail: { http_status: 302 },
    }, { sandboxState: 'RUNNING' })
    expect(s.canOpen).toBe(false)
    expect(s.entryReady).toBe(false)
    expect(s.tone).toBe('warn')
    expect(s.statusLabel).toContain('需认证或跳转')
  })

  it('访问已撤销或环境停止时即使探测过也不可打开', () => {
    const revoked = formatEndpointLayerSummary({
      id: 5, probe_status: 'REACHABLE', access_state: 'revoked',
      access: { url: 'http://app.verify.local/' }, probe_detail: { http_status: 200 },
    }, { sandboxState: 'RUNNING' })
    expect(revoked.revoked).toBe(true)
    expect(revoked.canOpen).toBe(false)
    expect(revoked.accessLabel).toBe('已撤销')

    const stopped = formatEndpointLayerSummary({
      id: 6, probe_status: 'REACHABLE', access_state: 'active',
      access: { url: 'http://app.verify.local/' }, probe_detail: { http_status: 200 },
    }, { sandboxState: 'STOPPED' })
    expect(stopped.canOpen).toBe(false)
  })

  it('非 Web 类型与空入口绝不输出可直接访问', () => {
    const nonWeb = formatEndpointLayerSummary({ id: 7, entry_kind: 'non_web', probe_status: 'REACHABLE' }, { sandboxState: 'RUNNING' })
    expect(nonWeb.noWeb).toBe(true)
    expect(nonWeb.canOpen).toBe(false)
    expect(nonWeb.statusLabel).toContain('非 Web')
    expect(nonWeb.nextStep).toContain('自动检查')

    const empty = formatEndpointLayerSummary(null, { noWeb: true })
    expect(empty.canOpen).toBe(false)
    expect(empty.noWeb).toBe(true)
    expect(JSON.stringify(empty)).not.toContain('可直接访问')
  })
})

describe('服务端 state 主 CTA 与动作映射（B10/B15）', () => {
  it('提供 state.primary_action 时完全使用服务端 label 与 id，不被本地拼装覆盖', () => {
    const cases: Array<[string, string, string]> = [
      ['retry-check', '服务端定制：只重跑失败检查', 'api-task-action'],
      ['open-application', '服务端定制：进入业务系统', 'open-app'],
      ['acceptance', '服务端定制：开始逐项验收', 'tab'],
      ['view-diagnostics', '查看诊断', 'tab'],
      ['new-attempt', '服务端定制：基于原交付新建干净尝试', 'api-task-action'],
    ]
    for (const [id, label, kind] of cases) {
      const state: WorkspaceState = {
        aggregate_state: id === 'view-diagnostics' ? 'FAILED' : 'RUNNING',
        primary_action: { id, label, reason: '服务端判定原因' },
        allowed_actions: [id],
      }
      // ws 本地信息故意给一个完全不同的本地结论，证明不会覆盖 state
      const ws = { attempt: { id: 9 }, stages: [{ stage: 'deploy', state: 'FAILED' }], deployment: { state: 'FAILED' } }
      const desc = primaryActionDescriptor(state, ws, { sandboxRunning: true })
      expect(desc.label).toBe(label)
      expect(desc.id).toBe(id)
      expect(desc.reason).toBe('服务端判定原因')
      expect(desc.kind).toBe(kind)
      expect(desc.isFallback).toBe(false)
    }
  })

  it('view-diagnostics 指向诊断标签，未知 actionId 降级到诊断标签', () => {
    expect(primaryActionDescriptor({ primary_action: { id: 'view-diagnostics', label: '查看诊断' } }, null).tab).toBe('diagnostics')
    const unknown = primaryActionDescriptor({ primary_action: { id: 'unknown-v4-action', label: '未知动作' } }, null)
    expect(unknown.known).toBe(false)
    expect(unknown.tab).toBe('diagnostics')
    expect(unknown.label).toBe('未知动作')
  })

  it('次动作只来自 allowed_actions 且不重复主 CTA，兼容下划线与旧 ID', () => {
    const state: WorkspaceState = {
      primary_action: { id: 'view-diagnostics', label: '查看诊断' },
      allowed_actions: ['view_diagnostics', 'export-diagnostic', 'new-attempt', 'retry-check'],
    }
    const primary = primaryActionDescriptor(state, null)
    const secondary = secondaryActionDescriptors(state, null, primary)
    expect(secondary.map(s => s.canonicalId)).toEqual(['export-diagnostic', 'new-attempt', 'retry-check'])
    expect(resolveActionHandlerKind('checks')).toBe('api-task-action')
    expect(normalizeActionId('view_diagnostics')).toBe('view-diagnostics')
  })
})

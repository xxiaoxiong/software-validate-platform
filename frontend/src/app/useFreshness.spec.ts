import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createFreshnessPoller } from './useFreshness'

describe('createFreshnessPoller (B15/F10 状态新鲜度与竞态隔离)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    Object.defineProperty(document, 'hidden', { value: false, configurable: true })
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('丢弃迟到响应（旧 seq 不覆盖新 seq），失败时标记 stale 并保留已有数据', async () => {
    const deferred: Array<{ resolve: (v: string) => void; reject: (e: Error) => void }> = []
    const applied: string[] = []
    const poller = createFreshnessPoller<string>({
      key: 'task-1',
      intervalMs: 1000,
      loader: () => new Promise((resolve, reject) => deferred.push({ resolve, reject })),
      onData: value => applied.push(value),
    })

    poller.start()
    expect(deferred.length).toBe(1)
    // 手动立即触发第二次 tick：应取消第一次并使第一次 seq 失效
    void poller.tick()
    expect(deferred.length).toBe(2)
    deferred[1].resolve('fresh-v2')
    await Promise.resolve()
    await Promise.resolve()
    expect(applied).toEqual(['fresh-v2'])
    deferred[0].resolve('stale-v1')
    await Promise.resolve()
    expect(applied).toEqual(['fresh-v2'])
    expect(poller.state.stale).toBe(false)

    // 下一轮失败：状态标 stale、进入重连，且不抛错打断后续轮询
    vi.advanceTimersByTime(1000)
    expect(deferred.length).toBe(3)
    deferred[2].reject(new Error('network down'))
    await Promise.resolve()
    await Promise.resolve()
    expect(poller.state.stale).toBe(true)
    expect(poller.state.reconnecting).toBe(true)
    expect(poller.state.lastError).toBe('network down')
    expect(applied).toEqual(['fresh-v2'])

    poller.stop()
    vi.advanceTimersByTime(10000)
    expect(deferred.length).toBe(3)
  })

  it('切换 key 后忽略旧任务响应，并在停止后清理定时器', async () => {
    const seenKeys: string[] = []
    const applied: string[] = []
    const poller = createFreshnessPoller<string>({
      key: 'task-A',
      intervalMs: 500,
      loader: async ({ key }) => {
        seenKeys.push(key)
        return new Promise(resolve => setTimeout(() => resolve(`data-for-${key}`), 100))
      },
      onData: v => applied.push(v),
    })
    poller.start()
    poller.setKey('task-B')
    await vi.advanceTimersByTimeAsync(500)
    expect(applied).not.toContain('data-for-task-A')
    expect(applied).toContain('data-for-task-B')
    poller.stop()
    const before = seenKeys.length
    await vi.advanceTimersByTimeAsync(5000)
    expect(seenKeys.length).toBe(before)
  })
})

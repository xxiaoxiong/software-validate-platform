import { afterEach, describe, expect, it, vi } from 'vitest'
import { combineSignals, createTimeoutSignal, delay, throwIfAborted, timeoutSignal } from './request-scope'

describe('请求作用域与旧浏览器 Abort 能力回退（B02 / B03 / V20）', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('combineSignals 在禁用 AbortSignal.any 时仍合并信号并正确传递取消原因', () => {
    const origAny = AbortSignal.any
    // @ts-expect-error 模拟旧浏览器缺失静态方法
    AbortSignal.any = undefined
    try {
      const c1 = new AbortController()
      const c2 = new AbortController()
      const merged = combineSignals(c1.signal, c2.signal)!
      expect(merged.aborted).toBe(false)
      c2.abort(new Error('second cancelled'))
      expect(merged.aborted).toBe(true)
      expect((merged.reason as Error).message).toBe('second cancelled')
    } finally {
      AbortSignal.any = origAny
    }
  })

  it('combineSignals 对已经 abort 的信号立即返回已取消 signal', () => {
    const c1 = new AbortController()
    c1.abort(new Error('already'))
    const merged = combineSignals(new AbortController().signal, c1.signal)!
    expect(merged.aborted).toBe(true)
    expect((merged.reason as Error).message).toBe('already')
  })

  it('createTimeoutSignal 在禁用 AbortSignal.timeout 时超时 abort，cancel 清除定时器不泄漏', () => {
    vi.useFakeTimers()
    const origTimeout = AbortSignal.timeout
    // @ts-expect-error 模拟旧浏览器缺失静态方法
    AbortSignal.timeout = undefined
    try {
      const h = createTimeoutSignal(1000)
      expect(h.signal.aborted).toBe(false)
      vi.advanceTimersByTime(1000)
      expect(h.signal.aborted).toBe(true)
      expect((h.signal.reason as { name?: string }).name).toBe('TimeoutError')

      const h2 = createTimeoutSignal(2000)
      h2.cancel()
      vi.advanceTimersByTime(5000)
      expect(h2.signal.aborted).toBe(false)
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      AbortSignal.timeout = origTimeout
    }
  })

  it('timeoutSignal 返回可用 signal', () => {
    expect(timeoutSignal(5000)).toBeInstanceOf(AbortSignal)
  })

  it('throwIfAborted 在无原型方法或 reason 为空时仍抛出 AbortError', () => {
    const fakeSignal = { aborted: true, reason: undefined } as unknown as AbortSignal
    expect(() => throwIfAborted(fakeSignal)).toThrowError(/请求已取消|Aborted/)
    const okSignal = new AbortController()
    expect(() => throwIfAborted(okSignal.signal)).not.toThrow()
    okSignal.abort()
    expect(() => throwIfAborted(okSignal.signal)).toThrow()
  })

  it('delay 在 abort 时立即拒绝并清理底层 setTimeout', async () => {
    vi.useFakeTimers()
    const ctrl = new AbortController()
    const p = delay(10000, ctrl.signal)
    const assertion = expect(p).rejects.toBeTruthy()
    ctrl.abort()
    await assertion
    expect(vi.getTimerCount()).toBe(0)
  })
})

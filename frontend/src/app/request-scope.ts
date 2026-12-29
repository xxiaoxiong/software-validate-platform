let scopeKey: string | null = null
let controller: AbortController | null = null

export function activateRequestScope(nextKey: string | null) {
  if (nextKey === scopeKey) return
  controller?.abort()
  controller = nextKey ? new AbortController() : null
  scopeKey = nextKey
}

export function requestScope(): AbortSignal | undefined {
  return controller?.signal
}

export function abortError(signal?: AbortSignal | null, fallbackMessage = '请求已取消'): unknown {
  if (signal?.reason !== undefined) return signal.reason
  if (typeof DOMException !== 'undefined') return new DOMException(fallbackMessage, 'AbortError')
  const err = new Error(fallbackMessage)
  err.name = 'AbortError'
  return err
}

/** 兼容无 signal.throwIfAborted 的旧浏览器。 */
export function throwIfAborted(signal?: AbortSignal | null): void {
  if (!signal) return
  if (typeof signal.throwIfAborted === 'function') {
    signal.throwIfAborted()
    return
  }
  if (signal.aborted) throw abortError(signal)
}

/**
 * 合并多个 AbortSignal：优先 AbortSignal.any，不支持时用转发监听实现（监听随 abort 自动释放，不泄漏）。
 */
export function combineSignals(...values: (AbortSignal | undefined)[]): AbortSignal | undefined {
  const signals = values.filter((signal): signal is AbortSignal => signal !== undefined)
  if (!signals.length) return undefined
  if (signals.length === 1) return signals[0]
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.any === 'function') {
    return AbortSignal.any(signals)
  }
  const ctrl = new AbortController()
  const cleanups: Array<() => void> = []
  const forward = (source: AbortSignal) => () => {
    cleanups.forEach(fn => fn())
    cleanups.length = 0
    if (!ctrl.signal.aborted) ctrl.abort(abortError(source))
  }
  for (const s of signals) {
    if (s.aborted) {
      cleanups.forEach(fn => fn())
      ctrl.abort(abortError(s))
      return ctrl.signal
    }
    const fn = forward(s)
    s.addEventListener('abort', fn, { once: true })
    cleanups.push(() => s.removeEventListener('abort', fn))
  }
  return ctrl.signal
}

export interface TimeoutSignalHandle {
  signal: AbortSignal
  cancel: () => void
}

/**
 * 超时 signal：优先原生 AbortSignal.timeout；不支持时以 setTimeout 实现并在外层 abort/手动 cancel 时清除定时器。
 */
export function createTimeoutSignal(ms: number): TimeoutSignalHandle {
  if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
    const signal = AbortSignal.timeout(ms)
    return { signal, cancel: () => {} }
  }
  const ctrl = new AbortController()
  const onAbort = () => clearTimeout(timer)
  const timer = setTimeout(() => {
    const reason = typeof DOMException !== 'undefined' ? new DOMException('TimeoutError', 'TimeoutError') : Object.assign(new Error('TimeoutError'), { name: 'TimeoutError' })
    ctrl.abort(reason)
  }, ms)
  ctrl.signal.addEventListener('abort', onAbort, { once: true })
  return {
    signal: ctrl.signal,
    cancel: () => {
      clearTimeout(timer)
      ctrl.signal.removeEventListener('abort', onAbort)
    },
  }
}

export function timeoutSignal(ms: number): AbortSignal {
  return createTimeoutSignal(ms).signal
}

export function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(abortError(signal))
      return
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', stop)
      resolve()
    }, ms)
    function stop() {
      clearTimeout(timer)
      signal?.removeEventListener('abort', stop)
      reject(abortError(signal))
    }
    signal?.addEventListener('abort', stop, { once: true })
  })
}

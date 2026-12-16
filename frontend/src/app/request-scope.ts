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

export function combineSignals(...values: (AbortSignal | undefined)[]): AbortSignal | undefined {
  const signals = values.filter((signal): signal is AbortSignal => signal !== undefined)
  return signals.length < 2 ? signals[0] : AbortSignal.any(signals)
}

export function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason)
      return
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', stop)
      resolve()
    }, ms)
    function stop() {
      clearTimeout(timer)
      reject(signal?.reason)
    }
    signal?.addEventListener('abort', stop, { once: true })
  })
}

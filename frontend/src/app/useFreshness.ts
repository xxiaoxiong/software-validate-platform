import { onBeforeUnmount, onMounted, reactive, watch, type Ref } from 'vue'

export interface FreshnessSnapshot {
  lastSuccessAt: number | null
  lastAttemptAt: number | null
  consecutiveErrors: number
  stale: boolean
  reconnecting: boolean
  offline: boolean
  lastError: string | null
  active: boolean
}

export interface FreshnessOptions<T> {
  key: string
  loader: (ctx: { signal: AbortSignal; seq: number; key: string }) => Promise<T>
  onData: (data: T) => void
  onError?: (err: unknown) => void
  onState?: (snapshot: FreshnessSnapshot) => void
  intervalMs?: number
  staleAfterMs?: number
  now?: () => number
}

/**
 * 可测试的前端轮询/状态新鲜度控制器（B15 / F10）：
 * - 每次只保留一个活动请求，发起新请求取消旧请求，并用单调 seq + key 丢弃迟到响应；
 * - 失败或离线标记 stale，不清空页面已有数据；显示最后成功更新时间；
 * - 后台标签页暂停请求，回到前台立即刷新；监听 online/offline 自动重连；
 * - 使用 setTimeout 链式调度避免请求重叠，stop() 彻底清理定时器与事件监听。
 */
export function createFreshnessPoller<T>(opts: FreshnessOptions<T>) {
  const intervalMs = opts.intervalMs ?? 2500
  const staleAfterMs = opts.staleAfterMs ?? Math.max(8000, intervalMs * 4)
  const now = opts.now ?? (() => Date.now())

  const state = reactive<FreshnessSnapshot>({
    lastSuccessAt: null,
    lastAttemptAt: null,
    consecutiveErrors: 0,
    stale: false,
    reconnecting: false,
    offline: false,
    lastError: null,
    active: false,
  }) as FreshnessSnapshot

  let key = opts.key
  let seq = 0
  let timer: ReturnType<typeof setTimeout> | null = null
  let controller: AbortController | null = null
  let listenersAttached = false

  function emit() {
    opts.onState?.(state)
  }

  function computeStale() {
    if (state.offline) return true
    if (state.lastSuccessAt === null) return state.consecutiveErrors > 0
    if (state.consecutiveErrors > 0) return true
    return now() - state.lastSuccessAt > staleAfterMs
  }

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function scheduleNext() {
    clearTimer()
    if (!state.active) return
    timer = setTimeout(() => {
      timer = null
      void tick()
    }, intervalMs)
  }

  async function tick(): Promise<void> {
    if (!state.active) return
    const doc = typeof document !== 'undefined' ? document : null
    if (doc?.hidden) {
      scheduleNext()
      return
    }
    const mySeq = ++seq
    const myKey = key
    controller?.abort()
    const current = new AbortController()
    controller = current
    state.lastAttemptAt = now()
    emit()
    try {
      const data = await opts.loader({ signal: current.signal, seq: mySeq, key: myKey })
      if (!state.active || current.signal.aborted || mySeq !== seq || myKey !== key) return
      state.lastSuccessAt = now()
      state.consecutiveErrors = 0
      state.reconnecting = false
      state.offline = false
      state.lastError = null
      state.stale = computeStale()
      emit()
      opts.onData(data)
    } catch (err: unknown) {
      if (!state.active || current.signal.aborted || mySeq !== seq || myKey !== key) return
      const e = err as { message?: string; name?: string } | undefined
      state.consecutiveErrors += 1
      state.reconnecting = true
      state.stale = true
      state.offline = typeof navigator !== 'undefined' && navigator.onLine === false
      state.lastError = e?.message || '网络请求失败'
      emit()
      opts.onError?.(err)
    } finally {
      if (controller === current) controller = null
      if (mySeq === seq && state.active) scheduleNext()
    }
  }

  function onVisibility() {
    if (!state.active) return
    if (!document.hidden) void tick()
    else clearTimer()
  }

  function onOffline() {
    if (!state.active) return
    state.offline = true
    state.stale = true
    state.reconnecting = true
    emit()
  }

  function onOnline() {
    if (!state.active) return
    state.offline = false
    void tick()
  }

  function attachListeners() {
    if (listenersAttached || typeof window === 'undefined') return
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('offline', onOffline)
    window.addEventListener('online', onOnline)
    listenersAttached = true
  }

  function detachListeners() {
    if (!listenersAttached || typeof window === 'undefined') return
    document.removeEventListener('visibilitychange', onVisibility)
    window.removeEventListener('offline', onOffline)
    window.removeEventListener('online', onOnline)
    listenersAttached = false
  }

  function setKey(nextKey: string) {
    if (nextKey === key) return
    key = nextKey
    seq += 1
    controller?.abort()
    controller = null
    state.lastSuccessAt = null
    state.lastAttemptAt = null
    state.consecutiveErrors = 0
    state.stale = false
    state.reconnecting = false
    state.lastError = null
    clearTimer()
    emit()
    if (state.active) void tick()
  }

  function start() {
    if (state.active) return
    state.active = true
    attachListeners()
    emit()
    void tick()
  }

  function stop() {
    state.active = false
    clearTimer()
    controller?.abort()
    controller = null
    detachListeners()
    emit()
  }

  return { state, start, stop, tick, setKey }
}

export function useFreshnessPoller<T>(options: {
  key: Ref<string> | (() => string)
  loader: (ctx: { signal: AbortSignal; seq: number; key: string }) => Promise<T>
  onData: (data: T) => void
  onError?: (err: unknown) => void
  intervalMs?: number
  staleAfterMs?: number
}) {
  const keySource = options.key
  const keyGetter = typeof keySource === 'function' ? keySource : () => keySource.value
  const poller = createFreshnessPoller<T>({
    key: keyGetter(),
    loader: options.loader,
    onData: options.onData,
    onError: options.onError,
    intervalMs: options.intervalMs,
    staleAfterMs: options.staleAfterMs,
  })
  const stopWatch = watch(keyGetter, next => poller.setKey(next))
  onMounted(() => poller.start())
  onBeforeUnmount(() => {
    stopWatch()
    poller.stop()
  })
  return { state: poller.state, refreshNow: poller.tick, stop: poller.stop, start: poller.start }
}

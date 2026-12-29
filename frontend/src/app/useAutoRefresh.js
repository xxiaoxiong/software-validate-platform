import { onBeforeUnmount, onMounted } from 'vue'

/**
 * 列表/详情自动刷新组合函数（兼容既有 callback() 无参用法，并向其传入 { signal, isCurrent }）。
 * - setTimeout 链式调度：上一次未完成前不发起下一次，避免请求堆积；
 * - start 仅排下一次定时（不与页面自身 onMounted 首次加载重复请求）；
 * - 标签页隐藏时暂停请求，重新回到前台立即刷新一次；
 * - stop/卸载时清理定时器、监听并 abort 在飞 signal；旧轮次回调结束不影响新轮次 running 状态。
 */
export function useAutoRefresh(callback, { interval = 15000 } = {}) {
  let timer = null
  let active = false
  let runningToken = null
  let controller = null
  let seq = 0

  function clearTimer() {
    if (timer !== null) {
      clearTimeout(timer)
      timer = null
    }
  }

  function scheduleNext() {
    clearTimer()
    if (!active) return
    timer = setTimeout(() => {
      timer = null
      void tick()
    }, interval)
  }

  async function tick() {
    if (!active || runningToken !== null || (typeof document !== 'undefined' && document.hidden)) {
      if (active && runningToken === null) scheduleNext()
      return
    }
    const token = {}
    runningToken = token
    const mySeq = ++seq
    const ctrl = new AbortController()
    controller = ctrl
    try {
      await callback({ signal: ctrl.signal, isCurrent: () => active && runningToken === token && mySeq === seq && !ctrl.signal.aborted })
    } catch {
      // 单次自动刷新失败（含主动取消）不打断后续轮询，由页面自身加载函数处理错误展示
    } finally {
      if (runningToken === token) {
        runningToken = null
        if (controller === ctrl) controller = null
        scheduleNext()
      }
    }
  }

  function stop() {
    active = false
    seq += 1
    clearTimer()
    controller?.abort()
    controller = null
    runningToken = null
    detachVisibility()
  }

  function onVisibility() {
    if (!active) return
    if (typeof document !== 'undefined' && document.hidden) {
      clearTimer()
    } else {
      clearTimer()
      void tick()
    }
  }

  function attachVisibility() {
    if (typeof document !== 'undefined') document.addEventListener('visibilitychange', onVisibility)
  }

  function detachVisibility() {
    if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', onVisibility)
  }

  function start() {
    stop()
    active = true
    attachVisibility()
    scheduleNext()
  }

  onMounted(start)
  onBeforeUnmount(stop)

  return { start, stop, tick }
}

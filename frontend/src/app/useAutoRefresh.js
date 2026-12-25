import { onActivated, onBeforeUnmount, onDeactivated, onMounted, onUnmounted } from 'vue'

export function useAutoRefresh(callback, { interval = 15000 } = {}) {
  let timer = null
  let running = false
  let active = false

  async function tick() {
    if (!active || running || document.hidden) return
    running = true
    try {
      await callback()
    } catch {
      // 单次自动刷新失败不打断后续轮询，由页面自身加载函数处理错误展示
    } finally {
      running = false
    }
  }

  function stop() {
    active = false
    if (timer !== null) {
      clearInterval(timer)
      timer = null
    }
  }

  function start() {
    stop()
    active = true
    timer = setInterval(tick, interval)
  }

  onMounted(start)
  onActivated(start)
  onDeactivated(stop)
  onUnmounted(stop)
  onBeforeUnmount(stop)

  return { start, stop, tick }
}

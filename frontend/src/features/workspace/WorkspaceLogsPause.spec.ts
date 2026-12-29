import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

type EventHandler = (ev: Record<string, unknown>) => void
const mocks = vi.hoisted(() => ({
  streamJobEvents: vi.fn(),
  onEvents: [] as EventHandler[],
  signals: [] as AbortSignal[],
}))

vi.mock('../../api', () => ({
  streamJobEvents: mocks.streamJobEvents,
  api: {
    deploymentStepLog: vi.fn().mockResolvedValue({ text: '' }),
    deploymentRecovery: vi.fn().mockResolvedValue({ state: 'stopped' }),
    jobEvents: vi.fn().mockResolvedValue({ items: [], last_seq: 0 }),
  },
}))

import WorkspaceLogs from './WorkspaceLogs.vue'

describe('实时日志暂停/恢复不丢行与用户滚动保护（C09 / V14）', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    mocks.onEvents = []
    mocks.signals = []
    mocks.streamJobEvents.mockImplementation((_pid: number, _jobId: number, opts: { signal: AbortSignal; onEvent: EventHandler }) => {
      mocks.onEvents.push(opts.onEvent)
      mocks.signals.push(opts.signal)
      return new Promise(resolve => {
        opts.signal.addEventListener('abort', () => resolve('disconnected'), { once: true })
      })
    })
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  function emitLines(startSeq: number, count: number) {
    const emit = mocks.onEvents[0]
    for (let i = 0; i < count; i++) {
      const seq = startSeq + i
      emit({ seq, type: 'step_output', created_at: '2026-12-29T08:00:00Z', payload: { stage: 'deploy', stdout: `LOG_LINE_${seq}` } })
    }
  }

  it('暂停显示期间到达的行进入暂存而不丢失，继续追踪后全部并入显示；卸载 abort 流并清定时器', async () => {
    const w = mount(WorkspaceLogs, {
      props: {
        projectId: 1,
        activeJob: { id: 77, status: 'RUNNING' },
        deployment: { id: 5, state: 'RUNNING', steps: [], check_runs: [] },
        stages: [],
      },
      attachTo: document.body,
    })
    await nextTick()
    expect(mocks.onEvents.length).toBe(1)

    emitLines(1, 3)
    vi.advanceTimersByTime(100)
    await nextTick()
    let text = w.find('.log-viewer').text()
    expect(text).toContain('LOG_LINE_1')
    expect(text).toContain('LOG_LINE_3')

    const pauseBtn = w.findAll('button').find(b => b.text() === '暂停显示')!
    await pauseBtn.trigger('click')
    emitLines(4, 4) // 4, 5, 6, 7 在暂停期间到达
    vi.advanceTimersByTime(200)
    await nextTick()

    // 暂停时视图保持冻结，只显示前 3 行
    text = w.find('.log-viewer').text()
    expect(text).toContain('LOG_LINE_3')
    expect(text).not.toContain('LOG_LINE_4')
    // 按钮如实提示暂存新日志数量
    expect(w.text()).toContain('4 条新日志')

    const resumeBtn = w.findAll('button').find(b => b.text().startsWith('继续追踪'))!
    await resumeBtn.trigger('click')
    await nextTick()
    text = w.find('.log-viewer').text()
    for (const n of [1, 3, 4, 5, 6, 7]) {
      expect(text).toContain(`LOG_LINE_${n}`)
    }

    w.unmount()
    expect(mocks.signals[0].aborted).toBe(true)
    await vi.runAllTicks()
    // 排除 Vue 运行时自身挂载框架 devtools 的定时器（__VUE_DEVTOOLS_HOOK_REPLAY__），断言业务组件 0 定时器泄漏
    const clock = (setTimeout as unknown as { clock?: { timers?: Record<string, { func?: unknown }> } }).clock
    const appTimers = Object.values(clock?.timers || {}).filter(t => !String(t.func).includes('__VUE_DEVTOOLS_HOOK_REPLAY__'))
    expect(appTimers).toEqual([])
    expect(mocks.signals[0].aborted).toBe(true)
  })
})

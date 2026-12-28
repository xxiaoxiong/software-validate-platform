import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import EventTable from './EventTable.vue'
import type { DiagnosticEvent } from './types'

const baseEvent: DiagnosticEvent = {
  source: 'api',
  event_id: 'ev-1',
  event_type: 'deploy.step.finished',
  action: 'deploy.step.finished',
  occurred_at: '2026-12-28T08:00:00Z',
  category: 'timeline',
  severity: 'INFO',
  outcome: 'SUCCEEDED',
  stage: 'deploy',
  message: 'ok',
}

describe('EventTable 实时流开关可达性（G15 回归：初始 off 时必须有开启入口）', () => {
  it('liveEnabled=false 且 pendingCount=0 时仍渲染“开启实时追加”按钮并发出 toggleLive', async () => {
    const wrapper = mount(EventTable, {
      props: {
        events: [baseEvent],
        loading: false,
        nextCursor: null,
        canPrev: false,
        pageSize: 20,
        groupByStage: false,
        eventTitles: {},
        liveEnabled: false,
        livePaused: true,
        pendingCount: 0,
      },
    })
    const btn = wrapper.find('[data-testid="diag-toggle-live"]')
    expect(btn.exists()).toBe(true)
    expect(btn.text()).toContain('开启实时追加')
    await btn.trigger('click')
    expect(wrapper.emitted('toggleLive')).toHaveLength(1)
    // pendingCount 为 0 时不显示新事件待载入按钮
    expect(wrapper.find('[data-testid="diag-flush-pending"]').exists()).toBe(false)
  })

  it('liveEnabled=true 时按钮变为暂停实时追加', () => {
    const wrapper = mount(EventTable, {
      props: {
        events: [baseEvent], loading: false, nextCursor: null, canPrev: false, pageSize: 50,
        groupByStage: false, eventTitles: {}, liveEnabled: true, livePaused: false, pendingCount: 2,
      },
    })
    expect(wrapper.find('[data-testid="diag-toggle-live"]').text()).toContain('暂停实时追加')
    expect(wrapper.find('[data-testid="diag-flush-pending"]').exists()).toBe(true)
  })
})

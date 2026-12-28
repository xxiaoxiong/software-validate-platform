import { describe, expect, it } from 'vitest'
import { createLiveEventBuffer } from './liveBuffer'
import type { DiagnosticEvent } from './types'

function ev(id: string, ts: string): DiagnosticEvent {
  return {
    event_id: id, category: 'timeline', source: 'worker', occurred_at: ts,
    event_type: 'stage.transition', severity: 'INFO', outcome: 'SUCCEEDED', message: id,
  }
}

describe('实时事件去重缓冲（G14 暂停/回看历史不跳滚动）', () => {
  it('回看第二页或暂停时缓冲，恢复排空时按 event_id 去重且时间倒序', () => {
    const buf = createLiveEventBuffer(10)
    buf.setFollowing(false) // 回看历史页
    buf.ingest([ev('e2', '2026-12-28T12:00:02Z'), ev('e1', '2026-12-28T12:00:01Z')])
    buf.ingest([ev('e2', '2026-12-28T12:00:02Z'), ev('e3', '2026-12-28T12:00:03Z')])
    expect(buf.pendingCount).toBe(3)
    expect(buf.canAutoInsert()).toBe(false)
    const drained = buf.drain()
    expect(drained.map(e => e.event_id)).toEqual(['e3', 'e2', 'e1'])
    expect(buf.pendingCount).toBe(0)

    // 去重记忆：之后即使重新推 e2 也不会再次进入列表
    buf.ingest([ev('e2', '2026-12-28T12:00:02Z')])
    expect(buf.pendingCount).toBe(0)
  })

  it('暂停时不自动插入，开启且在第一页才允许自动合并', () => {
    const buf = createLiveEventBuffer()
    buf.setPaused(true)
    buf.ingest([ev('x1', '2026-12-28T12:00:01Z')])
    expect(buf.canAutoInsert()).toBe(false)
    buf.setPaused(false)
    buf.setFollowing(true)
    expect(buf.canAutoInsert()).toBe(true)
    expect(buf.drain()).toHaveLength(1)
  })
})

import type { DiagnosticEvent } from './types'

/**
 * 实时追加去重缓冲（G14/G15：暂停追加、回看历史时不跳滚动、恢复时一次性合并并按 event_id 去重）。
 */
export function createLiveEventBuffer(maxBuffer = 500) {
  let paused = false
  let following = true // 是否在第一页（回看游标页时 following=false）
  const buffer: DiagnosticEvent[] = []
  const seenIds = new Set<string>()

  function remember(id: string) {
    seenIds.add(id)
    if (seenIds.size > maxBuffer * 4) {
      const first = seenIds.values().next().value as string | undefined
      if (first !== undefined) seenIds.delete(first)
    }
  }

  function ingest(events: DiagnosticEvent[]): { inserted: boolean; pendingCount: number } {
    const fresh = events.filter(e => e && e.event_id && !seenIds.has(e.event_id))
    if (!fresh.length) return { inserted: false, pendingCount: buffer.length }
    for (const e of fresh) remember(e.event_id)
    // 按 occurred_at DESC, event_id DESC 稳定排序，与服务端列表排序一致
    fresh.sort((a, b) => {
      const diff = String(b.occurred_at).localeCompare(String(a.occurred_at))
      return diff !== 0 ? diff : String(b.event_id).localeCompare(String(a.event_id))
    })
    buffer.push(...fresh)
    if (buffer.length > maxBuffer) buffer.splice(0, buffer.length - maxBuffer)
    return { inserted: false, pendingCount: buffer.length }
  }

  function canAutoInsert(): boolean {
    return !paused && following
  }

  function drain(): DiagnosticEvent[] {
    const out = buffer.splice(0, buffer.length)
    out.sort((a, b) => {
      const diff = String(b.occurred_at).localeCompare(String(a.occurred_at))
      return diff !== 0 ? diff : String(b.event_id).localeCompare(String(a.event_id))
    })
    return out
  }

  function setPaused(value: boolean) {
    paused = value
  }

  function setFollowing(value: boolean) {
    following = value
  }

  return {
    ingest,
    drain,
    setPaused,
    setFollowing,
    canAutoInsert,
    get pendingCount() { return buffer.length },
    get isPaused() { return paused },
  }
}

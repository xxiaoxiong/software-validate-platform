import { describe, expect, it } from 'vitest'
import {
  cloneDefaultFilters, filtersFromQuery, filtersToQuery, localInputToIso, isoToLocalInput,
  resolveTimeWindow, validateTimeWindow,
} from './filterCodec'

describe('诊断筛选与 URL/时间契约编解码（G14）', () => {
  it('URL query 与筛选状态互转不丢字段、不在 URL 放入 token/正文', () => {
    const filters = cloneDefaultFilters()
    filters.task_id = '501'
    filters.attempt_id = '704'
    filters.outcome = 'FAILED'
    filters.error_code = 'DEPLOY_EXIT_1'
    filters.q = 'compose 健康检查 空格&特殊=字符'
    filters.onlyFailures = true
    const query = filtersToQuery({
      filters, quickRange: 'custom',
      customFrom: '2026-12-27T00:00:00.000Z', customTo: '2026-12-28T00:00:00.000Z',
      tab: 'audit', pageSize: 100, systemScope: false,
    })
    expect(query.tab).toBe('audit')
    expect(query.only_failures).toBe('1')
    expect(JSON.stringify(query)).not.toContain('token=')
    const restored = filtersFromQuery(query)
    expect(restored.filters.task_id).toBe('501')
    expect(restored.filters.q).toBe('compose 健康检查 空格&特殊=字符')
    expect(restored.filters.onlyFailures).toBe(true)
    expect(restored.quickRange).toBe('custom')
    expect(restored.customFrom).toBe('2026-12-27T00:00:00.000Z')
  })

  it('时间窗左闭右开与 30 天跨度校验生效', () => {
    expect(validateTimeWindow('custom', '', '', false)).toContain('需要填写')
    expect(validateTimeWindow('custom', '2026-12-28T10:00', '2026-12-28T09:00', false)).toContain('早于结束')
    expect(validateTimeWindow('custom', '2026-11-01T00:00', '2026-12-28T00:00', false)).toContain('最长 30 天')
    expect(validateTimeWindow('custom', '2026-12-27T00:00', '2026-12-28T00:00', false)).toBe('')
  })

  it('本地 datetime-local 与 UTC ISO 往返不漂移', () => {
    const local = '2026-12-28T09:30'
    const iso = localInputToIso(local)
    expect(new Date(iso).getTime()).toBe(new Date(local).getTime())
    expect(isoToLocalInput(iso)).toBe(local)
  })

  it('预设时间窗解析为 UTC ISO 边界', () => {
    const base = Date.UTC(2026, 11, 28, 12, 0, 0)
    const win = resolveTimeWindow('1h', '', '', base)
    expect(win.to).toBe('2026-12-28T12:00:00.000Z')
    expect(win.from).toBe('2026-12-28T11:00:00.000Z')
  })
})

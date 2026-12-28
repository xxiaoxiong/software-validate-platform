import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import DiagnosticsCenter from './DiagnosticsCenter.vue'
import type { DiagnosticEvent, EventsPage, DiagnosticSummary } from '../features/diagnostics/types'

const fetchEventsMock = vi.fn()
const fetchSummaryMock = vi.fn()
const fetchEventDetailMock = vi.fn()
const fetchTaskDiagnosticsMock = vi.fn()
const createExportMock = vi.fn()

vi.mock('../features/diagnostics/apiAdapter', () => ({
  fetchEvents: (...args: unknown[]) => fetchEventsMock(...args),
  fetchSummary: (...args: unknown[]) => fetchSummaryMock(...args),
  fetchEventDetail: (...args: unknown[]) => fetchEventDetailMock(...args),
  fetchTaskDiagnostics: (...args: unknown[]) => fetchTaskDiagnosticsMock(...args),
  fetchExports: vi.fn(async () => ({ items: [] })),
  createExport: (...args: unknown[]) => createExportMock(...args),
  previewExport: vi.fn(async () => ({})),
  cancelExport: vi.fn(async () => ({})),
  fetchExportDetail: vi.fn(async () => ({})),
  downloadExport: vi.fn(async () => ({ name: 'x.zip', verified: true })),
  fetchLogSlice: vi.fn(async () => ({ text: 'ok', offset: 0, next_offset: 2, total_bytes: 2, truncated: false })),
  fetchSelfCheck: vi.fn(async () => ({ status: 'healthy' })),
  fetchPolicy: vi.fn(async () => ({})),
  updatePolicy: vi.fn(async () => ({})),
}))

vi.mock('../api', () => ({
  api: {
    diagnosticEventCatalog: vi.fn(async () => ([{ event_type: 'deploy.step.finished', title: '部署步骤执行完成' }])),
    taskWorkspace: vi.fn(async () => ({ attempts: [{ id: 701, revision: 1 }, { id: 702, revision: 2 }] })),
    reports: vi.fn(async () => ({ items: [] })),
  },
  streamDiagnostics: vi.fn(async () => 'disconnected'),
}))

function makeEvent(id: string, overrides: Partial<DiagnosticEvent> = {}): DiagnosticEvent {
  return {
    event_id: id, category: 'timeline', source: 'orchestrator', occurred_at: '2026-12-28T10:00:00.123456Z',
    event_type: 'deploy.step.finished', severity: 'ERROR', outcome: 'FAILED',
    message: '步骤执行失败：exit_code=1', error_code: 'STEP_EXIT_1', stage: 'deploy',
    trace_id: 'trace-abc-123', request_id: 'req-12345',
    attributes: { exit_code: 1, long_note: 'X'.repeat(400) },
    ...overrides,
  }
}

function basePage(items: DiagnosticEvent[]): EventsPage {
  return { items, next_cursor: null, coverage: { timezone: 'UTC' } }
}

function baseSummary(): DiagnosticSummary {
  return { total_events: 1, by_severity: { ERROR: 1 }, by_outcome: { FAILED: 1 }, top_error_codes: [{ error_code: 'STEP_EXIT_1', count: 1 }], failed_stages: [{ stage: 'deploy', count: 1 }], buckets: [] }
}

async function mountCenter(props: Record<string, unknown> = {}, initialPath = '/projects/12/diagnostics?task_id=501&outcome=FAILED') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/projects/:projectId/diagnostics', name: 'diagnostics', component: { template: '<div />' } },
      { path: '/projects/:projectId/dashboard', name: 'dashboard', component: { template: '<div />' } },
      { path: '/projects/:projectId/validation/:taskId', name: 'validation-workspace', component: { template: '<div />' } },
    ],
  })
  await router.push(initialPath)
  await router.isReady()
  const wrapper = mount(DiagnosticsCenter, {
    props: { projectId: 12, user: { role: 'engineer', id: 5 }, projectRole: 'engineer', ...props } as never,
    global: { plugins: [router] },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper, router }
}

describe('DiagnosticsCenter 权限、URL 恢复、详情与嵌入模式（G14/G15/G18）', () => {
  beforeEach(() => {
    fetchEventsMock.mockReset()
    fetchSummaryMock.mockReset()
    fetchEventDetailMock.mockReset()
    createExportMock.mockReset()
    fetchEventsMock.mockResolvedValue(basePage([makeEvent('ev-1')]))
    fetchSummaryMock.mockResolvedValue(baseSummary())
    fetchEventDetailMock.mockResolvedValue(makeEvent('ev-1'))
  })
  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('从 URL 恢复 task_id/outcome 过滤参数，支持同一 trace 筛选与完整详情抽屉展示', async () => {
    const { wrapper } = await mountCenter()
    expect(fetchEventsMock).toHaveBeenCalled()
    const firstParams = fetchEventsMock.mock.calls[0][2] as Record<string, unknown>
    expect(firstParams.task_id).toBe('501')
    expect(firstParams.outcome).toBe('FAILED')

    // 点击“同一 trace”按钮（列表可能为分组模式或表格模式，找组件 emit）
    const tableComp = wrapper.findComponent({ name: 'EventTable' })
    await tableComp.vm.$emit('trace', 'trace-abc-123')
    await flushPromises()
    const lastParams = fetchEventsMock.mock.calls[fetchEventsMock.mock.calls.length - 1][2] as Record<string, unknown>
    expect(lastParams.trace_id).toBe('trace-abc-123')

    // 点击真实 DOM 的“查看详情”按钮打开详情抽屉：完整属性不截断到 200 字符
    await wrapper.find('[data-testid="detail-ev-1"]').trigger('click')
    await flushPromises()
    const detailTarget = wrapper.find('[data-testid="event-detail-drawer"]')
    expect(detailTarget.exists()).toBe(true)
    await flushPromises()
    const attrPre = wrapper.find('[data-testid="detail-attributes"]')
    expect(attrPre.text()).toContain('X'.repeat(400))
    expect(attrPre.text().length).toBeGreaterThan(380)
    wrapper.unmount()
  })

  it('viewer 只读角色不显示系统范围切换与导出创建，且隐藏审计/运行日志标签', async () => {
    const { wrapper } = await mountCenter({ user: { role: 'viewer', id: 9 }, projectRole: 'viewer' }, '/projects/12/diagnostics')
    expect(wrapper.find('[data-testid="diag-system-toggle"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diag-tab-audit"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="diag-tab-logs"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="export-current-task-top"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('只读成员视图')
    wrapper.unmount()
  })

  it('平台 admin 才能切换系统全局范围', async () => {
    const { wrapper } = await mountCenter({ user: { role: 'admin', id: 1 } }, '/projects/12/diagnostics')
    const btn = wrapper.find('[data-testid="diag-system-toggle"]')
    expect(btn.exists()).toBe(true)
    await btn.trigger('click')
    await flushPromises()
    expect(btn.attributes('aria-pressed')).toBe('true')
    const sysCall = fetchEventsMock.mock.calls[fetchEventsMock.mock.calls.length - 1]
    expect(sysCall[1]).toBe(true) // system=true 参数
    wrapper.unmount()
  })

  it('嵌入任务诊断模式锁定任务/尝试且不修改宿主路由 URL', async () => {
    const { wrapper, router } = await mountCenter(
      { embeddedTaskId: 501, embeddedAttemptId: 702 },
      '/projects/12/validation/501?tab=diagnostics',
    )
    // 注册 /projects/:projectId/validation/:taskId 路由以免 router.replace 警告
    expect(router.currentRoute.value.query.tab).toBe('diagnostics')
    const params = fetchEventsMock.mock.calls[0][2] as Record<string, unknown>
    expect(params.task_id).toBe(501)
    expect(params.attempt_id).toBe(702)
    expect(router.currentRoute.value.path).toBe('/projects/12/validation/501')
    expect(router.currentRoute.value.query).toEqual({ tab: 'diagnostics' })
    expect(wrapper.find('[data-testid="diag-export-task"]').exists()).toBe(true)
    wrapper.unmount()
  })
})

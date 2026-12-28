import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import TaskWorkspace from './TaskWorkspace.vue'
import DiagnosticId from '../components/ui/DiagnosticId.vue'

const taskWorkspaceMock = vi.fn()
const taskActionMock = vi.fn()
const diagnosticEventsMock = vi.fn()
const sessionTicketMock = vi.fn()

vi.mock('../api', () => ({
  api: {
    taskWorkspace: (...args: unknown[]) => taskWorkspaceMock(...args),
    taskAction: (...args: unknown[]) => taskActionMock(...args),
    diagnosticEvents: (...args: unknown[]) => diagnosticEventsMock(...args),
    sessionTicket: (...args: unknown[]) => sessionTicketMock(...args),
    endpointAccess: vi.fn(async () => ({ url: 'http://app.example.local/' })),
    projectJob: vi.fn(async () => null),
    bundle: vi.fn(async () => null),
    preflight: vi.fn(async () => ({})),
    rerunChecks: vi.fn(async () => ({ job_id: 91 })),
    resumeOrchestration: vi.fn(async () => ({})),
    orchestrate: vi.fn(async () => ({})),
    cancelJob: vi.fn(async () => ({})),
    createReport: vi.fn(async () => ({ version: 1, verdict: 'INCOMPLETE' })),
    extendSandbox: vi.fn(async () => ({})),
    verifyManual: vi.fn(async () => ({})),
    patchManual: vi.fn(async () => ({})),
    convertManual: vi.fn(async () => ({})),
    endpoints: vi.fn(async () => []),
  },
  downloadReport: vi.fn(async () => {}),
  openGuestDownload: vi.fn(),
  streamJobEvents: vi.fn(async () => 'end'),
  newRequestKey: vi.fn(() => 'ws_testrequestkey123456'),
  buildQuery: (params: Record<string, unknown> = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== '').map(([k, v]) => [k, String(v)])).toString()
    return q ? '?' + q : ''
  },
  request: vi.fn(async () => ({})),
}))

const DiagnosticsStub = defineComponent({
  name: 'DiagnosticsCenter',
  props: ['projectId', 'user', 'projectRole', 'embeddedTaskId', 'embeddedAttemptId'],
  template: '<div data-testid="diagnostics-stub">诊断 #{{ embeddedTaskId }} 尝试 {{ embeddedAttemptId }}</div>',
})

function baseState(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: '1.0', state_contract_version: 1, task_id: 501, attempt_id: 702, state_revision: 12,
    phase: 'deploy', aggregate_state: 'FAILED', business_outcome: 'FAIL', state_label: '部署阶段失败',
    primary_action: { id: 'view-diagnostics', label: '查看诊断' },
    allowed_actions: ['view-diagnostics', 'export-diagnostic', 'new-attempt'],
    endpoint_summary: { policy: 'required', total: 1, required: 1, ready: 0, failed: 1, no_web: false, can_access: false },
    signoff: { state: 'UNSIGNED', check_generation: 1, signed_check_generation: null },
    failure: { failure_class: 'install', error_code: 'DEPLOY_EXIT_1', stage: 'deploy', recoverable: true, message: '安装脚本退出码为 1（已脱敏）' },
    server_time: new Date().toISOString(),
    ...overrides,
  }
}

function baseWorkspace(stateOverrides: Record<string, unknown> = {}, wsOverrides: Record<string, unknown> = {}) {
  return {
    task: { id: 501, title: '客户 A 交付验证任务', revision: 2 },
    attempt: { id: 702, revision: 2, task_id: 501, binding: { product_name: 'DemoApp', version_name: '1.0' } },
    attempts: [{ id: 702, revision: 2, created_at: new Date().toISOString() }],
    stages: [
      { stage: 'precheck', state: 'SUCCEEDED', started_at: '2026-12-28T08:00:00Z', finished_at: '2026-12-28T08:00:05Z', progress: 100 },
      { stage: 'deploy', state: 'FAILED', started_at: '2026-12-28T08:01:00Z', finished_at: '2026-12-28T08:01:30Z', error: { message: '安装脚本退出码为 1（已脱敏）', error_code: 'DEPLOY_EXIT_1', request_id: 'req-ws-real-1001' } },
    ],
    endpoints: [],
    deployment: { id: 88, state: 'FAILED', acceptance_signed_at: null, check_runs: [], steps: [] },
    sandbox: { id: 66, state: 'RUNNING' },
    reports: [],
    available_actions: ['view-diagnostics'],
    state: baseState(stateOverrides),
    ...wsOverrides,
  }
}

async function mountWorkspace(initialPath = '/projects/1/validation/501', taskId = 501) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/projects/:projectId/dashboard', name: 'dashboard', component: { template: '<div />' } },
      { path: '/projects/:projectId/validation/new', name: 'validation-new', component: { template: '<div />' } },
      { path: '/projects/:projectId/validation/:taskId', name: 'validation-workspace', component: TaskWorkspace },
      { path: '/projects/:projectId/diagnostics', name: 'diagnostics', component: { template: '<div />' } },
      { path: '/projects/:projectId/reports', name: 'reports', component: { template: '<div />' } },
      { path: '/:pathMatch(.*)*', name: 'not-found', component: { render: () => null } },
    ],
  })
  await router.push(initialPath)
  await router.isReady()

  const wrapper = mount(TaskWorkspace, {
    props: { projectId: 1, user: { role: 'engineer', id: 7 }, projectRole: 'engineer' },
    global: {
      plugins: [router],
      stubs: {
        GuestTerminal: { template: '<div data-testid="guest-terminal-stub" />' },
        ApplicationAccessPanel: { template: '<div data-testid="access-panel-stub" />' },
        WorkspaceOverview: { template: '<div data-testid="overview-stub" />' },
        WorkspaceLogs: { template: '<div data-testid="logs-stub" />' },
        WorkspaceFiles: { template: '<div data-testid="files-stub" />' },
        WorkspaceManual: { template: '<div data-testid="manual-stub" />' },
        WorkspaceAcceptance: { template: '<div data-testid="acceptance-stub" />' },
        WorkspaceEvidence: { template: '<div data-testid="evidence-stub" />' },
        DiagnosticsCenter: DiagnosticsStub,
        ExportPanel: { props: ['initialTaskId', 'initialAttemptIds'], template: '<div data-testid="export-panel-stub" />' },
      },
    },
  })
  await flushPromises()
  return { wrapper, router, taskId }
}

describe('TaskWorkspace V4 工作台编排（B10/B11/B13/B15/G15/CG05/CG06）', () => {
  beforeEach(() => {
    taskWorkspaceMock.mockReset()
    taskActionMock.mockReset()
    diagnosticEventsMock.mockReset()
    sessionTicketMock.mockReset()
    diagnosticEventsMock.mockResolvedValue({ items: [] })
    taskWorkspaceMock.mockImplementation(async (_pid: number, tid: number) => baseWorkspace({}, { task: { id: tid, title: '任务 ' + tid } }))
  })

  afterEach(() => {
    document.body.innerHTML = ''
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('服务端 state.primary_action 驱动唯一主 CTA，点击切到诊断标签并嵌入 DiagnosticsCenter，失败卡含可复制诊断信息', async () => {
    taskWorkspaceMock.mockResolvedValue(baseWorkspace())
    const writeText = vi.fn(async (_text: string) => {})
    const origClipboardDesc = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })

    const { wrapper, router } = await mountWorkspace('/projects/1/validation/501', 501)

    const cta = wrapper.find('[data-testid="ws-primary-cta"]')
    expect(cta.exists()).toBe(true)
    expect(cta.text()).toBe('查看诊断')
    // 主标签齐全
    for (const key of ['overview', 'logs', 'terminal', 'files', 'access', 'acceptance', 'diagnostics', 'evidence']) {
      expect(wrapper.find(`[data-testid="ws-tab-${key}"]`).exists()).toBe(true)
    }

    // 失败卡展示真实 request_id、错误码、DiagnosticId 复制组件与复制诊断信息按钮
    expect(wrapper.find('[data-testid="ws-failure-card"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="failure-request-id"]').text()).toBe('req-ws-real-1001')
    expect(wrapper.text()).toContain('DEPLOY_EXIT_1')
    expect(wrapper.text()).toContain('复制诊断信息')
    expect(wrapper.findAllComponents(DiagnosticId).length).toBeGreaterThan(0)

    await wrapper.find('[data-testid="copy-diagnostics"]').trigger('click')
    await flushPromises()
    expect(writeText).toHaveBeenCalledTimes(1)
    const copied = String(writeText.mock.calls[0][0])
    expect(copied).toContain('req-ws-real-1001')
    expect(copied).toContain('DEPLOY_EXIT_1')
    expect(wrapper.text()).toContain('已复制诊断信息')

    // 点击主 CTA 切到诊断标签，不触发业务 API 写入
    await cta.trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.tab).toBe('diagnostics')
    const diag = wrapper.findComponent(DiagnosticsStub)
    expect(diag.exists()).toBe(true)
    expect(diag.props('embeddedTaskId')).toBe(501)
    expect(diag.props('embeddedAttemptId')).toBe(702)
    expect(taskActionMock).not.toHaveBeenCalled()

    wrapper.unmount()
    if (origClipboardDesc) Object.defineProperty(navigator, 'clipboard', origClipboardDesc)
    else delete (navigator as unknown as Record<string, unknown>).clipboard
  })

  it('非 Web 任务（endpoint_summary.no_web=true）不显示“可直接访问”，也不显示快捷打开应用按钮', async () => {
    taskWorkspaceMock.mockResolvedValue(baseWorkspace({
      aggregate_state: 'SUCCEEDED', business_outcome: 'PASS', state_label: '非 Web 验证已完成',
      phase: 'acceptance',
      primary_action: { id: 'acceptance', label: '开始业务验收' },
      allowed_actions: ['acceptance'],
      endpoint_summary: { policy: 'none', total: 0, required: 0, ready: 0, failed: 0, no_web: true, can_access: false },
      failure: {},
    }, { stages: [{ stage: 'precheck', state: 'SUCCEEDED' }], endpoints: [] }))

    const { wrapper } = await mountWorkspace()
    expect(wrapper.text()).not.toContain('可直接访问')
    expect(wrapper.find('[data-testid="quick-open-app"]').exists()).toBe(false)
    expect(wrapper.find('[data-testid="ws-failure-card"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('state.signoff.state === NEEDS_REVIEW 时全局显示复核提示，不在验收标签外隐藏', async () => {
    taskWorkspaceMock.mockResolvedValue(baseWorkspace({
      aggregate_state: 'NEEDS_REVIEW', state_label: '待复核',
      primary_action: { id: 'acceptance', label: '重新验收签验' },
      allowed_actions: ['acceptance', 'retry-check'],
      signoff: { state: 'NEEDS_REVIEW', check_generation: 4, signed_check_generation: 2 },
      failure: {},
    }))

    const { wrapper } = await mountWorkspace()
    expect(wrapper.text()).toContain('检查或入口配置已变更，当前签验需复核')
    expect(wrapper.text()).not.toContain('已签验可下载正式通过报告')
    // 未列在 allowed_actions 的 resume 不显示为次操作按钮
    expect(wrapper.find('.ws-primary-bar').text()).not.toContain('恢复/继续编排')
    wrapper.unmount()
  })

  it('切换任务取消旧请求并清空旧数据避免串台，unmount 后清理全部轮询定时器', async () => {
    vi.useFakeTimers()
    const controllers: AbortSignal[] = []
    taskWorkspaceMock.mockImplementation((_pid: number, tid: number, signal?: AbortSignal) => {
      if (signal) controllers.push(signal)
      if (tid === 501) {
        return new Promise(resolve => {
          setTimeout(() => resolve(baseWorkspace({}, { task: { id: 501, title: '旧任务 501' } })), 100)
        })
      }
      return Promise.resolve(baseWorkspace({}, { task: { id: tid, title: '新任务 ' + tid } }))
    })

    const { wrapper, router } = await mountWorkspace('/projects/1/validation/501')
    await vi.advanceTimersByTimeAsync(120)
    await flushPromises()
    expect(wrapper.text()).toContain('旧任务 501')

    // 切换 taskId 到 502：旧状态立即清空并加载新任务
    await router.push('/projects/1/validation/502')
    await flushPromises()
    await vi.advanceTimersByTimeAsync(10)
    await flushPromises()
    expect(taskWorkspaceMock.mock.calls.some(c => c[1] === 502)).toBe(true)
    expect(wrapper.text()).toContain('新任务 502')
    expect(wrapper.text()).not.toContain('旧任务 501')

    // 轮询确实在 2.5s 间隔触发
    taskWorkspaceMock.mockClear()
    await vi.advanceTimersByTimeAsync(2600)
    await flushPromises()
    expect(taskWorkspaceMock.mock.calls.length).toBeGreaterThanOrEqual(1)

    wrapper.unmount()
    taskWorkspaceMock.mockClear()
    await vi.advanceTimersByTimeAsync(20000)
    expect(taskWorkspaceMock.mock.calls.length).toBe(0)
    expect(vi.getTimerCount()).toBe(0)
    vi.useRealTimers()
  })

  it('resume 动作通过统一 taskAction 发送幂等 request_key，并支持 ACKNOWLEDGE_RECOVERY_REQUIRED 二次确认', async () => {
    taskWorkspaceMock.mockResolvedValue(baseWorkspace({
      primary_action: { id: 'resume', label: '恢复执行' },
      allowed_actions: ['resume', 'view-diagnostics'],
    }))
    taskActionMock
      .mockRejectedValueOnce(Object.assign(new Error('需确认现场恢复'), { status: 409, code: 'ACKNOWLEDGE_RECOVERY_REQUIRED', requestId: 'req-ack-1' }))
      .mockResolvedValueOnce({ ok: true })

    const { wrapper } = await mountWorkspace()
    await wrapper.find('[data-testid="ws-primary-cta"]').trigger('click')
    await flushPromises()

    expect(taskActionMock).toHaveBeenCalledTimes(1)
    const firstBody = taskActionMock.mock.calls[0][2] as Record<string, unknown>
    expect(firstBody.action).toBe('resume')
    expect(String(firstBody.request_key)).toMatch(/^[A-Za-z0-9_-]{8,64}$/)
    expect(wrapper.text()).toContain('存在执行结果不确定的步骤')

    const ackBtn = wrapper.findAll('button').find(b => b.text().includes('我已核对现场，确认继续恢复'))
    expect(ackBtn).toBeTruthy()
    await ackBtn!.trigger('click')
    await flushPromises()

    expect(taskActionMock).toHaveBeenCalledTimes(2)
    const secondBody = taskActionMock.mock.calls[1][2] as Record<string, unknown>
    expect(secondBody.action).toBe('resume')
    expect(secondBody.acknowledge_recovery).toBe(true)
    wrapper.unmount()
  })
})

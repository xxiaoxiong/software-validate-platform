import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import NewValidation from './NewValidation.vue'

const apiMock = vi.hoisted(() => ({
  validationTask: vi.fn(),
  createValidationTask: vi.fn(),
  patchDraft: vi.fn(),
  preflight: vi.fn(),
  orchestrate: vi.fn(),
  bundles: vi.fn(),
  bundle: vi.fn(),
  snapshots: vi.fn(),
  snapshot: vi.fn(),
  snapshotRaw: vi.fn(),
  recipes: vi.fn(),
  importReport: vi.fn(),
}))

vi.mock('../api', () => ({
  api: new Proxy(apiMock, { get: (target, prop) => target[prop as keyof typeof apiMock] || vi.fn(async () => ({})) }),
  newRequestKey: (prefix = 'rk') => `${prefix}_abcdefghijk1234567`,
}))

function defaultTask() {
  return {
    id: 99, title: '', draft_revision: 1, mode: 'standard',
    draft: { snapshot_id: null, bundle_id: null, deploy_mode: '', entrypoints: [], commands: [], ttl_hours: 12, non_web: false, endpoint_policy: 'required' },
  }
}

async function mountNew(path = '/projects/12/validation/new') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/projects/:projectId/validation/new', name: 'validation-new', component: NewValidation },
      { path: '/projects/:projectId/validation/:taskId', name: 'validation-workspace', component: { template: '<div data-testid="workspace-stub" />' } },
      { path: '/projects/:projectId/dashboard', name: 'dashboard', component: { template: '<div />' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  const wrapper = mount(NewValidation, {
    props: { projectId: 12, user: { id: 1, role: 'engineer' }, projectRole: 'engineer' },
    global: { plugins: [router] },
    attachTo: document.body,
  })
  await flushPromises()
  return { wrapper, router }
}

describe('三步新建验证流程与草稿冲突 UI（B03–B09/B14）', () => {
  beforeEach(() => {
    Object.values(apiMock).forEach(fn => fn.mockReset())
    apiMock.createValidationTask.mockResolvedValue(defaultTask())
    apiMock.validationTask.mockResolvedValue(defaultTask())
    apiMock.bundles.mockResolvedValue([])
    apiMock.snapshots.mockResolvedValue({ items: [], total: 0 })
    apiMock.patchDraft.mockImplementation(async (_pid: number, _id: number, body: { draft_revision: number; draft: unknown }) => ({
      ...defaultTask(), draft_revision: body.draft_revision + 1, draft: body.draft,
    }))
    apiMock.preflight.mockResolvedValue({
      ready: true, can_confirm: true, blockers: [], checks: [{ key: 'k1', label: '环境就绪', status: 'ready' }],
      draft_revision: 2, groups: { blockers: [], risks: [], suggestions: [] },
    })
    apiMock.orchestrate.mockResolvedValue({ attempt_id: 700, job_id: 800 })
  })
  afterEach(() => {
    document.body.innerHTML = ''
  })

  it('渲染 3 个步骤标签，URL 写入 task=99，进入第 3 步自动预检并一键确认进入工作区', async () => {
    const { wrapper, router } = await mountNew()
    expect(wrapper.find('[data-testid="step-tab-1"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="step-tab-2"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="step-tab-3"]').exists()).toBe(true)
    expect(router.currentRoute.value.query.task).toBe('99')

    await wrapper.find('[data-testid="step-tab-3"]').trigger('click')
    // 推进定时器与微任务以完成自动预检
    await new Promise(resolve => setTimeout(resolve, 1350))
    await flushPromises()
    expect(apiMock.preflight).toHaveBeenCalled()
    const confirmBtn = wrapper.find('[data-testid="confirm-start-btn"]')
    expect(confirmBtn.exists()).toBe(true)
    await confirmBtn.trigger('click')
    await flushPromises()
    expect(apiMock.orchestrate).toHaveBeenCalledTimes(1)
    expect(router.currentRoute.value.name).toBe('validation-workspace')
    expect(String(router.currentRoute.value.params.taskId)).toBe('99')
    wrapper.unmount()
  })

  it('STALE_DRAFT 冲突展示字段差异，选择保留本地时按服务端最新修订重新保存', async () => {
    const { wrapper } = await mountNew('/projects/12/validation/new?task=99')
    const remoteDraft = { ...defaultTask().draft, snapshot_id: 888 }
    let patchCalls = 0
    apiMock.patchDraft.mockImplementation(async (_pid: number, _id: number, body: { draft_revision: number }) => {
      patchCalls += 1
      if (patchCalls === 1) {
        const err = new Error('草稿已被更新（当前版本 7）') as Error & { code?: string; status?: number }
        err.code = 'STALE_DRAFT'
        err.status = 409
        throw err
      }
      return { ...defaultTask(), draft_revision: body.draft_revision + 1, draft: remoteDraft }
    })
    apiMock.validationTask.mockResolvedValue({ ...defaultTask(), draft_revision: 7, draft: remoteDraft })

    // 修改标题触发 watch 自动保存
    await wrapper.find('[data-testid="task-title-input"]').setValue('本地修改标题')
    await new Promise(resolve => setTimeout(resolve, 1200))
    await flushPromises()

    const banner = wrapper.find('[data-testid="draft-conflict-banner"]')
    expect(banner.exists()).toBe(true)
    expect(banner.attributes('data-kind')).toBe('conflict')

    // 找到“保留我的本地修改”按钮并点击
    const buttons = banner.findAll('button')
    const keepBtn = buttons.find(b => b.text().includes('保留我的本地修改'))
    expect(keepBtn).toBeTruthy()
    await keepBtn!.trigger('click')
    await flushPromises()
    // 第二次 patchDraft 必须使用服务端最新 draft_revision=7
    expect(apiMock.patchDraft.mock.calls[1][2].draft_revision).toBe(7)
    expect(wrapper.find('[data-testid="draft-conflict-banner"]').exists()).toBe(false)
    wrapper.unmount()
  })
})

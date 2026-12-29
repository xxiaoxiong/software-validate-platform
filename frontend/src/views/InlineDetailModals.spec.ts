import { afterEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { reactive } from 'vue'

const mocks = vi.hoisted(() => ({
  route: { params: {} as Record<string, unknown>, query: { tab: 'artifacts' } as Record<string, unknown> },
  router: { replace: vi.fn(async () => {}), push: vi.fn(async () => {}) },
  api: {
    artifacts: vi.fn(),
    products: vi.fn(),
    artifact: vi.fn(),
    analyzeArtifact: vi.fn(),
    contracts: vi.fn(async () => []),
    recipes: vi.fn(async () => []),
  },
  fetchExports: vi.fn(),
  fetchExportDetail: vi.fn(),
  listFiles: vi.fn(),
  readFile: vi.fn(),
  writeFile: vi.fn(),
  artifactPreview: vi.fn(),
}))

vi.mock('vue-router', () => ({
  useRoute: () => mocks.route,
  useRouter: () => mocks.router,
  RouterLink: { template: '<a><slot /></a>' },
}))
vi.mock('../api', () => ({
  api: {
    ...mocks.api,
    listFiles: mocks.listFiles,
    readFile: mocks.readFile,
    writeFile: mocks.writeFile,
    artifactPreview: mocks.artifactPreview,
  },
  downloadArtifact: vi.fn(),
  downloadContractRules: vi.fn(),
  openGuestDownload: vi.fn(),
}))
vi.mock('../app/confirm', () => ({ confirmAction: vi.fn(async () => true) }))
vi.mock('../app/useAutoRefresh', () => ({ useAutoRefresh: () => {} }))
vi.mock('../features/diagnostics/apiAdapter', () => ({
  fetchExports: mocks.fetchExports,
  fetchExportDetail: mocks.fetchExportDetail,
  createExport: vi.fn(),
  cancelExport: vi.fn(),
  downloadExport: vi.fn(),
  previewExport: vi.fn(),
}))

import Products from './Products.vue'
import ExportPanel from '../features/diagnostics/ExportPanel.vue'
import WorkspaceFiles from '../features/workspace/WorkspaceFiles.vue'
import WorkspaceAcceptance from '../features/workspace/WorkspaceAcceptance.vue'

afterEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
})

describe('按需详情/分析统一弹窗交互（不再内联插块顶走或遮盖列表）', () => {
  it('制品列表点「查看分析」打开原生 modal <dialog>，不插入内联分析面板，关闭后焦点回到原按钮', async () => {
    const art = { id: 223, name: 'cmd.sh', kind: 'script', state: 'READY', size_bytes: 59, sha256: 'a'.repeat(64) }
    mocks.api.artifacts.mockResolvedValue({ items: [art], total: 1, page: 1, page_size: 20 })
    mocks.api.artifact.mockResolvedValue({ ...art, analysis: { status: 'OK', details: { format: 'script', shebang: '#!/bin/sh' }, warnings: [], errors: [] } })

    const w = mount(Products, {
      props: { projectId: 1, user: { id: 1, role: 'admin' }, projectRole: 'admin' },
      attachTo: document.body,
    })
    await flushPromises()

    const listSection = w.find('section[aria-label="制品清单"]')
    expect(listSection.exists()).toBe(true)
    const prevBefore = listSection.element.previousElementSibling

    const viewBtn = w.findAll('button').find(b => b.text() === '查看分析')!
    await viewBtn.trigger('click')
    await flushPromises()

    const dlg = w.find('[data-testid="artifact-analysis-modal"]')
    expect(dlg.exists()).toBe(true)
    expect((dlg.element as HTMLDialogElement).open).toBe(true)
    expect(dlg.attributes('aria-label')).toContain('制品分析 · #223')
    expect(dlg.text()).toContain('cmd.sh')

    // 列表上方未插入新的 .surface 面板，列表 DOM 位置完全不变
    expect(w.find('section.artifact-analysis').exists()).toBe(false)
    expect(listSection.element.previousElementSibling).toBe(prevBefore)

    await dlg.findAll('button').find(b => b.text() === '关闭分析')!.trigger('click')
    await flushPromises()
    expect((dlg.element as HTMLDialogElement).open).toBe(false)
    expect(document.activeElement).toBe(viewBtn.element)
    w.unmount()
  })

  it('导出历史点「覆盖/缺失」打开弹窗展示 JSON，表格内不插入 expand-row 额外行', async () => {
    const row = { id: 'exp-1', mode: 'task', state: 'SUCCEEDED', detail: 'standard', created_at: '2026-12-29T12:00:00Z', file_sha256: 'b'.repeat(64) }
    mocks.fetchExports.mockResolvedValue({ items: [row] })
    mocks.fetchExportDetail.mockResolvedValue({ ...row, manifest: { per_source_coverage: { audit: 'complete' }, missing_ranges: [] } })

    const w = mount(ExportPanel, { props: { projectId: 1 }, attachTo: document.body })
    await flushPromises()

    const bodyRowsBefore = w.findAll('tbody tr').length
    expect(bodyRowsBefore).toBe(1)
    await w.find('[data-testid="export-coverage-exp-1"]').trigger('click')
    await flushPromises()

    const dlg = w.find('[data-testid="export-coverage-modal"]')
    expect((dlg.element as HTMLDialogElement).open).toBe(true)
    expect(dlg.text()).toContain('exp-1')
    expect(dlg.text()).toContain('per_source_coverage')
    expect(w.find('tr.expand-row').exists()).toBe(false)
    expect(w.findAll('tbody tr').length).toBe(1)

    await dlg.find('[data-testid="modal-dialog-close"]').trigger('click')
    await flushPromises()
    expect((dlg.element as HTMLDialogElement).open).toBe(false)
    w.unmount()
  })

  it('Guest 文件列表点「查看」以弹窗打开编辑区（textarea 在 dialog 内），不在文件表下方插入 file-viewer', async () => {
    mocks.listFiles.mockResolvedValue({ entries: [{ name: 'workspace.txt', path: '/opt/vvp-app/workspace.txt', is_dir: false, size: 12, mode: '0640' }] })
    mocks.readFile.mockResolvedValue({ path: '/opt/vvp-app/workspace.txt', content: 'hello guest\n', sha256: 'c'.repeat(64) })

    const w = mount(WorkspaceFiles, {
      props: { projectId: 1, sandbox: { id: 88, state: 'RUNNING' }, canWrite: true, userId: 1 },
      global: { mocks: { $router: mocks.router } },
      attachTo: document.body,
    })
    await flushPromises()
    expect(w.find('div.file-viewer').exists()).toBe(false)

    const viewBtn = w.findAll('button').find(b => b.text() === '查看')!
    await viewBtn.trigger('click')
    await flushPromises()

    const dlg = w.find('[data-testid="guest-file-modal"]')
    expect((dlg.element as HTMLDialogElement).open).toBe(true)
    const ta = dlg.find('textarea[aria-label="Guest 文件内容"]')
    expect(ta.exists()).toBe(true)
    expect((ta.element as HTMLTextAreaElement).value).toBe('hello guest\n')
    expect(w.find('section > div.file-viewer').exists()).toBe(false)
    expect(w.findAll('div.file-viewer').length).toBe(0)

    await dlg.findAll('button').find(b => b.text() === '关闭')!.trigger('click')
    await flushPromises()
    expect((dlg.element as HTMLDialogElement).open).toBe(false)
    w.unmount()
  })

  it('验收项点「预览」以弹窗展示证据文本，不在表格下方插入预览块挤压表单', async () => {
    mocks.artifactPreview.mockResolvedValue({ text: 'EVIDENCE_CONTENT_LINE_1\n' })
    const deployment = {
      id: 501,
      checklist: { items: [{ id: 'it-1', title: '服务可访问', evidence_required: true }] },
      acceptance: [{ item: 'it-1', status: 'PASS', evidence_artifact_id: 241, evidence_sha256: 'e'.repeat(64) }],
    }
    const w = mount(WorkspaceAcceptance, { props: { projectId: 1, deployment, canAccept: true, isEngineer: true }, attachTo: document.body })
    await flushPromises()

    await w.findAll('button').find(b => b.text().includes('预览'))!.trigger('click')
    await flushPromises()

    const dlg = w.find('[data-testid="evidence-preview-modal"]')
    expect((dlg.element as HTMLDialogElement).open).toBe(true)
    expect(dlg.text()).toContain('EVIDENCE_CONTENT_LINE_1')
    // 页面流中不残留预览块，下面的「填写单项验收记录」卡片位置不被顶动
    expect(w.text()).toContain('填写单项验收记录')
    expect(w.findAll('pre.log-viewer').length).toBe(1)
    expect(w.find('pre.log-viewer').element.closest('dialog')).not.toBeNull()

    await dlg.findAll('button').find(b => b.text() === '关闭预览')!.trigger('click')
    await flushPromises()
    expect((dlg.element as HTMLDialogElement).open).toBe(false)
    w.unmount()
  })
})

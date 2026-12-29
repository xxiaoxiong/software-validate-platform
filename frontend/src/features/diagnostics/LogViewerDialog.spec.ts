import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

const mocks = vi.hoisted(() => ({
  fetchLogSlice: vi.fn(),
}))
vi.mock('./apiAdapter', () => ({
  fetchLogSlice: mocks.fetchLogSlice,
}))

import LogViewerDialog from './LogViewerDialog.vue'

function deferred<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}

afterEach(() => {
  vi.clearAllMocks()
  document.body.innerHTML = ''
})

describe('LogViewerDialog 原生 modal 与敏感内容关闭清理（C03/C09/V04）', () => {
  it('使用原生 <dialog>，打开时加载并显示日志文本', async () => {
    mocks.fetchLogSlice.mockResolvedValue({ text: 'hello world log', offset: 0, next_offset: 15, total_bytes: 15, sha256: 'a'.repeat(64) })
    const w = mount(LogViewerDialog, { props: { logId: 12, projectId: 1 }, attachTo: document.body })
    await vi.waitFor(() => {
      expect(w.find('[data-testid="log-slice-text"]').exists()).toBe(true)
    })
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.tagName).toBe('DIALOG')
    expect(dlg.open).toBe(true)
    expect(w.find('[data-testid="log-slice-text"]').text()).toBe('hello world log')
    w.unmount()
  })

  it('关闭（logId 变 null）立即 abort 在飞请求，迟到响应绝不把敏感日志写回组件', async () => {
    const d = deferred<{ text: string; offset: number; next_offset: number; total_bytes: number }>()
    let capturedSignal: AbortSignal | undefined
    mocks.fetchLogSlice.mockImplementation((_pid: number, _lid: number, _params: unknown, _sys: boolean, signal?: AbortSignal) => {
      capturedSignal = signal
      return d.promise
    })
    const w = mount(LogViewerDialog, { props: { logId: 15, projectId: 1 }, attachTo: document.body })
    await nextTick(); await nextTick()
    expect(mocks.fetchLogSlice).toHaveBeenCalledTimes(1)
    expect(capturedSignal).toBeDefined()

    await w.setProps({ logId: null })
    await nextTick()
    expect(capturedSignal!.aborted).toBe(true)

    // 模拟服务端迟到返回包含敏感内容的日志
    d.resolve({ text: 'SECRET-LOG-CANARY-12345', offset: 0, next_offset: 22, total_bytes: 22 })
    await new Promise(r => setTimeout(r, 10))
    await nextTick()
    expect(w.html()).not.toContain('SECRET-LOG-CANARY-12345')
    expect(w.find('dialog').element.open).toBe(false)
    w.unmount()
  })

  it('卸载组件立即 abort 在飞请求', async () => {
    const d = deferred<unknown>()
    let capturedSignal: AbortSignal | undefined
    mocks.fetchLogSlice.mockImplementation((_p: unknown, _l: unknown, _pa: unknown, _s: unknown, signal?: AbortSignal) => {
      capturedSignal = signal
      return d.promise
    })
    const w = mount(LogViewerDialog, { props: { logId: 20, projectId: 1 }, attachTo: document.body })
    await nextTick(); await nextTick()
    w.unmount()
    expect(capturedSignal!.aborted).toBe(true)
    d.reject(new Error('aborted'))
    await new Promise(r => setTimeout(r, 5))
  })

  it('点击关闭按钮立即清空 slice 并 emit close', async () => {
    mocks.fetchLogSlice.mockResolvedValue({ text: 'private-content', offset: 0, next_offset: 14, total_bytes: 14 })
    const w = mount(LogViewerDialog, { props: { logId: 30, projectId: 1 }, attachTo: document.body })
    await vi.waitFor(() => {
      expect(w.text()).toContain('private-content')
    })
    await w.find('[data-testid="close-log-viewer"]').trigger('click')
    expect(w.emitted('close')?.length).toBe(1)
    expect(w.html()).not.toContain('private-content')
    w.unmount()
  })

  it('logId 为 null（未打开）时保持非 open 隐藏态，点击分页或关闭按钮不触发请求、后续仍能正常打开', async () => {
    const w = mount(LogViewerDialog, { props: { logId: null, projectId: 1 }, attachTo: document.body })
    await nextTick()
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.open).toBe(false)
    expect(mocks.fetchLogSlice).not.toHaveBeenCalled()

    const toolbarBtns = w.findAll('.log-toolbar button')
    for (const b of toolbarBtns) await b.trigger('click')
    await w.find('[data-testid="close-log-viewer"]').trigger('click')
    await nextTick()
    expect(dlg.open).toBe(false)
    expect(mocks.fetchLogSlice).not.toHaveBeenCalled()

    mocks.fetchLogSlice.mockResolvedValue({ text: 'visible-log', offset: 0, next_offset: 10, total_bytes: 10 })
    await w.setProps({ logId: 88 })
    await vi.waitFor(() => expect(w.text()).toContain('visible-log'))
    expect(dlg.open).toBe(true)
    w.unmount()
  })
})

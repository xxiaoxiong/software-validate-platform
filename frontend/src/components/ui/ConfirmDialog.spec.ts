import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import ConfirmDialog from './ConfirmDialog.vue'
import { confirmAction, confirmation, finishConfirmation } from '../../app/confirm'

afterEach(() => {
  finishConfirmation(false)
  document.body.innerHTML = ''
})

describe('ConfirmDialog 生命周期与 Promise 契约（C03/B03/V03）', () => {
  it('全局模式：确认按钮立即关闭原生 dialog 并以 true 完成 Promise', async () => {
    const p = confirmAction('确定执行吗？', { title: '危险操作', confirmLabel: '确定执行' })
    const w = mount(ConfirmDialog, { props: { ...confirmation }, attachTo: document.body })
    await nextTick()
    await nextTick()
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.open).toBe(true)

    await w.findAll('button').find(b => b.text() === '确定执行')!.trigger('click')
    expect(dlg.open).toBe(false)
    await expect(p).resolves.toBe(true)
    expect(confirmation.open).toBe(false)
    w.unmount()
  })

  it('连续两次相同 message 的确认请求（seq 递增）都能正常打开并各自独立完成', async () => {
    const p1 = confirmAction('相同文案')
    const w = mount(ConfirmDialog, { props: { ...confirmation }, attachTo: document.body })
    await nextTick(); await nextTick()
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.open).toBe(true)
    await w.findAll('button')[0].trigger('click')
    await expect(p1).resolves.toBe(false)

    // 更新为新 seq 的确认请求
    const p2 = confirmAction('相同文案')
    await w.setProps({ ...confirmation })
    await nextTick(); await nextTick()
    expect(dlg.open).toBe(true)
    await w.findAll('button')[1].trigger('click')
    await expect(p2).resolves.toBe(true)
    expect(dlg.open).toBe(false)
    w.unmount()
  })

  it('外部路由切换调用 finishConfirmation(false) 时 Promise 完成且 dialog 关闭', async () => {
    const p = confirmAction('待确认')
    const w = mount(ConfirmDialog, { props: { ...confirmation }, attachTo: document.body })
    await nextTick(); await nextTick()
    finishConfirmation(false)
    await w.setProps({ ...confirmation })
    await nextTick(); await nextTick()
    expect((w.find('dialog').element as HTMLDialogElement).open).toBe(false)
    await expect(p).resolves.toBe(false)
    w.unmount()
  })

  it('局部模式（TaskWorkspace 不传 open）：emit answer 并立即关闭', async () => {
    const w = mount(ConfirmDialog, { props: { message: '局部确认', confirmLabel: '继续' }, attachTo: document.body })
    await nextTick(); await nextTick()
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.open).toBe(true)
    await w.findAll('button')[1].trigger('click')
    expect(w.emitted('answer')).toEqual([[true]])
    expect(dlg.open).toBe(false)
    w.unmount()
  })
})

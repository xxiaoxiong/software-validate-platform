import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'

import ModalDialog from './ModalDialog.vue'

afterEach(() => {
  document.body.innerHTML = ''
})

describe('ModalDialog 原生模态原语（详情/分析/预览统一弹窗）', () => {
  it('open=false 时不 showModal、不占布局；open=true 时 showModal 打开并聚焦 dialog，关闭后把焦点还给触发按钮', async () => {
    const trigger = document.createElement('button')
    trigger.textContent = '查看分析'
    document.body.appendChild(trigger)
    trigger.focus()

    const w = mount(ModalDialog, {
      props: { open: false, title: '制品分析 · #12', closeText: '关闭分析' },
      slots: { default: '<p>分析内容</p>' },
      attachTo: document.body,
    })
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.open).toBe(false)

    await w.setProps({ open: true })
    await nextTick()
    expect(dlg.open).toBe(true)
    expect(document.activeElement).toBe(dlg)
    expect(w.text()).toContain('制品分析 · #12')
    expect(w.text()).toContain('分析内容')

    await w.find('[data-testid="modal-dialog-close"]').trigger('click')
    await nextTick()
    expect(dlg.open).toBe(false)
    expect(w.emitted('update:open')?.at(-1)).toEqual([false])
    expect(w.emitted('close')?.length).toBe(1)
    expect(document.activeElement).toBe(trigger)
    w.unmount()
  })

  it('Esc cancel 只关闭一次并同步关闭弹窗（原生 close 迟到也不重复 emit close）', async () => {
    const w = mount(ModalDialog, {
      props: { open: true, title: '详情' },
      attachTo: document.body,
    })
    await nextTick()
    const dlg = w.find('dialog').element as HTMLDialogElement
    expect(dlg.open).toBe(true)

    await w.find('dialog').trigger('cancel')
    await nextTick()
    dlg.dispatchEvent(new Event('close'))
    await nextTick()
    expect(dlg.open).toBe(false)
    expect(w.emitted('close')?.length).toBe(1)
    w.unmount()
  })
})

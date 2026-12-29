import { afterEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent } from 'vue'
import { hasOpenModalDialog, isTopOverlay, overlayStackSnapshot, pushOverlay, removeOverlay, resetOverlayStackForTests, shouldOverlayHandleEsc } from './overlay-stack'
import { vMenuDismiss } from './dismissibleMenu'

afterEach(() => {
  resetOverlayStackForTests()
  document.body.innerHTML = ''
})

describe('非模态浮层顶层栈与 Esc 仲裁（C02/C03/V04）', () => {
  it('只有最顶层非模态浮层且无打开的原生 dialog 时处理 Esc', () => {
    pushOverlay('drawer')
    pushOverlay('mobile')
    expect(isTopOverlay('mobile')).toBe(true)
    expect(shouldOverlayHandleEsc('mobile')).toBe(true)
    expect(shouldOverlayHandleEsc('drawer')).toBe(false)

    const dlg = document.createElement('dialog')
    dlg.setAttribute('open', '')
    document.body.appendChild(dlg)
    Object.defineProperty(dlg, 'open', { value: true, configurable: true })
    expect(hasOpenModalDialog()).toBe(true)
    expect(shouldOverlayHandleEsc('mobile')).toBe(false)
    dlg.remove()
    expect(shouldOverlayHandleEsc('mobile')).toBe(true)

    removeOverlay('mobile')
    expect(shouldOverlayHandleEsc('drawer')).toBe(true)
    expect(overlayStackSnapshot()).toEqual(['drawer'])
  })
})

describe('v-menu-dismiss 菜单生命周期指令（C03）', () => {
  function mountMenu(onItemClick?: (openAtClick: boolean) => void) {
    const Comp = defineComponent({
      directives: { menuDismiss: vMenuDismiss },
      setup() {
        return { onItemClick: () => onItemClick?.(document.querySelector('details')!.open) }
      },
      template: '<details v-menu-dismiss class="m"><summary>菜单</summary><div><button type="button" class="item" @click="onItemClick">执行</button></div></details>',
    })
    const wrapper = mount(Comp, { attachTo: document.body })
    return wrapper
  }

  it('打开后外部点击关闭菜单', () => {
    const w = mountMenu()
    const d = w.find('details').element as HTMLDetailsElement
    d.open = true
    document.body.click()
    expect(d.open).toBe(false)
    w.unmount()
  })

  it('Esc 仅在没有上层原生弹窗时关闭菜单并回焦 summary；有 dialog 时不误关', () => {
    const w = mountMenu()
    const d = w.find('details').element as HTMLDetailsElement
    const summary = w.find('summary').element as HTMLElement
    d.open = true

    const dlg = document.createElement('dialog')
    dlg.setAttribute('open', '')
    Object.defineProperty(dlg, 'open', { value: true, configurable: true })
    document.body.appendChild(dlg)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(d.open).toBe(true)
    dlg.remove()

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    expect(d.open).toBe(false)
    expect(document.activeElement).toBe(summary)
    w.unmount()
  })

  it('菜单项点击前先关闭 details（业务回调内 details.open 已为 false）', () => {
    let openInHandler: boolean | null = null
    const w = mountMenu(v => { openInHandler = v })
    const d = w.find('details').element as HTMLDetailsElement
    d.open = true
    w.find('button.item').trigger('click')
    expect(openInHandler).toBe(false)
    expect(d.open).toBe(false)
    w.unmount()
  })

  it('组件卸载后移除 document 监听器', () => {
    const w = mountMenu()
    w.unmount()
    expect(() => {
      document.body.click()
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))
    }).not.toThrow()
  })
})

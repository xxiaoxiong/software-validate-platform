/** `<details>` 浮层菜单生命周期增强指令 `vMenuDismiss`（C03）：外点关闭、Esc 仅顶层关闭并回焦 summary、菜单项点击先关再执行业务。 */
import type { Directive } from 'vue'
import { hasOpenModalDialog } from './overlay-stack'

interface MenuState {
  onDocPointerDown: (e: Event) => void
  onDocKeydown: (e: KeyboardEvent) => void
  onMenuClickCapture: (e: MouseEvent) => void
}

const states = new WeakMap<HTMLElement, MenuState>()

export function closeMenu(details: HTMLDetailsElement, restoreFocus: boolean): void {
  details.open = false
  if (restoreFocus) {
    const summary = details.querySelector('summary')
    summary?.focus({ preventScroll: true })
  }
}

export const vMenuDismiss: Directive<HTMLDetailsElement> = {
  mounted(el) {
    const onDocPointerDown = (e: Event) => {
      if (!el.isConnected) return
      if (!el.open) return
      const target = e.target as Node | null
      if (target && el.contains(target)) return
      closeMenu(el, false)
    }
    const onDocKeydown = (e: KeyboardEvent) => {
      if (!el.isConnected || !el.open || e.key !== 'Escape') return
      // 若有原生弹窗在上层，让原生弹窗自行处理 Esc，不误关底层菜单
      if (hasOpenModalDialog()) return
      e.preventDefault()
      e.stopPropagation()
      closeMenu(el, true)
    }
    // 捕获阶段先收起菜单并把焦点交还 summary，使随后子按钮打开的原生 dialog 记录 summary 为返回焦点目标
    const onMenuClickCapture = (e: MouseEvent) => {
      if (!el.open) return
      const target = e.target as HTMLElement | null
      if (!target || target.closest('summary')) return
      const actionable = target.closest('button, a')
      if (!actionable || (actionable instanceof HTMLButtonElement && actionable.disabled)) return
      closeMenu(el, true)
    }
    el.addEventListener('click', onMenuClickCapture, true)
    document.addEventListener('click', onDocPointerDown)
    document.addEventListener('keydown', onDocKeydown)
    states.set(el, { onDocPointerDown, onDocKeydown, onMenuClickCapture })
  },
  unmounted(el) {
    const st = states.get(el)
    if (!st) return
    el.removeEventListener('click', st.onMenuClickCapture, true)
    document.removeEventListener('click', st.onDocPointerDown)
    document.removeEventListener('keydown', st.onDocKeydown)
    states.delete(el)
  },
}

/** 非模态浮层（移动抽屉、事件详情抽屉等）的顶层栈与 Esc 仲裁（B03 / C02 / C03 / V04）。 */

const stack: string[] = []

export function pushOverlay(id: string): void {
  removeOverlay(id)
  stack.push(id)
}

export function removeOverlay(id: string): void {
  const idx = stack.indexOf(id)
  if (idx >= 0) stack.splice(idx, 1)
}

export function isTopOverlay(id: string): boolean {
  return stack.length > 0 && stack[stack.length - 1] === id
}

export function overlayStackSnapshot(): string[] {
  return [...stack]
}

/** 是否存在原生 <dialog> 弹窗打开（优先 :modal 判断，旧浏览器回退为任一 open dialog）。 */
export function hasOpenModalDialog(): boolean {
  if (typeof document === 'undefined') return false
  const openDialogs = Array.from(document.querySelectorAll<HTMLDialogElement>('dialog[open]')).filter(d => d.open !== false)
  if (!openDialogs.length) return false
  try {
    const modals = openDialogs.filter(d => d.matches(':modal'))
    if (modals.length) return true
    // 某些测试环境 polyfill 的 dialog.open=true 不匹配 :modal：若存在带 open 属性的 dialog 仍视为弹层打开
    return openDialogs.some(d => d.hasAttribute('open'))
  } catch {
    return openDialogs.length > 0
  }
}

/** 判断某个非模态浮层此刻是否应响应 Esc：它是当前最上层非模态浮层且没有打开的原生弹窗。 */
export function shouldOverlayHandleEsc(id: string): boolean {
  return isTopOverlay(id) && !hasOpenModalDialog()
}

export function resetOverlayStackForTests(): void {
  stack.length = 0
}

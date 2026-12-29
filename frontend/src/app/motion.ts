/** 动效动态偏好与无依赖回退（B02 / B03 / V17 / V20）。 */

export const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)'
export const MOBILE_NAV_QUERY = '(max-width: 760px)'
export const DARK_SCHEME_QUERY = '(prefers-color-scheme: dark)'

export function safeMatchMedia(query: string): MediaQueryList | null {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return null
  try {
    return window.matchMedia(query)
  } catch {
    return null
  }
}

export function prefersReducedMotion(): boolean {
  return Boolean(safeMatchMedia(REDUCED_MOTION_QUERY)?.matches)
}

/** 订阅媒体查询变化，兼容无 addEventListener 的旧浏览器（addListener 回退）。 */
export function subscribeMedia(query: string, listener: (matches: boolean) => void): () => void {
  const mql = safeMatchMedia(query)
  if (!mql) return () => {}
  const handler = (event: MediaQueryListEvent | MediaQueryList) => listener(Boolean(event.matches))
  if (typeof mql.addEventListener === 'function') {
    mql.addEventListener('change', handler as EventListener)
    return () => mql.removeEventListener('change', handler as EventListener)
  }
  const legacy = mql as unknown as { addListener?: (cb: (e: { matches: boolean }) => void) => void; removeListener?: (cb: (e: { matches: boolean }) => void) => void }
  const legacyHandler = (e: { matches: boolean }) => listener(Boolean(e.matches))
  legacy.addListener?.(legacyHandler)
  return () => legacy.removeListener?.(legacyHandler)
}

export function motionScrollBehavior(preferred: ScrollBehavior = 'smooth'): ScrollBehavior {
  return prefersReducedMotion() ? 'auto' : preferred
}

/** 设置元素 inert：支持原生 inert 的浏览器立即禁止 Tab/点击；不支持时叠加 aria-hidden 与回退属性 + 隐藏 tabindex 兜底。 */
export function setElementInert(el: HTMLElement | null | undefined, inert: boolean): void {
  if (!el) return
  const target = el as HTMLElement & { inert?: unknown }
  const supportsInert = typeof target.inert === 'boolean'
  if (supportsInert) target.inert = inert
  if (inert) {
    el.setAttribute('data-inert-fallback', 'true')
    el.setAttribute('aria-hidden', 'true')
    if (!supportsInert) {
      el.querySelectorAll<HTMLElement>('a[href], button, input, select, textarea, summary, [tabindex]').forEach((child: HTMLElement) => {
        if (!child.hasAttribute('data-prev-tabindex')) child.setAttribute('data-prev-tabindex', child.getAttribute('tabindex') ?? '')
        child.setAttribute('tabindex', '-1')
      })
    }
  } else {
    el.removeAttribute('data-inert-fallback')
    if (el.getAttribute('aria-hidden') === 'true') el.removeAttribute('aria-hidden')
    if (!supportsInert) {
      el.querySelectorAll<HTMLElement>('[data-prev-tabindex]').forEach((child: HTMLElement) => {
        const prev = child.getAttribute('data-prev-tabindex') || ''
        if (prev) child.setAttribute('tabindex', prev)
        else child.removeAttribute('tabindex')
        child.removeAttribute('data-prev-tabindex')
      })
    }
  }
}

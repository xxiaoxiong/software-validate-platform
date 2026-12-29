import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { motionScrollBehavior, prefersReducedMotion, setElementInert, subscribeMedia } from './motion'
import { applyTheme, readStoredTheme, setThemePreference } from './theme'

type ChangeHandler = (e: { matches: boolean }) => void

function installMatchMediaMock(initial: Record<string, boolean> = {}) {
  const state = { ...initial }
  const listeners = new Map<string, Set<ChangeHandler>>()
  const mock = vi.fn((query: string) => ({
    get matches() { return Boolean(state[query]) },
    media: query,
    onchange: null,
    addEventListener: (_type: string, cb: ChangeHandler) => {
      if (!listeners.has(query)) listeners.set(query, new Set())
      listeners.get(query)!.add(cb)
    },
    removeEventListener: (_type: string, cb: ChangeHandler) => {
      listeners.get(query)?.delete(cb)
    },
    addListener: (cb: ChangeHandler) => {
      if (!listeners.has(query)) listeners.set(query, new Set())
      listeners.get(query)!.add(cb)
    },
    removeListener: (cb: ChangeHandler) => { listeners.get(query)?.delete(cb) },
    dispatchEvent: () => true,
  })) as unknown as typeof window.matchMedia
  vi.stubGlobal('matchMedia', mock)
  if (typeof window !== 'undefined') window.matchMedia = mock
  return {
    set(query: string, matches: boolean) {
      state[query] = matches
      for (const cb of listeners.get(query) || []) cb({ matches })
    },
    listenerCount: (query: string) => listeners.get(query)?.size || 0,
  }
}

describe('减少动态效果与主题切换（B02 / D01 / V17 / V18）', () => {
  beforeEach(() => {
    localStorage.clear()
    document.documentElement.dataset.theme = 'light'
  })
  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
    document.documentElement.dataset.theme = 'light'
  })

  it('系统 reduced motion 动态开关立即改变 JS 行为与 smooth scroll 决策', () => {
    const m = installMatchMediaMock({ '(prefers-reduced-motion: reduce)': false })
    expect(prefersReducedMotion()).toBe(false)
    expect(motionScrollBehavior('smooth')).toBe('smooth')

    let observed = false
    const unsub = subscribeMedia('(prefers-reduced-motion: reduce)', v => { observed = v })
    m.set('(prefers-reduced-motion: reduce)', true)
    expect(observed).toBe(true)
    expect(prefersReducedMotion()).toBe(true)
    expect(motionScrollBehavior('smooth')).toBe('auto')

    m.set('(prefers-reduced-motion: reduce)', false)
    expect(prefersReducedMotion()).toBe(false)
    unsub()
    expect(m.listenerCount('(prefers-reduced-motion: reduce)')).toBe(0)
  })

  it('setElementInert 切换原生 inert、aria-hidden 与回退交互屏蔽属性', () => {
    const div = document.createElement('div')
    const btn = document.createElement('button')
    div.appendChild(btn)
    setElementInert(div, true)
    expect(div.inert).toBe(true)
    expect(div.getAttribute('data-inert-fallback')).toBe('true')
    expect(div.getAttribute('aria-hidden')).toBe('true')
    setElementInert(div, false)
    expect(div.inert).toBe(false)
    expect(div.hasAttribute('data-inert-fallback')).toBe(false)
    expect(div.hasAttribute('aria-hidden')).toBe(false)
  })

  it('主题默认浅色、持久化深色、system 跟随系统深浅色并动态切换', () => {
    const m = installMatchMediaMock({ '(prefers-color-scheme: dark)': false })
    expect(readStoredTheme()).toBe('light')
    expect(applyTheme('light')).toBe('light')
    expect(document.documentElement.dataset.theme).toBe('light')

    expect(setThemePreference('dark')).toBe('dark')
    expect(localStorage.getItem('vvp-theme')).toBe('dark')
    expect(document.documentElement.dataset.theme).toBe('dark')

    expect(setThemePreference('system')).toBe('light')
    expect(document.documentElement.dataset.theme).toBe('light')
    m.set('(prefers-color-scheme: dark)', true)
    applyTheme('system')
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(readStoredTheme()).toBe('system')
  })
})

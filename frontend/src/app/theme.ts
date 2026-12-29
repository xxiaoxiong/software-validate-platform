/** 浅/深/跟随系统主题管理（D01）：浅色为默认、本地持久化、系统偏好动态跟随、零整屏颜色过渡。 */
import { ref, type Ref } from 'vue'
import { DARK_SCHEME_QUERY, subscribeMedia } from './motion'

export type ThemePreference = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

export const THEME_STORAGE_KEY = 'vvp-theme'
export const themePreference: Ref<ThemePreference> = ref(readStoredTheme())

export function normalizeThemePreference(value: unknown): ThemePreference {
  return value === 'dark' || value === 'system' || value === 'light' ? value : 'light'
}

export function readStoredTheme(): ThemePreference {
  if (typeof localStorage === 'undefined') return 'light'
  try {
    return normalizeThemePreference(localStorage.getItem(THEME_STORAGE_KEY))
  } catch {
    return 'light'
  }
}

export function resolveTheme(pref: ThemePreference = themePreference.value): ResolvedTheme {
  if (pref === 'dark') return 'dark'
  if (pref === 'system') {
    if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
      try {
        return window.matchMedia(DARK_SCHEME_QUERY).matches ? 'dark' : 'light'
      } catch {
        return 'light'
      }
    }
    return 'light'
  }
  return 'light'
}

export function applyTheme(pref: ThemePreference = themePreference.value): ResolvedTheme {
  const resolved = resolveTheme(pref)
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.dataset.theme = resolved
  }
  themePreference.value = pref
  return resolved
}

export function setThemePreference(pref: ThemePreference): ResolvedTheme {
  const normalized = normalizeThemePreference(pref)
  try {
    localStorage.setItem(THEME_STORAGE_KEY, normalized)
  } catch {
    // 隐私模式禁用 localStorage 时仍对当前会话生效
  }
  return applyTheme(normalized)
}

let systemListenerInstalled = false

/** 应用启动时调用（幂等）：应用当前偏好并监听系统深浅色动态切换。 */
export function initTheme(): () => void {
  applyTheme(themePreference.value)
  if (systemListenerInstalled) return () => {}
  systemListenerInstalled = true
  const unsubscribe = subscribeMedia(DARK_SCHEME_QUERY, () => {
    if (themePreference.value === 'system') applyTheme('system')
  })
  return () => {
    unsubscribe()
    systemListenerInstalled = false
  }
}

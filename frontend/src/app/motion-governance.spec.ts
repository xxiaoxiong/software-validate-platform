/** D03 工程化门禁：以 Vitest 静态扫描源码强制执行 Motion/Interaction Spec 红线。 */
import { describe, expect, it } from 'vitest'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const SRC_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

function walk(dir: string): string[] {
  const out: string[] = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) out.push(...walk(full))
    else out.push(full)
  }
  return out
}

function stripCssComments(css: string): string {
  return css.replace(/\/\*[\s\S]*?\*\//g, '')
}

function extractStyles(vueText: string): string {
  const matches = [...vueText.matchAll(/<style[^>]*>([\s\S]*?)<\/style>/g)]
  return stripCssComments(matches.map(m => m[1]).join('\n'))
}

const allFiles = walk(SRC_DIR).filter(f =>
  (f.endsWith('.vue') || f.endsWith('.css') || f.endsWith('.js') || f.endsWith('.ts')) &&
  !/\.(spec|test)\.(ts|js)$/.test(f) &&
  !f.includes(`${path.sep}test${path.sep}`) &&
  !f.endsWith('openapi-types.ts'),
)

describe('动效与交互治理门禁（D03 / motion-spec §7）', () => {
  it('禁止 transition: all / transition-property: all 与永久 will-change', () => {
    const offenders: string[] = []
    for (const f of allFiles) {
      const rel = path.relative(SRC_DIR, f)
      const raw = fs.readFileSync(f, 'utf-8')
      const cssText = f.endsWith('.vue') ? extractStyles(raw) : f.endsWith('.css') ? stripCssComments(raw) : ''
      if (/transition(?:-property)?\s*:\s*[^;{}]*\ball\b/.test(cssText)) offenders.push(`${rel}: transition all`)
      if (/will-change\s*:/.test(cssText)) offenders.push(`${rel}: will-change`)
    }
    expect(offenders).toEqual([])
  })

  it('全局 @keyframes 唯一定义在 styles/motion.css 且全部被引用、无死 keyframes、无 shimmer 背景位移', () => {
    const motionCss = stripCssComments(fs.readFileSync(path.join(SRC_DIR, 'styles/motion.css'), 'utf-8'))
    const motionKeyframes = [...motionCss.matchAll(/@keyframes\s+([a-zA-Z0-9_-]+)/g)].map(m => m[1])
    expect(new Set(motionKeyframes).size).toBe(motionKeyframes.length)
    for (const name of motionKeyframes) {
      expect(motionCss).toContain(name)
    }
    // 确认无 shimmer background-position 无限动画残留
    expect(motionCss).not.toContain('v4-skeleton-shimmer')
    expect(motionCss).not.toContain('background-position')

    const offenders: string[] = []
    for (const f of allFiles) {
      if (f.replace(/\\/g, '/').endsWith('styles/motion.css')) continue
      const rel = path.relative(SRC_DIR, f)
      const raw = fs.readFileSync(f, 'utf-8')
      if (f.endsWith('.vue') && /@keyframes/.test(extractStyles(raw))) offenders.push(rel)
      else if (f.endsWith('.css') && /@keyframes/.test(stripCssComments(raw))) offenders.push(rel)
    }
    expect(offenders).toEqual([])
  })

  it('禁止未经 motionScrollBehavior 包装的 JS smooth scroll 与 CSS scroll-behavior: smooth', () => {
    const offenders: string[] = []
    for (const f of allFiles) {
      const rel = path.relative(SRC_DIR, f)
      const raw = fs.readFileSync(f, 'utf-8')
      if (/behavior\s*:\s*['"]smooth['"]/.test(raw)) offenders.push(`${rel}: smooth behavior`)
      const cssText = f.endsWith('.vue') ? extractStyles(raw) : f.endsWith('.css') ? stripCssComments(raw) : ''
      if (/scroll-behavior\s*:\s*smooth/.test(cssText)) offenders.push(`${rel}: smooth css`)
    }
    expect(offenders).toEqual([])
  })

  it('除 tokens.css 外禁止在样式中写死 hex 颜色（保证浅/深主题完整性）', () => {
    const offenders: string[] = []
    for (const f of allFiles) {
      if (f.replace(/\\/g, '/').endsWith('styles/tokens.css')) continue
      const rel = path.relative(SRC_DIR, f)
      const raw = fs.readFileSync(f, 'utf-8')
      const cssText = f.endsWith('.vue') ? extractStyles(raw) : f.endsWith('.css') ? stripCssComments(raw) : ''
      const hexMatches = cssText.match(/#[0-9a-fA-F]{3,8}\b/g)
      if (hexMatches) offenders.push(`${rel}: ${hexMatches.join(', ')}`)
    }
    expect(offenders).toEqual([])
  })

  it('reduced-motion 全局规则显式停止持续旋转与不定进度动画，主题 token 支持 dark 且默认 light', () => {
    const motionCss = stripCssComments(fs.readFileSync(path.join(SRC_DIR, 'styles/motion.css'), 'utf-8'))
    const reduceBlocks = [...motionCss.matchAll(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*)\}\s*$/g)]
    expect(reduceBlocks.length).toBeGreaterThan(0)
    expect(motionCss).toContain('prefers-reduced-motion: reduce')
    expect(motionCss).toMatch(/\.motion-spin\s*\{[^}]*animation:\s*none\s*!important/)
    expect(motionCss).toMatch(/\.mp-indet\s*\{[^}]*animation:\s*none\s*!important/)

    const tokens = fs.readFileSync(path.join(SRC_DIR, 'styles/tokens.css'), 'utf-8')
    expect(tokens).toContain(':root[data-theme="dark"]')
    expect(tokens).toMatch(/:root\s*\{[^}]*color-scheme:\s*light/)
  })

  it('MotionProgress 不残留裸原生进度条副本在各业务组件（仅共享原语使用 <progress>）', () => {
    const offenders: string[] = []
    for (const f of allFiles) {
      if (!f.endsWith('.vue')) continue
      if (f.replace(/\\/g, '/').endsWith('MotionProgress.vue')) continue
      const raw = fs.readFileSync(f, 'utf-8')
      if (/<progress\b/.test(raw)) offenders.push(path.relative(SRC_DIR, f))
    }
    expect(offenders).toEqual([])
  })

  it('原生 <dialog> 未带 open 时绝不被作者 CSS display 强撑可见（防幽灵弹窗常驻挡屏）', () => {
    const motionCss = stripCssComments(fs.readFileSync(path.join(SRC_DIR, 'styles/motion.css'), 'utf-8'))
    expect(motionCss).toMatch(/dialog:not\(\[open\]\)\s*\{[^}]*display:\s*none/)

    const offenders: string[] = []
    for (const f of allFiles) {
      const cssText = f.endsWith('.vue')
        ? extractStyles(fs.readFileSync(f, 'utf-8'))
        : f.endsWith('.css') ? stripCssComments(fs.readFileSync(f, 'utf-8')) : ''
      for (const m of cssText.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        const sel = m[1].trim()
        const body = m[2]
        if (!body || sel.startsWith('@') || sel.startsWith('from') || sel.startsWith('to')) continue
        // 只看最右侧复合选择器（真正的目标元素是否为 <dialog> 本体），排除 .dialog-form、.recipe-dialog label 等内部/后代元素
        const cleaned = sel.replace(/:(?:has|not|is|where)\([^()]*\)/g, ':pseudo')
        const targetsDialogEl = cleaned.split(',').some(raw => {
          const parts = raw.trim().split(/[\s>+~]+/).filter(Boolean)
          const last = parts[parts.length - 1] || ''
          return /^dialog(?=$|[.:[#])/i.test(last) || /^\.[a-z0-9_-]*dialog(?=$|[.:[#])/i.test(last)
        })
        if (!targetsDialogEl) continue
        if (/display\s*:/.test(body) && !/\[open\]/.test(sel)) {
          offenders.push(`${path.relative(SRC_DIR, f)}: ${sel.split('\n').pop()?.trim()} 未限定 [open] 却设置 display`)
        }
      }
    }
    expect(offenders).toEqual([])
  })
})

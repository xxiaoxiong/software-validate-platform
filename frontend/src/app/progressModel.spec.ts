import { describe, expect, it } from 'vitest'
import { deriveUploadProgress, normalizeProgress } from './progressModel'

describe('进度数值归一化（C06 / V08）', () => {
  it('value=0 与 value=100 准确映射，比例与百分比一致', () => {
    expect(normalizeProgress({ value: 0, max: 100 })).toMatchObject({ indeterminate: false, value: 0, ratio: 0, percentText: '0%' })
    expect(normalizeProgress({ value: 100, max: 100 })).toMatchObject({ indeterminate: false, value: 100, ratio: 1, percentText: '100%' })
  })

  it('未知/非法 total 返回不定进度，不伪造数值', () => {
    for (const max of [0, -10, null, undefined, NaN, Infinity]) {
      const r = normalizeProgress({ value: 512, max })
      expect(r.indeterminate).toBe(true)
      expect(r.percentText).toBeNull()
    }
  })

  it('NaN / Infinity / 负数 / 超范围 value 不产生 NaN 或假满格', () => {
    for (const value of [NaN, Infinity, -Infinity, null, undefined, 'bad']) {
      const r = normalizeProgress({ value, max: 1000 })
      expect(r.indeterminate).toBe(false)
      expect(r.ratio).toBe(0)
      expect(r.value).toBe(0)
    }
    expect(normalizeProgress({ value: -50, max: 100 }).value).toBe(0)
    expect(normalizeProgress({ value: 1500, max: 1000 }).value).toBe(1000)
    expect(normalizeProgress({ value: 1500, max: 1000 }).ratio).toBe(1)
  })

  it('接近完成但未完成时百分比向下取整，绝不提前显示 100%', () => {
    expect(normalizeProgress({ value: 99.8, max: 100 }).percentText).toBe('99%')
    expect(normalizeProgress({ value: 999, max: 1000 }).percentText).toBe('99%')
  })

  it('4GB+ / 6GiB / 10GiB / 20GiB 大字节精确计算，不发生 32 位截断', () => {
    const fourGiB = 4 * 1024 ** 3
    const sixGiB = 6 * 1024 ** 3
    const r1 = normalizeProgress({ value: fourGiB + 12345, max: sixGiB })
    expect(r1.value).toBe(fourGiB + 12345)
    expect(r1.ratio).toBeCloseTo((fourGiB + 12345) / sixGiB, 12)
    const tenGiB = 10 * 1024 ** 3
    const twentyGiB = 20 * 1024 ** 3
    const r2 = normalizeProgress({ value: tenGiB, max: twentyGiB })
    expect(r2.value).toBe(tenGiB)
    expect(r2.percentText).toBe('50%')
  })
})

describe('上传阶段语义：传输完成不等于校验/导入完成（§2.1 / C06 / V08）', () => {
  it('hash/upload 按字节比例，verify/finalize 不定态且完成态为 false', () => {
    expect(deriveUploadProgress({ phase: 'hash', bytes: 30, total: 100 })).toMatchObject({ indeterminate: false, phaseKey: 'hash', ratio: 0.3, complete: false })
    expect(deriveUploadProgress({ phase: 'upload', bytes: 75, total: 100 })).toMatchObject({ indeterminate: false, phaseKey: 'upload', ratio: 0.75, complete: false })

    const verify = deriveUploadProgress({ phase: 'verify', bytes: 100, total: 100 })
    expect(verify.indeterminate).toBe(true)
    expect(verify.complete).toBe(false)
    expect(verify.phaseLabel).toBe('服务端校验与分析')

    const fin = deriveUploadProgress({ phase: 'finalize', bytes: 5 * 1024 ** 3, total: 5 * 1024 ** 3, percent: 45 })
    expect(fin.indeterminate).toBe(true)
    expect(fin.complete).toBe(false)
    expect(fin.finalizePercentText).toBe('子阶段参考进度 45%')
    expect(fin.phaseLabel).toBe('服务端校验与分析')
  })

  it('done 才满格完成；暂停/失败/取消立即反映真实状态与色调', () => {
    expect(deriveUploadProgress({ phase: 'done', bytes: 100, total: 100 })).toMatchObject({ complete: true, ratio: 1, indeterminate: false, tone: 'good' })
    expect(deriveUploadProgress({ phase: 'upload', bytes: 40, total: 100, paused: true })).toMatchObject({ phaseKey: 'paused', tone: 'warn', ratio: 0.4, indeterminate: false })
    expect(deriveUploadProgress({ phase: 'upload', bytes: 40, total: 100, failed: true })).toMatchObject({ phaseKey: 'failed', tone: 'bad' })
    expect(deriveUploadProgress({ phase: 'upload', bytes: 40, total: 100, cancelled: true })).toMatchObject({ phaseKey: 'cancelled' })
  })
})

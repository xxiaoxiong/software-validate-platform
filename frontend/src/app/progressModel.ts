/** 进度数值与上传阶段纯模型（C06 / V08）。仅使用 Number 双精度，禁止 32 位位运算。 */

export interface NormalizedProgress {
  indeterminate: boolean
  value: number
  max: number
  ratio: number
  /** 展示用百分比文本：未完成时向下取整，绝不把 99.8% 显示成 100% */
  percentText: string | null
}

function isFiniteNum(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v)
}

export function clamp01(n: number): number {
  return Math.min(1, Math.max(0, n))
}

export function normalizeProgress(input: { value?: unknown; max?: unknown; indeterminate?: boolean }): NormalizedProgress {
  const maxValid = isFiniteNum(input.max) && input.max > 0
  if (input.indeterminate || !maxValid) {
    return { indeterminate: true, value: 0, max: 1, ratio: 0, percentText: null }
  }
  const max = input.max as number
  const raw = isFiniteNum(input.value) ? input.value : 0
  const value = Math.min(max, Math.max(0, raw))
  const ratio = clamp01(value / max)
  const pct = ratio >= 1 ? 100 : Math.floor(ratio * 100)
  return { indeterminate: false, value, max, ratio, percentText: `${pct}%` }
}

export type UploadPhaseKey = 'hash' | 'upload' | 'verify' | 'finalize' | 'done' | 'paused' | 'failed' | 'cancelled'

export interface UploadProgressModel extends NormalizedProgress {
  phaseKey: UploadPhaseKey | string
  phaseLabel: string
  complete: boolean
  tone: 'normal' | 'good' | 'bad' | 'warn'
  /** 服务端 finalize 子阶段参考进度（若有，仅作文字参考，不充当导入完成） */
  finalizePercentText: string | null
  bytesReceived: number
  bytesTotal: number | null
}

export function deriveUploadProgress(info: {
  phase?: string | null
  bytes?: unknown
  total?: unknown
  percent?: unknown
  paused?: boolean
  failed?: boolean
  cancelled?: boolean
} = {}): UploadProgressModel {
  const bytes = isFiniteNum(info.bytes) && info.bytes >= 0 ? info.bytes : 0
  const total = isFiniteNum(info.total) && info.total > 0 ? info.total : null
  const phase = info.phase || 'upload'

  if (info.cancelled || phase === 'cancelled') {
    return { ...normalizeProgress({ value: bytes, max: total, indeterminate: !total }), phaseKey: 'cancelled', phaseLabel: '已取消', complete: false, tone: 'warn', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
  }
  if (info.failed || phase === 'failed') {
    return { ...normalizeProgress({ value: bytes, max: total, indeterminate: !total }), phaseKey: 'failed', phaseLabel: '失败', complete: false, tone: 'bad', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
  }
  if (info.paused || phase === 'paused') {
    return { ...normalizeProgress({ value: bytes, max: total, indeterminate: !total }), phaseKey: 'paused', phaseLabel: '已暂停', complete: false, tone: 'warn', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
  }
  if (phase === 'done') {
    const full = normalizeProgress({ value: total || 1, max: total || 1 })
    return { ...full, phaseKey: 'done', phaseLabel: '已完成', complete: true, tone: 'good', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
  }
  if (phase === 'hash') {
    return { ...normalizeProgress({ value: bytes, max: total }), phaseKey: 'hash', phaseLabel: '本地计算 SHA-256', complete: false, tone: 'normal', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
  }
  if (phase === 'verify') {
    return { ...normalizeProgress({ indeterminate: true }), phaseKey: 'verify', phaseLabel: '服务端校验与分析', complete: false, tone: 'normal', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
  }
  if (phase === 'finalize') {
    const refPct = isFiniteNum(info.percent) && info.percent >= 0 ? Math.min(100, Math.floor(info.percent)) : null
    return {
      ...normalizeProgress({ indeterminate: true }),
      phaseKey: 'finalize', phaseLabel: '服务端校验与分析', complete: false, tone: 'normal',
      finalizePercentText: refPct !== null ? `子阶段参考进度 ${refPct}%` : null,
      bytesReceived: bytes, bytesTotal: total,
    }
  }
  // upload / 未知传输中阶段：未知总量时不定态
  const label = phase === 'upload' ? '正在传输分片' : '正在传输'
  return { ...normalizeProgress({ value: bytes, max: total }), phaseKey: phase, phaseLabel: label, complete: false, tone: 'normal', finalizePercentText: null, bytesReceived: bytes, bytesTotal: total }
}

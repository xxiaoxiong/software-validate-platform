import type { StageRow } from './types'

export const BUSINESS_STAGE_STEPS: Array<{ key: string; label: string; match: string[] }> = [
  { key: 'precheck', label: '预检', match: ['precheck'] },
  { key: 'plan', label: '计划', match: ['plan'] },
  { key: 'env', label: '环境复现', match: ['sandbox', 'repro'] },
  { key: 'deploy', label: '部署', match: ['deploy'] },
  { key: 'checks', label: '检查', match: ['checks'] },
  { key: 'endpoints', label: '入口', match: ['endpoints'] },
  { key: 'acceptance', label: '验收', match: ['acceptance'] },
]

export function formatDuration(startIso?: string | null, endIso?: string | null, nowMs = Date.now()): string {
  if (!startIso) return '未开始'
  const start = new Date(startIso).getTime()
  if (!Number.isFinite(start)) return '—'
  const end = endIso ? new Date(endIso).getTime() : nowMs
  if (!Number.isFinite(end)) return '—'
  const sec = Math.max(0, Math.round((end - start) / 1000))
  if (sec < 60) return `${sec} 秒`
  const mins = Math.floor(sec / 60)
  const remSec = sec % 60
  if (mins < 60) return remSec ? `${mins} 分 ${remSec} 秒` : `${mins} 分钟`
  const hours = Math.floor(mins / 60)
  return `${hours} 小时 ${mins % 60} 分`
}

export interface StageStripItem {
  key: string
  label: string
  state: string
  current: boolean
  problem: boolean
  durationText: string
  detailText: string
  failedStageKey: string
}

export function buildBusinessStageStrip(stages: StageRow[], phase = '', nowMs = Date.now()): StageStripItem[] {
  const map: Record<string, StageRow> = Object.fromEntries(stages.map(s => [s.stage, s]))
  const currentStage = stages.find(s => s.state === 'RUNNING') || (phase ? stages.find(s => s.stage === phase) : undefined)
  const terminalStates = new Set(['SUCCEEDED', 'SKIPPED'])

  return BUSINESS_STAGE_STEPS.map(step => {
    let rows = step.match.map(k => map[k]).filter(Boolean)
    // 验收阶段无独立 stage 行时，若前序全部完成且进入验收则显示等待/已签
    let state = 'PENDING'
    let started: string | null = null
    let finished: string | null = null
    if (rows.length) {
      if (rows.some(r => r.state === 'FAILED' || r.state === 'BLOCKED' || r.state === 'NEEDS_MANUAL_RECOVERY')) {
        const bad = rows.find(r => r.state === 'FAILED') || rows.find(r => r.state === 'NEEDS_MANUAL_RECOVERY') || rows.find(r => r.state === 'BLOCKED')!
        state = bad.state
      } else if (rows.some(r => r.state === 'RUNNING')) state = 'RUNNING'
      else if (rows.some(r => r.state === 'WAITING_MANUAL')) state = 'WAITING_MANUAL'
      else if (rows.every(r => terminalStates.has(r.state))) state = 'SUCCEEDED'
      else if (rows.some(r => r.state === 'CANCELLED')) state = 'CANCELLED'
      started = rows.map(r => r.started_at).filter(Boolean).sort()[0] || null
      finished = rows.length && rows.every(r => r.finished_at) ? rows.map(r => r.finished_at!).sort().slice(-1)[0] : null
    }
    const problem = ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(state)
    const current = currentStage ? step.match.includes(currentStage.stage) : false
    let detailText = ''
    if (state === 'RUNNING' && started) detailText = `进行中已耗时 ${formatDuration(started, null, nowMs)}`
    else if (started) detailText = `耗时 ${formatDuration(started, finished, nowMs)}`
    else detailText = '未开始'

    return {
      key: step.key,
      label: step.label,
      state,
      current,
      problem,
      durationText: state === 'RUNNING' && started ? formatDuration(started, null, nowMs) : (started ? formatDuration(started, finished, nowMs) : '—'),
      detailText,
      failedStageKey: problem ? (rows.find(r => ['FAILED', 'BLOCKED', 'NEEDS_MANUAL_RECOVERY'].includes(r.state))?.stage || step.match[0]) : '',
    }
  })
}

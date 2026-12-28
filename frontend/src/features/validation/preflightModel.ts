export interface PreflightItemLike {
  code?: string
  name?: string
  label?: string
  title?: string
  message?: string
  detail?: string
  status?: string
  state?: string
  level?: string
  severity?: string
  action?: string
  [key: string]: unknown
}

export interface PreflightGroups {
  blockers: PreflightItemLike[]
  risks: PreflightItemLike[]
  suggestions: PreflightItemLike[]
}

function textOf(item: PreflightItemLike): string {
  return String(item.label || item.title || item.name || item.code || item.message || '检查项')
}

function detailOf(item: PreflightItemLike): string {
  return String(item.detail || item.message || item.note || item.action || '')
}

/**
 * B09 预检分组：阻断 / 风险（需确认）/ 建议补充；只展示仍存在的项，不编造补齐状态。
 * 兼容后端 preflight.groups（新）和旧 checks/items 数组两种来源。
 */
export function groupPreflight(preflight: Record<string, unknown> | null | undefined): PreflightGroups {
  if (!preflight) return { blockers: [], risks: [], suggestions: [] }
  const serverGroups = preflight.groups as PreflightGroups | undefined
  if (serverGroups && Array.isArray(serverGroups.blockers) && Array.isArray(serverGroups.risks)) {
    return {
      blockers: serverGroups.blockers.map(item => ({ ...item, label: textOf(item), detail: detailOf(item) })),
      risks: (serverGroups.risks || []).map(item => ({ ...item, label: textOf(item), detail: detailOf(item) })),
      suggestions: (serverGroups.suggestions || []).map(item => ({ ...item, label: textOf(item), detail: detailOf(item) })),
    }
  }

  const blockers: PreflightItemLike[] = []
  const risks: PreflightItemLike[] = []
  const suggestions: PreflightItemLike[] = []
  const rawBlockers = Array.isArray(preflight.blockers) ? preflight.blockers as PreflightItemLike[] : []
  for (const item of rawBlockers) {
    blockers.push({ ...item, label: textOf(item), detail: detailOf(item) })
  }
  const checks = Array.isArray(preflight.checks) ? preflight.checks as PreflightItemLike[]
    : Array.isArray(preflight.items) ? preflight.items as PreflightItemLike[] : []
  for (const item of checks) {
    const st = String(item.status || item.state || '').toLowerCase()
    if (st === 'missing' || st === 'blocked') {
      if (!blockers.some(b => b.code === item.code && b.label === textOf(item))) {
        blockers.push({ ...item, label: textOf(item), detail: detailOf(item) })
      }
    } else if (st === 'needs_review' || st === 'risk' || st === 'warn' || st === 'warning') {
      risks.push({ ...item, label: textOf(item), detail: detailOf(item) })
    } else if (st === 'unknown' || st === 'unverified' || st === 'pending') {
      // 未验证事实绝不静默消失：归入需确认风险并显式标“未验证”
      const baseLabel = textOf(item)
      risks.push({ ...item, label: baseLabel.startsWith('未验证') ? baseLabel : `未验证 · ${baseLabel}`, detail: detailOf(item) })
    } else if (st === 'suggestion' || st === 'info') {
      suggestions.push({ ...item, label: textOf(item), detail: detailOf(item) })
    }
  }
  return { blockers, risks, suggestions }
}

/** 将服务端 digest（draft_revision + 关键输入摘要）转成前端标记：判断 preflight 是否仍对应当前 draft */
export function preflightIsFresh(
  preflight: Record<string, unknown> | null | undefined,
  currentDraftRevision: number,
): boolean {
  if (!preflight) return false
  const pr = Number(preflight.draft_revision ?? (preflight.draft as Record<string, unknown> | undefined)?.draft_revision)
  if (Number.isInteger(pr) && pr !== currentDraftRevision) return false
  return preflight.ready === true || preflight.can_confirm === true || preflight.ready === false || preflight.can_confirm === false
}

/** 草稿字段变更是否影响已做的预检（影响则标 preflight 过期，必须重新预检后才可确认提交） */
export function draftAffectsPreflight(changedKeys: string[]): boolean {
  const pureUiKeys = new Set(['title', 'description', 'notes', 'confirm_note', 'ui_step'])
  return changedKeys.some(k => !pureUiKeys.has(k))
}

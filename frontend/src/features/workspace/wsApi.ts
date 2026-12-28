import { api, request, buildQuery, newRequestKey } from '../../api'

export interface EndpointSessionTicket {
  launchUrl: string
  stableUrl: string
  warnings: string[]
  expiresAt: string | null
  raw: Record<string, unknown>
}

export interface EndpointShareItem {
  id: number | string
  label?: string
  ttl_seconds?: number
  expires_at?: string | null
  created_at?: string | null
  used_count?: number
  max_uses?: number | null
  revoked?: boolean
  [key: string]: unknown
}

export function wsNewRequestKey(): string {
  return newRequestKey('ws')
}

/** 为当前用户签发应用访问会话；优先 V4 session-ticket，旧后端回退 /access */
export async function openEndpointSession(projectId: number, endpointId: number): Promise<EndpointSessionTicket> {
  let data: Record<string, any>
  try {
    data = await api.sessionTicket(projectId, endpointId, {})
  } catch (err: any) {
    if (err?.status === 404 || err?.status === 405) {
      data = await api.endpointAccess(projectId, endpointId, {})
    } else {
      throw err
    }
  }
  const launchUrl = String(data?.launch_url || data?.url || '')
  return {
    launchUrl,
    stableUrl: String(data?.url || ''),
    warnings: Array.isArray(data?.warnings) ? data.warnings.map(String) : [],
    expiresAt: data?.expires_at || data?.session_expires_at || null,
    raw: data || {},
  }
}

export async function listEndpointShares(projectId: number, endpointId: number): Promise<EndpointShareItem[]> {
  const res = await api.endpointShares(projectId, endpointId)
  if (Array.isArray(res)) return res
  if (res && Array.isArray((res as { items?: unknown[] }).items)) return (res as { items: EndpointShareItem[] }).items
  return []
}

export function createEndpointShare(
  projectId: number,
  endpointId: number,
  body: { ttl_seconds: number; label: string; max_uses?: number | null },
): Promise<Record<string, any>> {
  return api.createEndpointShare(projectId, endpointId, body)
}

export function revokeEndpointShare(projectId: number, endpointId: number, shareId: number | string): Promise<unknown> {
  return api.revokeEndpointShare(projectId, endpointId, shareId)
}

export function patchEndpointConfig(projectId: number, endpointId: number, body: Record<string, unknown>): Promise<Record<string, any>> {
  return api.patchEndpoint(projectId, endpointId, body)
}

/** 尝试级动作统一入口；返回原始错误供 409 分类处理 */
export function runTaskAction(
  projectId: number,
  taskId: number,
  action: string,
  body: Record<string, unknown> = {},
): Promise<Record<string, any>> {
  return api.taskAction(projectId, taskId, { action, ...body })
}

/** 若统一动作端点尚未上线（404/405），允许调用方回退旧接口 */
export function isEndpointUnsupported(err: unknown): boolean {
  const status = (err as { status?: number } | null)?.status
  return status === 404 || status === 405
}

export function errorCodeOf(err: unknown): string {
  return String((err as { code?: string; error_code?: string } | null)?.code || (err as { error_code?: string } | null)?.error_code || '')
}

export async function fetchLatestFailureEvent(
  projectId: number,
  taskId: number,
  attemptId?: number | null,
  signal?: AbortSignal,
): Promise<Record<string, any> | null> {
  try {
    const res = await api.diagnosticEvents(projectId, { task_id: taskId, only_failures: true, limit: 20 }, signal)
    const items: Array<Record<string, any>> = Array.isArray(res) ? res : (Array.isArray(res?.items) ? res.items : [])
    const withReq = items.filter(item => item && item.request_id)
    if (!withReq.length) return items[0] || null
    if (attemptId) {
      const matched = withReq.find(item => Number(item.attempt_id) === Number(attemptId))
      if (matched) return matched
    }
    return withReq[0]
  } catch {
    return null
  }
}

export { request, buildQuery }

import { api, request, downloadDiagnosticExport } from '../../api'
import type {
  DiagnosticEvent, DiagnosticSummary, EventsPage, ExportItem, LogSlice,
} from './types'

export function fetchEvents(projectId: number | null, system: boolean, params: Record<string, unknown>, signal?: AbortSignal): Promise<EventsPage> {
  return system ? api.systemDiagnosticEvents(params, signal) : api.diagnosticEvents(projectId, params, signal)
}

export function fetchSummary(projectId: number | null, system: boolean, params: Record<string, unknown>, signal?: AbortSignal): Promise<DiagnosticSummary> {
  return system ? api.systemDiagnosticSummary(params, signal) : api.diagnosticSummary(projectId, params, signal)
}

export function fetchEventDetail(projectId: number | null, eventId: string, system = false, signal?: AbortSignal): Promise<DiagnosticEvent> {
  if (!system) return api.diagnosticEvent(projectId, eventId, signal)
  return request(`/system/diagnostics/events/${encodeURIComponent(eventId)}`, { signal })
}

export function fetchTaskDiagnostics(projectId: number, taskId: number, params: Record<string, unknown> = {}, signal?: AbortSignal): Promise<Record<string, unknown>> {
  return api.taskDiagnostics(projectId, taskId, params, signal)
}

export function fetchLogSlice(projectId: number | null, logId: number, params: Record<string, unknown>, system = false, signal?: AbortSignal): Promise<LogSlice> {
  return system ? api.systemDiagnosticLog(logId, params, signal) : api.diagnosticLog(projectId, logId, params, signal)
}

export function fetchExports(projectId: number | null, system: boolean, params: Record<string, unknown> = {}, signal?: AbortSignal): Promise<{ items: ExportItem[]; total?: number }> {
  return system ? api.systemDiagnosticExports(params, signal) : api.diagnosticExports(projectId, params, signal)
}

export function createExport(projectId: number | null, system: boolean, payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  return system ? api.createSystemDiagnosticExport(payload) : api.createDiagnosticExport(projectId, payload)
}

export function previewExport(projectId: number, payload: Record<string, unknown>): Promise<Record<string, unknown>> {
  return api.previewDiagnosticExport(projectId, payload)
}

export function cancelExport(projectId: number | null, exportId: string, system = false): Promise<Record<string, unknown>> {
  if (system) return request(`/system/diagnostics/exports/${exportId}/cancel`, { method: 'POST' })
  return api.cancelDiagnosticExport(projectId, exportId)
}

export function fetchExportDetail(projectId: number | null, exportId: string, system = false, signal?: AbortSignal): Promise<ExportItem> {
  return system
    ? request(`/system/diagnostics/exports/${exportId}`, { signal })
    : api.diagnosticExport(projectId, exportId, signal)
}

export function downloadExport(projectId: number | null, exportId: string, system = false) {
  return downloadDiagnosticExport(projectId as number, exportId, { system })
}

export function fetchSelfCheck(signal?: AbortSignal): Promise<Record<string, unknown>> {
  return api.diagnosticsSelfCheck(signal)
}

export function fetchPolicy() {
  return api.auditPolicy()
}

export function updatePolicy(body: Record<string, unknown>) {
  return api.updateAuditPolicy(body)
}

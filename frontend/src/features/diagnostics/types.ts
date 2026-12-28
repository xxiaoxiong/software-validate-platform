export type DiagCategory = 'audit' | 'timeline' | 'runtime' | 'all'
export type DiagTab = 'audit' | 'timeline' | 'logs' | 'results' | 'exports' | 'selfcheck'
export type QuickRange = '15m' | '1h' | '24h' | '7d' | '30d' | 'custom'

export interface EventFilters {
  task_id: string
  attempt_id: string
  job_id: string
  stage: string
  severity: string
  outcome: string
  actor_id: string
  source: string
  error_code: string
  trace_id: string
  request_id: string
  operation_id: string
  q: string
  onlyFailures: boolean
}

export interface DiagnosticEvent {
  id?: number
  event_id: string
  schema_version?: string
  category: string
  origin?: string
  source: string
  source_seq?: number
  occurred_at: string
  observed_at?: string
  project_id?: number | null
  scope?: string
  actor_type?: string
  actor_id?: string | null
  initiator_user_id?: number | null
  username?: string
  task_id?: number | null
  attempt_id?: number | null
  job_id?: number | null
  job_attempt_no?: number | null
  sandbox_id?: number | null
  deployment_run_id?: number | null
  check_run_id?: number | null
  endpoint_id?: number | null
  node_id?: number | null
  trace_id?: string | null
  request_id?: string | null
  span_id?: string | null
  operation_id?: string | null
  stage?: string | null
  event_type: string
  action?: string
  severity: string
  outcome: string
  error_code?: string | null
  message: string
  duration_ms?: number | null
  object_type?: string
  object_id?: string
  attributes?: Record<string, unknown>
  evidence_refs?: string[]
  redaction_version?: string
  integrity_status?: string
}

export interface CoverageInfo {
  sources?: Record<string, unknown>
  missing?: string[]
  sampled?: boolean
  timezone?: string
  from?: string
  to?: string
  high_watermark_id?: number
  window_default?: string
  [key: string]: unknown
}

export interface EventsPage {
  items: DiagnosticEvent[]
  next_cursor: string | null
  coverage: CoverageInfo
}

export interface SummaryBucket {
  t: string
  count: number
  error_count?: number
}

export interface NameCount {
  [key: string]: number | string
}

export interface DiagnosticSummary {
  total_events: number
  by_severity?: Record<string, number>
  by_outcome?: Record<string, number>
  by_category?: Record<string, number>
  by_source?: Record<string, number>
  by_stage?: Record<string, number>
  top_error_codes?: Array<{ error_code: string; count: number }>
  failed_stages?: Array<{ stage: string; count: number }>
  buckets?: SummaryBucket[]
  bucket_seconds?: number
  denominators?: Record<string, unknown>
  task_outcomes?: Record<string, unknown>
  duration_ms?: Record<string, number | null>
  sampled?: boolean
  truncated?: boolean
  coverage?: CoverageInfo
}

export interface ExportItem {
  id: string
  export_id?: string
  scope: string
  mode: 'time' | 'task'
  task_id?: number | null
  attempt_ids?: number[]
  from_at?: string | null
  to_at?: string | null
  timezone?: string
  state: string
  progress: number
  estimated_bytes?: number
  file_size?: number
  file_name?: string
  file_sha256?: string
  detail: string
  formats?: string[]
  expires_at: string
  created_at: string
  finished_at?: string | null
  error?: { error_code?: string; message?: string }
  truncated?: boolean
  missing_count?: number
  record_counts?: Record<string, number>
  manifest?: Record<string, unknown>
  filters?: Record<string, unknown>
  categories?: string[]
  coverage?: Record<string, unknown>
}

export interface LogSlice {
  text: string
  offset: number
  next_offset: number
  total_bytes: number
  truncated: boolean
  sha256?: string
  log?: Record<string, unknown>
}

export interface EventSpecItem {
  event_type: string
  title: string
  domain?: string
  default_severity?: string
  category?: string
}

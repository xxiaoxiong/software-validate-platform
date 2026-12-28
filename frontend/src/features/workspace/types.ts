export type WorkspaceTabKey =
  | 'overview' | 'logs' | 'terminal' | 'files' | 'access' | 'acceptance' | 'diagnostics' | 'evidence'

export interface PrimaryAction {
  id: string
  label: string
  reason?: string
}

export interface EndpointSummary {
  policy?: string
  total?: number
  required?: number
  ready?: number
  failed?: number
  no_web?: boolean
  can_access?: boolean
}

export interface SignoffInfo {
  state: string
  check_generation?: number | null
  signed_check_generation?: number | null
}

export interface FailureInfo {
  failure_class?: string
  error_code?: string
  stage?: string
  recoverable?: boolean
  message?: string
  request_id?: string | null
  recovery_hint?: string
}

export interface WorkspaceProgress {
  percent?: number | null
  measurable?: boolean
  note?: string
}

export interface WorkspaceState {
  schema_version?: string
  state_contract_version?: number
  task_id?: number
  attempt_id?: number | null
  state_revision?: number
  phase?: string
  aggregate_state?: string
  business_outcome?: string
  state_label?: string
  primary_action?: PrimaryAction | null
  allowed_actions?: string[]
  endpoint_summary?: EndpointSummary
  signoff?: SignoffInfo
  failure?: FailureInfo | null
  server_time?: string
  last_transition_at?: string | null
  stale?: boolean
  progress?: WorkspaceProgress
}

export interface StageError {
  message?: string
  error_code?: string
  request_id?: string
  details?: { request_id?: string; [key: string]: unknown }
  [key: string]: unknown
}

export interface StageRow {
  stage: string
  state: string
  progress?: number | null
  started_at?: string | null
  finished_at?: string | null
  job_id?: number | null
  error?: StageError | string | null
  recovery_hint?: string
  [key: string]: unknown
}

export interface ProbeLayer {
  layer: string
  status: string
  detail?: string
  http_status?: number | null
  health_state?: string
}

export interface ProbeDetail {
  http_status?: number | null
  health_state?: string
  health?: { state?: string; http_status?: number | null }
  layers?: ProbeLayer[]
  next_step?: string
  checked_at?: string
  access_error?: string
  [key: string]: unknown
}

export interface EndpointAccessInfo {
  url?: string
  mode?: string
  configured_mode?: string
  expires_at?: string | null
  session_expires_at?: string | null
  authorized?: boolean
  warnings?: string[]
  [key: string]: unknown
}

export interface EndpointRow {
  id: number
  name?: string
  protocol?: string
  port?: number
  path?: string
  source?: string
  entry_kind?: string
  non_web?: boolean
  required?: boolean
  expect_status?: number[]
  health_path?: string
  probe_status?: string
  entry_ready?: boolean
  can_access?: boolean
  access_state?: string
  last_probe_at?: string | null
  created_at?: string
  probe_detail?: ProbeDetail
  access?: EndpointAccessInfo | null
  [key: string]: unknown
}

export interface EndpointLayerSummary {
  statusLabel: string
  probeLabel: string
  tone: 'good' | 'bad' | 'warn' | 'neutral' | 'active'
  badgeStatus: string
  entryReady: boolean
  canOpen: boolean
  httpStatus: number | null
  failedLayers: string[]
  nextStep: string
  stableUrl: string
  noWeb: boolean
  revoked: boolean
  accessLabel: string
  layers: Array<{ key: string; label: string; status: string; text: string; detail: string; tone: string }>
}

export type ActionHandlerKind =
  | 'tab'
  | 'api-task-action'
  | 'orchestrate'
  | 'manual-verify'
  | 'convert-recipe'
  | 'download-report'
  | 'generate-report'
  | 'open-app'
  | 'external-diagnostics'
  | 'export-diagnostics'
  | 'link'

export interface ActionDescriptor {
  id: string
  canonicalId: string
  label: string
  reason: string
  kind: ActionHandlerKind
  tab: WorkspaceTabKey | null
  known: boolean
  isFallback: boolean
}

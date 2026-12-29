import { hashFile } from './app/hash-file'
import { combineSignals, createTimeoutSignal, delay, requestScope, throwIfAborted, timeoutSignal } from './app/request-scope'
import { sha256 } from '@noble/hashes/sha2.js'
import { bytesToHex } from '@noble/hashes/utils.js'

const BASE = '/api/v1'
const BUFFERED_DOWNLOAD_LIMIT = 64 * 1024 * 1024

export function getToken() {
  return localStorage.getItem('vvp_token') || ''
}

export function setToken(token) {
  if (token) localStorage.setItem('vvp_token', token)
  else localStorage.removeItem('vvp_token')
}

export class ApiError extends Error {
  constructor(message, { status, requestId, code, cause } = {}) {
    super(message, { cause })
    this.name = 'ApiError'
    this.status = status
    this.requestId = requestId
    this.code = code
  }
}

export async function request(path, options = {}) {
  const headers = new Headers(options.headers)
  const token = getToken()
  if (token && path !== '/auth/login') headers.set('Authorization', `Bearer ${token}`)
  const method = options.method || 'GET'
  let body = options.body
  if (body && !(body instanceof FormData || body instanceof Blob) && typeof body !== 'string') {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(body)
  }
  const signal = combineSignals(options.signal, method === 'GET' ? requestScope() : undefined)
  for (let attempt = 0; ; attempt++) {
    const timeoutHandle = createTimeoutSignal(options.timeoutMs ?? 45000)
    try {
      const requestSignal = combineSignals(signal, timeoutHandle.signal)
      const resp = await fetch(`${BASE}${path}`, { method, body, headers, signal: requestSignal, cache: 'no-store' })
      if (resp.status === 204) return null
      if (resp.ok && options.binary) return resp
      const text = await resp.text()
      let data = null
      if (text) {
        try { data = JSON.parse(text) } catch {
          if (resp.ok) throw new ApiError('服务返回了无法读取的响应。', { status: resp.status, code: 'INVALID_RESPONSE' })
        }
      }
      if (resp.ok) return data
      if (resp.status === 401 && path !== '/auth/login' && token && token === getToken()) {
        window.dispatchEvent(new Event('vvp:unauthorized'))
      }
      const detail = data?.message || data?.detail
      const message = typeof detail === 'string' ? detail : ({
        401: '请重新登录。', 403: '当前账号没有权限。', 404: '资源不存在或不可访问。',
        409: '资源状态已变化，请刷新后重试。', 422: '请检查提交的字段。',
        502: '网关暂时无法连接服务。', 503: '服务暂不可用。',
      })[resp.status] || '请求失败。'
      const requestId = data?.request_id || resp.headers.get('x-request-id')
      throw new ApiError(`${resp.status} ${message}${requestId ? `（请求 ${requestId}）` : ''}`, {
        status: resp.status, requestId, code: data?.error_code,
      })
    } catch (error) {
      if (signal?.aborted) throwIfAborted(signal)
      const transient = error instanceof TypeError || error.name === 'TimeoutError' || [502, 503, 504].includes(error.status)
      if (method === 'GET' && attempt === 0 && transient) {
        await delay(300, signal)
        continue
      }
      if (error instanceof ApiError) throw error
      throw new ApiError(error.name === 'TimeoutError' ? '等待服务响应超时。' : '无法连接服务，请检查网络后重试。', { cause: error })
    } finally {
      timeoutHandle.cancel()
    }
  }
}

const get = (path, signal) => request(path, { signal })
const post = (path, body) => request(path, { method: 'POST', body })
const put = (path, body) => request(path, { method: 'PUT', body })
const del = (path) => request(path, { method: 'DELETE' })

async function scopedRead(projectId, purpose, objectId, path, { signal, guestPath, headers } = {}) {
  const controllerSignal = combineSignals(signal, requestScope())
  const grant = await request(`/projects/${projectId}/read-tickets`, {
    method: 'POST', body: { purpose, object_id: objectId, ...(guestPath ? { path: guestPath } : {}) }, signal: controllerSignal,
  })
  const response = await fetch(BASE + path, {
    headers: { ...headers, Authorization: `Bearer ${getToken()}`, 'X-VVP-Read-Ticket': grant.ticket },
    signal: controllerSignal, cache: 'no-store',
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new ApiError(data?.message || `读取失败（${response.status}）`, { status: response.status, code: data?.error_code })
  }
  return response
}

// A resume key only holds an opaque session ID. The server's received-chunk list is authoritative.
export function newRequestKey(prefix = 'rk') {
  const rand = typeof crypto !== 'undefined' && crypto.randomUUID
    ? crypto.randomUUID().replace(/-/g, '')
    : Math.random().toString(36).slice(2) + Date.now().toString(36)
  return `${prefix}_${rand}`.slice(0, 60)
}

export function buildQuery(params = {}) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params || {})) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) query.set(key, value.join(','))
    else query.set(key, String(value))
  }
  const text = query.toString()
  return text ? `?${text}` : ''
}

function finalizeProgressPercent(phases) {
  if (!phases || typeof phases !== 'object') return null
  const weights = [['hash', 35], ['verify', 15], ['analysis', 50]]
  let sum = 0
  let known = 0
  for (const [name, weight] of weights) {
    const item = phases[name]
    if (!item || !item.status) continue
    known += 1
    if (item.status === 'SUCCEEDED') sum += weight
    else if (item.status === 'RUNNING') sum += weight * (typeof item.percent === 'number' ? Math.min(100, item.percent) / 100 : 0.5)
  }
  return known ? Math.round(sum) : null
}

async function pollArtifactFinalize(projectId, sessionId, {
  signal, onProgress, metadata = {}, pollMs = 1200, timeoutMs = 15 * 60 * 1000,
} = {}) {
  const deadline = Date.now() + timeoutMs
  let lastStatus = null
  while (Date.now() < deadline) {
    throwIfAborted(signal)
    const current = await get(`/projects/${projectId}/artifacts/upload-sessions/${sessionId}`, signal)
    lastStatus = current
    onProgress?.({
      phase: 'finalize', bytes: current.received_bytes ?? 0, total: current.size_bytes,
      percent: finalizeProgressPercent(current.phases), serverPhases: current.phases || {},
      uploadState: current.state, finalizeJobId: current.finalize_job_id, ...metadata,
    })
    if (current.state === 'COMPLETED' && current.artifact_id) {
      const artifact = current.artifact || await get(`/projects/${projectId}/artifacts/${current.artifact_id}`, signal)
      return { ...artifact, upload_id: sessionId }
    }
    if (['FAILED', 'ABORTED', 'EXPIRED'].includes(current.state)) {
      const errInfo = current.error || {}
      const failure = new ApiError(errInfo.message || `服务端文件校验/分析未通过（${current.state}）`, {
        status: current.state === 'ABORTED' ? 422 : 500,
        code: errInfo.error_code || 'FINALIZE_FAILED',
      })
      failure.uploadSession = {
        id: sessionId, state: current.state, finalizeJobId: current.finalize_job_id,
        retryable: current.state === 'FAILED',
      }
      throw failure
    }
    await delay(pollMs, signal)
  }
  const timeoutError = new ApiError('文件已在服务端排队或继续校验分析，可稍后继续查看进度。', {
    status: 202, code: 'FINALIZE_PENDING',
  })
  timeoutError.uploadSession = { id: sessionId, state: lastStatus?.state || 'FINALIZING', retryable: false }
  throw timeoutError
}

async function retryUploadFinalize(projectId, sessionId, { body = {}, signal, onProgress } = {}) {
  const done = await request(`/projects/${projectId}/artifacts/upload-sessions/${sessionId}/complete`, {
    method: 'POST', body, signal, timeoutMs: 15000,
  })
  if (done && done.id && ['READY', 'ANALYZED_WITH_WARNINGS'].includes(done.state)) return done
  return pollArtifactFinalize(projectId, sessionId, { signal, onProgress })
}

async function uploadWithSession(projectId, file, options = {}) {
  const {
    kind, productVersionId, deploymentMode, userId, onProgress, onSession, signal, guest,
    concurrency = 3, isPaused, finalizePollMs, finalizeTimeoutMs,
  } = options
  const report = (phase, bytes, extra = {}) => onProgress?.({ phase, bytes, total: file.size, ...extra })
  report('hash', 0)
  const digest = await hashFile(file, { signal, onProgress: bytes => report('hash', bytes) })
  const root = '/projects/' + projectId + '/artifacts/upload-sessions'
  const endpoint = guest ? `/projects/${projectId}/sandboxes/${guest.id}/files/upload-sessions` : root
  const key = guest
    ? JSON.stringify(['vvp-guest-upload-v1', userId, projectId, guest.id, guest.path, guest.overwrite, digest])
    : ['vvp-upload-v2', userId, projectId, productVersionId, kind, deploymentMode, digest].join(':')
  const remembered = localStorage.getItem(key)
  let session
  let replacement
  if (remembered) {
    try {
      const current = await get(endpoint + '/' + remembered, signal)
      if (current.state === 'COMPLETED' && (guest ? current.guest_receipt : current.artifact_id)) {
        const result = guest ? current.guest_receipt : (current.artifact || await get('/projects/' + projectId + '/artifacts/' + current.artifact_id, signal))
        if (localStorage.getItem(key) === remembered) localStorage.removeItem(key)
        report('done', file.size, { digest, resumed: true })
        return result
      }
      // FINALIZING 说明此前分片已全部落盘、服务端仍在后台 finalize：继续关联该会话而不重传分片
      if (['INIT', 'UPLOADING', 'FINALIZING', 'FAILED'].includes(current.state) && current.size_bytes === file.size && current.sha256 === digest) session = current
      else replacement = current.state
    } catch (failure) {
      if (failure.status !== 404 && failure.code !== 'GUEST_UPLOAD_TARGET_CHANGED') throw failure
      replacement = failure.code === 'GUEST_UPLOAD_TARGET_CHANGED' ? 'TARGET_CHANGED' : 'MISSING'
    }
  }
  const resumed = Boolean(session)
  if (!session) {
    const target = guest ? { path: guest.path, overwrite: guest.overwrite } : { filename: file.name }
    session = await request(endpoint, { method: 'POST', body: { ...target, size_bytes: file.size, sha256: digest } })
    localStorage.setItem(key, session.id)
  }
  onSession?.({ id: session.id, key })
  throwIfAborted(signal)
  const metadata = { digest, resumed, replacement }
  const received = new Set(session.received_chunks || [])
  const total = Math.ceil(file.size / session.chunk_size)
  let bytesDone = Math.min(file.size, session.received_bytes || 0)
  report('upload', bytesDone, { ...metadata, totalChunks: total })

  // 浏览器关闭/刷新后若服务端已进入 FINALIZING，缺失分片为空时直接进入 finalize 状态跟踪
  const queue = []
  for (let index = 0; index < total; index += 1) {
    if (!received.has(index)) queue.push(index)
  }
  const poolSize = Math.max(1, Math.min(4, Number(concurrency) || 3))
  const poolController = new AbortController()
  const poolSignal = combineSignals(signal, poolController.signal)
  const samples = [{ t: performance.now(), bytes: bytesDone }]

  async function putChunkWithRetry(index) {
    const start = index * session.chunk_size
    const blob = file.slice(start, start + session.chunk_size)
    let attempt = 0
    for (;;) {
      try {
        return await request(root + '/' + session.id + '/chunks/' + index, {
          method: 'PUT', headers: { 'Content-Type': 'application/octet-stream' }, body: blob, signal: poolSignal,
        })
      } catch (err) {
        if (poolSignal?.aborted) throw err
        const transient = err instanceof TypeError || err.name === 'TimeoutError' || [429, 500, 502, 503, 504].includes(err.status)
        if (!transient || attempt >= 2) throw err
        await delay(350 * (2 ** attempt), poolSignal)
        attempt += 1
      }
    }
  }

  let completedInBatch = 0
  async function worker() {
    while (queue.length > 0) {
      if (poolSignal?.aborted) return
      while (isPaused?.()) {
        if (poolSignal?.aborted) return
        await delay(400, poolSignal)
      }
      const index = queue.shift()
      if (index === undefined) return
      const ack = await putChunkWithRetry(index)
      completedInBatch += 1
      bytesDone = Math.max(bytesDone, ack.received_bytes || 0)
      const now = performance.now()
      samples.push({ t: now, bytes: bytesDone })
      while (samples.length > 2 && now - samples[0].t > 8000) samples.shift()
      const spanSec = (samples[samples.length - 1].t - samples[0].t) / 1000
      const speedBps = spanSec >= 0.3 && samples[samples.length - 1].bytes > samples[0].bytes
        ? (samples[samples.length - 1].bytes - samples[0].bytes) / spanSec
        : null
      const remaining = Math.max(0, file.size - bytesDone)
      const etaSeconds = speedBps && speedBps > 0 && remaining > 0 ? Math.round(remaining / speedBps) : null
      report('upload', bytesDone, {
        ...metadata, totalChunks: total, completedInBatch, speedBps: speedBps ? Math.round(speedBps) : null, etaSeconds,
        percent: file.size ? Math.round((bytesDone / file.size) * 100) : 100,
      })
    }
  }

  if (queue.length > 0) {
    try {
      await Promise.all(Array.from({ length: Math.min(poolSize, queue.length) }, () => worker()))
    } catch (failure) {
      poolController.abort()
      if (failure && typeof failure === 'object' && failure.uploadSession === undefined) {
        failure.uploadSession = { id: session.id, state: 'UPLOADING', retryable: true }
      }
      throw failure
    }
  }
  throwIfAborted(signal)
  if (guest) {
    report('verify', file.size, metadata)
    const complete = await request(endpoint + '/' + session.id + '/complete', {
      method: 'POST', body: undefined, signal, timeoutMs: 1800000,
    })
    if (localStorage.getItem(key) === session.id) localStorage.removeItem(key)
    report('done', file.size, metadata)
    return complete
  }

  // 制品上传：complete 为异步 finalize（202），随后通过状态接口跟踪哈希/校验/分析阶段
  try {
    report('verify', file.size, metadata)
    const accepted = await request(endpoint + '/' + session.id + '/complete', {
      method: 'POST',
      body: { kind, product_version_id: productVersionId, deployment_mode: deploymentMode },
      signal, timeoutMs: 15000,
    })
    if (accepted && accepted.id && ['READY', 'ANALYZED_WITH_WARNINGS'].includes(accepted.state)) {
      if (localStorage.getItem(key) === session.id) localStorage.removeItem(key)
      report('done', file.size, metadata)
      return accepted
    }
  } catch (completeError) {
    if (signal?.aborted) throw completeError
    // complete 请求网络中断时服务端可能已收到并入队：先读状态再决定是否重发 complete
    const probe = await get(endpoint + '/' + session.id, signal).catch(() => null)
    if (!probe || (probe.state === 'UPLOADING' && !probe.finalize_job_id)) {
      await retryUploadFinalizeRequestOnly()
    }
  }

  async function retryUploadFinalizeRequestOnly() {
    await request(endpoint + '/' + session.id + '/complete', {
      method: 'POST',
      body: { kind, product_version_id: productVersionId, deployment_mode: deploymentMode },
      signal, timeoutMs: 15000,
    }).catch(() => null)
  }

  const artifact = await pollArtifactFinalize(projectId, session.id, {
    signal, onProgress: (p) => report(p.phase, p.bytes, { ...metadata, ...p }), pollMs: finalizePollMs, timeoutMs: finalizeTimeoutMs,
  })
  if (localStorage.getItem(key) === session.id) localStorage.removeItem(key)
  report('done', file.size, metadata)
  return artifact
}

async function abandonArtifactUpload(projectId, session) {
  let cleanupPending = false
  try {
    await del(`/projects/${projectId}/artifacts/upload-sessions/${session.id}`)
  } catch (failure) {
    if (failure.status !== 404 && failure.code !== 'UPLOAD_CLEANUP_PENDING') throw failure
    cleanupPending = failure.code === 'UPLOAD_CLEANUP_PENDING'
  }
  if (localStorage.getItem(session.key) === session.id) localStorage.removeItem(session.key)
  return { cleanupPending }
}

export const api = {
  login: (username, password) => post('/auth/login', { username, password }),
  me: (signal) => get('/me', signal),
  changePassword: (body) => post('/auth/password', body),
  users: (query, signal) => get(`/users${query ? `?${new URLSearchParams(query)}` : ''}`, signal),
  createUser: (body) => post('/users', body),
  updateUser: (id, body) => request(`/users/${id}`, { method: 'PATCH', body }),

  projects: (signal) => get('/projects', signal),
  createProject: (body) => post('/projects', body),
  validationTasks: (projectId, filters = {}) =>
    get(`/projects/${projectId}/validation-tasks?${new URLSearchParams(filters)}`),
  validationTask: (projectId, id) => get(`/projects/${projectId}/validation-tasks/${id}`),
  deleteValidationTask: (projectId, id) => del(`/projects/${projectId}/validation-tasks/${id}`),
  validationAttempt: (projectId, taskId, attemptId, signal) => get(`/projects/${projectId}/validation-tasks/${taskId}/attempts/${attemptId}`, signal),
  createValidationTask: (projectId, body) => post(`/projects/${projectId}/validation-tasks`, body),
  createValidationAttempt: (projectId, id, body) => post(`/projects/${projectId}/validation-tasks/${id}/attempts`, body),
  patchDraft: (projectId, taskId, body) => request(`/projects/${projectId}/validation-tasks/${taskId}/draft`, { method: 'PATCH', body }),
  preflight: (projectId, taskId, body = {}) => post(`/projects/${projectId}/validation-tasks/${taskId}/preflight`, body),
  orchestrate: (projectId, taskId, body) => post(`/projects/${projectId}/validation-tasks/${taskId}/orchestrate`, body),
  resumeOrchestration: (projectId, taskId, body) => post(`/projects/${projectId}/validation-tasks/${taskId}/orchestrate/resume`, body),
  taskWorkspace: (projectId, taskId, signal) => get(`/projects/${projectId}/validation-tasks/${taskId}/workspace`, signal),
  workbench: (projectId, signal) => get(`/projects/${projectId}/workbench`, signal),
  bundles: (projectId, query = {}, signal) => get(`/projects/${projectId}/delivery-bundles?${new URLSearchParams(query)}`, signal),
  bundle: (projectId, id, signal) => get(`/projects/${projectId}/delivery-bundles/${id}`, signal),
  createBundle: (projectId, body) => post(`/projects/${projectId}/delivery-bundles`, body),
  updateBundle: (projectId, id, body) => put(`/projects/${projectId}/delivery-bundles/${id}`, body),
  publishBundle: (projectId, id) => post(`/projects/${projectId}/delivery-bundles/${id}/publish`, {}),
  reviseBundle: (projectId, id) => post(`/projects/${projectId}/delivery-bundles/${id}/revise`, {}),
  deleteBundle: (projectId, id) => del(`/projects/${projectId}/delivery-bundles/${id}`),
  artifactPreview: (projectId, id, signal) => get(`/projects/${projectId}/artifacts/${id}/preview`, signal),
  endpoints: (projectId, query = {}, signal) => get(`/projects/${projectId}/application-endpoints?${new URLSearchParams(query)}`, signal),
  declareEndpoint: (projectId, body) => post(`/projects/${projectId}/application-endpoints`, body),
  probeEndpoint: (projectId, id) => post(`/projects/${projectId}/application-endpoints/${id}/probe`, {}),
  endpointAccess: (projectId, id, body = {}) => post(`/projects/${projectId}/application-endpoints/${id}/access`, body),
  revokeEndpointAccess: (projectId, id) => del(`/projects/${projectId}/application-endpoints/${id}/access`),
  deleteEndpoint: (projectId, id) => del(`/projects/${projectId}/application-endpoints/${id}`),
  suggestEndpoints: (projectId, query) => post(`/projects/${projectId}/application-endpoints/suggest?${new URLSearchParams(query)}`, {}),
  manualSession: (projectId, taskId) => get(`/projects/${projectId}/validation-tasks/${taskId}/manual-session`),
  patchManual: (projectId, id, body) => request(`/projects/${projectId}/manual-sessions/${id}`, { method: 'PATCH', body }),
  verifyManual: (projectId, id) => post(`/projects/${projectId}/manual-sessions/${id}/verify`, {}),
  convertManual: (projectId, id, body) => post(`/projects/${projectId}/manual-sessions/${id}/convert`, body),
  members: (projectId, query, signal) => get(`/projects/${projectId}/members${query ? `?${new URLSearchParams(query)}` : ''}`, signal),
  memberCandidates: (projectId, query, signal) => get(`/projects/${projectId}/member-candidates?${new URLSearchParams(query)}`, signal),
  addMember: (projectId, body) => post(`/projects/${projectId}/members`, body),
  removeMember: (projectId, userId) => del(`/projects/${projectId}/members/${userId}`),
  updateSandboxQuota: (projectId, body) => put(`/projects/${projectId}/sandbox-quota`, body),

  dashboard: (projectId) => get(`/dashboard?project_id=${projectId}`),
  resources: (projectId) => get(`/projects/${projectId}/resources`),
  auditLogs: (projectId, page = 1, pageSize = 50) => get(`/projects/${projectId}/audit-logs?page=${page}&page_size=${pageSize}`),
  platformSettings: () => get('/system/settings'),
  compatibilityMatrix: (projectId) => get(`/projects/${projectId}/compatibility-matrix`),
  compatibilityGrid: (projectId, options) => {
    const params = new URLSearchParams(Object.entries(options).filter(([, value]) => value !== ''))
    return get(`/projects/${projectId}/compatibility-matrix/grid?${params}`)
  },

  customers: (projectId) => get(`/projects/${projectId}/customers`),
  createCustomer: (projectId, body) => post(`/projects/${projectId}/customers`, body),
  deleteCustomer: (projectId, id) => del(`/projects/${projectId}/customers/${id}`),
  importReport: (projectId, file, hostAlias, customerId) => {
    const form = new FormData()
    form.append('file', file)
    form.append('host_alias', hostAlias || '')
    if (customerId) form.append('customer_id', customerId)
    return request(`/projects/${projectId}/environment-reports/import`, { method: 'POST', body: form })
  },
  profiles: (projectId, query, signal) => get(`/projects/${projectId}/environment-profiles${query ? `?${new URLSearchParams(query)}` : ''}`, signal),
  collectors: (projectId, signal) => get(`/projects/${projectId}/collectors`, signal),
  profile: (projectId, id, signal) => get(`/projects/${projectId}/environment-profiles/${id}?snapshot_limit=1`, signal),
  deleteProfile: (projectId, id) => del(`/projects/${projectId}/environment-profiles/${id}`),
  profileSnapshots: (projectId, id) => get(`/projects/${projectId}/environment-profiles/${id}/snapshots`),
  snapshots: (projectId, { page = 1, page_size = 50, q = '', origin = '' } = {}) => {
    const query = new URLSearchParams({ page, page_size })
    if (q) query.set('q', q)
    if (origin) query.set('origin', origin)
    return get(`/projects/${projectId}/environment-snapshots?${query}`)
  },
  snapshot: (projectId, id, signal) => get(`/projects/${projectId}/environment-snapshots/${id}`, signal),
  deleteSnapshot: (projectId, id) => del(`/projects/${projectId}/environment-snapshots/${id}`),
  snapshotRaw: async (projectId, id) => {
    const response = await scopedRead(projectId, 'snapshot.raw', id, `/projects/${projectId}/environment-snapshots/${id}/raw`)
    return response.json()
  },
  envDiff: (projectId, body) => post(`/projects/${projectId}/environment-diffs`, body),

  products: (projectId, query, signal) => get(`/projects/${projectId}/products${query ? `?${new URLSearchParams(query)}` : ''}`, signal),
  createProduct: (projectId, body) => post(`/projects/${projectId}/products`, body),
  editProduct: (projectId, id, body) => request(`/projects/${projectId}/products/${id}`, { method: 'PUT', body }),
  product: (projectId, id, { includeArtifacts = true, includeAssetSummary = false } = {}, signal) => {
    const query = new URLSearchParams()
    if (!includeArtifacts) query.set('include_artifacts', 'false')
    if (includeAssetSummary) query.set('include_asset_summary', 'true')
    return get(`/projects/${projectId}/products/${id}${query.size ? `?${query}` : ''}`, signal)
  },
  createVersion: (projectId, productId, body) => post(`/projects/${projectId}/products/${productId}/versions`, body),
  productValidationHistory: (projectId, productId, versionId, page, pageSize = 20, signal) =>
    get(`/projects/${projectId}/products/${productId}/versions/${versionId}/validation-history?page=${page}&page_size=${pageSize}`, signal),
  uploadArtifact: uploadWithSession,
  abandonArtifactUpload,
  artifacts: (projectId, { versionId, page = 1, page_size = 20, q = '', sort, deploymentMode, summary } = {}, signal) => {
    const query = new URLSearchParams({ page, page_size })
    if (versionId) query.set('version_id', versionId)
    if (q) query.set('q', q)
    if (sort) query.set('sort', sort)
    if (deploymentMode) query.set('deployment_mode', deploymentMode)
    if (summary) query.set('summary', 'true')
    return get(`/projects/${projectId}/artifacts?${query}`, signal)
  },
  artifact: (projectId, id, signal) => get(`/projects/${projectId}/artifacts/${id}`, signal),
  analyzeArtifact: (projectId, id) => post(`/projects/${projectId}/artifacts/${id}/analyze`),
  deleteArtifact: (projectId, id) => del(`/projects/${projectId}/artifacts/${id}`),

  contracts: (projectId, versionId) => get(`/projects/${projectId}/product-versions/${versionId}/contracts`),
  createContract: (projectId, versionId, body) => post(`/projects/${projectId}/product-versions/${versionId}/contracts`, body),
  contract: (projectId, id) => get(`/projects/${projectId}/contracts/${id}`),
  saveContract: (projectId, id, body) => put(`/projects/${projectId}/contracts/${id}`, body),
  publishContract: (projectId, id) => post(`/projects/${projectId}/contracts/${id}/publish`),
  recipes: (projectId, versionId, { includeDrafts = false } = {}) =>
    get(`/projects/${projectId}/product-versions/${versionId}/recipes${includeDrafts ? '?include_drafts=true' : ''}`),
  createRecipe: (projectId, versionId, body) => post(`/projects/${projectId}/product-versions/${versionId}/recipes`, body),
  saveRecipe: (projectId, recipeId, body) => put(`/projects/${projectId}/recipes/${recipeId}`, body),
  checklists: (projectId, versionId) => get(`/projects/${projectId}/product-versions/${versionId}/acceptance-checklists`),
  publishChecklist: (projectId, versionId, body) => post(`/projects/${projectId}/product-versions/${versionId}/acceptance-checklists`, body),
  recipe: (projectId, id) => get(`/projects/${projectId}/recipes/${id}`),

  compatRuns: (projectId, query = {}, signal) => get(`/projects/${projectId}/compatibility-runs?${new URLSearchParams(query)}`, signal),
  compatRun: (projectId, id, signal) => get(`/projects/${projectId}/compatibility-runs/${id}`, signal),
  createCompatRun: (projectId, body) => post(`/projects/${projectId}/compatibility-runs`, body),
  plans: (projectId, query = {}, signal) => get(`/projects/${projectId}/reproduction-plans?${new URLSearchParams(query)}`, signal),
  plan: (projectId, id) => get(`/projects/${projectId}/reproduction-plans/${id}`),
  createPlan: (projectId, body) => post(`/projects/${projectId}/reproduction-plans`, body),
  revisePlan: (projectId, id, body) => post(`/projects/${projectId}/reproduction-plans/${id}/revise`, body),
  confirmPlan: (projectId, id, note, attemptId) => post(`/projects/${projectId}/reproduction-plans/${id}/confirm`, {
    note: note || '', validation_attempt_id: attemptId,
  }),

  images: (projectId) => get(`/projects/${projectId}/os-images`),
  createImage: (projectId, body) => post(`/projects/${projectId}/os-images`, body),
  verifyImage: (projectId, id, body) => post(`/projects/${projectId}/os-images/${id}/verify`, body),
  probeImage: (projectId, id, body) => post(`/projects/${projectId}/os-images/${id}/probe`, body),
  templates: (projectId) => get(`/projects/${projectId}/sandbox-templates`),
  createTemplate: (projectId, body) => post(`/projects/${projectId}/sandbox-templates`, body),
  duplicateTemplate: (projectId, id, name) =>
    post(`/projects/${projectId}/sandbox-templates/${id}/duplicate?name=${encodeURIComponent(name || '')}`, {}),

  sandboxes: (projectId, options = { page_size: 50 }, signal) =>
    get(`/projects/${projectId}/sandboxes?${new URLSearchParams(options)}`, signal),
  sandbox: (projectId, id) => get(`/projects/${projectId}/sandboxes/${id}`),
  createSandbox: (projectId, body) => post(`/projects/${projectId}/sandboxes`, body),
  deleteSandbox: (projectId, id) => del(`/projects/${projectId}/sandboxes/${id}`),
  startSandbox: (projectId, id) => post(`/projects/${projectId}/sandboxes/${id}/start`),
  stopSandbox: (projectId, id) => post(`/projects/${projectId}/sandboxes/${id}/stop`),
  extendSandbox: (projectId, id, body) => post(`/projects/${projectId}/sandboxes/${id}/extend`, body),
  resetSandbox: (projectId, id) => post(`/projects/${projectId}/sandboxes/${id}/reset`),
  revokeSandboxEgress: (projectId, id) => request(`/projects/${projectId}/sandboxes/${id}/egress/revoke`, {
    method: 'POST', timeoutMs: 85000,
  }),
  snapshotSandbox: (projectId, id, body) => post(`/projects/${projectId}/sandboxes/${id}/snapshots`, body),
  listFiles: (projectId, id, path) => get(`/projects/${projectId}/sandboxes/${id}/files?path=${encodeURIComponent(path || '/home/vvp')}`),
  readFile: (projectId, id, path) => get(`/projects/${projectId}/sandboxes/${id}/files/content?path=${encodeURIComponent(path)}`),
  writeFile: (projectId, id, body) => put(`/projects/${projectId}/sandboxes/${id}/files/content`, body),
  uploadGuestFile: (projectId, id, file, path, signal) => {
    const form = new FormData()
    form.append('file', file)
    form.append('path', path)
    return request(`/projects/${projectId}/sandboxes/${id}/files/upload`, { method: 'POST', body: form, signal, timeoutMs: 120000 })
  },
  uploadGuestFileInChunks: (projectId, id, file, path, overwrite, options) =>
    uploadWithSession(projectId, file, { ...options, guest: { id, path, overwrite } }),
  copyGuestArtifact: (projectId, id, body, signal) => request(`/projects/${projectId}/sandboxes/${id}/files/from-artifact`, {
    method: 'POST', body, signal, timeoutMs: 1800000,
  }),
  terminal: (projectId, sandboxId) => post(`/projects/${projectId}/sandboxes/${sandboxId}/terminal-sessions`),
  closeTerminal: (projectId, sessionId) => post(`/projects/${projectId}/terminal-sessions/${sessionId}/close`),
  previews: (projectId, sandboxId) => get(`/projects/${projectId}/preview-sessions${sandboxId ? `?sandbox_id=${sandboxId}` : ''}`),
  createPreview: (projectId, sandboxId, body) => post(`/projects/${projectId}/sandboxes/${sandboxId}/preview-sessions`, body),
  revokePreview: (projectId, id) => del(`/projects/${projectId}/preview-sessions/${id}`),

  deploymentRuns: (projectId, { page = 1, page_size = 30, state = '', mode = '', deployment_id, sort } = {}, signal) => {
    const query = new URLSearchParams({ page, page_size, state, mode })
    if (deployment_id) query.set('deployment_id', deployment_id)
    if (sort) query.set('sort', sort)
    return get(`/projects/${projectId}/deployment-runs?${query}`, signal)
  },
  deploymentRun: (projectId, id, signal) => get(`/projects/${projectId}/deployment-runs/${id}`, signal),
  deploymentRecovery: (projectId, id, signal) => get(`/projects/${projectId}/deployment-runs/${id}/recovery`, signal),
  deploymentStepLog: (projectId, runId, step, signal) => get(`/projects/${projectId}/deployment-runs/${runId}/steps/${step}/log`, signal),
  createDeployment: (projectId, body) => post(`/projects/${projectId}/deployment-runs`, body),
  rerunChecks: (projectId, id) => post(`/projects/${projectId}/deployment-runs/${id}/checks`),
  submitAcceptance: (projectId, id, body) => post(`/projects/${projectId}/deployment-runs/${id}/acceptance`, body),
  createReport: (projectId, id) => post(`/projects/${projectId}/deployment-runs/${id}/reports`),

  reports: (projectId, page = 1, filters = {}, signal) => {
    const query = new URLSearchParams({ page, page_size: filters.page_size || 20 })
    for (const [key, value] of Object.entries(filters)) if (value && key !== 'page_size') query.set(key, value)
    return get(`/projects/${projectId}/reports?${query}`, signal)
  },
  report: (projectId, id, signal) => get(`/projects/${projectId}/reports/${id}`, signal),
  deleteReport: (projectId, id) => del(`/projects/${projectId}/reports/${id}`),

  knowledgeNotes: (projectId, params = {}, signal) => {
    const query = new URLSearchParams()
    if (params.q) query.set('q', params.q)
    if (params.tag) query.set('tag', params.tag)
    if (params.report_id) query.set('report_id', params.report_id)
    if (params.page) query.set('page', String(params.page))
    if (params.sort) query.set('sort', params.sort)
    query.set('page_size', String(params.page_size || 50))
    return get(`/projects/${projectId}/knowledge-notes?${query.toString()}`, signal)
  },
  knowledgeNote: (projectId, id, signal) => get(`/projects/${projectId}/knowledge-notes/${id}`, signal),
  createKnowledgeNote: (projectId, body) => post(`/projects/${projectId}/knowledge-notes`, body),
  updateKnowledgeNote: (projectId, id, body) => request(`/projects/${projectId}/knowledge-notes/${id}`, { method: 'PATCH', body }),
  deleteKnowledgeNote: (projectId, id) => del(`/projects/${projectId}/knowledge-notes/${id}`),

  nodes: () => get('/execution-nodes'),
  updateNodeAdmission: (id, enabled) => request(`/execution-nodes/${id}/admission`, { method: 'PATCH', body: { enabled } }),
  createNode: (body) => post('/execution-nodes', body),
  syncNode: (id) => post(`/execution-nodes/${id}/sync`),
  reconcileNode: (id, projectId) => post(`/execution-nodes/${id}/reconcile?project_id=${projectId}`),
  reap: projectId => post(projectId ? `/system/reap?project_id=${projectId}` : '/system/reap'),

  jobs: (projectId, { page = 1, status = '', pageSize = 20, type = '', jobId = '', sort = 'newest', signal } = {}) =>
    get(`/projects/${projectId}/jobs?${new URLSearchParams({
      page, page_size: pageSize, sort, ...(status ? { status } : {}), ...(type ? { job_type: type } : {}), ...(jobId ? { job_id: jobId } : {}),
    })}`, signal),
  projectJob: (projectId, id, signal) => get(`/projects/${projectId}/jobs/${id}`, signal),
  job: (id, signal) => get(`/jobs/${id}`, signal),
  jobEvents: (id, { lastSeq = 0, signal } = {}) => get(`/jobs/${id}/events?last_seq=${lastSeq}`, signal),
  cancelJob: (id) => post(`/jobs/${id}/cancel`),

  // V4.1 状态契约、幂等动作与产品/上传新契约
  logout: () => request('/auth/logout', { method: 'POST', timeoutMs: 15000 }),
  taskState: (projectId, id, signal) => get(`/projects/${projectId}/validation-tasks/${id}/state`, signal),
  taskAction: (projectId, id, body) => post(`/projects/${projectId}/validation-tasks/${id}/actions`, body),
  retryCheck: (projectId, id, body = {}) => post(`/projects/${projectId}/deployment-runs/${id}/checks${buildQuery(body)}`),
  getUploadSession: (projectId, sessionId, signal) => get(`/projects/${projectId}/artifacts/upload-sessions/${sessionId}`, signal),
  completeUpload: (projectId, sessionId, body = {}, signal) => request(`/projects/${projectId}/artifacts/upload-sessions/${sessionId}/complete`, { method: 'POST', body, signal, timeoutMs: 15000 }),
  retryUploadFinalize,
  productSuggest: (projectId, body) => post(`/projects/${projectId}/products/suggest`, body),
  productResolve: (projectId, body) => post(`/projects/${projectId}/products/resolve`, body),

  // V4.1 应用入口：会话、分享与入口策略
  sessionTicket: (projectId, endpointId, body = {}) => post(`/projects/${projectId}/application-endpoints/${endpointId}/session-ticket`, body),
  createEndpointWithPolicy: (projectId, body) => post(`/projects/${projectId}/application-endpoints/with-policy`, body),
  patchEndpoint: (projectId, id, body) => request(`/projects/${projectId}/application-endpoints/${id}`, { method: 'PATCH', body }),
  endpointShares: (projectId, id, signal) => get(`/projects/${projectId}/application-endpoints/${id}/shares`, signal),
  createEndpointShare: (projectId, id, body) => post(`/projects/${projectId}/application-endpoints/${id}/shares`, body),
  revokeEndpointShare: (projectId, id, shareId) => del(`/projects/${projectId}/application-endpoints/${id}/shares/${shareId}`),
  endpointAccessSessions: (projectId, id, signal) => get(`/projects/${projectId}/application-endpoints/${id}/access-sessions`, signal),
  revokeAccessSession: (projectId, id, sessionId) => post(`/projects/${projectId}/application-endpoints/${id}/access-sessions/${sessionId}/revoke`, {}),

  // V4.1 日志与诊断中心
  diagnosticEvents: (projectId, params = {}, signal) => get(`/projects/${projectId}/diagnostics/events${buildQuery(params)}`, signal),
  diagnosticEvent: (projectId, eventId, signal) => get(`/projects/${projectId}/diagnostics/events/${encodeURIComponent(eventId)}`, signal),
  diagnosticSummary: (projectId, params = {}, signal) => get(`/projects/${projectId}/diagnostics/summary${buildQuery(params)}`, signal),
  taskDiagnostics: (projectId, taskId, params = {}, signal) => get(`/projects/${projectId}/validation-tasks/${taskId}/diagnostics${buildQuery(params)}`, signal),
  diagnosticLog: (projectId, logId, params = {}, signal) => get(`/projects/${projectId}/diagnostics/logs/${logId}${buildQuery(params)}`, signal),
  diagnosticEventCatalog: (projectId, signal) => get(`/projects/${projectId}/diagnostics/event-catalog`, signal),
  diagnosticExports: (projectId, params = {}, signal) => get(`/projects/${projectId}/diagnostics/exports${buildQuery(params)}`, signal),
  createDiagnosticExport: (projectId, body) => request(`/projects/${projectId}/diagnostics/exports`, { method: 'POST', body, timeoutMs: 15000 }),
  previewDiagnosticExport: (projectId, body) => request(`/projects/${projectId}/diagnostics/exports/preview`, { method: 'POST', body, timeoutMs: 15000 }),
  diagnosticExport: (projectId, exportId, signal) => get(`/projects/${projectId}/diagnostics/exports/${exportId}`, signal),
  cancelDiagnosticExport: (projectId, exportId) => post(`/projects/${projectId}/diagnostics/exports/${exportId}/cancel`, {}),

  // 系统级诊断与审计策略（平台管理员显式切换，权限后端强制）
  systemDiagnosticEvents: (params = {}, signal) => get(`/system/diagnostics/events${buildQuery(params)}`, signal),
  systemDiagnosticSummary: (params = {}, signal) => get(`/system/diagnostics/summary${buildQuery(params)}`, signal),
  systemDiagnosticExports: (params = {}, signal) => get(`/system/diagnostics/exports${buildQuery(params)}`, signal),
  createSystemDiagnosticExport: (body) => request(`/system/diagnostics/exports`, { method: 'POST', body, timeoutMs: 15000 }),
  systemDiagnosticLog: (logId, params = {}, signal) => get(`/system/diagnostics/logs/${logId}${buildQuery(params)}`, signal),
  diagnosticsSelfCheck: (signal) => get('/system/diagnostics/self-check', signal),
  auditPolicy: () => get('/system/audit-policy'),
  updateAuditPolicy: (body) => request('/system/audit-policy', { method: 'PUT', body }),

  // 运行版本与构建指纹（/version 与 /build-stamp.json 位于根路径，不在 /api/v1 下）
  versionInfo: async () => {
    const resp = await fetch('/version', { cache: 'no-store' })
    if (!resp.ok) throw new ApiError('无法读取后端版本信息', { status: resp.status })
    return resp.json()
  },
  frontendBuildStamp: async () => {
    const resp = await fetch('/build-stamp.json', { cache: 'no-store' })
    if (!resp.ok) return null
    return resp.json()
  },
}

export function streamDiagnostics(projectId, params = {}, { signal, onEvent } = {}) {
  return (async () => {
    const basePath = params.__system === true
      ? `/api/v1/system/diagnostics/stream`
      : `/api/v1/projects/${projectId}/diagnostics/stream`
    const { __system, ...cleanParams } = params
    const query = buildQuery(cleanParams)
    const response = await fetch(`${basePath}${query}`, {
      method: 'GET',
      headers: { Authorization: `Bearer ${getToken()}`, Accept: 'text/event-stream', 'Cache-Control': 'no-cache' },
      cache: 'no-store',
      signal: combineSignals(signal, requestScope()),
    })
    if (!response.ok) {
      const data = await response.json().catch(() => null)
      throw new ApiError(data?.message || `诊断流连接失败（${response.status}）`, { status: response.status, code: data?.error_code, requestId: data?.request_id })
    }
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
    let buffered = ''
    try {
      for (;;) {
        const { value, done } = await reader.read()
        if (done) return 'disconnected'
        buffered += String(value).replace(/\r\n/g, '\n')
        let boundary
        while ((boundary = buffered.indexOf('\n\n')) >= 0) {
          const frame = buffered.slice(0, boundary)
          buffered = buffered.slice(boundary + 2)
          const lines = frame.split('\n').filter(line => !line.startsWith(':'))
          if (!lines.length) continue
          const kindLine = lines.find(line => line.startsWith('event:'))
          const dataLines = lines.filter(line => line.startsWith('data:'))
          if (!dataLines.length) continue
          const raw = dataLines.map(line => line.replace(/^data:\s?/, '')).join('\n')
          try {
            onEvent?.(JSON.parse(raw), kindLine ? kindLine.slice(6).trim() : 'message')
          } catch {
            // 跳过无法解析的单帧，不打断流
          }
        }
      }
    } finally {
      await reader.cancel().catch(() => {})
      reader.releaseLock()
    }
  })()
}

export async function downloadDiagnosticExport(projectId, exportId, { system = false } = {}) {
  const path = system
    ? `/api/v1/projects/0/diagnostics/exports/${exportId}/download`
    : `/api/v1/projects/${projectId}/diagnostics/exports/${exportId}/download`
  const effectivePath = system ? `/api/v1/system/diagnostics/exports/${exportId}/download` : path
  const response = await fetch(effectivePath, {
    headers: { Authorization: `Bearer ${getToken()}` },
    cache: 'no-store',
  })
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new ApiError(data?.message || `导出包下载失败（${response.status}）`, {
      status: response.status, code: data?.error_code || data?.error?.error_code, requestId: data?.request_id,
    })
  }
  const disposition = response.headers.get('content-disposition') || ''
  const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i)
  const asciiMatch = disposition.match(/filename="?([^";]+)"?/i)
  const name = utf8Match ? decodeURIComponent(utf8Match[1]) : (asciiMatch ? asciiMatch[1] : `diagnostic-export-${exportId}.zip`)
  const blob = await response.blob()
  const sha256Header = response.headers.get('x-export-sha256') || ''
  let verified = null
  if (sha256Header && blob.size <= 64 * 1024 * 1024) {
    const digest = bytesToHex(sha256(new Uint8Array(await blob.arrayBuffer())))
    verified = digest.toLowerCase() === sha256Header.toLowerCase()
    if (!verified) throw new ApiError('下载的诊断包 SHA-256 与服务端摘要不一致，已阻止保存。', { code: 'EXPORT_CORRUPTED' })
  }
  saveBlob(blob, name.replace(/^.*[\\/]/, ''))
  return { name, sha256: sha256Header, verified }
}

export async function downloadReport(projectId, reportId, version) {
  await downloadFile(projectId, 'report.download', reportId, `/projects/${projectId}/reports/${reportId}/download`, {
    name: `report-${reportId}-v${version}.html`
  }, { signal: timeoutSignal(45000) })
}

export async function downloadSnapshot(projectId, snapshot, signal) {
  const path = `/projects/${projectId}/environment-snapshots/${snapshot.id}/raw`
  await downloadFile(projectId, 'snapshot.raw', snapshot.id, path, {
    name: `environment-snapshot-${snapshot.id}.json`, sha256: snapshot.raw_sha256,
  }, { signal })
}

export function downloadContractRules(contract) {
  const data = new Blob([JSON.stringify({ rules: contract.rules }, null, 2) + '\n'], { type: 'application/json' })
  saveBlob(data, `contract-${contract.id}-v${contract.version}.json`)
}

export async function openGuestDownload(projectId, sandboxId, row) {
  const path = `/projects/${projectId}/sandboxes/${sandboxId}/files/download?path=${encodeURIComponent(row.path)}`
  let writable
  if (row.size > BUFFERED_DOWNLOAD_LIMIT) {
    if (!window.showSaveFilePicker) throw new Error('此浏览器无法流式保存大文件，请用 Chromium 的本机或 HTTPS 工作台。')
    const destination = await window.showSaveFilePicker({ suggestedName: row.name })
    writable = await destination.createWritable()
  }
  const pieces = []
  const checksum = sha256.create()
  let written = 0
  let total = null
  let expected = ''

  async function finish(signal) {
    throwIfAborted(signal)
    if (bytesToHex(checksum.digest()) !== expected) throw new ApiError('Guest 文件摘要校验失败，请重新下载。', { code: 'DOWNLOAD_HASH_MISMATCH' })
    if (writable) await writable.close()
    else saveBlob(new Blob(pieces), row.name)
    pieces.length = 0
  }

  return {
    async transfer(signal, progress) {
      if (total !== null && written === total) return finish(signal)
      const headers = { 'X-VVP-Checksum': 'sha256' }
      if (written) {
        headers.Range = `bytes=${written}-`
        headers['If-Match'] = `"sha256-${expected}"`
      }
      let response
      try {
        response = await scopedRead(projectId, 'guest.download', sandboxId, path, { headers, signal, guestPath: row.path })
      } catch (failure) {
        if (failure.name === 'TypeError' || failure.status >= 500) throw new ApiError('下载连接中断，可以继续。', { code: 'DOWNLOAD_INTERRUPTED' })
        throw failure
      }
      const digest = response.headers.get('X-VVP-SHA256') || ''
      const length = response.headers.get('Content-Length') || ''
      const valid = /^[a-f0-9]{64}$/.test(digest) && /^\d+$/.test(length) && Number.isSafeInteger(Number(length))
      const partial = response.status === 206 && digest === expected &&
        response.headers.get('Content-Range') === `bytes ${written}-${total - 1}/${total}` && Number(length) === total - written
      if (!valid || (written ? !partial : response.status !== 200) || (!writable && Number(length) + written > BUFFERED_DOWNLOAD_LIMIT)) {
        await response.body.cancel().catch(() => {})
        throw new ApiError('Guest 下载范围或摘要无法确认。', { code: 'DOWNLOAD_IDENTITY_MISMATCH' })
      }
      if (!written) {
        expected = digest
        total = Number(length)
      }
      progress({ bytes: written, total })
      const reader = response.body.getReader()
      try {
        for (;;) {
          throwIfAborted(signal)
          const { value, done } = await reader.read().catch(failure => {
            if (failure.name === 'TypeError') throw new ApiError('下载连接中断，可以继续。', { code: 'DOWNLOAD_INTERRUPTED' })
            throw failure
          })
          if (done) break
          if (written + value.byteLength > total) throw new ApiError('Guest 下载长度不符。', { code: 'DOWNLOAD_IDENTITY_MISMATCH' })
          if (writable) await writable.write(value)
          else pieces.push(value)
          checksum.update(value)
          written += value.byteLength
          progress({ bytes: written, total })
        }
      } finally {
        await reader.cancel().catch(() => {})
        reader.releaseLock()
      }
      if (written !== total) throw new ApiError('下载中断，可以继续接收剩余内容。', { code: 'DOWNLOAD_INTERRUPTED' })
      await finish(signal)
    },
    async discard() {
      pieces.length = 0
      if (writable) await writable.abort().catch(() => {})
    },
  }
}

export async function downloadArtifact(projectId, artifact, signal) {
  const { id, name, size_bytes: size } = artifact
  await downloadFile(projectId, 'artifact.download', id, `/projects/${projectId}/artifacts/${id}/download`, { name, size }, { signal })
}

export async function downloadCollector(projectId, collector, signal) {
  const path = `/projects/${projectId}/collectors/${collector.architecture}/download?${new URLSearchParams({ sha256: collector.sha256 })}`
  const response = await request(path, { signal, binary: true })
  const blob = await response.blob()
  if (blob.size !== collector.bytes || await hashFile(blob, { signal }) !== collector.sha256) {
    throw new ApiError('采集器摘要不匹配，请刷新列表后重试。', { code: 'COLLECTOR_CHANGED' })
  }
  saveBlob(blob, collector.name)
}

async function downloadFile(projectId, purpose, objectId, path, { name, size = 0, sha256 }, options) {
  let destination
  const limit = BUFFERED_DOWNLOAD_LIMIT
  if (size > limit) {
    if (!window.showSaveFilePicker) throw new Error('此浏览器无法流式保存大文件，请用 Chromium 的本机或 HTTPS 工作台。')
    destination = await window.showSaveFilePicker({ suggestedName: name })
  }
  const response = await scopedRead(projectId, purpose, objectId, path, options)
  if (destination) {
    let file
    try {
      file = await destination.createWritable()
    } catch (error) {
      await response.body.cancel().catch(() => {})
      throw error
    }
    await response.body.pipeTo(file, { signal: options.signal })
    return
  }
  const length = response.headers.get('Content-Length')
  if (length === null || !/^\d+$/.test(length) || Number(length) > limit) {
    await response.body.cancel()
    throw new Error('无法确认文件可在浏览器缓冲区内保存，请刷新数据后重试。')
  }
  const blob = await response.blob()
  if (sha256 && await hashFile(blob, { signal: options.signal }) !== sha256) {
    throw new ApiError('文件摘要与归档记录不一致。', { code: 'DOWNLOAD_HASH_MISMATCH' })
  }
  saveBlob(blob, name)
}

function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export async function streamJobEvents(projectId, jobId, { lastSeq = 0, signal, onEvent }) {
  const response = await scopedRead(projectId, 'job.stream', jobId, `/jobs/${jobId}/stream?last_seq=${lastSeq}`, { signal })
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffered = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) return 'disconnected'
      buffered += value
      let boundary
      while ((boundary = buffered.indexOf('\n\n')) >= 0) {
        const lines = buffered.slice(0, boundary).split('\n')
        buffered = buffered.slice(boundary + 2)
        const kind = lines.find(line => line.startsWith('event: '))?.slice(7)
        if (!kind) continue
        const data = JSON.parse(lines.find(line => line.startsWith('data: ')).slice(6))
        if (kind === 'job-event') onEvent(data)
        else if (kind === 'end' || kind === 'reconnect') return kind
        else if (kind === 'error') throw new ApiError('事件连接已关闭，请重新连接。', { code: data.error_code })
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

// 统一长任务等待：轮询 Job 状态，供向导/沙箱详情复用。
export async function waitJob(jobId, { timeoutMs = 900000, intervalMs = 2000, onTick, signal = requestScope() } = {}) {
  const deadline = Date.now() + timeoutMs
  let job = null
  while (Date.now() < deadline) {
    job = await api.job(jobId, signal)
    if (onTick) await onTick(job)
    if (['SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'].includes(job.status)) return job
    await delay(intervalMs, signal)
  }
  return job
}

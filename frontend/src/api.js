const BASE = '/api/v1'

export function getToken() {
  return localStorage.getItem('vvp_token') || ''
}

export function setToken(token) {
  if (token) localStorage.setItem('vvp_token', token)
  else localStorage.removeItem('vvp_token')
}

async function request(path, options = {}) {
  const headers = { ...(options.headers || {}) }
  if (getToken()) headers.Authorization = `Bearer ${getToken()}`
  if (options.body && !(options.body instanceof FormData) && typeof options.body !== 'string') {
    headers['Content-Type'] = 'application/json'
    options.body = JSON.stringify(options.body)
  }
  const resp = await fetch(`${BASE}${path}`, { ...options, headers })
  if (resp.status === 204) return null
  const text = await resp.text()
  const data = text ? JSON.parse(text) : null
  if (!resp.ok) {
    const detail = (data && (data.message || data.detail)) || resp.statusText
    const err = new Error(`${resp.status} ${detail}`)
    err.status = resp.status
    throw err
  }
  return data
}

const get = (path) => request(path)
const post = (path, body) => request(path, { method: 'POST', body })
const put = (path, body) => request(path, { method: 'PUT', body })
const del = (path) => request(path, { method: 'DELETE' })

// 分片上传：浏览器端按服务端返回的 chunk_size 切分，逐块 PUT，最后 complete。
async function uploadArtifact(projectId, file, { kind, productVersionId, deploymentMode, onProgress }) {
  const digest = await sha256Hex(file)
  const session = await post(`/projects/${projectId}/artifacts/upload-sessions`, {
    filename: file.name,
    size_bytes: file.size,
    sha256: digest
  })
  const chunk = session.chunk_size
  const total = Math.max(1, Math.ceil(file.size / chunk))
  for (let index = 0; index < total; index += 1) {
    const blob = file.slice(index * chunk, (index + 1) * chunk)
    await fetch(`${BASE}/projects/${projectId}/artifacts/upload-sessions/${session.id}/chunks/${index}`, {
      method: 'PUT',
      headers: { Authorization: `Bearer ${getToken()}`, 'Content-Type': 'application/octet-stream' },
      body: blob
    }).then((resp) => {
      if (!resp.ok) throw new Error(`分片 ${index} 上传失败 ${resp.status}`)
    })
    if (onProgress) onProgress(Math.round(((index + 1) / total) * 100))
  }
  return post(`/projects/${projectId}/artifacts/upload-sessions/${session.id}/complete`, {
    kind,
    product_version_id: productVersionId,
    deployment_mode: deploymentMode
  })
}

async function sha256Hex(file) {
  const buffer = await file.arrayBuffer()
  const hash = await crypto.subtle.digest('SHA-256', buffer)
  return Array.from(new Uint8Array(hash))
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('')
}

export const api = {
  login: (username, password) => post('/auth/login', { username, password }),
  me: () => get('/me'),
  changePassword: (body) => post('/auth/password', body),
  users: () => get('/users'),
  createUser: (body) => post('/users', body),

  projects: () => get('/projects'),
  members: (projectId) => get(`/projects/${projectId}/members`),
  addMember: (projectId, body) => post(`/projects/${projectId}/members`, body),

  dashboard: (projectId) => get(`/dashboard?project_id=${projectId}`),
  resources: (projectId) => get(`/projects/${projectId}/resources`),
  auditLogs: (projectId) => get(`/projects/${projectId}/audit-logs?page_size=50`),
  compatibilityMatrix: (projectId) => get(`/projects/${projectId}/compatibility-matrix`),

  customers: (projectId) => get(`/projects/${projectId}/customers`),
  createCustomer: (projectId, body) => post(`/projects/${projectId}/customers`, body),
  importReport: (projectId, file, hostAlias, customerId) => {
    const form = new FormData()
    form.append('file', file)
    form.append('host_alias', hostAlias || '')
    if (customerId) form.append('customer_id', customerId)
    return request(`/projects/${projectId}/environment-reports/import`, { method: 'POST', body: form })
  },
  profiles: (projectId) => get(`/projects/${projectId}/environment-profiles`),
  profile: (projectId, id) => get(`/projects/${projectId}/environment-profiles/${id}`),
  profileSnapshots: (projectId, id) => get(`/projects/${projectId}/environment-profiles/${id}/snapshots`),
  snapshots: (projectId) => get(`/projects/${projectId}/environment-snapshots?page_size=50`),
  snapshot: (projectId, id) => get(`/projects/${projectId}/environment-snapshots/${id}`),
  snapshotRaw: (projectId, id) => get(`/projects/${projectId}/environment-snapshots/${id}/raw`),
  envDiff: (projectId, body) => post(`/projects/${projectId}/environment-diffs`, body),

  products: (projectId) => get(`/projects/${projectId}/products`),
  createProduct: (projectId, body) => post(`/projects/${projectId}/products`, body),
  product: (projectId, id) => get(`/projects/${projectId}/products/${id}`),
  createVersion: (projectId, productId, body) => post(`/projects/${projectId}/products/${productId}/versions`, body),
  uploadArtifact,
  artifacts: (projectId) => get(`/projects/${projectId}/artifacts`),
  artifact: (projectId, id) => get(`/projects/${projectId}/artifacts/${id}`),
  analyzeArtifact: (projectId, id) => post(`/projects/${projectId}/artifacts/${id}/analyze`),
  artifactDownloadUrl: (projectId, id) => `${BASE}/projects/${projectId}/artifacts/${id}/download`,

  contracts: (projectId, versionId) => get(`/projects/${projectId}/product-versions/${versionId}/contracts`),
  createContract: (projectId, versionId, body) => post(`/projects/${projectId}/product-versions/${versionId}/contracts`, body),
  contract: (projectId, id) => get(`/projects/${projectId}/contracts/${id}`),
  saveContract: (projectId, id, body) => put(`/projects/${projectId}/contracts/${id}`, body),
  publishContract: (projectId, id) => post(`/projects/${projectId}/contracts/${id}/publish`),
  recipes: (projectId, versionId) => get(`/projects/${projectId}/product-versions/${versionId}/recipes`),
  createRecipe: (projectId, versionId, body) => post(`/projects/${projectId}/product-versions/${versionId}/recipes`, body),
  recipe: (projectId, id) => get(`/projects/${projectId}/recipes/${id}`),

  compatRuns: (projectId) => get(`/projects/${projectId}/compatibility-runs`),
  compatRun: (projectId, id) => get(`/projects/${projectId}/compatibility-runs/${id}`),
  createCompatRun: (projectId, body) => post(`/projects/${projectId}/compatibility-runs`, body),
  plans: (projectId) => get(`/projects/${projectId}/reproduction-plans`),
  plan: (projectId, id) => get(`/projects/${projectId}/reproduction-plans/${id}`),
  createPlan: (projectId, body) => post(`/projects/${projectId}/reproduction-plans`, body),
  confirmPlan: (projectId, id, note) => post(`/projects/${projectId}/reproduction-plans/${id}/confirm`, { note: note || '' }),

  images: (projectId) => get(`/projects/${projectId}/os-images`),
  createImage: (projectId, body) => post(`/projects/${projectId}/os-images`, body),
  verifyImage: (projectId, id, body) => post(`/projects/${projectId}/os-images/${id}/verify`, body),
  templates: (projectId) => get(`/projects/${projectId}/sandbox-templates`),
  createTemplate: (projectId, body) => post(`/projects/${projectId}/sandbox-templates`, body),
  duplicateTemplate: (projectId, id, name) =>
    post(`/projects/${projectId}/sandbox-templates/${id}/duplicate?name=${encodeURIComponent(name || '')}`, {}),

  sandboxes: (projectId) => get(`/projects/${projectId}/sandboxes?page_size=50`),
  sandbox: (projectId, id) => get(`/projects/${projectId}/sandboxes/${id}`),
  createSandbox: (projectId, body) => post(`/projects/${projectId}/sandboxes`, body),
  deleteSandbox: (projectId, id) => del(`/projects/${projectId}/sandboxes/${id}`),
  startSandbox: (projectId, id) => post(`/projects/${projectId}/sandboxes/${id}/start`),
  stopSandbox: (projectId, id) => post(`/projects/${projectId}/sandboxes/${id}/stop`),
  resetSandbox: (projectId, id) => post(`/projects/${projectId}/sandboxes/${id}/reset`),
  snapshotSandbox: (projectId, id, body) => post(`/projects/${projectId}/sandboxes/${id}/snapshots`, body),
  listFiles: (projectId, id, path) => get(`/projects/${projectId}/sandboxes/${id}/files?path=${encodeURIComponent(path || '/home/vvp')}`),
  readFile: (projectId, id, path) => get(`/projects/${projectId}/sandboxes/${id}/files/content?path=${encodeURIComponent(path)}`),
  writeFile: (projectId, id, body) => put(`/projects/${projectId}/sandboxes/${id}/files/content`, body),
  terminal: (projectId, sandboxId) => post(`/projects/${projectId}/sandboxes/${sandboxId}/terminal-sessions`),
  closeTerminal: (projectId, sessionId) => post(`/projects/${projectId}/terminal-sessions/${sessionId}/close`),
  previews: (projectId) => get(`/projects/${projectId}/preview-sessions`),
  createPreview: (projectId, sandboxId, body) => post(`/projects/${projectId}/sandboxes/${sandboxId}/preview-sessions`, body),
  revokePreview: (projectId, id) => del(`/projects/${projectId}/preview-sessions/${id}`),

  deploymentRuns: (projectId) => get(`/projects/${projectId}/deployment-runs?page_size=30`),
  deploymentRun: (projectId, id) => get(`/projects/${projectId}/deployment-runs/${id}`),
  createDeployment: (projectId, body) => post(`/projects/${projectId}/deployment-runs`, body),
  rerunChecks: (projectId, id) => post(`/projects/${projectId}/deployment-runs/${id}/checks`),
  submitAcceptance: (projectId, id, body) => post(`/projects/${projectId}/deployment-runs/${id}/acceptance`, body),
  createReport: (projectId, id) => post(`/projects/${projectId}/deployment-runs/${id}/reports`),

  reports: (projectId) => get(`/projects/${projectId}/reports`),
  report: (projectId, id) => get(`/projects/${projectId}/reports/${id}`),
  reportDownloadUrl: (projectId, id) => `${BASE}/projects/${projectId}/reports/${id}/download`,

  knowledgeNotes: (projectId, params = {}) => {
    const query = new URLSearchParams()
    if (params.q) query.set('q', params.q)
    if (params.tag) query.set('tag', params.tag)
    if (params.report_id) query.set('report_id', params.report_id)
    query.set('page_size', String(params.page_size || 50))
    return get(`/projects/${projectId}/knowledge-notes?${query.toString()}`)
  },
  knowledgeNote: (projectId, id) => get(`/projects/${projectId}/knowledge-notes/${id}`),
  createKnowledgeNote: (projectId, body) => post(`/projects/${projectId}/knowledge-notes`, body),
  updateKnowledgeNote: (projectId, id, body) => request(`/projects/${projectId}/knowledge-notes/${id}`, { method: 'PATCH', body }),
  deleteKnowledgeNote: (projectId, id) => del(`/projects/${projectId}/knowledge-notes/${id}`),

  nodes: () => get('/execution-nodes'),
  syncNode: (id) => post(`/execution-nodes/${id}/sync`),
  reconcileNode: (id) => post(`/execution-nodes/${id}/reconcile`),
  reap: () => post('/system/reap'),

  job: (id) => get(`/jobs/${id}`),
  jobEvents: (id) => get(`/jobs/${id}/events`),
  cancelJob: (id) => post(`/jobs/${id}/cancel`)
}

export function wsUrl(path) {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws'
  return `${proto}://${location.host}/api/v1${path}?token=${encodeURIComponent(getToken())}`
}

export function sseUrl(path) {
  return `${BASE}${path}${path.includes('?') ? '&' : '?'}token=${encodeURIComponent(getToken())}`
}

// 统一长任务等待：轮询 Job 状态，供向导/沙箱详情复用。
export async function waitJob(jobId, { timeoutMs = 900000, intervalMs = 2000, onTick } = {}) {
  const deadline = Date.now() + timeoutMs
  let job = null
  while (Date.now() < deadline) {
    job = await api.job(jobId)
    if (onTick) onTick(job)
    if (['SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'].includes(job.status)) return job
    await new Promise((resolve) => setTimeout(resolve, intervalMs))
  }
  return job
}

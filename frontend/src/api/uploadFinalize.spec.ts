import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api'

const FIXED_SHA = 'b'.repeat(64)

vi.mock('../app/hash-file', () => ({
  hashFile: vi.fn(async (_file: Blob, opts?: { onProgress?: (n: number) => void }) => {
    opts?.onProgress?.(1024)
    return FIXED_SHA
  }),
}))
vi.mock('../app/hash-file.js', () => ({
  hashFile: vi.fn(async () => FIXED_SHA),
}))

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

describe('api.uploadArtifact 有限并行上传与异步 finalize（A11/B07/C06）', () => {
  beforeEach(() => {
    localStorage.clear()
    vi.stubGlobal('location', { origin: 'http://localhost' })
  })
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('有限并行上传分片（默认 <=3）后轮询异步 finalize 返回 artifact，不全在 complete 同步等待', async () => {
    const file = new Blob(['0123456789abcdef'], { type: 'application/octet-stream' }) // 16 bytes -> 4 chunks of 4
    let activePut = 0
    let maxConcurrentPut = 0
    const uploaded = new Set<number>()
    let completeCalls = 0
    let statusPolls = 0

    const fetchMock = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url)
      if (init?.method === 'POST' && path.endsWith('/upload-sessions')) {
        return jsonResponse({ id: 's-parallel', chunk_size: 4, received_chunks: [], received_bytes: 0, state: 'UPLOADING' }, 201)
      }
      if (init?.method === 'PUT' && path.includes('/chunks/')) {
        const idx = Number(path.split('/chunks/')[1])
        activePut += 1
        maxConcurrentPut = Math.max(maxConcurrentPut, activePut)
        await new Promise(resolve => setTimeout(resolve, 25))
        uploaded.add(idx)
        activePut -= 1
        return jsonResponse({ index: idx, received_chunks: [...uploaded], received_bytes: uploaded.size * 4 })
      }
      if (init?.method === 'POST' && path.endsWith('/complete')) {
        completeCalls += 1
        return jsonResponse({ upload_id: 's-parallel', state: 'FINALIZING', finalize_job_id: 901, phases: {} }, 202)
      }
      if (init?.method !== 'POST' && path.endsWith('/upload-sessions/s-parallel')) {
        statusPolls += 1
        if (statusPolls < 3) {
          return jsonResponse({
            id: 's-parallel', state: 'FINALIZING', artifact_id: null, finalize_job_id: 901,
            received_bytes: 16, phases: { hash: { status: 'RUNNING', percent: 50 }, verify: { status: 'PENDING' }, analysis: { status: 'PENDING' } },
          })
        }
        return jsonResponse({
          id: 's-parallel', state: 'COMPLETED', artifact_id: 42, finalize_job_id: 901,
          artifact: { id: 42, state: 'READY', kind: 'script', sha256: FIXED_SHA, name: 'pkg.bin' },
          phases: { hash: { status: 'SUCCEEDED' }, verify: { status: 'SUCCEEDED' }, analysis: { status: 'SUCCEEDED' } },
        })
      }
      throw new Error('Unexpected fetch: ' + init?.method + ' ' + path)
    })
    vi.stubGlobal('fetch', fetchMock)

    const phases: string[] = []
    const result = await api.uploadArtifact(7, file as unknown as File, {
      kind: 'script', userId: 1, concurrency: 3, finalizePollMs: 20,
      onProgress: (p: { phase: string }) => phases.push(p.phase),
    })

    expect(result.id).toBe(42)
    expect(result.sha256).toBe(FIXED_SHA)
    expect(maxConcurrentPut).toBeLessThanOrEqual(3)
    expect(maxConcurrentPut).toBeGreaterThanOrEqual(2)
    expect(uploaded.size).toBe(4)
    expect(completeCalls).toBe(1)
    expect(statusPolls).toBeGreaterThanOrEqual(3)
    expect(phases).toContain('finalize')
    expect(phases[phases.length - 1]).toBe('done')
  })

  it('浏览器刷新后若服务端已是 FINALIZING，跳过重传分片直接跟踪 finalize', async () => {
    const file = new Blob(['01234567']) // 8 bytes
    // 预先放入 localStorage 记忆（key 规则与 uploadWithSession 一致）
    localStorage.setItem(['vvp-upload-v2', 1, 9, '', 'script', '', FIXED_SHA].join(':'), 's-existing')
    let putCalls = 0
    const fetchMock = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url)
      if (init?.method === 'PUT') {
        putCalls += 1
        return jsonResponse({ index: 0, received_chunks: [0, 1], received_bytes: 8 })
      }
      if (init?.method === 'POST' && path.endsWith('/upload-sessions')) {
        return jsonResponse({ id: 'should-not-create-new', chunk_size: 4 }, 201)
      }
      if (init?.method === 'POST' && path.endsWith('/complete')) {
        return jsonResponse({ upload_id: 's-existing', state: 'FINALIZING', finalize_job_id: 55, duplicate: true }, 202)
      }
      return jsonResponse({
        id: 's-existing', state: 'FINALIZING', size_bytes: 8, received_bytes: 8, sha256: FIXED_SHA,
        received_chunks: [0, 1], finalize_job_id: 55,
        ...(path.includes('/upload-sessions/s-existing') ? {} : {}),
      }, path.endsWith('/upload-sessions/s-existing') ? 200 : 200)
    })
    // 细化 GET 响应顺序：第一次是记忆会话查询（FINALIZING），第二次开始轮询直到 COMPLETED
    let gets = 0
    const smartFetch = vi.fn(async (url: string | URL | Request, init?: RequestInit) => {
      const path = String(url)
      if (init?.method === 'GET' && path.endsWith('/upload-sessions/s-existing')) {
        gets += 1
        if (gets === 1) {
          return jsonResponse({
            id: 's-existing', state: 'FINALIZING', size_bytes: 8, received_bytes: 8, sha256: FIXED_SHA,
            received_chunks: [0, 1], finalize_job_id: 55,
          })
        }
        return jsonResponse({
          id: 's-existing', state: 'COMPLETED', artifact_id: 88, received_chunks: [0, 1], received_bytes: 8, sha256: FIXED_SHA,
          artifact: { id: 88, state: 'READY', kind: 'script', sha256: FIXED_SHA },
        })
      }
      return fetchMock(url, init)
    })
    vi.stubGlobal('fetch', smartFetch)

    const result = await api.uploadArtifact(9, file as unknown as File, {
      kind: 'script', userId: 1, finalizePollMs: 15,
    })
    expect(result.id).toBe(88)
    expect(putCalls).toBe(0)
    expect(gets).toBeGreaterThanOrEqual(2)
  })

  it('finalize 明确失败时抛出带 uploadSession 的可诊断错误，不冒充上传成功', async () => {
    const file = new Blob(['abcdefgh'])
    const fetchMock = vi.fn(async (_url: string | URL | Request, init?: RequestInit) => {
      if (init?.method === 'POST' && String(_url).endsWith('/upload-sessions')) {
        return jsonResponse({ id: 's-bad', chunk_size: 8, received_chunks: [], received_bytes: 0, state: 'UPLOADING' }, 201)
      }
      if (init?.method === 'PUT') return jsonResponse({ received_bytes: 8 })
      if (init?.method === 'POST') return jsonResponse({ state: 'FINALIZING', finalize_job_id: 5 }, 202)
      return jsonResponse({
        id: 's-bad', state: 'FAILED', error: { error_code: 'UPLOAD_DATA_LOST', message: '暂存数据长度不符' }, finalize_job_id: 5,
      })
    })
    vi.stubGlobal('fetch', fetchMock)
    await expect(api.uploadArtifact(9, file as unknown as File, { kind: 'script', userId: 1, finalizePollMs: 10 }))
      .rejects.toMatchObject({ code: 'UPLOAD_DATA_LOST', uploadSession: { state: 'FAILED' } })
  })
})

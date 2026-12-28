export type QueueItemState = 'pending' | 'hashing' | 'uploading' | 'finalizing' | 'paused' | 'completed' | 'failed' | 'cancelled' | 'reselect'

export interface UploadQueueItem {
  id: string
  file: File | null
  filename: string
  sizeBytes: number
  state: QueueItemState
  bytesDone: number
  speedBps: number | null
  etaSeconds: number | null
  phaseText: string
  artifactId: number | null
  uploadSessionId: string | null
  error: string | null
  attemptCount: number
  resumableServerSession: boolean
}

export interface QueueStats {
  total: number
  totalBytes: number
  uploadedBytes: number
  percent: number
  speedBps: number | null
  etaSeconds: number | null
  counts: Record<QueueItemState, number>
  activeRequestsHint: number
}

export interface UploadRunnerContext {
  signal: AbortSignal
  isPaused: () => boolean
  onProgress: (info: { phase: string; bytes: number; percent?: number; speedBps?: number | null; etaSeconds?: number | null }) => void
}

export type UploadRunner = (item: UploadQueueItem, ctx: UploadRunnerContext) => Promise<{ id: number; upload_id?: string }>

/**
 * 多文件有界并行上传队列状态机（B07/B08/C06 单测友好：不绑定 Vue/DOM，上传器由外部注入）。
 * 文件级并发默认 1（每个文件内部由 api.uploadArtifact 进行 3 路分片并发，保证全局并发可控在 3–4）；
 * 支持按 item pause/resume/cancel/retry；组件卸载或页面离开时 dispose() 取消全部在途请求。
 */
export function createUploadQueue(options: {
  runner: UploadRunner
  concurrency?: number
  onChange?: (items: UploadQueueItem[], stats: QueueStats) => void
}) {
  const concurrency = Math.max(1, Math.min(4, options.concurrency ?? 1))
  const items: UploadQueueItem[] = []
  const controllers = new Map<string, AbortController>()
  const pauseFlags = new Map<string, boolean>()
  const globalController = new AbortController()
  let running = false
  let disposed = false
  let runSeq = 0

  function emptyCounts(): Record<QueueItemState, number> {
    return {
      pending: 0, hashing: 0, uploading: 0, finalizing: 0, paused: 0,
      completed: 0, failed: 0, cancelled: 0, reselect: 0,
    }
  }

  function computeStats(): QueueStats {
    const counts = emptyCounts()
    let totalBytes = 0
    let uploadedBytes = 0
    for (const it of items) {
      counts[it.state] += 1
      totalBytes += it.sizeBytes || 0
      uploadedBytes += it.state === 'completed' ? it.sizeBytes : Math.min(it.sizeBytes, it.bytesDone || 0)
    }
    let speed: number | null = null
    for (const it of items) {
      if (it.state === 'uploading' && it.speedBps && it.speedBps > 0) speed = (speed || 0) + it.speedBps
    }
    const remaining = Math.max(0, totalBytes - uploadedBytes)
    const etaSeconds = speed && speed > 0 && remaining > 0 ? Math.round(remaining / speed) : null
    return {
      total: items.length, totalBytes, uploadedBytes,
      percent: totalBytes > 0 ? Math.round((uploadedBytes / totalBytes) * 100) : (items.length && counts.completed === items.length ? 100 : 0),
      speedBps: speed, etaSeconds, counts,
      activeRequestsHint: concurrency,
    }
  }

  function emit() {
    options.onChange?.(items.map(it => ({ ...it })), computeStats())
  }

  function add(file: File, meta?: { role?: string; relativePath?: string }): UploadQueueItem {
    const item: UploadQueueItem = {
      id: `${file.name}:${file.size}:${file.lastModified}:${items.length}`,
      file, filename: (meta?.relativePath || file.name).replace(/^\/+/, ''),
      sizeBytes: file.size, state: 'pending', bytesDone: 0,
      speedBps: null, etaSeconds: null, phaseText: '等待上传',
      artifactId: null, uploadSessionId: null, error: null, attemptCount: 0,
      resumableServerSession: false,
    }
    items.push(item)
    emit()
    return item
  }

  function markReselectOnRestore(metaItems: Array<{ filename: string; sizeBytes: number; uploadSessionId?: string }>) {
    for (const m of metaItems) {
      items.push({
        id: `restored:${m.filename}:${m.sizeBytes}`, file: null, filename: m.filename, sizeBytes: m.sizeBytes,
        state: m.uploadSessionId ? 'reselect' : 'pending', bytesDone: 0, speedBps: null, etaSeconds: null,
        phaseText: '页面已刷新，重选相同文件后可按哈希续传服务端已接收分片',
        artifactId: null, uploadSessionId: m.uploadSessionId || null, error: null, attemptCount: 0,
        resumableServerSession: Boolean(m.uploadSessionId),
      })
    }
    emit()
  }

  function reselectFile(id: string, file: File) {
    const it = items.find(x => x.id === id)
    if (!it) return
    if (file.size !== it.sizeBytes) {
      it.error = `重选文件大小（${file.size}）与原任务（${it.sizeBytes}）不符，请重选同一文件。`
      it.state = 'reselect'
      emit()
      return
    }
    it.file = file
    it.error = null
    it.state = 'pending'
    it.phaseText = '已重选文件，将按分片哈希续传'
    emit()
  }

  async function processOne(it: UploadQueueItem) {
    if (it.state === 'completed' || it.state === 'cancelled' || it.state === 'reselect') return
    if (!it.file) {
      it.state = 'reselect'
      emit()
      return
    }
    const controller = new AbortController()
    controllers.set(it.id, controller)
    pauseFlags.set(it.id, it.state === 'paused')
    it.attemptCount += 1
    it.error = null
    it.state = 'hashing'
    it.phaseText = '正在计算文件哈希…'
    emit()

    const linkAbort = () => controller.abort()
    globalController.signal.addEventListener('abort', linkAbort, { once: true })
    try {
      const artifact = await options.runner(it, {
        signal: controller.signal,
        isPaused: () => Boolean(pauseFlags.get(it.id)) || globalController.signal.aborted,
        onProgress: info => {
          const phase = String(info.phase || '')
          if (phase === 'hash') { it.state = controller.signal.aborted ? it.state : 'hashing'; it.phaseText = '正在计算 SHA-256' }
          else if (phase === 'upload') { it.state = 'uploading'; it.phaseText = '分片上传中' }
          else if (phase === 'verify' || phase === 'finalize') { it.state = 'finalizing'; it.phaseText = '服务端哈希核验与安全分析中' }
          if (typeof info.bytes === 'number') it.bytesDone = info.bytes
          if (typeof info.speedBps === 'number') it.speedBps = info.speedBps
          if (info.etaSeconds !== undefined) it.etaSeconds = info.etaSeconds
          emit()
        },
      })
      it.state = 'completed'
      it.bytesDone = it.sizeBytes
      it.artifactId = artifact?.id ?? null
      it.uploadSessionId = artifact?.upload_id || it.uploadSessionId
      it.phaseText = '已完成并可供交付集合使用'
      it.speedBps = null
      it.etaSeconds = 0
    } catch (err: unknown) {
      const e = err as { message?: string; uploadSession?: { id?: string; retryable?: boolean }; name?: string } | undefined
      if (controller.signal.aborted || e?.name === 'AbortError') {
        if (!pauseFlags.get(it.id)) {
          it.state = 'cancelled'
          it.phaseText = '已取消'
        }
      } else {
        it.state = 'failed'
        it.error = e?.message || '上传失败'
        it.phaseText = '上传失败，可直接重试（服务端已收分片不重传）'
        if (e?.uploadSession?.id) {
          it.uploadSessionId = e.uploadSession.id
          it.resumableServerSession = true
        }
      }
    } finally {
      controllers.delete(it.id)
      globalController.signal.removeEventListener('abort', linkAbort)
      emit()
    }
  }

  let currentRun: Promise<void> | null = null
  function start(): Promise<void> {
    if (disposed) return Promise.resolve()
    if (currentRun) return currentRun
    running = true
    const seq = ++runSeq
    async function worker() {
      for (;;) {
        if (disposed || globalController.signal.aborted || seq !== runSeq) return
        const next = items.find(it => it.state === 'pending')
        if (!next) return
        next.state = 'hashing'
        await processOne(next)
      }
    }
    const batch = (async () => {
      try {
        await Promise.all(Array.from({ length: concurrency }, () => worker()))
      } finally {
        running = false
        currentRun = null
        emit()
      }
    })()
    currentRun = batch
    return batch
  }

  function pauseItem(id: string) {
    const it = items.find(x => x.id === id)
    if (!it || ['completed', 'failed', 'cancelled'].includes(it.state)) return
    pauseFlags.set(id, true)
    it.state = 'paused'
    it.phaseText = '已暂停（服务端已接收分片保留）'
    // 中止在途分片连接，续传时由 uploadWithSession 查询服务端已收分片跳过
    controllers.get(id)?.abort()
    emit()
  }

  function resumeItem(id: string) {
    const it = items.find(x => x.id === id)
    if (!it || it.state !== 'paused') return
    pauseFlags.set(id, false)
    it.state = 'pending'
    it.phaseText = '排队续传…'
    emit()
    void start()
  }

  function cancelItem(id: string) {
    const it = items.find(x => x.id === id)
    if (!it || it.state === 'completed') return
    pauseFlags.set(id, false)
    it.state = 'cancelled'
    it.phaseText = '已取消'
    controllers.get(id)?.abort()
    emit()
  }

  function retryItem(id: string) {
    const it = items.find(x => x.id === id)
    if (!it || !['failed', 'cancelled', 'paused'].includes(it.state)) return
    pauseFlags.set(id, false)
    it.state = it.file ? 'pending' : 'reselect'
    it.error = null
    it.phaseText = '准备重试'
    emit()
    if (it.state === 'pending') void start()
  }

  function removeItem(id: string) {
    cancelItem(id)
    const idx = items.findIndex(x => x.id === id)
    if (idx >= 0) items.splice(idx, 1)
    emit()
  }

  function dispose() {
    disposed = true
    runSeq += 1
    globalController.abort()
    for (const ctrl of controllers.values()) ctrl.abort()
    controllers.clear()
  }

  return {
    items,
    add,
    start,
    pauseItem,
    resumeItem,
    cancelItem,
    retryItem,
    removeItem,
    markReselectOnRestore,
    reselectFile,
    dispose,
    getStats: computeStats,
  }
}

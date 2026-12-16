export function hashFile(file, { signal, onProgress } = {}) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(signal.reason)
      return
    }
    const worker = new Worker(new URL('../workers/sha256.js', import.meta.url), { type: 'module' })
    const stop = () => finish(reject, signal.reason)
    function finish(settle, value) {
      worker.terminate()
      signal?.removeEventListener('abort', stop)
      settle(value)
    }
    worker.onmessage = ({ data }) => {
      if (data.type === 'done') finish(resolve, data.sha256)
      else if (data.type === 'progress') onProgress?.(data.bytes)
      else finish(reject, new Error('无法从所选文件计算摘要，请重新选择。'))
    }
    worker.onerror = () => finish(reject, new Error('无法启动摘要计算。'))
    signal?.addEventListener('abort', stop, { once: true })
    worker.postMessage(file)
  })
}

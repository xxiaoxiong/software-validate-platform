import { sha256 } from '@noble/hashes/sha2.js'
import { bytesToHex } from '@noble/hashes/utils.js'

self.onmessage = async ({ data: file }) => {
  try {
    const digest = sha256.create()
    const chunkSize = 4 * 1024 * 1024
    for (let offset = 0; offset < file.size; offset += chunkSize) {
      const end = Math.min(offset + chunkSize, file.size)
      digest.update(new Uint8Array(await file.slice(offset, end).arrayBuffer()))
      self.postMessage({ type: 'progress', bytes: end })
    }
    self.postMessage({ type: 'done', sha256: bytesToHex(digest.digest()) })
  } catch {
    self.postMessage({ type: 'error' })
  }
}

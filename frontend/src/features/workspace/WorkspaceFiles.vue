<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { Eye, FileText, FolderOpen, Pause, Play, RefreshCw, Upload } from '@lucide/vue'
import { api, openGuestDownload } from '../../api'
import { formatTime } from '../../app/presentation'
import { confirmAction } from '../../app/confirm'
import StatePanel from '../../components/ui/StatePanel.vue'
import ModalDialog from '../../components/ui/ModalDialog.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import MotionProgress from '../../components/ui/MotionProgress.vue'

const props = defineProps<{
  projectId: number
  sandbox?: Record<string, any> | null
  canWrite?: boolean
  userId?: number
}>()

const sandboxRunning = computed(() => props.sandbox?.state === 'RUNNING')
const sandboxId = computed(() => props.sandbox?.id as number)

const filePath = ref('/opt/vvp-app')
const fileEntries = ref<Array<Record<string, any>>>([])
const fileCrumbs = ref<Array<{ name: string; path: string }>>([])
const filesLoading = ref(false)
const fileError = ref('')
const fileErrorRequestId = ref('')
const fileNotice = ref('')
const fileBusy = ref('')
const openedFile = ref<Record<string, any> | null>(null)
const editContent = ref('')
const fileModalOpen = ref(false)
const fileModalPath = ref('')
const fileModalError = ref('')
const fileModalNotice = ref('')
let listingRevision = 0
let readingRevision = 0
let mounted = true

// 传输对话框（多选上传/制品上传、冲突策略、进度、暂停/取消/重试失败项）
const transferDialog = ref<HTMLDialogElement | null>(null)
const transferSource = ref<'local' | 'artifact'>('local')
const selectedFiles = ref<File[]>([])
const localInput = ref<HTMLInputElement | null>(null)
const artifactOptions = ref<Array<Record<string, any>>>([])
const transferArtifactId = ref('')
const conflictPolicy = ref<'skip' | 'overwrite'>('skip')
const overwriteConfirmed = ref(false)
const transferRunning = ref(false)
const transferError = ref('')
const transferNotice = ref('')
const transferProgress = ref<Record<string, any> | null>(null)
const failedFiles = ref<File[]>([])
const transferReceipts = ref<string[]>([])
let transferController: AbortController | null = null
let currentUploadSession: { id: string; key?: string } | null = null
const completedFiles = new Map<File, unknown>()

// 下载进度/暂停/取消
const downloadName = ref('')
const downloadProgress = ref<{ bytes: number; total: number } | null>(null)
const downloadPaused = ref(false)
const downloading = ref(false)
let downloadSession: { transfer: (s: AbortSignal, cb: (p: { bytes: number; total: number }) => void) => Promise<unknown>; discard: () => Promise<void> } | null = null
let downloadController: AbortController | null = null
let downloadIntent = ''

function formatBytes(bytes: unknown) {
  if (bytes == null) return '—'
  const value = Number(bytes)
  if (value < 1024) return value + ' B'
  if (value < 1024 ** 2) return (value / 1024).toFixed(1) + ' KiB'
  if (value < 1024 ** 3) return (value / 1024 ** 2).toFixed(1) + ' MiB'
  return (value / 1024 ** 3).toFixed(2) + ' GiB'
}

function guestTarget(name: string) {
  return filePath.value.replace(/\/$/, '') + '/' + name
}

async function loadFiles(path: string) {
  if (!sandboxRunning.value || !sandboxId.value) return
  const revision = ++listingRevision
  readingRevision += 1
  filesLoading.value = true
  fileError.value = ''
  try {
    const data = await api.listFiles(props.projectId, sandboxId.value, path)
    if (revision !== listingRevision || !mounted) return
    fileEntries.value = data.entries || []
    fileCrumbs.value = data.breadcrumbs || []
    filePath.value = data.path
  } catch (failure: any) {
    if (revision !== listingRevision || !mounted) return
    fileError.value = failure.message
    fileErrorRequestId.value = failure.requestId || ''
    if (failure.status === 404 && path !== '/home/vvp') {
      try { await loadFiles('/home/vvp') } catch { /* 已记录 */ }
    }
  } finally {
    if (revision === listingRevision) filesLoading.value = false
  }
}

async function openGuestEntry(entry: Record<string, any>) {
  if (entry.is_dir) { closeFileModal(); await loadFiles(entry.path); return }
  const revision = ++readingRevision
  fileModalOpen.value = true
  fileModalPath.value = entry.path
  fileModalError.value = ''
  fileModalNotice.value = ''
  openedFile.value = null
  editContent.value = ''
  fileBusy.value = 'read'
  fileError.value = ''
  try {
    const data = await api.readFile(props.projectId, sandboxId.value, entry.path)
    if (revision !== readingRevision || !mounted || !fileModalOpen.value) return
    openedFile.value = data
    editContent.value = data.content
  } catch (failure: any) {
    if (revision === readingRevision && fileModalOpen.value) fileModalError.value = failure.message
  } finally {
    if (revision === readingRevision) fileBusy.value = ''
  }
}

function closeFileModal() {
  fileModalOpen.value = false
  readingRevision += 1
  if (fileBusy.value === 'read') fileBusy.value = ''
  openedFile.value = null
  editContent.value = ''
  fileModalError.value = ''
  fileModalNotice.value = ''
}

async function saveGuestFile() {
  if (!openedFile.value || !props.canWrite || fileBusy.value) return
  if (!await confirmAction(`保存会覆盖 Guest 文件 ${openedFile.value.path}，确认写入？`, { title: '保存 Guest 文件', confirmLabel: '确认覆盖保存' })) return
  fileBusy.value = 'write'
  fileModalError.value = ''
  fileModalNotice.value = ''
  try {
    const receipt = await api.writeFile(props.projectId, sandboxId.value, {
      path: openedFile.value.path, content: editContent.value, expected_sha256: openedFile.value.sha256,
    })
    openedFile.value = { ...openedFile.value, sha256: receipt.sha256 || openedFile.value.sha256 }
    fileModalNotice.value = `已保存 Guest 文件 ${openedFile.value.path}`
    await loadFiles(filePath.value)
  } catch (failure: any) {
    fileModalError.value = failure.message
  } finally {
    fileBusy.value = ''
  }
}

async function openTransfer() {
  if (!sandboxRunning.value || !props.canWrite) return
  transferSource.value = 'local'
  transferError.value = ''
  transferNotice.value = ''
  transferProgress.value = null
  failedFiles.value = []
  transferReceipts.value = []
  conflictPolicy.value = 'skip'
  overwriteConfirmed.value = false
  selectedFiles.value = []
  completedFiles.clear()
  if (localInput.value) localInput.value.value = ''
  transferDialog.value?.showModal()
  try {
    const res = await api.artifacts(props.projectId, { page_size: 50 })
    artifactOptions.value = res.items || res || []
  } catch { artifactOptions.value = [] }
}

function onPickLocal(event: Event) {
  const input = event.target as HTMLInputElement
  selectedFiles.value = Array.from(input.files || [])
  failedFiles.value = []
  transferError.value = ''
  transferProgress.value = null
  completedFiles.clear()
}

async function runUploadList(filesToUpload: File[]) {
  const receipts: string[] = [...transferReceipts.value]
  const skipped: string[] = []
  const remainingFailed: File[] = []
  const existingNames = new Set(fileEntries.value.map(row => row.name))
  const totalCount = selectedFiles.value.length || filesToUpload.length

  for (const [pos, file] of filesToUpload.entries()) {
    const indexOffset = selectedFiles.value.length ? Math.max(0, selectedFiles.value.indexOf(file)) : pos
    const targetName = file.name
    const conflict = existingNames.has(targetName)
    if (conflict && conflictPolicy.value === 'skip') {
      skipped.push(targetName)
      continue
    }
    if (completedFiles.has(file)) {
      continue
    }
    try {
      const overwrite = conflict && conflictPolicy.value === 'overwrite' && overwriteConfirmed.value
      const promise = api.uploadGuestFileInChunks(
        props.projectId, sandboxId.value, file, guestTarget(targetName), overwrite,
        {
          userId: props.userId,
          signal: transferController?.signal,
          onSession: (session: { id: string; key?: string }) => { currentUploadSession = session },
          onProgress: (progress: Record<string, any>) => {
            transferProgress.value = { name: targetName, index: indexOffset + 1, count: totalCount, ...progress }
          },
        },
      )
      const result = await promise
      completedFiles.set(file, result)
      currentUploadSession = null
      receipts.push(`${result.path || guestTarget(targetName)} · SHA-256 已核对`)
    } catch (failure: any) {
      currentUploadSession = null
      remainingFailed.push(file)
      if (transferController?.signal.aborted) {
        transferNotice.value = '传输已暂停/中断，未完成的文件可在原位置点击「继续 / 重试未完成项」断点续传。'
        break
      }
      remainingFailed.push(...filesToUpload.slice(filesToUpload.indexOf(file) + 1))
      break
    }
  }
  transferReceipts.value = receipts
  return { failed: remainingFailed, skipped }
}

async function transferFilesNow() {
  if (transferRunning.value || !props.canWrite) return
  transferError.value = ''
  transferNotice.value = ''
  if (conflictPolicy.value === 'overwrite' && !overwriteConfirmed.value) {
    transferError.value = '选择覆盖同名文件前，请先勾选确认允许覆盖。'
    return
  }
  if (transferSource.value === 'local') {
    if (!selectedFiles.value.length) { transferError.value = '请先选择要上传的一个或多个文件。'; return }
    if (new Set(selectedFiles.value.map(f => f.name)).size !== selectedFiles.value.length) {
      transferError.value = '所选文件中存在同名文件，请分批上传。'; return
    }
  }
  transferRunning.value = true
  transferController = new AbortController()
  try {
    if (transferSource.value === 'local') {
      const targets = failedFiles.value.length ? failedFiles.value : selectedFiles.value.filter(f => !completedFiles.has(f))
      const outcome = await runUploadList(targets)
      failedFiles.value = outcome.failed
      transferNotice.value = outcome.skipped.length
        ? `已完成 ${transferReceipts.value.length} 个文件；按冲突策略跳过同名文件：${outcome.skipped.join('、')}`
        : (outcome.failed.length ? `部分文件未完成（剩余 ${outcome.failed.length} 个），可点击重试。` : '所选文件全部上传并通过 SHA-256 核对。')
      if (!outcome.failed.length) await loadFiles(filePath.value)
    } else {
      const selected = artifactOptions.value.find(item => String(item.id) === String(transferArtifactId.value))
      if (!selected) throw new Error('请先选择项目制品。')
      const conflict = fileEntries.value.some(row => row.name === selected.name)
      if (conflict && conflictPolicy.value === 'skip') {
        transferNotice.value = `目标目录已存在 ${selected.name}，按冲突策略已跳过（未覆盖）。`
      } else {
        const result = await api.copyGuestArtifact(props.projectId, sandboxId.value, {
          artifact_id: selected.id, path: guestTarget(selected.name),
          overwrite: conflict && conflictPolicy.value === 'overwrite' && overwriteConfirmed.value,
        }, transferController.signal)
        transferNotice.value = `制品已写入 ${result.path || guestTarget(selected.name)} 并完成摘要核对。`
        await loadFiles(filePath.value)
      }
    }
  } catch (failure: any) {
    transferError.value = transferController.signal.aborted ? '传输已取消。' : (failure.message || '传输失败，可重试。')
    fileErrorRequestId.value = failure.requestId || ''
    await loadFiles(filePath.value)
  } finally {
    transferRunning.value = false
  }
}

async function cancelServerUpload() {
  if (!currentUploadSession || !await confirmAction('取消服务端上传会话后，当前文件已收到的临时分片将被清理（不影响已上传完成的文件）。确认取消？', {
    title: '取消当前上传会话', confirmLabel: '确认取消上传',
  })) return
  transferController?.abort()
  try {
    await api.abandonArtifactUpload(props.projectId, currentUploadSession)
    transferNotice.value = '当前上传会话已取消。'
    currentUploadSession = null
  } catch (failure: any) {
    transferError.value = failure.message
  }
}

function abortTransfer() {
  transferController?.abort()
}

function closeTransfer() {
  if (transferRunning.value) abortTransfer()
  transferDialog.value?.close()
}

// --- 下载（暂停/继续/取消/SHA256 核对） --------------------------------------
async function downloadGuestEntry(entry: Record<string, any>) {
  if (downloadName.value || !sandboxRunning.value) return
  fileError.value = ''
  downloadName.value = entry.name
  downloadProgress.value = null
  downloadPaused.value = false
  try {
    const session = await openGuestDownload(props.projectId, sandboxId.value, entry)
    if (!mounted) { await session.discard(); return }
    downloadSession = session
    await continueDownload()
  } catch (failure: any) {
    if (failure.name !== 'AbortError') { fileError.value = failure.message; fileErrorRequestId.value = failure.requestId || '' }
    downloadName.value = ''
  }
}

async function continueDownload() {
  if (!downloadSession || downloadController) return
  downloadPaused.value = false
  downloadIntent = ''
  downloadController = new AbortController()
  downloading.value = true
  try {
    await downloadSession.transfer(downloadController.signal, progress => { downloadProgress.value = progress })
    fileNotice.value = `下载完成，已核对文件 SHA-256。`
    downloadSession = null
  } catch (failure: any) {
    if (downloadIntent === 'pause' || (!downloadIntent && failure.code === 'DOWNLOAD_INTERRUPTED')) {
      downloadPaused.value = true
      fileNotice.value = '下载已暂停，可点击继续接收剩余内容。'
    } else {
      await downloadSession?.discard()
      downloadSession = null
      if (downloadIntent === 'cancel') fileNotice.value = '已取消下载。'
      else if (failure.name !== 'AbortError') fileError.value = failure.message
    }
  } finally {
    if (!downloadPaused.value) { downloadName.value = ''; downloadProgress.value = null }
    downloadController = null
    downloading.value = false
  }
}

function pauseDownload() { downloadIntent = 'pause'; downloadController?.abort() }
async function cancelDownload() {
  downloadIntent = 'cancel'
  if (downloadController) { downloadController.abort(); return }
  await downloadSession?.discard()
  downloadSession = null
  downloadPaused.value = false
  downloadName.value = ''
  downloadProgress.value = null
  fileNotice.value = '已取消下载。'
}

onMounted(() => { void loadFiles('/opt/vvp-app') })
onBeforeUnmount(() => {
  mounted = false
  listingRevision += 1
  readingRevision += 1
  transferController?.abort()
  void cancelDownload()
})
</script>

<template>
  <section class="surface ws-panel" aria-label="Guest 文件管理">
    <header class="panel-head">
      <div>
        <h3>Guest 文件</h3>
        <p class="muted small">交付文件默认在 <code>/opt/vvp-app</code> 保持相对目录结构；支持多文件上传、冲突策略、断点续传与 SHA-256 核对下载。</p>
      </div>
      <div class="row wrap">
        <button type="button" @click="loadFiles('/opt/vvp-app')">交付目录</button>
        <button type="button" @click="loadFiles('/home/vvp')">用户目录</button>
        <button type="button" @click="loadFiles('/tmp')">/tmp</button>
        <button v-if="canWrite" type="button" class="primary" :disabled="!sandboxRunning" @click="openTransfer"><Upload :size="14" />传输文件（多选/制品）</button>
        <RouterLink v-if="sandbox?.id" class="button text-button" :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: sandbox.id }, query: { panel: 'files' } }">高级沙箱文件页</RouterLink>
      </div>
    </header>

    <p v-if="!sandboxRunning" class="notice-warn-box">验证环境未在运行（当前：{{ sandbox?.state || '未创建' }}），启动后可浏览与传输 Guest 文件。</p>
    <p v-if="fileNotice" class="notice-ok-box" role="status">{{ fileNotice }}</p>
    <div v-if="fileError" class="inline-error" role="alert">
      <span>{{ fileError }}</span>
      <DiagnosticId v-if="fileErrorRequestId" :request-id="fileErrorRequestId" />
    </div>

    <div class="crumbs">
      <button v-for="crumb in fileCrumbs" :key="crumb.path" type="button" class="link-button" @click="loadFiles(crumb.path)">{{ crumb.name || crumb.path }}</button>
      <input v-model.trim="filePath" aria-label="Guest 目录路径" @keyup.enter="loadFiles(filePath)" />
      <button type="button" :disabled="filesLoading || !sandboxRunning" @click="loadFiles(filePath)"><RefreshCw :size="14" />打开</button>
    </div>

    <div v-if="downloadName || downloadProgress" class="transfer-progress" role="status">
      <div class="row between">
        <span>{{ downloadPaused ? '下载已暂停' : '正在下载' }} {{ downloadName }}<template v-if="downloadProgress"> · {{ formatBytes(downloadProgress.bytes) }}<template v-if="downloadProgress.total > 0"> / {{ formatBytes(downloadProgress.total) }}</template><template v-else>（总量未知）</template></template></span>
        <div class="row">
          <button v-if="!downloadPaused && downloading" type="button" @click="pauseDownload"><Pause :size="14" />暂停</button>
          <button v-if="downloadPaused" type="button" @click="continueDownload"><Play :size="14" />继续</button>
          <button type="button" @click="cancelDownload">取消</button>
        </div>
      </div>
      <MotionProgress :value="downloadProgress?.bytes || 0" :max="downloadProgress && downloadProgress.total > 0 ? downloadProgress.total : 1" :indeterminate="!downloadProgress || !(downloadProgress.total > 0)" :instant="downloadPaused" label="文件下载进度" />
    </div>

    <StatePanel v-if="filesLoading" kind="loading" title="正在读取 Guest 目录" />
    <div v-else-if="fileEntries.length" class="ws-table-wrap">
      <table class="ws-table" aria-label="Guest 文件列表">
        <thead><tr><th>名称</th><th>类型</th><th>大小</th><th>修改时间</th><th>权限</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="entry in fileEntries" :key="entry.path">
            <td><component :is="entry.is_dir ? FolderOpen : FileText" :size="14" aria-hidden="true" /> {{ entry.name }}</td>
            <td>{{ entry.is_dir ? '目录' : '文件' }}</td>
            <td>{{ entry.is_dir ? '—' : formatBytes(entry.size) }}</td>
            <td>{{ entry.mtime ? formatTime(entry.mtime * 1000) : '—' }}</td>
            <td class="muted">{{ entry.mode }}</td>
            <td>
              <button type="button" class="link-button" :disabled="!entry.is_dir && entry.size > 1048576 || Boolean(fileBusy)" @click="openGuestEntry(entry)">
                <Eye :size="14" />{{ entry.is_dir ? '进入' : '查看' }}
              </button>
              <button v-if="!entry.is_dir" type="button" class="link-button" :disabled="Boolean(downloadName)" @click="downloadGuestEntry(entry)">下载</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <StatePanel v-else-if="sandboxRunning" title="目录为空或不可读" detail="可切换到其它目录，或通过「传输文件」上传制品到该目录。" />

    <ModalDialog v-model:open="fileModalOpen" :title="'Guest 文件 · ' + (openedFile?.path || fileModalPath)" close-text="关闭" width="min(980px, calc(100vw - 32px))" data-testid="guest-file-modal" @close="closeFileModal">
      <p v-if="fileModalError" class="inline-error" role="alert">{{ fileModalError }}</p>
      <StatePanel v-if="fileBusy === 'read' && !openedFile && !fileModalError" kind="loading" title="正在读取 Guest 文件…" />
      <div v-if="openedFile" class="file-modal-body">
        <p class="muted small file-meta">SHA-256 {{ String(openedFile.sha256 || '').slice(0, 16) }}…</p>
        <p v-if="fileModalNotice" class="muted" role="status">{{ fileModalNotice }}</p>
        <textarea v-model="editContent" rows="16" spellcheck="false" :readonly="!canWrite" aria-label="Guest 文件内容"></textarea>
        <p v-if="!canWrite" class="muted small">当前角色只读；修改 Guest 文件需要工程师或管理员权限。</p>
        <div class="dialog-actions">
          <button v-if="canWrite" type="button" class="primary" :disabled="fileBusy === 'write'" @click="saveGuestFile">{{ fileBusy === 'write' ? '保存中…' : '保存修改' }}</button>
          <button type="button" @click="closeFileModal">关闭</button>
        </div>
      </div>
    </ModalDialog>

    <dialog ref="transferDialog" class="confirm-dialog ws-modal" aria-labelledby="ws-transfer-title" @cancel.prevent="closeTransfer">
      <form class="dialog-form" @submit.prevent="transferFilesNow">
        <h2 id="ws-transfer-title">传输文件到 Guest</h2>
        <p class="muted">目标目录：<code>{{ filePath }}</code></p>
        <div class="row">
          <label><input type="radio" value="local" v-model="transferSource" :disabled="transferRunning" /> 本地文件（可多选）</label>
          <label><input type="radio" value="artifact" v-model="transferSource" :disabled="transferRunning" /> 项目制品库</label>
        </div>
        <template v-if="transferSource === 'local'">
          <input ref="localInput" type="file" multiple :disabled="transferRunning" @change="onPickLocal" aria-label="选择本地文件（可多选）" />
          <ul v-if="selectedFiles.length" class="plain-list muted">
            <li v-for="f in selectedFiles" :key="f.name + f.size">{{ f.name }}（{{ formatBytes(f.size) }}）<template v-if="completedFiles.has(f)"> · 已传完</template></li>
          </ul>
        </template>
        <template v-else>
          <select v-model="transferArtifactId" :disabled="transferRunning" aria-label="选择项目制品">
            <option value="">选择项目制品</option>
            <option v-for="item in artifactOptions" :key="item.id" :value="String(item.id)">{{ item.name }} · {{ formatBytes(item.size_bytes || item.size) }}</option>
          </select>
        </template>

        <div class="field">
          <label for="conflict-policy">同名文件冲突策略</label>
          <select id="conflict-policy" v-model="conflictPolicy" :disabled="transferRunning">
            <option value="skip">跳过同名文件（默认，绝不覆盖未同意的文件）</option>
            <option value="overwrite">覆盖同名文件（需下方显式确认）</option>
          </select>
          <label v-if="conflictPolicy === 'overwrite'" class="row" style="margin-top: 6px">
            <input v-model="overwriteConfirmed" type="checkbox" :disabled="transferRunning" />我确认允许用所选文件覆盖目标目录中的同名文件
          </label>
        </div>

        <div v-if="transferProgress" class="transfer-progress" role="status">
          <strong>第 {{ transferProgress.index }} / {{ transferProgress.count }} 个文件 · {{ transferProgress.name }}</strong>
          <span class="muted small">{{ transferProgress.phase === 'verify' || transferProgress.phase === 'finalize' ? '服务端已收齐字节，正在写入 Guest 并核对 SHA-256（完成后才计完成）' : transferProgress.phase === 'hash' ? '正在本地计算文件 SHA-256' : transferProgress.phase === 'done' ? '当前文件已完成并核对' : '正在传输文件分片' }}</span>
          <MotionProgress
            :value="transferProgress.bytes || 0"
            :max="transferProgress.total > 0 ? transferProgress.total : 1"
            :indeterminate="transferProgress.phase === 'verify' || transferProgress.phase === 'finalize' || !(transferProgress.total > 0) && transferProgress.phase !== 'done'"
            :instant="transferProgress.phase === 'verify' || transferProgress.phase === 'done'"
            label="当前文件上传进度"
          />
          <span>{{ formatBytes(transferProgress.bytes) }}<template v-if="transferProgress.total > 0"> / {{ formatBytes(transferProgress.total) }}</template><template v-if="transferProgress.resumed"> · 从已确认分片续传</template></span>
        </div>
        <p v-if="transferError" class="inline-error" role="alert">{{ transferError }}</p>
        <p v-if="transferNotice" class="notice-ok-box" role="status">{{ transferNotice }}</p>
        <ul v-if="transferReceipts.length" class="plain-list muted">
          <li v-for="(line, idx) in transferReceipts" :key="idx">{{ line }}</li>
        </ul>

        <div class="dialog-actions wrap">
          <button type="button" @click="closeTransfer">{{ transferRunning ? '暂停并关闭' : '关闭' }}</button>
          <button v-if="transferRunning" type="button" @click="abortTransfer">暂停传输</button>
          <button v-if="currentUploadSession" type="button" class="danger-outline" :disabled="transferRunning" @click="cancelServerUpload">清理服务端暂存分片</button>
          <button class="primary" type="submit" :disabled="transferRunning">
            {{ failedFiles.length ? `重试未完成项（${failedFiles.length}）` : '开始传输' }}
          </button>
        </div>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.file-modal-body { display: grid; gap: 8px; }
.file-meta { margin: 0; }
.file-modal-body textarea { width: 100%; box-sizing: border-box; font-family: var(--font-code); font-size: 12px; line-height: 1.55; }
</style>

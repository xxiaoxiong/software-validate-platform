<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Eye, FolderOpen, LoaderCircle, Plus, Trash2, Upload } from '@lucide/vue'
import { api } from '../../api'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import MotionProgress from '../../components/ui/MotionProgress.vue'
import { useDragDrop } from '../../app/dragDrop'
import { formatBytes } from '../diagnostics/filterCodec'
import {
  GROUP_LABELS, collectDroppedFiles, groupForBackendRole, inferArtifactKind, toPlannedFile,
  type BackendBundleRole, type UiRoleGroup,
} from './uploadPlanner'
import { createUploadQueue } from './uploadQueue'

interface DeliveryRow {
  rowKey: string
  queueId: string
  file: File | null
  name: string
  relativePath: string
  logicalPath: string
  kind: string
  role: BackendBundleRole
  group: UiRoleGroup
  sensitive: boolean
  selected: boolean
  status: 'queued' | 'running' | 'paused' | 'done' | 'error' | 'cancelled'
  phaseKey: string
  sizeBytes: number
  phaseText: string
  percent: number
  bytesDone: number
  speedBps: number | null
  etaSeconds: number | null
  artifactId: number | null
  error: string
}

const props = defineProps<{
  projectId: number
  bundleId: number | null
  userId?: number
  disabled?: boolean
}>()
const emit = defineEmits<{
  select: [bundleId: number | null]
  notice: [text: string]
}>()

const ROLES: BackendBundleRole[] = ['image', 'compose', 'env', 'script', 'package', 'config', 'data', 'docs', 'binary', 'other']
const publishedBundles = ref<Array<Record<string, unknown>>>([])
const bundleDetail = ref<Record<string, unknown> | null>(null)
const bundleLoading = ref(false)
const bundleSaving = ref(false)
const bundleError = ref('')

const rows = ref<DeliveryRow[]>([])
const queueMap = new Map<string, string>() // queueId -> rowKey
const chunkConcurrency = ref(3)
const { dragging, onDragEnter, onDragOver, onDragLeave, onDrop: onDropEvent } = useDragDrop({
  disabled: () => Boolean(props.disabled),
  onFiles: (_files, e) => { void onDrop(e) },
})
const searchQuery = ref('')
const onlyPending = ref(false)
const groupFilter = ref<UiRoleGroup | ''>('')
const batchRole = ref<BackendBundleRole>('config')
const batchPrefix = ref('')
const autoSaveAfterUpload = ref(true)
const autoSaving = ref(false)
const productName = ref('')
const versionName = ref('')
const bundleName = ref('')
const resolvedVersionId = ref<number | null>(null)
const suggestionNote = ref('')
let rowSeq = 0
let resolvedKey = ''

const previewDialog = ref<HTMLDialogElement | null>(null)
const fileInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)

function canUploadNew(list: DeliveryRow[]) {
  return list.some(r => ['queued', 'paused'].includes(r.status))
}
function fileCountOf(b: Record<string, unknown>): number {
  return Array.isArray(b.files) ? b.files.length : 0
}
const previewData = ref<Record<string, unknown> | null>(null)
const previewLoading = ref(false)
const previewError = ref('')
const confirmDeleteOpen = ref(false)

const engine = createUploadQueue({
  concurrency: 1,
  runner: async (item, ctx) => {
    const rowKey = queueMap.get(item.id)
    const row = rows.value.find(r => r.rowKey === rowKey)
    const artifact = await api.uploadArtifact(props.projectId, item.file!, {
      kind: row?.kind || inferArtifactKind(item.filename),
      productVersionId: resolvedVersionId.value || undefined,
      deploymentMode: '', userId: props.userId,
      concurrency: chunkConcurrency.value,
      signal: ctx.signal, isPaused: ctx.isPaused,
      onProgress: (info: { phase?: string; bytes?: number; speedBps?: number | null; etaSeconds?: number | null }) => ctx.onProgress({
        phase: info.phase || 'upload', bytes: info.bytes ?? 0,
        speedBps: info.speedBps ?? null, etaSeconds: info.etaSeconds ?? null,
      }),
    })
    return { id: artifact.id, upload_id: artifact.upload_id }
  },
  onChange: (qItems, qStats) => {
    stats.value = qStats
    for (const qi of qItems) {
      const row = rows.value.find(r => r.rowKey === queueMap.get(qi.id))
      if (!row) continue
      row.status = qi.state === 'completed' ? 'done'
        : qi.state === 'failed' ? 'error'
        : qi.state === 'paused' ? 'paused'
        : qi.state === 'cancelled' ? 'cancelled'
        : ['hashing', 'uploading', 'finalizing'].includes(qi.state) ? 'running' : 'queued'
      row.phaseKey = qi.state
      row.sizeBytes = qi.sizeBytes || row.sizeBytes || 0
      row.phaseText = qi.phaseText
      row.error = qi.error || ''
      if (qi.state === 'completed') {
        row.artifactId = qi.artifactId
        row.percent = 100
        row.bytesDone = qi.sizeBytes || row.file?.size || row.bytesDone
      } else if (qi.sizeBytes) {
        row.percent = Math.floor(Math.min(1, Math.max(0, qi.bytesDone / qi.sizeBytes)) * 100)
        row.bytesDone = qi.bytesDone
      }
      row.speedBps = qi.speedBps
      row.etaSeconds = qi.etaSeconds
    }
  },
})

const stats = ref(engine.getStats())

async function loadPublishedBundles() {
  try {
    const data = await api.bundles(props.projectId, { state: 'published' })
    publishedBundles.value = Array.isArray(data) ? data : (data?.items || [])
  } catch { publishedBundles.value = [] }
}

async function loadBundleDetail(id: number | null) {
  bundleDetail.value = null
  if (!id) return
  bundleLoading.value = true
  try {
    bundleDetail.value = await api.bundle(props.projectId, id)
    const files = (bundleDetail.value?.files || []) as Array<Record<string, unknown>>
    if (!rows.value.length && files.length) {
      for (const f of files) {
        rowSeq += 1
        rows.value.push({
          rowKey: `saved-${f.artifact_id}-${rowSeq}`, queueId: '', file: null,
          name: String(f.logical_path || f.artifact_id).split('/').pop() || '',
          relativePath: String(f.logical_path || ''), logicalPath: String(f.logical_path || ''),
          kind: String(f.kind || 'other'), role: (f.role || 'other') as BackendBundleRole,
          group: groupForBackendRole((f.role || 'other') as BackendBundleRole),
          sensitive: false, selected: false, status: 'done', phaseKey: 'completed', sizeBytes: Number(f.size_bytes || 0), phaseText: '已在交付集合中',
          percent: 100, bytesDone: Number(f.size_bytes || 0), speedBps: null, etaSeconds: null,
          artifactId: Number(f.artifact_id), error: '',
        })
      }
      if (!productName.value) productName.value = String(bundleDetail.value?.product_name || '')
      if (!versionName.value) versionName.value = String(bundleDetail.value?.version_name || '')
    }
  } catch (failure: unknown) {
    bundleError.value = (failure as { message?: string })?.message || '读取交付包失败'
  } finally {
    bundleLoading.value = false
  }
}

watch(() => props.bundleId, id => {
  if ((bundleDetail.value?.id || null) !== id) void loadBundleDetail(id)
})

const uploadableCount = computed(() => rows.value.filter(r => r.artifactId).length)
const uploadsPending = computed(() => rows.value.some(r => ['queued', 'running'].includes(r.status)))
const selectedIds = computed(() => rows.value.filter(r => r.selected).map(r => r.rowKey))
const selectedCount = computed(() => selectedIds.value.length)
const sensitiveRows = computed(() => rows.value.filter(r => r.sensitive))

const visibleGroups = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const order: UiRoleGroup[] = ['compose', 'image', 'script', 'package', 'config', 'credential', 'data', 'docs', 'other']
  return order
    .filter(g => !groupFilter.value || groupFilter.value === g)
    .map(g => {
      const items = rows.value.filter(r => r.group === g
        && (!q || r.logicalPath.toLowerCase().includes(q) || r.name.toLowerCase().includes(q))
        && (!onlyPending.value || r.status !== 'done' || r.group === 'credential'))
      return { group: g, label: GROUP_LABELS[g], items }
    })
    .filter(g => g.items.length > 0)
})

function localSuggest(filenames: string[]) {
  const first = (filenames[0] || '交付软件').split('/').pop() || '交付软件'
  const base = first.replace(/\.(tar\.gz|tgz|tar|zip|tar\.xz)$/i, '')
  const m = base.match(/v?(\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9.]+)?)/)
  const version = m ? m[1] : '1.0.0'
  const name = base.replace(/[-_]v?\d+\.\d+(?:\.\d+)?[-\w.]*$/, '').replace(/[-_](linux|amd64|x86_64|windows|macos).*/i, '').replace(/[-_.]+/g, ' ').trim() || '交付软件'
  return { product_name: name, version }
}

async function suggestProduct(filenames: string[]) {
  const local = localSuggest(filenames)
  let name = local.product_name
  let ver = local.version
  try {
    const data = await api.productSuggest(props.projectId, { filenames })
    if (data?.product_name) name = data.product_name
    if (data?.version) ver = data.version
    suggestionNote.value = data?.existing_version_id
      ? '已匹配项目中已有产品版本，保存时将优先复用，避免重复建同名对象。'
      : '根据文件名/交付内容给出建议，可手动修改；同名同版本会自动去重。'
  } catch {
    suggestionNote.value = '本地文件名建议（产品/版本服务暂不可用时回退），可修改。'
  }
  if (!productName.value.trim()) productName.value = name.slice(0, 160)
  if (!versionName.value.trim()) versionName.value = String(ver).slice(0, 64)
}

async function ingestFiles(entries: Array<{ file: File; relativePath: string }>) {
  if (!entries.length || props.disabled) return
  bundleError.value = ''
  const filenames: string[] = []
  for (const { file, relativePath } of entries) {
    const planned = toPlannedFile(file, relativePath)
    rowSeq += 1
    const rowKey = `r-${rowSeq}-${Date.now()}`
    // 同一相对路径重复拖入：若已有未上传项则替换其文件引用，避免重复文件堆叠
    const existing = rows.value.find(r => r.logicalPath === planned.logicalPath && r.status !== 'done')
    const qItem = engine.add(file, { relativePath: planned.logicalPath })
    queueMap.set(qItem.id, rowKey)
    const rowData: DeliveryRow = {
      rowKey, queueId: qItem.id, file, name: file.name,
      relativePath: planned.relativePath, logicalPath: planned.logicalPath,
      kind: planned.kind, role: planned.role, group: planned.group, sensitive: planned.sensitive,
      selected: false, status: 'queued', phaseKey: 'pending', sizeBytes: file.size, phaseText: '等待上传',
      percent: 0, bytesDone: 0, speedBps: null, etaSeconds: null, artifactId: null, error: '',
    }
    if (existing) {
      engine.removeItem(existing.queueId)
      queueMap.delete(existing.queueId)
      Object.assign(existing, rowData)
    } else {
      rows.value.push(rowData)
    }
    filenames.push(planned.logicalPath)
  }
  await suggestProduct(filenames)
  void startUploads()
}

async function onPick(e: Event) {
  const input = e.target as HTMLInputElement
  const files = Array.from(input.files || [])
  ingestFiles(files.map(f => ({ file: f, relativePath: (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name })))
  input.value = ''
}

async function onDrop(e: DragEvent) {
  if (props.disabled) return
  const dt = e.dataTransfer
  if (!dt) return
  try {
    const collected = await collectDroppedFiles(dt)
    await ingestFiles(collected)
  } catch {
    ingestFiles(Array.from(dt.files || []).map(f => ({ file: f, relativePath: f.name })))
  }
}

async function startUploads() {
  bundleError.value = ''
  if (props.disabled) return
  await engine.start()
  if (autoSaveAfterUpload.value && uploadableCount.value > 0 && !rows.value.some(r => r.status === 'error')) {
    await saveBundleDraft(true)
  } else if (rows.value.some(r => r.status === 'error')) {
    // 部分失败也先保存已成功项，让用户可边重试边推进
    await saveBundleDraft(true)
  }
}

async function ensureProductVersion() {
  const key = `${productName.value.trim()}|${versionName.value.trim()}`
  if (!productName.value.trim() || !versionName.value.trim()) return null
  if (resolvedVersionId.value && resolvedKey === key) return resolvedVersionId.value
  try {
    const res = await api.productResolve(props.projectId, {
      product_name: productName.value.trim(), version_name: versionName.value.trim(),
      filenames: rows.value.map(r => r.logicalPath), create: true,
    })
    if (res?.product_version_id) {
      resolvedVersionId.value = Number(res.product_version_id)
      resolvedKey = key
      return resolvedVersionId.value
    }
  } catch {
    // 后端未提供去重接口时回退原 product_name/version_name 创建路径
  }
  return null
}

async function saveBundleDraft(auto = false) {
  const entries = rows.value.filter(r => r.artifactId).map(r => ({
    artifact_id: r.artifactId!, logical_path: normalizePath(r.logicalPath) || r.name, role: r.role,
  }))
  if (!entries.length) {
    if (!auto) bundleError.value = '请先完成至少一个文件的上传与后台校验，再保存交付集合。'
    return
  }
  if (!productName.value.trim() || !versionName.value.trim()) {
    bundleError.value = '请填写产品名称与版本名称（用于去重绑定）。'
    return
  }
  bundleSaving.value = true
  bundleError.value = ''
  const detail = bundleDetail.value as { id?: number; state?: string; revision?: number } | null
  try {
    let saved: Record<string, unknown>
    if (detail && detail.id && detail.state === 'draft' && props.bundleId === detail.id) {
      saved = await api.updateBundle(props.projectId, detail.id, {
        expected_revision: detail.revision || 1,
        name: bundleName.value.trim() || undefined,
        files: entries,
      })
    } else {
      const pvId = await ensureProductVersion()
      saved = await api.createBundle(props.projectId, {
        name: (bundleName.value.trim() || `${productName.value.trim()} ${versionName.value.trim()}`).slice(0, 160),
        notes: '', product_name: productName.value.trim(), version_name: versionName.value.trim(),
        ...(pvId ? { product_version_id: pvId } : {}),
        files: entries,
      })
    }
    const savedId = Number(saved.id)
    emit('select', savedId)
    await loadPublishedBundles()
    await loadBundleDetail(savedId)
    emit('notice', `${auto ? '已自动保存' : '已保存'}交付集合草稿（${entries.length} 个文件）。确认方案时平台会冻结 SHA-256 清单，历史已发布版本不受影响。`)
  } catch (failure: unknown) {
    const e = failure as { message?: string; status?: number }
    bundleError.value = e?.message || '保存交付集合失败'
    if (e?.status === 409) bundleError.value += '（交付草稿可能已在别处更新，已为你重新读取最新版本，请核对后再保存。）'
    if (detail?.id) await loadBundleDetail(detail.id)
  } finally {
    bundleSaving.value = false
  }
}

function normalizePath(v: string) {
  return String(v || '').replace(/\\/g, '/').replace(/^\/+/, '').trim()
}

function applyBatchRoleNow() {
  const set = new Set(selectedIds.value)
  for (const r of rows.value) {
    if (!set.has(r.rowKey)) continue
    r.role = batchRole.value
    r.group = groupForBackendRole(batchRole.value)
    r.sensitive = false
  }
}

function applyBatchPrefix() {
  const prefix = batchPrefix.value.trim().replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
  const set = new Set(selectedIds.value)
  for (const r of rows.value) {
    if (!set.has(r.rowKey) || r.status === 'running') continue
    const base = r.name
    r.logicalPath = prefix ? `${prefix}/${base}` : base
  }
}

function selectGroup(groupItems: DeliveryRow[], checked: boolean) {
  for (const r of groupItems) r.selected = checked
}

function retryRow(row: DeliveryRow) {
  if (row.queueId) engine.retryItem(row.queueId)
  void startUploads()
}
function pauseRow(row: DeliveryRow) {
  if (row.queueId) engine.pauseItem(row.queueId)
}
function resumeRow(row: DeliveryRow) {
  if (row.queueId) engine.resumeItem(row.queueId)
}
function cancelRow(row: DeliveryRow) {
  if (row.queueId) engine.cancelItem(row.queueId)
}

function removeRow(row: DeliveryRow) {
  if (row.queueId) {
    engine.removeItem(row.queueId)
    queueMap.delete(row.queueId)
  }
  rows.value = rows.value.filter(r => r.rowKey !== row.rowKey)
}

async function removeSelectedFromDraft() {
  const set = new Set(selectedIds.value)
  for (const row of [...rows.value]) {
    if (set.has(row.rowKey)) removeRow(row)
  }
}

function onPublishedSelect(idStr: string) {
  const id = idStr ? Number(idStr) : null
  if (id) {
    rows.value = []
    void loadBundleDetail(id)
  } else {
    bundleDetail.value = null
  }
  emit('select', id)
}

function clearSelection() {
  bundleDetail.value = null
  emit('select', null)
}

async function deleteDraftBundle() {
  const detail = bundleDetail.value as { id?: number; state?: string } | null
  if (!detail || detail.state !== 'draft') return
  bundleSaving.value = true
  try {
    await api.deleteBundle(props.projectId, detail.id)
    confirmDeleteOpen.value = false
    rows.value = []
    bundleDetail.value = null
    emit('select', null)
  } catch (failure: unknown) {
    bundleError.value = (failure as { message?: string })?.message || '删除草稿失败'
  } finally {
    bundleSaving.value = false
  }
}

async function previewFile(artifactId: number) {
  previewData.value = null
  previewError.value = ''
  previewLoading.value = true
  previewDialog.value?.showModal()
  try {
    previewData.value = await api.artifactPreview(props.projectId, artifactId)
  } catch (failure: unknown) {
    previewError.value = (failure as { message?: string })?.message || '无法预览该文件'
  } finally {
    previewLoading.value = false
  }
}

onMounted(async () => {
  await loadPublishedBundles()
  if (props.bundleId) await loadBundleDetail(props.bundleId)
})
onBeforeUnmount(() => engine.dispose())
</script>

<template>
  <section class="v4-card delivery-step" aria-labelledby="delivery-step-title" data-testid="delivery-step">
    <header class="step-head">
      <div>
        <h2 id="delivery-step-title">2. 软件交付</h2>
        <p class="muted">拖入目录、多文件或离线归档；平台自动识别角色并并行分片上传，后台完成哈希与安全分析。</p>
      </div>
      <label class="concurrency-label">分片并发数（2–4）
        <select v-model.number="chunkConcurrency" :disabled="uploadsPending">
          <option :value="2">2（弱网）</option>
          <option :value="3">3（默认）</option>
          <option :value="4">4（内网高速）</option>
        </select>
      </label>
    </header>

    <div class="existing-row">
      <label class="field-label">复用已发布交付版本
        <select :value="bundleDetail?.state === 'published' ? props.bundleId || '' : ''" @change="onPublishedSelect(($event.target as HTMLSelectElement).value)">
          <option value="">不使用已发布版本（导入新交付文件或修改草稿）</option>
          <option v-for="b in publishedBundles" :key="Number(b.id)" :value="Number(b.id)">
            #{{ b.id }} {{ b.name }} · {{ b.product_name }} {{ b.version_name }}（{{ fileCountOf(b) }} 个文件）
          </option>
        </select>
      </label>
      <button v-if="props.bundleId" type="button" class="text-button" @click="clearSelection">取消选择当前交付</button>
    </div>

    <template v-if="bundleDetail?.state === 'published'">
      <div class="bundle-meta v4-card">
        <strong>{{ bundleDetail.name }}</strong>
        <StatusBadge status="VERIFIED" label="已发布冻结" />
        <span class="muted small">manifest {{ String(bundleDetail.manifest_sha256 || '').slice(0, 16) }}… · 共 {{ formatBytes(Number(bundleDetail.total_bytes || 0)) }}</span>
      </div>
      <div class="data-table v4-local-scroll">
        <table>
          <thead><tr><th>相对路径</th><th>角色</th><th>类型</th><th>大小</th><th>状态</th><th></th></tr></thead>
          <tbody>
            <tr v-for="item in (bundleDetail.files || []) as Array<Record<string, unknown>>" :key="Number(item.artifact_id) + String(item.logical_path)">
              <td><code>{{ item.logical_path }}</code></td>
              <td>{{ item.role }}</td>
              <td>{{ item.kind }}</td>
              <td>{{ formatBytes(Number(item.size_bytes || 0)) }}</td>
              <td><StatusBadge :status="String(item.analysis_status || 'READY')" /></td>
              <td><button type="button" class="link-button" @click="previewFile(Number(item.artifact_id))"><Eye :size="13" />预览</button></td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <template v-else>
      <div class="dropzone" :data-active="dragging && !disabled" :class="{ 'drop-disabled': disabled }" data-testid="delivery-dropzone" @dragenter="onDragEnter" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDropEvent">
        <Upload :size="20" aria-hidden="true" />
        <div class="drop-text">
          <strong>拖入交付目录、多个文件或压缩归档</strong>
          <span class="muted small">自动保留相对路径；上传完成自动做后台哈希核验与安全分析并保存交付集合草稿</span>
          <span v-if="disabled" class="muted small">当前账号或角色不可新增交付文件（只读查看）</span>
        </div>
        <div class="drop-btns">
          <button type="button" :disabled="disabled" @click="fileInput?.click()"><Plus :size="14" />选择文件</button>
          <button type="button" :disabled="disabled" @click="folderInput?.click()"><FolderOpen :size="14" />选择目录</button>
          <input ref="fileInput" type="file" multiple hidden @change="onPick" />
          <input ref="folderInput" type="file" webkitdirectory multiple hidden @change="onPick" />
        </div>
      </div>
      <p v-if="disabled" class="inline-error">当前角色只能查看草稿；上传交付文件需要工程师权限。</p>

      <div v-if="bundleDetail?.state === 'draft'" class="draft-banner" role="status">
        正在编辑交付草稿「{{ bundleDetail.name }}」 · manifest {{ bundleDetail.manifest_sha256 ? String(bundleDetail.manifest_sha256).slice(0, 16) + '…' : '确认时冻结' }}
        <button type="button" class="link-button" :disabled="bundleSaving" @click="saveBundleDraft()">保存草稿修改</button>
        <button type="button" class="link-button danger" :disabled="bundleSaving" @click="confirmDeleteOpen = true">删除草稿</button>
        <div v-if="confirmDeleteOpen" class="confirm-inline" role="alert">
          <span>确认删除这个草稿交付集合？</span>
          <button type="button" @click="deleteDraftBundle">确认删除</button>
          <button type="button" @click="confirmDeleteOpen = false">取消</button>
        </div>
      </div>

      <div v-if="rows.length" class="queue-card" data-testid="upload-queue-panel">
        <div class="queue-summary">
          <strong>文件清单 {{ rows.length }} 个</strong>
          <span class="v4-inline-meta">
            <span>已完成 {{ stats.counts.completed || 0 }}/{{ stats.total || rows.length }} 个</span>
            <span v-if="(stats.counts.finalizing || 0) > 0">服务端校验/分析中 {{ stats.counts.finalizing }}</span>
            <span v-if="(stats.counts.hashing || 0) + (stats.counts.uploading || 0) > 0">传输中 {{ (stats.counts.hashing || 0) + (stats.counts.uploading || 0) }}</span>
            <span>失败 {{ stats.counts.failed || 0 }}</span>
            <span>已传字节 {{ formatBytes(stats.uploadedBytes || 0) }} / {{ formatBytes(stats.totalBytes || 0) }}</span>
            <span v-if="stats.speedBps">速度 {{ formatBytes(stats.speedBps) }}/s</span>
            <span v-if="stats.etaSeconds !== null">预计剩余约 {{ stats.etaSeconds }}s</span>
          </span>
          <button type="button" class="primary" :disabled="uploadsPending || !canUploadNew(rows)" @click="startUploads">
            <LoaderCircle v-if="uploadsPending" :size="14" class="motion-spin" /><Upload v-else :size="14" />{{ uploadsPending ? '正在上传/校验…' : '继续/重试未完成上传' }}
          </button>
        </div>
        <MotionProgress
          v-if="(stats.total || rows.length) > 0"
          :value="stats.counts.completed || 0" :max="stats.total || rows.length"
          :label="'交付集合整体完成进度（按已完成文件数计）'" size="sm"
        />

        <div v-if="sensitiveRows.length" class="sensitive-alert" role="note" data-testid="sensitive-notice">
          检测到 <strong>{{ sensitiveRows.length }}</strong> 个密码/密钥类文件（{{ sensitiveRows.slice(0, 4).map(r => r.name).join('、') }}{{ sensitiveRows.length > 4 ? ' 等' : '' }}）。平台不会明文展示内容，请在确认前核对其角色（建议 env/config）与 Guest 挂载/权限要求。
        </div>

        <div class="filter-tools">
          <input v-model="searchQuery" placeholder="搜索文件名或相对路径" aria-label="搜索交付文件" />
          <label class="inline-check"><input v-model="onlyPending" type="checkbox" />仅看待处理/敏感</label>
          <select v-model="groupFilter" aria-label="按角色筛选">
            <option value="">全部角色分组</option>
            <option v-for="(label, key) in GROUP_LABELS" :key="key" :value="key">{{ label }}</option>
          </select>
        </div>

        <div v-if="selectedCount > 0" class="batch-bar" data-testid="batch-bar">
          <span>已选 {{ selectedCount }} 项</span>
          <select v-model="batchRole" aria-label="批量目标角色">
            <option v-for="r in ROLES" :key="r" :value="r">{{ r }}</option>
          </select>
          <button type="button" @click="applyBatchRoleNow">批量修改角色</button>
          <input v-model="batchPrefix" placeholder="统一目录前缀（如 config）" aria-label="批量目录前缀" />
          <button type="button" @click="applyBatchPrefix">应用目录前缀</button>
          <button type="button" class="danger-link" @click="removeSelectedFromDraft">从草稿移除</button>
          <button type="button" class="link-button" @click="rows.forEach(r => { r.selected = false })">取消勾选</button>
        </div>

        <section v-for="g in visibleGroups" :key="g.group" class="role-group" :data-group="g.group">
          <details open>
            <summary>
              <span>{{ g.label }}</span>
              <span class="count-pill">{{ g.items.length }}</span>
              <span class="sum-btns" @click.stop>
                <button type="button" class="link-button" @click="selectGroup(g.items, true)">全选本组</button>
              </span>
            </summary>
            <div class="data-table v4-local-scroll">
              <table>
                <thead><tr><th class="chk-col"></th><th>相对路径（可编辑）</th><th>后端角色</th><th>大小</th><th>进度/阶段</th><th>操作</th></tr></thead>
                <tbody>
                  <tr v-for="row in g.items" :key="row.rowKey" :data-row-state="row.status" :data-sensitive="row.sensitive">
                    <td><input v-model="row.selected" type="checkbox" :aria-label="'选择 ' + row.logicalPath" /></td>
                    <td>
                      <input v-model.trim="row.logicalPath" maxlength="512" aria-label="相对路径" />
                      <small v-if="row.group === 'credential'" class="warn-inline">密钥/口令类（不显示内容）</small>
                    </td>
                    <td>
                      <select v-model="row.role" aria-label="文件角色" @change="row.group = groupForBackendRole(row.role); row.sensitive = false">
                        <option v-for="r in ROLES" :key="r" :value="r">{{ r }}</option>
                      </select>
                      <small class="muted block">识别：{{ row.group }}</small>
                    </td>
                    <td class="nowrap">{{ formatBytes(row.file?.size || row.bytesDone) }}</td>
                    <td class="progress-cell">
                      <template v-if="row.status === 'error'"><span class="inline-error">{{ row.error }}</span></template>
                      <template v-else-if="row.status === 'done'"><StatusBadge status="READY" label="已就绪" /></template>
                      <template v-else-if="row.status === 'cancelled'"><StatusBadge status="CANCELLED" label="已取消" /></template>
                      <template v-else>
                        <MotionProgress
                          :value="row.phaseKey === 'finalizing' ? 0 : row.bytesDone"
                          :max="row.sizeBytes > 0 ? row.sizeBytes : 100"
                          :indeterminate="row.phaseKey === 'finalizing' || row.status === 'queued'"
                          :tone="row.status === 'paused' ? 'warn' : 'normal'"
                          :instant="row.status !== 'running'"
                          :reset-key="row.rowKey" size="sm" label="单文件上传与校验进度"
                        />
                        <small class="block muted">{{ row.phaseText }}<template v-if="row.status === 'running' && row.phaseKey !== 'finalizing' && row.sizeBytes > 0"> {{ Math.floor(Math.min(1, Math.max(0, row.bytesDone / row.sizeBytes)) * 100) }}%</template><template v-if="row.phaseKey === 'finalizing'"> · 字节已传完，等待校验完成</template><template v-if="row.etaSeconds && row.phaseKey !== 'finalizing'"> · 约 {{ row.etaSeconds }}s</template></small>
                      </template>
                    </td>
                    <td class="nowrap actions-cell">
                      <button v-if="row.artifactId" type="button" class="link-button" @click="previewFile(row.artifactId)">预览</button>
                      <button v-if="row.status === 'running'" type="button" class="link-button" @click="pauseRow(row)">暂停</button>
                      <button v-if="row.status === 'paused'" type="button" class="link-button" @click="resumeRow(row)">继续</button>
                      <button v-if="['error', 'cancelled'].includes(row.status)" type="button" class="link-button" @click="retryRow(row)">重试</button>
                      <button v-if="row.status === 'running'" type="button" class="link-button" @click="cancelRow(row)">取消</button>
                      <button type="button" class="link-button" aria-label="移除文件" @click="removeRow(row)"><Trash2 :size="13" /></button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </details>
        </section>

        <div class="product-bar">
          <label>产品名称（同名自动复用）<input v-model.trim="productName" maxlength="160" data-testid="product-name-input" /></label>
          <label>版本名称<input v-model.trim="versionName" maxlength="64" data-testid="product-version-input" /></label>
          <label>交付集合名称（可选）<input v-model.trim="bundleName" maxlength="160" placeholder="默认：产品名 版本" /></label>
          <button type="button" class="primary" :disabled="bundleSaving || !uploadableCount || autoSaving" data-testid="save-bundle-btn" @click="saveBundleDraft()">
            {{ bundleSaving ? '正在保存…' : '保存交付集合修改' }}
          </button>
        </div>
        <p v-if="suggestionNote" class="muted small">{{ suggestionNote }}</p>
      </div>
    </template>

    <p v-if="bundleError" class="inline-error" role="alert">{{ bundleError }}</p>

    <dialog ref="previewDialog" class="preview-dialog" aria-labelledby="file-preview-title">
      <div class="preview-body">
        <h3 id="file-preview-title">{{ previewData?.name || '交付文件预览' }}</h3>
        <p v-if="previewLoading" class="muted">正在读取…</p>
        <p v-else-if="previewError" class="inline-error">{{ previewError }}</p>
        <template v-else-if="previewData">
          <p class="muted small">{{ previewData.kind }} · {{ formatBytes(Number(previewData.size_bytes || 0)) }} · SHA-256 <code>{{ previewData.sha256 }}</code></p>
          <p v-if="previewData.sensitive" class="sensitive-alert">{{ previewData.message }}<span v-if="previewData.keys"> 键名：{{ (previewData.keys as string[]).join(', ') }}</span></p>
          <pre v-else-if="previewData.text !== null" class="preview-text">{{ previewData.text }}</pre>
          <p v-else class="muted">{{ previewData.message }}</p>
        </template>
        <form method="dialog" class="dialog-close"><button type="submit">关闭</button></form>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.delivery-step { display: grid; gap: 12px; padding: 16px 18px; }
.step-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 12px; }
.step-head h2 { font-size: 17px; margin-bottom: 4px; }
.concurrency-label { font-size: 12px; display: inline-flex; align-items: center; gap: 6px; font-weight: 500; }
.concurrency-label select { height: 30px; min-height: 30px; font-size: 12px; }
.existing-row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.existing-row .field-label { flex: 1; min-width: 240px; }
.field-label { display: grid; gap: 5px; font-size: 12.5px; }
.bundle-meta { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.small { font-size: 12px; }
.dropzone { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; padding: 16px; border: 1px dashed var(--control-line); border-radius: 6px; background: var(--panel-muted); transition: border-color var(--motion-dur-feedback, 100ms) cubic-bezier(.2, .8, .2, 1), background-color var(--motion-dur-feedback, 100ms) cubic-bezier(.2, .8, .2, 1); }
.dropzone[data-active="true"] { border-color: var(--brand); background: var(--brand-soft); }
.dropzone.drop-disabled { opacity: .72; }
.drop-text { flex: 1; min-width: 220px; display: grid; gap: 2px; }
.drop-btns { display: flex; gap: 6px; flex-wrap: wrap; }
.drop-btns button { font-size: 12.5px; display: inline-flex; align-items: center; gap: 4px; }
.draft-banner { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; background: var(--brand-soft); padding: 7px 10px; border-radius: 5px; font-size: 12.5px; }
.confirm-inline { display: inline-flex; gap: 6px; align-items: center; background: var(--panel); padding: 4px 8px; border-radius: 4px; }
.queue-card { border: 1px solid var(--line); border-radius: 6px; padding: 10px 12px; display: grid; gap: 10px; }
.queue-summary { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; font-size: 13px; }
.queue-summary > button { margin-left: auto; }
.sensitive-alert { background: var(--warn-soft); color: var(--warn); border: 1px solid var(--warn-line); padding: 8px 10px; border-radius: 5px; font-size: 12.5px; }
.filter-tools { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; font-size: 12px; }
.filter-tools input[type="text"], .filter-tools > input { min-height: 32px; height: 32px; width: 220px; }
.filter-tools select { height: 32px; min-height: 32px; font-size: 12px; }
.inline-check { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 400; }
.batch-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; padding: 8px; background: var(--panel-muted); border: 1px solid var(--brand-line); border-radius: 5px; font-size: 12px; }
.batch-bar button, .batch-bar select, .batch-bar input { min-height: 30px; height: 30px; font-size: 12px; padding: 2px 8px; }
.role-group details { border: 1px solid var(--line); border-radius: 5px; overflow: hidden; }
.role-group summary { display: flex; align-items: center; gap: 8px; padding: 7px 10px; background: var(--panel-muted); cursor: pointer; font-size: 13px; font-weight: 600; }
.count-pill { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 0 7px; font-size: 11px; font-weight: 500; }
.sum-btns { margin-left: auto; }
.role-group table td { padding: 6px 8px; font-size: 12.5px; }
.role-group input, .role-group select { min-height: 30px; height: 30px; padding: 2px 6px; font-size: 12px; }
.chk-col { width: 32px; }
.block { display: block; font-size: 11px; }
.warn-inline { display: block; color: var(--warn); font-size: 11px; }
.nowrap { white-space: nowrap; }
.progress-cell { min-width: 160px; max-width: 260px; }
.actions-cell button { padding: 2px 4px; }
.danger-link { color: var(--fail); background: transparent; border-color: transparent; }
.product-bar { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; align-items: end; border-top: 1px solid var(--line); padding-top: 10px; }
.product-bar label { font-size: 12px; display: grid; gap: 4px; }
.product-bar button { min-height: 36px; }
.link-button { border: 0; background: transparent; color: var(--brand-text); cursor: pointer; font-size: 12px; }
.link-button.danger { color: var(--fail); }
.preview-dialog { width: min(760px, calc(100vw - 32px)); max-width: calc(100vw - 32px); max-height: calc(100vh - 48px); max-height: calc(100dvh - 48px); border: 1px solid var(--line); border-radius: var(--r); background: var(--panel); color: var(--text); }
.preview-body { padding: 14px; display: grid; gap: 10px; }
.preview-text { max-height: 50vh; overflow: auto; background: var(--code-bg); color: var(--code-text); padding: 10px; border-radius: 5px; white-space: pre-wrap; font-size: 12px; }
.dialog-close { text-align: right; }
</style>

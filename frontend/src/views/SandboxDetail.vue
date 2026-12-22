<script setup>
import { confirmAction } from "../app/confirm"
import PageHeader from "../components/ui/PageHeader.vue"
import StatusBadge from '../components/ui/StatusBadge.vue'
import { errorMessage, formatTime, jobLabel, jobStage, remainingTime } from '../app/presentation'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, openGuestDownload, waitJob } from '../api'
import { useRoute, useRouter } from 'vue-router'
import GuestTerminal from '../components/domain/GuestTerminal.vue'

const props = defineProps({ projectId: Number, sandboxId: Number, user: Object, projectRole: String })
const route = useRoute()
const router = useRouter()
const canUseTerminal = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const canManage = computed(() => ['admin', 'engineer', 'delivery'].includes(props.user?.role) && ['admin', 'engineer', 'delivery'].includes(props.projectRole))
const packageStages = {
  release_key_check: '核对发行密钥', signature_check: '校验签名与元数据', release_key_import: '导入发行密钥',
  transaction_check: '检查离线包事务', install: '安装离线包',
}
const panels = [
  { id: 'overview', label: '概览' }, { id: 'diff', label: '环境差异' }, { id: 'files', label: '文件' },
  { id: 'terminal', label: '终端' }, { id: 'preview', label: '应用预览' },
  { id: 'operations', label: '操作记录' },
]
const panel = computed(() => panels.some(item => item.id === route.query.panel) ? route.query.panel : 'overview')

function selectPanel(id) {
  router.replace({ query: { ...route.query, panel: id === 'overview' ? undefined : id } })
}

const loading = ref(false)
const error = ref('')
const notice = ref('')
const busy = ref('')
const job = ref(null)
const snapshotDialog = ref(null)
const snapshotName = ref('')
const snapshotError = ref('')

const sandbox = ref(null)
const resources = ref(null)
const previews = ref([])

const files = ref([])
const filePath = ref('/home/vvp')
const pathDraft = ref(filePath.value)
const fileCrumbs = ref([])
const filesLoading = ref(false)
const fileListError = ref('')
const editing = ref(null)
const editingError = ref('')
const savingFile = ref(false)
const fileMessage = ref('')
const transferPanel = ref(null)
const transferMode = ref('local')
const transferArtifact = ref('')
const transferList = ref([])
const selectedFiles = ref([])
const transferRunning = ref(false)
const transferCancelling = ref(false)
const transferError = ref('')
const transferNotice = ref('')
const transferProgress = ref(null)
const transferSession = ref(null)
const localUploadInput = ref(null)
const completedLocal = new Map()
const transferPhases = { hash: '计算文件 SHA-256', upload: '发送缺失分片', verify: '写入 Guest 并核对 SHA-256', done: '已核对 Guest 文件' }
const downloadName = ref('')
const downloadProgress = ref(null)
const downloadPaused = ref(false)
const downloading = ref(false)
let transferController
let transferRequest
let downloadController
let downloadSession
let downloadIntent = ''
let mounted = true
let listingRevision = 0
let readingRevision = 0
const canTransfer = computed(() => canUseTerminal.value && sandbox.value?.state === 'RUNNING')

function guestTarget(name) {
  return filePath.value.replace(/\/$/, '') + '/' + name
}

async function openTransfer() {
  transferMode.value = 'local'
  resetLocalSelection([])
  if (localUploadInput.value) localUploadInput.value.value = ''
  transferArtifact.value = ''
  transferPanel.value.showModal()
  try {
    const artifacts = await api.artifacts(props.projectId)
    transferList.value = artifacts.items || artifacts
  } catch (failure) {
    transferError.value = failure.message
  }
}

function resetLocalSelection(files) {
  selectedFiles.value = Array.from(files)
  completedLocal.clear()
  transferError.value = ''
  transferNotice.value = ''
  transferProgress.value = null
  transferSession.value = null
}

function appendReceipt(receipts, result) {
  receipts.push(result.path + ' · SHA-256 ' + result.sha256)
}

function transferByteLabel(bytes) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KiB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`
}

async function transferLocalFiles(receipts) {
  const selected = selectedFiles.value
  if (!selected.length) throw new Error('请选择要上传的文件。')
  if (new Set(selected.map(file => file.name)).size !== selected.length) throw new Error('请移除同名文件后再上传。')
  const existing = new Set(files.value.map(row => row.name))
  if (selected.some(file => !completedLocal.has(file) && existing.has(file.name))) {
    if (!await confirmAction('目标目录中已有同名文件，上传会覆盖相应文件。', { title: '覆盖 Guest 文件' })) return false
  }
  for (const [index, file] of selected.entries()) {
    const stored = completedLocal.get(file)
    if (stored) {
      appendReceipt(receipts, stored)
      continue
    }
    transferRequest = api.uploadGuestFileInChunks(props.projectId, props.sandboxId, file, guestTarget(file.name), existing.has(file.name), {
      userId: props.user?.id, signal: transferController.signal,
      onSession: session => { transferSession.value = session },
      onProgress: progress => { transferProgress.value = { name: file.name, index: index + 1, count: selected.length, ...progress } },
    })
    const result = await transferRequest
    completedLocal.set(file, result)
    transferSession.value = null
    appendReceipt(receipts, result)
  }
  return true
}

async function transfer() {
  if (transferRunning.value || transferCancelling.value || !canTransfer.value) return
  transferRunning.value = true
  transferError.value = ''
  transferNotice.value = ''
  transferController = new AbortController()
  const receipts = []
  try {
    if (transferMode.value === 'local') {
      if (!await transferLocalFiles(receipts)) return
    } else {
      const selected = transferList.value.find(item => String(item.id) === String(transferArtifact.value))
      if (!selected) throw new Error('请先选择项目制品。')
      const target = guestTarget(selected.name)
      const overwrite = files.value.some(row => row.name === selected.name)
      if (overwrite && !await confirmAction('Guest 中已有相同名称的文件。', { title: '覆盖 Guest 文件' })) return
      const result = await api.copyGuestArtifact(props.projectId, props.sandboxId,
        { artifact_id: selected.id, path: target, overwrite }, transferController.signal)
      appendReceipt(receipts, result)
    }
    transferPanel.value.close()
    await loadFiles(filePath.value)
    fileMessage.value = receipts.length === 1 ? receipts[0] : `已完成 ${receipts.length} 个文件的 Guest 摘要核对。`
  } catch (failure) {
    if (transferController.signal.aborted && transferMode.value === 'local') {
      transferNotice.value = '传输已暂停。使用同一文件与目标路径可继续。'
    } else {
      transferError.value = transferController.signal.aborted ? '已请求取消传输。文件列表会显示此前已完成的文件。' : failure.message
    }
    await loadFiles(filePath.value)
  } finally {
    transferRequest = null
    transferRunning.value = false
  }
}

async function cancelGuestUpload() {
  if (!transferSession.value || transferCancelling.value || !await confirmAction('服务端将清理当前文件已收到的分片。', {
    title: '取消 Guest 上传', confirmLabel: '确认取消',
  })) return
  transferCancelling.value = true
  try {
    transferController?.abort()
    await transferRequest?.catch(() => {})
    if (!transferSession.value) return
    const result = await api.abandonArtifactUpload(props.projectId, transferSession.value)
    transferSession.value = null
    transferProgress.value = null
    transferError.value = ''
    transferNotice.value = result.cleanupPending ? '上传已取消，服务端仍在清理暂存。' : '当前文件上传已取消。'
  } catch (failure) {
    transferError.value = failure.message
  } finally {
    transferCancelling.value = false
  }
}

async function downloadRow(row) {
  if (downloadName.value) return
  error.value = ''
  downloadName.value = row.name
  downloadProgress.value = null
  try {
    const destination = await openGuestDownload(props.projectId, props.sandboxId, row)
    if (!mounted) return await destination.discard()
    downloadSession = destination
    await continueDownload()
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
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
    fileMessage.value = '下载完成，已核对文件 SHA-256。'
    downloadSession = null
  } catch (failure) {
    if (downloadIntent === 'pause' || (!downloadIntent && failure.code === 'DOWNLOAD_INTERRUPTED')) {
      downloadPaused.value = true
      fileMessage.value = '下载已暂停，可以接收剩余内容。'
    } else {
      await downloadSession.discard()
      downloadSession = null
      if (downloadIntent === 'cancel') fileMessage.value = '已取消下载。'
      else if (failure.name !== 'AbortError') error.value = failure.message
    }
  } finally {
    if (!downloadPaused.value) {
      downloadName.value = ''
      downloadProgress.value = null
    }
    downloadController = null
    downloading.value = false
  }
}

function pauseDownload() {
  downloadIntent = 'pause'
  downloadController?.abort()
}

async function cancelDownload() {
  if (!downloadSession && !downloadController) return
  downloadIntent = 'cancel'
  if (downloadController) {
    downloadController.abort()
    return
  }
  await downloadSession?.discard()
  downloadSession = null
  downloadPaused.value = false
  downloadName.value = ''
  downloadProgress.value = null
  fileMessage.value = '已取消下载。'
}

onBeforeUnmount(() => {
  mounted = false
  transferController?.abort()
  cancelDownload()
})


const previewPort = ref(18080)
const previewTtl = ref(3600)
const previewPending = ref(false)
// 预览令牌仅在创建时返回一次，列表接口不含明文令牌，因此只缓存本次创建得到的链接。
const previewUrls = ref({})

const nodeName = computed(() => {
  if (!sandbox.value) return ''
  const nodes = (resources.value && resources.value.nodes) || []
  const node = nodes.find((n) => n.id === sandbox.value.node_id)
  return node ? `${node.name}（${node.arch || '未知架构'}）` : `节点 #${sandbox.value.node_id || '-'}`
})
const cpu = computed(() => (sandbox.value && sandbox.value.cpu_config) || {})
const res = computed(() => (sandbox.value && sandbox.value.resources) || {})
const repro = computed(() => (sandbox.value && sandbox.value.detail && sandbox.value.detail.reproduction) || null)
const ttlLeft = computed(() => remainingTime(sandbox.value?.expires_at))
const sandboxPreviews = computed(() => previews.value.filter((p) => p.sandbox_id === props.sandboxId))

async function load() {
  if (!props.projectId || !props.sandboxId) return
  loading.value = true
  error.value = ''
  try {
    sandbox.value = await api.sandbox(props.projectId, props.sandboxId)
    resources.value = await api.resources(props.projectId)
    if (panel.value === 'preview') previews.value = await api.previews(props.projectId, props.sandboxId)
  } catch (e) {
    error.value = e.status === 403 ? `无权限访问该沙箱：${e.message}` : e.message
  } finally {
    loading.value = false
  }
}

async function refreshSandbox() {
  sandbox.value = await api.sandbox(props.projectId, props.sandboxId)
  if (panel.value === 'preview') previews.value = await api.previews(props.projectId, props.sandboxId)
}

async function runOperation(label, action, options = {}) {
  error.value = ''
  notice.value = ''
  busy.value = label
  job.value = null
  try {
    const data = await action()
    if (data && data.job_id) {
      job.value = await waitJob(data.job_id, { timeoutMs: options.timeoutMs || 900000, intervalMs: 2000 })
      if (job.value.status === 'SUCCEEDED') {
        notice.value = `${label}完成（任务 #${job.value.id}）`
      } else {
        error.value = `${label}未完成 · ${errorMessage(job.value.error) || job.value.status}`
      }
    } else {
      notice.value = `${label}完成`
    }
    await refreshSandbox()
  } catch (e) {
    error.value = e.status === 403 ? `权限不足：${e.message}` : e.message
  } finally {
    busy.value = ''
  }
}

function startSandbox() {
  runOperation('启动沙箱', () => api.startSandbox(props.projectId, props.sandboxId), { timeoutMs: 900000 })
}

async function stopSandbox() {
  if (!await confirmAction('停止后沙箱内服务会中断，预览链接立即失效。确认停止？')) return
  runOperation('停止沙箱', () => api.stopSandbox(props.projectId, props.sandboxId), { timeoutMs: 600000 })
}

async function resetSandbox() {
  if (!await confirmAction('重置会丢弃 Guest 内所有改动并恢复初始状态。确认重置？')) return
  runOperation('重置沙箱', () => api.resetSandbox(props.projectId, props.sandboxId), { timeoutMs: 900000 })
}

function openSnapshot() {
  snapshotName.value = `snap-${Date.now()}`
  snapshotError.value = ''
  snapshotDialog.value.showModal()
}

async function snapshotSandbox() {
  if (busy.value) return
  error.value = ''
  notice.value = ''
  snapshotError.value = ''
  busy.value = '创建快照'
  job.value = null
  try {
    const data = await api.snapshotSandbox(props.projectId, props.sandboxId, { name: snapshotName.value.trim() })
    snapshotDialog.value.close()
    notice.value = `快照 ${data.snapshot} 已创建`
    await refreshSandbox()
  } catch (e) {
    snapshotError.value = e.message
  } finally {
    busy.value = ''
  }
}

async function deleteSandbox() {
  if (!await confirmAction('删除沙箱将销毁虚拟机、网络与磁盘，且不可恢复。确认删除？')) return
  runOperation('删除沙箱', () => api.deleteSandbox(props.projectId, props.sandboxId), { timeoutMs: 900000 })
}

async function revokeEgress() {
  if (busy.value || !await confirmAction('沙箱将切换为默认隔离，已有出站连接也会受到限制。', {
    title: '撤销出站放行', confirmLabel: '确认撤销',
  })) return
  busy.value = '撤销出站放行'
  error.value = ''
  try {
    const result = await api.revokeSandboxEgress(props.projectId, props.sandboxId)
    sandbox.value.network_config = result.network_config
    notice.value = '执行节点已应用默认隔离。'
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function loadFiles(path) {
  const revision = ++listingRevision
  readingRevision++
  filesLoading.value = true
  fileListError.value = ''
  fileMessage.value = ''
  try {
    const data = await api.listFiles(props.projectId, props.sandboxId, path)
    if (revision !== listingRevision) return
    if (filePath.value !== data.path) {
      editing.value = null
      editingError.value = ''
    }
    files.value = data.entries || []
    fileCrumbs.value = data.breadcrumbs || []
    filePath.value = data.path
    pathDraft.value = data.path
  } catch (e) {
    if (revision === listingRevision) fileListError.value = e.message
  } finally {
    if (revision === listingRevision) filesLoading.value = false
  }
}

async function openFile(entry) {
  if (entry.is_dir) {
    loadFiles(entry.path)
    return
  }
  const revision = ++readingRevision
  editing.value = null
  editingError.value = ''
  try {
    const data = await api.readFile(props.projectId, props.sandboxId, entry.path)
    if (revision !== readingRevision) return
    editing.value = data
    fileMessage.value = `已读取 ${data.path}`
  } catch (e) {
    if (revision === readingRevision) editingError.value = e.message
  }
}

async function saveFile() {
  const file = editing.value
  if (!file || savingFile.value) return
  if (!await confirmAction('保存会覆盖当前 Guest 文件。', { title: '保存文件' })) return
  if (file !== editing.value) return
  savingFile.value = true
  editingError.value = ''
  fileMessage.value = ''
  try {
    const data = await api.writeFile(props.projectId, props.sandboxId, {
      path: file.path,
      content: file.content,
      expected_sha256: file.sha256,
    })
    if (file === editing.value) {
      file.sha256 = data.sha256
      fileMessage.value = `已保存 ${data.path}（${data.bytes} 字节）`
    }
  } catch (e) {
    if (file === editing.value) editingError.value = e.message
  } finally {
    savingFile.value = false
  }
}

async function createPreview() {
  if (previewPending.value) return
  previewPending.value = true
  error.value = ''
  notice.value = ''
  try {
    const data = await api.createPreview(props.projectId, props.sandboxId, {
      port: Number(previewPort.value),
      ttl_seconds: Number(previewTtl.value)
    })
    notice.value = '预览已创建，可在新标签页打开或复制链接。'
    previewUrls.value = { ...previewUrls.value, [data.id]: data.url }
    previews.value = await api.previews(props.projectId, props.sandboxId)
  } catch (e) {
    error.value = e.message
  } finally {
    previewPending.value = false
  }
}

async function revokePreview(preview) {
  if (!await confirmAction(`撤销预览端口 ${preview.port}？撤销后链接立即失效。`)) return
  error.value = ''
  try {
    await api.revokePreview(props.projectId, preview.id)
    const next = { ...previewUrls.value }
    delete next[preview.id]
    previewUrls.value = next
    previews.value = await api.previews(props.projectId, props.sandboxId)
    notice.value = previews.value.find(item => item.id === preview.id)?.state === 'REVOKING'
      ? '预览链接已停用，节点中继等待清理。' : '预览已撤销'
  } catch (e) {
    error.value = e.message
  }
}

function previewLink(preview) {
  return sandbox.value?.state === 'RUNNING' && preview.state === 'ACTIVE' && Date.parse(preview.expires_at) > Date.now()
    ? previewUrls.value[preview.id] || '' : ''
}

async function copyPreview(preview) {
  error.value = ''
  const url = previewLink(preview)
  if (!url) return
  try {
    await navigator.clipboard.writeText(url)
    notice.value = '已复制短时预览链接。'
  } catch {
    error.value = '无法访问剪贴板。请右键使用“复制链接地址”。'
  }
}

watch(() => [props.projectId, props.sandboxId], () => {
  listingRevision++
  readingRevision++
  editing.value = { path: '', content: '' }
  previewUrls.value = {}
  files.value = []
  filePath.value = '/home/vvp'
  pathDraft.value = filePath.value
  fileCrumbs.value = []
  fileListError.value = ''
  filesLoading.value = false
  job.value = null
  load()
})

watch(() => [panel.value, sandbox.value?.id, sandbox.value?.state], ([current, , state]) => {
  if (current === 'files' && state === 'RUNNING') loadFiles(filePath.value)
  if (current === 'preview' && sandbox.value) {
    api.previews(props.projectId, props.sandboxId).then(result => { previews.value = result }).catch(failure => { error.value = failure.message })
  }
})

onMounted(async () => {
  await load()
})

</script>

<template>
  <div>
    <PageHeader :title="'沙箱详情 #' + sandboxId" description="查看复现结论、文件、终端与应用访问。">
      <template #actions><button :disabled="loading" @click="load">刷新</button></template>
    </PageHeader>
    <nav v-if="sandbox" class="section-nav" aria-label="沙箱工作区">
      <button v-for="item in panels" :key="item.id" :aria-pressed="panel === item.id" @click="selectPanel(item.id)">{{ item.label }}</button>
    </nav>
    <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
    <p v-if="notice" class="muted" role="status">{{ notice }}</p>
    <p v-if="busy" class="muted" role="status">{{ busy }}…</p>

    <div v-if="job" class="card" style="padding: 10px 16px">
      <div class="row">
        <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: job.id } }">{{ jobLabel(job.type) }} #{{ job.id }}</RouterLink>
        <StatusBadge :status="job.status" />
        <span class="muted">{{ jobStage(job) }}</span>
        <span class="muted" v-if="job.progress !== undefined && job.progress !== null">{{ job.progress }}%</span>
      </div>
    </div>

    <div v-if="loading && !sandbox" class="card"><p class="muted">加载中…</p></div>

    <section v-if="sandbox" class="card" aria-label="沙箱生命周期">
      <div class="row" style="justify-content: space-between">
        <h3>{{ sandbox.name }}</h3>
        <div v-if="canManage" class="row">
          <button :disabled="!!busy || sandbox.state !== 'STOPPED'" @click="startSandbox">启动</button>
          <button :disabled="!!busy || sandbox.state !== 'RUNNING'" @click="stopSandbox">停止</button>
          <button v-if="canUseTerminal" :disabled="!!busy || !['RUNNING', 'STOPPED'].includes(sandbox.state)" @click="resetSandbox">重置</button>
          <button :disabled="!!busy || sandbox.state !== 'RUNNING'" @click="openSnapshot">快照</button>
          <button v-if="canUseTerminal" style="color: var(--fail)" :disabled="!!busy || ['CREATING', 'DELETING', 'DELETED'].includes(sandbox.state)" @click="deleteSandbox">删除</button>
        </div>
      </div>
      <p v-if="sandbox.state === 'ERROR' && sandbox.detail?.creation_recovery_job_id" class="inline-error" role="alert">
        沙箱创建已中断，资源暂时保留。核对节点状态后可删除沙箱。
        <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: sandbox.detail.creation_recovery_job_id } }">查看创建任务</RouterLink>
      </p>
      <div class="grid">
        <div class="kpi"><span class="muted">生命周期状态</span><StatusBadge :status="sandbox.state" /></div>
        <div class="kpi"><span class="muted">复现门禁</span><StatusBadge :status="sandbox.repro_status" /></div>
        <div class="kpi"><span class="muted">虚拟化后端</span><b>{{ sandbox.backend }}</b></div>
        <div class="kpi"><span class="muted">TTL 剩余</span><b>{{ ttlLeft }}</b></div>
      </div>
      <div v-if="panel === 'overview'" class="data-table" role="region" aria-label="沙箱运行参数" tabindex="0">
        <table>
          <tr><th>项</th><th>值</th></tr>
          <tr><td>执行节点</td><td>{{ nodeName }}</td></tr>
          <tr><td>域名称 / UUID</td><td>{{ sandbox.domain_name || '-' }} / <span class="muted">{{ sandbox.domain_uuid || '-' }}</span></td></tr>
          <tr><td>IP 地址</td><td>{{ sandbox.ip_address || '-' }}</td></tr>
          <tr><td>SSH relay</td><td>端口 {{ sandbox.ssh_port }} · 用户 {{ sandbox.ssh_user }}</td></tr>
          <tr>
            <td>CPU 配置</td>
            <td>
              模式 {{ cpu.mode || '-' }} · 型号 {{ cpu.model || '按基线自动生成' }} · 架构 {{ cpu.arch || '-' }} ·
              基线 {{ cpu.baseline || cpu.baseline_selected || '-' }}
              <span class="muted" v-if="cpu.baseline_source">（来源 {{ cpu.baseline_source }}）</span>
              <br />
              <span class="muted">特性：{{ (cpu.features || []).join(', ') || '未显式指定' }}</span>
            </td>
          </tr>
          <tr>
            <td>资源</td>
            <td>{{ res.vcpu || '-' }} vCPU · {{ res.memory_mb || '-' }} MiB 内存 · {{ res.disk_gb || '-' }} GiB 磁盘</td>
          </tr>
          <tr>
            <td>网络策略</td>
            <td>
              <div class="row">
                <span>{{ sandbox.network_config?.mode === 'allowlist' ? '按登记地址和端口放行' : '默认隔离' }}</span>
                <button v-if="canUseTerminal && sandbox.backend === 'kvm' && sandbox.network_config?.mode === 'allowlist'"
                  type="button" :disabled="!!busy || !['RUNNING', 'STOPPED'].includes(sandbox.state)" @click="revokeEgress">撤销出站放行</button>
              </div>
              <ul v-if="sandbox.network_config?.allowlist?.length" class="evidence-list">
                <li v-for="(rule, index) in sandbox.network_config.allowlist" :key="index">
                  <code>{{ typeof rule === 'string' ? rule : rule.cidr }}</code>
                  · {{ rule.ports?.length ? rule.ports.join('、') : '全部端口' }}
                </li>
              </ul>
            </td>
          </tr>
          <tr><td>创建时间</td><td>{{ formatTime(sandbox.created_at) }}</td></tr>
          <tr><td>过期时间</td><td>{{ formatTime(sandbox.expires_at) }}</td></tr>
          <tr><td>清理状态</td><td>{{ sandbox.cleanup_status || '-' }}</td></tr>
          <tr v-if="sandbox.plan_id"><td>绑定复现计划</td><td>#{{ sandbox.plan_id }}</td></tr>
        </table>
      </div>
      <dialog ref="snapshotDialog" class="confirm-dialog" aria-labelledby="snapshot-title" @cancel.prevent="!busy && snapshotDialog.close()">
        <form class="dialog-form" @submit.prevent="snapshotSandbox">
          <h2 id="snapshot-title">创建沙箱快照</h2>
          <label for="snapshot-name">快照名称</label>
          <input id="snapshot-name" v-model="snapshotName" minlength="3" maxlength="46" pattern="[a-z0-9][a-z0-9\-]{2,45}" required :disabled="!!busy" />
          <p class="muted">3 至 46 个小写字母、数字或连字符，以字母或数字开头。</p>
          <p v-if="snapshotError" class="inline-error" role="alert">{{ snapshotError }}</p>
          <div class="dialog-actions">
            <button type="button" :disabled="!!busy" @click="snapshotDialog.close()">取消</button>
            <button type="submit" class="primary" :disabled="!!busy">创建快照</button>
          </div>
        </form>
      </dialog>
    </section>

    <section v-if="panel === 'diff' && (sandbox?.environment_config?.items?.length ||
      sandbox?.environment_config?.offline_package_application?.status)" class="surface guest-configuration">
      <header class="section-heading">
        <div><h2>Guest 配置实测</h2><p>{{ formatTime(sandbox.environment_config.measured_at) }}</p></div>
        <StatusBadge :status="sandbox.environment_config.status === 'APPLIED' ? 'PASS' : sandbox.environment_config.status"
          :label="sandbox.environment_config.status === 'APPLIED' ? '已应用并复测' : undefined" />
      </header>
      <div v-if="sandbox.environment_config.items?.length" class="data-table" role="region" aria-label="Guest 配置实测列表" tabindex="0">
        <table><thead><tr><th>事实</th><th>请求值</th><th>实际值</th><th>匹配状态</th></tr></thead>
          <tbody><tr v-for="item in sandbox.environment_config.items" :key="item.key">
            <td><code>{{ item.key }}</code></td>
            <td>
              <template v-if="item.requested?.artifact_id">
                <span>{{ item.requested.version }} · {{ item.requested.architecture }}</span>
                <details>
                  <summary>制品 #{{ item.requested.artifact_id }}</summary>
                  <div class="dependency-digest"><code>{{ item.requested.sha256 }}</code></div>
                  <span class="muted">{{ item.requested.license }}</span>
                </details>
              </template>
              <template v-else>{{ item.requested ?? '未知' }}</template>
            </td>
            <td>{{ item.requested?.artifact_id ? (item.measured?.version || '未测到安装版本') : (item.measured ?? '未知') }}</td>
            <td><StatusBadge :status="{ MATCH: 'PASS', MISMATCH: 'FAIL' }[item.status] || item.status"
              :label="{ MATCH: '一致', MISMATCH: '不一致' }[item.status]" /></td>
          </tr></tbody></table>
      </div>
      <details v-if="sandbox.environment_config.system_profile_repairs?.length" class="offline-log">
        <summary>启动校正记录（{{ sandbox.environment_config.system_profile_repairs.length }}）</summary>
        <ol class="offline-actions">
          <li v-for="repair in sandbox.environment_config.system_profile_repairs" :key="repair.id">
            <div class="row"><span>尝试 {{ repair.attempt }}</span><StatusBadge :status="repair.state" />
              <time :datetime="repair.started_at" class="muted">{{ formatTime(repair.started_at) }}</time>
            </div>
            <p v-if="repair.error" class="inline-error">{{ repair.error }}</p>
            <ul><li v-for="item in repair.before" :key="item.key">
              <code>{{ item.key }}</code> · {{ item.measured }} → {{ repair.items.find(result => result.key === item.key)?.measured ?? '未验证' }}
              · 目标 {{ item.requested }}
            </li></ul>
          </li>
        </ol>
      </details>
      <details v-if="sandbox.environment_config.offline_package_application?.status" class="offline-log">
        <summary>离线依赖安装记录</summary>
        <p v-if="sandbox.environment_config.offline_package_application.error" class="inline-error">{{ sandbox.environment_config.offline_package_application.error }}</p>
        <ol class="offline-actions">
          <li v-for="(action, index) in sandbox.environment_config.offline_package_application.actions" :key="index">
            <details :open="action.exit_code !== 0">
              <summary>
                <span>{{ packageStages[action.stage] || `执行步骤 ${index + 1}` }}</span>
                <StatusBadge :status="action.exit_code === 0 ? 'SUCCEEDED' : 'FAILED'" />
                <span class="muted">退出码 {{ action.exit_code }}</span>
              </summary>
              <pre v-if="action.stdout">{{ action.stdout }}</pre>
              <pre v-if="action.stderr" class="inline-error">{{ action.stderr }}</pre>
              <details><summary>执行命令</summary><code>{{ action.command }}</code></details>
            </details>
          </li>
        </ol>
      </details>
    </section>
    <div v-if="panel === 'diff' && sandbox" class="card">
      <h3>目标与实测差异</h3>
      <template v-if="repro">
        <p>
          快照比较 <StatusBadge :status="repro.status" />
          <span class="muted" v-if="repro.target_snapshot_id">目标快照 #{{ repro.target_snapshot_id }}</span>
          <span class="muted" v-if="repro.guest_snapshot_id">· Guest 快照 #{{ repro.guest_snapshot_id }}</span>
        </p>
        <p class="muted" v-if="repro.reason">{{ repro.reason }}</p>
        <div class="row">
          <span class="badge BLOCKED" v-if="(repro.blocked_facts || []).length">阻断：{{ (repro.blocked_facts || []).join(', ') }}</span>
          <span class="badge DEGRADED" v-if="(repro.degraded_facts || []).length">差异：{{ (repro.degraded_facts || []).join(', ') }}</span>
          <span class="badge INCOMPLETE" v-if="(repro.unverified_facts || []).length">未验证：{{ (repro.unverified_facts || []).join(', ') }}</span>
        </div>
        <div v-if="(repro.differences || []).length" style="overflow-x: auto; margin-top: 8px">
          <table>
            <tr><th>事实</th><th>保真度</th><th>目标</th><th>目标状态</th><th>Guest</th><th>Guest 状态</th><th>结论</th><th>原因</th></tr>
            <tr v-for="(d, idx) in repro.differences" :key="idx">
              <td>{{ d.fact_key }}</td>
              <td>{{ d.fidelity }}</td>
              <td class="muted">{{ d.target }}</td>
              <td class="muted">{{ d.target_status }}</td>
              <td class="muted">{{ d.guest }}</td>
              <td class="muted">{{ d.guest_status }}</td>
              <td><span class="badge" :class="d.status === 'DIFFERENT' ? 'FAIL' : d.status">{{ d.status }}</span></td>
              <td class="muted">{{ d.reason }}</td>
            </tr>
          </table>
        </div>
        <p v-else class="muted">无差异记录（关键事实一致或未采集到结果）。</p>
      </template>
      <p v-else class="muted">尚无 Guest 实测对比结果；沙箱创建完成后会自动采集，也可查看操作记录确认是否已执行 guest_collect。</p>

    </div>
    <section v-if="panel === 'operations' && sandbox" class="card">
      <h3>生命周期操作记录</h3>
      <div v-if="(sandbox.operations || []).length" class="data-table" role="region" aria-label="生命周期操作明细" tabindex="0">
        <table>
          <tr><th>类型</th><th>状态</th><th>开始</th><th>结束</th><th>错误</th></tr>
          <tr v-for="op in sandbox.operations" :key="op.operation_id">
            <td>{{ jobLabel(`sandbox.${op.op_type}`) }}</td>
            <td><StatusBadge :status="op.state" /></td>
            <td class="muted">{{ formatTime(op.started_at, { includeSeconds: true }) }}</td>
            <td class="muted">{{ formatTime(op.finished_at, { includeSeconds: true }) }}</td>
            <td class="muted">{{ op.error }}</td>
          </tr>
        </table>
      </div>
      <p v-else class="muted">无操作记录</p>
    </section>

    <div v-if="panel === 'files' && sandbox" class="card">
      <div class="row"><h3>文件浏览</h3>
        <button v-if="canTransfer" type="button" class="primary" :disabled="filesLoading || !fileCrumbs.length" @click="openTransfer">传输文件</button>
        <span v-if="downloadName" class="muted" role="status">{{ downloadPaused ? '下载已暂停' : '正在下载' }} · {{ downloadName }}</span>
        <button v-if="downloading && !downloadPaused" type="button" @click="pauseDownload">暂停下载</button>
        <button v-if="downloadPaused" type="button" @click="continueDownload">继续下载</button>
        <button v-if="downloading || downloadPaused" type="button" @click="cancelDownload">取消下载</button>
      </div>
      <div v-if="downloadProgress" class="step-download-progress">
        <progress :value="downloadProgress.bytes" :max="downloadProgress.total || 1" aria-label="Guest 下载进度" />
        <span>{{ transferByteLabel(downloadProgress.bytes) }} / {{ transferByteLabel(downloadProgress.total) }}</span>
      </div>
      <dialog ref="transferPanel" class="confirm-dialog" aria-labelledby="guest-transfer-title" @cancel.prevent="!transferRunning && !transferCancelling && transferPanel.close()">
        <form class="dialog-form" @submit.prevent="transfer">
          <h2 id="guest-transfer-title">传输到 Guest</h2>
          <p class="muted">目标目录 {{ filePath }}</p>
          <label for="guest-transfer-mode">来源</label>
          <select id="guest-transfer-mode" v-model="transferMode" :disabled="transferRunning || transferCancelling"><option value="local">本地文件</option><option value="artifact">项目制品</option></select>
          <template v-if="transferMode === 'local'">
            <label for="guest-local-files">本地文件</label>
            <input id="guest-local-files" ref="localUploadInput" type="file" multiple required :disabled="transferRunning || transferCancelling" @change="resetLocalSelection($event.target.files || [])" />
          </template>
          <template v-else>
            <label for="guest-transfer-artifact">制品</label>
            <select id="guest-transfer-artifact" v-model="transferArtifact" :disabled="transferRunning" required>
              <option value="">选择项目制品</option>
              <option v-for="item in transferList" :key="item.id" :value="String(item.id)">{{ item.name }} · #{{ item.id }}</option>
            </select>
          </template>
          <p v-if="transferError" class="inline-error" role="alert">{{ transferError }}</p>
          <p v-if="transferNotice" class="muted" role="status">{{ transferNotice }}</p>
          <div v-if="transferMode === 'local' && transferProgress" class="guest-upload-progress" role="status">
            <strong>{{ transferProgress.index }} / {{ transferProgress.count }} · {{ transferProgress.name }}</strong>
            <span>{{ transferPhases[transferProgress.phase] }}</span>
            <progress v-if="transferProgress.phase === 'verify'" aria-label="等待 Guest 文件校验"></progress>
            <template v-else>
              <progress :value="transferProgress.bytes" :max="transferProgress.total" aria-label="当前文件上传进度"></progress>
              <span class="muted">{{ transferByteLabel(transferProgress.bytes) }} / {{ transferByteLabel(transferProgress.total) }}</span>
            </template>
            <span v-if="transferProgress.resumed" class="muted">从已确认的分片继续。</span>
            <span v-if="transferProgress.replacement" class="muted">旧会话已失效，已开启新的上传。</span>
          </div>
          <p v-else-if="transferRunning" role="status">正在传输并核对 Guest SHA-256。</p>
          <div class="dialog-actions">
            <button type="button" :disabled="transferRunning || transferCancelling" @click="transferPanel.close()">返回</button>
            <button v-if="transferRunning && transferMode === 'artifact'" type="button" @click="transferController.abort()">取消传输</button>
            <button v-if="transferRunning && transferMode === 'local' && !transferCancelling" type="button" @click="transferController.abort()">暂停传输</button>
            <button v-if="transferMode === 'local' && transferSession" type="button" :disabled="transferCancelling" @click="cancelGuestUpload">取消当前上传</button>
            <button class="primary" :disabled="transferRunning || transferCancelling">{{ transferMode === 'local' && transferSession ? '继续传输' : '开始传输' }}</button>
          </div>
        </form>
      </dialog>
      <nav v-if="fileCrumbs.length" class="guest-path" aria-label="Guest 目录路径">
        <ol>
          <li v-for="(crumb, index) in fileCrumbs" :key="crumb.path">
            <span v-if="index === fileCrumbs.length - 1" aria-current="location" :title="crumb.path">{{ crumb.name }}</span>
            <button v-else type="button" class="text-button" :title="crumb.path" @click="loadFiles(crumb.path)">{{ crumb.name }}</button>
          </li>
        </ol>
      </nav>
      <form class="row" @submit.prevent="loadFiles(pathDraft.trim())">
        <input v-model="pathDraft" aria-label="Guest 目录" style="flex: 1; min-width: 180px" placeholder="/home/vvp" required />
        <button :disabled="sandbox.state !== 'RUNNING' || filesLoading">打开目录</button>
        <span class="muted">{{ fileMessage }}</span>
      </form>
      <p v-if="filesLoading" class="muted" role="status">正在读取 Guest 目录…</p>
      <p v-if="fileListError" class="inline-error" role="alert">{{ fileListError }}</p>
      <div style="overflow-x: auto; margin-top: 8px">
        <table>
          <tr><th>名称</th><th>类型</th><th>大小</th><th>修改时间</th><th>权限</th><th>操作</th></tr>
          <tr v-for="entry in files" :key="entry.path">
            <td>{{ entry.name }}</td>
            <td>{{ entry.is_dir ? '目录' : '文件' }}</td>
            <td class="muted" :title="entry.is_dir ? undefined : `${entry.size} 字节`">{{ entry.is_dir ? '-' : transferByteLabel(entry.size) }}</td>
            <td>{{ formatTime(entry.mtime == null ? null : entry.mtime * 1000) }}</td>
            <td class="muted">{{ entry.mode }}</td>
            <td><button v-if="entry.is_dir || entry.size <= 1024 * 1024" @click="openFile(entry)">{{ entry.is_dir ? '进入' : '查看' }}</button>
              <button v-if="!entry.is_dir" class="text-button" :disabled="Boolean(downloadName)" @click="downloadRow(entry)">下载</button></td>
          </tr>
        </table>
        <p v-if="!files.length && !filesLoading && !fileListError" class="muted">{{ fileCrumbs.length ? '当前目录为空。' : '启动沙箱后可浏览 Guest 文件。' }}</p>
      </div>
      <p v-if="editingError" class="inline-error" role="alert">{{ editingError }}</p>
      <div v-if="editing" class="guest-file-editor">
        <p class="muted">{{ editing.path }}</p>
        <textarea v-model="editing.content" aria-label="Guest 文件内容" :readonly="savingFile || !canTransfer" maxlength="1048576"></textarea>
        <div class="row">
          <button v-if="canTransfer" class="primary" :disabled="savingFile" @click="saveFile">{{ savingFile ? '正在保存' : '保存到 Guest' }}</button>
          <button type="button" @click="editing = null; editingError = ''">关闭文件</button>
        </div>
      </div>
    </div>

    <GuestTerminal v-if="sandbox && panel === 'terminal'" :project-id="projectId" :sandbox-id="sandboxId"
      :enabled="sandbox.state === 'RUNNING' && canUseTerminal" />

    <div v-if="panel === 'preview' && sandbox" class="card">
      <h3>端口预览</h3>
      <form v-if="canManage" class="row" @submit.prevent="createPreview">
        <input v-model.number="previewPort" aria-label="Guest 端口" type="number" min="1" max="65535" style="width: 110px" />
        <span class="muted">Guest 端口</span>
        <input v-model.number="previewTtl" aria-label="有效期（秒）" type="number" min="60" max="86400" style="width: 120px" />
        <span class="muted">有效期（秒）</span>
        <button :disabled="previewPending || sandbox.state !== 'RUNNING'">创建预览</button>
      </form>
      <p class="muted">只有运行中的沙箱可创建预览；停止/删除沙箱或撤销预览会立即失效。</p>
      <p class="muted">支持相对资源路径、HTTP 上传和 WebSocket。依赖 Cookie 会话或站点根路径的应用需使用独立授权的访问地址。</p>
      <div style="overflow-x: auto; margin-top: 8px">
        <table>
          <tr><th>ID</th><th>Guest 端口</th><th>协议</th><th>状态</th><th>过期时间</th><th>操作</th></tr>
          <tr v-for="p in sandboxPreviews" :key="p.id">
            <td class="muted">{{ p.id }}</td>
            <td>{{ p.port }}</td>
            <td>HTTP</td>
            <td><StatusBadge :status="p.state" :label="{ ACTIVE: '可访问', REVOKING: '中继待清理', REVOKED: '已撤销', EXPIRED: '已过期' }[p.state]" /></td>
            <td class="muted">{{ formatTime(p.expires_at) }}</td>
            <td>
              <template v-if="previewLink(p)">
                <a :href="previewLink(p)" target="_blank" rel="noopener noreferrer">打开预览</a>
                <button type="button" class="text-button" @click="copyPreview(p)">复制链接</button>
              </template>
              <span v-else-if="p.state === 'ACTIVE'" class="muted">打开链接需在创建时获取</span>
              <button v-if="canManage && p.state === 'ACTIVE'" type="button" class="text-button" @click="revokePreview(p)">撤销</button>
            </td>
          </tr>
        </table>
        <p v-if="!sandboxPreviews.length" class="muted">该沙箱暂无预览会话</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.guest-path { margin-block: var(--space-3); }
.guest-path ol { display: flex; flex-wrap: wrap; align-items: baseline; gap: var(--space-1); margin: 0; padding: 0; list-style: none; }
.guest-path li { min-width: 0; overflow-wrap: anywhere; }
.guest-path li + li::before { content: '/'; margin-inline: var(--space-1); color: var(--muted); }
.guest-path [aria-current='location'] { font-weight: 600; }
.guest-configuration { padding: var(--space-4); }
.offline-log { margin-top: var(--space-3); }
.offline-log summary { padding-block: var(--space-2); cursor: pointer; }
.offline-actions { display: grid; gap: var(--space-3); padding-inline-start: var(--space-5); }
.offline-actions summary > * + * { margin-inline-start: var(--space-2); }
.offline-actions :is(code, pre) { white-space: pre-wrap; overflow-wrap: anywhere; }
.dependency-digest { max-width: 28rem; overflow-wrap: anywhere; }
.guest-upload-progress { display: grid; gap: var(--space-2); min-width: 0; overflow-wrap: anywhere; }
.guest-upload-progress progress { width: 100%; accent-color: var(--brand); }
.step-download-progress { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: var(--space-3); }
.step-download-progress progress { width: 100%; accent-color: var(--brand); }
.guest-file-editor { display: grid; gap: var(--space-3); margin-top: var(--space-4); }
.guest-file-editor p { margin: 0; overflow-wrap: anywhere; }
.guest-file-editor textarea { width: 100%; min-height: 14rem; font-family: ui-monospace, Consolas, monospace; }
</style>

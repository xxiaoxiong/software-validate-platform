<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Copy, ExternalLink, Globe, Pencil, Plus, Radar, RefreshCw, Share2, ShieldCheck, Trash2, X } from '@lucide/vue'
import { api } from '../../api'
import { formatTime } from '../../app/presentation'
import { confirmAction } from '../../app/confirm'
import StatusBadge from '../ui/StatusBadge.vue'
import StatePanel from '../ui/StatePanel.vue'
import DiagnosticId from '../ui/DiagnosticId.vue'
import { formatEndpointLayerSummary } from '../../features/workspace/actions'
import {
  createEndpointShare, listEndpointShares, openEndpointSession,
  patchEndpointConfig, revokeEndpointShare,
} from '../../features/workspace/wsApi'

const props = defineProps({
  projectId: { type: Number, required: true },
  sandboxId: { type: Number, default: null },
  sandboxState: { type: String, default: '' },
  attemptId: { type: Number, default: null },
  canManage: { type: Boolean, default: false },
  compact: { type: Boolean, default: false },
  autoDiscover: { type: Boolean, default: true },
  title: { type: String, default: '应用访问' },
  description: { type: String, default: '每个应用入口对应一个固定访问地址，重复打开、复制或刷新页面均保持不变。' },
  // V4 新增可选 props（默认安全值，向后兼容 SandboxDetail / Deployments 原有传参）
  taskId: { type: Number, default: null },
  projectRole: { type: String, default: '' },
  endpoints: { type: Array, default: null },
  noWeb: { type: Boolean, default: false },
  entryPolicy: { type: String, default: '' },
})

const emit = defineEmits(['updated', 'show-all', 'open-access'])

const localEndpoints = ref([])
const loading = ref(false)
const busy = ref('')
const error = ref('')
const errorRequestId = ref('')
const notice = ref('')
const suggested = ref([])
const discoverDone = ref(false)
const showForm = ref(false)
const expanded = ref(false)
const openLayers = ref({})
const form = ref({ name: '', port: 8080, protocol: 'http', path: '/' })

// 修改入口表单
const editingId = ref(null)
const editForm = ref({ name: '', protocol: 'http', port: 8080, path: '/', expect_status: '', health_path: '' })

// 分享管理状态（明文分享 URL 只保存在 shareCreated 中供当次展示，绝不写入列表缓存）
const shareOpenFor = ref(null)
const shareForm = ref({ ttl_seconds: 3600, label: '', max_uses: '' })
const sharesMap = ref({})
const sharesLoading = ref({})
const shareCreated = ref({})

// 会话签发结果与弹窗拦截兜底链接
const issued = ref({})

let loadRevision = 0
let noticeTimer = null

const isCompact = computed(() => props.compact && !expanded.value)
const sandboxReady = computed(() => (props.sandboxState ? props.sandboxState === 'RUNNING' : true))
const query = computed(() => {
  if (props.sandboxId) return { sandbox_id: props.sandboxId }
  if (props.attemptId) return { attempt_id: props.attemptId }
  return null
})
const isNoWeb = computed(() => props.noWeb || props.entryPolicy === 'none')
const canShare = computed(() => {
  if (!props.canManage) return false
  if (props.projectRole) return ['admin', 'engineer', 'delivery'].includes(props.projectRole)
  return true
})

const rows = computed(() => {
  const rank = ep => (ep.access?.url && ep.access_state !== 'revoked' ? 0 : 2) + (ep.probe_status === 'REACHABLE' ? 0 : 1)
  return localEndpoints.value.slice().sort((a, b) => rank(a) - rank(b) || (a.port || 0) - (b.port || 0) || a.id - b.id)
})
const primary = computed(() => rows.value.find(ep => summaryOf(ep).canOpen) || rows.value[0] || null)
const usesOrigin = computed(() => {
  const row = rows.value.find(item => item.access?.url)
  return (row?.access?.mode || row?.access?.configured_mode) === 'origin'
})

function summaryOf(ep) {
  return formatEndpointLayerSummary(ep, { sandboxState: props.sandboxState, noWeb: isNoWeb.value })
}

function showNotice(message) {
  clearTimeout(noticeTimer)
  notice.value = message
  noticeTimer = setTimeout(() => { notice.value = '' }, 7000)
}

function probeBadge(ep) {
  const s = summaryOf(ep)
  return { status: s.badgeStatus, label: s.statusLabel }
}

function sourceLabel(source) {
  return { declared: '手动声明', compose: '部署配置', discovered: '监听发现' }[source] || source || '手动声明'
}

function endpointHasAccess(ep) {
  return Boolean(ep?.access?.url) || ['active', 'authorized'].includes(ep?.access_state)
}

function accessHint(ep) {
  const s = summaryOf(ep)
  if (s.noWeb) return '非 Web 入口：请以自动检查/命令结果与业务验收为准'
  if (!sandboxReady.value) return '验证环境已停止，启动后可重新签发会话'
  if (s.revoked) return '访问已撤销：固定地址不变，重新签发授权后恢复使用'
  if (s.stableUrl) {
    const exp = ep.access?.session_expires_at || ep.access?.expires_at
    return exp ? `会话有效期至 ${formatTime(exp)}（固定地址长期不变，过期可重新授权）` : '固定访问地址已分配'
  }
  if (ep.access_state === 'expired') return '访问会话已过期，点击签发可恢复'
  return '尚未为本人签发会话，点击「签发/重新授权」或「打开应用」建立会话'
}

function accessStateLabel(ep) {
  const s = summaryOf(ep)
  if (s.noWeb) return '非 Web'
  if (s.revoked) return '已撤销'
  if (ep.access?.authorized) return '本人会话有效'
  if (s.stableUrl) return '固定地址已分配'
  if (ep.access_state === 'expired') return '会话已过期'
  return '未授权'
}

function probeAdvice(ep) {
  const s = summaryOf(ep)
  if (s.noWeb) return ''
  if (s.canOpen && !s.nextStep) return ''
  if (s.nextStep) return s.nextStep
  if (s.probeLabel === '探测通过') return ''
  const labels = {
    NOT_LISTENING: `Guest 内没有进程监听端口 ${ep.port}`,
    LISTEN_LOCAL_ONLY: `服务只监听 127.0.0.1:${ep.port}，外部中继无法连接`,
    UNREACHABLE: `端口 ${ep.port} 已监听，但 HTTP 请求未返回有效响应`,
    GATEWAY_ERROR: `无法通过 SSH 或中继连接端口 ${ep.port}`,
    SANDBOX_NOT_RUNNING: '验证环境已停止',
  }
  return labels[ep?.probe_status] || `端口 ${ep?.port} 尚未通过可达性探测`
}

async function copyText(text, message = '固定访问地址已复制（链接本身不含登录令牌，打开时需登录或有效会话）。') {
  error.value = ''
  try {
    if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(text)
    else {
      const area = document.createElement('textarea')
      area.value = text
      area.style.position = 'fixed'
      area.style.opacity = '0'
      document.body.appendChild(area)
      area.select()
      document.execCommand('copy')
      area.remove()
    }
    showNotice(message)
  } catch {
    error.value = '复制失败，请选中地址框中的链接手动复制。'
  }
}

function openWindow(url, win) {
  if (win && !win.closed) {
    try {
      win.opener = null
      win.location.replace(url)
      return true
    } catch { /* 跨域或窗口已关闭时走兜底 */ }
  }
  const opened = window.open(url, '_blank', 'noopener,noreferrer')
  return Boolean(opened)
}

async function load({ silent = false } = {}) {
  if (Array.isArray(props.endpoints)) {
    localEndpoints.value = props.endpoints
    loading.value = false
    return
  }
  if (!query.value || !props.projectId) return
  const revision = ++loadRevision
  if (!silent) loading.value = true
  try {
    const result = await api.endpoints(props.projectId, query.value)
    if (revision !== loadRevision) return
    localEndpoints.value = Array.isArray(result) ? result : (Array.isArray(result?.items) ? result.items : [])
  } catch (failure) {
    if (revision === loadRevision && !silent) {
      error.value = failure.message
      errorRequestId.value = failure.requestId || ''
    }
  } finally {
    if (revision === loadRevision) loading.value = false
  }
}

async function notifyUpdated() {
  await load({ silent: true })
  emit('updated')
}

/** 打开应用：通过 sessionTicket 签发本人会话 Cookie 后跳转 launch_url（popup 拦截时提供页面内可点链接兜底） */
async function openEndpoint(ep) {
  if (busy.value || !ep) return
  const s = summaryOf(ep)
  if (s.noWeb) {
    error.value = '该任务为无 Web 类型，请以自动检查/命令结果与业务验收为准。'
    return
  }
  if (!sandboxReady.value) {
    error.value = '验证环境未运行，请先启动验证环境后再打开应用。'
    return
  }
  busy.value = 'open-' + ep.id
  error.value = ''
  errorRequestId.value = ''
  let win = null
  try { win = window.open('about:blank', '_blank') } catch { win = null }
  try {
    const ticket = await openEndpointSession(props.projectId, ep.id)
    const target = ticket.launchUrl || ticket.stableUrl
    if (!target) throw new Error('服务端未返回可用的应用访问地址，请在「日志与诊断」查看会话签发记录。')
    const ok = openWindow(target, win)
    issued.value = { ...issued.value, [ep.id]: { ...ticket, popupBlocked: !ok, at: Date.now() } }
    if (ok) {
      showNotice(`已在新标签页为本人建立「${ep.name}」访问会话（HttpOnly Cookie，地址本身不含长期令牌）。`)
    } else {
      showNotice(`浏览器拦截了自动弹窗，请点击下方「点击此处打开应用」继续访问「${ep.name}」。`)
    }
    emit('open-access', { endpoint: ep, ticket })
    await notifyUpdated()
  } catch (failure) {
    if (win) { try { win.close() } catch { /* ignore */ } }
    error.value = failure.message || '打开应用失败'
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

/** 仅签发/重新授权（不强制新开窗口，展示授权链接与到期时间） */
async function authorizeEndpoint(ep) {
  if (busy.value || !ep) return
  busy.value = 'authz-' + ep.id
  error.value = ''
  errorRequestId.value = ''
  try {
    const ticket = await openEndpointSession(props.projectId, ep.id)
    issued.value = { ...issued.value, [ep.id]: { ...ticket, popupBlocked: true, at: Date.now() } }
    showNotice(`已为本人签发「${ep.name}」访问会话${ticket.expiresAt ? `，有效至 ${formatTime(ticket.expiresAt)}` : ''}。`)
    await notifyUpdated()
  } catch (failure) {
    error.value = failure.message || '签发授权失败'
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

async function reprobe(ep) {
  if (busy.value) return
  busy.value = 'probe-' + ep.id
  error.value = ''
  errorRequestId.value = ''
  try {
    const probed = await api.probeEndpoint(props.projectId, ep.id)
    localEndpoints.value = localEndpoints.value.map(row => row.id === probed.id ? { ...row, ...probed } : row)
    showNotice(`已重新探测「${ep.name}」：${probeBadge(probed).label}。`)
    emit('updated')
    await notifyUpdated()
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

async function removeEndpoint(ep) {
  if (busy.value) return
  if (!await confirmAction(`删除应用入口「${ep.name}」（端口 ${ep.port}）？将先撤销访问与分享并释放中继端口。删除/修改入口可能使当前签验进入待复核。`, {
    title: '删除应用入口', confirmLabel: '确认删除',
  })) return
  busy.value = 'delete-' + ep.id
  error.value = ''
  try {
    await api.deleteEndpoint(props.projectId, ep.id)
    localEndpoints.value = localEndpoints.value.filter(row => row.id !== ep.id)
    showNotice(`已删除应用入口「${ep.name}」。`)
    emit('updated')
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

async function revoke(ep) {
  if (busy.value || !await confirmAction(`撤销「${ep.name}」访问后，该入口所有已建立的会话与分享授权立即失效，已建立的 WS/SSE 连接将在数秒内断开；固定访问地址不变，之后可重新授权。确认撤销？`, {
    title: '撤销应用访问', confirmLabel: '确认撤销',
  })) return
  busy.value = 'revoke-' + ep.id
  error.value = ''
  errorRequestId.value = ''
  try {
    await api.revokeEndpointAccess(props.projectId, ep.id)
    delete issued.value[ep.id]
    showNotice(`已撤销「${ep.name}」的访问授权，所有关联会话已失效。`)
    await notifyUpdated()
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

// --- 修改入口（B12） -------------------------------------------------------
function toggleEdit(ep) {
  if (editingId.value === ep.id) { editingId.value = null; return }
  editingId.value = ep.id
  editForm.value = {
    name: ep.name || '', protocol: ep.protocol || 'http', port: ep.port || 8080, path: ep.path || '/',
    expect_status: Array.isArray(ep.expect_status) ? ep.expect_status.join(',') : '',
    health_path: ep.health_path || '',
  }
}

async function saveEdit(ep) {
  if (busy.value) return
  busy.value = 'edit-' + ep.id
  error.value = ''
  errorRequestId.value = ''
  try {
    const body = {
      name: editForm.value.name.trim() || `应用 ${editForm.value.port}`,
      protocol: editForm.value.protocol || 'http',
      port: Number(editForm.value.port),
      path: editForm.value.path.trim() || '/',
      health_path: editForm.value.health_path.trim(),
    }
    const codes = editForm.value.expect_status.split(',').map(s => Number(s.trim())).filter(n => Number.isInteger(n) && n >= 100 && n <= 599)
    if (codes.length) body.expect_status = codes
    const updated = await api.patchEndpointConfig(props.projectId, ep.id, body)
    if (updated && updated.id) localEndpoints.value = localEndpoints.value.map(row => row.id === updated.id ? { ...row, ...updated } : row)
    editingId.value = null
    showNotice(`已更新「${ep.name}」入口配置；若已签验，入口配置变更会使当前签验进入「待复核」。`)
    await notifyUpdated()
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

// --- 分享管理（B12/D17） ---------------------------------------------------
async function loadShares(ep) {
  sharesLoading.value = { ...sharesLoading.value, [ep.id]: true }
  try {
    const list = await listEndpointShares(props.projectId, ep.id)
    sharesMap.value = { ...sharesMap.value, [ep.id]: list.filter(item => !item.revoked) }
  } catch (failure) {
    // 后端尚未上线分享接口时不阻塞其它入口操作
    sharesMap.value = { ...sharesMap.value, [ep.id]: [] }
    if (failure.status !== 404) {
      error.value = `读取分享列表失败：${failure.message}`
      errorRequestId.value = failure.requestId || ''
    }
  } finally {
    sharesLoading.value = { ...sharesLoading.value, [ep.id]: false }
  }
}

async function toggleShare(ep) {
  if (shareOpenFor.value === ep.id) { shareOpenFor.value = null; return }
  shareOpenFor.value = ep.id
  await loadShares(ep)
}

async function submitShare(ep) {
  if (busy.value || !canShare.value) return
  busy.value = 'share-create-' + ep.id
  error.value = ''
  errorRequestId.value = ''
  try {
    const body = { ttl_seconds: Number(shareForm.value.ttl_seconds) || 3600, label: shareForm.value.label.trim() }
    const maxUses = Number(shareForm.value.max_uses)
    if (Number.isInteger(maxUses) && maxUses > 0) body.max_uses = maxUses
    const created = await createEndpointShare(props.projectId, ep.id, body)
    shareCreated.value = { ...shareCreated.value, [ep.id]: created }
    showNotice('已创建分享链接。明文完整链接仅在下方显示这一次，请立即复制并通过安全渠道转交。')
    await loadShares(ep)
  } catch (failure) {
    error.value = `创建分享失败：${failure.message}`
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

async function revokeShare(ep, share) {
  if (busy.value) return
  if (!await confirmAction(`撤销分享「${share.label || share.id}」？该分享链接及由它建立的会话将立即失效。`, {
    title: '撤销分享授权', confirmLabel: '确认撤销分享',
  })) return
  busy.value = 'share-revoke-' + share.id
  error.value = ''
  errorRequestId.value = ''
  try {
    await revokeEndpointShare(props.projectId, ep.id, share.id)
    showNotice('已撤销指定分享授权。')
    await loadShares(ep)
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

function shareRemaining(share) {
  if (!share.expires_at) return '未标明到期时间'
  const left = new Date(share.expires_at).getTime() - Date.now()
  if (!Number.isFinite(left)) return formatTime(share.expires_at)
  if (left <= 0) return '已过期'
  const mins = Math.ceil(left / 60000)
  if (mins < 60) return `剩余 ${mins} 分钟（至 ${formatTime(share.expires_at)}）`
  const hours = Math.floor(mins / 60)
  return `剩余 ${hours} 小时 ${mins % 60} 分（至 ${formatTime(share.expires_at)}）`
}

// --- 发现与添加端口（保留原有能力） -----------------------------------------
async function discover({ silent = false } = {}) {
  if (!props.canManage || busy.value || !sandboxReady.value || (!props.sandboxId && !props.attemptId)) return
  busy.value = 'discover'
  if (!silent) error.value = ''
  try {
    const params = props.sandboxId ? { sandbox_id: props.sandboxId } : { attempt_id: props.attemptId }
    const result = await api.suggestEndpoints(props.projectId, params)
    const existingPorts = new Set(localEndpoints.value.map(item => item.port))
    suggested.value = (result.candidates || []).filter(row => !existingPorts.has(row.port))
    if (!silent) showNotice(suggested.value.length ? `检测到 ${suggested.value.length} 个尚未添加的监听端口。` : '未发现新的业务监听端口，请确认应用已启动。')
  } catch (failure) {
    if (!silent) error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function adoptSuggested(row) {
  if (busy.value) return
  busy.value = 'adopt-' + row.port
  error.value = ''
  errorRequestId.value = ''
  try {
    const ep = await api.declareEndpoint(props.projectId, {
      sandbox_id: props.sandboxId || undefined,
      attempt_id: props.attemptId || undefined,
      name: row.name && !row.name.startsWith('监听端口') ? row.name : `应用 ${row.port}`,
      port: row.port, protocol: row.protocol || 'http', path: '/',
    })
    suggested.value = suggested.value.filter(item => item.port !== row.port)
    showNotice(`已添加端口 ${row.port} 为应用入口。`)
    await notifyUpdated()
    await openEndpoint(ep)
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

async function saveForm(openAfter = true) {
  if (busy.value) return
  const port = Number(form.value.port)
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    error.value = '请输入 1 至 65535 之间的应用端口。'
    return
  }
  busy.value = 'save-form'
  error.value = ''
  errorRequestId.value = ''
  try {
    const ep = await api.declareEndpoint(props.projectId, {
      sandbox_id: props.sandboxId || undefined,
      attempt_id: props.attemptId || undefined,
      name: form.value.name.trim() || `应用 ${port}`,
      port, protocol: form.value.protocol || 'http', path: form.value.path.trim() || '/',
    })
    form.value = { name: '', port: 8080, protocol: 'http', path: '/' }
    showForm.value = false
    await notifyUpdated()
    if (openAfter) await openEndpoint(ep)
    else showNotice(`已保存应用入口「${ep.name}」，可点击「重新探测」确认分层健康状态。`)
  } catch (failure) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    busy.value = ''
  }
}

function manageAll() {
  expanded.value = true
  emit('show-all')
}

async function maybeAutoDiscover() {
  await load()
  if (!isNoWeb.value && !discoverDone.value && props.autoDiscover && props.canManage && sandboxReady.value && !localEndpoints.value.length) {
    discoverDone.value = true
    await discover({ silent: true })
  }
}

watch(() => props.endpoints, value => {
  if (Array.isArray(value)) localEndpoints.value = value
}, { immediate: true })

watch(() => [props.projectId, props.sandboxId, props.attemptId], () => {
  localEndpoints.value = []
  suggested.value = []
  discoverDone.value = false
  issued.value = {}
  shareCreated.value = {}
  void maybeAutoDiscover()
})
watch(() => props.sandboxState, (state, prev) => {
  if (state === 'RUNNING' && prev && prev !== 'RUNNING' && !localEndpoints.value.length) void maybeAutoDiscover()
})

onMounted(maybeAutoDiscover)
onBeforeUnmount(() => clearTimeout(noticeTimer))
</script>

<template>
  <div class="app-access ws-access-v4" :class="{ 'is-compact': isCompact }">
    <div v-if="!isCompact" class="app-access-head">
      <div class="app-access-title">
        <h3>{{ title }}</h3>
        <p class="muted">{{ description }}</p>
      </div>
      <div v-if="canManage && !isNoWeb" class="app-access-tools">
        <button type="button" :disabled="Boolean(busy) || !sandboxReady" @click="discover()">
          <Radar :size="15" />{{ busy === 'discover' ? '正在发现…' : '发现监听端口' }}
        </button>
        <button type="button" class="primary-soft" :disabled="Boolean(busy)" @click="showForm = !showForm">
          <Plus :size="15" />添加应用入口
        </button>
      </div>
    </div>

    <div v-if="error" class="inline-error access-err" role="alert">
      <span>{{ error }}</span>
      <DiagnosticId v-if="errorRequestId" :request-id="errorRequestId" />
      <button type="button" class="text-button error-close" aria-label="关闭提示" @click="error = ''"><X :size="14" /></button>
    </div>
    <p v-if="notice" class="notice-bar" role="status">{{ notice }}</p>

    <!-- 非 Web 任务明确提示，绝不声称浏览器已可直接打开 -->
    <div v-if="isNoWeb" class="no-web-box" role="note" data-testid="non-web-notice">
      <strong>当前任务未声明 Web 应用入口（非 Web 类型请以自动检查/命令结果与业务验收为准）</strong>
      <p class="muted">入口策略为 none 或非 Web 类型，无需暴露浏览器入口；请在「安装与检查日志」「终端」核对命令与服务状态，并在「验收」完成业务结论。</p>
    </div>

    <!-- 紧凑横幅 -->
    <div v-else-if="isCompact" class="access-banner">
      <div class="access-banner-icon"><Globe :size="20" aria-hidden="true" /></div>
      <div class="access-banner-main">
        <template v-if="primary">
          <div class="access-banner-title">
            <strong>{{ primary.name }}</strong>
            <StatusBadge v-bind="probeBadge(primary)" />
            <span class="port-chip mono">{{ primary.protocol || 'http' }}:{{ primary.port }}</span>
          </div>
          <div v-if="summaryOf(primary).stableUrl && !summaryOf(primary).revoked" class="access-url-box">
            <code class="access-url-code mono">{{ summaryOf(primary).stableUrl }}</code>
            <button v-if="summaryOf(primary).canOpen" type="button" class="primary" :disabled="Boolean(busy)" @click="openEndpoint(primary)">
              <ExternalLink :size="15" />{{ busy === 'open-' + primary.id ? '正在打开…' : '打开应用' }}
            </button>
            <button type="button" :disabled="Boolean(busy)" @click="authorizeEndpoint(primary)"><ShieldCheck :size="15" />签发/重新授权</button>
            <button type="button" @click="copyText(summaryOf(primary).stableUrl)"><Copy :size="15" />复制地址</button>
          </div>
          <p class="access-copy-hint">复制固定访问地址（链接本身不含登录令牌，打开时需登录或有效会话）</p>
          <p v-if="!summaryOf(primary).canOpen || probeAdvice(primary)" class="banner-hint">
            {{ probeAdvice(primary) || accessHint(primary) }}
          </p>
          <p v-if="issued[primary.id]?.popupBlocked" class="issued-fallback" role="status">
            新窗口被拦截或未自动打开？<a class="link-button" :href="issued[primary.id].launchUrl" target="_blank" rel="noopener noreferrer">点击此处打开应用</a>
          </p>
        </template>
        <template v-else>
          <div class="access-banner-title"><strong>应用预览入口</strong><span class="muted">{{ loading ? '正在读取…' : '尚未声明应用入口' }}</span></div>
          <div v-if="canManage && sandboxReady" class="access-banner-empty">
            <span class="muted">尚未声明应用入口，可在上方添加端口</span>
            <button type="button" class="primary" :disabled="Boolean(busy)" @click="discover()"><Radar :size="15" />发现应用端口</button>
            <button type="button" @click="showForm = true"><Plus :size="15" />手动添加</button>
          </div>
          <p v-else class="muted banner-hint">{{ sandboxReady ? '尚未声明应用入口，可在上方添加端口（需交付及以上权限）。' : '环境运行后可添加或探测应用入口。' }}</p>
        </template>
      </div>
      <button v-if="primary && (canManage || rows.length > 1)" type="button" class="text-button banner-manage" @click="manageAll">
        管理入口
      </button>
    </div>

    <!-- 完整入口卡片 -->
    <template v-else>
      <StatePanel v-if="loading && !rows.length" kind="loading" title="正在读取应用入口" />
      <div v-else-if="rows.length" class="endpoint-grid">
        <article v-for="ep in rows" :key="ep.id" class="endpoint-card" :data-ready="summaryOf(ep).canOpen">
          <div class="ep-card-head">
            <div class="ep-title-wrap">
              <Globe :size="17" aria-hidden="true" class="ep-icon" />
              <h4>{{ ep.name }}</h4>
              <code class="port-chip">{{ (ep.protocol || 'http').toUpperCase() }} · {{ ep.port }}</code>
              <span v-if="ep.required === false" class="muted small-tag">可选入口</span>
            </div>
            <StatusBadge v-bind="probeBadge(ep)" />
          </div>

          <div class="ep-layer-pills" :aria-label="'入口 ' + ep.name + ' 分层探测状态'">
            <span v-for="layer in summaryOf(ep).layers" :key="layer.key" class="layer-pill" :data-tone="layer.tone" :title="layer.detail">
              {{ layer.label }} <b>{{ layer.text }}</b>
            </span>
            <span v-if="!summaryOf(ep).layers.length" class="muted">暂无分层探测记录（点击「重新探测」获取真实分层状态）</span>
          </div>

          <!-- 稳定非秘密 URL -->
          <template v-if="summaryOf(ep).stableUrl && !summaryOf(ep).revoked">
            <div class="ep-field-caption">固定访问地址（稳定非秘密 URL，不含登录令牌）</div>
            <code class="stable-url-code mono">{{ summaryOf(ep).stableUrl }}</code>
            <div class="access-url-row">
              <button v-if="summaryOf(ep).canOpen" type="button" class="primary" :disabled="Boolean(busy)" @click="openEndpoint(ep)">
                <ExternalLink :size="15" />{{ busy === 'open-' + ep.id ? '正在签发会话…' : '打开应用' }}
              </button>
              <button v-else type="button" :disabled="Boolean(busy) || !sandboxReady" @click="authorizeEndpoint(ep)">
                <ShieldCheck :size="15" />{{ busy === 'authz-' + ep.id ? '签发中…' : '签发/重新授权' }}
              </button>
              <button type="button" :disabled="Boolean(busy)" title="签发本人会话并打开应用" @click="openEndpoint(ep)">
                <ExternalLink :size="14" />签发并打开
              </button>
              <button type="button" @click="copyText(summaryOf(ep).stableUrl)"><Copy :size="15" />复制地址</button>
            </div>
            <p class="muted ep-expiry">复制固定访问地址（链接本身不含登录令牌，打开时需登录或有效会话）</p>
          </template>
          <div v-else class="ep-url-empty">
            <div>
              <strong>{{ accessHint(ep) }}</strong>
              <p class="muted">{{ summaryOf(ep).canOpen ? '点击「打开应用」即可为本人建立会话。' : '入口尚未通过健康探测，请按下方建议修复后重新探测。' }}</p>
            </div>
            <button v-if="sandboxReady && summaryOf(ep).canOpen" type="button" class="primary" :disabled="Boolean(busy)" @click="openEndpoint(ep)">
              <ExternalLink :size="15" />打开应用
            </button>
            <button v-else-if="sandboxReady" type="button" :disabled="Boolean(busy)" @click="authorizeEndpoint(ep)">
              <ShieldCheck :size="15" />签发/重新授权
            </button>
          </div>

          <p v-if="issued[ep.id]" class="issued-box" role="status">
            <span>最近签发：{{ formatTime(issued[ep.id].at) }}<template v-if="issued[ep.id].expiresAt"> · 会话有效至 {{ formatTime(issued[ep.id].expiresAt) }}</template></span>
            <a class="link-button" :href="issued[ep.id].launchUrl" target="_blank" rel="noopener noreferrer">点击此处打开应用（新标签）</a>
            <span v-for="(w, wi) in issued[ep.id].warnings" :key="wi" class="warn-text">提示：{{ w }}</span>
          </p>

          <dl class="ep-meta">
            <div><dt>路径</dt><dd class="mono">{{ ep.path || '/' }}</dd></div>
            <div><dt>Guest 监听</dt><dd class="mono">{{ ep.guest_host || '127.0.0.1' }}:{{ ep.port }}</dd></div>
            <div><dt>来源</dt><dd>{{ sourceLabel(ep.source) }}</dd></div>
            <div><dt>授权态</dt><dd>{{ accessStateLabel(ep) }}</dd></div>
            <div><dt>最后探测</dt><dd>{{ formatTime(ep.last_probe_at || ep.probe_detail?.checked_at) }}</dd></div>
            <div v-if="ep.probe_detail?.duration_ms != null"><dt>探测耗时</dt><dd>{{ ep.probe_detail.duration_ms }} ms</dd></div>
            <template v-if="ep.access?.session_expires_at || ep.access?.expires_at">
              <div><dt>会话有效期</dt><dd>{{ formatTime(ep.access.session_expires_at || ep.access.expires_at) }}</dd></div>
            </template>
          </dl>

          <p v-if="probeAdvice(ep)" class="ep-alert" :data-tone="summaryOf(ep).tone === 'bad' ? 'bad' : 'warn'">
            {{ probeAdvice(ep) }}
            <span v-if="summaryOf(ep).failedLayers.length">（未通过层：{{ summaryOf(ep).failedLayers.join('、') }}）</span>
          </p>
          <p v-else-if="ep.probe_detail?.access_error" class="ep-alert" data-tone="warn">中继准备提示：{{ ep.probe_detail.access_error }}</p>

          <div class="ep-footer">
            <div class="ep-footer-group">
              <button type="button" :disabled="!sandboxReady || Boolean(busy)" @click="reprobe(ep)">
                <RefreshCw :size="14" />{{ busy === 'probe-' + ep.id ? '探测中…' : '重新探测' }}
              </button>
              <button type="button" class="text-button" :aria-expanded="Boolean(openLayers[ep.id])"
                @click="openLayers = { ...openLayers, [ep.id]: !openLayers[ep.id] }">
                {{ openLayers[ep.id] ? '收起探测详情' : '探测详情' }}
              </button>
              <button v-if="canShare" type="button" class="text-button" :aria-expanded="shareOpenFor === ep.id" @click="toggleShare(ep)">
                <Share2 :size="14" />分享授权链接
              </button>
            </div>
            <div class="ep-footer-group">
              <button v-if="canManage" type="button" class="text-button" :disabled="Boolean(busy)" @click="toggleEdit(ep)">
                <Pencil :size="14" />修改入口
              </button>
              <button v-if="canManage && (endpointHasAccess(ep) || summaryOf(ep).stableUrl)" type="button" class="danger-outline" :disabled="Boolean(busy)" @click="revoke(ep)">
                {{ busy === 'revoke-' + ep.id ? '撤销中…' : '撤销访问' }}
              </button>
              <button v-if="canManage" type="button" class="text-button danger-text" :disabled="Boolean(busy)" aria-label="删除入口" @click="removeEndpoint(ep)">
                <Trash2 :size="14" />
              </button>
            </div>
          </div>

          <!-- 修改入口表单 -->
          <form v-if="editingId === ep.id" class="inline-edit-box" @submit.prevent="saveEdit(ep)">
            <strong>修改入口配置（端口 {{ ep.port }}）</strong>
            <p class="muted small-line">变更入口配置会递增入口版本，已签验的部署将进入「待复核」需复检确认。</p>
            <div class="edit-grid">
              <label>入口名称<input v-model="editForm.name" maxlength="80" required /></label>
              <label>协议<select v-model="editForm.protocol"><option value="http">HTTP</option><option value="https">HTTPS</option></select></label>
              <label>端口<input v-model.number="editForm.port" type="number" min="1" max="65535" required /></label>
              <label>路径<input v-model="editForm.path" maxlength="256" required /></label>
              <label>期望状态码（逗号分隔，默认 200–299）<input v-model="editForm.expect_status" placeholder="如：200,204,302" /></label>
              <label>健康检查路径（可选）<input v-model="editForm.health_path" maxlength="256" placeholder="如：/healthz" /></label>
            </div>
            <div class="ep-footer-group">
              <button type="submit" class="primary" :disabled="Boolean(busy)">{{ busy === 'edit-' + ep.id ? '保存中…' : '保存修改' }}</button>
              <button type="button" @click="editingId = null">取消</button>
            </div>
          </form>

          <!-- 分享授权管理 -->
          <section v-if="shareOpenFor === ep.id && canShare" class="share-box" aria-label="分享授权管理">
            <strong>分享授权链接（供外部/其他同事限时访问）</strong>
            <p class="muted small-line">固定地址本身不含令牌；分享链接携带限时、可撤销的临时凭据，请仅发给指定人员。会话 Cookie 为 HttpOnly，跨用户需分别授权。</p>
            <form class="share-form" @submit.prevent="submitShare(ep)">
              <label>有效期
                <select v-model.number="shareForm.ttl_seconds">
                  <option :value="900">15 分钟</option>
                  <option :value="3600">1 小时</option>
                  <option :value="86400">24 小时</option>
                </select>
              </label>
              <label>备注（谁使用/用途）<input v-model.trim="shareForm.label" maxlength="120" placeholder="例如：客户方验收工程师" /></label>
              <label>最大次数（可选）<input v-model="shareForm.max_uses" type="number" min="1" max="1000" placeholder="不限" /></label>
              <button type="submit" class="primary" :disabled="Boolean(busy)">{{ busy === 'share-create-' + ep.id ? '创建中…' : '创建分享链接' }}</button>
            </form>

            <div v-if="shareCreated[ep.id]?.url" class="share-created-box" role="alert">
              <strong>请立即复制：此完整分享链接仅在创建成功时显示这一次</strong>
              <div class="share-url-row">
                <code class="mono">{{ shareCreated[ep.id].url }}</code>
                <button type="button" class="primary-soft" @click="copyText(shareCreated[ep.id].url, '分享链接已复制（含限时凭据，请仅通过安全渠道发送给指定人员）。')"><Copy :size="14" />复制分享链接</button>
              </div>
              <p class="warn-text">安全提醒：该链接含临时访问凭据，不要发布到公开群、工单或邮件列表；可随时在下方「撤销分享」使其立即失效。</p>
            </div>

            <StatePanel v-if="sharesLoading[ep.id]" kind="loading" title="正在读取分享列表" />
            <ul v-else-if="(sharesMap[ep.id] || []).length" class="share-list">
              <li v-for="s in sharesMap[ep.id]" :key="s.id">
                <div>
                  <strong>{{ s.label || '未命名分享' }}</strong>
                  <span class="muted small-line"> · {{ shareRemaining(s) }} · 已用 {{ s.used_count ?? s.use_count ?? 0 }}<template v-if="s.max_uses"> / {{ s.max_uses }}</template> 次</span>
                </div>
                <button type="button" class="danger-outline" :disabled="Boolean(busy)" @click="revokeShare(ep, s)">撤销分享</button>
              </li>
            </ul>
            <p v-else class="muted small-line">当前没有有效中的分享链接（列表不显示明文令牌）。</p>
          </section>

          <div v-if="openLayers[ep.id]" class="probe-layers data-table">
            <table>
              <thead><tr><th>探测层级</th><th>结果</th><th>说明</th></tr></thead>
              <tbody>
                <tr v-for="layer in summaryOf(ep).layers" :key="layer.key">
                  <td class="nowrap">{{ layer.label }}</td>
                  <td><StatusBadge :status="layer.status" :label="layer.text" /></td>
                  <td class="muted">{{ layer.detail }}</td>
                </tr>
              </tbody>
            </table>
            <p v-if="ep.probe_detail?.checked_at" class="muted probe-time">探测时间 {{ formatTime(ep.probe_detail.checked_at) }}</p>
          </div>
        </article>
      </div>
      <StatePanel v-else title="尚未声明应用入口"
        :detail="sandboxReady ? '尚未声明应用入口，可在上方添加端口。也可自动发现 Guest 当前监听的端口。' : '验证环境运行后可发现并开启应用入口。'">
        <div v-if="canManage" class="action-group">
          <button v-if="sandboxReady" type="button" class="primary" :disabled="Boolean(busy)" @click="discover()"><Radar :size="15" />自动发现端口</button>
          <button type="button" @click="showForm = true"><Plus :size="15" />手动添加端口</button>
        </div>
      </StatePanel>
    </template>

    <div v-if="suggested.length && !isNoWeb" class="suggest-box">
      <div class="suggest-head">
        <strong>Guest 当前监听到的其他端口</strong>
        <span class="muted">选择后添加为应用入口并签发会话打开。</span>
      </div>
      <ul class="suggest-items">
        <li v-for="row in suggested" :key="row.port" class="suggest-item">
          <div class="suggest-info">
            <code class="port-chip">:{{ row.port }}</code>
            <span class="muted">{{ row.address || '0.0.0.0' }}<template v-if="row.process"> · {{ row.process }}</template></span>
          </div>
          <button v-if="canManage" type="button" :disabled="Boolean(busy)" @click="adoptSuggested(row)">
            {{ busy === 'adopt-' + row.port ? '正在开启…' : '设为入口并打开' }}
          </button>
        </li>
      </ul>
    </div>

    <form v-if="showForm && canManage && !isNoWeb" class="endpoint-form-box" @submit.prevent="saveForm(true)">
      <div class="suggest-head">
        <strong>添加应用入口</strong>
        <button type="button" class="text-button" aria-label="关闭添加表单" @click="showForm = false"><X :size="15" /></button>
      </div>
      <div class="endpoint-form-grid">
        <div class="field">
          <label for="app-ep-name">入口名称</label>
          <input id="app-ep-name" v-model.trim="form.name" maxlength="80" placeholder="例如：Web 控制台" />
        </div>
        <div class="field">
          <label for="app-ep-port">应用端口</label>
          <input id="app-ep-port" v-model.number="form.port" type="number" min="1" max="65535" required />
        </div>
        <div class="field">
          <label for="app-ep-proto">协议</label>
          <select id="app-ep-proto" v-model="form.protocol"><option value="http">HTTP</option><option value="https">HTTPS</option></select>
        </div>
        <div class="field">
          <label for="app-ep-path">访问路径</label>
          <input id="app-ep-path" v-model.trim="form.path" maxlength="256" placeholder="/" />
        </div>
      </div>
      <div class="ep-footer-group form-actions">
        <button type="submit" class="primary" :disabled="Boolean(busy)">{{ busy === 'save-form' ? '正在处理…' : '保存并打开应用' }}</button>
        <button type="button" :disabled="Boolean(busy)" @click="saveForm(false)">仅保存入口</button>
        <button type="button" class="text-button" @click="showForm = false">取消</button>
      </div>
    </form>

    <p v-if="!isCompact && !isNoWeb && rows.length" class="muted access-note">
      <template v-if="usesOrigin">当前使用独立站点域访问：稳定地址不含令牌，会话 Cookie 为 HttpOnly 且不传入平台账号凭据。</template>
      <template v-else>当前未配置独立应用访问域，回退为受限路径预览（开启会话时后端会返回安全提示）。</template>
      <template v-if="taskId"> 当前任务 #{{ taskId }}。</template>
    </p>
  </div>
</template>

<style scoped>
.app-access { display: grid; gap: var(--space-3); min-width: 0; margin-bottom: var(--space-4); }
.app-access.is-compact { margin-bottom: 0; }
.app-access-head { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--space-3) var(--space-4); flex-wrap: wrap; }
.app-access-title { min-width: 0; }
.app-access-title h3 { margin: 0 0 4px; font-size: 16px; }
.app-access-title p { margin: 0; font-size: 12px; }
.app-access-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }

.access-banner {
  display: flex; align-items: center; gap: var(--space-4); padding: var(--space-4) var(--space-5);
  border: 1px solid var(--brand-line); border-left: 4px solid var(--brand); border-radius: var(--r);
  background: linear-gradient(135deg, var(--brand-tint) 0%, var(--panel) 65%); box-shadow: var(--shadow-card); min-width: 0;
}
.access-banner-icon { flex: none; width: 42px; height: 42px; border-radius: 10px; display: grid; place-items: center; background: var(--brand-soft); color: var(--brand-text); }
.access-banner-main { flex: 1; min-width: 0; display: grid; gap: 8px; }
.access-banner-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; min-width: 0; }
.access-banner-title strong { font-size: 14px; }
.banner-manage { flex: none; align-self: flex-start; }
.banner-hint { margin: 0; font-size: 12px; color: var(--muted); }
.access-banner-empty { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px; font-size: 13px; }

.access-url-box { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.access-url-code {
  flex: 1 1 240px; min-width: 0; padding: 8px 10px; background: var(--panel); border: 1px solid var(--brand-line);
  border-radius: var(--r-sm); overflow-x: auto; white-space: nowrap; font-size: 12.5px;
}
.access-copy-hint { margin: 0; font-size: 11.5px; color: var(--muted); }
.access-url-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }

.endpoint-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(480px, 100%), 1fr)); gap: var(--space-4); }
.endpoint-card {
  display: grid; gap: 10px; align-content: start; min-width: 0; padding: var(--space-4);
  border: 1px solid var(--line); border-radius: var(--r); background: var(--panel); box-shadow: var(--shadow-card);
}
.endpoint-card[data-ready="true"] { border-color: var(--brand-line-strong); }
.ep-card-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.ep-title-wrap { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.ep-title-wrap h4 { margin: 0; font-size: 15px; overflow-wrap: break-word; }
.ep-icon { color: var(--brand-text); flex: none; }
.port-chip {
  display: inline-flex; align-items: center; font-size: 12px; font-weight: 600; padding: 2px 8px;
  border-radius: 6px; background: var(--panel-muted); color: var(--muted); border: 1px solid var(--line); white-space: nowrap;
}
.small-tag { font-size: 11px; }
.ep-field-caption { font-size: 12px; color: var(--muted); font-weight: 600; }

.ep-layer-pills { display: flex; flex-wrap: wrap; gap: 6px; font-size: 11.5px; }
.layer-pill { display: inline-flex; gap: 4px; align-items: center; padding: 2px 7px; border-radius: 5px; background: var(--panel-muted); border: 1px solid var(--line); }
.layer-pill[data-tone="good"] { background: var(--pass-soft); color: var(--pass); border-color: var(--pass-line); }
.layer-pill[data-tone="bad"] { background: var(--fail-soft); color: var(--fail); border-color: var(--fail-line); }
.layer-pill[data-tone="warn"] { background: var(--warn-soft); color: var(--warn); border-color: var(--warn-line); }

.stable-url-code { display: block; padding: 8px 10px; background: var(--panel-muted); border: 1px solid var(--line); border-radius: var(--r-sm); overflow-x: auto; font-size: 12.5px; }
.ep-url-empty {
  display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
  padding: 12px 14px; border: 1px dashed var(--control-line); border-radius: var(--r-sm); background: var(--panel-muted);
}
.ep-url-empty strong { font-size: 13px; }
.ep-url-empty p { margin: 4px 0 0; font-size: 12px; }
.ep-meta { margin: 2px 0 0; display: flex; flex-wrap: wrap; gap: 6px 18px; font-size: 12px; }
.ep-meta > div { display: flex; align-items: center; gap: 6px; min-width: 0; }
.ep-meta dt { color: var(--muted); }
.ep-meta dd { margin: 0; color: var(--text); font-weight: 550; overflow-wrap: break-word; }
.ep-expiry { margin: -4px 0 0; font-size: 11.5px; }
.ep-alert { margin: 0; padding: 10px 12px; border-radius: var(--r-sm); font-size: 12px; line-height: 1.55; overflow-wrap: break-word; }
.ep-alert[data-tone="bad"] { background: var(--fail-soft); color: var(--fail); }
.ep-alert[data-tone="warn"] { background: var(--warn-soft); color: var(--warn); }
.issued-box { margin: 0; padding: 8px 10px; border-radius: var(--r-sm); background: var(--brand-soft); display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; font-size: 12px; }
.issued-fallback { margin: 0; font-size: 12px; }
.warn-text { color: var(--warn); }

.ep-footer { display: flex; justify-content: space-between; align-items: center; gap: 8px 12px; flex-wrap: wrap; padding-top: 10px; border-top: 1px solid var(--line); }
.ep-footer-group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.probe-layers { margin-top: 4px; border: 1px solid var(--line); border-radius: var(--r-sm); overflow-x: auto; }
.probe-layers table { width: 100%; border-collapse: collapse; font-size: 12px; }
.probe-layers th, .probe-layers td { padding: 7px 10px; border-bottom: 1px solid var(--line); text-align: left; }
.probe-time { padding: 8px 12px; margin: 0; font-size: 12px; border-top: 1px solid var(--line); }

.inline-edit-box, .share-box { border: 1px solid var(--brand-line); border-radius: var(--r-sm); padding: 12px; background: var(--panel-muted); display: grid; gap: 8px; }
.edit-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr)); gap: 8px; font-size: 12px; }
.edit-grid label, .share-form label { display: grid; gap: 4px; font-size: 12px; color: var(--muted); }
.small-line { font-size: 12px; }
.share-form { display: grid; grid-template-columns: minmax(100px, .6fr) minmax(140px, 1.4fr) minmax(100px, .6fr) auto; gap: 8px; align-items: end; }
.share-created-box { border: 1px solid var(--warn-line); background: var(--warn-soft); border-radius: var(--r-sm); padding: 10px; display: grid; gap: 8px; font-size: 12px; }
.share-created-box p { margin: 0; }
.share-url-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.share-url-row code { flex: 1 1 220px; min-width: 0; overflow-wrap: anywhere; background: var(--panel); border: 1px solid var(--line); color: var(--text); padding: 6px 8px; border-radius: 4px; }
.share-list { list-style: none; padding: 0; margin: 0; display: grid; gap: 6px; }
.share-list li { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 6px 8px; background: var(--panel); border: 1px solid var(--line); border-radius: 5px; flex-wrap: wrap; font-size: 12px; }

.no-web-box { padding: 14px 16px; border: 1px solid var(--line); border-left: 4px solid var(--muted); border-radius: var(--r); background: var(--panel-muted); display: grid; gap: 6px; }
.no-web-box p { margin: 0; font-size: 12.5px; }

.suggest-box { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-4); background: var(--panel-muted); display: grid; gap: 10px; }
.suggest-head { display: flex; justify-content: space-between; align-items: center; gap: 8px 16px; flex-wrap: wrap; font-size: 13px; }
.suggest-items { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.suggest-item { display: flex; justify-content: space-between; align-items: center; gap: 10px 16px; flex-wrap: wrap; padding: 8px 10px; background: var(--panel); border: 1px solid var(--line); border-radius: var(--r-sm); }
.suggest-info { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 12px; min-width: 0; overflow-wrap: break-word; }

.endpoint-form-box { border: 1px solid var(--brand-line); border-radius: var(--r); padding: var(--space-4); background: var(--panel-muted); display: grid; gap: var(--space-3); }
.endpoint-form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(160px, 100%), 1fr)); gap: var(--space-3); }
.form-actions { padding-top: 4px; }

.inline-error { margin-bottom: 0; }
.access-err { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.access-err > span { flex: 1; min-width: 200px; overflow-wrap: break-word; }
.error-close { min-height: 24px; padding: 2px; color: inherit; flex: none; }
.notice-bar { margin-bottom: 0; }
.access-note { margin: 0; font-size: 12px; }

@media (max-width: 900px) {
  .access-banner { align-items: flex-start; padding: var(--space-4); }
  .access-banner-icon { display: none; }
  .banner-manage { align-self: center; }
  .share-form { grid-template-columns: 1fr; }
}
</style>

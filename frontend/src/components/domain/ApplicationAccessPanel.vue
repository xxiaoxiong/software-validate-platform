<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { Copy, ExternalLink, Globe, Plus, Radar, RefreshCw, X } from '@lucide/vue'
import { api } from '../../api'
import { formatTime } from '../../app/presentation'
import { confirmAction } from '../../app/confirm'
import StatusBadge from '../ui/StatusBadge.vue'
import StatePanel from '../ui/StatePanel.vue'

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
})
const emit = defineEmits(['updated', 'show-all'])

const localEndpoints = ref([])
const loading = ref(false)
const busy = ref('')
const error = ref('')
const notice = ref('')
const suggested = ref([])
const discoverDone = ref(false)
const showForm = ref(false)
const expanded = ref(false)
const openLayers = ref({})
const form = ref({ name: '', port: 8080, protocol: 'http', path: '/' })
let loadRevision = 0
let noticeTimer = null

const isCompact = computed(() => props.compact && !expanded.value)
const sandboxReady = computed(() => (props.sandboxState ? props.sandboxState === 'RUNNING' : true))
const query = computed(() => {
  if (props.sandboxId) return { sandbox_id: props.sandboxId }
  if (props.attemptId) return { attempt_id: props.attemptId }
  return null
})
const rows = computed(() => {
  const rank = ep => (ep.access?.url ? 0 : 2) + (ep.probe_status === 'REACHABLE' ? 0 : 1)
  return localEndpoints.value.slice().sort((a, b) => rank(a) - rank(b) || a.port - b.port || a.id - b.id)
})
const primary = computed(() => rows.value[0] || null)
const usesOrigin = computed(() => {
  const row = rows.value.find(item => item.access?.url)
  return (row?.access?.mode || row?.access?.configured_mode) === 'origin'
})

function showNotice(message) {
  clearTimeout(noticeTimer)
  notice.value = message
  noticeTimer = setTimeout(() => { notice.value = '' }, 5000)
}

function endpointUrl(ep) {
  return sandboxReady.value && ep?.access?.url ? ep.access.url : ''
}

function probeBadge(ep) {
  const map = {
    REACHABLE: { status: 'PASS', label: '可访问' },
    NOT_LISTENING: { status: 'FAIL', label: '端口未监听' },
    LISTEN_LOCAL_ONLY: { status: 'DEGRADED', label: '仅监听本地' },
    UNREACHABLE: { status: 'FAIL', label: 'HTTP 无响应' },
    GATEWAY_ERROR: { status: 'FAIL', label: '中继异常' },
    SANDBOX_NOT_RUNNING: { status: 'STOPPED', label: '环境未运行' },
    UNKNOWN: { status: 'UNKNOWN', label: '未探测' },
  }
  return map[ep?.probe_status] || map.UNKNOWN
}

function sourceLabel(source) {
  return { declared: '手动声明', compose: '部署配置', discovered: '监听发现' }[source] || source || '手动声明'
}

function accessHint(ep) {
  if (!sandboxReady.value) return '验证环境已停止，启动后可重新开启访问'
  if (endpointUrl(ep)) return `固定地址有效至 ${formatTime(ep.access.expires_at)}（随环境生命周期）`
  if (ep.access_state === 'revoked') return '访问已停用，开启后会重新生成地址'
  if (ep.access_state === 'expired') return '访问已过期，点击开启可恢复'
  return '尚未开启访问，开启后生成固定地址'
}

function probeAdvice(ep) {
  if (ep?.probe_status === 'REACHABLE') return ''
  const labels = {
    NOT_LISTENING: `Guest 内没有进程监听端口 ${ep.port}`,
    LISTEN_LOCAL_ONLY: `服务只监听 127.0.0.1:${ep.port}，外部中继无法连接`,
    UNREACHABLE: `端口 ${ep.port} 已监听，但 HTTP 请求未返回有效响应`,
    GATEWAY_ERROR: `无法通过 SSH 或中继连接端口 ${ep.port}`,
    SANDBOX_NOT_RUNNING: '验证环境已停止',
  }
  const head = labels[ep?.probe_status] || `端口 ${ep?.port} 尚未通过可达性探测`
  const next = ep?.probe_detail?.next_step || ''
  return next ? `${head}。${next}` : head
}

async function load({ silent = false } = {}) {
  if (!query.value || !props.projectId) return
  const revision = ++loadRevision
  if (!silent) loading.value = true
  try {
    const result = await api.endpoints(props.projectId, query.value)
    if (revision !== loadRevision) return
    localEndpoints.value = Array.isArray(result) ? result : []
  } catch (failure) {
    if (revision === loadRevision && !silent) error.value = failure.message
  } finally {
    if (revision === loadRevision) loading.value = false
  }
}

async function notifyUpdated() {
  await load({ silent: true })
  emit('updated')
}

async function copyText(text) {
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
    showNotice('固定访问地址已复制，可直接粘贴到浏览器打开或保存。')
  } catch {
    error.value = '复制失败，请选中地址框中的链接手动复制。'
  }
}

function openWindow(url, win) {
  if (win && !win.closed) {
    win.opener = null
    win.location.replace(url)
  } else {
    window.open(url, '_blank', 'noopener,noreferrer')
  }
}

async function openEndpoint(ep) {
  if (!props.canManage || busy.value) return
  if (!sandboxReady.value) {
    error.value = '验证环境已停止，请先点击页面顶部「启动」，待状态变为运行中后再开启应用。'
    return
  }
  busy.value = 'open-' + ep.id
  error.value = ''
  let win = null
  try { win = window.open('about:blank', '_blank') } catch { win = null }
  try {
    const probed = await api.probeEndpoint(props.projectId, ep.id)
    localEndpoints.value = localEndpoints.value.map(row => row.id === probed.id ? { ...row, ...probed } : row)
    if (probed.probe_status !== 'REACHABLE') {
      if (win) win.close()
      error.value = `「${ep.name}」暂不可访问：${probeAdvice(probed)}`
      await discover({ silent: true })
      emit('updated')
      return
    }
    const data = await api.endpointAccess(props.projectId, ep.id, {})
    openWindow(data.url, win)
    showNotice(`已在新标签页打开「${ep.name}」，该固定地址可收藏复用。`)
    await notifyUpdated()
  } catch (failure) {
    if (win) win.close()
    error.value = failure.message || '打开应用失败'
  } finally {
    busy.value = ''
  }
}

async function reprobe(ep) {
  if (busy.value) return
  busy.value = 'probe-' + ep.id
  error.value = ''
  try {
    const probed = await api.probeEndpoint(props.projectId, ep.id)
    localEndpoints.value = localEndpoints.value.map(row => row.id === probed.id ? { ...row, ...probed } : row)
    showNotice(`已重新探测「${ep.name}」：${probeBadge(probed).label}。`)
    await notifyUpdated()
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function removeEndpoint(ep) {
  if (busy.value) return
  if (!await confirmAction(`删除应用入口「${ep.name}」（端口 ${ep.port}）？将先停用访问并释放中继端口。`, {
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
  } finally {
    busy.value = ''
  }
}

async function revoke(ep) {
  if (busy.value || !await confirmAction(`停用后当前地址立即失效，下次开启时会生成新地址。确认停用「${ep.name}」的访问？`, {
    title: '停用应用访问', confirmLabel: '确认停用',
  })) return
  busy.value = 'revoke-' + ep.id
  error.value = ''
  try {
    await api.revokeEndpointAccess(props.projectId, ep.id)
    showNotice(`已停用「${ep.name}」的访问。`)
    await notifyUpdated()
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = ''
  }
}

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
  let win = null
  try { win = window.open('about:blank', '_blank') } catch { win = null }
  try {
    const ep = await api.declareEndpoint(props.projectId, {
      sandbox_id: props.sandboxId || undefined,
      attempt_id: props.attemptId || undefined,
      name: row.name && !row.name.startsWith('监听端口') ? row.name : `应用 ${row.port}`,
      port: row.port, protocol: row.protocol || 'http', path: '/',
    })
    const probed = await api.probeEndpoint(props.projectId, ep.id)
    if (probed.probe_status === 'REACHABLE') {
      const data = await api.endpointAccess(props.projectId, ep.id, {})
      openWindow(data.url, win)
      showNotice(`已将端口 ${row.port} 设为应用入口并打开。`)
    } else {
      if (win) win.close()
      error.value = `端口 ${row.port} 已保存为入口，但探测未通过：${probeAdvice(probed)}`
    }
    suggested.value = suggested.value.filter(item => item.port !== row.port)
    await notifyUpdated()
  } catch (failure) {
    if (win) win.close()
    error.value = failure.message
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
  let win = null
  if (openAfter) {
    try { win = window.open('about:blank', '_blank') } catch { win = null }
  }
  try {
    const ep = await api.declareEndpoint(props.projectId, {
      sandbox_id: props.sandboxId || undefined,
      attempt_id: props.attemptId || undefined,
      name: form.value.name.trim() || `应用 ${port}`,
      port, protocol: form.value.protocol || 'http', path: form.value.path.trim() || '/',
    })
    const probed = await api.probeEndpoint(props.projectId, ep.id)
    if (probed.probe_status === 'REACHABLE') {
      const data = await api.endpointAccess(props.projectId, ep.id, {})
      if (openAfter) openWindow(data.url, win)
      showNotice(`「${ep.name}」访问地址已就绪，可直接打开或复制。`)
    } else {
      if (win) win.close()
      error.value = `已保存「${ep.name}」，但暂时无法打开：${probeAdvice(probed)}`
    }
    form.value = { name: '', port: 8080, protocol: 'http', path: '/' }
    showForm.value = false
    await notifyUpdated()
  } catch (failure) {
    if (win) win.close()
    error.value = failure.message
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
  if (!discoverDone.value && props.autoDiscover && props.canManage && sandboxReady.value && !localEndpoints.value.length) {
    discoverDone.value = true
    await discover({ silent: true })
  }
}

watch(() => [props.projectId, props.sandboxId, props.attemptId], () => {
  localEndpoints.value = []
  suggested.value = []
  discoverDone.value = false
  void maybeAutoDiscover()
})
watch(() => props.sandboxState, (state, prev) => {
  if (state === 'RUNNING' && prev && prev !== 'RUNNING' && !localEndpoints.value.length) void maybeAutoDiscover()
})

onMounted(maybeAutoDiscover)
onBeforeUnmount(() => clearTimeout(noticeTimer))
</script>

<template>
  <div class="app-access" :class="{ 'is-compact': isCompact }">
    <div v-if="!isCompact" class="app-access-head">
      <div class="app-access-title">
        <h3>{{ title }}</h3>
        <p class="muted">{{ description }}</p>
      </div>
      <div v-if="canManage" class="app-access-tools">
        <button type="button" :disabled="Boolean(busy) || !sandboxReady" @click="discover()">
          <Radar :size="15" />{{ busy === 'discover' ? '正在发现…' : '发现监听端口' }}
        </button>
        <button type="button" class="primary-soft" :disabled="Boolean(busy)" @click="showForm = !showForm">
          <Plus :size="15" />添加应用入口
        </button>
      </div>
    </div>

    <p v-if="error" class="inline-error" role="alert">
      <span>{{ error }}</span>
      <button type="button" class="text-button error-close" aria-label="关闭提示" @click="error = ''"><X :size="14" /></button>
    </p>
    <p v-if="notice" class="notice-bar" role="status">{{ notice }}</p>

    <div v-if="isCompact" class="access-banner">
      <div class="access-banner-icon"><Globe :size="20" aria-hidden="true" /></div>
      <div class="access-banner-main">
        <template v-if="primary">
          <div class="access-banner-title">
            <strong>{{ primary.name }}</strong>
            <StatusBadge v-bind="probeBadge(primary)" />
            <span class="port-chip mono">:{{ primary.port }}</span>
          </div>
          <div v-if="endpointUrl(primary)" class="access-url-row">
            <input :value="endpointUrl(primary)" class="access-url-input mono" readonly aria-label="固定应用访问地址" @focus="$event.target.select()" />
            <a class="button primary" :href="endpointUrl(primary)" target="_blank" rel="noopener noreferrer">
              <ExternalLink :size="15" />打开应用
            </a>
            <button type="button" @click="copyText(endpointUrl(primary))"><Copy :size="15" />复制地址</button>
          </div>
          <div v-else class="access-banner-empty">
            <span class="muted">{{ accessHint(primary) }}</span>
            <button v-if="canManage" type="button" class="primary" :disabled="!sandboxReady || Boolean(busy)" @click="openEndpoint(primary)">
              <ExternalLink :size="15" />开启并打开应用
            </button>
          </div>
          <p v-if="probeAdvice(primary)" class="banner-hint">{{ probeAdvice(primary) }}</p>
        </template>
        <template v-else>
          <div class="access-banner-title"><strong>应用预览入口</strong><span class="muted">{{ loading ? '正在读取…' : '尚未识别到应用端口' }}</span></div>
          <div v-if="canManage && sandboxReady" class="access-banner-empty">
            <span class="muted">从 Guest 实际监听端口一键添加，无需手动猜端口。</span>
            <button type="button" class="primary" :disabled="Boolean(busy)" @click="discover()"><Radar :size="15" />发现应用端口</button>
            <button type="button" @click="showForm = true"><Plus :size="15" />手动添加</button>
          </div>
          <p v-else class="muted banner-hint">{{ sandboxReady ? '部署完成后可在此查看固定访问地址。' : '环境运行并部署后可在此直接打开应用。' }}</p>
        </template>
      </div>
      <button v-if="primary && (canManage || rows.length > 1)" type="button" class="text-button banner-manage" @click="manageAll">
        管理入口
      </button>
    </div>

    <template v-else>
      <StatePanel v-if="loading && !rows.length" kind="loading" title="正在读取应用入口" />
      <div v-else-if="rows.length" class="endpoint-grid">
        <article v-for="ep in rows" :key="ep.id" class="endpoint-card" :data-ready="Boolean(endpointUrl(ep))">
          <div class="ep-card-head">
            <div class="ep-title-wrap">
              <Globe :size="17" aria-hidden="true" class="ep-icon" />
              <h4>{{ ep.name }}</h4>
              <code class="port-chip">端口 {{ ep.port }}</code>
            </div>
            <StatusBadge v-bind="probeBadge(ep)" />
          </div>

          <template v-if="endpointUrl(ep)">
            <div class="ep-field-caption">固定访问地址</div>
            <div class="access-url-row">
              <input :value="endpointUrl(ep)" class="access-url-input mono" readonly aria-label="应用访问地址" @focus="$event.target.select()" />
              <a class="button primary" :href="endpointUrl(ep)" target="_blank" rel="noopener noreferrer">
                <ExternalLink :size="15" />打开应用
              </a>
              <button type="button" @click="copyText(endpointUrl(ep))"><Copy :size="15" />复制地址</button>
            </div>
          </template>
          <div v-else class="ep-url-empty">
            <div>
              <strong>{{ accessHint(ep) }}</strong>
              <p class="muted">开启后将为此入口生成一个固定地址，重复打开或刷新页面不会改变。</p>
            </div>
            <button v-if="canManage" type="button" class="primary" :disabled="!sandboxReady || Boolean(busy)" @click="openEndpoint(ep)">
              <ExternalLink :size="15" />{{ busy === 'open-' + ep.id ? '正在开启…' : '开启并打开应用' }}
            </button>
          </div>

          <dl class="ep-meta">
            <div><dt>Guest 地址</dt><dd class="mono">127.0.0.1:{{ ep.port }}{{ ep.path }}</dd></div>
            <div><dt>来源</dt><dd>{{ sourceLabel(ep.source) }}</dd></div>
            <div><dt>访问状态</dt><dd>{{ endpointUrl(ep) ? '固定地址已开启' : (ep.access_state === 'revoked' ? '已停用' : '未开启') }}</dd></div>
          </dl>
          <p v-if="endpointUrl(ep)" class="muted ep-expiry">有效期至 {{ formatTime(ep.access.expires_at) }}（停止环境或手动停用后立即失效）</p>

          <p v-if="probeAdvice(ep)" class="ep-alert" :data-tone="ep.probe_status === 'NOT_LISTENING' ? 'bad' : 'warn'">
            {{ probeAdvice(ep) }}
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
            </div>
            <button v-if="canManage && endpointUrl(ep)" type="button" class="danger-outline" :disabled="Boolean(busy)" @click="revoke(ep)">停用访问</button>
            <button v-if="canManage" type="button" class="text-button danger-text" :disabled="Boolean(busy)" @click="removeEndpoint(ep)">删除入口</button>
          </div>

          <div v-if="openLayers[ep.id]" class="probe-layers data-table">
            <table>
              <thead><tr><th>探测层级</th><th>结果</th><th>说明</th></tr></thead>
              <tbody>
                <tr v-for="layer in (ep.probe_detail?.layers || [])" :key="layer.layer">
                  <td class="nowrap">{{ { sandbox: '验证环境', ssh: 'SSH 通道', guest_listen: 'Guest 监听', guest_http: 'Guest HTTP', relay: '中继端口', gateway: '网关/浏览器' }[layer.layer] || layer.layer }}</td>
                  <td><StatusBadge :status="layer.status" /></td>
                  <td class="muted">{{ layer.detail }}</td>
                </tr>
              </tbody>
            </table>
            <p v-if="ep.probe_detail?.checked_at" class="muted probe-time">探测时间 {{ formatTime(ep.probe_detail.checked_at) }}</p>
          </div>
        </article>
      </div>
      <StatePanel v-else title="尚未添加应用入口"
        :detail="sandboxReady ? '可自动发现 Guest 当前监听的端口，或手动填写应用端口。' : '验证环境运行后可发现并开启应用入口。'">
        <div v-if="canManage" class="action-group">
          <button v-if="sandboxReady" type="button" class="primary" :disabled="Boolean(busy)" @click="discover()"><Radar :size="15" />自动发现端口</button>
          <button type="button" @click="showForm = true"><Plus :size="15" />手动添加端口</button>
        </div>
      </StatePanel>
    </template>

    <div v-if="suggested.length" class="suggest-box">
      <div class="suggest-head">
        <strong>Guest 当前监听到的其他端口</strong>
        <span class="muted">选择后一键设为应用入口并打开，无需手填。</span>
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

    <form v-if="showForm && canManage" class="endpoint-form-box" @submit.prevent="saveForm(true)">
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
        <button type="button" :disabled="Boolean(busy)" @click="saveForm(false)">仅保存并开启地址</button>
        <button type="button" class="text-button" @click="showForm = false">取消</button>
      </div>
    </form>

    <p v-if="!isCompact && rows.length" class="muted access-note">
      <template v-if="usesOrigin">当前使用独立站点域访问：支持应用自身登录 Cookie、根路径静态资源与接口请求；平台账号凭据不会传入应用。</template>
      <template v-else>当前未配置独立应用访问域，回退为路径预览；若应用使用根路径资源或 Cookie 登录，建议管理员配置 VVP_APP_ACCESS_DOMAIN。</template>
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
  border: 1px solid #cfe0fb; border-left: 4px solid var(--brand); border-radius: var(--r);
  background: linear-gradient(135deg, #f5f9ff 0%, #ffffff 65%); box-shadow: var(--shadow-card); min-width: 0;
}
.access-banner-icon { flex: none; width: 42px; height: 42px; border-radius: 10px; display: grid; place-items: center; background: var(--brand-soft); color: var(--brand-text); }
.access-banner-main { flex: 1; min-width: 0; display: grid; gap: 8px; }
.access-banner-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; min-width: 0; }
.access-banner-title strong { font-size: 14px; }
.banner-manage { flex: none; align-self: flex-start; }
.banner-hint { margin: 0; font-size: 12px; color: var(--muted); }
.access-banner-empty { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px; font-size: 13px; }

.access-url-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.access-url-input {
  flex: 1 1 240px; min-width: 0; width: auto; background: #fff; color: var(--text); font-size: 13px;
  border-color: #c6d6f2; padding-inline: 12px;
}
.access-url-row .button, .access-url-row button { flex: none; white-space: nowrap; }

.endpoint-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(480px, 100%), 1fr)); gap: var(--space-4); }
.endpoint-card {
  display: grid; gap: 10px; align-content: start; min-width: 0; padding: var(--space-5);
  border: 1px solid var(--line); border-radius: var(--r); background: var(--panel); box-shadow: var(--shadow-card);
}
.endpoint-card[data-ready="true"] { border-color: #cfe0fb; }
.ep-card-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.ep-title-wrap { display: flex; align-items: center; gap: 8px; min-width: 0; flex-wrap: wrap; }
.ep-title-wrap h4 { margin: 0; font-size: 15px; overflow-wrap: break-word; }
.ep-icon { color: var(--brand-text); flex: none; }
.port-chip {
  display: inline-flex; align-items: center; font-size: 12px; font-weight: 600; padding: 2px 8px;
  border-radius: 6px; background: var(--panel-muted); color: var(--muted); border: 1px solid var(--line); white-space: nowrap;
}
.ep-field-caption { font-size: 12px; color: var(--muted); font-weight: 600; }
.ep-url-empty {
  display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap;
  padding: 12px 14px; border: 1px dashed var(--control-line); border-radius: var(--r-sm); background: var(--panel-muted);
}
.ep-url-empty strong { font-size: 13px; }
.ep-url-empty p { margin: 4px 0 0; font-size: 12px; }
.ep-meta { margin: 2px 0 0; display: flex; flex-wrap: wrap; gap: 6px 20px; font-size: 12px; }
.ep-meta > div { display: flex; align-items: center; gap: 6px; min-width: 0; }
.ep-meta dt { color: var(--muted); }
.ep-meta dd { margin: 0; color: var(--text); font-weight: 550; overflow-wrap: break-word; }
.ep-expiry { margin: -4px 0 0; font-size: 12px; }
.ep-alert { margin: 0; padding: 10px 12px; border-radius: var(--r-sm); font-size: 12px; line-height: 1.55; overflow-wrap: break-word; }
.ep-alert[data-tone="bad"] { background: var(--fail-soft); color: var(--fail); }
.ep-alert[data-tone="warn"] { background: var(--warn-soft); color: var(--warn); }
.ep-footer { display: flex; justify-content: space-between; align-items: center; gap: 8px 12px; flex-wrap: wrap; padding-top: 10px; border-top: 1px solid var(--line); }
.ep-footer-group { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.probe-layers { margin-top: 4px; border: 1px solid var(--line); border-radius: var(--r-sm); }
.probe-layers table { min-width: 480px; }
.probe-time { padding: 8px 12px; margin: 0; font-size: 12px; border-top: 1px solid var(--line); }

.suggest-box { border: 1px solid var(--line); border-radius: var(--r); padding: var(--space-4); background: var(--panel-muted); display: grid; gap: 10px; }
.suggest-head { display: flex; justify-content: space-between; align-items: center; gap: 8px 16px; flex-wrap: wrap; font-size: 13px; }
.suggest-items { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.suggest-item { display: flex; justify-content: space-between; align-items: center; gap: 10px 16px; flex-wrap: wrap; padding: 8px 10px; background: var(--panel); border: 1px solid var(--line); border-radius: var(--r-sm); }
.suggest-info { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 12px; min-width: 0; overflow-wrap: break-word; }

.endpoint-form-box { border: 1px solid #cfe0fb; border-radius: var(--r); padding: var(--space-4); background: #fbfdff; display: grid; gap: var(--space-3); }
.endpoint-form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(160px, 100%), 1fr)); gap: var(--space-3); }
.form-actions { padding-top: 4px; }

.inline-error { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 0; }
.inline-error > span { min-width: 0; overflow-wrap: break-word; }
.error-close { min-height: 24px; padding: 2px; color: inherit; flex: none; }
.notice-bar { margin-bottom: 0; }
.access-note { margin: 0; font-size: 12px; }

@media (max-width: 900px) {
  .access-banner { align-items: flex-start; padding: var(--space-4); }
  .access-banner-icon { display: none; }
  .banner-manage { align-self: center; }
}
</style>

<script setup>
import { confirmAction } from "../app/confirm"
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { api, downloadGuestFile, waitJob } from '../api'
import { useRoute } from 'vue-router'
import GuestTerminal from '../components/domain/GuestTerminal.vue'

const props = defineProps({ projectId: Number, sandboxId: Number, user: Object, projectRole: String })
const route = useRoute()
const panel = ref(['diff', 'files', 'terminal', 'preview'].includes(route.query.panel) ? route.query.panel : 'overview')
const canUseTerminal = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const panels = [
  { id: 'overview', label: '概览' }, { id: 'diff', label: '环境差异' }, { id: 'files', label: '文件' },
  { id: 'terminal', label: '终端' }, { id: 'preview', label: '应用预览' },
]

const loading = ref(false)
const error = ref('')
const notice = ref('')
const busy = ref('')
const job = ref(null)

const sandbox = ref(null)
const resources = ref(null)
const previews = ref([])

const files = ref([])
const filePath = ref('/home/vvp')
const editing = ref({ path: '', content: '' })
const fileMessage = ref('')
const transferPanel = ref(null)
const transferMode = ref('local')
const transferArtifact = ref('')
const transferList = ref([])
const selectedFiles = ref([])
const transferRunning = ref(false)
const transferError = ref('')
let transferController
const canTransfer = computed(() => canUseTerminal.value && sandbox.value?.state === 'RUNNING')

function guestTarget(name) {
  return filePath.value.replace(/\/$/, '') + '/' + name
}

async function openTransfer() {
  transferMode.value = 'local'
  selectedFiles.value = []
  transferArtifact.value = ''
  transferError.value = ''
  transferPanel.value.showModal()
  try {
    const artifacts = await api.artifacts(props.projectId)
    transferList.value = artifacts.items || artifacts
  } catch (failure) {
    transferError.value = failure.message
  }
}

async function transfer() {
  if (transferRunning.value || !canTransfer.value) return
  transferRunning.value = true
  transferError.value = ''
  transferController = new AbortController()
  try {
    if (transferMode.value === 'local') {
      if (!selectedFiles.value.length) throw new Error('请选择要上传的文件。')
      for (const file of selectedFiles.value) {
        if (file.size > 64 * 1024 * 1024) throw new Error('请先在制品页分片上传大文件，再从项目制品复制。')
      }
      if (selectedFiles.value.some(file => files.value.some(row => row.name === file.name))) {
        if (!await confirmAction('目标目录中已有同名文件，上传会覆盖相应文件。', { title: '覆盖 Guest 文件' })) return
      }
      for (const file of selectedFiles.value) {
        const result = await api.uploadGuestFile(props.projectId, props.sandboxId, file, guestTarget(file.name), transferController.signal)
        fileMessage.value = result.path + ' · SHA-256 ' + result.sha256
      }
    } else {
      const selected = transferList.value.find(item => String(item.id) === String(transferArtifact.value))
      if (!selected) throw new Error('请先选择项目制品。')
      const target = guestTarget(selected.name)
      const overwrite = files.value.some(row => row.name === selected.name)
      if (overwrite && !await confirmAction('Guest 中已有相同名称的文件。', { title: '覆盖 Guest 文件' })) return
      const result = await api.copyGuestArtifact(props.projectId, props.sandboxId, { artifact_id: selected.id, path: target, overwrite })
      fileMessage.value = result.path + ' · SHA-256 ' + result.sha256
    }
    transferPanel.value.close()
    await loadFiles(filePath.value)
  } catch (failure) {
    transferError.value = failure.message
    await loadFiles(filePath.value)
  } finally {
    transferRunning.value = false
  }
}

async function downloadRow(row) {
  error.value = ''
  try {
    await downloadGuestFile(props.projectId, props.sandboxId, row)
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  }
}

onBeforeUnmount(() => transferController?.abort())


const previewPort = ref(18080)
const previewTtl = ref(3600)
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
const ttlLeft = computed(() => {
  if (!sandbox.value || !sandbox.value.expires_at) return '未设置'
  const left = new Date(sandbox.value.expires_at).getTime() - Date.now()
  if (Number.isNaN(left)) return '未设置'
  if (left <= 0) return '已过期'
  const hours = Math.floor(left / 3600000)
  const minutes = Math.floor((left % 3600000) / 60000)
  return `${hours} 小时 ${minutes} 分`
})
const sandboxPreviews = computed(() => previews.value.filter((p) => p.sandbox_id === props.sandboxId))

function jobErrorText(target) {
  if (!target || !target.error) return ''
  return typeof target.error === 'string' ? target.error : JSON.stringify(target.error)
}

function jobFailed(target) {
  return Boolean(target && ['FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'].includes(target.status))
}

async function load() {
  if (!props.projectId || !props.sandboxId) return
  loading.value = true
  error.value = ''
  try {
    sandbox.value = await api.sandbox(props.projectId, props.sandboxId)
    resources.value = await api.resources(props.projectId)
    previews.value = await api.previews(props.projectId)
  } catch (e) {
    error.value = e.status === 403 ? `无权限访问该沙箱：${e.message}` : e.message
  } finally {
    loading.value = false
  }
}

async function refreshSandbox() {
  sandbox.value = await api.sandbox(props.projectId, props.sandboxId)
  previews.value = await api.previews(props.projectId)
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
      if (jobFailed(job.value)) {
        error.value = `${label}失败：${jobErrorText(job.value) || job.value.status}`
      } else {
        notice.value = `${label}完成（任务 #${job.value.id}）`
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

async function snapshotSandbox() {
  error.value = ''
  notice.value = ''
  const name = prompt('快照名称', `snap-${Date.now()}`)
  if (name === null) return
  busy.value = '创建快照'
  job.value = null
  try {
    const data = await api.snapshotSandbox(props.projectId, props.sandboxId, { name })
    notice.value = `快照 ${data.snapshot} 已创建`
    await refreshSandbox()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function deleteSandbox() {
  if (!await confirmAction('删除沙箱将销毁虚拟机、网络与磁盘，且不可恢复。确认删除？')) return
  runOperation('删除沙箱', () => api.deleteSandbox(props.projectId, props.sandboxId), { timeoutMs: 900000 })
}

async function loadFiles(path) {
  error.value = ''
  fileMessage.value = ''
  try {
    const data = await api.listFiles(props.projectId, props.sandboxId, path)
    files.value = data.entries || []
    filePath.value = data.path
  } catch (e) {
    error.value = e.status === 403 ? `路径被策略禁止：${e.message}` : e.message
    files.value = []
  }
}

async function openFile(entry) {
  if (entry.is_dir) {
    loadFiles(entry.path)
    return
  }
  error.value = ''
  try {
    const data = await api.readFile(props.projectId, props.sandboxId, entry.path)
    editing.value = { path: data.path, content: data.content }
    fileMessage.value = `已读取 ${data.path}`
  } catch (e) {
    error.value = e.message
  }
}

async function saveFile() {
  error.value = ''
  fileMessage.value = ''
  try {
    const data = await api.writeFile(props.projectId, props.sandboxId, {
      path: editing.value.path,
      content: editing.value.content
    })
    fileMessage.value = `已保存 ${data.path}（${data.bytes} 字节）`
  } catch (e) {
    error.value = e.message
  }
}

async function createPreview() {
  error.value = ''
  notice.value = ''
  try {
    const data = await api.createPreview(props.projectId, props.sandboxId, {
      port: Number(previewPort.value),
      ttl_seconds: Number(previewTtl.value)
    })
    notice.value = `预览已创建：${data.url}（中继端口 ${data.relay_port}）`
    previewUrls.value = { ...previewUrls.value, [data.id]: data.url }
    previews.value = await api.previews(props.projectId)
  } catch (e) {
    error.value = e.message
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
    previews.value = await api.previews(props.projectId)
    notice.value = '预览已撤销'
  } catch (e) {
    error.value = e.message
  }
}

function previewLink(preview) {
  return previewUrls.value[preview.id] || ''
}

watch(() => props.sandboxId, () => {
  editing.value = { path: '', content: '' }
  files.value = []
  job.value = null
  load()
})

watch(panel, current => {
  if (current === "files" && sandbox.value?.state === "RUNNING") loadFiles(filePath.value)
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
      <button v-for="item in panels" :key="item.id" :aria-pressed="panel === item.id" @click="panel = item.id">{{ item.label }}</button>
    </nav>
    <p v-if="error" class="inline-error" role="alert">错误：{{ error }}</p>
    <p v-if="notice" class="muted">{{ notice }}</p>
    <p v-if="busy" class="muted">{{ busy }}…</p>

    <div v-if="job" class="card" style="padding: 10px 16px">
      <div class="row">
        <span class="muted">任务 #{{ job.id }} · {{ job.type }}</span>
        <span class="badge" :class="job.status">{{ job.status }}</span>
        <span class="muted" v-if="job.stage">{{ job.stage }}</span>
        <span class="muted" v-if="job.progress !== undefined && job.progress !== null">{{ job.progress }}%</span>
      </div>
      <pre v-if="jobErrorText(job)" style="color: #fca5a5">{{ jobErrorText(job) }}</pre>
    </div>

    <div v-if="loading && !sandbox" class="card"><p class="muted">加载中…</p></div>

    <div v-if="sandbox" class="card">
      <div class="row" style="justify-content: space-between">
        <h3>{{ sandbox.name }}</h3>
        <div class="row">
          <button :disabled="!!busy" @click="startSandbox">启动</button>
          <button :disabled="!!busy" @click="stopSandbox">停止</button>
          <button :disabled="!!busy" @click="resetSandbox">重置</button>
          <button :disabled="!!busy" @click="snapshotSandbox">快照</button>
          <button style="color: var(--fail)" :disabled="!!busy" @click="deleteSandbox">删除</button>
        </div>
      </div>
      <div class="grid">
        <div class="kpi"><span class="muted">生命周期状态</span><b><span class="badge" :class="sandbox.state">{{ sandbox.state }}</span></b></div>
        <div class="kpi"><span class="muted">复现门禁</span><b><span class="badge" :class="sandbox.repro_status">{{ sandbox.repro_status }}</span></b></div>
        <div class="kpi"><span class="muted">虚拟化后端</span><b>{{ sandbox.backend }}</b></div>
        <div class="kpi"><span class="muted">TTL 剩余</span><b>{{ ttlLeft }}</b></div>
      </div>
      <div style="overflow-x: auto; margin-top: 12px">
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
          <tr><td>网络策略</td><td>{{ JSON.stringify(sandbox.network_config || {}) }}</td></tr>
          <tr><td>创建时间</td><td>{{ sandbox.created_at || '-' }}</td></tr>
          <tr><td>过期时间</td><td>{{ sandbox.expires_at || '-' }}</td></tr>
          <tr><td>清理状态</td><td>{{ sandbox.cleanup_status || '-' }}</td></tr>
          <tr v-if="sandbox.plan_id"><td>绑定复现计划</td><td>#{{ sandbox.plan_id }}</td></tr>
        </table>
      </div>
    </div>

    <div v-if="panel === 'diff' && sandbox?.environment_config?.items?.length" class="card">
      <h3>Guest 配置实测</h3>
      <p class="muted">状态 {{ sandbox.environment_config.status }} · {{ sandbox.environment_config.measured_at }}</p>
      <div class="data-table" role="region" aria-label="Guest 配置实测列表" tabindex="0">
        <table><thead><tr><th>事实</th><th>请求值</th><th>实际值</th><th>匹配状态</th></tr></thead>
          <tbody><tr v-for="item in sandbox.environment_config.items" :key="item.key">
            <td><code>{{ item.key }}</code></td><td>{{ item.requested ?? '未知' }}</td>
            <td>{{ item.measured ?? '未知' }}</td><td>{{ item.status }}</td>
          </tr></tbody></table>
      </div>
    </div>
    <div v-if="panel === 'diff' && sandbox" class="card">
      <h3>目标与实测差异</h3>
      <template v-if="repro">
        <p>
          门禁结论 <span class="badge" :class="repro.status">{{ repro.status }}</span>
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

      <h4>生命周期操作记录</h4>
      <div v-if="(sandbox.operations || []).length" style="overflow-x: auto">
        <table>
          <tr><th>类型</th><th>状态</th><th>开始</th><th>结束</th><th>错误</th></tr>
          <tr v-for="op in sandbox.operations" :key="op.operation_id">
            <td>{{ op.op_type }}</td>
            <td><span class="badge" :class="op.state">{{ op.state }}</span></td>
            <td class="muted">{{ op.started_at }}</td>
            <td class="muted">{{ op.finished_at }}</td>
            <td class="muted">{{ op.error }}</td>
          </tr>
        </table>
      </div>
      <p v-else class="muted">无操作记录</p>
    </div>

    <div v-if="panel === 'files' && sandbox" class="card">
      <div class="row"><h3>文件浏览</h3>
        <button v-if="canTransfer" type="button" class="primary" @click="openTransfer">传输文件</button>
      </div>
      <dialog ref="transferPanel" class="confirm-dialog" aria-labelledby="guest-transfer-title" @cancel.prevent="!transferRunning && transferPanel.close()">
        <form class="dialog-form" @submit.prevent="transfer">
          <h2 id="guest-transfer-title">传输到 Guest</h2>
          <p class="muted">目标目录 {{ filePath }}</p>
          <label for="guest-transfer-mode">来源</label>
          <select id="guest-transfer-mode" v-model="transferMode" :disabled="transferRunning"><option value="local">本地文件</option><option value="artifact">项目制品（支持大文件）</option></select>
          <template v-if="transferMode === 'local'">
            <label for="guest-local-files">本地文件</label>
            <input id="guest-local-files" type="file" multiple required :disabled="transferRunning" @change="selectedFiles = Array.from($event.target.files || [])" />
          </template>
          <template v-else>
            <label for="guest-transfer-artifact">制品</label>
            <select id="guest-transfer-artifact" v-model="transferArtifact" :disabled="transferRunning" required>
              <option value="">选择项目制品</option>
              <option v-for="item in transferList" :key="item.id" :value="String(item.id)">{{ item.name }} · #{{ item.id }}</option>
            </select>
          </template>
          <p v-if="transferError" class="inline-error" role="alert">{{ transferError }}</p>
          <p v-if="transferRunning" role="status">正在传输并核对 Guest SHA-256。</p>
          <div class="dialog-actions">
            <button type="button" :disabled="transferRunning" @click="transferPanel.close()">返回</button>
            <button v-if="transferRunning && transferMode === 'local'" type="button" @click="transferController.abort()">停止等待</button>
            <button class="primary" :disabled="transferRunning">开始传输</button>
          </div>
        </form>
      </dialog>
      <div class="row">
        <input v-model="filePath" style="flex: 1; min-width: 260px" placeholder="/home/vvp" />
        <button @click="loadFiles(filePath)">打开目录</button>
        <span class="muted">{{ fileMessage }}</span>
      </div>
      <div style="overflow-x: auto; margin-top: 8px">
        <table>
          <tr><th>名称</th><th>类型</th><th>大小</th><th>权限</th><th>操作</th></tr>
          <tr v-for="entry in files" :key="entry.path">
            <td>{{ entry.name }}</td>
            <td>{{ entry.is_dir ? '目录' : '文件' }}</td>
            <td class="muted">{{ entry.is_dir ? '-' : entry.size }}</td>
            <td class="muted">{{ entry.mode }}</td>
            <td><button v-if="entry.is_dir || entry.size <= 1024 * 1024" @click="openFile(entry)">{{ entry.is_dir ? '进入' : '查看' }}</button>
              <button v-if="!entry.is_dir" class="text-button" @click="downloadRow(entry)">下载</button></td>
          </tr>
        </table>
        <p v-if="!files.length" class="muted">目录为空或尚未加载（仅允许 /home、/opt、/srv、/tmp、/var/log、/var/tmp、/data、/root 下路径）。</p>
      </div>
      <div v-if="editing.path" style="margin-top: 8px">
        <p class="muted">{{ editing.path }}</p>
        <textarea v-model="editing.content" style="width: 100%; height: 240px; font-family: Consolas, monospace; font-size: 12px"></textarea>
        <div class="row">
          <button v-if="canTransfer" class="primary" @click="async () => { if (await confirmAction('保存会覆盖当前 Guest 文件。', { title: '保存文件' })) saveFile() }">保存到 Guest</button>
        </div>
      </div>
    </div>

    <GuestTerminal v-if="sandbox && panel === 'terminal'" :project-id="projectId" :sandbox-id="sandboxId"
      :enabled="sandbox.state === 'RUNNING' && canUseTerminal" />

    <div v-if="panel === 'preview' && sandbox" class="card">
      <h3>端口预览</h3>
      <div class="row">
        <input v-model.number="previewPort" aria-label="Guest 端口" type="number" min="1" max="65535" style="width: 110px" />
        <span class="muted">Guest 端口</span>
        <input v-model.number="previewTtl" type="number" min="60" max="86400" style="width: 120px" />
        <span class="muted">有效期（秒）</span>
        <button :disabled="sandbox.state !== 'RUNNING'" @click="createPreview">创建预览</button>
      </div>
      <p class="muted">只有运行中的沙箱可创建预览；停止/删除沙箱或撤销预览会立即失效。</p>
      <div style="overflow-x: auto; margin-top: 8px">
        <table>
          <tr><th>ID</th><th>Guest 端口</th><th>中继端口</th><th>状态</th><th>过期时间</th><th>操作</th></tr>
          <tr v-for="p in sandboxPreviews" :key="p.id">
            <td class="muted">{{ p.id }}</td>
            <td>{{ p.port }}</td>
            <td>{{ p.relay_port }}</td>
            <td><span class="badge" :class="p.state">{{ p.state }}</span></td>
            <td class="muted">{{ p.expires_at }}</td>
            <td>
              <a v-if="previewLink(p)" :href="previewLink(p)" target="_blank">打开</a>
              <span v-else class="muted">链接需在创建时获取</span>
              <button style="margin-left: 8px" :disabled="p.state !== 'ACTIVE'" @click="revokePreview(p)">撤销</button>
            </td>
          </tr>
        </table>
        <p v-if="!sandboxPreviews.length" class="muted">该沙箱暂无预览会话</p>
      </div>
    </div>
  </div>
</template>

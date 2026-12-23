<script setup>
import { confirmAction } from "../app/confirm"
import PageHeader from "../components/ui/PageHeader.vue"
import ImageRegistrationDialog from '../components/domain/ImageRegistrationDialog.vue'
import ProjectAdministration from "../components/domain/ProjectAdministration.vue"
import DataTable from '../components/ui/DataTable.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import { formatTime, jobLabel, jobStage } from '../app/presentation'
import { computed, onMounted, ref, watch } from 'vue'
import { api, waitJob } from '../api'
import { RouterLink, useRoute, useRouter } from 'vue-router'

const props = defineProps({ projectId: Number, user: Object })
const route = useRoute()
const router = useRouter()

const isAdmin = computed(() => Boolean(props.user && props.user.role === 'admin'))

const loading = ref(false)
const busy = ref('')
const error = ref('')
const notice = ref('')
const reconciliation = ref(null)
const job = ref(null)

const images = ref([])
const templates = ref([])
const nodes = ref([])
const resources = ref(null)
const auditLogs = ref([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditPageSize = 50
const auditLoading = ref(false)
const auditError = ref('')
let auditRequest = 0
const settings = ref(null)
const settingsLoading = ref(false)
const settingsError = ref('')
const users = ref([])
const userDialog = ref(null)
const userForm = ref({ username: '', password: '', display_name: '', role: 'viewer' })
const userError = ref('')
const nodeDialog = ref(null)
const imageProbeDialog = ref(null)
const imageRegistration = ref(null)
const imageQuery = ref('')
const filteredImages = computed(() => {
  const query = imageQuery.value.trim().toLowerCase()
  return images.value.filter(image =>
    [image.id, image.name, image.path, image.arch].some(value => String(value).toLowerCase().includes(query)))
})
const probeTarget = ref(null)
const probeNode = ref('')
const imageProbeJob = ref(null)
const suitableProbeNodes = computed(() => {
  const target = probeTarget.value
  if (!target) return []
  const normalize = (value) => ({ amd64: 'x86_64', arm64: 'aarch64' }[value] || value)
  return nodes.value.filter(node => {
    if (!node.enabled || node.status !== 'ONLINE') return false
    const caps = node.capabilities || {}
    if (target.backend === 'tcg') {
      return target.arch === 'aarch64' && caps.tcg_isolated === true &&
        caps.tcg_arches?.some(value => normalize(value) === target.arch)
    }
    return caps.kvm && normalize(node.arch) === target.arch
  })
})
const submittingNode = ref(false)
const nodeForm = ref({ name: '', endpoint: '', relay_host: '', agent_token: '' })
const nodeError = ref('')
const sections = [
  { id: 'nodes', label: '执行节点' }, { id: 'images', label: '系统镜像' }, { id: 'templates', label: '环境模板' },
  { id: 'project', label: '项目与成员' }, { id: 'resources', label: '项目资源' },
  { id: 'audit', label: '审计日志' }, { id: 'settings', label: '平台设置' }, { id: 'users', label: '用户' },
]
const section = computed(() => sections.find(item => item.id === route.query.section)?.id || 'nodes')

function chooseSection(id) {
  if (section.value === id) return
  return router.push({ query: { ...route.query, section: id === 'nodes' ? undefined : id } })
}
const settingsGroups = [
  { id: 'storage', title: '制品与存储', fields: [
    ['max_upload_bytes', '单文件上传上限', 'bytes'], ['chunk_size', '分片大小', 'bytes'],
    ['project_upload_pending_bytes', '项目上传暂存配额', 'optional-bytes'],
    ['upload_session_ttl_seconds', '上传会话有效期', 'seconds'], ['disk_alert_free_bytes', '磁盘剩余空间告警阈值', 'bytes'],
  ] },
  { id: 'execution', title: '任务与执行节点', fields: [
    ['job_max_attempts', '任务最大尝试次数', 'times'], ['job_lease_seconds', '任务租约', 'seconds'],
    ['job_heartbeat_seconds', '任务心跳间隔', 'seconds'], ['job_log_max_bytes', '任务日志上限', 'bytes'],
    ['agent_timeout_seconds', 'Agent 请求超时', 'seconds'], ['agent_create_timeout_seconds', 'Guest 创建超时', 'seconds'],
    ['reap_interval_seconds', '过期资源巡检间隔', 'seconds'],
    ['node_reconcile_interval_seconds', '节点对账间隔', 'seconds'],
  ] },
  { id: 'access', title: '登录与预览', fields: [
    ['access_token_ttl_seconds', '登录凭据有效期', 'seconds'], ['preview_token_ttl_seconds', '预览链接默认有效期', 'seconds'],
    ['min_password_length', '密码最少字符数', 'characters'],
  ] },
]
async function registerNode() {
  if (submittingNode.value) return
  submittingNode.value = true
  nodeError.value = ''
  try {
    const node = await api.createNode({ ...nodeForm.value })
    notice.value = '已登记节点 #' + node.id + '。请同步能力验证连通性。'
    nodeForm.value = { name: '', endpoint: '', relay_host: '', agent_token: '' }
    nodeDialog.value.close()
    await loadNodes()
  } catch (failure) {
    nodeError.value = failure.message
  } finally {
    submittingNode.value = false
  }
}

const templateForm = ref({ name: '', os_image_id: '', backend: 'kvm', vcpu: 2, memory_mb: 2048, disk_gb: 20, cpu_model: '', timezone: '', swappiness: '', startupRepairs: '' })
const dataDisk = ref({ fs_type: '', mount_point: '/data', gib: 5 })
const enforceSelinux = ref(false)
const offlineForm = ref({ release: '22.04', query: '', artifactId: '', source: '', license: '' })
const offlineMatches = ref([])
const offlinePackages = ref([])
const offlineBusy = ref(false)
const offlineError = ref('')
const templateImageFacts = computed(() => images.value.find(item => item.id === Number(templateForm.value.os_image_id))?.verification?.guest_facts)
const rockyRelease = computed(() => {
  const version = templateImageFacts.value?.['os.version_id']
  return templateImageFacts.value?.['os.id'] === 'rocky' && /^9\.[0-9]{1,2}$/.test(version) ? version : ''
})
const offlineKind = computed(() => rockyRelease.value ? 'RPM' : 'DEB')
watch(() => templateForm.value.os_image_id, () => {
  if (['22.04', '24.04'].includes(templateImageFacts.value?.['os.version_id'])) {
    offlineForm.value.release = templateImageFacts.value['os.version_id']
  }
  offlinePackages.value = []
  offlineMatches.value = []
  offlineForm.value.artifactId = ''
  offlineError.value = ''
  enforceSelinux.value = false
})

async function findOfflinePackages() {
  const kind = offlineKind.value
  const image = templateForm.value.os_image_id
  offlineBusy.value = true
  offlineError.value = ''
  try {
    const data = await api.artifacts(props.projectId, { q: offlineForm.value.query.trim() })
    if (image !== templateForm.value.os_image_id) return
    offlineMatches.value = data.items.filter(row => row.kind === kind.toLowerCase() && row.state === 'READY' && !row.product_version_id)
    offlineForm.value.artifactId = ''
    if (!offlineMatches.value.length) offlineError.value = `没有匹配的 ${kind}。请先上传未绑定产品版本的项目制品。`
  } catch (failure) {
    if (image === templateForm.value.os_image_id) offlineError.value = failure.message
  } finally {
    offlineBusy.value = false
  }
}

function addOfflinePackage() {
  const { artifactId, source, license } = offlineForm.value
  const row = offlineMatches.value.find(item => item.id === Number(artifactId))
  if (!row || !source.startsWith('https://') || !license.trim()) {
    offlineError.value = `请选择 ${offlineKind.value}，并填写其 HTTPS 来源和许可证。`
    return
  }
  if (offlinePackages.value.some(item => item.artifact_id === row.id)) {
    offlineError.value = '该依赖已添加。'
    return
  }
  offlinePackages.value.push({ artifact_id: row.id, sha256: row.sha256, source, license: license.trim(), name: row.name })
  Object.assign(offlineForm.value, { artifactId: '', source: '', license: '' })
  offlineError.value = ''
}


function jobErrorText(target) {
  if (!target || !target.error) return ''
  return typeof target.error === 'string' ? target.error : JSON.stringify(target.error)
}

function jobFailed(target) {
  return Boolean(target && ['FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'].includes(target.status))
}

async function loadImages() {
  images.value = await api.images(props.projectId)
}

async function loadTemplates() {
  templates.value = await api.templates(props.projectId)
}

async function loadNodes() {
  nodes.value = await api.nodes()
}

async function loadResources() {
  resources.value = await api.resources(props.projectId)
}

async function refreshAudit(page = auditPage.value) {
  const request = ++auditRequest
  auditLoading.value = true
  auditError.value = ''
  try {
    const data = await api.auditLogs(props.projectId, page)
    if (request !== auditRequest) return
    auditPage.value = data.page
    auditLogs.value = data.items
    auditTotal.value = data.total
  } catch (failure) {
    if (request === auditRequest) auditError.value = failure.message
  } finally {
    if (request === auditRequest) auditLoading.value = false
  }
}

async function refreshSettings() {
  if (settingsLoading.value) return
  settingsLoading.value = true
  settingsError.value = ''
  try {
    settings.value = await api.platformSettings()
  } catch (failure) {
    settingsError.value = failure.message
  } finally {
    settingsLoading.value = false
  }
}

function settingValue(value, unit) {
  if (unit === 'optional-bytes' && !value) return '未启用'
  if (!['bytes', 'optional-bytes'].includes(unit)) return value + { seconds: ' 秒', times: ' 次', characters: ' 个字符' }[unit]
  const [scale, suffix] = [[1024 ** 3, 'GiB'], [1024 ** 2, 'MiB'], [1024, 'KiB'], [1, 'B']]
    .find(([factor]) => value >= factor) || [1, 'B']
  return `${new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value / scale)} ${suffix}`
}

async function loadUsers() {
  users.value = await api.users()
}

async function registerUser() {
  if (busy.value) return
  busy.value = '新建账号'
  userError.value = ''
  try {
    const created = await api.createUser(userForm.value)
    users.value = [...users.value, created]
    userForm.value = { username: '', password: '', display_name: '', role: 'viewer' }
    userDialog.value.close()
    notice.value = '已创建账号 ' + created.username
  } catch (failure) {
    userError.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function toggleUser(row) {
  if (busy.value || row.id === props.user.id) return
  const enabling = !row.is_active
  const action = enabling ? '启用账号' : '停用账号'
  if (!await confirmAction(`账号 ${row.username} ${enabling ? '将恢复登录权限。' : '及其现有会话将失去访问权限。'}`, {
    title: action, confirmLabel: action,
  })) return
  busy.value = action
  error.value = ''
  try {
    const updated = await api.updateUser(row.id, { is_active: enabling })
    users.value = users.value.map(user => user.id === updated.id ? updated : user)
    notice.value = action + '已生效'
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function loadAll() {
  if (!isAdmin.value) return
  loading.value = true
  error.value = ''
  try {
    await loadImages()
    await loadTemplates()
    await loadNodes()
    await loadResources()
    await loadUsers()
    if (section.value === 'audit') await refreshAudit()
    if (section.value === 'settings') await refreshSettings()
  } catch (e) {
    error.value = e.status === 403 ? `权限不足（仅管理员可访问）：${e.message}` : e.message
  } finally {
    loading.value = false
  }
}

async function imageRegistered(image) {
  error.value = ''
  imageQuery.value = ''
  notice.value = `镜像 #${image.id} ${image.name} 已登记（未实测验证）`
  try {
    await loadImages()
  } catch (e) {
    error.value = e.message
  }
}

function verifyImage(image) {
  probeTarget.value = image
  probeNode.value = suitableProbeNodes.value[0]?.id || ''
  error.value = ''
  imageProbeDialog.value.showModal()
}

async function runImageProbe() {
  if (!probeNode.value || !probeTarget.value || busy.value) return
  busy.value = '登记镜像验证任务'
  error.value = ''
  try {
    const response = await api.probeImage(props.projectId, probeTarget.value.id, { node_id: Number(probeNode.value) })
    imageProbeJob.value = response.job_id
    notice.value = '镜像实测任务 #' + response.job_id + ' 已提交'
    imageProbeDialog.value.close()
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function createTemplate() {
  error.value = ''
  notice.value = ''
  if (!templateForm.value.name.trim() || !templateForm.value.os_image_id) {
    error.value = '模板名称与系统镜像为必填'
    return
  }
  if (dataDisk.value.fs_type && (!/^\/[a-zA-Z0-9][a-zA-Z0-9._-]{0,40}$/.test(dataDisk.value.mount_point) ||
    !Number.isInteger(dataDisk.value.gib) || dataDisk.value.gib < 1 || dataDisk.value.gib > 100)) {
    error.value = '数据盘需要 1 至 100 GiB 的容量和单层绝对挂载点，例如 /data。'
    return
  }
  busy.value = '创建环境模板'
  try {
    const body = {
      name: templateForm.value.name.trim(),
      os_image_id: Number(templateForm.value.os_image_id),
      backend: templateForm.value.backend,
      vcpu: Number(templateForm.value.vcpu),
      memory_mb: Number(templateForm.value.memory_mb),
      disk_gb: Number(templateForm.value.disk_gb),
      cpu_model: templateForm.value.cpu_model,
      init: {},
    }
    if (templateForm.value.timezone || templateForm.value.swappiness !== '') {
      const systemProfile = { version: 1 }
      if (templateForm.value.timezone.trim()) systemProfile.timezone = templateForm.value.timezone.trim()
      if (templateForm.value.swappiness !== '') systemProfile.vm_swappiness = Number(templateForm.value.swappiness)
      if (templateForm.value.startupRepairs !== '') systemProfile.startup_repairs = Number(templateForm.value.startupRepairs)
      body.init.system_profile = systemProfile
    }
    if (dataDisk.value.fs_type) body.init.data_disk = { ...dataDisk.value }
    if (enforceSelinux.value && rockyRelease.value) body.init.security = { selinux_mode: 'enforcing' }
    if (offlinePackages.value.length) body.init.offline_packages = {
      version: 1, ...(rockyRelease.value ? { rocky_release: rockyRelease.value } : { ubuntu_release: offlineForm.value.release }),
      packages: offlinePackages.value.map(({ artifact_id, sha256, source, license }) => ({ artifact_id, sha256, source, license })),
    }
    const created = await api.createTemplate(props.projectId, body)
    notice.value = `模板 #${created.id} ${created.name} 已创建`
    templateForm.value = { name: '', os_image_id: '', backend: 'kvm', vcpu: 2, memory_mb: 2048, disk_gb: 20, cpu_model: '', timezone: '', swappiness: '', startupRepairs: '' }
    dataDisk.value = { fs_type: '', mount_point: '/data', gib: 5 }
    await loadTemplates()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function duplicateTemplate(t) {
  error.value = ''
  notice.value = ''
  busy.value = `复制模板 ${t.name}`
  try {
    const clone = await api.duplicateTemplate(props.projectId, t.id, '')
    notice.value = `已复制为 #${clone.id} ${clone.name}（version ${clone.version}）`
    await loadTemplates()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function syncNode(node) {
  error.value = ''
  notice.value = ''
  busy.value = `同步节点 ${node.name} 能力`
  try {
    const data = await api.syncNode(node.id)
    notice.value = `节点 ${data.name} 已同步：arch=${data.arch} · kvm=${data.capabilities && data.capabilities.kvm ? '是' : '否'}`
    await loadNodes()
    await loadResources()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function reconcileNode(node) {
  if (!await confirmAction(`对账节点 ${node.name}：将比对数据库与实际域列表，缺失的域会被标记 ERROR。确认执行？`)) return
  error.value = ''
  notice.value = ''
  busy.value = `对账节点 ${node.name}`
  job.value = null
  reconciliation.value = null
  try {
    const data = await api.reconcileNode(node.id, props.projectId)
    job.value = await waitJob(data.job_id, { timeoutMs: 600000, intervalMs: 2000 })
    if (jobFailed(job.value)) {
      error.value = `对账任务失败：${jobErrorText(job.value) || job.value.status}`
    } else {
      reconciliation.value = { nodeId: node.id, ...(job.value.result || {}) }
    }
    await loadNodes()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function changeAdmission(node) {
  if (busy.value) return
  const enabling = !node.enabled
  const action = enabling ? '恢复节点准入' : '暂停节点准入'
  if (!await confirmAction(enabling ? `${node.name} 可接收符合条件的新沙箱。` : `${node.name} 将停止接收新的沙箱，现有沙箱仍可操作。`, {
    title: action, confirmLabel: action,
  })) return
  busy.value = action
  error.value = ''
  try {
    const updated = await api.updateNodeAdmission(node.id, enabling)
    nodes.value = nodes.value.map(row => row.id === updated.id ? updated : row)
    notice.value = `${action}已生效`
    await loadResources()
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = ''
  }
}

async function triggerReap() {
  if (!await confirmAction('触发过期沙箱清理：将删除已过期与清理失败的沙箱及其网络/磁盘，确认执行？')) return
  error.value = ''
  notice.value = ''
  busy.value = '触发清理策略'
  job.value = null
  try {
    const data = await api.reap(props.projectId)
    job.value = await waitJob(data.job_id, { timeoutMs: 1800000, intervalMs: 3000 })
    if (jobFailed(job.value)) {
      error.value = `清理任务失败：${jobErrorText(job.value) || job.value.status}`
    } else {
      notice.value = job.value.result?.busy ? '已有清理任务在运行。' : `清理完成，已检查 ${job.value.result?.processed || 0} 个沙箱。`
    }
    await loadResources()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

function imageName(id) {
  const image = images.value.find((i) => i.id === id)
  return image ? image.name : `#${id}`
}

onMounted(loadAll)
watch(section, value => {
  if (!isAdmin.value) return
  if (value === 'audit') refreshAudit(1)
  if (value === 'settings') refreshSettings()
})
</script>

<template>
  <div>
    <PageHeader title="系统管理" description="维护项目执行所需的节点、镜像、模板与访问权限。">
      <template #actions><button :disabled="!isAdmin || loading" @click="loadAll">刷新</button></template>
    </PageHeader>

    <div v-if="!isAdmin" class="card">
      <h3>需要管理员权限</h3>
      <p class="muted">
        当前账号 {{ user ? `${user.username}（${user.role}）` : '未登录' }} 无权访问系统管理。
        系统镜像、环境模板、执行节点、清理策略与用户列表仅对 admin 角色开放。
      </p>
    </div>

    <template v-else>
      <nav class="section-nav" aria-label="系统管理栏目">
        <button v-for="item in sections" :key="item.id" :aria-pressed="section === item.id" @click="chooseSection(item.id)">{{ item.label }}</button>
      </nav>
      <dialog ref="nodeDialog" class="confirm-dialog" aria-labelledby="node-create-title" @close="nodeForm.agent_token = ''">
        <form class="dialog-form" @submit.prevent="registerNode">
          <h2 id="node-create-title">登记执行节点</h2>
          <label for="node-name">节点名称</label><input id="node-name" v-model.trim="nodeForm.name" required maxlength="128" />
          <label for="node-endpoint">已配置的 Agent 端点</label><input id="node-endpoint" v-model.trim="nodeForm.endpoint" required placeholder="unix:///run/vvp/agent.sock" />
          <label for="node-relay">授权中继地址（可选）</label><input id="node-relay" v-model.trim="nodeForm.relay_host" />
          <label for="node-token">Agent 令牌（TCP 必填）</label><input id="node-token" v-model="nodeForm.agent_token" type="password"
            autocomplete="off" :required="nodeForm.endpoint.startsWith('tcp://')" :minlength="nodeForm.endpoint.startsWith('tcp://') ? 16 : undefined" />
          <p class="muted">Agent 应由管理员在专用节点安装。登记后的节点仍需同步其实际能力。</p>
          <p v-if="nodeError" class="inline-error" role="alert">{{ nodeError }}</p>
          <div class="dialog-actions"><button type="button" :disabled="submittingNode" @click="nodeDialog.close()">取消</button>
            <button class="primary" :disabled="submittingNode">登记节点</button></div>
        </form>
      </dialog>
      <p v-if="error" class="inline-error" role="alert">错误：{{ error }}</p>
      <p v-if="notice" class="muted">{{ notice }}</p>
      <p v-if="busy" class="muted">{{ busy }}…</p>
      <p v-if="loading" class="muted">加载中…</p>

      <div v-if="job" class="card" style="padding: 10px 16px">
        <div class="row">
          <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: job.id } }">{{ jobLabel(job.type) }} #{{ job.id }}</RouterLink>
          <StatusBadge :status="job.status" />
          <span class="muted" v-if="job.stage && !job.finished_at">{{ jobStage(job) }}</span>
          <span class="muted" v-if="job.progress !== undefined && job.progress !== null">{{ job.progress }}%</span>
        </div>
        <pre v-if="jobFailed(job) && jobErrorText(job)" style="color: #fca5a5">{{ jobErrorText(job) }}</pre>
      </div>

      <div v-show="section === 'images'" class="card">
        <header class="image-workspace-header">
          <h3>系统镜像</h3>
          <button class="primary" type="button" :disabled="!!busy" @click="imageRegistration.open()">登记镜像</button>
        </header>
        <ImageRegistrationDialog ref="imageRegistration" :project-id="projectId" @created="imageRegistered" />
        <div v-if="images.length" class="toolbar">
          <div class="row">
            <label for="image-filter">搜索镜像</label>
            <input id="image-filter" v-model="imageQuery" class="image-filter" type="search" placeholder="名称、编号、文件名或架构" />
          </div>
        </div>
        <p v-if="imageProbeJob" class="operation-summary" role="status">
          <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: imageProbeJob } }">打开镜像实测任务 #{{ imageProbeJob }}</RouterLink>
        </p>
        <dialog ref="imageProbeDialog" class="confirm-dialog" aria-labelledby="image-probe-title">
          <form class="dialog-form" @submit.prevent="runImageProbe">
            <h2 id="image-probe-title">实测系统镜像</h2>
            <p v-if="probeTarget?.backend === 'tcg'">在已获准的隔离 ARM64 TCG 节点核对镜像、启动、SSH、采集与清理。实测结果仅用于功能诊断。</p>
            <p v-else>在同架构 KVM 节点中创建隔离 Guest，核对摘要、启动、SSH、采集结果与清理状态。</p>
            <label for="probe-node">执行节点</label>
            <select id="probe-node" v-model="probeNode" required>
              <option value="">选择已同步节点</option><option v-for="node in suitableProbeNodes" :key="node.id" :value="node.id">{{ node.name }}</option>
            </select>
            <p v-if="!suitableProbeNodes.length" class="muted">{{ probeTarget?.backend === 'tcg' ? '当前没有在线且已同步的隔离 ARM64 TCG 节点。' : '当前没有已同步的同架构 KVM 节点。' }}</p>
            <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
            <div class="dialog-actions"><button type="button" @click="imageProbeDialog.close()">取消</button>
              <button class="primary" :disabled="!probeNode || Boolean(busy)">运行镜像实测</button></div>
          </form>
        </dialog>
        <DataTable v-if="filteredImages.length" class="image-table" label="系统镜像记录">
          <colgroup>
            <col class="image-id-col" /><col /><col class="image-meta-col" span="3" />
            <col class="image-file-col" /><col class="image-proof-col" /><col class="image-action-col" />
          </colgroup>
          <thead><tr><th scope="col">ID</th><th scope="col">名称</th><th scope="col">架构</th><th scope="col">系统版本</th><th scope="col">后端</th><th scope="col">文件名</th><th scope="col">实测验证</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="image in filteredImages" :key="image.id">
              <td>{{ image.id }}</td>
              <td>{{ image.name }}</td>
              <td>{{ image.arch }}</td>
              <td class="muted">{{ image.os_version }}</td>
              <td>{{ image.backend }}</td>
              <td class="muted">{{ image.path }}<br />{{ image.format }}</td>
              <td>
                <span class="badge" :class="image.verified ? 'PENDING' : 'DEGRADED'">{{ image.verification?.method === 'agent_boot' ? '系统验证记录' : image.verification?.method === 'invalidated_agent_boot' ? '实测证据已失效' : image.verified ? '历史人工记录' : '未验证' }}</span>
                <div v-if="image.verification?.method === 'invalidated_agent_boot'" class="muted">
                  {{ image.verification.reason === 'IMAGE_DIGEST_MISMATCH' ? '节点文件摘要与登记不一致' : '节点上缺少登记镜像或格式已变化' }} · 实测任务 #{{ image.verification.job_id }}
                </div>
                <div v-else-if="image.verification?.method === 'agent_boot'" class="image-proof-links">
                  <span v-if="image.backend === 'tcg'" class="muted">仅限 ARM64 功能诊断</span>
                  <RouterLink v-if="image.verification.job_id" :to="{ name: 'jobs', params: { projectId, jobId: image.verification.job_id } }">实测任务 #{{ image.verification.job_id }}</RouterLink>
                  <RouterLink v-if="image.verification.guest_snapshot_id" :to="{ name: 'environment-detail', params: { projectId, snapshotId: image.verification.guest_snapshot_id } }">实测快照 #{{ image.verification.guest_snapshot_id }}</RouterLink>
                </div>
                <div class="muted" v-else-if="image.verification?.note">{{ image.verification.note }}</div>
              </td>
              <td>
                <button :disabled="!!busy" @click="verifyImage(image)">运行实测</button>
              </td>
            </tr>
          </tbody>
        </DataTable>
        <StatePanel v-else-if="!loading && images.length" title="没有匹配的镜像">
          <button type="button" @click="imageQuery = ''">清除搜索</button>
        </StatePanel>
        <StatePanel v-else-if="!loading" title="暂无系统镜像" detail="从已授权执行节点登记镜像文件。" />
      </div>

      <div v-show="section === 'templates'" class="card">
        <h3>环境模板</h3>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>名称</th><th>版本</th><th>镜像</th><th>后端</th><th>vCPU</th><th>内存</th><th>磁盘</th><th>CPU 型号</th><th>操作</th></tr>
            <tr v-for="t in templates" :key="t.id">
              <td>{{ t.id }}</td>
              <td>{{ t.name }}<div v-if="t.init?.offline_packages" class="muted">{{ t.init.offline_packages.rocky_release ? 'Rocky Linux ' + t.init.offline_packages.rocky_release : 'Ubuntu ' + t.init.offline_packages.ubuntu_release }} · {{ t.init.offline_packages.packages.length }} 项离线依赖</div></td>
              <td>v{{ t.version || 1 }}</td>
              <td>{{ imageName(t.os_image_id) }}</td>
              <td>{{ t.backend }}</td>
              <td>{{ t.vcpu }}</td>
              <td>{{ t.memory_mb }} MiB</td>
              <td>{{ t.disk_gb }} GiB</td>
              <td class="muted">{{ t.cpu_model || '按基线自动生成' }}</td>
              <td><button :disabled="!!busy" @click="duplicateTemplate(t)">复制为新版本</button></td>
            </tr>
          </table>
          <p v-if="!templates.length" class="muted">暂无环境模板</p>
        </div>

        <div class="template-heading"><h4>新建模板</h4>
          <button class="primary" :disabled="!!busy" @click="createTemplate">创建模板</button>
        </div>
        <div class="template-fields">
          <label>模板名称<input v-model="templateForm.name" maxlength="160" /></label>
          <label>系统镜像<select v-model="templateForm.os_image_id" aria-label="模板系统镜像">
            <option value="">选择系统镜像</option>
            <option v-for="image in images" :key="image.id" :value="image.id">
              {{ image.name }}（{{ image.arch }} · {{ image.verified ? '已验证' : '未验证' }}）
            </option>
          </select></label>
          <label>后端<select v-model="templateForm.backend">
            <option value="kvm">kvm</option>
            <option value="tcg">tcg</option>
          </select></label>
          <label>vCPU<input v-model.number="templateForm.vcpu" type="number" min="1" max="64" /></label>
          <label>内存（MiB）<input v-model.number="templateForm.memory_mb" type="number" min="512" max="262144" /></label>
          <label>系统盘（GiB）<input v-model.number="templateForm.disk_gb" type="number" min="5" max="2048" /></label>
        </div>
        <details class="template-details">
          <summary>Guest 系统参数与数据盘</summary>
          <div class="template-fields">
            <label>CPU 型号<input v-model="templateForm.cpu_model" placeholder="按基线自动生成" /></label>
            <label>Guest 时区<input v-model.trim="templateForm.timezone" placeholder="例如 Asia/Shanghai" /></label>
            <label>Guest vm.swappiness<input v-model.number="templateForm.swappiness" type="number" min="0" max="100" placeholder="0–100" /></label>
            <label>启动后自动校正
              <select v-model.number="templateForm.startupRepairs" aria-label="启动后自动校正" :disabled="!templateForm.timezone && templateForm.swappiness === ''">
                <option value="">关闭</option><option :value="1">每个沙箱最多 1 次</option><option :value="2">每个沙箱最多 2 次</option>
              </select>
            </label>
            <label>数据盘文件系统<select v-model="dataDisk.fs_type"><option value="">不添加</option><option value="ext4">ext4</option><option value="xfs">XFS</option></select></label>
            <label v-if="dataDisk.fs_type">数据盘大小（GiB）<input v-model.number="dataDisk.gib" type="number" min="1" max="100" /></label>
            <label v-if="dataDisk.fs_type">数据盘挂载点<input v-model.trim="dataDisk.mount_point" maxlength="41" /></label>
            <label v-if="rockyRelease" class="selinux-option"><input v-model="enforceSelinux" type="checkbox" />要求 SELinux Enforcing</label>
          </div>
          <p v-if="dataDisk.fs_type === 'xfs'" class="muted">XFS 需要镜像内已有 xfsprogs，或登记兼容的离线包及所需依赖。</p>
        </details>
        <details class="template-details">
          <summary>{{ rockyRelease ? 'Rocky Linux' : 'Ubuntu' }} 离线依赖</summary>
          <form class="row" @submit.prevent="findOfflinePackages">
            <span v-if="rockyRelease">Rocky Linux {{ rockyRelease }}</span>
            <label v-else for="offline-ubuntu">目标版本</label>
            <select v-if="!rockyRelease" id="offline-ubuntu" v-model="offlineForm.release"><option>22.04</option><option>24.04</option></select>
            <input v-model.trim="offlineForm.query" :aria-label="'查找离线 ' + offlineKind" placeholder="文件名或制品编号" />
            <button :disabled="offlineBusy">查找离线制品</button>
          </form>
          <form class="row" @submit.prevent="addOfflinePackage">
            <select v-model.number="offlineForm.artifactId" aria-label="环境依赖制品" required>
              <option value="">选择分析成功的 {{ offlineKind }}</option>
              <option v-for="pkg in offlineMatches" :key="pkg.id" :value="pkg.id">{{ pkg.name }} · #{{ pkg.id }}</option>
            </select>
            <input v-model.trim="offlineForm.source" aria-label="离线依赖来源" placeholder="HTTPS 来源" type="url" required />
            <input v-model.trim="offlineForm.license" aria-label="离线依赖许可证" placeholder="许可证标识" maxlength="80" required />
            <button :disabled="!offlineForm.artifactId">加入离线清单</button>
          </form>
          <p v-if="offlineError" class="inline-error" role="alert">{{ offlineError }}</p>
          <ul v-if="offlinePackages.length">
            <li v-for="(item, index) in offlinePackages" :key="item.artifact_id" class="row">
              <span>{{ item.name }}</span><code>{{ item.sha256.slice(0, 12) }}</code><span>{{ item.license }}</span>
              <button type="button" class="text-button" :aria-label="'移除 ' + item.name" @click="offlinePackages.splice(index, 1)">移除</button>
            </li>
          </ul>
        </details>
      </div>

      <section v-show="section === 'nodes'" class="surface" aria-labelledby="execution-nodes-heading">
        <header class="section-heading"><h2 id="execution-nodes-heading">执行节点</h2><button class="primary" @click="nodeDialog.showModal()">登记执行节点</button></header>
        <StatePanel v-if="!nodes.length && loading" kind="loading" title="正在读取执行节点" />
        <StatePanel v-else-if="!nodes.length" title="暂无执行节点" />
        <article v-for="node in nodes" :key="node.id" class="admin-node">
          <div class="admin-node-header">
            <div><div class="row"><h3>{{ node.name }}</h3><small class="muted mono">#{{ node.id }}</small>
              <StatusBadge :status="node.enabled ? node.status : 'DEGRADED'" :label="node.enabled ? undefined : '暂停准入'" /></div>
              <p class="muted"><code>{{ node.endpoint }}</code></p></div>
            <div class="row">
              <button :disabled="!!busy" @click="syncNode(node)">同步能力</button>
              <button :disabled="!!busy" @click="reconcileNode(node)">对账</button>
              <button :disabled="!!busy" @click="changeAdmission(node)">{{ node.enabled ? '暂停准入' : '恢复准入' }}</button>
            </div>
          </div>
          <section v-if="reconciliation?.nodeId === node.id" class="surface node-reconciliation" aria-label="节点对账结果">
            <h4>节点对账结果</h4>
            <p role="status">缺失域 {{ reconciliation.missing?.length || 0 }} · 孤儿域 {{ reconciliation.orphans?.length || 0 }} · 待清理沙箱 {{ reconciliation.pending_cleanup?.length || 0 }}</p>
            <dl v-if="reconciliation.missing?.length || reconciliation.orphans?.length ||
              reconciliation.orphan_overlays?.length || reconciliation.orphan_networks?.length">
              <template v-for="[key, title] in [['missing', '缺失域'], ['orphans', '孤儿域'],
                ['orphan_overlays', '未登记覆盖盘'], ['orphan_networks', '未登记网络']]" :key="key">
                <template v-if="reconciliation[key]?.length">
                  <dt>{{ title }}</dt>
                  <dd v-for="name in reconciliation[key]" :key="name"><code>{{ name }}</code></dd>
                </template>
              </template>
            </dl>
            <ul v-if="reconciliation.pending_cleanup?.length">
              <li v-for="item in reconciliation.pending_cleanup" :key="item.sandbox_id">
                <RouterLink :to="{ name: 'sandbox-detail', params: { projectId: item.project_id, sandboxId: item.sandbox_id } }">沙箱 #{{ item.sandbox_id }}</RouterLink>
                · {{ item.domain_present ? '域仍存在' : '未观测到域' }}
                · {{ { PENDING: '待清理', FAILED: '清理失败' }[item.cleanup_status] || (item.manual_recovery ? '需人工恢复' : '清理中') }}
              </li>
            </ul>
          </section>
          <dl class="admin-node-facts">
            <div><dt>架构</dt><dd>{{ node.arch || node.capabilities?.arch || '待同步' }}</dd></div>
            <div><dt>KVM</dt><dd>{{ node.capabilities?.kvm ? '可用' : '未确认可用' }}</dd></div>
            <div><dt>内存上限</dt><dd>{{ node.capabilities?.limits?.max_memory_mb ? node.capabilities.limits.max_memory_mb + ' MiB' : '待同步' }}</dd></div>
            <div><dt>最近同步</dt><dd>{{ formatTime(node.capabilities?.capabilities_synced_at || node.last_seen_at) }}</dd></div>
          </dl>
          <details class="admin-node-details">
            <summary>查看执行能力</summary>
            <dl class="admin-node-facts">
              <div><dt>vCPU / 域上限</dt><dd>{{ node.capabilities?.limits?.max_vcpu || '—' }} / {{ node.capabilities?.limits?.max_domains || '—' }}</dd></div>
              <div><dt>TCG 架构</dt><dd>{{ node.capabilities?.tcg_arches?.join('、') || '—' }}</dd></div>
              <div><dt>CPU 基线</dt><dd>{{ node.capabilities?.allowed_cpu_baselines?.join('、') || '—' }}</dd></div>
              <div><dt>可选 CPU 型号</dt><dd>{{ node.capabilities?.allowed_cpu_models?.length ?? '—' }}</dd></div>
              <div><dt>允许镜像</dt><dd>{{ node.capabilities?.allowed_images?.join('、') || '—' }}</dd></div>
              <div><dt>中继端口 / 单域上限</dt><dd>{{ node.capabilities?.relay_port_range?.join('–') || '—' }} / {{ node.capabilities?.max_relays_per_domain ?? '—' }}</dd></div>
            </dl>
          </details>
        </article>
      </section>

      <ProjectAdministration v-if="section === 'project'" :key="projectId" :project-id="projectId" :users="users" />

      <div v-show="section === 'resources'" class="card">
        <h3>项目资源</h3>
        <div v-if="resources" style="overflow-x: auto">
          <table>
            <tr><th>预留状态</th><th>数量</th><th>vCPU</th><th>内存</th><th>磁盘</th></tr>
            <tr v-for="row in resources.reservations" :key="row.state">
              <td>{{ row.state }}</td>
              <td>{{ row.count }}</td>
              <td>{{ row.vcpu }}</td>
              <td>{{ row.memory_mb }} MiB</td>
              <td>{{ row.disk_gb }} GiB</td>
            </tr>
          </table>
          <p v-if="!(resources.reservations || []).length" class="muted">当前项目暂无资源预留</p>
          <p class="muted">启用节点：{{ (resources.nodes || []).map((n) => `${n.name}(${n.status || 'UNKNOWN'})`).join('、') || '无' }}</p>
        </div>
        <p v-else class="muted">加载中…</p>

        <h4>清理策略</h4>
        <div class="row">
          <button :disabled="!!busy" @click="triggerReap">立即清理过期沙箱</button>
          <span class="muted">清理过期沙箱与清理失败残留；执行为后台任务，结果在任务结果中返回。</span>
        </div>
      </div>

      <section v-if="section === 'audit'" class="surface" aria-labelledby="admin-audit-title" :aria-busy="auditLoading">
        <header class="section-heading">
          <h2 id="admin-audit-title">审计日志</h2>
          <button :disabled="auditLoading" @click="refreshAudit()">刷新审计</button>
        </header>
        <StatePanel v-if="auditError" kind="error" title="无法读取审计日志" :detail="auditError" />
        <StatePanel v-else-if="auditLoading" kind="loading" title="正在读取审计日志" />
        <div v-else-if="auditLogs.length" class="data-table admin-audit-table" role="region" aria-label="审计记录" tabindex="0">
          <table>
            <tr><th>ID</th><th>用户</th><th>动作</th><th>对象</th><th>详情</th><th>时间</th></tr>
            <tr v-for="log in auditLogs" :key="log.id">
              <td>{{ log.id }}</td>
              <td>{{ log.username }}</td>
              <td>{{ log.action }}</td>
              <td class="muted">{{ log.object_type }} #{{ log.object_id || '-' }}</td>
              <td class="muted">{{ log.detail ? JSON.stringify(log.detail).slice(0, 200) : '-' }}</td>
              <td class="muted"><time :datetime="log.created_at">{{ formatTime(log.created_at, { includeSeconds: true }) }}</time></td>
            </tr>
          </table>
        </div>
        <StatePanel v-else title="暂无审计日志" />
        <nav v-if="auditTotal > auditPageSize && !auditError" class="pagination" aria-label="审计分页">
          <span>共 {{ auditTotal }} 条 · 第 {{ auditPage }} 页</span>
          <button :disabled="auditLoading || auditPage === 1" @click="refreshAudit(auditPage - 1)">上一页</button>
          <button :disabled="auditLoading || auditPage * auditPageSize >= auditTotal" @click="refreshAudit(auditPage + 1)">下一页</button>
        </nav>
      </section>

      <section v-if="section === 'settings'" class="surface" aria-labelledby="admin-settings-title" :aria-busy="settingsLoading">
        <header class="section-heading">
          <div><h2 id="admin-settings-title">平台设置</h2><p>当前控制面生效的部署配置。</p></div>
          <button :disabled="settingsLoading" @click="refreshSettings">刷新配置</button>
        </header>
        <StatePanel v-if="settingsError" kind="error" title="无法读取平台设置" :detail="settingsError" />
        <StatePanel v-else-if="settingsLoading" kind="loading" title="正在读取平台设置" />
        <div v-else-if="settings" class="admin-settings-grid">
          <section v-for="group in settingsGroups" :key="group.id" class="admin-node" :aria-label="group.title">
            <h3>{{ group.title }}</h3>
            <dl class="admin-node-facts">
              <div v-for="[key, label, unit] in group.fields" :key="key">
                <dt>{{ label }}</dt><dd>{{ settingValue(settings[group.id][key], unit) }}</dd>
              </div>
            </dl>
          </section>
        </div>
      </section>

      <div v-show="section === 'users'" class="card">
        <div class="row"><h3>用户列表</h3><button class="primary" type="button" @click="userDialog.showModal()">新建账号</button></div>
        <dialog ref="userDialog" class="confirm-dialog" aria-labelledby="admin-user-title" @close="userForm.password = ''; userError = ''">
          <form class="dialog-form" @submit.prevent="registerUser">
            <h2 id="admin-user-title">新建平台账号</h2>
            <label for="admin-user-name">用户名</label><input id="admin-user-name" v-model.trim="userForm.username" required minlength="3" maxlength="64" />
            <label for="admin-user-display">显示名</label><input id="admin-user-display" v-model.trim="userForm.display_name" maxlength="128" />
            <label for="admin-user-role">账号角色</label>
            <select id="admin-user-role" v-model="userForm.role">
              <option value="viewer">查看者</option><option value="delivery">交付人员</option>
              <option value="engineer">工程师</option><option value="admin">管理员</option>
            </select>
            <label for="admin-user-password">初始密码</label><input id="admin-user-password" type="password" minlength="10" maxlength="256" v-model="userForm.password" autocomplete="new-password" required />
            <p v-if="userError" role="alert" class="inline-error">{{ userError }}</p>
            <div class="dialog-actions"><button type="button" @click="userDialog.close()" :disabled="!!busy">取消</button>
              <button class="primary" :disabled="!!busy">创建账号</button></div>
          </form>
        </dialog>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>用户名</th><th>显示名</th><th>角色</th><th>启用</th><th>操作</th></tr>
            <tr v-for="u in users" :key="u.id">
              <td>{{ u.id }}</td>
              <td>{{ u.username }}</td>
              <td>{{ u.display_name }}</td>
              <td>{{ u.role }}</td>
              <td>{{ u.is_active ? '是' : '否' }}</td>
              <td><button v-if="u.id !== user.id" type="button" :disabled="!!busy" @click="toggleUser(u)">{{ u.is_active ? '停用' : '启用' }}</button>
                <span v-else class="muted">当前账号</span></td>
            </tr>
          </table>
          <p v-if="!users.length" class="muted">暂无用户</p>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.admin-node { padding: var(--space-4); overflow-wrap: anywhere; }
.admin-node + .admin-node { border-top: 1px solid var(--line); }
.admin-node-header { display: flex; justify-content: space-between; flex-wrap: wrap; gap: var(--space-3); }
.admin-node-header > div { min-width: 0; }
.admin-node-facts { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(132px, 100%), 1fr)); gap: var(--space-3); margin-block: var(--space-4); }
.admin-node-facts dt { color: var(--muted); font-size: 12px; }
.admin-node-facts dd { margin: 4px 0 0; }
.admin-node-details summary { cursor: pointer; color: var(--brand-text); }
.node-reconciliation { padding: var(--space-3); overflow-wrap: anywhere; }
.admin-audit-table table { min-width: 46rem; }
.admin-audit-table td:is(:first-child, :nth-child(2), :last-child) { white-space: nowrap; overflow-wrap: normal; }
.admin-settings-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(18rem, 100%), 1fr)); gap: var(--space-3); }
.admin-settings-grid .admin-node { border: 1px solid var(--line); border-radius: var(--r); }
.admin-settings-grid h3 { margin: 0; }
.admin-settings-grid .admin-node-facts { margin-bottom: 0; }
.image-workspace-header { display: flex; align-items: center; justify-content: space-between; gap: var(--space-2); margin-bottom: var(--space-3); }
.image-workspace-header h3 { margin: 0; }
.image-filter { width: min(17rem, 100%); }
.image-table :deep(table) { min-width: 58rem; table-layout: fixed; }
.image-id-col { width: 3.5rem; }
.image-meta-col { width: 5.5rem; }
.image-file-col { width: 13rem; }
.image-proof-col { width: 12rem; }
.image-action-col { width: 7rem; }
.image-table :deep(:is(td, th):is(:first-child, :nth-child(3), :nth-child(4), :nth-child(5), :last-child)) { white-space: nowrap; }
.image-table :deep(td:last-child button) { white-space: nowrap; }
.image-proof-links { display: flex; flex-wrap: wrap; gap: var(--space-1) var(--space-2); margin-top: var(--space-1); }
.template-heading { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); margin-block: var(--space-4) var(--space-3); }
.template-heading h4 { margin: 0; }
.template-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr)); gap: var(--space-3); }
.template-fields label { display: grid; gap: var(--space-1); min-width: 0; }
.template-fields :is(input, select) { width: 100%; min-width: 0; }
.template-fields .selinux-option { display: flex; align-items: center; gap: var(--space-2); align-self: end; min-height: 36px; }
.template-fields .selinux-option input { flex: 0 0 auto; width: auto; }
.template-details { border-top: 1px solid var(--line); padding-block: var(--space-3); margin-top: var(--space-2); }
.template-details summary { cursor: pointer; color: var(--brand-text); }
.template-details[open] summary { margin-bottom: var(--space-3); }
.template-details form + form { margin-top: var(--space-2); }
</style>

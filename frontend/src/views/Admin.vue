<script setup>
import { computed, onMounted, ref } from 'vue'
import { api, waitJob } from '../api'

const props = defineProps({ projectId: Number, user: Object })

const isAdmin = computed(() => Boolean(props.user && props.user.role === 'admin'))

const loading = ref(false)
const busy = ref('')
const error = ref('')
const notice = ref('')
const job = ref(null)

const images = ref([])
const templates = ref([])
const nodes = ref([])
const resources = ref(null)
const auditLogs = ref([])
const auditTotal = ref(0)
const users = ref([])

const imageForm = ref({ name: '', arch: 'x86_64', os_version: '', source: '', license: '', sha256: '', path: '', backend: 'kvm' })
const templateForm = ref({ name: '', os_image_id: '', backend: 'kvm', vcpu: 2, memory_mb: 2048, disk_gb: 20, cpu_model: '' })

const ARCHES = ['x86_64', 'aarch64', 'loongarch64', 'sw64', 'mips64', 'ppc64le', 's390x']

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

async function loadAudit() {
  const data = await api.auditLogs(props.projectId)
  auditLogs.value = data.items || data
  auditTotal.value = data.total || auditLogs.value.length
}

async function loadUsers() {
  users.value = await api.users()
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
    await loadAudit()
    await loadUsers()
  } catch (e) {
    error.value = e.status === 403 ? `权限不足（仅管理员可访问）：${e.message}` : e.message
  } finally {
    loading.value = false
  }
}

async function createImage() {
  error.value = ''
  notice.value = ''
  if (!imageForm.value.name.trim() || !imageForm.value.path.trim()) {
    error.value = '镜像名称与节点上的镜像路径为必填'
    return
  }
  busy.value = '登记系统镜像'
  try {
    const created = await api.createImage(props.projectId, { ...imageForm.value })
    notice.value = `镜像 #${created.id} ${created.name} 已登记（未实测验证）`
    imageForm.value = { name: '', arch: 'x86_64', os_version: '', source: '', license: '', sha256: '', path: '', backend: 'kvm' }
    await loadImages()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function verifyImage(image) {
  const ok = confirm(
    `确认镜像 ${image.name} 已在执行节点完成启动、SSH 与采集器实测？\n未实测就标记验证会使沙箱与复现结论失真。`
  )
  if (!ok) return
  error.value = ''
  notice.value = ''
  try {
    const evidence_ref = prompt('填写本次实测的证据路径或归档编号（必填）')?.trim()
    if (!evidence_ref) return
    const data = await api.verifyImage(props.projectId, image.id, {
      evidence_ref, checks: { boot: true, ssh: true, collector: true }
    })
    notice.value = `镜像 #${data.id} 已标记为实测验证（${(data.verification || {}).verified_by || ''}）`
    await loadImages()
  } catch (e) {
    error.value = e.message
  }
}

async function createTemplate() {
  error.value = ''
  notice.value = ''
  if (!templateForm.value.name.trim() || !templateForm.value.os_image_id) {
    error.value = '模板名称与系统镜像为必填'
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
      cpu_model: templateForm.value.cpu_model
    }
    const created = await api.createTemplate(props.projectId, body)
    notice.value = `模板 #${created.id} ${created.name} 已创建`
    templateForm.value = { name: '', os_image_id: '', backend: 'kvm', vcpu: 2, memory_mb: 2048, disk_gb: 20, cpu_model: '' }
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
  if (!confirm(`对账节点 ${node.name}：将比对数据库与实际域列表，缺失的域会被标记 ERROR。确认执行？`)) return
  error.value = ''
  notice.value = ''
  busy.value = `对账节点 ${node.name}`
  job.value = null
  try {
    const data = await api.reconcileNode(node.id)
    job.value = await waitJob(data.job_id, { timeoutMs: 600000, intervalMs: 2000 })
    if (jobFailed(job.value)) {
      error.value = `对账任务失败：${jobErrorText(job.value) || job.value.status}`
    } else {
      notice.value = `对账完成：${JSON.stringify(job.value.result || {})}`
    }
    await loadNodes()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function triggerReap() {
  if (!confirm('触发过期沙箱清理：将删除已过期与清理失败的沙箱及其网络/磁盘，确认执行？')) return
  error.value = ''
  notice.value = ''
  busy.value = '触发清理策略'
  job.value = null
  try {
    const data = await api.reap()
    job.value = await waitJob(data.job_id, { timeoutMs: 1800000, intervalMs: 3000 })
    if (jobFailed(job.value)) {
      error.value = `清理任务失败：${jobErrorText(job.value) || job.value.status}`
    } else {
      notice.value = `清理完成：${JSON.stringify(job.value.result || {})}`
    }
    await loadResources()
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = ''
  }
}

async function refreshAudit() {
  error.value = ''
  try {
    await loadAudit()
  } catch (e) {
    error.value = e.message
  }
}

function imageName(id) {
  const image = images.value.find((i) => i.id === id)
  return image ? image.name : `#${id}`
}

onMounted(loadAll)
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>系统管理</h2>
      <button :disabled="!isAdmin || loading" @click="loadAll">刷新</button>
    </div>

    <div v-if="!isAdmin" class="card">
      <h3>需要管理员权限</h3>
      <p class="muted">
        当前账号 {{ user ? `${user.username}（${user.role}）` : '未登录' }} 无权访问系统管理。
        系统镜像、环境模板、执行节点、清理策略与用户列表仅对 admin 角色开放。
      </p>
    </div>

    <template v-else>
      <p v-if="error" style="color: var(--fail)">错误：{{ error }}</p>
      <p v-if="notice" class="muted">{{ notice }}</p>
      <p v-if="busy" class="muted">{{ busy }}…</p>
      <p v-if="loading" class="muted">加载中…</p>

      <div v-if="job" class="card" style="padding: 10px 16px">
        <div class="row">
          <span class="muted">任务 #{{ job.id }} · {{ job.type }}</span>
          <span class="badge" :class="job.status">{{ job.status }}</span>
          <span class="muted" v-if="job.stage">{{ job.stage }}</span>
          <span class="muted" v-if="job.progress !== undefined && job.progress !== null">{{ job.progress }}%</span>
        </div>
        <pre v-if="jobErrorText(job)" style="color: #fca5a5">{{ jobErrorText(job) }}</pre>
      </div>

      <div class="card">
        <h3>系统镜像</h3>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>名称</th><th>架构</th><th>OS</th><th>后端</th><th>格式</th><th>节点路径</th><th>实测验证</th><th>操作</th></tr>
            <tr v-for="image in images" :key="image.id">
              <td>{{ image.id }}</td>
              <td>{{ image.name }}</td>
              <td>{{ image.arch }}</td>
              <td class="muted">{{ image.os_version }}</td>
              <td>{{ image.backend }}</td>
              <td>{{ image.format }}</td>
              <td class="muted">{{ image.path }}</td>
              <td>
                <span class="badge" :class="image.verified ? 'VERIFIED' : 'DEGRADED'">{{ image.verified ? '已验证' : '未验证' }}</span>
                <div class="muted" v-if="image.verification">{{ image.verification.note }}</div>
              </td>
              <td>
                <button :disabled="image.verified || !!busy" @click="verifyImage(image)">标记实测验证</button>
              </td>
            </tr>
          </table>
          <p v-if="!images.length" class="muted">暂无系统镜像</p>
        </div>
        <p class="muted">标记验证前必须在执行节点完成启动、SSH、采集器实测；未验证镜像禁止用于沙箱。</p>

        <h4>登记镜像</h4>
        <div class="row">
          <input v-model="imageForm.name" placeholder="名称" />
          <select v-model="imageForm.arch">
            <option v-for="arch in ARCHES" :key="arch" :value="arch">{{ arch }}</option>
          </select>
          <input v-model="imageForm.os_version" placeholder="OS 版本（如 ubuntu-22.04）" />
          <input v-model="imageForm.path" placeholder="节点上的镜像路径（必填）" style="min-width: 240px" />
          <select v-model="imageForm.backend">
            <option value="kvm">kvm</option>
            <option value="tcg">tcg</option>
          </select>
          <button class="primary" :disabled="!!busy" @click="createImage">登记</button>
        </div>
        <div class="row" style="margin-top: 8px">
          <input v-model="imageForm.source" placeholder="镜像来源（验证必填）" />
          <input v-model="imageForm.license" placeholder="许可证（验证必填）" />
          <input v-model.trim="imageForm.sha256" placeholder="镜像 SHA-256（验证必填）" />
        </div>
      </div>

      <div class="card">
        <h3>环境模板</h3>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>名称</th><th>版本</th><th>镜像</th><th>后端</th><th>vCPU</th><th>内存</th><th>磁盘</th><th>CPU 型号</th><th>操作</th></tr>
            <tr v-for="t in templates" :key="t.id">
              <td>{{ t.id }}</td>
              <td>{{ t.name }}</td>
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

        <h4>新建模板</h4>
        <div class="row">
          <input v-model="templateForm.name" placeholder="模板名称" />
          <select v-model="templateForm.os_image_id" style="min-width: 220px">
            <option value="">选择系统镜像</option>
            <option v-for="image in images" :key="image.id" :value="image.id">
              {{ image.name }}（{{ image.arch }} · {{ image.verified ? '已验证' : '未验证' }}）
            </option>
          </select>
          <select v-model="templateForm.backend">
            <option value="kvm">kvm</option>
            <option value="tcg">tcg</option>
          </select>
          <input v-model.number="templateForm.vcpu" type="number" min="1" max="64" style="width: 80px" />
          <span class="muted">vCPU</span>
          <input v-model.number="templateForm.memory_mb" type="number" min="512" max="262144" style="width: 100px" />
          <span class="muted">MiB</span>
          <input v-model.number="templateForm.disk_gb" type="number" min="5" max="2048" style="width: 90px" />
          <span class="muted">GiB</span>
          <input v-model="templateForm.cpu_model" placeholder="CPU 型号（可空）" />
          <button class="primary" :disabled="!!busy" @click="createTemplate">创建</button>
        </div>
      </div>

      <div class="card">
        <h3>执行节点</h3>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>名称</th><th>端点</th><th>状态</th><th>架构</th><th>KVM</th><th>能力</th><th>最后同步</th><th>操作</th></tr>
            <tr v-for="node in nodes" :key="node.id">
              <td>{{ node.id }}</td>
              <td>{{ node.name }}</td>
              <td class="muted">{{ node.endpoint }}</td>
              <td><span class="badge" :class="node.status">{{ node.status }}</span></td>
              <td>{{ node.arch || (node.capabilities || {}).arch || '-' }}</td>
              <td>{{ (node.capabilities || {}).kvm ? '是' : '否' }}</td>
              <td>
                <div class="muted">TCG 架构：{{ ((node.capabilities || {}).tcg_arches || []).join(', ') || '-' }}</div>
                <div class="muted">限制：vCPU {{ (((node.capabilities || {}).limits || {}).max_vcpu) || '-' }} · 内存 {{ (((node.capabilities || {}).limits || {}).max_memory_mb) || '-' }}MiB · 域数 {{ (((node.capabilities || {}).limits || {}).max_domains) || '-' }}</div>
                <div class="muted">relay 范围：{{ (((node.capabilities || {}).relay_port_range) || []).join(' - ') || '-' }} · 单域中继 {{ (node.capabilities || {}).max_relays_per_domain || '-' }}</div>
                <div class="muted">允许基线：{{ (((node.capabilities || {}).allowed_cpu_baselines) || []).join(', ') || '-' }}</div>
                <div class="muted">允许镜像：{{ (((node.capabilities || {}).allowed_images) || []).join(', ') || '-' }}</div>
                <div class="muted">CPU 型号数：{{ ((node.capabilities || {}).allowed_cpu_models || []).length }}</div>
              </td>
              <td class="muted">{{ (node.capabilities || {}).capabilities_synced_at || node.last_seen_at }}</td>
              <td>
                <button :disabled="!!busy" @click="syncNode(node)">同步能力</button>
                <button style="margin-left: 6px" :disabled="!!busy" @click="reconcileNode(node)">对账</button>
              </td>
            </tr>
          </table>
          <p v-if="!nodes.length" class="muted">暂无执行节点</p>
        </div>
      </div>

      <div class="card">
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

      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h3>审计日志</h3>
          <button @click="refreshAudit">刷新</button>
        </div>
        <p class="muted">最近 {{ auditLogs.length }} / {{ auditTotal }} 条</p>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>用户</th><th>动作</th><th>对象</th><th>详情</th><th>时间</th></tr>
            <tr v-for="log in auditLogs" :key="log.id">
              <td>{{ log.id }}</td>
              <td>{{ log.username }}</td>
              <td>{{ log.action }}</td>
              <td class="muted">{{ log.object_type }} #{{ log.object_id || '-' }}</td>
              <td class="muted">{{ log.detail ? JSON.stringify(log.detail).slice(0, 200) : '-' }}</td>
              <td class="muted">{{ log.created_at }}</td>
            </tr>
          </table>
          <p v-if="!auditLogs.length" class="muted">暂无审计日志</p>
        </div>
      </div>

      <div class="card">
        <h3>用户列表</h3>
        <div style="overflow-x: auto">
          <table>
            <tr><th>ID</th><th>用户名</th><th>显示名</th><th>角色</th><th>启用</th></tr>
            <tr v-for="u in users" :key="u.id">
              <td>{{ u.id }}</td>
              <td>{{ u.username }}</td>
              <td>{{ u.display_name }}</td>
              <td>{{ u.role }}</td>
              <td>{{ u.is_active ? '是' : '否' }}</td>
            </tr>
          </table>
          <p v-if="!users.length" class="muted">暂无用户</p>
        </div>
      </div>
    </template>
  </div>
</template>

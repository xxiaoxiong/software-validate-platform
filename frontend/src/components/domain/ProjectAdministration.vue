<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../../api'
import { confirmAction } from '../../app/confirm'
import StatePanel from '../ui/StatePanel.vue'

const props = defineProps({ projectId: Number, users: { type: Array, default: () => [] } })
const roles = { viewer: '查看者', delivery: '交付人员', engineer: '工程师' }
const limits = [
  { key: 'count', label: '沙箱数', max: 10000 }, { key: 'vcpu', label: 'vCPU', max: 1000000 },
  { key: 'memory_mb', label: '内存（MiB）', max: 1000000000 }, { key: 'disk_gb', label: '磁盘（GiB）', max: 1000000000 },
]
const members = ref([])
const quota = ref({})
const error = ref('')
const formError = ref('')
const notice = ref('')
const busy = ref(false)
const loaded = ref(false)
const dialog = ref(null)
const member = ref(null)
const form = ref({ user_id: '', role: 'viewer' })
const usersById = computed(() => new Map(props.users.map(user => [user.id, user])))
const candidates = computed(() => {
  const assigned = new Set(members.value.map(row => row.user_id))
  return props.users.filter(user => user.is_active && user.role !== 'admin' && !assigned.has(user.id))
})

async function load() {
  error.value = ''
  try {
    const [people, resources] = await Promise.all([api.members(props.projectId), api.resources(props.projectId)])
    members.value = people
    quota.value = { ...resources.sandbox_quota }
    loaded.value = true
  } catch (failure) {
    error.value = failure.message
  }
}

function open(subject = null) {
  member.value = subject
  form.value = { user_id: subject?.user_id || '', role: subject?.role || 'viewer' }
  formError.value = ''
  dialog.value.showModal()
}

async function saveMember() {
  if (busy.value) return
  busy.value = true
  formError.value = ''
  try {
    await api.addMember(props.projectId, { user_id: Number(form.value.user_id), role: form.value.role })
    members.value = await api.members(props.projectId)
    notice.value = member.value ? '成员权限已更新' : '成员已添加'
    dialog.value.close()
  } catch (failure) {
    formError.value = failure.message
  } finally {
    busy.value = false
  }
}

async function remove(row) {
  if (busy.value || !await confirmAction(`${row.display_name || row.username} 将失去当前项目的访问权限。`, {
    title: '移除项目成员', confirmLabel: '移除成员',
  })) return
  busy.value = true
  error.value = ''
  try {
    await api.removeMember(props.projectId, row.user_id)
    members.value = members.value.filter(item => item.user_id !== row.user_id)
    notice.value = '成员已移除'
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = false
  }
}

async function saveQuota() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    const values = Object.fromEntries(limits.map(({ key }) => [key, quota.value[key] === '' ? null : quota.value[key] ?? null]))
    const saved = await api.updateSandboxQuota(props.projectId, values)
    quota.value = { ...saved.sandbox_quota }
    notice.value = '沙箱配额已保存'
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <StatePanel v-if="error" kind="error" title="无法完成项目操作" :detail="error">
    <button type="button" @click="load">重新读取</button>
  </StatePanel>
  <p v-if="notice" class="muted" role="status">{{ notice }}</p>
  <StatePanel v-if="!loaded && !error" kind="loading" title="正在读取项目权限与配额" />
  <template v-if="loaded">
    <section class="surface" aria-labelledby="member-title">
      <header class="section-heading">
        <div><h2 id="member-title">项目成员</h2><p>项目角色受全局账号角色限制。</p></div>
        <button type="button" class="primary" :disabled="busy || !candidates.length" @click="open()">添加成员</button>
      </header>
      <div class="data-table">
        <table>
          <thead><tr><th>成员</th><th>账号角色</th><th>生效角色</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="row in members" :key="row.user_id">
              <td><strong>{{ row.display_name || row.username }}</strong><div class="muted mono">{{ row.username }}</div></td>
              <td>{{ roles[usersById.get(row.user_id)?.role] || '管理员' }}</td>
              <td>{{ roles[row.effective_role] || (row.effective_role === 'admin' ? '管理员' : roles[row.role]) }}
                <small v-if="row.effective_role && row.effective_role !== 'admin' && row.effective_role !== row.role" class="muted"> · 配置为{{ roles[row.role] }}</small></td>
              <td><div v-if="usersById.get(row.user_id)?.role !== 'admin'" class="row">
                <button type="button" :disabled="busy" @click="open(row)">更改角色</button>
                <button type="button" :disabled="busy" @click="remove(row)">移除</button>
              </div><span v-else class="muted">全局管理权限</span></td>
            </tr>
          </tbody>
        </table>
      </div>
      <StatePanel v-if="!members.length" kind="empty" title="暂无项目成员" />
      <p v-if="!candidates.length" class="toolbar muted">当前没有可添加的启用账号。</p>
    </section>
    <section class="surface" aria-labelledby="quota-title">
      <header class="section-heading"><div><h2 id="quota-title">沙箱准入配额</h2>
        <p>留空时按节点容量准入，填 0 可关闭新建。调整不影响已预留的资源。</p></div></header>
      <form class="project-quota" @submit.prevent="saveQuota">
        <div class="form-grid">
          <label v-for="field in limits" :key="field.key">{{ field.label }}
            <input v-model.number="quota[field.key]" type="number" min="0" :max="field.max" step="1" placeholder="按节点容量" />
          </label>
        </div>
        <div class="dialog-actions"><button class="primary" :disabled="busy">保存配额</button></div>
      </form>
    </section>
  </template>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="project-member-dialog-title" @cancel.prevent="!busy && dialog.close()">
    <form class="dialog-form" @submit.prevent="saveMember">
      <h2 id="project-member-dialog-title">{{ member ? '更改成员角色' : '添加项目成员' }}</h2>
      <p v-if="member">{{ member.display_name || member.username }}</p>
      <label v-else for="project-member-user">账号</label>
      <select v-if="!member" id="project-member-user" v-model="form.user_id" required>
        <option value="">选择启用的账号</option>
        <option v-for="user in candidates" :key="user.id" :value="user.id">{{ user.display_name || user.username }} · {{ user.username }}</option>
      </select>
      <label for="project-member-role">项目角色</label>
      <select id="project-member-role" v-model="form.role">
        <option v-for="(label, role) in roles" :key="role" :value="role">{{ label }}</option>
      </select>
      <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p>
      <div class="dialog-actions">
        <button type="button" :disabled="busy" @click="dialog.close()">取消</button>
        <button class="primary" :disabled="busy">保存成员</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.project-quota { padding: var(--space-4); }
.form-grid > label { display: grid; gap: 5px; }
</style>

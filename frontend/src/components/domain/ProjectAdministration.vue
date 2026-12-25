<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../api'
import { confirmAction } from '../../app/confirm'
import { formatTime, relativeTime } from '../../app/presentation'
import StatePanel from '../ui/StatePanel.vue'
import DataTable from '../ui/DataTable.vue'
import Pagination from '../ui/Pagination.vue'

const props = defineProps({ projectId: Number })
const route = useRoute()
const router = useRouter()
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
const memberSearch = ref(null)
const member = ref(null)
const form = ref({ user_id: '', role: 'viewer' })
const pageSizes = [10, 20, 50, 100]
const pageSize = computed(() => pageSizes.includes(Number(route.query.members_size)) ? Number(route.query.members_size) : 20)
const page = computed(() => {
  const value = route.query.members_page
  return typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value) && Number(value) <= 2147483647 ? Number(value) : 1
})
const term = computed(() => typeof route.query.members_q === 'string' ? route.query.members_q.trim().slice(0, 160) : '')
const memberRole = computed(() => Object.hasOwn(roles, route.query.members_role) ? route.query.members_role : '')
const sort = computed(() => route.query.members_sort === 'newest' ? 'newest' : 'oldest')
const filter = ref(term.value)
const memberLoading = ref(false)
const memberError = ref('')
const memberTotal = ref(0)
const candidates = ref([])
const candidateText = ref('')
const candidateTerm = ref('')
const candidatePage = ref(1)
const candidateSize = ref(20)
const candidateTotal = ref(0)
const candidateLoading = ref(false)
const candidateError = ref('')
let activeMembers
let activeCandidates
let pendingQuery
let disposed = false

async function navigate(patch) {
  const query = { ...(pendingQuery || route.query), ...patch }
  pendingQuery = query
  try {
    return await router.replace({ query })
  } finally {
    if (pendingQuery === query) pendingQuery = null
  }
}

async function load() {
  error.value = ''
  try {
    const resources = await api.resources(props.projectId)
    quota.value = { ...resources.sandbox_quota }
    loaded.value = true
  } catch (failure) {
    error.value = failure.message
  }
}

async function loadMembers() {
  activeMembers?.abort()
  const controller = new AbortController()
  activeMembers = controller
  memberLoading.value = true
  memberError.value = ''
  const query = { page: page.value, page_size: pageSize.value, sort: sort.value }
  if (term.value) query.q = term.value
  if (memberRole.value) query.role = memberRole.value
  try {
    const data = await api.members(props.projectId, query, controller.signal)
    if (controller.signal.aborted) return
    const last = Math.max(1, Math.ceil(data.total / (data.page_size || pageSize.value)))
    if (page.value > last) {
      await navigate({ members_page: last > 1 ? last : undefined })
      return
    }
    members.value = data.items
    memberTotal.value = data.total
  } catch (e) {
    if (!controller.signal.aborted) memberError.value = e.message
  } finally {
    if (!controller.signal.aborted) memberLoading.value = false
  }
}

async function loadCandidates(page = 1, search = candidateText.value.trim(), size = candidateSize.value) {
  activeCandidates?.abort()
  const controller = new AbortController()
  activeCandidates = controller
  candidateLoading.value = true
  candidateError.value = ''
  candidateTerm.value = search
  candidateSize.value = size
  form.value.user_id = ''
  try {
    const data = await api.memberCandidates(props.projectId, { page, page_size: size, q: search }, controller.signal)
    if (controller.signal.aborted) return
    candidates.value = data.items
    candidatePage.value = data.page
    candidateTotal.value = data.total
  } catch (e) {
    if (!controller.signal.aborted) candidateError.value = e.message
  } finally {
    if (!controller.signal.aborted) candidateLoading.value = false
  }
}

function open(subject = null) {
  member.value = subject
  form.value = { user_id: subject?.user_id || '', role: subject?.role || 'viewer' }
  formError.value = ''
  dialog.value.showModal()
  if (!subject) {
    candidateText.value = ''
    candidates.value = []
    candidateTotal.value = 0
    loadCandidates()
  }
}

async function saveMember() {
  if (busy.value) return
  busy.value = true
  formError.value = ''
  try {
    await api.addMember(props.projectId, { user_id: Number(form.value.user_id), role: form.value.role })
    if (disposed) return
    notice.value = member.value ? '成员权限已更新' : '成员已添加'
    dialog.value.close()
    await loadMembers()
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
  if (disposed || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await api.removeMember(props.projectId, row.user_id)
    if (disposed) return
    notice.value = '成员已移除'
    await loadMembers()
    memberSearch.value?.focus()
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

async function copy(id) {
  try {
    await navigator.clipboard.writeText(String(id))
    notice.value = `已复制账号编号 #${id}`
  } catch {
    notice.value = '复制失败，请手动记录账号编号。'
  }
}

watch(term, value => { filter.value = value })
watch([page, pageSize, term, memberRole, sort], loadMembers, { immediate: true })
onMounted(load)
onBeforeUnmount(() => { disposed = true; activeMembers?.abort(); activeCandidates?.abort() })
defineExpose({ refresh: () => Promise.all([load(), loadMembers()]) })
</script>

<template>
  <StatePanel v-if="error" kind="error" title="无法完成项目操作" :detail="error">
    <button type="button" @click="load">重新读取</button>
  </StatePanel>
  <p v-if="notice" class="muted" role="status">{{ notice }}</p>
  <StatePanel v-if="!loaded && !error" kind="loading" title="正在读取项目权限与配额" />
  <div class="project-admin-split">
  <section class="surface list-card member-card" aria-labelledby="member-title">
      <header class="section-heading">
        <div><h2 id="member-title">项目成员</h2><p>项目角色受全局账号角色限制。</p></div>
        <button type="button" class="primary" :disabled="busy" @click="open()">添加成员</button>
      </header>
      <form class="toolbar" @submit.prevent="navigate({ members_q: filter.trim() || undefined, members_page: undefined })">
        <div class="row"><label for="members-search">查找成员</label><input id="members-search" ref="memberSearch" v-model="filter" maxlength="160" placeholder="用户名、显示名或 #编号" /></div>
        <button type="submit">搜索成员</button>
        <button v-if="term || memberRole || sort === 'newest' || page > 1" type="button"
          @click="filter = ''; navigate({ members_q: undefined, members_role: undefined, members_sort: undefined, members_page: undefined })">清除筛选</button>
        <div class="row"><label for="members-role">配置角色</label>
          <select id="members-role" :value="memberRole" @change="navigate({ members_role: $event.target.value || undefined, members_page: undefined })">
            <option value="">全部</option><option v-for="(name, key) in roles" :key="key" :value="key">{{ name }}</option>
          </select>
        </div>
        <div class="row"><label for="members-sort">添加顺序</label>
          <select id="members-sort" :value="sort" @change="navigate({ members_sort: $event.target.value, members_page: undefined })">
            <option value="oldest">最早优先</option><option value="newest">最新优先</option>
          </select>
        </div>
      </form>
      <StatePanel v-if="memberError && !members.length" kind="error" title="项目成员加载失败" :detail="memberError"><button type="button" @click="loadMembers">重试</button></StatePanel>
      <StatePanel v-else-if="memberLoading && !members.length" kind="loading" title="正在读取项目成员" />
      <DataTable v-else-if="members.length" label="项目成员列表" class="members-table">
          <thead><tr><th scope="col">账号编号</th><th scope="col">成员</th><th scope="col">账号角色</th><th scope="col">生效角色</th><th scope="col">添加时间</th><th scope="col">操作</th></tr></thead>
          <tbody>
            <tr v-for="row in members" :key="row.user_id">
              <td><button type="button" class="text-button" :aria-label="`复制账号编号 ${row.user_id}`" @click="copy(row.user_id)">#{{ row.user_id }}</button></td>
              <th scope="row"><strong>{{ row.display_name || row.username }}</strong><div class="muted mono">{{ row.username }}</div></th>
              <td>{{ roles[row.account_role] || '管理员' }}</td>
              <td>{{ roles[row.effective_role] || (row.effective_role === 'admin' ? '管理员' : roles[row.role]) }}
                <small v-if="row.effective_role && row.effective_role !== 'admin' && row.effective_role !== row.role" class="muted"> · 配置为{{ roles[row.role] }}</small></td>
              <td class="members-time"><time :datetime="row.assigned_at" :title="relativeTime(row.assigned_at)">{{ formatTime(row.assigned_at) }}</time></td>
              <td><div v-if="row.account_role !== 'admin'" class="cell-actions nowrap">
                <button type="button" :disabled="busy" @click="open(row)">更改角色</button>
                <button type="button" :disabled="busy" @click="remove(row)">移除</button>
              </div><span v-else class="muted">全局管理权限</span></td>
            </tr>
          </tbody>
      </DataTable>
      <StatePanel v-else :title="term || memberRole ? '没有匹配的成员' : '暂无项目成员'" />
      <Pagination
        v-if="!memberError"
        label="成员分页"
        :total="memberTotal"
        :page="page"
        :page-size="pageSize"
        :page-sizes="pageSizes"
        :disabled="memberLoading"
        @update:page="next => navigate({ members_page: next > 1 ? next : undefined })"
        @update:page-size="count => navigate({ members_size: count === 20 ? undefined : String(count), members_page: undefined })"
      />
  </section>
  <section v-if="loaded" class="surface quota-card" aria-labelledby="quota-title">
      <header class="section-heading"><div><h2 id="quota-title">沙箱准入配额</h2>
        <p>留空时按节点容量准入，填 0 可关闭新建。调整不影响已预留的资源。</p></div></header>
      <form class="project-quota" @submit.prevent="saveQuota">
        <div class="quota-form-grid">
          <label v-for="field in limits" :key="field.key">{{ field.label }}
            <input v-model.number="quota[field.key]" type="number" min="0" :max="field.max" step="1" placeholder="按节点容量" />
          </label>
        </div>
        <div class="quota-actions"><button type="submit" class="primary" :disabled="busy">保存配额</button></div>
      </form>
  </section>
  </div>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="project-member-dialog-title" @close="activeCandidates?.abort()" @cancel.prevent="!busy && dialog.close()">
    <form class="dialog-form" @submit.prevent="saveMember">
      <h2 id="project-member-dialog-title">{{ member ? '更改成员角色' : '添加项目成员' }}</h2>
      <p v-if="member">{{ member.display_name || member.username }}</p>
      <template v-else>
        <label for="project-member-lookup">查找可添加账号</label>
        <div class="row">
          <input id="project-member-lookup" v-model="candidateText" maxlength="160" @keydown.enter.prevent="loadCandidates()" />
          <button type="button" @click="loadCandidates()">搜索候选</button>
        </div>
        <StatePanel v-if="candidateError" kind="error" title="候选账号加载失败" :detail="candidateError"><button type="button" @click="loadCandidates()">重试</button></StatePanel>
        <p v-else-if="candidateLoading" class="muted" role="status">正在读取候选账号</p>
        <p v-else-if="!candidates.length" class="muted">没有匹配的可添加账号。</p>
        <label for="project-member-user">账号</label>
        <select id="project-member-user" v-model="form.user_id" :disabled="candidateLoading || !!candidateError || !candidates.length" required>
          <option value="">选择启用的账号</option>
          <option v-for="account in candidates" :key="account.id" :value="account.id">{{ account.display_name || account.username }} · {{ account.username }}</option>
        </select>
        <Pagination
          v-if="candidateTotal > 0"
          label="候选账号分页"
          compact
          framed
          :total="candidateTotal"
          :page="candidatePage"
          :page-size="candidateSize"
          :disabled="candidateLoading"
          @update:page="next => loadCandidates(next, candidateTerm, candidateSize)"
          @update:page-size="size => loadCandidates(1, candidateTerm, size)"
        />
      </template>
      <label for="project-member-role">项目角色</label>
      <select id="project-member-role" v-model="form.role">
        <option v-for="(label, role) in roles" :key="role" :value="role">{{ label }}</option>
      </select>
      <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p>
      <div class="dialog-actions">
        <button type="button" :disabled="busy" @click="dialog.close()">取消</button>
        <button class="primary" :disabled="busy || (!member && !form.user_id)">保存成员</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.project-admin-split { display: grid; grid-template-columns: minmax(0, 1.65fr) minmax(300px, 1fr); gap: 14px; align-items: start; min-width: 0; }
.project-quota { padding: 12px 14px; }
.quota-form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 12px; }
.quota-form-grid > label { display: grid; gap: 6px; font-size: 13px; font-weight: 550; }
.quota-form-grid input { width: 100%; min-width: 0; }
.quota-actions { display: flex; justify-content: flex-end; margin-top: 12px; }
.members-table :deep(table) { min-width: 35rem; }
.members-table :deep(th[scope="col"]),
.members-time { white-space: nowrap; }
.member-card, .quota-card { margin-bottom: 0; min-width: 0; }
@media (max-width: 1100px) {
  .project-admin-split { grid-template-columns: minmax(0, 1fr); }
}
</style>

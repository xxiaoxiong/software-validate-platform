<script setup>
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../api'
import { confirmAction } from '../../app/confirm'
import { formatTime, relativeTime } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ currentUserId: Number })
const route = useRoute()
const router = useRouter()
const roles = { viewer: '查看者', delivery: '交付人员', engineer: '工程师', admin: '管理员' }
const sizes = [5, 20, 50]
const page = computed(() => {
  const value = route.query.users_page
  return typeof value === 'string' && /^[1-9]\d{0,9}$/.test(value) && Number(value) <= 2147483647 ? Number(value) : 1
})
const size = computed(() => sizes.includes(Number(route.query.users_size)) ? Number(route.query.users_size) : 20)
const term = computed(() => typeof route.query.users_q === 'string' ? route.query.users_q.trim().slice(0, 160) : '')
const role = computed(() => Object.hasOwn(roles, route.query.users_role) ? route.query.users_role : '')
const active = computed(() => ['true', 'false'].includes(route.query.users_active) ? route.query.users_active : '')
const sort = computed(() => route.query.users_sort === 'newest' ? 'newest' : 'oldest')
const filter = ref(term.value)
const rows = ref([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const actionError = ref('')
const busy = ref(false)
const dialog = ref(null)
const createButton = ref(null)
const search = ref(null)
const tableArea = ref(null)
const newForm = () => ({ username: '', password: '', display_name: '', role: 'viewer' })
const form = ref(newForm())
const formError = ref('')
let activeRequest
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

async function refresh() {
  activeRequest?.abort()
  const controller = new AbortController()
  activeRequest = controller
  loading.value = true
  error.value = ''
  const query = { page: page.value, page_size: size.value, sort: sort.value }
  if (term.value) query.q = term.value
  if (role.value) query.role = role.value
  if (active.value) query.active = active.value
  try {
    const data = await api.users(query, controller.signal)
    if (controller.signal.aborted) return
    const last = Math.max(1, Math.ceil(data.total / data.page_size))
    if (page.value > last) {
      await navigate({ users_page: last > 1 ? last : undefined })
      return
    }
    rows.value = data.items
    total.value = data.total
  } catch (e) {
    if (!controller.signal.aborted) error.value = e.message
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

function reset() {
  filter.value = ''
  return navigate({ users_q: undefined, users_role: undefined, users_active: undefined, users_sort: undefined, users_page: undefined })
}

async function copy(id) {
  try {
    await navigator.clipboard.writeText(String(id))
    notice.value = `已复制账号编号 #${id}`
  } catch {
    notice.value = '复制失败，请手动记录账号编号。'
  }
}

function onClose() {
  form.value = newForm()
  formError.value = ''
  createButton.value?.focus()
}

async function register() {
  if (busy.value) return
  busy.value = true
  formError.value = ''
  actionError.value = ''
  try {
    const created = await api.createUser(form.value)
    if (disposed) return
    dialog.value.close()
    notice.value = `已创建账号 ${created.username}`
    await refresh()
  } catch (e) {
    formError.value = e.message
  } finally {
    busy.value = false
  }
}

async function toggle(row) {
  if (busy.value || row.id === props.currentUserId) return
  const enabling = !row.is_active
  const action = enabling ? '启用账号' : '停用账号'
  if (!await confirmAction(`账号 ${row.username} ${enabling ? '将恢复登录权限。' : '及其现有会话将失去访问权限。'}`,
    { title: action, confirmLabel: action })) return
  if (disposed || busy.value) return
  busy.value = true
  notice.value = ''
  actionError.value = ''
  let saved = false
  try {
    await api.updateUser(row.id, { is_active: enabling })
    if (disposed) return
    notice.value = `${action}已生效 · ${row.username}`
    await refresh()
    saved = true
  } catch (e) {
    actionError.value = e.message
  } finally {
    busy.value = false
  }
  if (!saved || disposed) return
  await nextTick()
  const button = tableArea.value?.querySelector(`[data-account-action="${row.id}"]`)
  ;(button || search.value)?.focus()
}

watch(term, value => { filter.value = value })
watch([page, size, term, role, active, sort], refresh, { immediate: true })
onBeforeUnmount(() => { disposed = true; activeRequest?.abort() })
defineExpose({ refresh })
</script>

<template>
  <section ref="tableArea" class="surface" aria-labelledby="account-list-title">
    <header class="section-heading">
      <h2 id="account-list-title">用户列表</h2>
      <button ref="createButton" class="primary" type="button" @click="dialog.showModal()">新建账号</button>
    </header>
    <form class="toolbar" @submit.prevent="navigate({ users_q: filter.trim() || undefined, users_page: undefined })">
      <div class="row"><label for="account-search">查找账号</label>
        <input id="account-search" ref="search" v-model="filter" maxlength="160" placeholder="用户名、显示名或 #编号" />
      </div>
      <div class="row">
        <button type="submit">搜索账号</button>
        <button v-if="term || active || role || sort === 'newest' || page > 1" type="button" @click="reset">清除筛选</button>
      </div>
      <div class="row"><label for="account-filter-role">平台角色</label>
        <select id="account-filter-role" :value="role" @change="navigate({ users_role: $event.target.value || undefined, users_page: undefined })">
          <option value="">全部</option><option v-for="(label, key) in roles" :key="key" :value="key">{{ label }}</option>
        </select>
      </div>
      <div class="row"><label for="account-filter-state">账号状态</label>
        <select id="account-filter-state" :value="active" @change="navigate({ users_active: $event.target.value || undefined, users_page: undefined })">
          <option value="">全部</option><option value="true">已启用</option><option value="false">已停用</option>
        </select>
      </div>
      <div class="row"><label for="account-sort">创建顺序</label>
        <select id="account-sort" :value="sort" @change="navigate({ users_sort: $event.target.value, users_page: undefined })">
          <option value="oldest">最早优先</option><option value="newest">最新优先</option>
        </select>
      </div>
      <div class="row"><label for="account-page-size">每页条数</label>
        <select id="account-page-size" :value="size" @change="navigate({ users_size: $event.target.value, users_page: undefined })">
          <option v-for="count in sizes" :key="count" :value="count">{{ count }}</option>
        </select>
      </div>
    </form>
    <p v-if="notice" class="toolbar" role="status">{{ notice }}</p>
    <StatePanel v-if="actionError" kind="error" title="账号操作失败" :detail="actionError" />
    <StatePanel v-if="error" kind="error" title="用户列表加载失败" :detail="error"><button @click="refresh">重试</button></StatePanel>
    <StatePanel v-else-if="loading" kind="loading" title="正在读取账号" />
    <DataTable v-else-if="rows.length" class="account-table" label="平台账号列表">
      <thead><tr><th scope="col">账号编号</th><th scope="col">用户名</th><th scope="col">显示名</th><th scope="col">平台角色</th><th scope="col">状态</th><th scope="col">创建时间</th><th scope="col">操作</th></tr></thead>
      <tbody><tr v-for="row in rows" :key="row.id">
        <td><button class="text-button" type="button" :aria-label="`复制账号编号 ${row.id}`" @click="copy(row.id)">#{{ row.id }}</button></td>
        <th scope="row">{{ row.username }}</th><td>{{ row.display_name || '—' }}</td><td>{{ roles[row.role] || row.role }}</td>
        <td><StatusBadge :status="row.is_active ? 'VERIFIED' : 'STOPPED'" :label="row.is_active ? '已启用' : '已停用'" /></td>
        <td class="account-time"><time :datetime="row.created_at">{{ relativeTime(row.created_at) }}</time><div class="muted">{{ formatTime(row.created_at) }}</div></td>
        <td><button v-if="row.id !== currentUserId" type="button" :disabled="busy" :data-account-action="row.id" @click="toggle(row)">{{ row.is_active ? '停用' : '启用' }}</button>
          <span v-else class="muted">当前账号</span></td>
      </tr></tbody>
    </DataTable>
    <StatePanel v-else :title="term || role || active ? '没有匹配的账号' : '暂无账号'" />
    <nav v-if="total && !error && !loading" class="pagination" aria-label="用户分页">
      <span>共 {{ total }} 条 · 第 {{ page }} 页</span>
      <button type="button" :disabled="page === 1" @click="navigate({ users_page: page > 2 ? page - 1 : undefined })">上一页</button>
      <button type="button" :disabled="page * size >= total" @click="navigate({ users_page: page + 1 })">下一页</button>
    </nav>
  </section>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="admin-user-title" @close="onClose" @cancel.prevent="!busy && dialog.close()">
    <form class="dialog-form" @submit.prevent="register">
      <h2 id="admin-user-title">新建平台账号</h2>
      <label for="admin-user-name">用户名</label><input id="admin-user-name" v-model.trim="form.username" required minlength="3" maxlength="64" autofocus />
      <label for="admin-user-display">显示名</label><input id="admin-user-display" v-model.trim="form.display_name" maxlength="128" />
      <label for="admin-user-role">账号角色</label><select id="admin-user-role" v-model="form.role">
        <option v-for="(label, key) in roles" :key="key" :value="key">{{ label }}</option>
      </select>
      <label for="admin-user-password">初始密码</label>
      <input id="admin-user-password" v-model="form.password" type="password" minlength="10" maxlength="256" autocomplete="new-password" required />
      <p v-if="formError" role="alert" class="inline-error">{{ formError }}</p>
      <div class="dialog-actions">
        <button type="button" @click="dialog.close()" :disabled="busy">取消</button>
        <button class="primary" :disabled="busy">创建账号</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.account-table :deep(table) { min-width: 51rem; }
.account-table :deep(th[scope="row"]) { min-width: 11rem; }
.account-table :deep(td:nth-child(3)) { min-width: 9rem; }
.account-table :deep(th[scope="col"]),
.account-table :deep(.status-badge),
.account-time { white-space: nowrap; }
</style>

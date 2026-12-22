<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RouterLink, RouterView, useRoute, useRouter } from 'vue-router'
import { Activity, ChevronDown, ChevronsUpDown, CircleHelp, FolderOpen, KeyRound, Layers3, LogOut, Menu, PanelLeftClose, PanelLeftOpen, Plus } from '@lucide/vue'
import { api } from '../api'
import { activateRequestScope } from './request-scope'
import { groups } from './navigation'
import { confirmation, finishConfirmation } from './confirm'
import ConfirmDialog from '../components/ui/ConfirmDialog.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import PageHeader from '../components/ui/PageHeader.vue'

const props = defineProps({ user: { type: Object, required: true }, projects: { type: Array, required: true } })
const emit = defineEmits(['logout', 'project-created', 'password-changed'])
const route = useRoute()
const router = useRouter()
const projectId = computed(() => Number(route.params.projectId) || null)
const selected = computed(() => props.projects.find(p => p.id === projectId.value))
const isAdmin = computed(() => props.user.role === 'admin')
const visibleGroups = computed(() => groups.map(group => ({ ...group, items: group.items.filter(item => !item.admin || isAdmin.value) })))
const collapse = ref(localStorage.getItem('vvp-nav-collapsed') === 'true')
const drawer = ref(false)
const createDialog = ref(null)
const form = ref({ key: '', name: '' })
const formError = ref('')
const creating = ref(false)
const accountSummary = ref(null)
const passwordDialog = ref(null)
const passwords = ref({ old: '', next: '', confirmation: '' })
const passwordError = ref('')
const changingPassword = ref(false)
const projectKey = computed(() => 'vvp-last-project-' + props.user.id)
const parentTitle = computed(() => groups.flatMap(group => group.items).find(item => item.name === route.meta.parent)?.label)
const routeError = computed(() => {
  if (route.name === 'not-found') return '页面不存在'
  if (projectId.value && !selected.value) return '项目不可访问'
  if (route.meta.admin && !isAdmin.value) return '需要管理员权限'
  return ''
})

function chooseProject(event) {
  const id = Number(event.target.value)
  const current = route.meta.parent || route.name
  if (current === 'jobs') {
    router.push({ name: 'jobs', params: { projectId: id, jobId: '' } })
    return
  }
  const keepsSection = visibleGroups.value.some(group => group.items.some(item => item.name === current))
  router.push({ name: keepsSection ? current : 'dashboard', params: { projectId: id } })
}

function toggleNav() {
  if (matchMedia('(max-width: 760px)').matches) {
    drawer.value = !drawer.value
    return
  }
  collapse.value = !collapse.value
  localStorage.setItem('vvp-nav-collapsed', String(collapse.value))
}

function closeAccount(event) {
  const menu = event.target.closest('details')
  if (menu) menu.open = false
}

function clearPasswordForm() {
  passwords.value = { old: '', next: '', confirmation: '' }
  passwordError.value = ''
}

function afterPasswordDialog() {
  clearPasswordForm()
  accountSummary.value?.focus()
}

async function changePassword() {
  if (changingPassword.value) return
  passwordError.value = ''
  if (passwords.value.next !== passwords.value.confirmation) {
    passwordError.value = '两次输入的新密码不一致。'
    return
  }
  changingPassword.value = true
  try {
    await api.changePassword({ old_password: passwords.value.old, new_password: passwords.value.next })
    clearPasswordForm()
    passwordDialog.value.close()
    emit('password-changed')
  } catch (failure) {
    passwordError.value = failure.message
  } finally {
    changingPassword.value = false
  }
}

function launchProjectDialog() {
  form.value = { key: '', name: '' }
  formError.value = ''
  createDialog.value?.showModal()
}

async function createProject() {
  if (creating.value) return
  creating.value = true
  formError.value = ''
  try {
    const project = await api.createProject(form.value)
    emit('project-created', project)
    await nextTick()
    createDialog.value.close()
    await router.push({ name: 'dashboard', params: { projectId: project.id } })
  } catch (error) {
    formError.value = error.message
  } finally {
    creating.value = false
  }
}

watch(() => route.fullPath, async () => {
  finishConfirmation(false)
  drawer.value = false
  if (['home', 'login'].includes(route.name) && props.projects.length) {
    const last = props.projects.find(p => p.id === Number(localStorage.getItem(projectKey.value)))
    await router.replace({ name: 'dashboard', params: { projectId: (last || props.projects[0]).id } })
    return
  }
  if (selected.value && !routeError.value) localStorage.setItem(projectKey.value, String(selected.value.id))
}, { immediate: true })
watch(() => [selected.value?.id, route.path], ([id, path]) => {
  activateRequestScope(id ? path : null)
  document.title = (route.meta.title || '验证工作台') + ' · 软件交付验证平台'
}, { immediate: true, flush: 'sync' })
onMounted(() => { if (!selected.value) activateRequestScope(null) })
onBeforeUnmount(() => {
  finishConfirmation(false)
  activateRequestScope(null)
})
</script>

<template>
  <div class="workbench" :class="{ 'nav-collapsed': collapse, 'drawer-visible': drawer }" @keydown.esc="drawer = false">
    <a class="skip-link" href="#workspace-main" @click.prevent="$refs.workspace?.focus()">跳到主内容</a>
    <header class="app-topbar">
      <button class="icon-button nav-toggle" type="button" aria-label="展开或收起导航" aria-controls="workbench-nav"
        @click="toggleNav">
        <Menu class="mobile-menu" :size="20" aria-hidden="true" />
        <component :is="collapse ? PanelLeftOpen : PanelLeftClose" class="desktop-menu" :size="19" aria-hidden="true" />
      </button>
      <RouterLink class="app-brand" :to="selected ? { name: 'dashboard', params: { projectId } } : { name: 'home' }">
        <span class="brand-mark"><Layers3 :size="18" aria-hidden="true" /></span><strong>验证工作台</strong>
      </RouterLink>
      <div v-if="projects.length" class="project-switch">
        <FolderOpen :size="15" aria-hidden="true" />
        <select aria-label="切换项目" :value="selected?.id ?? ''" @change="chooseProject">
          <option v-if="!selected" disabled value="">选择项目</option>
          <option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}</option>
        </select>
        <ChevronsUpDown :size="14" aria-hidden="true" />
      </div>
      <div class="app-actions">
        <RouterLink v-if="selected" class="top-action" :to="{ name: 'jobs', params: { projectId } }">
          <Activity :size="17" aria-hidden="true" /><span>任务中心</span>
        </RouterLink>
        <RouterLink v-if="selected" class="icon-button" title="帮助与常见问题" aria-label="帮助与常见问题"
          :to="{ name: 'knowledge', params: { projectId } }"><CircleHelp :size="18" aria-hidden="true" /></RouterLink>
        <details class="account-menu">
          <summary ref="accountSummary" class="top-action" :aria-label="'账号菜单 ' + user.username">
            <span class="account-avatar">{{ user.username.slice(0, 1).toUpperCase() }}</span>
            <span class="account-name">{{ user.username }}</span><ChevronDown :size="14" aria-hidden="true" />
          </summary>
          <div class="account-popover">
            <div class="account-summary"><strong>{{ user.display_name || user.username }}</strong><small>{{ { admin: '平台管理员', engineer: '研发工程师', delivery: '交付人员', viewer: '只读成员' }[user.role] || user.role }}</small></div>
            <button v-if="isAdmin" type="button" @click="closeAccount($event); launchProjectDialog()"><Plus :size="16" aria-hidden="true" />新建项目</button>
            <button type="button" @click="closeAccount($event); passwordDialog.showModal()"><KeyRound :size="16" aria-hidden="true" />修改密码</button>
            <button type="button" @click="closeAccount($event); emit('logout')"><LogOut :size="16" aria-hidden="true" />退出</button>
          </div>
        </details>
      </div>
    </header>

    <button v-if="drawer" class="nav-overlay" type="button" aria-label="关闭导航" @click="drawer = false"></button>
    <aside id="workbench-nav" class="workbench-sidebar">
      <nav aria-label="主导航" v-if="selected">
        <section v-for="group in visibleGroups" :key="group.label" class="nav-group">
          <h2>{{ group.label }}</h2>
          <RouterLink v-for="item in group.items" :key="item.name" :to="{ name: item.name, params: { projectId } }"
            :class="{ 'current-parent': route.meta.parent === item.name }" :title="item.label">
            <component :is="item.icon" :size="17" aria-hidden="true" /><span>{{ item.label }}</span>
          </RouterLink>
        </section>
      </nav>
      <div class="sidebar-foot" v-if="selected"><span>{{ selected.key }}</span><code>#{{ selected.id }}</code></div>
    </aside>

    <main id="workspace-main" ref="workspace" tabindex="-1" class="workspace-main">
      <div class="workspace-inner">
        <nav v-if="selected && route.meta.title" class="breadcrumb" aria-label="面包屑">
          <RouterLink :to="{ name: 'dashboard', params: { projectId } }">{{ selected.name }}</RouterLink>
          <span aria-hidden="true">/</span><span>{{ route.meta.group }}</span>
          <template v-if="route.meta.parent">
            <span aria-hidden="true">/</span>
            <RouterLink :to="{ name: route.meta.parent, params: { projectId } }">{{ parentTitle }}</RouterLink>
          </template>
          <span aria-hidden="true">/</span><strong aria-current="page">{{ route.meta.title }}</strong>
        </nav>
        <template v-if="routeError">
          <PageHeader :title="routeError" />
          <StatePanel :kind="route.name === 'not-found' ? 'error' : 'permission'" :title="routeError" detail="请从导航进入有权限的项目或功能。">
            <RouterLink class="button" :to="{ name: 'home' }">返回工作台</RouterLink>
          </StatePanel>
        </template>
        <template v-else-if="!projects.length">
          <PageHeader title="准备工作台" description="在项目中管理客户环境、软件资产和验证任务。" />
          <StatePanel title="暂无可访问项目" :detail="isAdmin ? '新建项目后即可导入环境报告。' : '请联系管理员分配项目访问权限。'">
            <button v-if="isAdmin" class="primary" type="button" @click="launchProjectDialog">新建项目</button>
          </StatePanel>
        </template>
        <RouterView v-else-if="selected" v-slot="{ Component }">
          <component :is="Component" :key="route.path" :project-id="projectId" :user="user" :project-role="selected.role"
            :sandbox-id="route.params.sandboxId ? Number(route.params.sandboxId) : undefined"
            @open-detail="id => router.push({ name: 'sandbox-detail', params: { projectId, sandboxId: id } })" />
        </RouterView>
      </div>
    </main>
    <ConfirmDialog v-bind="confirmation" @answer="finishConfirmation" />
    <dialog ref="passwordDialog" class="confirm-dialog" aria-labelledby="password-change-title" @close="afterPasswordDialog" @cancel.prevent="!changingPassword && passwordDialog.close()">
      <form class="dialog-form" @submit.prevent="changePassword">
        <h2 id="password-change-title">修改密码</h2>
        <label for="password-current">当前密码</label>
        <input id="password-current" v-model="passwords.old" type="password" autocomplete="current-password" required maxlength="256" autofocus />
        <label for="password-new">新密码</label>
        <input id="password-new" v-model="passwords.next" type="password" autocomplete="new-password" required minlength="10" maxlength="256" aria-describedby="password-change-hint" />
        <small id="password-change-hint" class="muted">至少输入 10 个字符。</small>
        <label for="password-confirmation">确认新密码</label>
        <input id="password-confirmation" v-model="passwords.confirmation" type="password" autocomplete="new-password" required maxlength="256" />
        <p v-if="passwordError" class="inline-error" role="alert">{{ passwordError }}</p>
        <div class="dialog-actions">
          <button type="button" :disabled="changingPassword" @click="passwordDialog.close()">取消</button>
          <button class="primary" :disabled="changingPassword">{{ changingPassword ? '正在保存…' : '保存并重新登录' }}</button>
        </div>
      </form>
    </dialog>
    <dialog ref="createDialog" class="confirm-dialog" aria-labelledby="project-create-title">
      <form class="dialog-form" @submit.prevent="createProject">
        <h2 id="project-create-title">新建项目</h2>
        <label for="project-name">项目名称</label>
        <input id="project-name" v-model.trim="form.name" required maxlength="128" autofocus />
        <label for="project-key">项目标识</label>
        <input id="project-key" v-model.trim="form.key" required pattern="[a-z0-9][a-z0-9_\-]+" minlength="2" maxlength="64" aria-describedby="project-key-note" />
        <small id="project-key-note" class="muted">使用小写字母、数字、下划线或连字符。</small>
        <p v-if="formError" role="alert" class="inline-error">{{ formError }}</p>
        <div class="dialog-actions">
          <button type="button" @click="createDialog.close()">取消</button>
          <button class="primary" :disabled="creating">{{ creating ? '正在创建…' : '创建项目' }}</button>
        </div>
      </form>
    </dialog>
  </div>
</template>

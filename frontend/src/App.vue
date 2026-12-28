<script setup>
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, getToken, setToken } from './api'
import AppShell from './app/AppShell.vue'
import LoginView from './app/LoginView.vue'
import StatePanel from './components/ui/StatePanel.vue'

const route = useRoute()
const router = useRouter()
const user = ref(null)
const projects = ref([])
const token = ref(getToken())
const loading = ref(Boolean(token.value))
const error = ref('')
const loginNotice = ref('')
const bootError = ref('')
let boot = null

async function loadSession() {
  boot?.abort()
  const controller = new AbortController()
  boot = controller
  bootError.value = ''
  try {
    const [profile, list] = await Promise.all([api.me(controller.signal), api.projects(controller.signal)])
    if (controller.signal.aborted) return
    projects.value = list.filter(project => !project.archived)
    user.value = profile
  } catch (failure) {
    if (controller.signal.aborted) return
    if (failure.status === 401) expireSession()
    else bootError.value = failure.message
  } finally {
    if (boot === controller) loading.value = false
  }
}

async function login(username, password) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  loginNotice.value = ''
  try {
    const result = await api.login(username, password)
    setToken(result.access_token)
    token.value = result.access_token
    await loadSession()
  } catch (failure) {
    error.value = failure.status === 401 ? '用户名或密码错误。' : failure.message
    loading.value = false
  }
}

function expireSession() {
  boot?.abort()
  setToken('')
  token.value = ''
  user.value = null
  projects.value = []
  bootError.value = ''
  loading.value = false
}

async function logout(message = '') {
  if (token.value) {
    try {
      await Promise.race([api.logout(), new Promise(resolve => setTimeout(resolve, 1500))])
    } catch {
      // 网络异常或服务不可达时仍清理本地会话；服务端会话本身有短 TTL 兜底
    }
  }
  expireSession()
  error.value = ''
  loginNotice.value = message
  await router.replace({ name: 'login' })
}

function onUnauthorized() {
  if (user.value) {
    expireSession()
    error.value = '登录已过期，请重新登录。'
  }
}

onMounted(() => {
  window.addEventListener('vvp:unauthorized', onUnauthorized)
  if (token.value) loadSession()
  else document.title = route.path === '/' ? '验证工作台 · 登录' : '软件交付验证平台 · 登录'
})
onBeforeUnmount(() => {
  boot?.abort()
  window.removeEventListener('vvp:unauthorized', onUnauthorized)
})
</script>

<template>
  <AppShell v-if="user" :user="user" :projects="projects" @logout="logout" @password-changed="logout('密码已更新，请使用新密码登录。')"
    @project-created="project => projects.push(project)" />
  <main v-else-if="token" class="session-frame">
    <StatePanel v-if="bootError" kind="error" title="无法连接工作台" :detail="bootError">
      <button type="button" @click="loadSession">重试</button>
      <button type="button" @click="logout()">重新登录</button>
    </StatePanel>
    <StatePanel v-else kind="loading" title="正在载入项目" />
  </main>
  <LoginView v-else :error="error" :notice="loginNotice" :loading="loading" @login="login" />
</template>

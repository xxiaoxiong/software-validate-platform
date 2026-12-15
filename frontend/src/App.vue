<script setup>
import { onMounted, ref } from 'vue'
import { api, setToken, getToken } from './api'
import Dashboard from './views/Dashboard.vue'
import Environments from './views/Environments.vue'
import Products from './views/Products.vue'
import Wizard from './views/Wizard.vue'
import Sandboxes from './views/Sandboxes.vue'
import SandboxDetail from './views/SandboxDetail.vue'
import Deployments from './views/Deployments.vue'
import Reports from './views/Reports.vue'
import Compatibility from './views/Compatibility.vue'
import Knowledge from './views/Knowledge.vue'
import Admin from './views/Admin.vue'

const token = ref(getToken())
const username = ref('admin')
const password = ref('')
const error = ref('')
const loading = ref(false)
const projects = ref([])
const projectId = ref(null)
const tab = ref('dashboard')
const user = ref(null)
const sandboxDetailId = ref(null)

const TABS = [
  { key: 'dashboard', label: '总览' },
  { key: 'environments', label: '客户环境' },
  { key: 'products', label: '产品与制品' },
  { key: 'wizard', label: '验证向导' },
  { key: 'sandboxes', label: '沙箱与终端' },
  { key: 'deployments', label: '部署与检查' },
  { key: 'reports', label: '报告与验收' },
  { key: 'compatibility', label: '兼容性矩阵' },
  { key: 'knowledge', label: '常见问题' },
  { key: 'admin', label: '系统管理' }
]

async function login() {
  error.value = ''
  loading.value = true
  try {
    const data = await api.login(username.value, password.value)
    setToken(data.access_token)
    token.value = data.access_token
    await boot()
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

async function boot() {
  user.value = await api.me()
  projects.value = await api.projects()
  projectId.value = projects.value[0]?.id ?? null
}

function logout() {
  setToken('')
  token.value = ''
  user.value = null
}

function openSandbox(id) {
  sandboxDetailId.value = id
  tab.value = 'sandbox-detail'
}

onMounted(async () => {
  if (token.value) {
    try {
      await boot()
    } catch (e) {
      logout()
    }
  }
})
</script>

<template>
  <div v-if="!token" class="login-wrap">
    <div class="card login">
      <h2>软件交付环境仿真与兼容性验证平台</h2>
      <p class="muted">请使用平台账号登录。所有结论均来自真实采集与实机执行。</p>
      <div class="row" style="margin-top: 12px">
        <input v-model="username" placeholder="用户名" />
        <input v-model="password" type="password" placeholder="密码" @keyup.enter="login" />
        <button class="primary" :disabled="loading" @click="login">登录</button>
      </div>
      <p v-if="error" style="color: var(--fail)">{{ error }}</p>
    </div>
  </div>

  <div v-else class="layout">
    <aside class="side">
      <h1>环境仿真与兼容性验证平台</h1>
      <p class="muted" style="color: #94a3b8">{{ user?.username }} · {{ user?.role }}</p>
      <select v-model="projectId" style="width: 100%; margin: 8px 0 12px">
        <option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}</option>
      </select>
      <a v-for="t in TABS" :key="t.key" :class="{ active: tab === t.key }" @click="tab = t.key">{{ t.label }}</a>
      <button style="margin-top: 16px; width: 100%" @click="logout">退出</button>
    </aside>
    <main class="main">
      <Dashboard v-if="tab === 'dashboard' && projectId" :project-id="projectId" />
      <Environments v-else-if="tab === 'environments' && projectId" :project-id="projectId" />
      <Products v-else-if="tab === 'products' && projectId" :project-id="projectId" />
      <Wizard v-else-if="tab === 'wizard' && projectId" :project-id="projectId" />
      <Sandboxes v-else-if="tab === 'sandboxes' && projectId" :project-id="projectId" @open-detail="openSandbox" />
      <SandboxDetail
        v-else-if="tab === 'sandbox-detail' && projectId"
        :project-id="projectId"
        :sandbox-id="sandboxDetailId"
      />
      <Deployments v-else-if="tab === 'deployments' && projectId" :project-id="projectId" />
      <Reports v-else-if="tab === 'reports' && projectId" :project-id="projectId" />
      <Compatibility v-else-if="tab === 'compatibility' && projectId" :project-id="projectId" />
      <Knowledge v-else-if="tab === 'knowledge' && projectId" :project-id="projectId" />
      <Admin v-else-if="tab === 'admin' && projectId" :project-id="projectId" :user="user" />
    </main>
  </div>
</template>

<style scoped>
.login-wrap { display: flex; align-items: center; justify-content: center; height: 100vh; }
.login { width: 520px; }
</style>

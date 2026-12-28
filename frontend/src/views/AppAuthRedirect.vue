<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { ExternalLink, ShieldCheck } from '@lucide/vue'
import { api } from '../api'
import StatePanel from '../components/ui/StatePanel.vue'
import DiagnosticId from '../components/ui/DiagnosticId.vue'

const route = useRoute()
const endpointId = computed(() => Number(route.query.endpoint_id || route.query.endpointId || 0))
const launchUrl = ref('')
const message = ref('正在验证身份并签发短期应用会话…')
const error = ref('')
const requestId = ref('')
const targetProjectId = ref<number | null>(Number(route.query.project_id || 0) || null)
let cancelled = false

async function resolveProjectId(): Promise<number> {
  if (targetProjectId.value) return targetProjectId.value
  const projects = await api.projects()
  for (const project of projects) {
    if (project.archived) continue
    try {
      const list = await api.endpoints(project.id)
      if (list.some((row: { id: number }) => Number(row.id) === endpointId.value)) return project.id
    } catch {
      // 跳过当前账号无权限读取的项目
    }
  }
  throw new Error('未能在可访问项目中找到该应用入口')
}

async function authorizeAndRedirect() {
  error.value = ''
  requestId.value = ''
  launchUrl.value = ''
  if (!endpointId.value) {
    error.value = '缺少应用入口编号，请回到验证工作区重新打开应用。'
    message.value = ''
    return
  }
  message.value = '正在验证身份并签发短期应用会话…'
  try {
    const pid = await resolveProjectId()
    targetProjectId.value = pid
    if (cancelled) return
    let data
    try {
      data = await api.sessionTicket(pid, endpointId.value, {})
    } catch (err: unknown) {
      const e = err as { status?: number }
      if (e?.status === 404 || e?.status === 405) data = await api.endpointAccess(pid, endpointId.value, {})
      else throw err
    }
    if (cancelled) return
    launchUrl.value = data.launch_url || data.url || ''
    if (!launchUrl.value) throw new Error('服务端未返回可用的应用访问地址')
    message.value = '授权成功，正在打开应用…'
    await new Promise(resolve => setTimeout(resolve, 180))
    if (!cancelled) window.location.replace(launchUrl.value)
  } catch (failure: unknown) {
    if (cancelled) return
    const e = failure as { message?: string; requestId?: string; status?: number }
    error.value = e?.message || '应用授权失败，请返回验证工作区重试。'
    requestId.value = e?.requestId || ''
    message.value = ''
  }
}

onMounted(() => {
  void authorizeAndRedirect()
  window.addEventListener('beforeunload', () => { cancelled = true }, { once: true })
})
</script>

<template>
  <div class="app-auth-wrap" data-testid="app-auth-page">
    <section class="app-auth-card" aria-labelledby="app-auth-title">
      <ShieldCheck :size="28" aria-hidden="true" class="auth-icon" />
      <h1 id="app-auth-title">应用访问授权</h1>
      <p v-if="message" role="status">{{ message }}</p>
      <StatePanel v-if="error" kind="error" title="无法打开应用" :detail="error">
        <DiagnosticId v-if="requestId" :request-id="requestId" />
        <button type="button" class="primary" @click="authorizeAndRedirect">重新授权</button>
        <RouterLink v-if="targetProjectId" class="button" :to="{ name: 'dashboard', params: { projectId: targetProjectId } }">返回验证工作台</RouterLink>
      </StatePanel>
      <p v-if="launchUrl" class="auth-manual">
        若浏览器未自动跳转，请点击：
        <a class="button primary" :href="launchUrl" data-testid="app-auth-open"><ExternalLink :size="14" aria-hidden="true" />打开应用</a>
      </p>
      <p class="muted auth-note">链接本身不包含长期访问令牌；浏览器将通过一次性票据获取仅限本应用地址的 HttpOnly 短期会话。</p>
    </section>
  </div>
</template>

<style scoped>
.app-auth-wrap { display: grid; place-items: center; min-height: 60vh; padding: 24px; }
.app-auth-card { width: min(520px, 100%); background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 28px; box-shadow: var(--shadow-card); display: grid; gap: 12px; }
.app-auth-card h1 { font-size: 22px; }
.auth-icon { color: var(--brand); }
.auth-manual { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
.auth-note { font-size: 12px; }
</style>

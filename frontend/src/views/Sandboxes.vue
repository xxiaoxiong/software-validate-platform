<script setup>
import { onMounted, ref } from 'vue'
import { api, wsUrl } from '../api'

const props = defineProps({ projectId: Number })
const rows = ref([])
const templates = ref([])
const plans = ref([])
const form = ref({ name: '', template_id: null, plan_id: '' })
const error = ref('')
const message = ref('')
const selected = ref(null)
const termOut = ref('')
const termSession = ref('')
let socket = null
const previewUrl = ref('')
const previewPort = ref(18080)

async function load() {
  error.value = ''
  try {
    const data = await api.sandboxes(props.projectId)
    rows.value = data.items || data
    templates.value = await api.templates(props.projectId)
    plans.value = await api.plans(props.projectId)
    if (!form.value.template_id && templates.value.length) form.value.template_id = templates.value[0].id
  } catch (e) {
    error.value = e.message
  }
}

async function create() {
  error.value = ''
  message.value = ''
  try {
    const body = { name: form.value.name || `web-${Date.now()}`, template_id: form.value.template_id, ttl_hours: 2 }
    if (form.value.plan_id) body.plan_id = Number(form.value.plan_id)
    const data = await api.createSandbox(props.projectId, body)
    message.value = `已提交创建任务 job#${data.job_id}，沙箱 #${data.sandbox.id}`
    setTimeout(load, 3000)
  } catch (e) {
    error.value = e.message
  }
}

async function remove(id) {
  if (!confirm('确认删除该沙箱？')) return
  try {
    await api.deleteSandbox(props.projectId, id)
    message.value = '已提交删除任务'
    setTimeout(load, 3000)
  } catch (e) {
    error.value = e.message
  }
}

async function openTerminal(row) {
  selected.value = row
  termOut.value = ''
  previewUrl.value = ''
  try {
    const session = await api.terminal(props.projectId, row.id)
    termSession.value = session.id
    socket = new WebSocket(wsUrl(`/ws/terminal/${session.id}`))
    socket.onmessage = (ev) => {
      termOut.value += ev.data
      const el = document.getElementById('termbox')
      if (el) el.scrollTop = el.scrollHeight
    }
    socket.onclose = () => {
      termOut.value += '\n[连接已关闭]\n'
    }
  } catch (e) {
    error.value = e.message
  }
}

function sendCommand(cmd) {
  if (socket && socket.readyState === 1) socket.send(cmd + '\n')
}

async function createPreview() {
  if (!selected.value) return
  try {
    const resp = await fetch(`/api/v1/projects/${props.projectId}/sandboxes/${selected.value.id}/preview-sessions`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${localStorage.getItem('vvp_token')}`
      },
      body: JSON.stringify({ port: Number(previewPort.value) })
    })
    const data = await resp.json()
    if (!resp.ok) throw new Error(data.detail || resp.statusText)
    previewUrl.value = data.url || data.preview_url
  } catch (e) {
    error.value = e.message
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>沙箱与终端</h2>
      <button @click="load">刷新</button>
    </div>
    <p v-if="error" style="color: var(--fail)">{{ error }}</p>
    <p v-if="message" class="muted">{{ message }}</p>

    <div class="card">
      <h3>创建沙箱</h3>
      <div class="row">
        <input v-model="form.name" placeholder="名称（可选）" />
        <select v-model="form.template_id">
          <option v-for="t in templates" :key="t.id" :value="t.id">{{ t.name }} ({{ t.backend }}, {{ t.vcpu }}c/{{ t.memory_mb }}M)</option>
        </select>
        <select v-model="form.plan_id">
          <option value="">不绑定复现计划（门禁 UNVERIFIED）</option>
          <option v-for="p in plans" :key="p.id" :value="p.id">计划 #{{ p.id }} · {{ p.state }}</option>
        </select>
        <button class="primary" @click="create">创建</button>
      </div>
    </div>

    <div class="card">
      <table>
        <tr><th>ID</th><th>名称</th><th>状态</th><th>复现门禁</th><th>后端</th><th>SSH relay</th><th>操作</th></tr>
        <tr v-for="r in rows" :key="r.id">
          <td>{{ r.id }}</td>
          <td>{{ r.name }}</td>
          <td><span class="badge" :class="r.state">{{ r.state }}</span></td>
          <td><span class="badge" :class="r.repro_status">{{ r.repro_status }}</span></td>
          <td>{{ r.backend }}</td>
          <td>{{ r.ssh_port }}</td>
          <td>
            <button @click="openTerminal(r)">终端</button>
            <button style="margin-left: 6px" @click="remove(r.id)">删除</button>
          </td>
        </tr>
      </table>
      <p v-if="!rows.length" class="muted">暂无沙箱</p>
    </div>

    <div v-if="selected" class="card">
      <h3>终端 · 沙箱 #{{ selected.id }} {{ selected.name }}</h3>
      <div class="row" style="margin-bottom: 8px">
        <button @click="sendCommand('uname -a')">uname -a</button>
        <button @click="sendCommand('id')">id</button>
        <button @click="sendCommand('systemctl --no-pager --type=service --state=running | head')">运行服务</button>
        <button @click="sendCommand('docker ps || true')">docker ps</button>
      </div>
      <div id="termbox" class="term">{{ termOut || '连接中…' }}</div>
      <div class="row" style="margin-top: 8px">
        <input placeholder="输入命令后回车" @keyup.enter="(e) => { sendCommand(e.target.value); e.target.value = '' }" style="flex: 1" />
      </div>
      <div class="row" style="margin-top: 8px">
        <input v-model="previewPort" style="width: 90px" />
        <button @click="createPreview">创建预览</button>
        <a v-if="previewUrl" :href="previewUrl" target="_blank">{{ previewUrl }}</a>
        <span class="muted">预览经 auth_request 授权后由 relay 转发到 Guest 端口</span>
      </div>
    </div>
  </div>
</template>

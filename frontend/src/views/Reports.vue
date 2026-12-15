<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'

const props = defineProps({ projectId: Number })
const reports = ref([])
const current = ref(null)
const error = ref('')

async function load() {
  error.value = ''
  try {
    const data = await api.reports(props.projectId)
    reports.value = data.items || data
  } catch (e) {
    error.value = e.message
  }
}

async function open(row) {
  try {
    current.value = await api.report(props.projectId, row.id)
  } catch (e) {
    error.value = e.message
  }
}

function download(row) {
  const token = localStorage.getItem('vvp_token')
  window.open(`/api/v1/projects/${props.projectId}/reports/${row.id}/download?token=${encodeURIComponent(token)}`, '_blank')
}

onMounted(load)
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>报告</h2>
      <button @click="load">刷新</button>
    </div>
    <p v-if="error" style="color: var(--fail)">{{ error }}</p>
    <div class="card">
      <table>
        <tr><th>ID</th><th>标题</th><th>结论</th><th>版本</th><th>SHA-256</th><th>操作</th></tr>
        <tr v-for="r in reports" :key="r.id">
          <td>{{ r.id }}</td>
          <td>{{ r.title }}</td>
          <td><span class="badge" :class="r.verdict">{{ r.verdict }}</span></td>
          <td>v{{ r.version }}</td>
          <td class="muted">{{ (r.content_sha256 || '').slice(0, 16) }}…</td>
          <td>
            <button @click="open(r)">查看</button>
            <button style="margin-left: 6px" @click="download(r)">下载</button>
          </td>
        </tr>
      </table>
      <p v-if="!reports.length" class="muted">暂无报告</p>
    </div>
    <div v-if="current" class="card">
      <h3>报告 #{{ current.report?.id || current.id }}</h3>
      <p class="muted">verdict_reason：{{ current.report?.verdict_reason || current.content?.verdict_reason || '' }}</p>
      <iframe
        style="width: 100%; height: 640px; border: 1px solid var(--line); border-radius: 8px; background: #fff"
        :srcdoc="current.content || current.report?.content || '<p>无内容</p>'"
      />
    </div>
  </div>
</template>

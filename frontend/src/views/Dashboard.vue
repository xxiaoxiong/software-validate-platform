<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'

const props = defineProps({ projectId: Number })
const data = ref(null)
const nodes = ref([])
const error = ref('')

async function load() {
  error.value = ''
  try {
    data.value = await api.dashboard(props.projectId)
    nodes.value = await api.nodes()
  } catch (e) {
    error.value = e.message
  }
}

onMounted(load)
</script>

<template>
  <div>
    <div class="row" style="justify-content: space-between">
      <h2>总览</h2>
      <button @click="load">刷新</button>
    </div>
    <p v-if="error" style="color: var(--fail)">{{ error }}</p>
    <template v-if="data">
      <div class="grid" style="margin-bottom: 16px">
        <div class="kpi"><span class="muted">客户环境</span><b>{{ data.counts.customers }}</b></div>
        <div class="kpi"><span class="muted">快照</span><b>{{ data.counts.snapshots }}</b></div>
        <div class="kpi"><span class="muted">制品</span><b>{{ data.counts.artifacts }}</b></div>
        <div class="kpi"><span class="muted">沙箱</span><b>{{ data.counts.sandboxes }}</b></div>
        <div class="kpi"><span class="muted">部署运行</span><b>{{ data.counts.deployment_runs }}</b></div>
        <div class="kpi"><span class="muted">队列深度</span><b>{{ data.queue_depth }}</b></div>
      </div>
      <div class="card">
        <h3>执行节点</h3>
        <table>
          <tr><th>名称</th><th>状态</th><th>架构</th><th>KVM</th><th>允许基线</th><th>最后同步</th></tr>
          <tr v-for="n in nodes" :key="n.id">
            <td>{{ n.name }}</td>
            <td><span class="badge" :class="n.status">{{ n.status }}</span></td>
            <td>{{ n.arch }}</td>
            <td>{{ n.capabilities?.kvm ? '是' : '否' }}</td>
            <td>{{ (n.capabilities?.allowed_cpu_baselines || []).join(', ') }}</td>
            <td class="muted">{{ n.capabilities?.capabilities_synced_at }}</td>
          </tr>
        </table>
      </div>
      <div class="card">
        <h3>资源预留</h3>
        <p>vCPU {{ data.reservations.vcpu }} · 内存 {{ data.reservations.memory_mb }} MiB · 磁盘 {{ data.reservations.disk_gb }} GiB</p>
        <p class="muted">沙箱状态：{{ JSON.stringify(data.sandbox_states) }}</p>
      </div>
      <div class="card">
        <h3>最近报告</h3>
        <table>
          <tr><th>标题</th><th>结论</th><th>时间</th></tr>
          <tr v-for="r in data.recent_reports" :key="r.id">
            <td>{{ r.title }}</td>
            <td><span class="badge" :class="r.verdict">{{ r.verdict }}</span></td>
            <td class="muted">{{ r.created_at }}</td>
          </tr>
        </table>
      </div>
      <div class="card">
        <h3>最近失败任务</h3>
        <pre v-if="data.recent_failures.length">{{ JSON.stringify(data.recent_failures, null, 2) }}</pre>
        <p v-else class="muted">无</p>
      </div>
    </template>
  </div>
</template>

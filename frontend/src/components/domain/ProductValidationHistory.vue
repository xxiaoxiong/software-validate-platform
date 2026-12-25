<script setup>
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '../../api'
import { formatTime, validationPhaseLabel } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'
import Pagination from '../ui/Pagination.vue'

const props = defineProps({ projectId: Number, productId: Number, versionId: Number })
const page = ref(1)
const refresh = ref(0)
const records = ref(null)
const total = ref(0)
const pageSize = ref(20)
const loading = ref(false)
const error = ref('')

watch([() => props.projectId, () => props.productId, () => props.versionId], () => {
  page.value = 1
  total.value = 0
})
watch([() => props.projectId, () => props.productId, () => props.versionId, page, pageSize, refresh],
  async ([project, product, version, index, size], _previous, onCleanup) => {
    const control = new AbortController()
    onCleanup(() => control.abort())
    loading.value = true
    error.value = ''
    records.value = null
    try {
      const data = await api.productValidationHistory(project, product, version, index, size, control.signal)
      if (!control.signal.aborted) {
        const last = Math.max(1, Math.ceil(data.total / data.page_size))
        if (page.value > last) {
          page.value = last
          return
        }
        records.value = data
        total.value = data.total
        pageSize.value = data.page_size
      }
    } catch (failure) {
      if (!control.signal.aborted) error.value = failure.message
    } finally {
      if (!control.signal.aborted) loading.value = false
    }
  }, { immediate: true })

function changeSize(size) {
  pageSize.value = size
  page.value = 1
}
</script>

<template>
  <section class="surface list-card product-history" aria-labelledby="product-validation-history-title">
    <header class="section-heading">
      <h2 id="product-validation-history-title">历史验证</h2>
      <span v-if="records" class="muted">{{ records.total }} 条记录</span>
    </header>
    <StatePanel v-if="loading" kind="loading" title="正在读取验证记录" />
    <StatePanel v-else-if="error" kind="error" title="验证记录加载失败" :detail="error">
      <button type="button" @click="refresh++">重试</button>
    </StatePanel>
    <DataTable v-else-if="records?.items.length" label="当前版本的验证记录">
      <thead><tr><th scope="col">验证记录</th><th scope="col">阶段</th><th scope="col">状态</th><th scope="col">创建时间</th><th scope="col">报告</th></tr></thead>
      <tbody>
        <tr v-for="entry in records.items" :key="`${entry.source}-${entry.record_id}`">
          <th scope="row">
            <RouterLink v-if="entry.task_id" :to="{ name: 'validation-attempt-detail', params: { projectId, taskId: entry.task_id, attemptId: entry.record_id } }">{{ entry.title }}</RouterLink>
            <RouterLink v-else :to="{ name: 'deployment-detail', params: { projectId, runId: entry.deployment_id } }">独立部署 #{{ entry.deployment_id }}</RouterLink>
            <span v-if="entry.revision" class="muted"> · 尝试 {{ entry.revision }}</span>
          </th>
          <td>{{ validationPhaseLabel[entry.phase] || '准备' }}</td>
          <td><StatusBadge :status="entry.status" /></td>
          <td class="nowrap"><time :datetime="entry.created_at">{{ formatTime(entry.created_at) }}</time></td>
          <td class="nowrap"><RouterLink v-if="entry.report_id" :to="{ name: 'reports', params: { projectId }, query: { report: entry.report_id } }">报告 #{{ entry.report_id }} · v{{ entry.report_version }}</RouterLink><span v-else class="muted">—</span></td>
        </tr>
      </tbody>
    </DataTable>
    <StatePanel v-else title="当前版本暂无验证记录" />
    <Pagination v-if="!error && total > 0" label="历史验证分页" :total="total" :page="page" :page-size="pageSize" :disabled="loading" @update:page="next => { page = next }" @update:page-size="changeSize" />
  </section>
</template>

<style scoped>
.product-history { min-width: 0; margin-bottom: 0; }
</style>

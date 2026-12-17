<script setup>
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

defineProps({ drift: Object })

function describe(value) {
  if (value == null || value === '') return '未记录'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
</script>

<template>
  <section aria-label="部署前后环境漂移">
    <div v-if="drift?.status" class="toolbar"><StatusBadge :status="drift.status" /><span v-if="drift.reason" class="muted">{{ drift.reason }}</span></div>
    <DataTable v-if="drift?.changes?.length" label="环境漂移明细">
      <thead><tr><th scope="col">事实</th><th scope="col">部署前</th><th scope="col">部署后</th><th scope="col">分类</th></tr></thead>
      <tbody><tr v-for="row in drift.changes" :key="row.fact_key">
        <th scope="row"><code>{{ row.fact_key }}</code></th><td>{{ describe(row.before) }}</td><td>{{ describe(row.after) }}</td>
        <td><StatusBadge :status="row.expected ? 'STABLE' : 'DRIFT_DETECTED'" :label="row.expected ? '预期变化' : '非预期变化'" /></td>
      </tr></tbody>
    </DataTable>
    <StatePanel v-else-if="drift?.status === 'STABLE'" title="已复采的关注项无变化" />
    <StatePanel v-else title="暂无可比对的漂移明细" />
  </section>
</template>

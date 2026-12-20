<script setup>
import { computed, ref, watch } from 'vue'
import { formatTime } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ run: { type: Object, required: true } })
const selected = ref('')
const rounds = computed(() => props.run.check_runs || [])
const round = computed(() => (selected.value ? rounds.value.find(value => value.id === Number(selected.value)) : null) || rounds.value[0])
watch(() => props.run.id, () => { selected.value = '' })
const counts = computed(() => {
  const items = round.value?.items || []
  return [
    { label: '通过', count: items.filter(item => item.status === 'PASS').length },
    { label: '失败', count: items.filter(item => ['FAIL', 'ERROR'].includes(item.status)).length },
    { label: '跳过', count: items.filter(item => item.status === 'SKIP').length },
    { label: '未知', count: items.filter(item => item.status === 'UNKNOWN').length },
  ]
})

function describe(value) {
  if (value == null || value === '') return '未记录'
  return typeof value === 'object' ? JSON.stringify(value) : String(value)
}
</script>

<template>
  <section aria-label="自动检查轮次">
    <div v-if="round" class="toolbar">
      <div v-if="rounds.length > 1" class="row">
        <label for="deployment-check-round">检查轮次</label>
        <select id="deployment-check-round" v-model="selected">
          <option value="">最新一轮</option>
          <option v-for="entry in rounds.slice(1)" :key="entry.id" :value="String(entry.id)">#{{ entry.id }} · {{ formatTime(entry.started_at, { includeSeconds: true }) }}</option>
        </select>
      </div>
      <StatusBadge :status="round.state" />
      <time v-if="round.started_at" :datetime="round.started_at" class="muted">{{ formatTime(round.started_at, { includeSeconds: true }) }}</time>
    </div>
    <dl v-if="round?.items?.length" class="check-counts" aria-label="本轮检查结果汇总">
      <div v-for="entry in counts" :key="entry.label"><dt>{{ entry.label }}</dt><dd>{{ entry.count }}</dd></div>
    </dl>
    <DataTable v-if="round?.items?.length" class="auto-check-table" label="自动检查结果">
      <colgroup>
        <col class="check-name-col" /><col class="check-requirement-col" /><col class="check-status-col" />
        <col class="check-expectation-col" /><col class="check-measurement-col" /><col />
      </colgroup>
      <thead><tr><th scope="col">检查项</th><th scope="col">要求</th><th scope="col">结果</th><th scope="col">期望</th><th scope="col">Guest 实测</th><th scope="col">说明</th></tr></thead>
      <tbody><tr v-for="(item, index) in round.items" :key="index">
        <th scope="row">{{ item.name }}</th><td>{{ item.required == null ? '未记录' : item.required ? '必需' : '可选' }}</td>
        <td><StatusBadge :status="item.status" /></td>
        <td class="check-value">{{ describe(item.expected) }}</td><td class="check-value">{{ describe(item.actual) }}</td>
        <td class="check-value muted">{{ describe(item.detail) }}</td>
      </tr></tbody>
    </DataTable>
    <StatePanel v-else title="暂无自动检查结果" detail="部署完成后会在此显示配方检查及手动重跑的结果。" />
  </section>
</template>

<style scoped>
.auto-check-table :deep(table) { min-width: 50rem; table-layout: fixed; }
.check-name-col { width: 16%; }
.check-requirement-col { width: 4rem; }
.check-status-col { width: 6.5rem; }
.check-expectation-col { width: 24%; }
.check-measurement-col { width: 18%; }
.check-value { white-space: pre-wrap; overflow-wrap: anywhere; }
.auto-check-table :deep(.status-badge) { white-space: nowrap; }
.check-counts { display: flex; gap: var(--space-3); flex-wrap: wrap; margin: 0 0 var(--space-3); }
.check-counts > div { display: flex; align-items: baseline; gap: var(--space-2); padding: var(--space-2) var(--space-3); border: 1px solid var(--line); border-radius: var(--r-sm); }
.check-counts dt { color: var(--muted); font-size: 13px; }
.check-counts dd { margin: 0; font-variant-numeric: tabular-nums; font-weight: 650; }
</style>

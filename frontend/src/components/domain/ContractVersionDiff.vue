<script setup>
import { computed, ref } from 'vue'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ contracts: { type: Array, required: true } })
const dialog = ref(null)
const baseId = ref(null)
const targetId = ref(null)
const versions = computed(() => [...props.contracts].sort((left, right) => right.version - left.version))
const base = computed(() => props.contracts.find(contract => contract.id === baseId.value))
const target = computed(() => props.contracts.find(contract => contract.id === targetId.value))
const labels = { title: '名称', fact_key: '事实键', builtin: '内置检查', scope: '作用域', subject_id: '主体',
  operator: '比较方式', expected: '期望值', severity: '严重级别', fidelity: '复现精度', scheme: '版本比较语义',
  condition: '适用条件', rationale: '判定依据', remediation: '修复建议', missing_policy: '缺失策略', required: '必需项' }
const states = { added: ['新增', 'PASS'], removed: ['移除', 'WARNING'], changed: ['变更', 'DRIFT_DETECTED'] }

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical)
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]))
  }
  return value
}

const differences = computed(() => {
  if (!base.value || !target.value || baseId.value === targetId.value) return []
  const before = new Map(base.value.rules.map(rule => [rule.id, rule]))
  const after = new Map(target.value.rules.map(rule => [rule.id, rule]))
  const differences = []
  for (const id of new Set([...before.keys(), ...after.keys()])) {
    const left = before.get(id)
    const right = after.get(id)
    const fields = [...new Set([...Object.keys(left || {}), ...Object.keys(right || {})])]
      .filter(key => key !== 'id' && JSON.stringify(canonical(left?.[key])) !== JSON.stringify(canonical(right?.[key])))
      .map(key => ({ key, name: labels[key] || key, before: left?.[key], after: right?.[key] }))
    if (fields.length) differences.push({
      id, title: right?.title || left?.title, status: !left ? 'added' : !right ? 'removed' : 'changed',
      fields, rule: right || left,
    })
  }
  return differences
})
const counts = computed(() => Object.fromEntries(Object.keys(states).map(status =>
  [status, differences.value.filter(row => row.status === status).length])))

function text(value) {
  if (value === undefined) return '—'
  return typeof value === 'string' ? value : JSON.stringify(value)
}

function open() {
  if (versions.value.length < 2) return
  targetId.value = versions.value[0].id
  baseId.value = versions.value[1].id
  dialog.value.showModal()
}

defineExpose({ open })
</script>

<template>
  <dialog ref="dialog" class="confirm-dialog recipe-dialog" aria-labelledby="contract-diff-title">
    <div class="dialog-form">
      <h2 id="contract-diff-title">契约版本差异</h2>
      <div class="form-grid contract-diff-select">
        <label>基准版本<select v-model="baseId">
          <option v-for="row in versions" :key="row.id" :value="row.id">v{{ row.version }} · {{ row.state === 'published' ? '已发布' : '草稿' }}</option>
        </select></label>
        <label>目标版本<select v-model="targetId">
          <option v-for="row in versions" :key="row.id" :value="row.id">v{{ row.version }} · {{ row.state === 'published' ? '已发布' : '草稿' }}</option>
        </select></label>
      </div>
      <StatePanel v-if="baseId === targetId" title="请选择两个不同版本" />
      <StatePanel v-else-if="!differences.length" title="两个版本的规则字段一致" />
      <template v-else>
        <div class="row" aria-label="规则差异数量">
          <StatusBadge v-for="(state, status) in states" :key="status" :status="state[1]" :label="`${state[0]} ${counts[status]}`" />
        </div>
        <DataTable class="contract-diff-table" label="契约规则版本差异">
          <thead><tr><th scope="col">规则</th><th scope="col">变化</th><th scope="col">字段</th><th scope="col">基准值</th><th scope="col">目标值</th></tr></thead>
          <tbody v-for="row in differences" :key="row.id">
            <tr v-if="row.status !== 'changed'">
              <th scope="row"><code>{{ row.id }}</code><div v-if="row.title">{{ row.title }}</div></th>
              <td><StatusBadge :status="states[row.status][1]" :label="states[row.status][0]" /></td>
              <td colspan="3"><details>
                <summary>{{ row.rule.fact_key || row.rule.builtin }} · {{ row.rule.operator }}</summary>
                <pre>{{ JSON.stringify(row.rule, null, 2) }}</pre>
              </details></td>
            </tr>
            <template v-else>
              <tr v-for="(field, index) in row.fields" :key="field.key">
                <th v-if="index === 0" scope="rowgroup" :rowspan="row.fields.length"><code>{{ row.id }}</code><div v-if="row.title">{{ row.title }}</div></th>
                <td v-if="index === 0" :rowspan="row.fields.length"><StatusBadge :status="states[row.status][1]" :label="states[row.status][0]" /></td>
                <td>{{ field.name }}</td><td>{{ text(field.before) }}</td><td>{{ text(field.after) }}</td>
              </tr>
            </template>
          </tbody>
        </DataTable>
      </template>
      <footer class="dialog-actions"><button type="button" @click="dialog.close()">关闭</button></footer>
    </div>
  </dialog>
</template>

<style scoped>
.contract-diff-select { gap: var(--space-3); }
.contract-diff-table { max-height: 25rem; }
.contract-diff-table :is(td, th) { overflow-wrap: break-word; vertical-align: middle; }
.contract-diff-table summary { cursor: pointer; }
.contract-diff-table pre { max-height: 13rem; overflow: auto; }
</style>

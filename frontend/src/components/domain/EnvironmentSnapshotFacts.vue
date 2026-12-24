<script setup>
import { computed, ref } from 'vue'
import { formatTime } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ facts: { type: Array, required: true }, domains: { type: Array, required: true },
  domainOf: { type: Function, required: true } })
const currentDomain = ref('cpu')
const query = ref('')
const statuses = {
  COLLECTED: '已采集', NOT_COLLECTED: '未采集', NOT_PRESENT: '未检测到',
  NO_PERMISSION: '权限不足', NOT_SUPPORTED: '系统不支持', ERROR: '采集失败', SKIPPED: '已跳过',
}

function display(fact) {
  if (fact?.status !== 'COLLECTED' || fact.value == null) return '—'
  if (fact.sensitivity === 'sensitive') return '已隐藏敏感值'
  if (typeof fact.value === 'boolean') return fact.value ? '是' : '否'
  if (typeof fact.value === 'object') return JSON.stringify(fact.value)
  return String(fact.value)
}

function valueSummary(fact) {
  if (fact.status !== 'COLLECTED' || fact.sensitivity === 'sensitive') return ''
  if (Array.isArray(fact.value) && fact.value.length > 0) return `查看 ${fact.value.length} 项`
  if (display(fact).length > 120) return '查看完整值'
  return ''
}

const hostFacts = computed(() => new Map(props.facts.filter(fact => fact.scope === 'host' && !fact.subject_id)
  .map(fact => [fact.fact_key, fact])))
function value(key) {
  const fact = hostFacts.value.get(key)
  return fact?.status === 'COLLECTED' && fact.sensitivity !== 'sensitive' ? fact.value : undefined
}
function gib(number, scale) {
  return typeof number === 'number' ? `${(number / scale).toLocaleString('zh-CN', { maximumFractionDigits: 1 })} GiB` : '未实测'
}
const summary = computed(() => {
  const docker = value('container.docker.version')
  const network = props.facts.filter(fact => fact.fact_key.startsWith('network.connectivity.') &&
    fact.status === 'COLLECTED' && typeof fact.value?.reachable === 'boolean')
  return [
    ['CPU 与架构', value('cpu.arch') || '未实测', value('cpu.model') || 'CPU 型号未实测', 'cpu'],
    ['操作系统', value('os.pretty_name') || value('os.name') || value('os.id') || '未实测', value('os.kernel_release') || '内核未实测', 'os'],
    ['物理内存', gib(value('mem.total_kb'), 1024 ** 2), '', 'cpu'],
    ['根文件系统', value('storage.path./.fs') || '未实测', gib(value('storage.path./.total_bytes'), 1024 ** 3), 'storage'],
    ['Docker', docker || (value('container.docker.present') === false ? '未检测到' : '版本未实测'),
      value('container.docker.storage_driver') || '', 'container'],
    ['安全', value('security.selinux_mode') ? 'SELinux ' + value('security.selinux_mode') : 'SELinux 模式未实测',
      value('security.apparmor') ? 'AppArmor ' + value('security.apparmor') : '', 'security'],
    ['网络探测', network.length ? `${network.filter(fact => fact.value.reachable).length} / ${network.length} 可达` : '暂无授权目标探测结果',
      '', 'network'],
  ].map(([label, measured, detail, domain]) => ({ label, measured, detail, domain }))
})
const groups = computed(() => {
  const counts = new Map()
  for (const fact of props.facts) {
    const domain = props.domainOf(fact.fact_key)
    counts.set(domain, (counts.get(domain) || 0) + 1)
  }
  const domains = counts.has('other') ? [...props.domains, { key: 'other', label: '其他' }] : props.domains
  return domains.map(domain => ({ ...domain, count: counts.get(domain.key) || 0 }))
})
const selected = computed(() => {
  const term = query.value.trim().toLowerCase()
  return props.facts.filter(fact => (!currentDomain.value || props.domainOf(fact.fact_key) === currentDomain.value) &&
    (!term || [fact.fact_key, fact.subject_id, display(fact)].some(value => String(value ?? '').toLowerCase().includes(term))))
})
</script>

<template>
  <section class="surface snapshot-summary" aria-label="关键环境信息">
    <div v-for="item in summary" :key="item.label" class="snapshot-summary-item">
      <button type="button" class="text-button" @click="currentDomain = item.domain">{{ item.label }}</button>
      <strong>{{ item.measured }}</strong>
      <span v-if="item.detail" class="muted">{{ item.detail }}</span>
    </div>
  </section>
  <section class="surface snapshot-facts" aria-label="采集事实">
    <header class="section-heading">
      <h3>采集事实</h3>
      <span class="muted" role="status">{{ selected.length }} / {{ facts.length }} 条事实</span>
    </header>
    <nav class="section-nav" aria-label="事实领域">
      <button type="button" :aria-pressed="!currentDomain" @click="currentDomain = ''">全部</button>
      <button v-for="group in groups" :key="group.key" type="button" :aria-pressed="currentDomain === group.key"
        @click="currentDomain = group.key">{{ group.label }} <span class="muted">{{ group.count }}</span></button>
    </nav>
    <div class="toolbar"><div class="filter-field"><label for="snapshot-fact-query">搜索事实</label><input id="snapshot-fact-query" v-model="query" placeholder="事实键、主体或可见值" /></div></div>
    <DataTable v-if="selected.length" class="fact-table" label="环境事实">
      <thead><tr><th scope="col">事实键</th><th scope="col">实测值</th><th scope="col">采集状态</th><th scope="col">采集证据</th></tr></thead>
      <tbody><tr v-for="fact in selected" :key="fact.id">
        <th scope="row"><code>{{ fact.fact_key }}</code><small v-if="fact.subject_id" class="muted">{{ fact.subject_id }}</small></th>
        <td>
          <details v-if="valueSummary(fact)">
            <summary>{{ valueSummary(fact) }}</summary>
            <pre class="fact-value">{{ typeof fact.value === 'object' ? JSON.stringify(fact.value, null, 2) : display(fact) }}</pre>
          </details>
          <template v-else>{{ display(fact) }}<span v-if="fact.status === 'COLLECTED' && fact.sensitivity !== 'sensitive' && fact.unit" class="muted"> {{ fact.unit }}</span></template>
        </td>
        <td><StatusBadge :status="fact.status" :label="statuses[fact.status]" /></td>
        <td><details><summary>来源与时间</summary>
          <dl><dt>来源</dt><dd>{{ fact.source || '未记录' }}</dd><dt>采集时间</dt><dd><time :datetime="fact.collected_at">{{ formatTime(fact.collected_at) }}</time></dd>
            <template v-if="fact.note && fact.sensitivity !== 'sensitive'"><dt>采集备注</dt><dd>{{ fact.note }}</dd></template>
          </dl>
        </details></td>
      </tr></tbody>
    </DataTable>
    <StatePanel v-else :title="query ? '没有匹配的事实' : '当前领域暂无采集事实'" />
  </section>
</template>

<style scoped>
.snapshot-summary { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--space-2); padding: var(--space-3); }
.snapshot-summary-item { min-width: 0; display: grid; align-content: start; justify-items: start; gap: 8px; padding: var(--space-3); overflow-wrap: break-word; border: 1px solid var(--line); border-radius: 8px; }
.snapshot-summary-item:last-child { grid-column: span 2; }
.snapshot-summary-item button { min-height: 24px; padding: 0; }
.snapshot-summary-item strong { font-size: 1rem; }
.snapshot-facts { padding: var(--space-4); min-width: 0; }
.snapshot-facts .section-nav { margin-bottom: var(--space-3); }
.fact-table { max-height: 34rem; }
.fact-table :is(td, th) { overflow-wrap: break-word; }
.fact-table th:nth-child(1) { min-width: 10rem; }
.fact-table th:nth-child(3), .fact-table th:nth-child(4) { min-width: 7rem; }
.fact-table :is(small, dd) { display: block; }
.fact-table dl { margin-block: var(--space-2); }
.fact-table dd { margin: 0 0 var(--space-2); }
.fact-table dt { color: var(--muted); }
.fact-table summary { cursor: pointer; white-space: nowrap; }
.fact-value { max-height: 13rem; white-space: pre-wrap; overflow-wrap: anywhere; overflow: auto; }
@media (max-width: 900px) { .snapshot-summary { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
@media (max-width: 560px) {
  .snapshot-summary { grid-template-columns: minmax(0, 1fr); }
  .snapshot-summary-item:last-child { grid-column: auto; }
}
</style>

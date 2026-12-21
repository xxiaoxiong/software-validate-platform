<script setup>
import { computed, ref, watch } from 'vue'
import { formatTime } from '../../app/presentation'
import StatusBadge from '../ui/StatusBadge.vue'
import StatePanel from '../ui/StatePanel.vue'

const props = defineProps({ run: { type: Object, required: true } })
const filters = [
  { key: 'all', label: '全部' },
  { key: 'blocker', label: '阻断' },
  { key: 'unknown', label: '未验证' },
  { key: 'warning', label: '风险与告警' },
  { key: 'pass', label: '通过' },
  { key: 'irrelevant', label: '不适用' },
]
const severities = { blocker: '关键', warning: '告警', warn: '告警', info: '提示' }
const messages = {
  BLOCKED: '查看阻断原因及整改建议，再发起验证。当前结果禁止进入目标环境复现。',
  UNVERIFIED: '关键事实缺少可判定的证据。可生成供人工核对的复现计划。',
  PASS_WITH_RISK: '请核对风险并确认复现及验收范围。',
  PASS: '静态预检已通过。继续生成复现计划并执行实际部署。',
}

function group(item) {
  if (item.result === 'FAIL' && item.severity === 'blocker') return 'blocker'
  if (item.result === 'UNVERIFIED') return 'unknown'
  if (['RISK', 'FAIL'].includes(item.result)) return 'warning'
  return item.result === 'PASS' ? 'pass' : 'irrelevant'
}

function value(data) {
  if (data === null || data === undefined || data === '') return '—'
  return typeof data === 'object' ? JSON.stringify(data) : String(data)
}

const filter = ref('all')
const groups = computed(() => {
  const result = { all: [], blocker: [], unknown: [], warning: [], pass: [], irrelevant: [] }
  for (const item of props.run.items) result[group(item)].push(item)
  result.unknown.sort((left, right) => Number(right.severity === 'blocker') - Number(left.severity === 'blocker'))
  result.all = filters.slice(1).flatMap(option => result[option.key])
  return result
})
watch(() => props.run.id, () => {
  filter.value = ['blocker', 'unknown', 'warning'].find(key => groups.value[key].length) || 'all'
}, { immediate: true })
</script>

<template>
  <section class="precheck-result" aria-label="预检结果">
    <div class="precheck-summary">
      <div class="row precheck-summary-heading">
        <div class="row"><StatusBadge :status="run.summary.conclusion" /><span class="muted">{{ run.summary.total }} 条规则</span></div>
        <slot />
      </div>
      <p v-if="messages[run.summary.conclusion]">{{ messages[run.summary.conclusion] }}</p>
    </div>
    <nav class="row precheck-filters" aria-label="预检规则筛选">
      <button v-for="option in filters" :key="option.key" type="button" :aria-pressed="filter === option.key"
        :class="{ primary: filter === option.key }" @click="filter = option.key">
        {{ option.label }} {{ groups[option.key].length }}
      </button>
    </nav>
    <section class="precheck-rules" aria-label="规则列表" aria-live="polite">
      <StatePanel v-if="!groups[filter].length" title="此筛选下没有规则" />
      <article v-for="item in groups[filter]" :key="item.rule_id" class="precheck-rule">
        <div class="precheck-rule-name">
          <strong>{{ item.title || item.rule_id }}</strong>
          <code v-if="item.title">{{ item.rule_id }}</code>
        </div>
        <div class="precheck-rule-state">
          <StatusBadge :status="item.result" />
          <span class="muted">{{ severities[item.severity] || item.severity }}</span>
        </div>
        <dl class="precheck-values">
          <div><dt>软件要求</dt><dd>{{ value(item.expected) }}</dd></div>
          <div><dt>客户实测</dt><dd>{{ value(item.actual) }}</dd></div>
        </dl>
        <p v-if="item.reason" class="precheck-reason">{{ item.reason }}</p>
        <details class="precheck-evidence">
          <summary>依据与处理</summary>
          <dl class="precheck-values precheck-evidence-values">
            <div v-if="item.evidence?.fact_key"><dt>事实字段</dt><dd>{{ item.evidence.fact_key }}</dd></div>
            <div v-if="item.evidence?.source"><dt>采集来源</dt><dd>{{ item.evidence.source }}</dd></div>
            <div v-if="item.evidence?.status"><dt>采集状态</dt><dd>{{ item.evidence.status }}</dd></div>
            <div v-if="item.evidence?.fact_collected_at"><dt>采集时间</dt><dd>{{ formatTime(item.evidence.fact_collected_at) }}</dd></div>
            <div v-if="item.comparator"><dt>判定器</dt><dd>{{ item.comparator }} {{ item.comparator_version }}</dd></div>
            <div v-if="item.evidence?.rationale"><dt>规则说明</dt><dd>{{ item.evidence.rationale }}</dd></div>
            <div v-if="item.remediation"><dt>处理建议</dt><dd>{{ item.remediation }}</dd></div>
          </dl>
        </details>
      </article>
    </section>
  </section>
</template>

<style scoped>
.precheck-result { display: grid; gap: var(--space-3); margin-block-start: var(--space-3); }
.precheck-summary { padding: var(--space-3); background: var(--panel-muted); border: 1px solid var(--line); border-radius: var(--r); }
.precheck-summary-heading { justify-content: space-between; }
.precheck-summary p { margin-block: var(--space-2) 0; }
.precheck-rules { display: grid; gap: var(--space-2); }
.precheck-rule { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--space-2) var(--space-4); padding: var(--space-3); border: 1px solid var(--line); border-radius: var(--r); overflow-wrap: anywhere; }
.precheck-rule-name { display: grid; gap: var(--space-1); }
.precheck-rule-name code { color: var(--muted); }
.precheck-rule-state { display: flex; align-items: start; flex-wrap: wrap; gap: var(--space-2); }
.precheck-rule-state .muted { padding-top: 3px; }
.precheck-values { grid-column: 1 / -1; display: grid; grid-template-columns: repeat(auto-fit, minmax(min(13rem, 100%), 1fr)); gap: var(--space-2); margin: 0; }
.precheck-values dt { color: var(--muted); font-size: 12px; }
.precheck-values dd { margin: var(--space-1) 0 0; }
.precheck-reason, .precheck-evidence { grid-column: 1 / -1; margin: 0; }
.precheck-evidence summary { color: var(--brand-text); cursor: pointer; }
.precheck-evidence-values { margin-block-start: var(--space-2); }
</style>

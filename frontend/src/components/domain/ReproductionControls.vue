<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({ plan: { type: Object, required: true }, busy: Boolean, editable: Boolean })
const emit = defineEmits(['revise'])
const form = ref({ node: '', template: '', timezone: '', swappiness: '', reason: '' })
const data = computed(() => props.plan.plan || {})
const candidates = computed(() => data.value.node_candidates || [])
const templates = computed(() => (data.value.template_candidates || []).filter(row =>
  row.node_ids.length && (!form.value.node || row.node_ids.includes(Number(form.value.node)))))
const selectedTemplate = computed(() => templates.value.find(row => row.id === Number(form.value.template)))
const adjustment = computed(() => Boolean(form.value.timezone || form.value.swappiness !== ''))
const canRevise = computed(() => props.editable && ['DRAFT', 'DRAFT_MANUAL_REVIEW'].includes(props.plan.state))

watch(() => props.plan.id, () => {
  const values = data.value.controlled_adjustments || {}
  form.value = { node: data.value.fixed_node ? String(data.value.selected_node_id) : '',
    template: data.value.selected_template_id ? String(data.value.selected_template_id) : '', timezone: values.timezone || '',
    swappiness: values.vm_swappiness ?? '', reason: data.value.adjustment_reason || '' }
}, { immediate: true })

function changeNode() {
  if (!templates.value.some(row => row.id === Number(form.value.template))) form.value.template = ''
}

function revise() {
  if (!canRevise.value || props.busy || (adjustment.value && !form.value.reason.trim())) return
  const systemProfile = {}
  if (form.value.timezone) systemProfile.timezone = form.value.timezone
  if (form.value.swappiness !== '') systemProfile.vm_swappiness = Number(form.value.swappiness)
  emit('revise', { node_id: Number(form.value.node) || null, template_id: Number(form.value.template) || null,
    system_profile: systemProfile, reason: form.value.reason.trim() })
}
</script>

<template>
  <section v-if="canRevise || data.supersedes_plan_id" class="plan-controls" aria-label="节点与模板候选">
    <header class="plan-controls-heading">
      <h4>选择执行方案</h4>
      <p v-if="data.supersedes_plan_id" class="muted">上一版计划 #{{ data.supersedes_plan_id }} · 当前计划 #{{ plan.id }}</p>
    </header>
    <form v-if="canRevise" class="plan-revision" @submit.prevent="revise">
      <div class="plan-selectors">
        <label for="plan-node">执行节点候选</label>
        <select id="plan-node" v-model="form.node" :disabled="busy" @change="changeNode">
          <option value="">按实际能力选择</option>
          <option v-for="candidate in candidates" :key="candidate.id" :value="String(candidate.id)" :disabled="!candidate.eligible">
            {{ candidate.name }} · {{ candidate.backend.toUpperCase() }} · {{ candidate.eligible ? candidate.baseline || '待复核基线' : '缺同节点的验证能力' }}
          </option>
        </select>
        <label for="plan-template">环境模板候选</label>
        <select id="plan-template" v-model="form.template" :disabled="busy">
          <option value="">保持镜像与节点组合</option>
          <option v-for="candidate in templates" :key="candidate.id" :value="String(candidate.id)">
            {{ candidate.name }} · {{ candidate.vcpu }} vCPU · {{ candidate.memory_mb }} MiB · {{ candidate.disk_gb }} GiB
          </option>
        </select>
      </div>
      <p v-if="!templates.length" class="muted">当前节点没有经过同节点镜像验证的匹配模板。</p>
      <dl v-if="selectedTemplate" class="resource-strip plan-template-resources" aria-label="所选模板资源">
        <div><dt>CPU</dt><dd>{{ selectedTemplate.vcpu }} vCPU</dd></div>
        <div><dt>内存</dt><dd>{{ selectedTemplate.memory_mb }} MiB</dd></div>
        <div><dt>磁盘</dt><dd>{{ selectedTemplate.disk_gb }} GiB</dd></div>
        <div><dt>网络</dt><dd>{{ { isolated: '隔离', allowlist: '出站白名单' }[selectedTemplate.network] || selectedTemplate.network }}</dd></div>
      </dl>
      <details :open="adjustment || undefined">
        <summary>受控参数调整</summary>
        <div class="plan-selectors">
          <label for="plan-timezone">调整后时区</label>
          <input id="plan-timezone" v-model.trim="form.timezone" :disabled="busy" maxlength="100" placeholder="留空采用原目标" />
          <label for="plan-swappiness">调整后 vm.swappiness</label>
          <input id="plan-swappiness" v-model.number="form.swappiness" :disabled="busy" type="number" min="0" max="100" placeholder="留空采用原目标" />
          <label v-if="adjustment" for="plan-revision-reason">调整原因和适用范围</label>
          <textarea v-if="adjustment" id="plan-revision-reason" v-model.trim="form.reason" :disabled="busy" maxlength="1000" required />
        </div>
      </details>
      <button type="submit" :disabled="busy || (adjustment && !form.reason.trim())">重新生成计划</button>
    </form>
  </section>
</template>

<style scoped>
.plan-controls { margin-block: var(--space-5); border: 1px solid var(--line); border-radius: var(--r); }
.plan-controls-heading { display: flex; flex-wrap: wrap; gap: var(--space-2) var(--space-4); align-items: baseline; padding: var(--space-3) var(--space-4); background: var(--panel-muted); border-radius: var(--r) var(--r) 0 0; }
.plan-controls-heading :is(h4, p) { margin: 0; }
.plan-revision { display: grid; gap: var(--space-3); padding: var(--space-4); }
.plan-revision > button { justify-self: start; }
.plan-template-resources { padding: var(--space-3) var(--space-4); background: var(--panel-muted); border-radius: var(--r-sm); }
.plan-selectors { display: grid; grid-template-columns: minmax(9rem, auto) minmax(0, 1fr); gap: var(--space-2) var(--space-3); align-items: center; }
.plan-selectors :is(input, select, textarea) { min-width: 0; width: 100%; }
.plan-revision details { border-block: 1px solid var(--line); padding-block: var(--space-2); }
details .plan-selectors { margin-block: var(--space-3) var(--space-2); }
@media (max-width: 620px) { .plan-selectors { grid-template-columns: minmax(0, 1fr); } }
</style>

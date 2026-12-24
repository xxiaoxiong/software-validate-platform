<script setup>
import { nextTick, ref } from 'vue'
import { Plus, Trash2 } from '@lucide/vue'
import schema from '../../../../shared/schemas/deployment-contract.schema.json'
import dictionary from '../../../../shared/schemas/fact-dictionary.json'
import { api } from '../../api'

const props = defineProps({ projectId: Number, versionId: Number })
const emit = defineEmits(['saved'])
const modal = ref(null)
const rows = ref([])
const currentId = ref(null)
const advanced = ref(false)
const raw = ref('')
const loadingFile = ref(false)
const error = ref('')
const saving = ref(false)
const fields = dictionary.fields || dictionary.facts || {}
const domains = dictionary.domains
const fieldGroups = Object.fromEntries(Object.keys(domains).map(key =>
  [key, Object.entries(fields).filter(([, definition]) => definition.domain === key)]))
const operators = schema.definitions.rule.properties.operator.enum
const scopes = schema.definitions.rule.properties.scope.enum
const precision = schema.definitions.rule.properties.fidelity.enum
const schemes = schema.definitions.rule.properties.scheme.enum
const noValue = new Set(['exists', 'absent', 'not_exists'])
const arrays = new Set(['in', 'not_in', 'contains_all', 'contains_any', 'range'])
const ordered = new Set(['gt', 'gte', 'lt', 'lte'])

function wrap(rule) {
  const condition = rule.condition || {}
  const expected = Object.hasOwn(rule, 'expected') ? rule.expected : ''
  return {
    rule: { ...rule },
    domain: fields[rule.fact_key]?.domain || '',
    target: rule.builtin ? 'builtin' : 'fact',
    conditionEnabled: Boolean(rule.condition),
    conditionDraft: { ...condition },
    expectedType: typeof expected === 'object' ? 'json' : typeof expected,
    expectedText: typeof expected === 'string' ? expected : JSON.stringify(expected),
    conditionText: condition.expected === undefined ? '' : JSON.stringify(condition.expected),
  }
}

function add() {
  rows.value.push(wrap({
    id: '', title: '', fact_key: '', operator: 'eq', severity: 'warn', scope: 'host', fidelity: 'EXACT',
    missing_policy: 'UNVERIFIED', required: true,
  }))
}

function valueOf(row) {
  if (noValue.has(row.rule.operator)) return undefined
  if (arrays.has(row.rule.operator) && row.expectedType !== 'json') throw new Error('集合或区间规则需要 JSON 数组。')
  if (ordered.has(row.rule.operator) && row.expectedType !== 'number') throw new Error('数值比较器需要数字。')
  if (row.expectedType === 'number') {
    const value = Number(row.expectedText)
    if (!row.expectedText.trim() || !Number.isFinite(value)) throw new Error('请输入有效数字。')
    return value
  }
  if (row.expectedType === 'boolean') {
    if (!['true', 'false'].includes(row.expectedText.trim())) throw new Error('布尔值只能填写 true 或 false。')
    return row.expectedText.trim() === 'true'
  }
  if (row.expectedType === 'json') {
    const value = JSON.parse(row.expectedText)
    if (arrays.has(row.rule.operator) && !Array.isArray(value)) throw new Error('集合或区间规则需要 JSON 数组。')
    if (row.rule.operator === 'range' && (value.length !== 2 || value.some(bound => typeof bound !== 'number' || !Number.isFinite(bound)) || value[0] > value[1])) {
      throw new Error('区间需要两个从小到大排列的数字。')
    }
    return value
  }
  return row.expectedText
}

function visualRules() {
  return rows.value.map(row => {
    const rule = { ...row.rule }
    if (row.target === 'builtin') delete rule.fact_key
    else delete rule.builtin
    if (noValue.has(rule.operator)) delete rule.expected
    else rule.expected = valueOf(row)
    if (row.conditionEnabled) {
      rule.condition = { ...row.conditionDraft }
      if (noValue.has(rule.condition.operator)) delete rule.condition.expected
      else rule.condition.expected = JSON.parse(row.conditionText)
    } else delete rule.condition
    return rule
  })
}

function changeMode() {
  error.value = ''
  try {
    if (advanced.value) {
      const list = JSON.parse(raw.value)
      if (!Array.isArray(list) || !list.length) throw new Error('规则必须是非空 JSON 数组。')
      rows.value = list.map(wrap)
    } else raw.value = JSON.stringify(visualRules(), null, 2)
    advanced.value = !advanced.value
  } catch (failure) {
    error.value = failure.message
  }
}

async function readRuleFile(event) {
  const field = event.currentTarget
  const file = field.files?.[0]
  if (!file || loadingFile.value) return
  loadingFile.value = true
  error.value = ''
  try {
    const content = JSON.parse(await file.text())
    const rules = Array.isArray(content) ? content : content?.rules
    if (!Array.isArray(rules) || !rules.length || rules.some(rule => !rule || typeof rule !== 'object' || Array.isArray(rule))) {
      throw new Error('请选择包含非空规则列表的契约 JSON。')
    }
    raw.value = JSON.stringify(rules, null, 2)
  } catch (failure) {
    error.value = failure.message
  } finally {
    loadingFile.value = false
    field.value = ''
  }
}

async function open(contract, copy = false) {
  currentId.value = !copy ? contract?.id ?? null : null
  rows.value = (contract?.rules || []).map(wrap)
  if (!rows.value.length) add()
  advanced.value = false
  raw.value = ''
  error.value = ''
  await nextTick()
  modal.value.showModal()
}

async function save() {
  if (saving.value) return
  error.value = ''
  saving.value = true
  try {
    const rules = advanced.value ? JSON.parse(raw.value) : visualRules()
    if (!Array.isArray(rules) || !rules.length) throw new Error('契约至少包含一条规则。')
    const row = currentId.value
      ? await api.saveContract(props.projectId, currentId.value, { rules })
      : await api.createContract(props.projectId, props.versionId, { rules })
    emit('saved', row)
    modal.value.close()
  } catch (failure) {
    error.value = failure.message
  } finally {
    saving.value = false
  }
}

defineExpose({ open })
</script>

<template>
  <dialog ref="modal" class="confirm-dialog recipe-dialog" aria-labelledby="contract-editor-title" @cancel.prevent="!saving && modal.close()">
    <form class="dialog-form" @submit.prevent="save">
      <h2 id="contract-editor-title">{{ currentId ? '编辑契约草稿' : '创建契约草稿' }}</h2>
      <div class="toolbar"><button type="button" :disabled="loadingFile" @click="changeMode">{{ advanced ? '返回可视化编辑' : '高级 JSON' }}</button></div>
      <template v-if="advanced">
        <label>导入规则文件<input type="file" accept=".json,application/json" :disabled="loadingFile || saving" @change="readRuleFile" /></label>
        <label>规则 JSON<textarea v-model="raw" class="mono" rows="16" spellcheck="false" required /></label>
      </template>
      <template v-else>
        <datalist id="contract-fact-keys">
          <option v-for="(fact, key) in fields" :key="key" :value="key">{{ fact.desc }}</option>
        </datalist>
        <fieldset v-for="(row, index) in rows" :key="index" class="editor-fieldset">
          <legend>规则 {{ index + 1 }}</legend>
          <div class="form-grid">
            <label>规则标识<input v-model.trim="row.rule.id" required /></label>
            <label>规则名称<input v-model.trim="row.rule.title" /></label>
            <label>比较对象<select v-model="row.target"><option value="fact">环境事实</option><option value="builtin">内置检查</option></select></label>
            <template v-if="row.target === 'fact'">
              <label>环境领域<select v-model="row.domain"><option value="">全部领域</option>
                <option v-for="(label, key) in domains" :key="key" :value="key">{{ label }}</option>
              </select></label>
              <datalist v-if="row.domain" :id="`contract-facts-${index}`">
                <option v-for="[key, fact] in fieldGroups[row.domain]" :key="key" :value="key">{{ fact.desc }}</option>
              </datalist>
              <label>事实键<input v-model.trim="row.rule.fact_key" :list="row.domain ? `contract-facts-${index}` : 'contract-fact-keys'" required />
                <small v-if="fields[row.rule.fact_key]" class="muted">{{ fields[row.rule.fact_key].desc }} · {{ fields[row.rule.fact_key].value_type }} {{ fields[row.rule.fact_key].unit }}</small>
              </label>
            </template>
            <label v-else>内置检查<select v-model="row.rule.builtin" required><option value="">选择</option><option v-for="key in ['arch_match','cpu_baseline','disk_space','package_manager','external_api']" :key="key" :value="key">{{ key }}</option></select></label>
            <label>作用域<select v-model="row.rule.scope"><option v-for="value in scopes" :key="value">{{ value }}</option></select></label>
            <label v-if="row.rule.scope && row.rule.scope !== 'host'">主体 ID<input v-model.trim="row.rule.subject_id" /></label>
            <label>比较方式<select v-model="row.rule.operator"><option v-for="value in operators" :key="value">{{ value }}</option></select></label>
            <label v-if="!noValue.has(row.rule.operator)">值类型<select v-model="row.expectedType"><option value="string">文本</option><option value="number">数字</option><option value="boolean">布尔</option><option value="json">JSON 对象或数组</option></select></label>
            <label v-if="!noValue.has(row.rule.operator)">期望值<input v-model="row.expectedText" required /></label>
            <label>严重级别<select v-model="row.rule.severity"><option value="blocker">阻断</option><option value="warn">警告</option><option value="info">信息</option></select></label>
            <label>复现精度<select v-model="row.rule.fidelity"><option v-for="value in precision" :key="value">{{ value }}</option></select></label>
            <label v-if="row.rule.operator.startsWith('version_')">版本比较语义<select v-model="row.rule.scheme"><option v-for="value in schemes" :key="value">{{ value }}</option></select></label>
            <label>缺失时<select v-model="row.rule.missing_policy"><option value="UNVERIFIED">未验证</option><option value="FAIL">失败</option><option value="NOT_APPLICABLE">不适用</option></select></label>
          </div>
          <label>判定依据<input v-model="row.rule.rationale" /></label>
          <label>修复建议<input v-model="row.rule.remediation" /></label>
          <label><input v-model="row.conditionEnabled" type="checkbox" />使用适用条件</label>
          <div v-if="row.conditionEnabled" class="form-grid">
            <label>条件事实键<input v-model.trim="row.conditionDraft.fact_key" list="contract-fact-keys" required /></label>
            <label>条件比较器<select v-model="row.conditionDraft.operator" required><option v-for="value in operators" :key="value">{{ value }}</option></select></label>
            <label v-if="!noValue.has(row.conditionDraft.operator)">条件值（JSON）<input v-model="row.conditionText" placeholder='"ubuntu"' required /></label>
          </div>
          <div class="row"><label><input v-model="row.rule.required" type="checkbox" />必需</label>
            <button type="button" :disabled="rows.length < 2" :aria-label="'删除规则 ' + (index + 1)" @click="rows.splice(index, 1)"><Trash2 :size="15" /></button></div>
        </fieldset>
        <button type="button" @click="add"><Plus :size="15" />添加规则</button>
      </template>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <div class="dialog-actions"><button type="button" :disabled="saving" @click="modal.close()">取消</button>
        <button class="primary" :disabled="saving || loadingFile">保存草稿</button></div>
    </form>
  </dialog>
</template>

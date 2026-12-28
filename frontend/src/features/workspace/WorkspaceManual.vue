<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { Plus, RefreshCw, Trash2 } from '@lucide/vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import { formatTime } from '../../app/presentation'
import { formatEndpointLayerSummary } from './actions'

const props = defineProps<{
  manual: Record<string, any>
  canAccept?: boolean
  isEngineer?: boolean
  busy?: string
  sandboxRunning?: boolean
  convertResult?: Record<string, any> | null
}>()

const emit = defineEmits<{
  verify: []
  save: [payload: { steps: Array<Record<string, any>>; notes: string }]
  convert: [payload: { name: string; service: string; steps: Array<{ name: string; command: string }> }]
  'switch-tab': [tab: string]
}>()

const manualSteps = ref<Array<Record<string, any>>>([])
const manualNotes = ref('')
const manualDirty = ref(false)
const newStep = ref({ name: '', command: '', note: '' })
const convertForm = ref({ name: '', service: '' })
const localError = ref('')
let syncing = false

const stateLabel = computed(() => {
  const map: Record<string, string> = {
    ACTIVE: '记录中', VERIFIED: '复检通过（探索记录）', CHECK_FAILED: '复检未通过',
    CONVERTED: '已转配方草稿', CLOSED: '已关闭',
  }
  return map[props.manual?.state] || props.manual?.state || '记录中'
})

function syncFromProps() {
  if (manualDirty.value || !props.manual) return
  syncing = true
  manualSteps.value = JSON.parse(JSON.stringify(props.manual.steps || []))
  manualNotes.value = props.manual.notes || ''
  nextTick(() => { syncing = false })
}

function resetLocalEdits() {
  manualDirty.value = false
  syncFromProps()
}

function addManualStep() {
  if (!newStep.value.name && !newStep.value.command) return
  manualSteps.value.push({
    name: newStep.value.name || `步骤 ${manualSteps.value.length + 1}`,
    command: newStep.value.command, note: newStep.value.note,
  })
  newStep.value = { name: '', command: '', note: '' }
  manualDirty.value = true
}

function removeManualStep(index: number) {
  manualSteps.value.splice(index, 1)
  manualDirty.value = true
}

function onSave() {
  emit('save', { steps: JSON.parse(JSON.stringify(manualSteps.value)), notes: manualNotes.value })
  manualDirty.value = false
}

function onConvert() {
  localError.value = ''
  const steps = manualSteps.value.filter(row => row.command && String(row.command).trim())
    .map(row => ({ name: row.name, command: row.command }))
  if (!steps.length) { localError.value = '至少需要一条包含命令的步骤才能转为配方草稿。'; return }
  emit('convert', {
    name: convertForm.value.name || `手工探索整理配方 #${props.manual.id}`,
    service: convertForm.value.service, steps,
  })
}

function endpointConclusionLabel(row: Record<string, any>) {
  const s = formatEndpointLayerSummary(row as any, { sandboxState: 'RUNNING' })
  return s.statusLabel
}

watch(() => props.manual?.id, () => { manualDirty.value = false; convertForm.value = { name: '', service: '' } })
watch(() => [props.manual?.steps, props.manual?.notes], syncFromProps, { deep: true, immediate: true })
watch(manualSteps, () => { if (!syncing) manualDirty.value = true }, { deep: true })
watch(manualNotes, () => { if (!syncing) manualDirty.value = true })
</script>

<template>
  <div class="surface ws-panel manual-panel" aria-label="手工安装与探索">
    <header class="panel-head">
      <div>
        <h3>手工安装与探索
          <StatusBadge :status="manual.state === 'VERIFIED' ? 'VERIFIED' : manual.state === 'CHECK_FAILED' ? 'FAILED' : 'WAITING_USER'" :label="stateLabel" />
        </h3>
        <p class="muted small">操作人 {{ manual.operator }} · 环境指纹 <code>{{ manual.environment_fingerprint }}</code></p>
      </div>
      <div class="row wrap">
        <button type="button" :disabled="!sandboxRunning" @click="emit('switch-tab', 'terminal')">打开 Guest 终端</button>
        <button type="button" :disabled="!sandboxRunning" @click="emit('switch-tab', 'files')">上传 / 浏览文件</button>
      </div>
    </header>

    <div class="notice-warn-box">
      <strong>手工模式指引：</strong>交付文件已准备/可上传到 Guest 目录 <code>/opt/vvp-app</code>。请先在「文件」确认安装包就绪，再直接打开「终端」执行安装（终端命令经审计与敏感脱敏）。完成后回到此处点击「安装完成，检查当前应用」执行真实复检。
    </div>
    <p class="notice-warn-box">手工安装结果仅作为<strong>探索/诊断记录</strong>，不能直接签正式结论；正式验证需审阅步骤并保存为配方后，在<strong>干净 Guest 重新执行新尝试</strong>。</p>

    <p v-if="localError" class="inline-error" role="alert">{{ localError }}</p>

    <div class="row wrap">
      <button type="button" class="primary" :disabled="busy === 'manual-verify' || !canAccept || !sandboxRunning" @click="emit('verify')">
        <RefreshCw :size="15" />{{ busy === 'manual-verify' ? '正在复采与探测…' : '安装完成，检查当前应用（复检）' }}
      </button>
      <button type="button" :disabled="Boolean(busy) || !canAccept" @click="onSave">保存步骤与备注</button>
      <span v-if="manualDirty" class="muted small">有未保存的本地修改（自动刷新不会覆盖） <button type="button" class="link-button" @click="resetLocalEdits">放弃本地改动</button></span>
    </div>

    <h4>已记录的安装步骤（可编辑为可重放命令）</h4>
    <div v-if="manualSteps.length" class="manual-steps">
      <div v-for="(step, index) in manualSteps" :key="index" class="manual-step">
        <input v-model.trim="step.name" maxlength="160" placeholder="步骤名称" aria-label="步骤名称" />
        <textarea v-model="step.command" rows="2" maxlength="4000" placeholder="实际执行的命令（用于转为配方草稿）" aria-label="步骤命令"></textarea>
        <div class="row">
          <input v-model.trim="step.note" maxlength="1000" placeholder="备注（可选）" aria-label="步骤备注" />
          <button type="button" class="link-button" @click="removeManualStep(index)"><Trash2 :size="14" />移除</button>
        </div>
      </div>
    </div>
    <p v-else class="muted small">尚未记录步骤；在终端执行安装命令后，可把关键命令补充到下方并点击「保存步骤与备注」。</p>
    <div class="manual-add">
      <input v-model.trim="newStep.name" maxlength="160" placeholder="步骤名称，如：安装依赖" aria-label="新步骤名称" />
      <input v-model.trim="newStep.command" maxlength="4000" placeholder="命令，如：sudo dpkg -i packages/*.deb" aria-label="新步骤命令" />
      <input v-model.trim="newStep.note" maxlength="1000" placeholder="备注" aria-label="新步骤备注" />
      <button type="button" @click="addManualStep"><Plus :size="14" />添加步骤</button>
    </div>
    <div class="field">
      <label for="ws-manual-notes">安装备注（排查线索、配置改动）</label>
      <textarea id="ws-manual-notes" v-model="manualNotes" rows="3" maxlength="4000"></textarea>
    </div>

    <div v-if="isEngineer" class="convert-panel">
      <h4>转为可复用配方草稿</h4>
      <div class="form-grid-2">
        <div><label for="ws-convert-name">配方名称</label><input id="ws-convert-name" v-model.trim="convertForm.name" maxlength="160" placeholder="默认：手工探索整理配方" /></div>
        <div><label for="ws-convert-service">systemd 服务名（可选）</label><input id="ws-convert-service" v-model.trim="convertForm.service" maxlength="120" /></div>
      </div>
      <div class="row wrap">
        <button type="button" :disabled="busy === 'manual-convert' || !manualSteps.some(s => s.command)" @click="onConvert">
          {{ busy === 'manual-convert' ? '正在生成…' : '保存并生成配方草稿（需在干净 Guest 重放）' }}
        </button>
      </div>
      <p v-if="convertResult" class="notice-ok-box" role="status">已生成配方草稿 #{{ convertResult.recipe_id }}（需工程师审阅并在干净 Guest 重放后才可正式验证）。请新建干净验证尝试选用该配方。</p>
    </div>

    <div v-if="manual.conclusion && Object.keys(manual.conclusion).length" class="manual-conclusion">
      <h4>最近复检结论</h4>
      <dl class="info-dl">
        <div><dt>检查时间</dt><dd>{{ formatTime(manual.conclusion.checked_at) }}</dd></div>
        <div><dt>Guest 状态</dt><dd>{{ manual.conclusion.sandbox_state }} · 复现 {{ manual.conclusion.repro_status || '—' }}</dd></div>
        <div><dt>Guest 复采快照</dt><dd>{{ manual.conclusion.guest_snapshot_id || '未取得' }}</dd></div>
        <div><dt>监听端口</dt><dd>{{ (manual.conclusion.listening_ports || []).map((p: any) => p.port).join(', ') || '未发现' }}</dd></div>
        <div><dt>检查范围说明</dt><dd>{{ manual.conclusion.scope_note }}</dd></div>
      </dl>
      <div v-if="(manual.conclusion.endpoints || []).length" class="ws-table-wrap">
        <table class="ws-table">
          <thead><tr><th>入口</th><th>探测结论</th><th>下一步</th></tr></thead>
          <tbody>
            <tr v-for="row in manual.conclusion.endpoints" :key="row.endpoint_id">
              <td>{{ row.name }} (:{{ row.port }})</td>
              <td>{{ endpointConclusionLabel(row) }}</td>
              <td>{{ row.next_step || '—' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="manual.conclusion.collect_error" class="inline-error">复采失败：{{ manual.conclusion.collect_error }}</p>
    </div>
  </div>
</template>

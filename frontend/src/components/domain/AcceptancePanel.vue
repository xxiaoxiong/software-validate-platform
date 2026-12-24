<script setup>
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import { api, downloadArtifact } from '../../api'
import { confirmAction } from '../../app/confirm'
import StatusBadge from '../ui/StatusBadge.vue'
import StatePanel from '../ui/StatePanel.vue'
import DataTable from '../ui/DataTable.vue'
import ArtifactEvidencePicker from './ArtifactEvidencePicker.vue'

const props = defineProps({ projectId: Number, run: Object, editable: Boolean })
const emit = defineEmits(['updated'])
const selected = ref('')
const result = ref('PASS')
const note = ref('')
const evidence = ref(null)
const busy = ref(false)
const error = ref('')
const downloading = ref(null)
const downloadError = ref('')
const appUrl = ref('')
const records = computed(() => Object.fromEntries((props.run?.acceptance || []).map(item => [item.item, item])))
const selectedItem = computed(() => props.run?.checklist?.items.find(item => item.id === selected.value))
const coverage = computed(() => props.run?.acceptance_coverage || {})
const canWrite = computed(() => props.editable && props.run?.checklist && !props.run?.acceptance_signed_at && !['QUEUED', 'RUNNING', 'UNKNOWN'].includes(props.run?.state))
const canSign = computed(() => canWrite.value && props.run.state === 'SUCCEEDED' && !props.run.result?.diagnostic_mode
  && coverage.value.required_count > 0 && !coverage.value.missing?.length && !coverage.value.blocked?.length)
const states = [{ code: 'PASS', label: '通过' }, { code: 'FAIL', label: '失败' }, { code: 'BLOCKED', label: '阻断' }, { code: 'NOT_TESTED', label: '未测试' }]
const requiresSkipReason = computed(() => selectedItem.value?.required === false && result.value === 'NOT_TESTED')

watch(selected, key => {
  const entry = records.value[key]
  note.value = entry?.note || ''
  result.value = entry?.status || 'PASS'
  evidence.value = entry?.evidence_artifact_id ? { id: entry.evidence_artifact_id, sha256: entry.evidence_sha256 } : null
})
watch(() => props.run?.id, () => { selected.value = ''; error.value = ''; downloadError.value = '' })
watch(() => [props.run?.sandbox_id, props.run?.sandbox_state], async ([sandboxId, state]) => {
  appUrl.value = ''
  if (!sandboxId || state !== 'RUNNING') return
  try {
    const list = await api.endpoints(props.projectId, { sandbox_id: sandboxId })
    appUrl.value = (list || []).find(item => item.access?.url)?.access?.url || ''
  } catch { appUrl.value = '' }
}, { immediate: true })

async function downloadEvidence(entry) {
  downloading.value = entry.item
  downloadError.value = ''
  try {
    const artifact = await api.artifact(props.projectId, entry.evidence_artifact_id)
    if (!entry.evidence_sha256 || entry.evidence_sha256 !== artifact.sha256) throw new Error('证据制品摘要与验收记录不一致。')
    await downloadArtifact(props.projectId, artifact)
  } catch (failure) {
    downloadError.value = failure.message
  } finally {
    downloading.value = null
  }
}

async function submit(sign = false) {
  if (busy.value || !canWrite.value || (!sign && !selected.value)) return
  if (sign && (!canSign.value || !await confirmAction('签验后本次部署的结论和关联证据将固定。请确认记录来自实际业务操作。', { title: '确认签验', confirmLabel: '提交签验' }))) return
  error.value = ''
  busy.value = true
  try {
    const items = sign ? [] : [{
      item: selected.value, status: result.value, note: note.value,
      evidence_artifact_id: evidence.value?.id ?? null,
    }]
    await api.submitAcceptance(props.projectId, props.run.id, { items, sign })
    if (!sign) {
      selected.value = ''
      note.value = ''
      evidence.value = null
    }
    emit('updated')
  } catch (failure) {
    error.value = failure.message
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <section aria-label="人工验收">
    <div v-if="run" class="toolbar acceptance-toolbar">
      <a v-if="appUrl" class="button primary" :href="appUrl" target="_blank" rel="noopener noreferrer">直接打开应用</a>
      <RouterLink v-if="run.sandbox_id && run.sandbox_state === 'RUNNING'" class="button" :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: run.sandbox_id }, query: { panel: 'preview' } }">打开沙箱预览</RouterLink>
      <span v-if="run.checklist" class="muted">清单 v{{ run.checklist.version }} · {{ coverage.completed_count || 0 }}/{{ coverage.required_count || 0 }} 项必测已有结论</span>
      <StatusBadge v-if="run.acceptance_signed_at" status="VERIFIED" label="已签验" />
    </div>
    <StatePanel v-if="!run" title="暂无部署运行" detail="开始人工验收前需要完成真实部署。" />
    <StatePanel v-else-if="!run.checklist" title="本次部署没有固定验收清单" detail="在产品版本发布清单后创建新部署。历史记录仅供追溯。" />
    <DataTable v-if="run?.checklist" label="验收清单与实际结论">
      <thead><tr><th scope="col">检查项</th><th scope="col">操作与预期</th><th scope="col">实测结论</th><th scope="col">证据与人员</th></tr></thead>
      <tbody><tr v-for="item in run.checklist.items" :key="item.id">
        <td>{{ item.title }}<br /><span class="muted">{{ item.required ? '必测' : '选测' }}</span></td>
        <td>{{ item.procedure }}<br /><span class="muted">{{ item.expected }}</span></td>
        <td><StatusBadge :status="records[item.id]?.status || 'UNVERIFIED'" /><p v-if="records[item.id]?.note">{{ records[item.id].note }}</p></td>
        <td>{{ records[item.id]?.reviewer || '—' }}<br />
          <template v-if="records[item.id]?.evidence_sha256">
            <code class="acceptance-digest">{{ records[item.id].evidence_sha256 }}</code>
            <button v-if="records[item.id].evidence_artifact_id" type="button" class="text-button" :disabled="!!downloading"
              @click="downloadEvidence(records[item.id])">下载证据 #{{ records[item.id].evidence_artifact_id }}</button>
          </template><span v-else-if="item.evidence_required" class="muted">需关联证据制品</span></td>
      </tr></tbody>
    </DataTable>
    <p v-if="downloadError" class="inline-error" role="alert">{{ downloadError }}</p>
    <form v-if="canWrite" class="dialog-form acceptance-form" @submit.prevent="submit()">
      <div class="form-grid">
        <div><label for="acceptance-item">验收项</label><select id="acceptance-item" v-model="selected" required><option value="">选择清单项</option><option v-for="item in run.checklist.items" :key="item.id" :value="item.id">{{ item.title }}</option></select></div>
        <div><label for="acceptance-result">实测结论</label><select id="acceptance-result" v-model="result"><option v-for="state in states" :key="state.code" :value="state.code">{{ state.label }}</option></select></div>
        <div><ArtifactEvidencePicker v-model="evidence" :project-id="projectId" />
          <small v-if="selectedItem?.evidence_required && !evidence" class="muted">本项签验需要实际证据。</small></div>
        <div><label for="acceptance-note">{{ requiresSkipReason ? '跳过原因' : '实测备注' }}</label>
          <input id="acceptance-note" v-model.trim="note" maxlength="2000" :required="requiresSkipReason" /></div>
      </div>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <div class="row">
        <button :disabled="busy || !selected">保存记录</button>
        <button type="button" class="primary" :disabled="busy || !canSign" @click="submit(true)">提交签验</button>
        <span v-if="!canSign" class="muted">完成必测项并补齐所需证据后可签验。</span>
      </div>
    </form>
  </section>
</template>

<style scoped>
.acceptance-digest { display: block; white-space: normal; overflow-wrap: anywhere; }
</style>

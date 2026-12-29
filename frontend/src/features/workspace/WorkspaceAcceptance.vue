<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Download, Eye, RefreshCw } from '@lucide/vue'
import { api, downloadArtifact } from '../../api'
import { formatTime } from '../../app/presentation'
import { confirmAction } from '../../app/confirm'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import ModalDialog from '../../components/ui/ModalDialog.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import ArtifactEvidencePicker from '../../components/domain/ArtifactEvidencePicker.vue'
import type { SignoffInfo } from './types'

const props = defineProps<{
  projectId: number
  deployment?: Record<string, any> | null
  signoff?: SignoffInfo | null
  canAccept?: boolean
  isEngineer?: boolean
  busy?: string
}>()

const emit = defineEmits<{
  'rerun-checks': []
  updated: []
  'open-access': []
  'switch-tab': [tab: string]
}>()

const filter = ref<'ALL' | 'PASS' | 'FAIL' | 'NOT_TESTED' | 'BLOCKED'>('ALL')
const checkedIds = ref<string[]>([])
const selected = ref('')
const result = ref('PASS')
const note = ref('')
const attachmentRef = ref('')
const evidence = ref<Record<string, any> | undefined>(undefined)
const batchStatus = ref('PASS')
const batchNote = ref('')
const saving = ref(false)
const signing = ref(false)
const error = ref('')
const errorRequestId = ref('')
const notice = ref('')
const downloading = ref<string | null>(null)
const previewRow = ref<Record<string, any> | null>(null)
const previewText = ref('')
const previewLoading = ref(false)

const records = computed(() => Object.fromEntries(((props.deployment?.acceptance || []) as Array<Record<string, any>>).map(item => [item.item, item])))
const items = computed<Array<Record<string, any>>>(() => props.deployment?.checklist?.items || [])
const selectedItem = computed(() => items.value.find(item => item.id === selected.value))
const coverage = computed(() => props.deployment?.acceptance_coverage || {})

const signoffState = computed(() => props.signoff?.state || (props.deployment?.acceptance_signed_at ? 'SIGNED' : 'UNSIGNED'))
const isSignedCurrent = computed(() => {
  if (props.signoff?.state) return props.signoff.state === 'SIGNED'
  return Boolean(props.deployment?.acceptance_signed_at)
})
const checkGeneration = computed(() => props.signoff?.check_generation ?? props.deployment?.check_generation ?? null)
const signedGeneration = computed(() => props.signoff?.signed_check_generation ?? null)

const canWrite = computed(() => Boolean(
  props.canAccept && props.deployment?.checklist && !isSignedCurrent.value
  && !['QUEUED', 'RUNNING', 'UNKNOWN'].includes(props.deployment?.state),
))
const canSignFacts = computed(() => Boolean(
  canWrite.value && props.deployment?.state === 'SUCCEEDED' && !props.deployment?.result?.diagnostic_mode
  && coverage.value.required_count > 0 && !coverage.value.missing?.length && !coverage.value.blocked?.length
  && signoffState.value !== 'SIGNED',
))

const counts = computed(() => ({
  ALL: items.value.length,
  PASS: items.value.filter(i => records.value[i.id]?.status === 'PASS').length,
  FAIL: items.value.filter(i => records.value[i.id]?.status === 'FAIL').length,
  BLOCKED: items.value.filter(i => records.value[i.id]?.status === 'BLOCKED').length,
  NOT_TESTED: items.value.filter(i => !records.value[i.id] || records.value[i.id]?.status === 'NOT_TESTED').length,
}))

const filteredItems = computed(() => items.value.filter(item => {
  const st = records.value[item.id]?.status
  if (filter.value === 'ALL') return true
  if (filter.value === 'NOT_TESTED') return !st || st === 'NOT_TESTED'
  return st === filter.value
}))

const states = [
  { code: 'PASS', label: '通过' }, { code: 'FAIL', label: '失败' },
  { code: 'BLOCKED', label: '阻断' }, { code: 'NOT_TESTED', label: '未测试' },
]

const autoCheckCounts = computed(() => {
  const latest = (props.deployment?.check_runs || [])[0]
  const list: Array<Record<string, any>> = latest?.items || []
  return {
    pass: list.filter(i => i.status === 'PASS').length,
    fail: list.filter(i => ['FAIL', 'ERROR'].includes(i.status)).length,
    other: list.filter(i => !['PASS', 'FAIL', 'ERROR'].includes(i.status)).length,
    total: list.length,
  }
})

watch(selected, key => {
  const entry = records.value[key]
  note.value = entry?.note || ''
  result.value = entry?.status || 'PASS'
  attachmentRef.value = entry?.attachment_ref || ''
  evidence.value = entry?.evidence_artifact_id ? { id: entry.evidence_artifact_id, sha256: entry.evidence_sha256, name: entry.evidence_name } : undefined
})
watch(() => props.deployment?.id, () => {
  selected.value = ''; checkedIds.value = []; error.value = ''; notice.value = ''; previewRow.value = null
})

function toggleCheck(id: string, checked: boolean) {
  const next = new Set(checkedIds.value)
  if (checked) next.add(id)
  else next.delete(id)
  checkedIds.value = [...next]
}

async function submitItems(payloadItems: Array<Record<string, any>>) {
  if (!props.deployment || saving.value || !canWrite.value) return
  saving.value = true
  error.value = ''
  errorRequestId.value = ''
  notice.value = ''
  try {
    await api.submitAcceptance(props.projectId, props.deployment.id, { items: payloadItems, sign: false })
    notice.value = `已保存 ${payloadItems.length} 条人工验收记录。`
    selected.value = ''
    checkedIds.value = []
    note.value = ''
    attachmentRef.value = ''
    evidence.value = undefined
    emit('updated')
  } catch (failure: any) {
    error.value = failure.message || '保存验收记录失败'
    errorRequestId.value = failure.requestId || ''
  } finally {
    saving.value = false
  }
}

function saveCurrent() {
  if (!selected.value) { error.value = '请先选择要填写的验收清单项。'; return }
  const target = selectedItem.value
  if (target?.required === false && result.value === 'NOT_TESTED' && !note.value.trim()) {
    error.value = '选测项标记为未测试时需要填写跳过原因。'
    return
  }
  void submitItems([{
    item: selected.value, status: result.value, note: note.value,
    attachment_ref: attachmentRef.value, evidence_artifact_id: evidence.value?.id ?? null,
  }])
}

function saveBatch() {
  if (!checkedIds.value.length) { error.value = '请先勾选需要批量记录结果的清单项。'; return }
  void submitItems(checkedIds.value.map(id => ({
    item: id, status: batchStatus.value, note: batchNote.value,
    evidence_artifact_id: records.value[id]?.evidence_artifact_id ?? null,
  })))
}

async function submitSign() {
  if (signing.value || !props.deployment) return
  if (isSignedCurrent.value) { error.value = '当前代次已完成签验，签验记录不可原位覆盖；如需重新验证请新建尝试或复检后签新代次。'; return }
  if (!canSignFacts.value) {
    error.value = '当前尚不满足签验条件（需自动检查通过、非 TCG/诊断模式、必测项与所需证据齐全且入口已就绪）。可填写记录后由后端最终裁决。'
  }
  const reviewTip = signoffState.value === 'NEEDS_REVIEW'
    ? `注意：当前签验处于「待复核」（旧签验代次 #${signedGeneration.value ?? '—'} 保留不可变）。确认对当前检查代次 #${checkGeneration.value ?? '—'} 重新签验？`
    : `签验后当前代次（检查代次 #${checkGeneration.value ?? '—'}）的结论和关联证据将固定且不可覆盖。请确认记录来自实际业务操作。`
  const confirmed = await confirmAction(reviewTip, { title: '确认业务验收签验', confirmLabel: '提交签验' })
  if (!confirmed) return
  signing.value = true
  error.value = ''
  errorRequestId.value = ''
  notice.value = ''
  try {
    await api.submitAcceptance(props.projectId, props.deployment.id, { items: [], sign: true })
    notice.value = '签验已提交并固定到当前检查代次。'
    emit('updated')
  } catch (failure: any) {
    error.value = failure.message || '签验未通过（服务端裁决拒绝）'
    errorRequestId.value = failure.requestId || ''
  } finally {
    signing.value = false
  }
}

async function downloadEvidence(entry: Record<string, any>) {
  downloading.value = entry.item
  error.value = ''
  errorRequestId.value = ''
  try {
    const artifact = await api.artifact(props.projectId, entry.evidence_artifact_id)
    if (!entry.evidence_sha256 || entry.evidence_sha256 !== artifact.sha256) throw new Error('证据制品摘要与验收记录不一致。')
    await downloadArtifact(props.projectId, artifact)
  } catch (failure: any) {
    error.value = failure.message
    errorRequestId.value = failure.requestId || ''
  } finally {
    downloading.value = null
  }
}

async function previewEvidence(entry: Record<string, any>) {
  previewRow.value = entry
  previewText.value = ''
  previewLoading.value = true
  try {
    const data = await api.artifactPreview(props.projectId, entry.evidence_artifact_id)
    previewText.value = typeof data?.text === 'string' ? data.text : JSON.stringify(data, null, 2)
  } catch (failure: any) {
    previewText.value = `无法在线文本预览该证据（可能为二进制文件或需要下载核对）：${failure.message}`
  } finally {
    previewLoading.value = false
  }
}
</script>

<template>
  <div class="ws-subpanel" aria-label="验收与签验">
    <div v-if="signoffState === 'NEEDS_REVIEW'" class="ws-signoff-banner" data-tone="warn" role="status" data-testid="signoff-needs-review">
      <strong>检查或入口配置已变更，当前签验需复核</strong>
      <div>旧签验代次 #{{ signedGeneration ?? '—' }} 已保留归档（不可原位覆盖）；当前检查代次为 #{{ checkGeneration ?? '—' }}。请完成复检并核对业务验收后，对当前新代次重新签验。</div>
    </div>
    <div v-else-if="signoffState === 'SIGNED'" class="ws-signoff-banner" data-tone="good" role="status" data-testid="signoff-signed">
      <strong>当前检查代次已完成业务签验</strong>
      <div>已签验代次：#{{ signedGeneration ?? checkGeneration ?? '—' }}<template v-if="deployment?.acceptance_signed_at"> · 签验时间：{{ formatTime(deployment.acceptance_signed_at) }}</template><template v-if="deployment?.acceptance_signed_by"> · 签验人：{{ deployment.acceptance_signed_by }}</template>。签验记录不可覆盖；后续复检或入口变更会开启新代次。</div>
    </div>
    <div v-else class="ws-signoff-banner" data-tone="neutral" role="status">
      当前签验状态：未签验<template v-if="checkGeneration != null">（当前检查代次 #{{ checkGeneration }}）</template>。手工探索记录与 TCG/诊断模式不签发正式范围内通过结论。
    </div>

    <!-- 自动检查与手工验收分离 -->
    <section class="surface ws-panel">
      <header class="panel-head">
        <div>
          <h3>自动检查（机器判定，与人工签验分离）</h3>
          <p class="muted small">自动检查结论来自 Guest 内实测脚本/探测；失败后可只重跑检查（不重装软件）。</p>
        </div>
        <div class="row wrap">
          <button type="button" @click="emit('switch-tab', 'logs')">查看自动检查明细</button>
          <button v-if="deployment && canAccept" type="button" :disabled="Boolean(busy)" @click="emit('rerun-checks')">
            <RefreshCw :size="14" />{{ busy === 'retry-check' ? '提交中…' : '重新执行检查（新代次）' }}
          </button>
        </div>
      </header>
      <div v-if="deployment" class="row wrap">
        <StatusBadge :status="deployment.state" :label="deployment.state === 'SUCCEEDED' ? '部署与检查通过' : deployment.state" />
        <span class="muted">自动检查项：通过 {{ autoCheckCounts.pass }} · 失败 {{ autoCheckCounts.fail }} · 其它/跳过 {{ autoCheckCounts.other }}（共 {{ autoCheckCounts.total }} 项）</span>
        <button type="button" class="text-button" @click="emit('open-access')">打开应用进行业务操作</button>
      </div>
      <p v-if="deployment?.state === 'SUCCEEDED' && isSignedCurrent" class="muted small">已完成当前代次签验，可前往「证据与报告」生成/下载对应报告。</p>
    </section>

    <section class="surface ws-panel">
      <header class="panel-head">
        <div>
          <h3>人工业务验收清单</h3>
          <p class="muted small">由真实用户操作应用后逐项填写结论、说明与证据制品；必测项完成前不可签验。</p>
        </div>
        <span v-if="deployment?.checklist" class="muted">清单 v{{ deployment.checklist.version }} · 必测完成 {{ coverage.completed_count || 0 }}/{{ coverage.required_count || 0 }}</span>
      </header>

      <StatePanel v-if="!deployment" title="尚无可验收的部署" detail="确认方案并完成部署后，在此记录业务验收与签验。" />
      <StatePanel v-else-if="!deployment.checklist" title="本次部署没有固定验收清单" detail="在产品版本发布清单后创建新部署。历史记录仅供追溯。" />

      <template v-else>
        <div class="ws-chip-row" role="group" aria-label="按结论筛选验收项">
          <button type="button" class="ws-chip" :aria-pressed="filter === 'ALL'" @click="filter = 'ALL'">全部 ({{ counts.ALL }})</button>
          <button type="button" class="ws-chip" :aria-pressed="filter === 'PASS'" @click="filter = 'PASS'">通过 ({{ counts.PASS }})</button>
          <button type="button" class="ws-chip" :aria-pressed="filter === 'FAIL'" @click="filter = 'FAIL'">失败 ({{ counts.FAIL }})</button>
          <button type="button" class="ws-chip" :aria-pressed="filter === 'BLOCKED'" @click="filter = 'BLOCKED'">阻断 ({{ counts.BLOCKED }})</button>
          <button type="button" class="ws-chip" :aria-pressed="filter === 'NOT_TESTED'" @click="filter = 'NOT_TESTED'">待测/未填 ({{ counts.NOT_TESTED }})</button>
        </div>

        <div v-if="canWrite && checkedIds.length" class="transfer-progress" role="region" aria-label="批量验收操作">
          <strong>已勾选 {{ checkedIds.length }} 项，批量记录结论：</strong>
          <div class="row wrap">
            <select v-model="batchStatus" aria-label="批量结论">
              <option v-for="s in states" :key="s.code" :value="s.code">{{ s.label }}</option>
            </select>
            <input v-model.trim="batchNote" placeholder="批量说明（可选）" maxlength="2000" aria-label="批量备注" />
            <button type="button" class="primary" :disabled="saving" @click="saveBatch">批量保存所选</button>
          </div>
        </div>

        <div class="ws-table-wrap">
          <table class="ws-table" aria-label="验收清单与实际结论">
            <thead>
              <tr>
                <th v-if="canWrite" scope="col"><span class="sr-only">选择</span></th>
                <th scope="col">检查项与验收规则</th>
                <th scope="col">实测结论</th>
                <th scope="col">证据与人员</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="item in filteredItems" :key="item.id">
                <td v-if="canWrite">
                  <input type="checkbox" :checked="checkedIds.includes(item.id)" :aria-label="'勾选 ' + item.title" @change="toggleCheck(item.id, ($event.target as HTMLInputElement).checked)" />
                </td>
                <td>
                  <strong>{{ item.title }}</strong><br />
                  <span class="muted">{{ item.required ? '必测' : '选测' }} · {{ item.procedure }}</span><br />
                  <span class="muted">预期：{{ item.expected }}</span>
                  <span v-if="item.evidence_required" class="muted"> · 规则：需关联证据制品</span>
                </td>
                <td>
                  <StatusBadge :status="records[item.id]?.status || 'NOT_TESTED'" :label="!records[item.id] ? '未记录' : undefined" />
                  <p v-if="records[item.id]?.note" class="muted">{{ records[item.id].note }}</p>
                </td>
                <td>
                  {{ records[item.id]?.reviewer || '—' }}<br />
                  <template v-if="records[item.id]?.evidence_artifact_id">
                    <code class="muted small">{{ String(records[item.id].evidence_sha256 || '').slice(0, 14) }}…</code><br />
                    <button type="button" class="link-button" :disabled="previewLoading" @click="previewEvidence(records[item.id])"><Eye :size="13" />预览</button>
                    <button type="button" class="link-button" :disabled="Boolean(downloading)" @click="downloadEvidence(records[item.id])">
                      <Download :size="13" />{{ downloading === records[item.id]?.item ? '下载中…' : '下载' }}
                    </button>
                  </template>
                  <span v-else-if="item.evidence_required" class="muted">需关联证据制品</span>
                  <span v-else>—</span>
                </td>
                <td><button v-if="canWrite" type="button" class="link-button" @click="selected = item.id">填写</button><span v-else class="muted">—</span></td>
              </tr>
              <tr v-if="!filteredItems.length"><td :colspan="canWrite ? 5 : 4" class="muted">当前筛选条件下没有验收项。</td></tr>
            </tbody>
          </table>
        </div>

        <ModalDialog :open="Boolean(previewRow)" :title="'证据预览 · ' + (previewRow?.item || '')" close-text="关闭预览" data-testid="evidence-preview-modal" @update:open="v => { if (!v) previewRow = null }">
          <StatePanel v-if="previewLoading" kind="loading" title="正在读取证据预览" />
          <pre v-else class="log-viewer evidence-preview-text" tabindex="0">{{ previewText }}</pre>
        </ModalDialog>

        <div v-if="canWrite" class="info-card">
          <h4>填写单项验收记录</h4>
          <div class="form-grid-2">
            <div>
              <label for="ws-acceptance-item">验收项</label>
              <select id="ws-acceptance-item" v-model="selected">
                <option value="">选择清单项</option>
                <option v-for="item in items" :key="item.id" :value="item.id">{{ item.title }}</option>
              </select>
            </div>
            <div>
              <label for="ws-acceptance-result">实测结论</label>
              <select id="ws-acceptance-result" v-model="result">
                <option v-for="s in states" :key="s.code" :value="s.code">{{ s.label }}</option>
              </select>
            </div>
            <div>
              <label for="ws-acceptance-attach">附件/外部证据引用（可选）</label>
              <input id="ws-acceptance-attach" v-model.trim="attachmentRef" maxlength="512" placeholder="如截图编号或说明" />
            </div>
            <div>
              <label for="ws-acceptance-note">实测说明 / 跳过原因</label>
              <input id="ws-acceptance-note" v-model.trim="note" maxlength="2000" />
            </div>
            <ArtifactEvidencePicker v-model="evidence" :project-id="projectId" />
          </div>
          <small v-if="selectedItem?.evidence_required && !evidence" class="muted">本项签验需要关联实际证据制品。</small>
          <div class="row wrap">
            <button type="button" :disabled="saving || !selected" @click="saveCurrent">{{ saving ? '保存中…' : '保存此项记录' }}</button>
          </div>
        </div>

        <div class="ws-action-row" style="padding-top: 8px; border-top: 1px solid var(--line)">
          <button v-if="!isSignedCurrent" type="button" class="primary" :disabled="signing || !canSignFacts" @click="submitSign">
            {{ signing ? '正在提交签验…' : (signoffState === 'NEEDS_REVIEW' ? '复核后对当前新代次签验' : '提交业务签验') }}
          </button>
          <button v-else type="button" disabled title="当前代次已签验，不可重复签验">当前代次已签验（不可覆盖）</button>
          <span v-if="!canSignFacts && !isSignedCurrent" class="muted small">完成必测项、补齐所需证据且当前检查代次通过后开放签验；最终由后端复核代次与配置指纹。</span>
          <button type="button" class="text-button" @click="emit('switch-tab', 'evidence')">前往证据与报告</button>
        </div>
      </template>

      <div v-if="error" class="inline-error" role="alert" data-testid="acceptance-error">
        <span>{{ error }}</span>
        <span v-if="errorRequestId">request_id：<code>{{ errorRequestId }}</code></span>
        <DiagnosticId v-if="errorRequestId" :request-id="errorRequestId" />
        <button type="button" class="text-button" @click="error = ''">关闭</button>
      </div>
      <p v-if="notice" class="notice-ok-box" role="status">{{ notice }}</p>
    </section>
  </div>
</template>

<style scoped>
.evidence-preview-text { max-height: 62vh; margin: 0; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { RefreshCw } from '@lucide/vue'
import { downloadReport } from '../../api'
import { formatTime } from '../../app/presentation'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import DeploymentDrift from '../../components/domain/DeploymentDrift.vue'
import type { SignoffInfo } from './types'

const props = defineProps<{
  projectId: number
  taskId: number
  deployment?: Record<string, any> | null
  reports?: Array<Record<string, any>>
  bundleInfo?: Record<string, any> | null
  attempts?: Array<Record<string, any>>
  signoff?: SignoffInfo | null
  canAccept?: boolean
  busy?: string
}>()

const emit = defineEmits<{ 'generate-report': []; refresh: [] }>()

const downloadError = ref('')
const downloadRequestId = ref('')
const downloadingId = ref<number | null>(null)

const signoffState = computed(() => props.signoff?.state || (props.deployment?.acceptance_signed_at ? 'SIGNED' : 'UNSIGNED'))
const formalReady = computed(() => Boolean(
  signoffState.value === 'SIGNED' && props.deployment?.acceptance_signed_at
  && (props.reports || []).some(r => r.verdict === 'PASS_IN_SCOPE'),
))

function formatBytes(bytes: unknown) {
  if (bytes == null) return '—'
  const value = Number(bytes)
  if (value < 1024) return value + ' B'
  if (value < 1024 ** 2) return (value / 1024).toFixed(1) + ' KiB'
  if (value < 1024 ** 3) return (value / 1024 ** 2).toFixed(1) + ' MiB'
  return (value / 1024 ** 3).toFixed(2) + ' GiB'
}

async function downloadReportFile(row: Record<string, any>) {
  downloadError.value = ''
  downloadRequestId.value = ''
  downloadingId.value = row.id
  try {
    await downloadReport(props.projectId, row.id, row.version)
  } catch (failure: any) {
    downloadError.value = failure.message || '报告下载失败'
    downloadRequestId.value = failure.requestId || ''
  } finally {
    downloadingId.value = null
  }
}
</script>

<template>
  <div class="ws-subpanel" aria-label="证据与报告">
    <div v-if="signoffState === 'NEEDS_REVIEW'" class="ws-signoff-banner" data-tone="warn" role="status">
      <strong>检查或入口配置已变更，当前签验需复核</strong> —— 下列报告仅反映其生成时刻的历史代次结论，不代表当前代次已完成有效签验。
    </div>
    <div v-else-if="signoffState === 'SIGNED' && deployment?.acceptance_signed_at" class="ws-signoff-banner" data-tone="good" role="status">
      当前代次已于 {{ formatTime(deployment.acceptance_signed_at) }} 完成签验（已签代次 #{{ signoff?.signed_check_generation ?? signoff?.check_generation ?? '—' }}）。已生成报告为不可变归档，可放心下载。
    </div>

    <div class="surface ws-panel">
      <header class="panel-head">
        <div>
          <h3>验证报告</h3>
          <p class="muted small">正式归档要求清单必测全部有结论且由授权人员签验；未完成时生成的报告仅为未完成/诊断结论（verdict=INCOMPLETE/FAILED/CONDITIONAL 等）。历史版本不可变。</p>
        </div>
        <div class="row wrap">
          <button v-if="deployment && canAccept" type="button" class="primary" :disabled="busy === 'report'" @click="emit('generate-report')">
            {{ busy === 'report' ? '正在生成…' : '生成当前版本报告' }}
          </button>
          <button type="button" @click="emit('refresh')"><RefreshCw :size="14" />刷新</button>
        </div>
      </header>

      <div v-if="downloadError" class="inline-error" role="alert">
        <span>{{ downloadError }}</span>
        <DiagnosticId v-if="downloadRequestId" :request-id="downloadRequestId" />
      </div>

      <p v-if="!deployment" class="muted small">尚无部署运行；手工探索记录不生成正式验证报告。</p>
      <p v-else-if="!formalReady && reports?.length" class="muted small">提示：当前版本尚无经当前代次有效签验支撑的「范围内通过（PASS_IN_SCOPE）」报告，请核对报告结论列与上方签验状态。</p>

      <div v-if="reports?.length" class="ws-table-wrap">
        <table class="ws-table" aria-label="历史报告列表">
          <thead><tr><th>版本</th><th>结论</th><th>生成时间</th><th>SHA-256 摘要</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="row in reports" :key="row.id">
              <td>v{{ row.version }} · #{{ row.id }}</td>
              <td><StatusBadge :status="row.verdict" /></td>
              <td>{{ formatTime(row.created_at) }}</td>
              <td><code>{{ String(row.sha256 || '').slice(0, 16) }}…</code></td>
              <td>
                <button type="button" class="link-button" :disabled="downloadingId === row.id" @click="downloadReportFile(row)">
                  {{ downloadingId === row.id ? '下载中…' : '下载 HTML' }}
                </button>
                <RouterLink class="link-button" :to="{ name: 'reports', params: { projectId }, query: { report: row.id } }">结果中心查看</RouterLink>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <StatePanel v-else-if="deployment" title="尚未生成报告" detail="完成验收与签验后点击「生成当前版本报告」归档真实证据与结论。" />
    </div>

    <div v-if="bundleInfo" class="surface ws-panel">
      <h3>交付集合 <span class="muted small">{{ bundleInfo.name }} v{{ bundleInfo.version }} · manifest <code>{{ bundleInfo.manifest_sha256 }}</code></span></h3>
      <div class="ws-table-wrap">
        <table class="ws-table">
          <thead><tr><th>相对路径</th><th>角色</th><th>类型</th><th>大小</th><th>SHA-256</th></tr></thead>
          <tbody>
            <tr v-for="item in bundleInfo.files || []" :key="item.artifact_id + item.logical_path">
              <td><code>{{ item.logical_path }}</code></td><td>{{ item.role }}</td><td>{{ item.kind }}</td>
              <td>{{ formatBytes(item.size_bytes) }}</td><td><code class="small">{{ String(item.sha256 || '').slice(0, 20) }}…</code></td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <div v-if="deployment" class="surface ws-panel">
      <h3>环境漂移与证据指纹</h3>
      <DeploymentDrift :drift="deployment.drift" />
      <p class="muted small">起止时间：{{ deployment.started_at ? formatTime(deployment.started_at) : '—' }} → {{ deployment.finished_at ? formatTime(deployment.finished_at) : '进行中' }}；步骤 {{ deployment.steps?.length || 0 }} 个；报告与证据引用不包含访问令牌或业务凭据。</p>
    </div>

    <div class="surface ws-panel">
      <h3>历史尝试（每次尝试独立不可变）</h3>
      <ul v-if="attempts?.length" class="plain-list">
        <li v-for="row in attempts" :key="row.id">
          <RouterLink :to="{ name: 'validation-attempt-modern', params: { projectId, taskId, attemptId: row.id } }">尝试 #{{ row.id }}（修订 {{ row.revision }}）</RouterLink>
          <span class="muted small"> · {{ formatTime(row.created_at) }}</span>
        </li>
      </ul>
      <p v-else class="muted small">当前仅有第一次尝试。</p>
    </div>
  </div>
</template>

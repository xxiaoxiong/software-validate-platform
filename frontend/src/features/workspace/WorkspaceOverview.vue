<script setup lang="ts">
import { computed } from 'vue'
import { RouterLink } from 'vue-router'
import { formatTime } from '../../app/presentation'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import ApplicationAccessPanel from '../../components/domain/ApplicationAccessPanel.vue'
import JobActivity from '../../components/domain/JobActivity.vue'
import { DEPLOY_STATES, STAGE_FULL_LABELS, STAGE_STATES } from './actions'
import { formatDuration } from './stageTiming'
import type { EndpointRow, SignoffInfo, StageRow } from './types'

const props = defineProps<{
  projectId: number
  taskId: number
  task?: Record<string, any> | null
  attempt?: Record<string, any> | null
  deployment?: Record<string, any> | null
  sandbox?: Record<string, any> | null
  stages?: StageRow[]
  endpoints?: EndpointRow[]
  jobDetail?: Record<string, any> | null
  manual?: Record<string, any> | null
  manualWaiting?: boolean
  isEngineer?: boolean
  canAccept?: boolean
  busy?: string
  signoff?: SignoffInfo | null
  entryPolicy?: string
  noWeb?: boolean
  sandboxState?: string
  nowMs?: number
}>()

const emit = defineEmits<{ 'switch-tab': [tab: string]; 'extend-sandbox': []; 'refresh': [] }>()

const binding = computed(() => props.attempt?.binding || {})
const deployModeLabel = computed(() => ({
  docker_compose: 'Docker Compose', script: '安装脚本', commands: '命令步骤', manual: '手动安装',
}[binding.value.deploy_mode as string] || binding.value.deploy_mode || '—'))

const signoffText = computed(() => {
  if (props.signoff?.state === 'NEEDS_REVIEW') return '签验待复核（配置/检查已变更）'
  if (props.signoff?.state === 'SIGNED') return '已签验'
  if (props.deployment?.acceptance_signed_at) return '已签验 ' + formatTime(props.deployment.acceptance_signed_at)
  if (props.manualWaiting) return '手工记录不直接签正式'
  if (props.deployment?.state === 'SUCCEEDED') return '待业务验收'
  return '—'
})

function rowDuration(row: StageRow) {
  if (!row.started_at) return '未开始'
  const end = row.finished_at || new Date(props.nowMs || Date.now()).toISOString()
  return formatDuration(row.started_at, row.finished_at || null, props.nowMs)
}
</script>

<template>
  <div class="ws-subpanel" aria-label="工作区概览">
    <div v-if="manualWaiting && manual" class="notice-warn-box" role="status">
      当前处于手工安装模式：文件目录 <code>/opt/vvp-app</code>，可立即前往「终端」执行安装，完成后在手工面板点击复检。
      <button type="button" class="link-button" @click="emit('switch-tab', 'acceptance')">打开手工安装面板</button>
      <button type="button" class="link-button" @click="emit('switch-tab', 'terminal')">直接打开终端</button>
    </div>

    <ApplicationAccessPanel
      v-if="endpoints?.length || sandbox?.state === 'RUNNING' || noWeb"
      :project-id="projectId"
      :sandbox-id="sandbox?.id || null"
      :sandbox-state="sandbox?.state || ''"
      :attempt-id="attempt?.id || null"
      :task-id="taskId"
      :can-manage="canAccept"
      compact
      :endpoints="endpoints && endpoints.length ? endpoints : undefined"
      :no-web="noWeb"
      :entry-policy="entryPolicy"
      @show-all="emit('switch-tab', 'access')"
      @updated="emit('refresh')"
    />

    <div class="overview-grid">
      <article class="info-card">
        <h3>本次验证绑定</h3>
        <dl class="info-dl">
          <div><dt>客户环境</dt><dd>{{ binding.snapshot_alias || '诊断模式（无客户快照）' }}<span v-if="binding.snapshot_id" class="muted"> · 快照 #{{ binding.snapshot_id }}</span></dd></div>
          <div><dt>产品版本</dt><dd>{{ binding.product_name || '—' }} {{ binding.version_name || '' }}</dd></div>
          <div><dt>安装方式</dt><dd>{{ deployModeLabel }}</dd></div>
          <div><dt>交付清单摘要</dt><dd><code v-if="binding.bundle_manifest_sha256">{{ String(binding.bundle_manifest_sha256).slice(0, 24) }}…</code><span v-else class="muted">历史单文件 / 草稿</span></dd></div>
          <div><dt>环境复现</dt><dd>{{ attempt?.reproduction || '未验证' }}<span v-if="sandbox?.backend"> · {{ sandbox.backend }}</span></dd></div>
          <div><dt>部署结果</dt><dd>{{ deployment ? `${DEPLOY_STATES[deployment.state] || deployment.state}（运行 #${deployment.id}）` : manualWaiting ? '等待手工安装' : '尚未部署' }}</dd></div>
          <div><dt>业务验收</dt><dd>{{ signoffText }}</dd></div>
        </dl>
        <div class="row wrap">
          <button v-if="sandbox?.state === 'RUNNING' && isEngineer" type="button" :disabled="busy === 'extend'" @click="emit('extend-sandbox')">
            {{ busy === 'extend' ? '正在续期…' : '延长环境有效期 12 小时' }}
          </button>
          <span v-if="sandbox?.expires_at" class="muted small">环境到期：{{ formatTime(sandbox.expires_at) }}（活动部署/未签验期间自动保护）</span>
        </div>
        <p class="muted small">诊断模式或 TCG 结果不能签发正式范围内通过结论；后台任务持续运行，可关闭页面稍后回来查看。</p>
      </article>

      <article class="info-card">
        <h3>技术阶段明细（真实开始/结束/耗时）</h3>
        <ol class="stage-list">
          <li v-for="row in stages" :key="row.stage" :data-state="row.state">
            <StatusBadge :status="row.state" :label="STAGE_STATES[row.state] || row.state" />
            <div>
              <strong>{{ STAGE_FULL_LABELS[row.stage] || row.stage }}</strong>
              <span class="muted small">耗时：{{ rowDuration(row) }}<template v-if="row.progress != null"> · 进度 {{ row.progress }}%</template></span>
              <span class="muted small">开始 {{ row.started_at ? formatTime(row.started_at) : '未开始' }} · 结束 {{ row.finished_at ? formatTime(row.finished_at) : (row.state === 'RUNNING' ? '进行中' : '—') }}</span>
              <p v-if="row.error && (typeof row.error === 'string' || row.error.message)" class="inline-error">{{ typeof row.error === 'string' ? row.error : row.error.message }}</p>
              <p v-else-if="row.recovery_hint" class="muted small">恢复建议：{{ row.recovery_hint }}</p>
            </div>
          </li>
          <li v-if="!stages?.length"><span class="muted small">尚未提交确认，确认方案后显示真实技术阶段。</span></li>
        </ol>
      </article>
    </div>

    <div v-if="jobDetail" class="job-inline">
      <JobActivity :project-id="projectId" :job="jobDetail" :title="'关联后台任务 #' + jobDetail.id" :show-trace="isEngineer" />
    </div>

    <p class="muted small">高级深链与追溯：
      <RouterLink v-if="attempt" :to="{ name: 'validation-attempt-modern', params: { projectId, taskId, attemptId: attempt.id } }">本次尝试 #{{ attempt.id }}</RouterLink>
      <template v-if="sandbox"> · <RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: sandbox.id } }">沙箱 #{{ sandbox.id }}（高级）</RouterLink></template>
      <template v-if="deployment"> · <RouterLink :to="{ name: 'deployment-detail', params: { projectId, runId: deployment.id } }">部署运行 #{{ deployment.id }}</RouterLink></template>
      <template v-if="!attempt"> · <RouterLink :to="{ name: 'validation-new', params: { projectId }, query: { task: taskId } }">编辑草稿并预检</RouterLink></template>
    </p>
  </div>
</template>

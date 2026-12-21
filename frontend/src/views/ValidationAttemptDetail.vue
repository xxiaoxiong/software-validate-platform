<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink, useRoute } from 'vue-router'
import { api } from '../api'
import { formatTime, jobLabel } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const taskId = Number(route.params.taskId)
const attemptId = Number(route.params.attemptId)
const selected = ref(null)
const attempt = computed(() => selected.value?.attempt)
const binding = computed(() => attempt.value?.binding)
const canValidate = computed(() => ['admin', 'engineer', 'delivery'].includes(props.user?.role) &&
  ['admin', 'engineer', 'delivery'].includes(props.projectRole))
const loading = ref(false)
const error = ref('')
let control

async function load() {
  control?.abort()
  control = new AbortController()
  const { signal } = control
  loading.value = true
  error.value = ''
  try {
    const data = await api.validationAttempt(props.projectId, taskId, attemptId, signal)
    if (!signal.aborted) selected.value = data
  } catch (failure) {
    if (!signal.aborted) error.value = failure.message
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

onMounted(load)
onBeforeUnmount(() => control?.abort())
</script>

<template>
  <div>
    <PageHeader :title="`验证尝试 #${attemptId}`" :description="selected?.task.title || ''">
      <template #actions>
        <RouterLink v-if="binding" class="button" :to="{ name: 'product-detail', params: { projectId, productId: binding.product_id }, query: { tab: 'history', version: binding.product_version_id } }">返回版本历史</RouterLink>
        <RouterLink class="button" :to="{ name: 'validation-task', params: { projectId, taskId } }">打开当前验证任务</RouterLink>
        <RouterLink v-if="binding && canValidate" class="button primary"
          :to="{ name: 'wizard', params: { projectId }, query: { new: '1', snapshot: binding.snapshot_id,
            source_product: binding.product_id, source_version: binding.product_version_id } }">用此上下文发起验证</RouterLink>
      </template>
    </PageHeader>
    <StatePanel v-if="loading" kind="loading" title="正在读取本次验证尝试" />
    <StatePanel v-else-if="error" kind="error" title="验证尝试无法读取" :detail="error"><button type="button" @click="load">重试</button></StatePanel>
    <template v-else-if="attempt && binding">
      <div class="attempt-summary">
        <section class="surface attempt-panel" aria-labelledby="attempt-binding-title">
          <h2 id="attempt-binding-title">固定资产</h2>
          <dl>
            <div><dt>产品版本</dt><dd>{{ binding.product_name }} · {{ binding.version_name }}</dd></div>
            <div><dt>任务修订</dt><dd>v{{ attempt.revision }}</dd></div>
            <div><dt>创建时间</dt><dd><time :datetime="attempt.created_at">{{ formatTime(attempt.created_at) }}</time></dd></div>
            <div><dt>客户快照</dt><dd><RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: binding.snapshot_id } }">#{{ binding.snapshot_id }} {{ binding.snapshot_alias }}</RouterLink></dd></div>
            <div><dt>制品</dt><dd>#{{ binding.artifact_id }}</dd></div>
            <div><dt>部署契约与配方</dt><dd>契约 #{{ binding.contract_version_id }} · 配方 #{{ binding.recipe_id }}</dd></div>
            <div class="wide"><dt>制品 SHA-256</dt><dd><code>{{ binding.artifact_sha256 }}</code></dd></div>
          </dl>
        </section>
        <section class="surface attempt-panel" aria-labelledby="attempt-result-title">
          <h2 id="attempt-result-title">执行与证据</h2>
          <dl>
            <div><dt>预检</dt><dd><StatusBadge v-if="attempt.precheck" :status="attempt.precheck" /> <span v-if="attempt.compatibility_run_id">#{{ attempt.compatibility_run_id }}</span><span v-else>尚未执行</span></dd></div>
            <div><dt>复现计划</dt><dd><template v-if="attempt.plan_id">#{{ attempt.plan_id }} <StatusBadge :status="attempt.plan_state" /></template><span v-else>尚未生成</span></dd></div>
            <div v-if="attempt.sandbox_id"><dt>沙箱</dt><dd><RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: attempt.sandbox_id } }">#{{ attempt.sandbox_id }}</RouterLink> <StatusBadge :status="attempt.sandbox_state" /></dd></div>
            <div><dt>部署</dt><dd><template v-if="attempt.deployment_run_id"><RouterLink :to="{ name: 'deployment-detail', params: { projectId, runId: attempt.deployment_run_id } }">#{{ attempt.deployment_run_id }}</RouterLink> <StatusBadge :status="attempt.deployment_state" /></template><span v-else>尚未执行</span></dd></div>
            <div><dt>验收报告</dt><dd><template v-if="attempt.report_id"><RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: attempt.report_id } }">报告 #{{ attempt.report_id }}</RouterLink> <StatusBadge :status="attempt.report_verdict" /></template><span v-else>尚未生成</span></dd></div>
          </dl>
          <ul v-if="attempt.jobs.length" class="attempt-jobs">
            <li v-for="job in attempt.jobs" :key="job.id"><RouterLink :to="{ name: 'jobs', params: { projectId, jobId: job.id } }">{{ jobLabel(job.type) }} #{{ job.id }}</RouterLink> <StatusBadge :status="job.status" /></li>
          </ul>
        </section>
      </div>
    </template>
  </div>
</template>

<style scoped>
.attempt-summary { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-4); }
.attempt-panel { min-width: 0; padding: var(--space-4); }
.attempt-panel dl { display: grid; grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr)); gap: var(--space-3); }
.attempt-panel dt { color: var(--muted); }
.attempt-panel dd { margin: var(--space-1) 0 0; overflow-wrap: anywhere; }
.attempt-panel .wide { grid-column: 1 / -1; }
.attempt-jobs { list-style: none; padding: 0; display: grid; gap: var(--space-2); }
@media (max-width: 900px) { .attempt-summary { grid-template-columns: minmax(0, 1fr); } }
</style>

<script setup>
import { computed, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import StatusBadge from '../ui/StatusBadge.vue'
import { api } from '../../api'
import { formatTime, jobStage } from '../../app/presentation'

const props = defineProps({ projectId: Number, title: String, showTrace: Boolean, job: { type: Object, required: true } })
const events = ref([])
const error = ref('')
const retry = ref(0)
const traceVisible = computed(() => props.showTrace && props.job.type === 'sandbox.create')
const traceTypes = new Set(['queued', 'claimed', 'sandbox_stage_started', 'sandbox_cancel_cleanup', 'succeeded', 'failed', 'cancel_requested',
  'cancelled', 'timed_out', 'needs_manual_recovery', 'lease_recovered'])

watch(() => [traceVisible.value, props.job.id, props.job.event_seq, retry.value],
  async ([visible, id], previous, onCleanup) => {
    if (!previous || id !== previous[1]) events.value = []
    if (!visible) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    error.value = ''
    try {
      const result = await api.jobEvents(id, { signal: controller.signal })
      if (!controller.signal.aborted) events.value = result.items.filter(event => traceTypes.has(event.type))
    } catch (failure) {
      if (!controller.signal.aborted) error.value = '无法读取沙箱执行记录。'
    }
  }, { immediate: true })
</script>

<template>
  <div class="operation-summary" role="status">
    <strong>{{ title }}</strong>
    <StatusBadge :status="job.status" />
    <span v-if="job.stage" class="muted">{{ jobStage(job) }}</span>
    <span v-if="typeof job.progress === 'number'" class="muted">{{ job.progress }}%</span>
    <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: job.id } }">任务 #{{ job.id }} 的事件</RouterLink>
  </div>
  <section v-if="traceVisible" class="creation-trace surface" aria-label="沙箱执行记录">
    <p v-if="error" role="alert" class="inline-error">{{ error }} <button type="button" @click="retry++">重试读取</button></p>
    <p v-else-if="!events.length" class="muted">等待执行节点返回阶段记录。</p>
    <ol v-else>
      <li v-for="event in events" :key="event.seq">
        <time class="muted" :datetime="event.created_at">{{ formatTime(event.created_at, { includeSeconds: true }) }}</time>
        <span>{{ event.message }}</span>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.creation-trace { padding: var(--space-3) var(--space-4); margin-block-end: var(--space-3); }
.creation-trace ol { list-style: none; padding: 0; margin: 0; }
.creation-trace li { display: flex; gap: var(--space-2) var(--space-4); flex-wrap: wrap; align-items: baseline; padding-block: var(--space-2); }
.creation-trace li + li { border-top: 1px solid var(--line); }
.creation-trace time { font-variant-numeric: tabular-nums; }
</style>

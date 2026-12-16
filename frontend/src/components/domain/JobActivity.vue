<script setup lang="ts">
import { RouterLink } from 'vue-router'
import StatusBadge from '../ui/StatusBadge.vue'

defineProps<{
  projectId: number
  title: string
  job: { id: number; status?: string; stage?: string; progress?: number }
}>()
</script>

<template>
  <div class="operation-summary" role="status">
    <strong>{{ title }}</strong>
    <StatusBadge :status="job.status" />
    <span v-if="job.stage" class="muted">{{ job.stage }}</span>
    <span v-if="typeof job.progress === 'number'" class="muted">{{ job.progress }}%</span>
    <RouterLink :to="{ name: 'jobs', params: { projectId, jobId: job.id } }">任务 #{{ job.id }} 的事件</RouterLink>
  </div>
</template>

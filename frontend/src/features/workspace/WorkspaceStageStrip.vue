<script setup lang="ts">
import { CircleAlert, CircleCheck, CircleDashed, CirclePause, Clock, LoaderCircle } from '@lucide/vue'
import { resolveStatusPresentation, type StatusIconKey } from '../../app/statusMap'

defineProps<{
  items: Array<{ key: string; label: string; state: string; current: boolean; problem: boolean; detailText: string }>
  doneCount: number
  progressNote?: string
}>()

const emit = defineEmits<{ 'view-diagnostics': [] }>()

const iconMap: Record<StatusIconKey, unknown> = {
  spin: LoaderCircle, check: CircleCheck, alert: CircleAlert, clock: Clock,
  pause: CirclePause, help: CircleDashed, dot: CircleDashed, ban: CircleDashed,
}

function stageIcon(item: { state: string; problem: boolean }) {
  if (item.problem) return CircleAlert
  return iconMap[resolveStatusPresentation(item.state).iconKey]
}

function iconColor(item: { state: string; problem: boolean }) {
  if (item.problem) return 'var(--fail)'
  const p = resolveStatusPresentation(item.state)
  if (p.tone === 'good') return 'var(--pass)'
  if (p.tone === 'warn') return 'var(--warn)'
  if (p.busy) return 'var(--brand)'
  return 'var(--muted)'
}

function iconLabel(item: { state: string; problem: boolean }) {
  if (item.problem) return '异常'
  return resolveStatusPresentation(item.state).label
}
</script>

<template>
  <section class="surface ws-stage-strip-wrap" aria-label="业务阶段进度">
    <div class="ws-stage-strip-head">
      <span>业务阶段：已完成 {{ doneCount }}/{{ items.length }}<template v-if="progressNote"> · {{ progressNote }}</template></span>
      <span>耗时基于真实开始/结束时间计算，不估算剩余时间</span>
    </div>
    <ol class="ws-stage-strip">
      <li v-for="(item, idx) in items" :key="item.key" class="ws-stage-item" :data-state="item.state" :data-current="item.current">
        <div class="ws-stage-item-top">
          <strong>{{ idx + 1 }}. {{ item.label }}</strong>
          <component
            :is="stageIcon(item)" :size="15" :color="iconColor(item)"
            :class="{ 'motion-spin': !item.problem && resolveStatusPresentation(item.state).busy }"
            :aria-label="iconLabel(item)" :title="iconLabel(item)"
          />
        </div>
        <span class="ws-stage-item-meta">{{ item.detailText }}</span>
        <button v-if="item.problem" type="button" class="link-button" @click="emit('view-diagnostics')">查看诊断</button>
      </li>
    </ol>
  </section>
</template>

<script setup lang="ts">
import { CircleAlert, CircleCheck, CircleDashed } from '@lucide/vue'

defineProps<{
  items: Array<{ key: string; label: string; state: string; current: boolean; problem: boolean; detailText: string }>
  doneCount: number
  progressNote?: string
}>()

const emit = defineEmits<{ 'view-diagnostics': [] }>()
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
          <CircleCheck v-if="item.state === 'SUCCEEDED'" :size="15" color="var(--pass)" aria-label="已完成" />
          <CircleAlert v-else-if="item.problem" :size="15" color="var(--fail)" aria-label="异常" />
          <CircleDashed v-else :size="15" aria-label="待执行" />
        </div>
        <span class="ws-stage-item-meta">{{ item.detailText }}</span>
        <button v-if="item.problem" type="button" class="link-button" @click="emit('view-diagnostics')">查看诊断</button>
      </li>
    </ol>
  </section>
</template>

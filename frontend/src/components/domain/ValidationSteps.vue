<script setup lang="ts">
import { Check, ChevronRight } from '@lucide/vue'

type Step = { key: number; title: string }
const props = defineProps<{ steps: Step[]; active: number; done: (key: number) => boolean; blocked?: boolean }>()
const emit = defineEmits<{ select: [step: number] }>()
const phases = [
  { label: '准备', from: 1, to: 2 },
  { label: '分析与复现', from: 3, to: 5 },
  { label: '部署与检查', from: 6, to: 7 },
  { label: '验收与报告', from: 8, to: 9 },
]
function firstStage(from: number, to: number) {
  return props.steps.find(step => step.key >= from && step.key <= to && !props.done(step.key))?.key ?? from
}
</script>

<template>
  <nav class="validation-phases" aria-label="验证阶段">
    <button v-for="phase in phases" :key="phase.from" type="button"
      :aria-current="active >= phase.from && active <= phase.to ? 'step' : undefined"
      :disabled="blocked" @click="emit('select', firstStage(phase.from, phase.to))">
      {{ phase.label }} <ChevronRight :size="15" aria-hidden="true" />
    </button>
  </nav>
  <nav class="validation-steps" aria-label="验证操作步骤">
    <button v-for="step in steps" :key="step.key" type="button" :aria-current="active === step.key ? 'step' : undefined"
      :disabled="blocked" @click="emit('select', step.key)">
      <span class="step-index" :aria-label="done(step.key) ? '已有阶段记录' : '第 ' + step.key + ' 步'">
        <Check v-if="done(step.key)" :size="13" aria-hidden="true" /><template v-else>{{ step.key }}</template>
      </span>
      <span>{{ step.title }}</span>
    </button>
  </nav>
</template>

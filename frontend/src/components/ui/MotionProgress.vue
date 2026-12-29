<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { normalizeProgress } from '../../app/progressModel'

const props = withDefaults(defineProps<{
  value?: number | null
  max?: number | null
  indeterminate?: boolean
  instant?: boolean
  resetKey?: string | number | null
  label?: string
  size?: 'sm' | 'md'
  tone?: 'normal' | 'good' | 'bad' | 'warn'
}>(), {
  value: 0, max: 100, indeterminate: false, instant: false, resetKey: null,
  label: '进度', size: 'md', tone: 'normal',
})

const norm = computed(() => normalizeProgress({ value: props.value, max: props.max, indeterminate: props.indeterminate }))
const snap = ref(false)
let raf1: number | null = null
let raf2: number | null = null

function cancelRafs() {
  if (raf1 !== null && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(raf1)
  if (raf2 !== null && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(raf2)
  raf1 = null
  raf2 = null
}

watch(
  () => [norm.value.ratio, norm.value.indeterminate, props.resetKey, props.instant] as const,
  (next, prev) => {
    const keyChanged = prev && next[2] !== prev[2]
    const modeChanged = prev && next[1] !== prev[1]
    const ratioDropped = prev && (next[0] as number) < (prev[0] as number)
    if (props.instant || keyChanged || modeChanged || ratioDropped) {
      cancelRafs()
      snap.value = true
      if (typeof requestAnimationFrame === 'function') {
        raf1 = requestAnimationFrame(() => {
          raf2 = requestAnimationFrame(() => {
            snap.value = false
            raf1 = null
            raf2 = null
          })
        })
      } else {
        snap.value = false
      }
    }
  },
  { flush: 'sync' },
)
onBeforeUnmount(cancelRafs)
</script>

<template>
  <div
    class="motion-progress"
    :data-size="size"
    :data-tone="tone"
    :data-state="norm.indeterminate ? 'indeterminate' : 'determinate'"
    :data-complete="!norm.indeterminate && norm.ratio >= 1 ? 'true' : 'false'"
  >
    <!-- 原生 progress 提供可访问语义；不定态不带 value 属性（浏览器 position=-1） -->
    <progress
      class="sr-only"
      :value="norm.indeterminate ? undefined : norm.value"
      :max="norm.max"
      :aria-label="label"
    />
    <div class="mp-visual" aria-hidden="true">
      <span
        v-if="!norm.indeterminate"
        class="mp-fill"
        :data-instant="snap ? 'true' : 'false'"
        :style="{ '--mp-ratio': String(norm.ratio), transform: `scaleX(${norm.ratio})` }"
      ></span>
      <span v-else class="mp-indet"></span>
    </div>
  </div>
</template>

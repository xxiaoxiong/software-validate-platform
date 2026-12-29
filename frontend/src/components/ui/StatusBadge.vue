<script setup lang="ts">
import { computed } from 'vue'
import { Ban, CircleAlert, CircleCheck, CircleDashed, CircleHelp, CirclePause, Clock, LoaderCircle } from '@lucide/vue'
import { resolveStatusPresentation, type StatusIconKey } from '../../app/statusMap'

const props = defineProps<{ status?: string | null; label?: string }>()
const icons: Record<StatusIconKey, unknown> = {
  spin: LoaderCircle,
  check: CircleCheck,
  alert: CircleAlert,
  clock: Clock,
  pause: CirclePause,
  help: CircleHelp,
  dot: CircleDashed,
  ban: Ban,
}
const presentation = computed(() => resolveStatusPresentation(props.status, props.label))
const icon = computed(() => icons[presentation.value.iconKey])
</script>

<template>
  <span
    class="status-badge"
    :data-tone="presentation.tone"
    :data-busy="presentation.busy ? 'true' : 'false'"
    :data-state="status || undefined"
    :title="status || undefined"
  >
    <component :is="icon" :class="{ 'motion-spin': presentation.busy }" :size="13" aria-hidden="true" />
    <span>{{ presentation.label }}</span>
  </span>
</template>

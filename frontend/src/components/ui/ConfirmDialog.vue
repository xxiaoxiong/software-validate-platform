<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { finishConfirmation } from '../../app/confirm'

const props = withDefaults(defineProps<{
  message: string
  title?: string
  confirmLabel?: string
  open?: boolean
  seq?: number
}>(), { title: '', confirmLabel: '', open: undefined, seq: 0 })

const emit = defineEmits<{ answer: [confirmed: boolean] }>()
const dialog = ref<HTMLDialogElement | null>(null)
const isGlobalMode = computed(() => props.open !== undefined)
const effectiveOpen = computed(() => (props.open !== undefined ? props.open : Boolean(props.message)))
let closingExplicitly = false

watch(() => [effectiveOpen.value, props.seq] as const, async ([open]) => {
  await nextTick()
  const el = dialog.value
  if (!el) return
  if (open) {
    if (!el.open) el.showModal()
  } else if (el.open) {
    closingExplicitly = true
    el.close()
    closingExplicitly = false
  }
}, { immediate: true })

onMounted(async () => {
  await nextTick()
  if (effectiveOpen.value && dialog.value && !dialog.value.open) dialog.value.showModal()
})

function answer(confirmed: boolean) {
  if (isGlobalMode.value) finishConfirmation(confirmed)
  else emit('answer', confirmed)
  closingExplicitly = true
  if (dialog.value?.open) dialog.value.close()
  closingExplicitly = false
}

function onNativeClose() {
  if (closingExplicitly) return
  if (isGlobalMode.value) finishConfirmation(false)
  else emit('answer', false)
}
</script>

<template>
  <dialog
    ref="dialog"
    class="confirm-dialog"
    aria-labelledby="confirm-title"
    aria-describedby="confirm-description"
    @close="onNativeClose"
  >
    <h2 id="confirm-title">{{ title || '确认操作' }}</h2>
    <p id="confirm-description">{{ message }}</p>
    <div class="dialog-actions">
      <button autofocus type="button" @click="answer(false)">取消</button>
      <button type="button" class="danger" @click="answer(true)">{{ confirmLabel || '确认执行' }}</button>
    </div>
  </dialog>
</template>

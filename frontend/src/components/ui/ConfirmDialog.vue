<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
const props = defineProps<{ message: string; title?: string; confirmLabel?: string }>()
const emit = defineEmits<{ answer: [confirmed: boolean] }>()
const dialog = ref<HTMLDialogElement | null>(null)
watch(() => props.message, async message => {
  await nextTick()
  if (message && dialog.value && !dialog.value.open) dialog.value.showModal()
  else if (!message && dialog.value?.open) dialog.value.close()
}, { immediate: true })
</script>

<template>
  <dialog ref="dialog" class="confirm-dialog" aria-labelledby="confirm-title" aria-describedby="confirm-description"
    @cancel.prevent="emit('answer', false)">
    <h2 id="confirm-title">{{ title || '确认操作' }}</h2>
    <p id="confirm-description">{{ message }}</p>
    <div class="dialog-actions">
      <button autofocus type="button" @click="emit('answer', false)">取消</button>
      <button type="button" class="danger" @click="emit('answer', true)">{{ confirmLabel || '确认执行' }}</button>
    </div>
  </dialog>
</template>

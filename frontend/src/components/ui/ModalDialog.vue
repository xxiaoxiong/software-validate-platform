<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useSlots, watch } from 'vue'

const props = withDefaults(defineProps<{
  open: boolean
  title: string
  closeText?: string
  width?: string
  restoreFocus?: boolean
}>(), { closeText: '关闭', width: '', restoreFocus: true })

const emit = defineEmits<{ 'update:open': [value: boolean]; close: [] }>()
const slots = useSlots()
const dialogEl = ref<HTMLDialogElement | null>(null)
let closeEmitted = true
let focusRestored = true
let triggerEl: HTMLElement | null = null

function restoreTriggerFocus() {
  if (focusRestored || !props.restoreFocus) return
  const el = dialogEl.value
  const cur = document.activeElement
  // 若父组件在 close 回调中已主动把焦点移到弹窗外有效元素，尊重父组件选择不覆盖
  if (cur instanceof HTMLElement && cur !== document.body && (!el || !el.contains(cur))) {
    focusRestored = true
    triggerEl = null
    return
  }
  focusRestored = true
  const t = triggerEl
  triggerEl = null
  if (t && t !== document.body && t.isConnected) t.focus({ preventScroll: true })
}

function notifyClose() {
  if (closeEmitted) return
  closeEmitted = true
  emit('update:open', false)
  emit('close')
}

function closeModal() {
  const el = dialogEl.value
  notifyClose()
  if (el?.open) el.close()
  restoreTriggerFocus()
}

function onNativeClose() {
  notifyClose()
  restoreTriggerFocus()
}

watch(() => props.open, async (isOpen) => {
  await nextTick()
  const el = dialogEl.value
  if (!el) return
  if (isOpen) {
    if (closeEmitted) closeEmitted = false
    if (focusRestored) {
      triggerEl = document.activeElement instanceof HTMLElement ? document.activeElement : null
      focusRestored = false
    }
    if (!el.open) el.showModal()
    if (!el.contains(document.activeElement)) el.focus({ preventScroll: true })
  } else {
    if (el.open) el.close()
    closeEmitted = true
    restoreTriggerFocus()
  }
}, { immediate: true })

onBeforeUnmount(() => {
  const el = dialogEl.value
  if (el?.open) el.close()
  focusRestored = true
})

function onDialogClick(e: MouseEvent) {
  const el = dialogEl.value
  if (!el || e.target !== el) return
  const r = el.getBoundingClientRect()
  const outside = e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
  if (outside) closeModal()
}
</script>

<template>
  <dialog
    ref="dialogEl"
    class="ui-modal-dialog"
    :style="width ? { width } : undefined"
    :aria-label="title"
    tabindex="-1"
    data-testid="ui-modal-dialog"
    @cancel.prevent="closeModal"
    @close="onNativeClose"
    @click="onDialogClick"
  >
    <header class="ui-modal-head">
      <h2 class="ui-modal-title">{{ title }}</h2>
      <button type="button" class="ui-modal-close-btn" data-testid="modal-dialog-close" @click="closeModal">{{ closeText }}</button>
    </header>
    <div class="ui-modal-body">
      <slot />
    </div>
    <footer v-if="slots.footer" class="ui-modal-foot">
      <slot name="footer" />
    </footer>
  </dialog>
</template>

<style scoped>
.ui-modal-dialog {
  width: min(920px, calc(100vw - 32px)); max-width: calc(100vw - 32px);
  max-height: calc(100vh - 48px); max-height: calc(100dvh - 48px);
  margin: auto; padding: 0; border: 1px solid var(--line); border-radius: var(--r);
  background: var(--panel); color: var(--text); box-shadow: var(--shadow-popover); overflow: hidden;
}
.ui-modal-dialog[open] { display: flex; flex-direction: column; }
.ui-modal-head { flex: none; display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 16px; border-bottom: 1px solid var(--line); }
.ui-modal-title { margin: 0; font-size: 16px; font-weight: 650; overflow-wrap: anywhere; }
.ui-modal-close-btn { flex: none; }
.ui-modal-body { flex: 1 1 auto; min-height: 0; overflow: auto; padding: 14px 16px; }
.ui-modal-body > .surface { border: 0; box-shadow: none; margin-bottom: 0; padding: 0; background: transparent; }
.ui-modal-foot { flex: none; display: flex; justify-content: flex-end; gap: 8px; padding: 10px 16px; border-top: 1px solid var(--line); }
</style>

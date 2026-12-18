<script setup>
import { ref } from 'vue'
import { Upload } from '@lucide/vue'

const props = defineProps({ filename: String, size: String, disabled: Boolean })
const emit = defineEmits(['selected', 'invalid'])
const dragging = ref(false)

function select(files) {
  if (props.disabled || !files?.length) return
  if (files.length !== 1) {
    emit('invalid', '每次上传一个制品文件。')
    return
  }
  if (!files[0].size) {
    emit('invalid', '请选择非空制品文件。')
    return
  }
  emit('selected', files[0])
}

function leave(event) {
  if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) dragging.value = false
}

function drop(event) {
  dragging.value = false
  select(event.dataTransfer.files)
}
</script>

<template>
  <label class="artifact-picker" :class="{ dragging, disabled }" @dragenter.prevent="!disabled && (dragging = true)"
    @dragover.prevent @dragleave="leave" @drop.prevent="drop">
    <input class="file-input" type="file" aria-label="选择制品文件" :disabled="disabled"
      @change="select($event.target.files); $event.target.value = ''" />
    <span class="picker-icon"><Upload :size="20" aria-hidden="true" /></span>
    <span class="picker-copy">
      <strong>{{ filename || '拖放制品到此处，或选择文件' }}</strong>
      <span v-if="filename" class="muted">{{ size }}</span>
    </span>
    <span v-if="filename && !disabled" class="picker-action">更换文件</span>
  </label>
</template>

<style scoped>
.artifact-picker { position: relative; display: flex; gap: var(--space-3); align-items: center; min-width: 0; padding: var(--space-4); border: 1px dashed var(--control-line); border-radius: var(--r); cursor: pointer; }
.artifact-picker:is(:hover, .dragging, :focus-within):not(.disabled) { background: var(--brand-soft); border-color: var(--brand); }
.artifact-picker.disabled { cursor: default; }
.file-input { position: absolute; width: 1px; height: 1px; padding: 0; border: 0; clip-path: inset(50%); overflow: hidden; }
.picker-icon { flex: none; display: grid; place-items: center; width: 2.5rem; height: 2.5rem; background: var(--brand-soft); color: var(--brand-text); border-radius: var(--r); }
.picker-copy { min-width: 0; display: grid; gap: var(--space-1); overflow-wrap: anywhere; }
.picker-action { margin-inline-start: auto; color: var(--brand-text); flex: none; }
</style>

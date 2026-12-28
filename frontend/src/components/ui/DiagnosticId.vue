<script setup lang="ts">
import { ref } from 'vue'
import { Check, Copy } from '@lucide/vue'

const props = withDefaults(defineProps<{ requestId?: string | null; label?: string }>(), { label: '诊断 ID' })
const copied = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null

async function copyId() {
  const value = (props.requestId || '').trim()
  if (!value) return
  try {
    await navigator.clipboard.writeText(value)
  } catch {
    const area = document.createElement('textarea')
    area.value = value
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    document.execCommand('copy')
    area.remove()
  }
  copied.value = true
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => { copied.value = false }, 2000)
}
</script>

<template>
  <span v-if="requestId" class="diag-id-chip" :title="`诊断 ID（request_id）：${requestId}`">
    <code>{{ requestId.length > 16 ? requestId.slice(0, 12) + '…' : requestId }}</code>
    <button type="button" class="diag-copy-btn" :aria-label="label + '：复制 ' + requestId" @click="copyId">
      <Check v-if="copied" :size="12" aria-hidden="true" />
      <Copy v-else :size="12" aria-hidden="true" />
      <span>{{ copied ? '已复制' : '复制诊断 ID' }}</span>
    </button>
  </span>
</template>

<style scoped>
.diag-id-chip { display: inline-flex; align-items: center; gap: 6px; padding: 2px 4px 2px 8px; border: 1px solid var(--line, #dde4ee); border-radius: 5px; background: var(--panel-muted, #f8fafc); font-size: 12px; }
.diag-id-chip code { font-family: var(--font-code, Consolas, monospace); color: var(--text, #182335); }
.diag-copy-btn { display: inline-flex; align-items: center; gap: 4px; min-height: 24px; padding: 1px 6px; border: 1px solid transparent; background: transparent; color: var(--brand-text, #204c9f); font-size: 12px; cursor: pointer; border-radius: 4px; }
.diag-copy-btn:hover { background: var(--brand-soft, #e9f0fd); }
</style>

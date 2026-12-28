<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, X } from '@lucide/vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import { formatBytes } from './filterCodec'
import { fetchLogSlice } from './apiAdapter'
import type { LogSlice } from './types'

const props = withDefaults(defineProps<{ logId: number | null; projectId: number | null; system?: boolean }>(), { system: false })
const emit = defineEmits<{ close: [] }>()

const pageBytes = 65536
const slice = ref<LogSlice | null>(null)
const loading = ref(false)
const error = ref('')
const errorCode = ref('')
let controller: AbortController | null = null
let seq = 0

async function loadAt(offset: number | null, tail = false) {
  if (!props.logId) return
  controller?.abort()
  controller = new AbortController()
  const mySeq = ++seq
  loading.value = true
  error.value = ''
  errorCode.value = ''
  try {
    const params: Record<string, unknown> = { limit_bytes: pageBytes }
    if (tail || offset === null) params.tail = true
    else params.offset = offset
    const result = await fetchLogSlice(props.projectId, props.logId, params, props.system, controller.signal)
    if (mySeq !== seq) return
    slice.value = result
  } catch (failure: unknown) {
    if (mySeq !== seq) return
    const e = failure as { message?: string; code?: string }
    error.value = e?.message || '日志读取失败'
    errorCode.value = e?.code || ''
  } finally {
    if (mySeq === seq) loading.value = false
  }
}

watch(() => props.logId, id => {
  slice.value = null
  if (id) void loadAt(null, true)
}, { immediate: true })

function onKey(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.logId) emit('close')
}
window.addEventListener('keydown', onKey)
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKey)
  controller?.abort()
})
</script>

<template>
  <div v-if="logId" class="log-modal-backdrop" @click.self="emit('close')">
    <section class="log-modal" role="dialog" aria-modal="true" :aria-label="'日志索引 ' + logId + ' 内容'" data-testid="log-viewer-dialog">
      <header class="log-head">
        <h2>归档日志查看 · 索引 #{{ logId }}</h2>
        <button type="button" class="icon-button" aria-label="关闭日志查看" @click="emit('close')"><X :size="18" aria-hidden="true" /></button>
      </header>
      <div v-if="slice" class="log-meta v4-inline-meta">
        <span>文件总大小：{{ formatBytes(slice.total_bytes) }}</span>
        <span>当前字节区间：[{{ slice.offset }}, {{ slice.next_offset }})</span>
        <span v-if="slice.sha256">SHA256：<code>{{ slice.sha256.slice(0, 16) }}…</code></span>
        <span v-if="slice.truncated" class="warn-text">已按窗口截取（非全文）</span>
      </div>
      <div class="log-toolbar">
        <button type="button" :disabled="loading || !slice || slice.offset <= 0" @click="loadAt(Math.max(0, slice!.offset - pageBytes))">
          <ChevronLeft :size="14" aria-hidden="true" />上一段（更早字节）
        </button>
        <button type="button" :disabled="loading || !slice || slice.next_offset >= slice.total_bytes" @click="loadAt(slice!.next_offset)">
          下一段<ChevronRight :size="14" aria-hidden="true" />
        </button>
        <button type="button" :disabled="loading" @click="loadAt(null, true)">跳到末尾</button>
      </div>
      <p v-if="error" class="inline-error" role="alert">{{ error }}<span v-if="errorCode">（{{ errorCode }}）</span></p>
      <p v-else-if="loading && !slice" class="muted">正在读取日志段…</p>
      <StatePanel v-if="slice && !slice.text && !error" kind="empty" title="该日志段为空" detail="索引指向的文件大小为 0 或当前偏移没有内容。" />
      <pre v-if="slice && slice.text" class="log-pre v4-mono" data-testid="log-slice-text">{{ slice.text }}</pre>
    </section>
  </div>
</template>

<style scoped>
.log-modal-backdrop { position: fixed; inset: 0; z-index: 80; background: rgba(15, 23, 42, 0.36); display: grid; place-items: center; padding: 20px; }
.log-modal { width: min(1000px, 96vw); max-height: 88vh; background: var(--panel); border-radius: 8px; border: 1px solid var(--line); box-shadow: var(--shadow-popover); display: flex; flex-direction: column; padding: 14px 16px; gap: 10px; overflow: hidden; }
.log-head { display: flex; align-items: center; justify-content: space-between; }
.log-head h2 { font-size: 16px; }
.log-meta { font-size: 12px; }
.warn-text { color: var(--warn); font-weight: 600; }
.log-toolbar { display: flex; gap: 8px; flex-wrap: wrap; }
.log-toolbar button { min-height: 30px; font-size: 12px; padding: 3px 10px; }
.log-pre { flex: 1; min-height: 200px; overflow: auto; margin: 0; padding: 10px 12px; background: var(--code-bg); color: var(--code-text); border-radius: 6px; white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; }
</style>

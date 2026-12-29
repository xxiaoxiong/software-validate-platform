<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, X } from '@lucide/vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import { formatBytes } from './filterCodec'
import { fetchLogSlice } from './apiAdapter'
import type { LogSlice } from './types'

const props = withDefaults(defineProps<{ logId: number | null; projectId: number | null; system?: boolean }>(), { system: false })
const emit = defineEmits<{ close: [] }>()

const pageBytes = 65536
const dialogEl = ref<HTMLDialogElement | null>(null)
const slice = ref<LogSlice | null>(null)
const loading = ref(false)
const error = ref('')
const errorCode = ref('')
let controller: AbortController | null = null
let seq = 0
let suppressCloseEmit = false
let closeEmittedForSession = false

function clearSensitiveState() {
  controller?.abort()
  controller = null
  seq += 1
  loading.value = false
  slice.value = null
  error.value = ''
  errorCode.value = ''
}

async function loadAt(offset: number | null, tail = false) {
  if (!props.logId) return
  controller?.abort()
  const localController = new AbortController()
  controller = localController
  const signal = localController.signal
  const mySeq = ++seq
  loading.value = true
  error.value = ''
  errorCode.value = ''
  try {
    const params: Record<string, unknown> = { limit_bytes: pageBytes }
    if (tail || offset === null) params.tail = true
    else params.offset = offset
    const result = await fetchLogSlice(props.projectId, props.logId, params, props.system, signal)
    if (signal.aborted || mySeq !== seq || props.logId === null) return
    slice.value = result
  } catch (failure: unknown) {
    if (signal.aborted || mySeq !== seq) return
    const e = failure as { message?: string; code?: string }
    error.value = e?.message || '日志读取失败'
    errorCode.value = e?.code || ''
  } finally {
    if (!signal.aborted && mySeq === seq) loading.value = false
  }
}

function closeLog() {
  if (closeEmittedForSession) return
  closeEmittedForSession = true
  // 立即中断读取并清空敏感日志内存，随后同步关闭原生 modal
  clearSensitiveState()
  suppressCloseEmit = true
  if (dialogEl.value?.open) dialogEl.value.close()
  suppressCloseEmit = false
  emit('close')
}

function onNativeClose() {
  // 原生 Esc（cancel 默认行为）关闭时触发：清理敏感内容并仅通知一次父层
  clearSensitiveState()
  if (suppressCloseEmit) return
  if (props.logId !== null && !closeEmittedForSession) {
    closeEmittedForSession = true
    emit('close')
  }
}

watch(() => [props.logId, props.projectId] as const, async ([id, projectId]) => {
  clearSensitiveState()
  if (!id || projectId === null || projectId === undefined) {
    closeEmittedForSession = false
    suppressCloseEmit = true
    if (dialogEl.value?.open) dialogEl.value.close()
    suppressCloseEmit = false
    return
  }
  closeEmittedForSession = false
  await nextTick()
  if (props.logId !== id || !dialogEl.value || closeEmittedForSession) return
  if (!dialogEl.value.open) dialogEl.value.showModal()
  dialogEl.value.querySelector<HTMLButtonElement>('.icon-button')?.focus({ preventScroll: true })
  void loadAt(null, true)
}, { immediate: true })

onBeforeUnmount(() => {
  clearSensitiveState()
})

function onDialogClick(e: MouseEvent) {
  // 点击原生 ::backdrop 区域（落点在 dialog 外框之外）时关闭
  const el = dialogEl.value
  if (!el || e.target !== el) return
  const r = el.getBoundingClientRect()
  const outside = e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom
  if (outside) closeLog()
}
</script>

<template>
  <dialog
    ref="dialogEl"
    class="log-viewer-dialog"
    data-testid="log-viewer-dialog"
    :aria-label="'日志索引 ' + (logId || '') + ' 内容'"
    @close="onNativeClose"
    @click="onDialogClick"
  >
    <header class="log-head">
      <h2>归档日志查看 · 索引 #{{ logId }}</h2>
      <button type="button" class="icon-button" aria-label="关闭日志查看" data-testid="close-log-viewer" @click="closeLog"><X :size="18" aria-hidden="true" /></button>
    </header>
    <div v-if="slice" class="log-meta v4-inline-meta">
      <span>文件总大小：{{ formatBytes(slice.total_bytes) }}</span>
      <span>当前字节区间：[{{ slice.offset }}, {{ slice.next_offset }})</span>
      <span v-if="slice.sha256">SHA256：<code>{{ slice.sha256.slice(0, 16) }}…</code></span>
      <span v-if="slice.truncated" class="warn-text">已按窗口截取（非全文）</span>
    </div>
    <div class="log-toolbar">
      <button type="button" :disabled="loading || !slice || slice.offset <= 0" @click="slice && loadAt(Math.max(0, slice.offset - pageBytes))">
        <ChevronLeft :size="14" aria-hidden="true" />上一段（更早字节）
      </button>
      <button type="button" :disabled="loading || !slice || slice.next_offset >= slice.total_bytes" @click="slice && loadAt(slice.next_offset)">
        下一段<ChevronRight :size="14" aria-hidden="true" />
      </button>
      <button type="button" :disabled="loading" @click="loadAt(null, true)">跳到末尾</button>
    </div>
    <p v-if="error" class="inline-error" role="alert">{{ error }}<span v-if="errorCode">（{{ errorCode }}）</span></p>
    <p v-else-if="loading && !slice" class="muted" role="status">正在读取日志段…</p>
    <StatePanel v-if="slice && !slice.text && !error" kind="empty" title="该日志段为空" detail="索引指向的文件大小为 0 或当前偏移没有内容。" />
    <pre v-if="slice && slice.text" class="log-pre v4-mono" data-testid="log-slice-text">{{ slice.text }}</pre>
  </dialog>
</template>

<style scoped>
.log-viewer-dialog {
  width: min(1000px, calc(100% - 32px)); max-width: calc(100vw - 32px);
  max-height: calc(100vh - 48px); max-height: calc(100dvh - 48px);
  background: var(--panel); color: var(--text); border-radius: var(--r); border: 1px solid var(--line);
  box-shadow: var(--shadow-popover); flex-direction: column; padding: 14px 16px; gap: 10px; overflow: hidden;
}
.log-viewer-dialog:not([open]) { display: none; }
.log-viewer-dialog[open] { display: flex; }
.log-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.log-head h2 { font-size: 16px; overflow-wrap: anywhere; }
.log-meta { font-size: 12px; font-variant-numeric: tabular-nums; }
.warn-text { color: var(--warn); font-weight: 600; }
.log-toolbar { display: flex; gap: 8px; flex-wrap: wrap; flex: none; }
.log-toolbar button { min-height: 30px; font-size: 12px; padding: 3px 10px; }
.log-pre { flex: 1 1 auto; min-height: 160px; overflow: auto; margin: 0; padding: 10px 12px; background: var(--code-bg); color: var(--code-text); border-radius: 6px; white-space: pre-wrap; overflow-wrap: anywhere; user-select: text; }
</style>

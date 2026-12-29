<script setup lang="ts">
import { computed } from 'vue'
import { RefreshCw, WifiOff, TriangleAlert } from '@lucide/vue'

const props = withDefaults(defineProps<{
  stale?: boolean
  reconnecting?: boolean
  offline?: boolean
  lastSuccessAt?: number | null
  error?: string | null
}>(), {})
const emit = defineEmits<{ retry: [] }>()

const formatted = computed(() => {
  if (!props.lastSuccessAt) return '尚未成功更新'
  return new Date(props.lastSuccessAt).toLocaleTimeString('zh-CN', { hour12: false })
})
const showBanner = computed(() => Boolean(props.stale || props.offline || props.reconnecting || props.error))
</script>

<template>
  <div v-if="showBanner" class="freshness-bar" data-tone="warn" role="status" aria-live="polite" data-testid="freshness-stale">
    <WifiOff v-if="offline" :size="15" aria-hidden="true" />
    <TriangleAlert v-else :size="15" aria-hidden="true" />
    <span>
      <strong>{{ offline ? '网络连接已断开（保留当前已显示数据）' : '状态已过期 · 正在重连（保留当前已显示数据）' }}</strong>
      <small>最后成功更新 {{ formatted }}<template v-if="error"> · {{ error }}</template></small>
    </span>
    <button type="button" class="freshness-retry" :disabled="reconnecting" @click="emit('retry')">
      <RefreshCw :size="13" aria-hidden="true" />立即重试
    </button>
  </div>
  <span v-else class="freshness-ok" :title="'最后成功更新时间（本地时区）：' + formatted" data-testid="freshness-ok">
    状态更新于 {{ formatted }}
  </span>
</template>

<style scoped>
.freshness-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 7px 11px; border: 1px solid var(--warn-line); background: var(--warn-soft); color: var(--warn); border-radius: 6px; font-size: 13px; margin-bottom: 10px; }
.freshness-bar span { display: flex; flex-wrap: wrap; gap: 4px 10px; align-items: baseline; flex: 1; min-width: 0; }
.freshness-bar strong { color: var(--warn); font-size: 12.5px; }
.freshness-bar small { color: var(--text); font-size: 12px; overflow-wrap: anywhere; }
.freshness-retry { min-height: 28px; padding: 2px 8px; border: 1px solid var(--warn-line); background: var(--panel); color: var(--warn); border-radius: 5px; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }
.freshness-ok { font-size: 12px; color: var(--muted); white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>

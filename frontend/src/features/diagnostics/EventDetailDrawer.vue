<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { X, GitBranch, FileText } from '@lucide/vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import Skeleton from '../../components/ui/Skeleton.vue'
import type { DiagnosticEvent, EventFilters } from './types'
import { formatLocalDateTime } from './filterCodec'
import { fetchEventDetail } from './apiAdapter'

const props = withDefaults(defineProps<{
  eventId: string | null
  fallbackEvent?: DiagnosticEvent | null
  projectId: number | null
  system?: boolean
}>(), { fallbackEvent: null, system: false })

const emit = defineEmits<{
  close: []
  trace: [traceId: string]
  filter: [patch: Partial<EventFilters>]
  openLog: [logId: number]
}>()

const detail = ref<DiagnosticEvent | null>(props.fallbackEvent)
const loading = ref(false)
const loadError = ref('')
let loadSeq = 0

watch(() => props.eventId, async (id) => {
  const mySeq = ++loadSeq
  detail.value = props.fallbackEvent
  loadError.value = ''
  if (!id) return
  loading.value = true
  try {
    const full = await fetchEventDetail(props.projectId, id, props.system)
    if (mySeq === loadSeq) detail.value = full
  } catch (failure: unknown) {
    if (mySeq === loadSeq) loadError.value = (failure as { message?: string })?.message || '详情加载失败'
  } finally {
    if (mySeq === loadSeq) loading.value = false
  }
}, { immediate: true })

watch(() => props.fallbackEvent, next => {
  if (!detail.value || !props.eventId || detail.value.event_id !== props.eventId) detail.value = next
})

const attrsJson = computed(() => JSON.stringify(detail.value?.attributes || {}, null, 2))
const refsJson = computed(() => JSON.stringify(detail.value?.evidence_refs || [], null, 2))

const linkRows = computed(() => {
  const d = detail.value as unknown as Record<string, unknown> | null
  if (!d) return []
  const keys = ['task_id', 'attempt_id', 'job_id', 'job_attempt_no', 'sandbox_id', 'deployment_run_id', 'check_run_id', 'endpoint_id', 'node_id', 'event_id']
  return keys.filter(k => d[k] !== undefined && d[k] !== null).map(k => ({ key: k, value: d[k] }))
})

const linkedLogIds = computed(() => {
  const ids = new Set<number>()
  for (const ref of detail.value?.evidence_refs || []) {
    const m = String(ref).match(/(?:^|:|\b)(?:log|step-log):(\d+)/i)
    if (m) ids.add(Number(m[1]))
  }
  const attrLog = Number((detail.value?.attributes as Record<string, unknown> | undefined)?.log_id)
  if (Number.isInteger(attrLog) && attrLog > 0) ids.add(attrLog)
  return [...ids]
})

function fmtDuration(ms?: number | null) {
  if (ms === null || ms === undefined) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(2)} s（${ms} ms）` : `${ms} ms`
}

function onKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape' && props.eventId) emit('close')
}
onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <aside v-if="eventId" class="detail-drawer" aria-label="事件详情抽屉" data-testid="event-detail-drawer">
    <header class="drawer-head">
      <h2>事件详情</h2>
      <button type="button" class="icon-button" aria-label="关闭事件详情" data-testid="close-detail" @click="emit('close')">
        <X :size="18" aria-hidden="true" />
      </button>
    </header>

    <Skeleton v-if="loading && !detail" :lines="6" />
    <p v-if="loadError" class="inline-error" role="alert">{{ loadError }}</p>

    <div v-if="detail" class="drawer-body v4-local-scroll">
      <div class="head-block">
        <StatusBadge :status="detail.outcome" />
        <span class="sev-tag">级别 {{ detail.severity }}</span>
        <code v-if="detail.error_code" class="err-code">{{ detail.error_code }}</code>
      </div>
      <h3 class="event-title">{{ detail.event_type }}</h3>
      <p class="event-msg">{{ detail.message }}</p>

      <div class="action-row">
        <button v-if="detail.trace_id" type="button" class="primary-soft" @click="emit('trace', detail.trace_id!)">
          <GitBranch :size="14" aria-hidden="true" />同一 trace 关联事件
        </button>
        <button v-if="detail.error_code" type="button" @click="emit('filter', { error_code: detail.error_code })">只看此错误码</button>
        <button v-if="detail.task_id" type="button" @click="emit('filter', { task_id: String(detail.task_id), attempt_id: '' })">该任务全部尝试</button>
      </div>

      <dl class="kv-grid">
        <dt>发生时间（UTC）</dt><dd>{{ detail.occurred_at }}</dd>
        <dt>发生时间（本地）</dt><dd>{{ formatLocalDateTime(detail.occurred_at) }}</dd>
        <dt>入库时间（UTC）</dt><dd>{{ detail.observed_at || '—' }}</dd>
        <dt>耗时</dt><dd>{{ fmtDuration(detail.duration_ms) }}</dd>
        <dt>类别 / 来源</dt><dd>{{ detail.category }} / {{ detail.source }}</dd>
        <dt>操作者</dt><dd>{{ detail.actor_type }} · {{ detail.username || detail.actor_id || '—' }}</dd>
        <dt>阶段</dt><dd>{{ detail.stage || '—' }}</dd>
        <dt>归属范围</dt><dd>{{ detail.scope || '—' }} · project_id={{ detail.project_id ?? '—' }}</dd>
        <dt>对象</dt><dd>{{ detail.object_type || '—' }} {{ detail.object_id || '' }}</dd>
        <dt>完整性状态</dt><dd>{{ detail.integrity_status || 'VERIFIED' }}（脱敏 v{{ detail.redaction_version || '1' }}）</dd>
      </dl>

      <section class="id-block" aria-label="关联标识">
        <h4>关联标识</h4>
        <div class="id-list">
          <div v-if="detail.request_id" class="id-row"><span>request_id</span><DiagnosticId :request-id="detail.request_id" label="request_id" /></div>
          <div v-if="detail.trace_id" class="id-row"><span>trace_id</span><DiagnosticId :request-id="detail.trace_id" label="trace_id" /></div>
          <div v-if="detail.operation_id" class="id-row"><span>operation_id</span><DiagnosticId :request-id="detail.operation_id" label="operation_id" /></div>
          <dl class="kv-grid small">
            <template v-for="item in linkRows" :key="item.key">
              <dt>{{ item.key }}</dt><dd><code>{{ item.value }}</code></dd>
            </template>
          </dl>
        </div>
      </section>

      <section v-if="linkedLogIds.length" class="log-links">
        <h4>关联证据日志</h4>
        <button v-for="id in linkedLogIds" :key="id" type="button" @click="emit('openLog', id)">
          <FileText :size="13" aria-hidden="true" />读取日志索引 #{{ id }}
        </button>
      </section>

      <details class="attr-details" open>
        <summary>安全属性 attributes（完整脱敏 JSON，未做 200 字截断）</summary>
        <pre class="v4-mono v4-local-scroll json-pre" data-testid="detail-attributes">{{ attrsJson }}</pre>
      </details>
      <details class="attr-details">
        <summary>证据引用 evidence_refs</summary>
        <pre class="v4-mono v4-local-scroll json-pre">{{ refsJson }}</pre>
      </details>
    </div>
  </aside>
</template>

<style scoped>
.detail-drawer {
  position: fixed; top: 52px; right: 0; bottom: 0; width: min(500px, 96vw); z-index: 60;
  background: var(--panel, #fff); border-left: 1px solid var(--line, #dde4ee); box-shadow: -8px 0 28px rgba(15, 23, 42, 0.14);
  display: flex; flex-direction: column; min-height: 0;
}
.drawer-head { display: flex; align-items: center; justify-content: space-between; padding: 11px 14px; border-bottom: 1px solid var(--line); }
.drawer-head h2 { font-size: 16px; }
.drawer-body { padding: 12px 14px; display: grid; gap: 12px; flex: 1; align-content: start; }
.head-block { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.sev-tag { font-size: 12px; color: var(--muted); }
.err-code { font-family: var(--font-code); color: var(--fail); font-size: 12px; }
.event-title { font-size: 14px; font-family: var(--font-code); word-break: break-all; }
.event-msg { font-size: 13px; line-height: 1.55; white-space: pre-wrap; overflow-wrap: anywhere; }
.action-row { display: flex; flex-wrap: wrap; gap: 6px; }
.action-row button { min-height: 30px; font-size: 12px; padding: 4px 9px; }
.kv-grid { display: grid; grid-template-columns: 120px minmax(0, 1fr); gap: 4px 10px; font-size: 12px; margin: 0; }
.kv-grid dt { color: var(--muted); }
.kv-grid dd { margin: 0; overflow-wrap: anywhere; color: var(--text); }
.kv-grid.small { grid-template-columns: 110px minmax(0, 1fr); }
h4 { font-size: 12.5px; margin: 0 0 6px; }
.id-block { border-top: 1px solid var(--line); padding-top: 10px; }
.id-list { display: grid; gap: 6px; }
.id-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 12px; }
.id-row > span { color: var(--muted); min-width: 86px; font-family: var(--font-code); }
.log-links { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.log-links h4 { width: 100%; }
.log-links button { display: inline-flex; align-items: center; gap: 4px; min-height: 28px; font-size: 12px; padding: 2px 8px; }
.attr-details { border-top: 1px solid var(--line); padding-top: 8px; }
.attr-details summary { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--text); }
.json-pre { max-height: 320px; overflow: auto; margin: 8px 0 0; padding: 10px; background: #f8fafc; border: 1px solid var(--line); border-radius: 5px; color: var(--text); white-space: pre-wrap; overflow-wrap: anywhere; }
</style>

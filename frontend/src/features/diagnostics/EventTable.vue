<script setup lang="ts">
import { computed } from 'vue'
import { ChevronLeft, ChevronRight, Pause, Play } from '@lucide/vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import Skeleton from '../../components/ui/Skeleton.vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import type { DiagnosticEvent, EventFilters } from './types'
import { OUTCOME_LABELS, STAGE_LABELS, formatLocalTime } from './filterCodec'

const props = withDefaults(defineProps<{
  events: DiagnosticEvent[]
  loading?: boolean
  nextCursor?: string | null
  canPrev?: boolean
  pageSize?: number
  groupByStage?: boolean
  eventTitles?: Record<string, string>
  liveEnabled?: boolean
  livePaused?: boolean
  pendingCount?: number
}>(), {
  loading: false, nextCursor: null, canPrev: false, pageSize: 50, groupByStage: false,
  eventTitles: () => ({}), liveEnabled: false, livePaused: false, pendingCount: 0,
})

const emit = defineEmits<{
  detail: [event: DiagnosticEvent]
  trace: [traceId: string]
  filter: [patch: Partial<EventFilters>]
  prev: []
  next: []
  pageSize: [size: number]
  toggleLive: []
  flushPending: []
}>()

const groups = computed(() => {
  if (!props.groupByStage) return []
  const map = new Map<string, DiagnosticEvent[]>()
  for (const ev of props.events) {
    const key = ev.stage || 'other'
    if (!map.has(key)) map.set(key, [])
    map.get(key)!.push(ev)
  }
  return [...map.entries()].map(([stage, rows]) => ({
    stage,
    label: STAGE_LABELS[stage] || (stage === 'other' ? '未标注阶段' : stage),
    rows,
  }))
})

function outcomeLabel(o: string): string {
  return OUTCOME_LABELS[o] || o
}

function onRowClick(e: MouseEvent, row: DiagnosticEvent) {
  // 点击行非交互区域打开/切换详情；内部按钮保持原有单次 emit（避免抽屉打开时行尾按钮被遮挡无法切换）
  const target = e.target as HTMLElement | null
  if (target && target.closest('button, a, input, select, textarea, label, summary, code')) return
  emit('detail', row)
}

function titleText(row: DiagnosticEvent): string {
  return props.eventTitles[row.event_type] || props.eventTitles[row.action || ''] || row.event_type
}

function onSizeChange(e: Event) {
  emit('pageSize', Number((e.target as HTMLSelectElement).value))
}
</script>

<template>
  <div class="event-table-wrap" data-testid="diag-event-list">
    <!-- 实时开关必须始终可见：off 状态下隐藏按钮会导致用户永远没有入口开启实时流 -->
    <div class="live-bar" data-testid="diag-live-bar">
      <button type="button" class="text-button" data-testid="diag-toggle-live" @click="emit('toggleLive')">
        <Pause v-if="liveEnabled && !livePaused" :size="13" aria-hidden="true" />
        <Play v-else :size="13" aria-hidden="true" />
        {{ liveEnabled && !livePaused ? '暂停实时追加' : '开启实时追加' }}
      </button>
      <button v-if="pendingCount > 0" type="button" class="pending-btn" data-testid="diag-flush-pending" @click="emit('flushPending')">
        有 {{ pendingCount }} 条新事件，点击载入并继续实时
      </button>
    </div>

    <Skeleton v-if="loading && !events.length" :lines="6" label="正在查询诊断事件" />

    <StatePanel v-else-if="!loading && !events.length" kind="empty" title="当前筛选范围内没有匹配事件"
      detail="可尝试放宽时间范围、清空部分筛选条件或确认是否查看的是正确的任务/尝试。">
      <button type="button" @click="emit('filter', {})">清空筛选</button>
    </StatePanel>

    <template v-else>
      <!-- 时间线分组视图 -->
      <div v-if="groupByStage" class="timeline-groups">
        <section v-for="g in groups" :key="g.stage" class="timeline-group" :data-stage="g.stage">
          <header class="timeline-head">
            <strong>{{ g.label }}</strong>
            <small v-if="STAGE_LABELS[g.stage]">{{ g.stage }}</small>
            <span class="count-tag">{{ g.rows.length }} 条</span>
          </header>
          <ul class="timeline-list">
            <li v-for="row in g.rows" :key="row.event_id" class="timeline-item" :data-outcome="row.outcome" :data-testid="'tl-row-' + row.event_id" @click="onRowClick($event, row)">
              <div class="tl-top">
                <time :title="row.occurred_at + '（UTC）'">{{ formatLocalTime(row.occurred_at, true) }}</time>
                <StatusBadge :status="row.outcome" :label="outcomeLabel(row.outcome)" />
                <code v-if="row.error_code" class="err-code">{{ row.error_code }}</code>
                <span class="tl-actions">
                  <button v-if="row.trace_id" type="button" class="link-button" @click="emit('trace', row.trace_id)">同一 trace</button>
                  <button type="button" class="link-button" :data-testid="'detail-' + row.event_id" @click="emit('detail', row)">查看详情</button>
                </span>
              </div>
              <div class="tl-msg">
                <span class="ev-title">{{ titleText(row) }}</span>
                <code class="ev-code">{{ row.event_type }}</code>
                <span class="ev-desc">{{ row.message }}</span>
              </div>
            </li>
          </ul>
        </section>
      </div>

      <!-- 表格视图 -->
      <div v-else class="data-table v4-local-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">时间</th>
              <th scope="col">阶段/来源</th>
              <th scope="col">事件</th>
              <th scope="col">结果</th>
              <th scope="col">摘要</th>
              <th scope="col" class="nowrap">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in events" :key="row.event_id" :data-outcome="row.outcome" :data-event-id="row.event_id" :data-testid="'row-' + row.event_id" @click="onRowClick($event, row)">
              <td class="nowrap" :title="'UTC: ' + row.occurred_at + (row.observed_at ? ' / 入库: ' + row.observed_at : '')">
                <time>{{ formatLocalTime(row.occurred_at, true) }}</time>
              </td>
              <td class="nowrap">
                <div>{{ STAGE_LABELS[row.stage || ''] || row.stage || '—' }}</div>
                <small class="muted">{{ row.source }}</small>
              </td>
              <td>
                <div class="ev-title">{{ titleText(row) }}</div>
                <code class="ev-code">{{ row.event_type }}</code>
              </td>
              <td><StatusBadge :status="row.outcome" :label="outcomeLabel(row.outcome)" /></td>
              <td class="msg-cell">
                <span :title="row.message">{{ row.message || '—' }}</span>
                <code v-if="row.error_code" class="err-code block-code">{{ row.error_code }}</code>
              </td>
              <td class="nowrap actions-cell">
                <button type="button" class="link-button" :data-testid="'detail-' + row.event_id" @click="emit('detail', row)">查看详情</button>
                <button v-if="row.trace_id" type="button" class="link-button" @click="emit('trace', row.trace_id)">同一 trace</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="pager-bar" aria-label="事件游标分页">
        <span class="muted pager-dim">游标分页（按时间倒序）</span>
        <label class="size-label">每页
          <select :value="pageSize" @change="onSizeChange">
            <option :value="20">20</option><option :value="50">50</option><option :value="100">100</option>
          </select>
          条
        </label>
        <div class="pager-buttons">
          <button type="button" :disabled="!canPrev || loading" data-testid="diag-prev-page" @click="emit('prev')">
            <ChevronLeft :size="14" aria-hidden="true" />上一页
          </button>
          <button type="button" :disabled="!nextCursor || loading" data-testid="diag-next-page" @click="emit('next')">
            下一页<ChevronRight :size="14" aria-hidden="true" />
          </button>
        </div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.event-table-wrap { display: grid; gap: 8px; min-width: 0; }
.live-bar { display: flex; align-items: center; gap: 12px; padding: 4px 0; flex-wrap: wrap; }
.pending-btn { min-height: 28px; padding: 3px 10px; font-size: 12px; background: var(--brand-soft); color: var(--brand-text); border-color: var(--brand-line); }
.ev-title { font-weight: 560; color: var(--text); }
.ev-code { display: block; font-size: 11px; color: var(--muted); font-family: var(--font-code); word-break: break-all; }
.err-code { font-size: 11px; color: var(--fail); font-family: var(--font-code); }
.block-code { display: block; margin-top: 2px; }
.msg-cell { max-width: 360px; min-width: 180px; }
.msg-cell > span { display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.4; }
.actions-cell button + button { margin-left: 6px; }
.pager-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 12px; padding-top: 8px; border-top: 1px solid var(--line); font-size: 12px; }
.pager-dim { margin-right: auto; }
.size-label { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; }
.size-label select { min-height: 28px; height: 28px; padding: 2px 6px; font-size: 12px; }
.pager-buttons { display: flex; gap: 6px; }
.pager-buttons button { min-height: 30px; padding: 3px 10px; font-size: 12px; }
.timeline-groups { display: grid; gap: 10px; }
.timeline-group { border: 1px solid var(--line); border-left: 3px solid var(--brand-line-strong); border-radius: 5px; background: var(--panel); overflow: hidden; }
.timeline-head { display: flex; align-items: baseline; gap: 8px; padding: 7px 11px; background: var(--panel-muted); border-bottom: 1px solid var(--line); font-size: 13px; }
.timeline-head small { color: var(--muted); font-size: 11px; }
.count-tag { margin-left: auto; font-size: 11px; color: var(--muted); }
.timeline-list { list-style: none; margin: 0; padding: 0; }
.timeline-item { padding: 7px 11px; border-bottom: 1px solid var(--line); cursor: pointer; }
.data-table tbody tr { cursor: pointer; }
.timeline-item:last-child { border-bottom: 0; }
.tl-top { display: flex; align-items: center; gap: 10px; font-size: 12px; flex-wrap: wrap; }
.tl-top time { font-family: var(--font-code); color: var(--muted); }
.tl-actions { margin-left: auto; display: flex; gap: 4px; }
.tl-msg { margin-top: 3px; display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: baseline; font-size: 12.5px; }
.tl-msg .ev-code { display: inline; }
.ev-desc { color: var(--text); flex: 1 1 260px; }
</style>

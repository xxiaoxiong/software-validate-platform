<script setup lang="ts">
import { computed } from 'vue'
import type { DiagnosticSummary, EventFilters } from './types'
import { STAGE_LABELS, formatLocalDateTime } from './filterCodec'

const props = defineProps<{ summary: DiagnosticSummary | null; loading?: boolean }>()
const emit = defineEmits<{
  filter: [patch: Partial<EventFilters>]
  range: [fromIso: string, toIso: string]
}>()

const total = computed(() => Number(props.summary?.total_events || 0))
const outcomeFailed = computed(() => {
  const o = props.summary?.by_outcome || {}
  return Number(o.FAILED || 0) + Number(o.DENIED || 0) + Number(o.BLOCKED || 0)
})
const severityError = computed(() => {
  const s = props.summary?.by_severity || {}
  return Number(s.ERROR || 0) + Number(s.CRITICAL || 0)
})

const maxErrorCode = computed(() => Math.max(1, ...(props.summary?.top_error_codes || []).map(x => x.count || 0)))
const maxStage = computed(() => Math.max(1, ...(props.summary?.failed_stages || []).map(x => x.count || 0)))
const maxBucket = computed(() => Math.max(1, ...(props.summary?.buckets || []).map(b => b.count || 0)))
</script>

<template>
  <section class="v4-card diag-summary" aria-label="窗口统计摘要">
    <div class="summary-head">
      <div class="stat-inline">
        <span>总事件 <strong>{{ total }}</strong></span>
        <span>失败/拒绝/阻断 <strong class="bad-text">{{ outcomeFailed }}</strong></span>
        <span>ERROR/CRITICAL <strong class="bad-text">{{ severityError }}</strong></span>
      </div>
      <small class="denominator-note">口径：仅统计当前筛选窗口与权限范围内事件，事件计数不等于任务失败率；统计未采样{{ summary?.truncated ? '（窗口聚合已截断，请缩小范围）' : '' }}。</small>
    </div>

    <div class="summary-grid">
      <div class="bucket-panel">
        <h3>时间分布 <small v-if="summary?.bucket_seconds">（每 {{ summary.bucket_seconds }}s 一桶，点击柱筛选该时段）</small></h3>
        <div v-if="(summary?.buckets || []).length" class="bucket-bars" role="group" aria-label="时间桶分布">
          <button
            v-for="b in summary!.buckets" :key="b.t" type="button" class="bucket-bar-btn"
            :title="`${formatLocalDateTime(b.t)}：共 ${b.count} 条${b.error_count !== undefined ? '，错误 ' + b.error_count + ' 条' : ''}`"
            :aria-label="`${formatLocalDateTime(b.t)} 共 ${b.count} 条事件，点击筛选此时间桶`"
            @click="emit('range', b.t, new Date(new Date(b.t).getTime() + Number(summary?.bucket_seconds || 60) * 1000).toISOString())"
          >
            <span class="bar-fill" :style="{ height: Math.max(4, Math.round((b.count / maxBucket) * 52)) + 'px' }" />
            <small>{{ b.count }}</small>
          </button>
        </div>
        <p v-else class="empty-mini">当前窗口无时间分布数据</p>
      </div>

      <div class="top-panel">
        <h3>Top error_code（点击筛选）</h3>
        <div v-if="(summary?.top_error_codes || []).length" class="bar-list">
          <button
            v-for="row in summary!.top_error_codes" :key="row.error_code" type="button" class="hbar-btn"
            :aria-label="`筛选错误码 ${row.error_code}，共 ${row.count} 条`"
            @click="emit('filter', { error_code: row.error_code })"
          >
            <code>{{ row.error_code }}</code>
            <span class="bar-track"><span class="bar-seg" :style="{ width: Math.max(4, Math.round(row.count / maxErrorCode * 100)) + '%' }" /></span>
            <strong>{{ row.count }}</strong>
          </button>
        </div>
        <p v-else class="empty-mini">窗口内无错误码记录</p>
      </div>

      <div class="top-panel">
        <h3>失败阶段分布（点击筛选）</h3>
        <div v-if="(summary?.failed_stages || []).length" class="bar-list">
          <button
            v-for="row in summary!.failed_stages" :key="row.stage || 'unknown'" type="button" class="hbar-btn"
            :aria-label="`筛选阶段 ${STAGE_LABELS[row.stage] || row.stage}`"
            @click="emit('filter', { stage: row.stage })"
          >
            <span>{{ STAGE_LABELS[row.stage] || row.stage || '未标注阶段' }}</span>
            <span class="bar-track"><span class="bar-seg warn" :style="{ width: Math.max(4, Math.round(row.count / maxStage * 100)) + '%' }" /></span>
            <strong>{{ row.count }}</strong>
          </button>
        </div>
        <p v-else class="empty-mini">窗口内无失败阶段记录</p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.diag-summary { display: grid; gap: 10px; padding: 12px 14px; }
.summary-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px; }
.stat-inline { display: flex; flex-wrap: wrap; gap: 16px; font-size: 13px; color: var(--text); }
.stat-inline strong { font-size: 17px; margin-left: 3px; }
.bad-text { color: var(--fail); }
.denominator-note { color: var(--muted); font-size: 12px; }
.summary-grid { display: grid; grid-template-columns: 1.4fr 1fr 1fr; gap: 14px; }
@media (max-width: 1100px) { .summary-grid { grid-template-columns: 1fr; } }
h3 { font-size: 13px; font-weight: 650; color: var(--text); margin-bottom: 6px; }
h3 small { font-weight: 400; color: var(--muted); font-size: 11px; }
.bucket-bars { display: flex; align-items: flex-end; gap: 3px; height: 74px; overflow-x: auto; padding-bottom: 2px; }
.bucket-bar-btn { flex: 1; min-width: 24px; min-height: 70px; border: 0; background: transparent; padding: 2px 1px 0; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; cursor: pointer; }
.bucket-bar-btn small { font-size: 10px; color: var(--muted); margin-top: 2px; }
.bar-fill { width: 100%; max-width: 26px; background: #3b6fd4; border-radius: 2px 2px 0 0; display: block; }
.bar-list { display: grid; gap: 4px; }
.hbar-btn { display: grid; grid-template-columns: minmax(80px, 1.2fr) 1fr auto; align-items: center; gap: 8px; min-height: 26px; padding: 2px 6px; border: 0; background: transparent; text-align: left; font-size: 12px; cursor: pointer; }
.hbar-btn:hover { background: var(--panel-muted); }
.hbar-btn code { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11.5px; }
.bar-track { height: 8px; background: #eef2f8; border-radius: 3px; overflow: hidden; display: block; }
.bar-seg { display: block; height: 100%; background: #c45b68; }
.bar-seg.warn { background: #c78c2e; }
.empty-mini { font-size: 12px; color: var(--muted); padding: 8px 0; }
</style>

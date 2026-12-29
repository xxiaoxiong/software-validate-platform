<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { RotateCcw, Search } from '@lucide/vue'
import type { EventFilters, QuickRange } from './types'
import { STAGE_LABELS, validateTimeWindow } from './filterCodec'

const props = withDefaults(defineProps<{
  filters: EventFilters
  quickRange: QuickRange
  customFromLocal: string
  customToLocal: string
  timezoneLabel?: string
  lockTask?: boolean
  lockAttempt?: boolean
  systemScope?: boolean
  loading?: boolean
}>(), { timezoneLabel: 'UTC', lockTask: false, lockAttempt: false, systemScope: false, loading: false })

const emit = defineEmits<{
  apply: [payload: { filters: EventFilters; quickRange: QuickRange; customFromLocal: string; customToLocal: string }]
  reset: []
}>()

const draft = reactive<EventFilters>({ ...props.filters })
const presetDraft = ref<QuickRange>(props.quickRange)
const fromDraft = ref(props.customFromLocal)
const toDraft = ref(props.customToLocal)
const localError = ref('')

watch(() => props.filters, next => Object.assign(draft, next), { deep: true })
watch(() => props.quickRange, next => { presetDraft.value = next })
watch(() => props.customFromLocal, next => { fromDraft.value = next })
watch(() => props.customToLocal, next => { toDraft.value = next })

const presets: Array<{ id: QuickRange; label: string }> = [
  { id: '15m', label: '最近15分钟' },
  { id: '1h', label: '最近1小时' },
  { id: '24h', label: '最近24小时' },
  { id: '7d', label: '最近7天' },
  { id: '30d', label: '最近30天' },
  { id: 'custom', label: '自定义' },
]

function emitApply(overrides: Partial<{
  quickRange: QuickRange; customFromLocal: string; customToLocal: string; onlyFailures: boolean
}> = {}) {
  const nextPreset = overrides.quickRange ?? presetDraft.value
  const fromVal = overrides.customFromLocal ?? fromDraft.value
  const toVal = overrides.customToLocal ?? toDraft.value
  const err = validateTimeWindow(nextPreset, fromVal, toVal, props.lockTask)
  localError.value = err
  if (err) return
  presetDraft.value = nextPreset
  fromDraft.value = fromVal
  toDraft.value = toVal
  if (typeof overrides.onlyFailures === 'boolean') draft.onlyFailures = overrides.onlyFailures
  emit('apply', {
    filters: { ...draft },
    quickRange: nextPreset,
    customFromLocal: fromVal,
    customToLocal: toVal,
  })
}

function choosePreset(p: QuickRange) {
  presetDraft.value = p
  if (p !== 'custom') {
    emitApply({ quickRange: p })
  } else {
    // 切到自定义先展示当前窗口值，用户修改起止后再点应用
    presetDraft.value = 'custom'
  }
}
</script>

<template>
  <section class="v4-card diag-filter-card" aria-label="诊断筛选条件">
    <div class="filter-row filter-time-row">
      <span class="filter-label">时间范围</span>
      <div class="preset-buttons" role="group" aria-label="快捷时间范围">
        <button
          v-for="p in presets" :key="p.id" type="button" class="preset-btn"
          :class="{ active: presetDraft === p.id }" :aria-pressed="presetDraft === p.id"
          :data-testid="'preset-' + p.id" @click="choosePreset(p.id)"
        >{{ p.label }}</button>
      </div>
      <template v-if="presetDraft === 'custom'">
        <label class="compact-label">从 <input v-model="fromDraft" type="datetime-local" data-testid="custom-from" /></label>
        <label class="compact-label">至 <input v-model="toDraft" type="datetime-local" data-testid="custom-to" /></label>
      </template>
      <span class="tz-note">查询 UTC [from, to) · 显示时区 {{ timezoneLabel }}</span>
    </div>

    <div class="filter-row filter-fields-row">
      <label v-if="!lockTask" class="compact-label">任务 ID
        <input v-model="draft.task_id" inputmode="numeric" placeholder="如 501" data-testid="diag-filter-task" />
      </label>
      <label v-if="!lockAttempt" class="compact-label">尝试 ID
        <input v-model="draft.attempt_id" inputmode="numeric" placeholder="如 704" data-testid="diag-filter-attempt" />
      </label>
      <label class="compact-label">阶段
        <select v-model="draft.stage">
          <option v-for="(label, key) in STAGE_LABELS" :key="key" :value="key">{{ label }}</option>
        </select>
      </label>
      <label class="compact-label">结果
        <select v-model="draft.outcome" data-testid="diag-filter-outcome">
          <option value="">全部结果</option>
          <option value="STARTED">执行中</option><option value="SUCCEEDED">成功</option>
          <option value="FAILED">失败</option><option value="DENIED">已拒绝</option>
          <option value="BLOCKED">已阻断</option><option value="CANCELLED">已取消</option>
          <option value="SKIPPED">已跳过</option><option value="UNKNOWN">未知</option>
        </select>
      </label>
      <label class="compact-label">级别
        <select v-model="draft.severity">
          <option value="">全部级别</option>
          <option value="DEBUG">DEBUG</option><option value="INFO">INFO</option>
          <option value="WARNING">WARNING</option><option value="ERROR">ERROR</option><option value="CRITICAL">CRITICAL</option>
        </select>
      </label>
      <label class="compact-label">来源
        <select v-model="draft.source">
          <option value="">全部来源</option>
          <option value="api">api</option><option value="worker">worker</option>
          <option value="orchestrator">orchestrator</option><option value="gateway">gateway</option>
          <option value="host-agent">host-agent</option><option value="audit">audit</option>
        </select>
      </label>
      <label class="compact-label">错误码
        <input v-model="draft.error_code" placeholder="如 DEPLOYMENT_FAILED" />
      </label>
      <label class="compact-label">操作者
        <input v-model="draft.actor_id" placeholder="用户ID / 服务" />
      </label>
      <label class="compact-label search-field">搜索已脱敏摘要
        <input v-model="draft.q" maxlength="120" placeholder="关键词（非敏感正文）" @keyup.enter="emitApply()" />
      </label>
    </div>

    <div class="filter-row filter-actions-row">
      <button
        type="button" class="filter-chip-btn" :class="{ active: draft.onlyFailures }"
        :aria-pressed="draft.onlyFailures" data-testid="diag-only-failures"
        @click="emitApply({ onlyFailures: !draft.onlyFailures })"
      >只看失败/拒绝</button>
      <button v-if="draft.trace_id || draft.request_id || draft.operation_id" type="button" class="filter-chip-btn" @click="draft.trace_id = ''; draft.request_id = ''; draft.operation_id = ''; emitApply()">
        清除链路 ID 关联（trace/request/op）
      </button>
      <span class="spacer" />
      <button type="button" class="text-button" :disabled="loading" data-testid="diag-reset" @click="emit('reset')">
        <RotateCcw :size="14" aria-hidden="true" />清空
      </button>
      <button type="button" class="primary" :disabled="loading" data-testid="diag-apply" @click="emitApply()">
        <Search :size="14" aria-hidden="true" />应用查询
      </button>
    </div>
    <p v-if="localError" class="inline-error" role="alert">{{ localError }}</p>
  </section>
</template>

<style scoped>
.diag-filter-card { display: grid; gap: 10px; padding: 12px 14px; }
.filter-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; }
.filter-label { font-weight: 600; font-size: 13px; color: var(--text); }
.preset-buttons { display: flex; flex-wrap: wrap; gap: 4px; }
.preset-btn { min-height: 30px; padding: 3px 10px; font-size: 12px; background: var(--panel-muted); }
.preset-btn.active { background: var(--brand-soft); border-color: var(--brand); color: var(--brand-text); }
.tz-note { font-size: 12px; color: var(--muted); margin-left: auto; }
.compact-label { display: inline-flex !important; grid-template-columns: none !important; flex-direction: row; align-items: center; gap: 5px; font-size: 12px; font-weight: 500; color: var(--muted); min-width: 0; }
.compact-label input, .compact-label select { min-height: 32px; height: 32px; padding: 3px 7px; font-size: 12px; width: 110px; }
.compact-label select { width: auto; max-width: 140px; }
.search-field input { width: 180px; }
.spacer { flex: 1; }
.filter-chip-btn { min-height: 30px; padding: 3px 10px; font-size: 12px; background: var(--panel-muted); }
.filter-chip-btn.active { background: var(--fail-soft); border-color: var(--danger-line-strong); color: var(--fail); }
.filter-actions-row { border-top: 1px solid var(--line); padding-top: 8px; }
</style>

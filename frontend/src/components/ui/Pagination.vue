<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  total: { type: Number, required: true },
  page: { type: Number, default: 1 },
  pageSize: { type: Number, default: 20 },
  pageSizes: { type: Array, default: () => [10, 20, 50, 100] },
  disabled: { type: Boolean, default: false },
  unit: { type: String, default: '条' },
  label: { type: String, default: '分页' },
  compact: { type: Boolean, default: false },
  framed: { type: Boolean, default: false },
  title: { type: String, default: '' },
})
const emit = defineEmits(['update:page', 'update:pageSize'])

const pages = computed(() => Math.max(1, Math.ceil(props.total / Math.max(1, props.pageSize))))
const current = computed(() => Math.min(Math.max(1, props.page), pages.value))
const sizeOptions = computed(() => {
  if (!props.pageSizes || !props.pageSizes.length) return []
  const values = props.pageSizes.map(Number).filter(value => Number.isInteger(value) && value > 0)
  if (props.pageSize > 0 && !values.includes(props.pageSize)) values.push(props.pageSize)
  return [...new Set(values)].sort((a, b) => a - b)
})
const pageItems = computed(() => {
  const count = pages.value
  const active = current.value
  const pageNumber = value => ({ type: 'page', key: `page-${value}`, value })
  if (props.compact && count > 5) {
    if (active <= 2) return [1, 2].map(pageNumber).concat([{ type: 'ellipsis', key: 'ellipsis-end' }, pageNumber(count)])
    if (active >= count - 1) return [pageNumber(1), { type: 'ellipsis', key: 'ellipsis-start' }].concat([count - 1, count].map(pageNumber))
    return [pageNumber(1), { type: 'ellipsis', key: 'ellipsis-start' }, pageNumber(active), { type: 'ellipsis', key: 'ellipsis-end' }, pageNumber(count)]
  }
  if (count <= 7) return Array.from({ length: count }, (_, index) => pageNumber(index + 1))
  if (active <= 4) {
    return [1, 2, 3, 4, 5].map(pageNumber).concat([
      { type: 'ellipsis', key: 'ellipsis-end' }, pageNumber(count),
    ])
  }
  if (active >= count - 3) {
    return [pageNumber(1), { type: 'ellipsis', key: 'ellipsis-start' }]
      .concat([count - 4, count - 3, count - 2, count - 1, count].map(pageNumber))
  }
  return [
    pageNumber(1), { type: 'ellipsis', key: 'ellipsis-start' },
    pageNumber(active - 1), pageNumber(active), pageNumber(active + 1),
    { type: 'ellipsis', key: 'ellipsis-end' }, pageNumber(count),
  ]
})

const jumpValue = ref(String(current.value))
watch(current, value => { jumpValue.value = String(value) })

function go(target) {
  if (props.disabled) return
  const next = Math.min(Math.max(1, Number(target) || 1), pages.value)
  jumpValue.value = String(next)
  if (next !== props.page) emit('update:page', next)
}

function submitJump() {
  const raw = String(jumpValue.value).trim()
  const value = Number(raw)
  if (!raw || !Number.isInteger(value)) {
    jumpValue.value = String(current.value)
    return
  }
  go(value)
}

function changeSize(event) {
  if (props.disabled) return
  const next = Number(event.target.value)
  if (Number.isInteger(next) && next > 0 && next !== props.pageSize) emit('update:pageSize', next)
}
</script>

<template>
  <nav v-if="total > 0" class="pagination pagination-bar" :class="{ 'is-compact': compact, 'is-framed': framed }" :aria-label="label">
    <div class="pagination-summary">
      <span v-if="title" class="summary-tag">{{ title }}</span>
      <span class="total-label">共 {{ total }} {{ unit }}</span>
      <span v-if="!compact" class="range-label">第 {{ current }} / {{ pages }} 页</span>
    </div>
    <div class="pagination-controls">
      <select
        v-if="sizeOptions.length"
        class="page-size-select"
        :value="pageSize"
        :disabled="disabled"
        aria-label="每页条数"
        title="选择每页显示条数"
        @change="changeSize"
      >
        <option v-for="size in sizeOptions" :key="size" :value="size">{{ compact ? `${size} 条` : `${size} 条/页` }}</option>
      </select>
      <template v-if="pages > 1">
        <div class="page-buttons">
          <button type="button" class="page-btn page-prev" aria-label="上一页" title="上一页" :disabled="disabled || current <= 1" @click="go(current - 1)">{{ compact ? '‹' : '上一页' }}</button>
          <template v-for="item in pageItems" :key="item.key">
            <span v-if="item.type === 'ellipsis'" class="page-ellipsis" aria-hidden="true">…</span>
            <button
              v-else
              type="button"
              class="page-btn page-number"
              :class="{ 'is-active': item.value === current }"
              :aria-current="item.value === current ? 'page' : undefined"
              :aria-label="`第 ${item.value} 页`"
              :disabled="disabled"
              @click="go(item.value)"
            >{{ item.value }}</button>
          </template>
          <button type="button" class="page-btn page-next" aria-label="下一页" title="下一页" :disabled="disabled || current >= pages" @click="go(current + 1)">{{ compact ? '›' : '下一页' }}</button>
        </div>
        <span v-if="!compact" class="page-jump">
          <span class="jump-text">前往</span>
          <input
            v-model="jumpValue"
            class="jump-input"
            type="number"
            min="1"
            :max="pages"
            :disabled="disabled"
            aria-label="跳转页码"
            @keydown.enter.prevent="submitJump"
            @blur="submitJump"
          />
          <span class="jump-text">页</span>
        </span>
      </template>
    </div>
  </nav>
</template>

<style scoped>
.pagination-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 16px;
  margin: 0;
  padding: 8px 14px;
  background: var(--panel);
  border-top: 1px solid var(--line);
  color: var(--muted);
  font-size: 12px;
  line-height: 1.4;
  flex: none;
  margin-top: auto;
}
.pagination-bar.is-framed {
  margin: 8px 0;
  border: 1px solid var(--line);
  border-radius: var(--r-sm);
  box-shadow: 0 1px 2px rgba(23, 38, 57, 0.03);
}
.pagination-summary { display: inline-flex; align-items: center; gap: 10px; white-space: nowrap; color: var(--muted); }
.summary-tag { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 5px; background: var(--panel-muted); border: 1px solid var(--line); color: var(--text); font-weight: 650; font-size: 12px; }
.total-label { font-weight: 550; color: var(--text); font-variant-numeric: tabular-nums; }
.range-label { padding-inline-start: 10px; border-inline-start: 1px solid var(--line); font-variant-numeric: tabular-nums; }
.pagination-controls { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-inline-start: auto; }
.page-size-select {
  height: 30px; min-height: 30px; padding: 0 26px 0 8px; margin: 0;
  font-size: 12px; font-weight: 500; line-height: 30px;
  border: 1px solid #cfd8e3; border-radius: 6px; background-color: #fff;
  color: var(--text); cursor: pointer; box-shadow: none;
  appearance: none;
  background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2.4' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='m6 9 6 6 6-6'/%3E%3C/svg%3E");
  background-repeat: no-repeat; background-position: right 8px center;
}
.page-size-select:hover:not(:disabled) { border-color: #8ea6cf; }
.page-size-select:disabled { opacity: .55; cursor: not-allowed; }
.page-buttons { display: inline-flex; align-items: center; flex-wrap: nowrap; gap: 4px; }
.page-btn {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 30px; width: auto; height: 30px; min-height: 30px;
  padding: 0 9px; margin: 0; gap: 0;
  border: 1px solid #cfd8e3; border-radius: 6px;
  background: #fff; color: var(--text);
  font-size: 12px; font-weight: 550; line-height: 1;
  box-shadow: none; cursor: pointer; white-space: nowrap;
}
.page-btn:hover:not(:disabled):not(.is-active) { background: #f2f6ff; border-color: #7c9ee8; color: var(--brand-text); }
.page-btn.is-active { background: var(--brand); border-color: var(--brand); color: #fff; font-weight: 650; box-shadow: 0 1px 2px rgba(25, 77, 169, 0.2); }
.page-btn:disabled { opacity: .45; cursor: not-allowed; background: #f8fafc; border-color: #dde4ee; color: var(--muted); box-shadow: none; }
.page-number { font-variant-numeric: tabular-nums; padding-inline: 6px; }
.page-ellipsis { display: inline-flex; align-items: center; justify-content: center; min-width: 16px; height: 30px; color: var(--subtle); user-select: none; }
.page-jump { display: inline-flex; align-items: center; gap: 5px; margin-inline-start: 2px; color: var(--muted); white-space: nowrap; }
.jump-input {
  width: 50px; height: 30px; min-height: 30px; padding: 0 4px; margin: 0;
  text-align: center; font-size: 12px; font-variant-numeric: tabular-nums;
  border: 1px solid #cfd8e3; border-radius: 6px; background: #fff; color: var(--text);
  appearance: textfield; -moz-appearance: textfield;
}
.jump-input::-webkit-outer-spin-button, .jump-input::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
.jump-input:hover:not(:disabled) { border-color: #8ea6cf; }
.jump-input:disabled { opacity: .55; cursor: not-allowed; }
.pagination-bar.is-compact { padding: 6px 10px; gap: 6px; justify-content: space-between; }
.pagination-bar.is-compact .pagination-controls { gap: 6px; }
.pagination-bar.is-compact .page-size-select { height: 28px; min-height: 28px; font-size: 12px; padding-right: 22px; }
.pagination-bar.is-compact .page-buttons { gap: 3px; }
.pagination-bar.is-compact .page-btn { min-width: 26px; height: 28px; min-height: 28px; padding: 0 5px; font-size: 13px; }
.pagination-bar.is-compact .page-number { font-size: 12px; }
.pagination-bar.is-compact .page-ellipsis { min-width: 10px; }
@media (max-width: 640px) {
  .pagination-bar { padding: 8px 10px; gap: 8px; }
  .range-label { display: none; }
  .page-jump { display: none; }
}
</style>

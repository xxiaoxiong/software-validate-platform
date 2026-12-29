<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { Upload, FileText, Search, CheckCircle2 } from '@lucide/vue'
import { api } from '../../api'
import StatePanel from '../../components/ui/StatePanel.vue'
import Pagination from '../../components/ui/Pagination.vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import { useDragDrop } from '../../app/dragDrop'

const props = defineProps<{
  projectId: number
  snapshotId: number | null
  diagnostic: boolean
  disabled?: boolean
  preflightEnv?: Record<string, unknown> | null
  lastSnapshotId?: number | null
}>()
const emit = defineEmits<{
  select: [id: number | null]
  diagnostic: [value: boolean]
  notice: [text: string]
}>()

const snapshots = ref<Array<Record<string, unknown>>>([])
const busy = ref(false)
const page = ref(1)
const pageSize = ref(10)
const total = ref(0)
const searchInput = ref('')
const appliedQuery = ref('')
const importing = ref(false)
const importError = ref('')
const importNotice = ref('')
const envInput = ref<HTMLInputElement | null>(null)
const { dragging, onDragEnter, onDragOver, onDragLeave, onDrop: onDropEvent } = useDragDrop({
  disabled: () => Boolean(props.disabled),
  onFiles: files => { const file = files?.[0]; if (file) void importFile(file) },
})
const detail = ref<Record<string, unknown> | null>(null)
const detailLoading = ref(false)
const rawOpen = ref(false)
const rawData = ref<Record<string, unknown> | null>(null)
const rawLoading = ref(false)
const rawError = ref('')

const selectedRow = computed(() => snapshots.value.find(r => Number(r.id) === Number(props.snapshotId)) || null)

async function loadSnapshots(targetPage = page.value) {
  busy.value = true
  try {
    const data = await api.snapshots(props.projectId, { page: targetPage, page_size: pageSize.value, q: appliedQuery.value })
    snapshots.value = data?.items || []
    total.value = Number(data?.total || 0)
    page.value = targetPage
  } catch (failure: unknown) {
    importError.value = (failure as { message?: string })?.message || '快照列表加载失败'
  } finally {
    busy.value = false
  }
}

async function searchSnapshots() {
  appliedQuery.value = searchInput.value.trim()
  await loadSnapshots(1)
}

async function loadDetail(id: number | null) {
  detail.value = null
  rawData.value = null
  rawOpen.value = false
  rawError.value = ''
  if (!id) return
  detailLoading.value = true
  try {
    detail.value = await api.snapshot(props.projectId, id)
  } catch {
    detail.value = null
  } finally {
    detailLoading.value = false
  }
}

async function showRawReport() {
  if (!props.snapshotId) return
  rawOpen.value = !rawOpen.value
  if (!rawOpen.value || rawData.value || rawLoading.value) return
  rawLoading.value = true
  rawError.value = ''
  try {
    rawData.value = await api.snapshotRaw(props.projectId, props.snapshotId)
  } catch (failure: unknown) {
    rawError.value = (failure as { message?: string })?.message || '当前角色无权查看原始画像 JSON'
  } finally {
    rawLoading.value = false
  }
}

async function importFile(file: File) {
  if (!file || props.disabled) return
  importing.value = true
  importError.value = ''
  importNotice.value = ''
  try {
    const snap = await api.importReport(props.projectId, file, '')
    emit('select', snap.id)
    emit('diagnostic', false)
    await loadSnapshots(1)
    await loadDetail(snap.id)
    importNotice.value = `已导入客户环境报告：${snap.anonymous_host_alias || snap.report_id || ('快照 #' + snap.id)}${snap.duplicate ? '（命中相同报告摘要，复用已有快照）' : ''}`
    emit('notice', importNotice.value)
  } catch (failure: unknown) {
    importError.value = (failure as { message?: string })?.message || '导入失败：请确认是有效的采集器 JSON 报告'
  } finally {
    importing.value = false
    if (envInput.value) envInput.value.value = ''
  }
}

function onPick(e: Event) {
  const file = (e.target as HTMLInputElement).files?.[0]
  if (file) void importFile(file)
}



const keyFacts = computed(() => {
  const summary = (detail.value?.summary || {}) as Record<string, unknown>
  const facts = (summary.key_facts || detail.value?.key_facts || {}) as Record<string, unknown>
  return facts && typeof facts === 'object' ? facts : {}
})
const missingCount = computed(() => {
  const summary = (detail.value?.summary || {}) as Record<string, unknown>
  const missing = summary.missing_required || summary.missing || detail.value?.missing_facts
  return Array.isArray(missing) ? missing.length : Number(summary.missing_count || 0)
})
const factRows = computed(() => {
  const env = props.preflightEnv || {}
  const pick = (k: string, envKey?: string) => keyFacts.value[k] ?? (envKey ? env[envKey] : undefined)
  return [
    ['OS / 发行版', pick('os.id') || [env.os, env.os_version].filter(Boolean).join(' ') || '—'],
    ['内核版本', pick('os.kernel') || env.kernel || '—'],
    ['CPU 架构', pick('cpu.arch') || env.arch || '—'],
    ['glibc 版本', pick('lib.glibc') || '—'],
    ['包管理器', pick('os.package_manager') || '—'],
    ['CPU 基线/特性', env.cpu_baseline || keyFacts.value['cpu.baseline'] || '—'],
  ] as Array<[string, unknown]>
})

watch(() => props.snapshotId, id => { void loadDetail(id) })

onMounted(async () => {
  await loadSnapshots(1)
  if (props.snapshotId) await loadDetail(props.snapshotId)
})
</script>

<template>
  <section class="v4-card env-step" aria-labelledby="env-step-title">
    <header class="step-head">
      <div>
        <h2 id="env-step-title">1. 目标环境</h2>
        <p class="muted">导入客户采集报告、从已导入画像选择，或直接复用上一次任务环境。</p>
      </div>
      <label class="diag-check">
        <input type="checkbox" :checked="diagnostic" @change="emit('diagnostic', ($event.target as HTMLInputElement).checked)" />
        诊断模式（无客户画像，仅探索，不出具正式结论）
      </label>
    </header>

    <div v-if="!diagnostic" class="env-layout">
      <div class="env-left">
        <label class="field-label">客户环境画像
          <select :value="snapshotId ?? ''" data-testid="env-snapshot-select" @change="emit('select', ($event.target as HTMLSelectElement).value ? Number(($event.target as HTMLSelectElement).value) : null)">
            <option value="">请选择已导入的环境快照</option>
            <option v-if="snapshotId && !selectedRow" :value="snapshotId">快照 #{{ snapshotId }}（已选）</option>
            <option v-for="row in snapshots" :key="Number(row.id)" :value="Number(row.id)">
              #{{ row.id }} · {{ row.anonymous_host_alias || row.report_id }} · {{ row.os_version || '' }}
            </option>
          </select>
        </label>
        <div class="search-row">
          <input v-model="searchInput" placeholder="按主机别名或快照编号搜索" aria-label="搜索客户画像" @keyup.enter="searchSnapshots" />
          <button type="button" :disabled="busy" @click="searchSnapshots"><Search :size="14" aria-hidden="true" />搜索</button>
        </div>
        <Pagination v-if="total > 0" compact framed label="客户画像分页" :total="total" :page="page" :page-size="pageSize" :page-sizes="[10, 20, 50]" :disabled="busy" @update:page="p => loadSnapshots(p)" @update:page-size="s => { pageSize = s; loadSnapshots(1) }" />
        <button v-if="lastSnapshotId && lastSnapshotId !== snapshotId" type="button" class="reuse-btn" @click="emit('select', lastSnapshotId)">
          复用上次任务的环境画像（快照 #{{ lastSnapshotId }}）
        </button>

        <div class="drop-import" :data-active="dragging && !disabled" @dragenter="onDragEnter" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDropEvent">
          <FileText :size="18" aria-hidden="true" />
          <div class="drop-copy">
            <strong>拖入客户采集 JSON 立即导入</strong>
            <small class="muted">平台自动去重相同报告哈希，导入后立即可选</small>
          </div>
          <button type="button" :disabled="importing || disabled" @click="envInput?.click()">
            <Upload :size="14" aria-hidden="true" />{{ importing ? '导入中…' : '选择 JSON' }}
          </button>
          <input ref="envInput" type="file" accept=".json,application/json" hidden @change="onPick" />
        </div>
        <p v-if="importNotice" class="notice-ok" role="status">{{ importNotice }}</p>
        <p v-if="importError" class="inline-error" role="alert">{{ importError }}</p>
      </div>

      <div class="env-right" data-testid="env-fact-card">
        <StatePanel v-if="!snapshotId" kind="empty" title="尚未选择目标环境" detail="选择或导入客户环境快照后，这里会展示 OS、glibc、架构与缺失事实摘要。" />
        <template v-else>
          <div class="fact-head">
            <strong>{{ selectedRow?.anonymous_host_alias || detail?.anonymous_host_alias || ('客户快照 #' + snapshotId) }}</strong>
            <StatusBadge :status="missingCount > 0 ? 'NEEDS_REVIEW' : 'VERIFIED'" :label="missingCount > 0 ? `${missingCount} 项关键事实缺失` : '画像已入库'" />
          </div>
          <p v-if="detailLoading" class="muted small">正在读取画像详情…</p>
          <dl class="fact-grid">
            <template v-for="row in factRows" :key="row[0]"><dt>{{ row[0] }}</dt><dd>{{ row[1] || '未知' }}</dd></template>
          </dl>
          <p v-if="preflightEnv?.glibc || keyFacts['lib.glibc']" class="muted small">glibc：{{ preflightEnv?.glibc || keyFacts['lib.glibc'] }}</p>
          <div class="fact-actions">
            <button type="button" class="link-button" :disabled="rawLoading" @click="showRawReport">{{ rawOpen ? '收起原始画像' : '查看原始画像 JSON' }}</button>
          </div>
          <p v-if="rawError" class="inline-error">{{ rawError }}</p>
          <pre v-if="rawOpen && rawData" class="raw-json v4-mono v4-local-scroll">{{ JSON.stringify(rawData, null, 2).slice(0, 60000) }}</pre>
        </template>
      </div>
    </div>
    <StatePanel v-else kind="permission" title="当前为诊断模式（无客户画像）" detail="诊断模式只用于探索安装与排查，报告结论不能签为正式兼容性通过。" />
  </section>
</template>

<style scoped>
.env-step { display: grid; gap: 14px; padding: 16px 18px; }
.step-head { display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 12px; }
.step-head h2 { font-size: 17px; margin-bottom: 4px; }
.step-head p { font-size: 13px; }
.diag-check { display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px; font-weight: 400; color: var(--muted); }
.env-layout { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 16px; align-items: start; }
@media (max-width: 1000px) { .env-layout { grid-template-columns: 1fr; } }
.env-left, .env-right { display: grid; gap: 10px; min-width: 0; }
.field-label { display: grid; gap: 5px; font-size: 12.5px; }
.search-row { display: flex; gap: 6px; }
.search-row input { flex: 1; min-height: 34px; }
.search-row button { min-height: 34px; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; }
.reuse-btn { min-height: 32px; font-size: 12px; background: var(--brand-soft); color: var(--brand-text); }
.drop-import { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; border: 1px dashed var(--control-line); border-radius: 6px; padding: 12px; background: var(--panel-muted); transition: border-color var(--motion-dur-feedback, 100ms) cubic-bezier(.2, .8, .2, 1), background-color var(--motion-dur-feedback, 100ms) cubic-bezier(.2, .8, .2, 1); }
.drop-import[data-active="true"] { border-color: var(--brand); background: var(--brand-soft); }
.drop-copy { display: grid; flex: 1; min-width: 160px; font-size: 12.5px; }
.drop-copy small { font-size: 11.5px; }
.drop-import button { font-size: 12px; min-height: 32px; display: inline-flex; align-items: center; gap: 4px; }
.notice-ok { font-size: 12.5px; color: var(--pass); margin: 0; }
.fact-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; align-items: center; }
.fact-grid { display: grid; grid-template-columns: 96px 1fr; gap: 6px 10px; margin: 0; font-size: 12.5px; }
.fact-grid dt { color: var(--muted); }
.fact-grid dd { margin: 0; overflow-wrap: anywhere; }
.link-button { border: 0; background: transparent; color: var(--brand-text); cursor: pointer; text-align: left; padding: 2px 0; font-size: 12.5px; }
.raw-json { max-height: 320px; overflow: auto; background: var(--panel-muted); border: 1px solid var(--line); padding: 8px; border-radius: 5px; font-size: 11px; white-space: pre-wrap; }
.small { font-size: 12px; }
</style>

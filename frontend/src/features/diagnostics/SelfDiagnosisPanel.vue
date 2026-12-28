<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import StatePanel from '../../components/ui/StatePanel.vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import { fetchPolicy, fetchSelfCheck, updatePolicy } from './apiAdapter'
import { formatBytes, formatLocalDateTime } from './filterCodec'

const loading = ref(true)
const error = ref('')
const data = ref<Record<string, unknown> | null>(null)
const policy = ref<Record<string, unknown>>({})
const policyMsg = ref('')
const policyError = ref('')
const savingPolicy = ref(false)

function asRecord(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {}
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    data.value = await fetchSelfCheck()
    try { policy.value = { ...await fetchPolicy() } } catch { policy.value = {} }
  } catch (failure: unknown) {
    error.value = (failure as { message?: string })?.message || '自诊断信息加载失败'
  } finally {
    loading.value = false
  }
}

async function savePolicy() {
  savingPolicy.value = true
  policyError.value = ''
  policyMsg.value = ''
  try {
    const body: Record<string, unknown> = {}
    for (const key of ['audit_days', 'timeline_days', 'runtime_days', 'debug_days', 'export_ttl_days', 'export_max_concurrent', 'export_max_bytes', 'pseudonymize_ip']) {
      if (policy.value[key] !== undefined) body[key] = typeof policy.value[key] === 'string' && key !== 'pseudonymize_ip' ? Number(policy.value[key]) : policy.value[key]
    }
    const res = await updatePolicy(body)
    policy.value = { ...(asRecord(asRecord(res).policy)) || policy.value }
    policyMsg.value = '审计/保留策略已更新并写入 retention.policy_change 审计（缩短保留期按策略在下一次受控清理生效，不会立即删历史审计）。'
  } catch (failure: unknown) {
    policyError.value = (failure as { message?: string })?.message || '策略保存失败'
  } finally {
    savingPolicy.value = false
  }
}

const dataTimeUtc = computed(() => String(asRecord(data.value).time_utc || ''))

onMounted(() => { void load() })
</script>

<template>
  <section class="self-diag" aria-label="运维自诊断" data-testid="self-diagnosis-panel">
    <div class="head-bar">
      <h2>运维自诊断与保留策略</h2>
      <button type="button" :disabled="loading" @click="load">重新采集</button>
    </div>
    <StatePanel v-if="error" kind="error" title="自诊断模块不可用" :detail="error">
      <button type="button" @click="load">重试</button>
    </StatePanel>
    <p v-else-if="loading && !data" class="muted">正在采集系统自诊断状态…</p>

    <template v-if="data">
      <div class="v4-card status-overview">
        <StatusBadge :status="data.status === 'healthy' ? 'VERIFIED' : 'DEGRADED'" :label="data.status === 'healthy' ? '运行正常' : '存在降级告警'" />
        <span>日志模块可用：<strong :class="data.log_module_available === false ? 'bad-text' : ''">{{ data.log_module_available === false ? '否（可见告警）' : '是' }}</strong></span>
        <span>UTC 时间：{{ data.time_utc || '—' }} · 时钟偏差 {{ (asRecord(data.versions_and_time).clock_skew_ms ?? data.clock_skew_ms ?? '—') }} ms</span>
      </div>

      <div class="grid-two">
        <div class="v4-card">
          <h3>来源覆盖与索引延迟</h3>
          <pre class="json-box v4-mono">{{ JSON.stringify(data.sources || data.sources_coverage || {}, null, 2) }}</pre>
          <h3>上下文关联与 spool</h3>
          <pre class="json-box v4-mono">{{ JSON.stringify({ linkage: data.linkage || data.linkage_stats, spool: data.audit_spool || data.spool, index: data.index || data.runtime_index }, null, 2) }}</pre>
        </div>
        <div class="v4-card">
          <h3>导出积压、存储与版本</h3>
          <pre class="json-box v4-mono">{{ JSON.stringify({ exports: data.exports, storage: data.storage || data.disk, workers: data.workers || data.agents_and_workers, versions: data.versions || data.versions_and_time }, null, 2) }}</pre>
        </div>
      </div>
    </template>

    <div class="v4-card policy-card">
      <h3>审计与日志保留/配额策略（仅平台管理员可修改，修改写审计）</h3>
      <div class="policy-grid">
        <label>审计保留天数 <input v-model="policy.audit_days" type="number" min="30" max="3650" /></label>
        <label>时间线保留天数 <input v-model="policy.timeline_days" type="number" min="7" max="365" /></label>
        <label>运行日志保留天数 <input v-model="policy.runtime_days" type="number" min="1" max="90" /></label>
        <label>debug 日志保留天数 <input v-model="policy.debug_days" type="number" min="1" max="30" /></label>
        <label>导出包 TTL（天） <input v-model="policy.export_ttl_days" type="number" min="1" max="30" /></label>
        <label>最大并发导出 <input v-model="policy.export_max_concurrent" type="number" min="1" max="8" /></label>
      </div>
      <p class="muted small-note">当前单包字节上限约 {{ formatBytes(Number(policy.export_max_bytes || 0)) }}；签验锁定证据不受日志 GC 清理。</p>
      <button type="button" class="primary" :disabled="savingPolicy" data-testid="policy-save" @click="savePolicy">{{ savingPolicy ? '保存中…' : '保存策略' }}</button>
      <p v-if="policyMsg" class="ok-text" role="status">{{ policyMsg }}</p>
      <p v-if="policyError" class="inline-error" role="alert">{{ policyError }}</p>
    </div>
    <small class="muted">采集时间参考：{{ formatLocalDateTime(dataTimeUtc || null) }}</small>
  </section>
</template>

<style scoped>
.self-diag { display: grid; gap: 12px; }
.head-bar { display: flex; align-items: center; justify-content: space-between; }
.head-bar h2 { font-size: 17px; }
.status-overview { display: flex; flex-wrap: wrap; gap: 16px; align-items: center; font-size: 13px; }
.bad-text { color: var(--fail); }
.grid-two { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; }
.self-diag h3 { font-size: 13px; margin-bottom: 6px; }
.json-box { max-height: 240px; overflow: auto; margin: 0 0 10px; background: var(--panel-muted); border: 1px solid var(--line); border-radius: 5px; padding: 8px; font-size: 11.5px; white-space: pre-wrap; overflow-wrap: anywhere; }
.policy-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin-bottom: 8px; }
.small-note { font-size: 12px; margin-bottom: 8px; }
.ok-text { color: var(--pass); font-size: 12.5px; margin-top: 8px; }
</style>

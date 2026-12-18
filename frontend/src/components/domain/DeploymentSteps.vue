<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Clipboard, FileText } from '@lucide/vue'
import { api } from '../../api'
import { errorMessage } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ projectId: { type: Number, required: true }, run: { type: Object, required: true } })
const open = ref(null)
const log = ref(null)
const loading = ref(false)
const failure = ref('')
const feedback = ref('')
const logTitle = ref(null)
let request = null
let trigger = null

function close(returnFocus = false) {
  request?.abort()
  request = null
  open.value = null
  log.value = null
  loading.value = false
  failure.value = ''
  feedback.value = ''
  if (returnFocus) trigger?.focus()
  trigger = null
}

async function show(step, source = trigger) {
  close()
  trigger = source
  open.value = step
  loading.value = true
  const control = new AbortController()
  request = control
  await nextTick()
  logTitle.value?.focus()
  try {
    const result = await api.deploymentStepLog(props.projectId, props.run.id, step.id, control.signal)
    if (!control.signal.aborted) log.value = result
  } catch (error) {
    if (!control.signal.aborted) failure.value = errorMessage(error) || '无法读取步骤日志。'
  } finally {
    if (!control.signal.aborted) loading.value = false
  }
}

async function copyLog() {
  if (!log.value || !open.value) return
  try {
    await navigator.clipboard.writeText(`部署 #${props.run.id} · ${open.value.name}\n${log.value.text}`)
    feedback.value = '已复制脱敏日志。'
  } catch {
    feedback.value = '浏览器剪贴板不可用，可手动选取日志。'
  }
}

watch([() => props.projectId, () => props.run.id], () => close())
onBeforeUnmount(() => request?.abort())
</script>

<template>
  <section class="deployment-steps" aria-label="部署步骤与日志">
    <p v-if="run.result?.failed_step" class="inline-error" role="alert">
      <strong>失败步骤 {{ run.result.failed_step }}</strong><span v-if="errorMessage(run.result.error)"> · {{ errorMessage(run.result.error) }}</span>
    </p>
    <DataTable v-if="run.steps?.length" label="部署步骤">
      <thead><tr><th scope="col">步骤</th><th scope="col">状态</th><th scope="col">退出码</th><th scope="col">耗时</th><th scope="col">日志</th></tr></thead>
      <tbody><tr v-for="step in run.steps" :key="step.id">
        <th scope="row"><span class="muted">{{ step.seq }}.</span> {{ step.name }}<div v-if="step.run_as === 'root'" class="muted">Guest root</div></th>
        <td><StatusBadge :status="step.status" /></td><td>{{ step.exit_code ?? '—' }}
          <div v-if="step.expected_exit_code != null" class="muted">预期 {{ step.expected_exit_code }}</div>
        </td>
        <td>{{ step.duration_seconds == null ? '—' : `${step.duration_seconds.toFixed(2)} 秒` }}</td>
        <td><button v-if="step.has_log" type="button" class="text-button" :aria-label="'查看日志 ' + step.name"
          :aria-expanded="open?.id === step.id" @click="show(step, $event.currentTarget)"><FileText :size="15" aria-hidden="true" />查看日志</button>
          <span v-else class="muted">—</span></td>
      </tr></tbody>
    </DataTable>
    <StatePanel v-else :kind="['RUNNING', 'QUEUED'].includes(run.state) ? 'loading' : 'empty'" title="暂无已记录的部署步骤" />
    <section v-if="open" class="step-log" aria-label="步骤日志">
      <div class="section-heading">
        <h4 ref="logTitle" tabindex="-1">{{ open.name }} 的日志</h4>
        <div class="row">
          <button v-if="log" type="button" @click="copyLog"><Clipboard :size="15" aria-hidden="true" />复制脱敏日志</button>
          <button type="button" @click="close(true)">关闭日志</button>
        </div>
      </div>
      <StatePanel v-if="loading" kind="loading" title="正在读取步骤日志" />
      <StatePanel v-else-if="failure" kind="error" title="步骤日志无法读取" :detail="failure">
        <button v-if="open" type="button" @click="show(open)">重试</button>
      </StatePanel>
      <template v-else-if="log">
        <p v-if="log.truncated" class="muted">显示末尾 {{ log.shown_bytes }} 字节，原日志共 {{ log.total_bytes }} 字节。</p>
        <pre tabindex="0" aria-label="脱敏日志内容">{{ log.text }}</pre>
        <p v-if="feedback" role="status" class="muted">{{ feedback }}</p>
      </template>
    </section>
  </section>
</template>

<style scoped>
.deployment-steps { display: grid; gap: var(--space-3); min-width: 0; }
.step-log { border: 1px solid var(--line); border-radius: var(--r); overflow: hidden; }
.step-log .section-heading { padding: var(--space-3); }
.step-log h4 { margin: 0; }
.step-log pre { margin: 0; max-height: 24rem; overflow: auto; overscroll-behavior: contain; }
.step-log p { padding-inline: var(--space-3); }
</style>

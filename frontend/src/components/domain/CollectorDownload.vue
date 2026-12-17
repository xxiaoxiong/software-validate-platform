<script setup>
import { onBeforeUnmount, ref } from 'vue'
import { Download } from '@lucide/vue'
import { api, downloadCollector } from '../../api'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'

const props = defineProps({ projectId: { type: Number, required: true } })
const dialog = ref(null)
const rows = ref([])
const loading = ref(false)
const downloading = ref('')
const error = ref('')
const notice = ref('')
let controller

async function load() {
  const request = controller
  loading.value = true
  error.value = ''
  try {
    rows.value = await api.collectors(props.projectId, request.signal)
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure.message
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}

function close() {
  controller?.abort()
}

function open() {
  close()
  controller = new AbortController()
  rows.value = []
  notice.value = ''
  downloading.value = ''
  dialog.value.showModal()
  load()
}

async function save(collector) {
  const request = controller
  downloading.value = collector.architecture
  error.value = ''
  notice.value = ''
  try {
    await downloadCollector(props.projectId, collector, request.signal)
    if (!request.signal.aborted) notice.value = `${collector.architecture} SHA-256 已核对，已交给浏览器保存。`
  } catch (failure) {
    if (!request.signal.aborted) error.value = failure.message
  } finally {
    if (!request.signal.aborted) downloading.value = ''
  }
}

onBeforeUnmount(close)
</script>

<template>
  <button type="button" @click="open"><Download :size="15" aria-hidden="true" />下载采集器</button>
  <dialog ref="dialog" class="confirm-dialog collector-dialog" aria-labelledby="collector-title" @close="close">
    <div class="dialog-form">
      <h2 id="collector-title">Linux 离线采集器</h2>
      <StatePanel v-if="loading" kind="loading" title="正在核对发行文件" />
      <StatePanel v-if="error" kind="error" title="采集器读取失败" :detail="error"><button type="button" @click="load">刷新文件</button></StatePanel>
      <DataTable v-if="rows.length" label="已发布的采集器">
        <thead><tr><th scope="col">架构</th><th scope="col">版本</th><th scope="col">SHA-256</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.architecture">
          <th scope="row">{{ row.architecture }}</th><td>{{ row.version || '—' }}</td>
          <td><code v-if="row.sha256" class="collector-digest">{{ row.sha256 }}</code><span v-else>—</span></td>
          <td><button v-if="row.available" type="button" :disabled="!!downloading" @click="save(row)"
            :aria-label="`下载 ${row.architecture} 采集器`">{{ downloading === row.architecture ? '正在核对' : '下载' }}</button>
            <span v-else class="muted">当前发行包不可用</span></td>
        </tr></tbody>
      </DataTable>
      <p v-if="notice" class="muted" role="status">{{ notice }}</p>
      <details>
        <summary>离线采集命令</summary>
        <p class="muted">在获授权的客户 Linux 主机以普通用户运行。以下命令以 AMD64 为例，先查看脱敏预览，再导出报告并在本页导入。</p>
        <pre>chmod u+x ./vvp-collector-linux-amd64
./vvp-collector-linux-amd64 --offline --preview
./vvp-collector-linux-amd64 --offline --alias customer-node --output environment-report.json</pre>
      </details>
      <div class="dialog-actions"><button type="button" autofocus @click="dialog.close()">关闭</button></div>
    </div>
  </dialog>
</template>

<style scoped>
.collector-dialog { width: min(760px, calc(100vw - 32px)); }
.collector-digest { white-space: normal; overflow-wrap: anywhere; }
</style>

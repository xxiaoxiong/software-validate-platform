<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '../../api'
import { formatTime } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ projectId: Number })
const emit = defineEmits(['open-run'])
const data = ref(null)
const filters = reactive({ os_id: '', arch: '', backend: '', version_id: '' })
const pages = reactive({ snapshot_page: 1, asset_page: 1 })
const loading = ref(false)
const error = ref('')
const selection = ref(null)
const dialog = ref(null)
let request = 0

const cells = computed(() => {
  const grouped = new Map()
  for (const entry of data.value?.entries || []) {
    const key = `${entry.snapshot_id}:${entry.artifact_id}`
    if (!grouped.has(key)) grouped.set(key, [])
    grouped.get(key).push(entry)
  }
  return grouped
})

const history = (snapshot, asset) => cells.value.get(`${snapshot.id}:${asset.id}`) || []
const latest = (snapshot, asset) => history(snapshot, asset)[0]

async function load(reset = false) {
  if (reset) Object.assign(pages, { snapshot_page: 1, asset_page: 1 })
  const reading = ++request
  loading.value = true
  error.value = ''
  try {
    const result = await api.compatibilityGrid(props.projectId, { ...filters, ...pages })
    if (reading === request) data.value = result
  } catch (failure) {
    if (reading === request) error.value = failure.message
  } finally {
    if (reading === request) loading.value = false
  }
}

function move(key, offset) {
  pages[key] += offset
  load()
}

function inspect(snapshot, asset) {
  selection.value = { snapshot, asset, entries: history(snapshot, asset) }
  dialog.value.showModal()
}

function openRun(run) {
  dialog.value.close()
  emit('open-run', { id: run.compatibility_run_id })
}

defineExpose({ load })
onMounted(() => load())
</script>

<template>
  <section class="surface" aria-labelledby="matrix-grid-title">
    <header class="section-heading">
      <div><h2 id="matrix-grid-title">环境与制品</h2><p>每个单元格显示同一快照与制品最近一次匹配的验证记录。</p></div>
    </header>
    <div v-if="data" class="toolbar">
      <label>目标系统
        <select v-model="filters.os_id" @change="load(true)"><option value="">全部系统</option>
          <option v-for="value in data.filters.os" :key="value">{{ value }}</option>
        </select>
      </label>
      <label>目标架构
        <select v-model="filters.arch" @change="load(true)"><option value="">全部架构</option>
          <option v-for="value in data.filters.arch" :key="value">{{ value }}</option>
        </select>
      </label>
      <label>复现后端
        <select v-model="filters.backend" @change="load(true)"><option value="">全部后端</option><option value="kvm">KVM</option><option value="tcg">TCG</option></select>
      </label>
      <label>产品版本
        <select v-model="filters.version_id" @change="load(true)"><option value="">全部版本</option>
          <option v-for="item in data.filters.versions" :key="item.id" :value="item.id">{{ item.product }} · {{ item.version }}</option>
        </select>
      </label>
    </div>
    <StatePanel v-if="error" kind="error" title="无法读取兼容性矩阵" :detail="error"><button @click="load()">重试</button></StatePanel>
    <StatePanel v-else-if="loading" kind="loading" title="正在读取验证记录" />
    <StatePanel v-else-if="!data?.snapshots.length || !data?.assets.length" title="没有匹配的环境或制品" detail="导入客户环境快照并为产品版本上传制品，或调整筛选。" />
    <DataTable v-else label="环境与制品兼容性矩阵" class="matrix-grid">
      <thead><tr><th scope="col">客户环境</th>
        <th v-for="asset in data.assets" :key="asset.id" scope="col">
          <span>{{ asset.product }} · {{ asset.version }}</span><small class="muted" :title="asset.sha256">{{ asset.name }}</small>
        </th></tr></thead>
      <tbody><tr v-for="snapshot in data.snapshots" :key="snapshot.id">
        <th scope="row"><RouterLink :to="{ name: 'environment-detail', params: { projectId, snapshotId: snapshot.id } }">{{ snapshot.anonymous_host_alias || '快照 #' + snapshot.id }}</RouterLink>
          <small class="muted">#{{ snapshot.id }} · {{ snapshot.os || '系统未知' }} · {{ snapshot.arch || '架构未知' }}</small>
        </th>
        <td v-for="asset in data.assets" :key="asset.id">
          <button type="button" class="matrix-cell" :data-recorded="Boolean(latest(snapshot, asset))" :aria-label="'查看快照 ' + snapshot.id + ' 与制品 ' + asset.id + ' 的证据'" @click="inspect(snapshot, asset)">
            <StatusBadge :status="latest(snapshot, asset)?.verdict || 'UNVERIFIED'" />
            <small v-if="latest(snapshot, asset)" class="muted">预检 {{ latest(snapshot, asset).conclusion }} · #{{ latest(snapshot, asset).compatibility_run_id }}</small>
          </button>
        </td>
      </tr></tbody>
    </DataTable>
    <div v-if="data && !error" class="pagination matrix-pagination">
      <nav v-if="data.snapshot_total > data.snapshot_size" class="row" aria-label="环境分页">
        <span>环境 {{ pages.snapshot_page }} / {{ Math.ceil(data.snapshot_total / data.snapshot_size) }}</span>
        <button :disabled="loading || pages.snapshot_page === 1" @click="move('snapshot_page', -1)">上页环境</button>
        <button :disabled="loading || pages.snapshot_page * data.snapshot_size >= data.snapshot_total" @click="move('snapshot_page', 1)">下页环境</button>
      </nav>
      <nav v-if="data.asset_total > data.asset_size" class="row" aria-label="制品分页">
        <span>制品 {{ pages.asset_page }} / {{ Math.ceil(data.asset_total / data.asset_size) }}</span>
        <button :disabled="loading || pages.asset_page === 1" @click="move('asset_page', -1)">上页制品</button>
        <button :disabled="loading || pages.asset_page * data.asset_size >= data.asset_total" @click="move('asset_page', 1)">下页制品</button>
      </nav>
    </div>
  </section>

  <dialog ref="dialog" class="confirm-dialog recipe-dialog" aria-labelledby="matrix-dialog-title">
    <div v-if="selection" class="dialog-form">
      <h2 id="matrix-dialog-title">单元格证据</h2>
      <p>快照 #{{ selection.snapshot.id }} · {{ selection.asset.product }} {{ selection.asset.version }} · {{ selection.asset.name }}</p>
      <StatePanel v-if="!selection.entries.length" title="尚未验证" detail="当前组合与筛选条件下没有实际运行记录。" />
      <article v-for="entry in selection.entries" :key="entry.compatibility_run_id" class="matrix-evidence">
        <div class="row"><strong>运行 #{{ entry.compatibility_run_id }}</strong><time class="muted" :datetime="entry.created_at">{{ formatTime(entry.created_at) }}</time></div>
        <dl><div><dt>兼容性预检</dt><dd><StatusBadge :status="entry.conclusion" /></dd></div>
          <div><dt>环境复现</dt><dd><StatusBadge :status="entry.reproduction || 'UNVERIFIED'" /></dd></div>
          <div><dt>部署执行</dt><dd><StatusBadge :status="entry.deployment_state || 'UNVERIFIED'" /></dd></div>
          <div><dt>人工验收</dt><dd>{{ entry.signed ? '已签验' : '尚无签验' }}</dd></div>
          <div><dt>报告结论</dt><dd><StatusBadge :status="entry.verdict" /></dd></div></dl>
        <div class="row">
          <button type="button" @click="openRun(entry)">打开预检证据</button>
          <RouterLink v-if="entry.deployment_id" :to="{ name: 'deployments', params: { projectId }, query: { run: entry.deployment_id } }">部署 #{{ entry.deployment_id }}</RouterLink>
          <RouterLink v-if="entry.report_id" :to="{ name: 'reports', params: { projectId }, query: { report: entry.report_id } }">报告 #{{ entry.report_id }}</RouterLink>
        </div>
      </article>
      <div class="dialog-actions"><button type="button" @click="dialog.close()">关闭</button></div>
    </div>
  </dialog>
</template>

<style scoped>
.matrix-grid :deep(table) { min-width: 660px; table-layout: fixed; }
.matrix-grid th:first-child { width: 160px; }
.matrix-grid small { display: block; margin-top: 3px; }
.matrix-cell { width: 100%; min-height: 56px; display: grid; justify-items: start; text-align: left; }
.matrix-cell[data-recorded=false] { border-color: var(--line); background: var(--panel-muted); }
.matrix-cell[data-recorded=false]:hover { background: var(--panel-hover); }
.matrix-evidence { border: 1px solid var(--line); border-radius: var(--r-sm); padding: var(--space-3); overflow-wrap: anywhere; }
.matrix-evidence dl { display: flex; flex-wrap: wrap; gap: var(--space-4); }
.matrix-evidence dt { color: var(--muted); font-size: 12px; }
.matrix-evidence dd { margin: 4px 0 0; }
.matrix-pagination:empty { display: none; }
</style>

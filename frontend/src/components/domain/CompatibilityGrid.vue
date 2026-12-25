<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '../../api'
import { formatTime } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'
import StatusBadge from '../ui/StatusBadge.vue'
import Pagination from '../ui/Pagination.vue'

const props = defineProps({ projectId: Number })
const emit = defineEmits(['open-run'])
const data = ref(null)
const filters = reactive({ os_id: '', arch: '', backend: '', version_id: '', only_recorded: false })
const pages = reactive({ snapshot_page: 1, asset_page: 1, snapshot_size: 8, asset_size: 6 })
const snapshotSizes = [4, 8, 16, 32]
const assetSizes = [4, 6, 8, 12]
const loading = ref(true)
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
    if (reading !== request) return
    const maxSnapPage = Math.max(1, Math.ceil(result.snapshot_total / result.snapshot_size))
    const maxAssetPage = Math.max(1, Math.ceil(result.asset_total / result.asset_size))
    if (pages.snapshot_page > maxSnapPage || pages.asset_page > maxAssetPage) {
      pages.snapshot_page = Math.min(pages.snapshot_page, maxSnapPage)
      pages.asset_page = Math.min(pages.asset_page, maxAssetPage)
      loading.value = false
      return load()
    }
    data.value = result
  } catch (failure) {
    if (reading === request) error.value = failure.message
  } finally {
    if (reading === request) loading.value = false
  }
}

function changeSnapshotSize(size) {
  pages.snapshot_size = size
  pages.snapshot_page = 1
  return load()
}

function changeAssetSize(size) {
  pages.asset_size = size
  pages.asset_page = 1
  return load()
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
      <div><h2 id="matrix-grid-title">环境与制品</h2><p>每个单元格显示同一快照与制品最近一次匹配的验证记录，有验证记录的环境与制品优先展示。</p></div>
    </header>
    <div v-if="data" class="toolbar matrix-toolbar">
      <div class="matrix-filter">
        <label for="matrix-os">目标系统</label>
        <select id="matrix-os" v-model="filters.os_id" @change="load(true)"><option value="">全部系统</option>
          <option v-for="value in data.filters.os" :key="value">{{ value }}</option>
        </select>
      </div>
      <div class="matrix-filter">
        <label for="matrix-arch">目标架构</label>
        <select id="matrix-arch" v-model="filters.arch" @change="load(true)"><option value="">全部架构</option>
          <option v-for="value in data.filters.arch" :key="value">{{ value }}</option>
        </select>
      </div>
      <div class="matrix-filter">
        <label for="matrix-backend">复现后端</label>
        <select id="matrix-backend" v-model="filters.backend" @change="load(true)"><option value="">全部后端</option><option value="kvm">KVM</option><option value="tcg">TCG</option></select>
      </div>
      <div class="matrix-filter">
        <label for="matrix-version">产品版本</label>
        <select id="matrix-version" v-model="filters.version_id" @change="load(true)"><option value="">全部版本</option>
          <option v-for="item in data.filters.versions" :key="item.id" :value="item.id">{{ item.product }} · {{ item.version }}</option>
        </select>
      </div>
      <label class="matrix-recorded-toggle"><input type="checkbox" v-model="filters.only_recorded" @change="load(true)" />仅看有验证记录</label>
    </div>
    <p v-if="error && data" class="inline-error matrix-inline-error" role="alert">刷新矩阵失败：{{ error }}</p>
    <StatePanel v-if="!data && loading" kind="loading" title="正在读取验证记录" />
    <StatePanel v-else-if="!data && error" kind="error" title="无法读取兼容性矩阵" :detail="error"><button type="button" @click="load()">重试</button></StatePanel>
    <StatePanel v-else-if="data && (!data.snapshots.length || !data.assets.length)" title="没有匹配的环境或制品" detail="调整筛选条件，或取消“仅看有验证记录”查看全部环境与制品。" />
    <DataTable
      v-else-if="data"
      label="环境与制品兼容性矩阵"
      class="matrix-grid"
      :aria-busy="loading"
      :style="{ minWidth: `${160 + data.assets.length * 165}px` }"
    >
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
            <small v-if="latest(snapshot, asset)" class="muted" :title="`预检 ${latest(snapshot, asset).conclusion} · #${latest(snapshot, asset).compatibility_run_id}`">预检 {{ latest(snapshot, asset).conclusion }} · #{{ latest(snapshot, asset).compatibility_run_id }}</small>
          </button>
        </td>
      </tr></tbody>
    </DataTable>
    <div v-if="data && (data.snapshot_total > 0 || data.asset_total > 0)" class="matrix-pagination">
      <Pagination
        v-if="data.snapshot_total > 0"
        label="环境行分页"
        title="环境行（纵向）"
        :total="data.snapshot_total"
        :page="pages.snapshot_page"
        :page-size="pages.snapshot_size"
        :page-sizes="snapshotSizes"
        unit="个环境"
        :disabled="loading"
        @update:page="next => { pages.snapshot_page = next; load() }"
        @update:page-size="changeSnapshotSize"
      />
      <Pagination
        v-if="data.asset_total > 0"
        label="制品列分页"
        title="制品列（横向）"
        :total="data.asset_total"
        :page="pages.asset_page"
        :page-size="pages.asset_size"
        :page-sizes="assetSizes"
        unit="个制品"
        :disabled="loading"
        @update:page="next => { pages.asset_page = next; load() }"
        @update:page-size="changeAssetSize"
      />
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
          <RouterLink v-if="entry.deployment_id" :to="{ name: 'deployment-detail', params: { projectId, runId: entry.deployment_id } }">部署 #{{ entry.deployment_id }}</RouterLink>
          <RouterLink v-if="entry.report_id" :to="{ name: 'reports', params: { projectId }, query: { report: entry.report_id } }">报告 #{{ entry.report_id }}</RouterLink>
        </div>
      </article>
      <div class="dialog-actions"><button type="button" @click="dialog.close()">关闭</button></div>
    </div>
  </dialog>
</template>

<style scoped>
.matrix-toolbar { gap: 8px 14px; flex-wrap: wrap; }
.matrix-filter { display: flex; align-items: center; gap: 6px; min-width: 0; }
.matrix-filter label { font-size: 12px; font-weight: 550; color: var(--muted); white-space: nowrap; }
.matrix-filter select { max-width: 11rem; min-height: 34px; }
#matrix-version { width: 13rem; max-width: 15rem; }
.matrix-recorded-toggle { display: inline-flex; align-items: center; gap: 6px; margin-inline-start: auto; font-size: 12px; font-weight: 550; white-space: nowrap; cursor: pointer; }
.matrix-recorded-toggle input { margin: 0; }
.matrix-inline-error { margin: 8px 12px 0; flex: none; }
.matrix-grid :deep(table) { table-layout: fixed; width: 100%; }
.matrix-grid th:first-child { width: 175px; }
.matrix-grid small { display: block; margin-top: 3px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.matrix-grid th[scope="col"] { overflow: hidden; }
.matrix-grid th[scope="col"] > span { display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.matrix-cell { width: 100%; min-height: 54px; display: grid; justify-items: start; align-content: center; gap: 3px; text-align: left; padding: 6px 8px; }
.matrix-cell small { margin-top: 0; max-width: 100%; }
.matrix-cell[data-recorded=false] { border-color: var(--line); background: var(--panel-muted); }
.matrix-cell[data-recorded=false]:hover { background: var(--panel-hover); }
.matrix-evidence { border: 1px solid var(--line); border-radius: var(--r-sm); padding: var(--space-3); overflow-wrap: anywhere; }
.matrix-evidence dl { display: flex; flex-wrap: wrap; gap: var(--space-4); }
.matrix-evidence dt { color: var(--muted); font-size: 12px; }
.matrix-evidence dd { margin: 4px 0 0; }
.matrix-pagination { flex: none; display: grid; gap: 0; border-top: 1px solid var(--line); background: var(--panel); }
.matrix-pagination :deep(.pagination-bar) { border-top: 0; padding-block: 6px; margin-top: 0; }
.matrix-pagination :deep(.pagination-bar + .pagination-bar) { border-top: 1px solid var(--line); }
</style>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { ArrowLeft, Download, RefreshCw } from '@lucide/vue'
import { RouterLink, useRoute } from 'vue-router'
import { api, downloadReport } from '../api'
import { formatTime } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number })
const route = useRoute()
const selection = computed(() => Number(route.query.report) || null)
const rows = ref([])
const total = ref(0)
const page = ref(1)
const current = ref(null)
const error = ref('')
const busy = ref(false)
const downloading = ref(false)
let requestNumber = 0

async function load() {
  const request = ++requestNumber
  const id = selection.value
  error.value = ''
  busy.value = true
  current.value = null
  try {
    if (id) {
      const result = await api.report(props.projectId, id)
      if (request === requestNumber) current.value = result
    } else {
      const data = await api.reports(props.projectId, page.value)
      if (request !== requestNumber) return
      rows.value = data.items
      total.value = data.total
    }
  } catch (failure) {
    if (request === requestNumber && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (request === requestNumber) busy.value = false
  }
}

async function download() {
  if (!current.value || downloading.value) return
  downloading.value = true
  error.value = ''
  try {
    await downloadReport(props.projectId, current.value.id, current.value.version)
  } catch (failure) {
    error.value = failure.message
  } finally {
    downloading.value = false
  }
}

function go(next) {
  page.value = next
  load()
}

onMounted(load)
watch(selection, load)
</script>

<template>
  <div>
    <PageHeader :title="selection ? '报告 #' + selection : '报告与验收'"
      :description="selection ? current?.title : '查看已归档报告的结论、版本及生成时间。'">
      <template #actions>
        <RouterLink v-if="selection" class="button" :to="{ name: 'reports', params: { projectId } }"><ArrowLeft :size="16" />返回报告</RouterLink>
        <button v-if="current" class="primary" type="button" :disabled="downloading" @click="download"><Download :size="16" />{{ downloading ? '正在校验归档…' : '下载 HTML' }}</button>
        <button v-else type="button" :disabled="busy" @click="load"><RefreshCw :size="15" />刷新</button>
      </template>
    </PageHeader>
    <StatePanel v-if="error" kind="error" title="操作未完成" :detail="error"><button @click="load">重试</button></StatePanel>
    <StatePanel v-if="busy" kind="loading" title="正在读取报告" />
    <template v-if="current">
      <section class="surface job-summary" aria-label="归档信息">
        <div><span class="muted">最终结论</span><StatusBadge :status="current.verdict" /></div>
        <div><span class="muted">版本</span><strong>v{{ current.version }}</strong></div>
        <div><span class="muted">生成时间</span><time :datetime="current.created_at">{{ formatTime(current.created_at) }}</time></div>
        <div><span class="muted">SHA-256</span><code>{{ current.sha256 || '—' }}</code></div>
      </section>
      <section class="surface">
        <header class="section-heading"><div><h2>归档内容</h2><p>{{ current.content?.verdict_reason }}</p></div></header>
        <DataTable v-if="current.content?.conclusions?.length" label="各阶段验证结论">
          <thead><tr><th scope="col">验证阶段</th><th scope="col">结论</th><th scope="col">依据</th></tr></thead>
          <tbody><tr v-for="row in current.content.conclusions" :key="row.stage">
            <td>{{ row.stage }}</td><td><StatusBadge :status="row.result" /></td><td>{{ row.note }}</td>
          </tr></tbody>
        </DataTable>
        <StatePanel v-else title="未读取到归档内容" detail="可以尝试下载已归档 HTML。" />
      </section>
      <section v-if="current.content?.reproduction?.differences?.length" class="surface">
        <header class="section-heading"><h2>复现差异</h2></header>
        <DataTable label="报告复现差异">
          <thead><tr><th scope="col">事实</th><th scope="col">目标环境</th><th scope="col">Guest 实测</th><th scope="col">结论</th></tr></thead>
          <tbody><tr v-for="(row, index) in current.content.reproduction.differences" :key="index">
            <td><code>{{ row.fact_key }}</code></td><td>{{ row.target ?? '未知' }}</td><td>{{ row.guest ?? '未知' }}</td><td><StatusBadge :status="row.status" /></td>
          </tr></tbody>
        </DataTable>
      </section>
      <section v-if="current.content?.limitations?.length" class="surface">
        <header class="section-heading"><h2>未验证范围</h2></header>
        <ul class="evidence-list"><li v-for="(item, index) in current.content.limitations" :key="index">{{ item }}</li></ul>
      </section>
    </template>
    <section v-else-if="!selection && rows.length" class="surface">
      <DataTable label="报告列表">
        <thead><tr><th scope="col">报告</th><th scope="col">最终结论</th><th scope="col">版本</th><th scope="col">生成时间</th></tr></thead>
        <tbody><tr v-for="row in rows" :key="row.id">
          <td><RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: row.id } }">{{ row.title || '报告 #' + row.id }}</RouterLink></td>
          <td><StatusBadge :status="row.verdict" /></td><td>v{{ row.version }}</td><td><time :datetime="row.created_at">{{ formatTime(row.created_at) }}</time></td>
        </tr></tbody>
      </DataTable>
      <footer class="pagination">
        <span>共 {{ total }} 条 · 第 {{ page }} 页</span>
        <button :disabled="page === 1 || busy" @click="go(page - 1)">上一页</button>
        <button :disabled="page * 20 >= total || busy" @click="go(page + 1)">下一页</button>
      </footer>
    </section>
    <StatePanel v-else-if="!selection && !busy && !error" title="暂无归档报告" detail="完成验证后，可在验收与报告阶段生成首份报告。">
      <RouterLink class="button" :to="{ name: 'wizard', params: { projectId } }">进入验证任务</RouterLink>
    </StatePanel>
  </div>
</template>

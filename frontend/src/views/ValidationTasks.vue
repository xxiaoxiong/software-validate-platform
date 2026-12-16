<script setup>
import { computed, onMounted, ref } from 'vue'
import { Plus, RefreshCw } from '@lucide/vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { formatTime } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, projectRole: String, user: Object })
const route = useRoute()
const router = useRouter()
const allowed = role => ['delivery', 'engineer', 'admin'].includes(role)
const editable = computed(() => allowed(props.projectRole) && allowed(props.user?.role))
const dialog = ref(null)
const title = ref('')
const error = ref('')
const formError = ref('')
const loading = ref(false)
const creating = ref(false)
const page = ref(1)
const q = ref('')
const data = ref({ items: [], total: 0 })
let requestKey
let queryNumber = 0

async function load(next = page.value) {
  const request = ++queryNumber
  page.value = next
  loading.value = true
  error.value = ''
  try {
    const result = await api.validationTasks(props.projectId, { page: next, q: q.value })
    if (request === queryNumber) data.value = result
  } catch (failure) {
    if (request === queryNumber && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (request === queryNumber) loading.value = false
  }
}

function open() {
  if (!editable.value) return
  title.value = ''
  formError.value = ''
  requestKey = crypto.randomUUID?.() || Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('')
  dialog.value?.showModal()
}

async function create() {
  if (creating.value || !title.value.trim()) return
  creating.value = true
  formError.value = ''
  try {
    const task = await api.createValidationTask(props.projectId, { title: title.value, request_key: requestKey })
    dialog.value.close()
    await router.push({ name: 'validation-task', params: { projectId: props.projectId, taskId: task.id },
      query: route.query.snapshot ? { snapshot: route.query.snapshot } : {} })
  } catch (failure) {
    formError.value = failure.message
  } finally {
    creating.value = false
  }
}

function summary(item) {
  const attempt = item.current_attempt
  if (!attempt) return { name: '等待选择资产', status: 'UNVERIFIED' }
  if (attempt.report_id) return { name: '已归档报告', status: attempt.report_verdict }
  if (attempt.deployment_state) return { name: '部署与检查', status: attempt.deployment_state }
  if (attempt.sandbox_state) return { name: '分析与复现', status: attempt.reproduction || 'UNVERIFIED' }
  if (attempt.precheck) return { name: '静态预检', status: attempt.precheck }
  return { name: '已固定资产', status: 'UNVERIFIED' }
}

onMounted(() => {
  load()
  if ((route.query.snapshot || route.query.new === '1') && editable.value) open()
})
</script>

<template>
  <div>
    <PageHeader title="验证任务" description="管理验证任务及历史尝试。绑定的资产、虚机任务和报告可在重新登录后恢复。">
      <template #actions><button type="button" :disabled="loading" @click="load()"><RefreshCw :size="15" />刷新</button>
        <button v-if="editable" type="button" class="primary" @click="open"><Plus :size="15" />新建验证任务</button>
      </template>
    </PageHeader>
    <section class="surface">
      <form class="toolbar" @submit.prevent="load(1)">
        <label for="validation-search">查找任务</label><input id="validation-search" v-model.trim="q" placeholder="按任务名称搜索" />
        <button>搜索</button>
      </form>
      <StatePanel v-if="error" kind="error" title="无法读取验证任务" :detail="error"><button @click="load()">重试</button></StatePanel>
      <DataTable v-else-if="data.items.length" label="验证任务列表">
        <thead><tr><th scope="col">验证任务</th><th scope="col">环境与产品</th><th scope="col">阶段</th><th scope="col">当前结论</th><th scope="col">创建时间</th></tr></thead>
        <tbody><tr v-for="item in data.items" :key="item.id">
          <td><RouterLink :to="{ name: 'validation-task', params: { projectId, taskId: item.id } }">{{ item.title }} <code>#{{ item.id }}</code></RouterLink></td>
          <td v-if="item.current_attempt">{{ item.current_attempt.binding.snapshot_alias }} · {{ item.current_attempt.binding.product_name }} {{ item.current_attempt.binding.version_name }}</td><td v-else>未绑定</td>
          <td>{{ summary(item).name }}</td><td><StatusBadge :status="summary(item).status" /></td><td><time :datetime="item.created_at">{{ formatTime(item.created_at) }}</time></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else-if="loading" kind="loading" title="正在载入验证任务" />
      <StatePanel v-else title="暂无匹配任务" detail="新建任务并固定客户快照和软件资产后，即可开始验证。" />
      <footer v-if="data.total > data.page_size" class="pagination"><span>共 {{ data.total }} 条 · 第 {{ page }} 页</span>
        <button :disabled="page === 1 || loading" @click="load(page - 1)">上一页</button>
        <button :disabled="page * data.page_size >= data.total || loading" @click="load(page + 1)">下一页</button>
      </footer>
    </section>

    <dialog ref="dialog" class="confirm-dialog" aria-labelledby="validation-dialog-title">
      <form class="dialog-form" @submit.prevent="create">
        <h2 id="validation-dialog-title">新建验证任务</h2>
        <p v-if="route.query.snapshot" class="muted">将带入快照 #{{ route.query.snapshot }}，请在准备阶段核对。</p>
        <label for="validation-title">任务名称</label><input id="validation-title" v-model.trim="title" maxlength="160" required autofocus />
        <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p>
        <div class="dialog-actions"><button type="button" :disabled="creating" @click="dialog.close()">取消</button>
          <button class="primary" :disabled="creating || !title">创建并准备资产</button></div>
      </form>
    </dialog>
  </div>
</template>

<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import StatusBadge from '../components/ui/StatusBadge.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import { api } from '../api'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const mayManage = computed(() => ['admin', 'engineer'].includes(props.user?.role) && ['admin', 'engineer'].includes(props.projectRole))
const search = ref('')
const createForm = ref(null)
const creating = ref(false)
const lastJob = ref(null)
const rows = ref([])
const templates = ref([])
const plans = ref([])
const form = ref({ name: '', template_id: null, plan_id: '' })
const error = ref('')
const message = ref('')
const shown = computed(() => {
  const query = search.value.trim().toLowerCase()
  return rows.value.filter(row => !query || [row.name, row.id, row.backend, row.state].some(value => String(value).toLowerCase().includes(query)))
})

async function load() {
  error.value = ''
  try {
    const data = await api.sandboxes(props.projectId)
    rows.value = data.items || data
    templates.value = await api.templates(props.projectId)
    const planPage = await api.plans(props.projectId)
    plans.value = Array.isArray(planPage) ? planPage : planPage.items
    if (!form.value.template_id && templates.value.length) form.value.template_id = templates.value[0].id
  } catch (e) {
    error.value = e.message
  }
}

async function create() {
  if (creating.value || !form.value.template_id) return
  error.value = ''
  message.value = ''
  creating.value = true
  try {
    const body = { name: form.value.name || ('web-' + Date.now()), template_id: form.value.template_id, ttl_hours: 2 }
    if (form.value.plan_id) body.plan_id = Number(form.value.plan_id)
    const data = await api.createSandbox(props.projectId, body)
    lastJob.value = data.job_id
    message.value = '沙箱 #' + data.sandbox.id + ' 创建任务已提交。'
    createForm.value.close()
    await load()
  } catch (failure) {
    error.value = failure.message
  } finally {
    creating.value = false
  }
}

onMounted(load)
</script>

<template>
  <div>
    <PageHeader title="沙箱与终端" description="管理验证虚拟机，进入独立沙箱工作区查看终端与预览。">
      <template #actions>
        <button @click="load">刷新</button>
        <button v-if="mayManage" class="primary" @click="createForm.showModal()">创建沙箱</button>
      </template>
    </PageHeader>
    <StatePanel v-if="error" kind="error" title="沙箱请求未完成" :detail="error" />
    <div v-if="message" class="operation-summary" role="status">
      <span>{{ message }}</span>
      <RouterLink v-if="lastJob" :to="{ name: 'jobs', params: { projectId, jobId: lastJob } }">查看任务 #{{ lastJob }}</RouterLink>
    </div>
    <section class="surface">
      <div class="toolbar"><label for="sandbox-search">查找沙箱</label><input id="sandbox-search" v-model="search" placeholder="名称、ID、后端或状态" /></div>
      <DataTable v-if="shown.length" label="沙箱列表">
        <thead><tr><th scope="col">名称</th><th scope="col">运行态</th><th scope="col">复现态</th><th scope="col">后端</th><th scope="col">关联计划</th><th scope="col">有效期</th></tr></thead>
        <tbody><tr v-for="row in shown" :key="row.id">
          <td><RouterLink :to="{ name: 'sandbox-detail', params: { projectId, sandboxId: row.id } }">{{ row.name }} <code>#{{ row.id }}</code></RouterLink></td>
          <td><StatusBadge :status="row.state" /></td><td><StatusBadge :status="row.repro_status" /></td>
          <td><code>{{ row.backend }}</code></td><td>{{ row.plan_id ? '#' + row.plan_id : '—' }}</td><td><time :datetime="row.expires_at">{{ row.expires_at ? new Date(row.expires_at).toLocaleString('zh-CN') : '—' }}</time></td>
        </tr></tbody>
      </DataTable>
      <StatePanel v-else title="暂无匹配沙箱" detail="创建任务完成后，可进入沙箱详情。" />
    </section>
    <dialog v-if="mayManage" ref="createForm" class="confirm-dialog" aria-labelledby="sandbox-create-title">
      <form class="dialog-form" @submit.prevent="create">
        <h2 id="sandbox-create-title">创建沙箱</h2>
        <label for="sandbox-name">名称（可选）</label>
        <input id="sandbox-name" v-model.trim="form.name" maxlength="160" autofocus />
        <label for="sandbox-template">环境模板</label>
        <select id="sandbox-template" v-model="form.template_id" required>
          <option :value="null" disabled>选择模板</option>
          <option v-for="item in templates" :key="item.id" :value="item.id">{{ item.name }} · {{ item.backend }} · {{ item.vcpu }}c / {{ item.memory_mb }} MiB</option>
        </select>
        <label for="sandbox-plan">复现计划</label>
        <select id="sandbox-plan" v-model="form.plan_id">
          <option value="">不绑定计划，仅用于诊断</option>
          <option v-for="item in plans.filter(p => p.state === 'CONFIRMED')" :key="item.id" :value="item.id">已确认计划 #{{ item.id }}</option>
        </select>
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions"><button type="button" @click="createForm.close()">取消</button><button class="primary" :disabled="creating || !form.template_id">创建沙箱</button></div>
      </form>
    </dialog>
  </div>
</template>

<script setup>
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { Plus, Trash2 } from '@lucide/vue'
import { api } from '../../api'
import StatePanel from '../ui/StatePanel.vue'
import DataTable from '../ui/DataTable.vue'

const props = defineProps({ projectId: Number, versionId: Number, editable: Boolean })
const groups = ref([])
const opened = ref(null)
const draft = ref([])
const dialog = ref(null)
const loading = ref(false)
const saving = ref(false)
const error = ref('')
let loadNumber = 0

async function load() {
  const attempt = ++loadNumber
  opened.value = null
  groups.value = []
  error.value = ''
  if (!props.versionId) return
  loading.value = true
  try {
    const result = await api.checklists(props.projectId, props.versionId)
    if (attempt !== loadNumber) return
    groups.value = result
    opened.value = result[0] || null
  } catch (failure) {
    if (attempt === loadNumber && failure.name !== 'AbortError') error.value = failure.message
  } finally {
    if (attempt === loadNumber) loading.value = false
  }
}
function add() {
  draft.value.push({ id: '', title: '', procedure: '', expected: '', required: true, evidence_required: false })
}
async function edit(previous) {
  error.value = ''
  draft.value = previous ? previous.items.map(item => ({ ...item })) : []
  if (!draft.value.length) add()
  await nextTick()
  dialog.value.showModal()
}
async function publish() {
  if (saving.value) return
  error.value = ''
  saving.value = true
  try {
    await api.publishChecklist(props.projectId, props.versionId, { items: draft.value })
    dialog.value.close()
    await load()
  } catch (failure) {
    error.value = failure.message
  } finally {
    saving.value = false
  }
}
watch(() => props.versionId, load, { immediate: true })
onBeforeUnmount(() => { loadNumber++ })
</script>

<template>
  <section class="surface">
    <header class="section-heading"><div><h2>人工验收清单</h2><p>发布独立版本，部署时绑定清单及必测集合。</p></div>
      <button v-if="editable" type="button" class="primary" :disabled="!versionId" @click="edit(opened)"><Plus :size="15" />{{ opened ? '发布新版本' : '新建清单' }}</button>
    </header>
    <StatePanel v-if="error && !dialog?.open" kind="error" title="无法读取验收清单" :detail="error" />
    <StatePanel v-else-if="loading" kind="loading" title="正在读取清单版本" />
    <StatePanel v-else-if="!opened" title="该产品版本暂无清单" detail="请登记实际业务场景、步骤和期望值。" />
    <template v-else>
      <div class="toolbar"><label for="checklist-version">清单版本</label><select id="checklist-version" v-model="opened"><option v-for="item in groups" :key="item.id" :value="item">v{{ item.version }}</option></select><code>{{ opened.content_sha256 }}</code></div>
      <DataTable label="验收清单内容">
        <thead><tr><th scope="col">验收项</th><th scope="col">操作步骤</th><th scope="col">预期结果</th><th scope="col">证据</th></tr></thead>
        <tbody><tr v-for="item in opened.items" :key="item.id"><td><strong>{{ item.title }}</strong> <code>{{ item.id }}</code><br />{{ item.required ? '必测' : '选测' }}</td><td>{{ item.procedure }}</td><td>{{ item.expected }}</td><td>{{ item.evidence_required ? '须关联证据制品' : '按需提供' }}</td></tr></tbody>
      </DataTable>
    </template>
    <dialog ref="dialog" class="confirm-dialog recipe-dialog" aria-labelledby="checklist-title">
      <form class="dialog-form" @submit.prevent="publish">
        <h2 id="checklist-title">编辑验收清单</h2>
        <fieldset v-for="(item, index) in draft" :key="index" class="editor-fieldset">
          <legend>验收项 {{ index + 1 }}</legend>
          <div class="form-grid">
            <label>检查项标识<input v-model.trim="item.id" required maxlength="64" /></label>
            <label>检查项名称<input v-model.trim="item.title" required maxlength="160" /></label>
          </div>
          <label>操作步骤<textarea v-model.trim="item.procedure" rows="2" required maxlength="3000" /></label>
          <label>预期结果<textarea v-model.trim="item.expected" rows="2" required maxlength="2000" /></label>
          <div class="row">
            <label><input v-model="item.required" type="checkbox" />必测</label>
            <label><input v-model="item.evidence_required" type="checkbox" />要求证据制品</label>
            <button type="button" :disabled="draft.length < 2" :aria-label="'删除验收项 ' + (index + 1)" @click="draft.splice(index, 1)"><Trash2 :size="15" /></button>
          </div>
        </fieldset>
        <button type="button" @click="add"><Plus :size="15" />添加验收项</button>
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="dialog-actions"><button type="button" :disabled="saving" @click="dialog.close()">取消</button><button class="primary" :disabled="saving">发布清单</button></div>
      </form>
    </dialog>
  </section>
</template>

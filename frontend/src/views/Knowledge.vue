<script setup>
import PageHeader from "../components/ui/PageHeader.vue"
import { confirmAction } from "../app/confirm"
import { onMounted, reactive, ref, watch } from 'vue'
import { api } from '../api'

const props = defineProps({ projectId: Number })

const notes = ref([])
const loading = ref(false)
const error = ref('')
const message = ref('')
const filters = reactive({ q: '', tag: '' })
const form = reactive({ title: '', symptom: '', cause: '', remediation: '', tags: '', report_id: '', deployment_run_id: '' })
const creating = ref(false)

const tagList = (value) =>
  String(value || '')
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean)

async function load() {
  if (!props.projectId) return
  loading.value = true
  error.value = ''
  try {
    const data = await api.knowledgeNotes(props.projectId, filters)
    notes.value = data.items
  } catch (e) {
    error.value = e.message
  } finally {
    loading.value = false
  }
}

async function create() {
  if (!form.title.trim()) {
    error.value = '标题不能为空'
    return
  }
  creating.value = true
  error.value = ''
  message.value = ''
  try {
    await api.createKnowledgeNote(props.projectId, {
      title: form.title,
      symptom: form.symptom,
      cause: form.cause,
      remediation: form.remediation,
      tags: tagList(form.tags),
      report_id: form.report_id ? Number(form.report_id) : null,
      deployment_run_id: form.deployment_run_id ? Number(form.deployment_run_id) : null
    })
    form.title = ''
    form.symptom = ''
    form.cause = ''
    form.remediation = ''
    form.tags = ''
    form.report_id = ''
    form.deployment_run_id = ''
    message.value = '已保存'
    await load()
  } catch (e) {
    error.value = e.message
  } finally {
    creating.value = false
  }
}

async function remove(note) {
  if (!await confirmAction(`删除记录「${note.title}」？`)) return
  try {
    await api.deleteKnowledgeNote(props.projectId, note.id)
    message.value = '已删除'
    await load()
  } catch (e) {
    error.value = e.message
  }
}

onMounted(load)
watch(() => props.projectId, load)
</script>

<template>
  <div>
    <PageHeader title="常见问题" description="查找与实际验证证据关联的故障原因及修复方案。" />
    <div class="card">
      <div class="row" style="margin-top: 10px">
        <input v-model="filters.q" placeholder="搜索症状 / 原因 / 修复方案" @keyup.enter="load" />
        <input v-model="filters.tag" placeholder="标签（精确匹配）" style="max-width: 180px" @keyup.enter="load" />
        <button @click="load">搜索</button>
      </div>
      <p v-if="error" style="color: var(--fail)">{{ error }}</p>
      <p v-if="message" style="color: var(--pass)">{{ message }}</p>
    </div>

    <div class="card" style="margin-top: 12px">
      <h3>新增记录</h3>
      <div class="grid2">
        <input v-model="form.title" placeholder="标题（必填）" />
        <input v-model="form.tags" placeholder="标签，用逗号分隔" />
        <input v-model="form.report_id" placeholder="关联报告 id（可选）" />
        <input v-model="form.deployment_run_id" placeholder="关联部署运行 id（可选）" />
      </div>
      <textarea v-model="form.symptom" rows="2" placeholder="症状" style="width: 100%; margin-top: 8px"></textarea>
      <textarea v-model="form.cause" rows="2" placeholder="原因" style="width: 100%; margin-top: 8px"></textarea>
      <textarea v-model="form.remediation" rows="2" placeholder="修复方案" style="width: 100%; margin-top: 8px"></textarea>
      <button class="primary" style="margin-top: 8px" :disabled="creating" @click="create">保存</button>
    </div>

    <div class="card" style="margin-top: 12px">
      <h3>记录（{{ notes.length }}）</h3>
      <p v-if="loading" class="muted">加载中…</p>
      <table v-else>
        <thead>
          <tr>
            <th>标题</th>
            <th>标签</th>
            <th>症状</th>
            <th>修复方案</th>
            <th>关联</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="note in notes" :key="note.id">
            <td>{{ note.title }}</td>
            <td>
              <span v-for="tag in note.tags" :key="tag" class="tag">{{ tag }}</span>
            </td>
            <td>{{ note.symptom }}</td>
            <td>{{ note.remediation }}</td>
            <td>
              <span v-if="note.report_id">报告 #{{ note.report_id }}（{{ note.report_verdict }}）</span>
              <span v-if="note.deployment_run_id"> 运行 #{{ note.deployment_run_id }}（{{ note.deployment_run_state }}）</span>
              <span v-if="!note.report_id && !note.deployment_run_id" class="muted">未关联</span>
            </td>
            <td><button @click="remove(note)">删除</button></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<style scoped>
.tag {
  display: inline-block;
  padding: 1px 6px;
  margin: 0 4px 4px 0;
  border-radius: 999px;
  background: #1e293b;
  color: #cbd5f5;
  font-size: 12px;
}
.grid2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
</style>

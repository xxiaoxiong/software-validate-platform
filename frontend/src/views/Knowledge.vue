<script setup>
import { ClipboardCopy, Plus, Search } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import { api } from '../api'
import { confirmAction } from '../app/confirm'
import { formatTime, relativeTime } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import StatePanel from '../components/ui/StatePanel.vue'

const props = defineProps({ projectId: Number, projectRole: String })
const route = useRoute()
const router = useRouter()
const mayEdit = computed(() => ['admin', 'engineer'].includes(props.projectRole))
const rows = ref([])
const detail = ref(null)
const detailsLoading = ref(false)
const loading = ref(false)
const error = ref('')
const detailError = ref('')
const notice = ref('')
const filters = reactive({ q: '', tag: '' })
const routeText = (value, limit) => typeof value === 'string' ? value.trim().slice(0, limit) : ''
const routeNumber = value => {
  if (typeof value !== 'string' || !/^\d+$/.test(value)) return null
  const number = Number(value)
  return number > 0 && number <= 2147483647 ? number : null
}
const keyword = computed(() => routeText(route.query.q, 200))
const tag = computed(() => routeText(route.query.tag, 40))
const sort = computed(() => route.query.sort === 'oldest' ? 'oldest' : 'newest')
const page = computed(() => routeNumber(route.query.page) || 1)
const listQuery = computed(() => ({
  q: keyword.value || undefined, tag: tag.value || undefined, sort: sort.value === 'oldest' ? 'oldest' : undefined,
  page: page.value > 1 ? page.value : undefined,
}))
const pageSize = 16
const total = ref(0)
const editor = ref(null)
const queryInput = ref(null)
const listElement = ref(null)
const detailHeading = ref(null)
const formError = ref('')
const saving = ref(false)
const removing = ref(false)
const optionalLinks = ref({ reports: [], runs: [] })
const linksError = ref('')
const editing = ref(null)
const empty = { title: '', symptom: '', cause: '', remediation: '', tags: '', report_id: '', deployment_run_id: '' }
const form = reactive({ ...empty })
const selected = computed(() => routeNumber(route.query.note))
let listRequest
let detailRequest
let linksRequest
let pendingNoteFocus = null

function changeList(values) {
  return router.push({ query: { ...listQuery.value, note: selected.value || undefined, ...values } })
}

async function closeDetail() {
  const noteId = selected.value
  await changeList({ note: undefined })
  await nextTick()
  if (!currentProject() || selected.value) return
  const trigger = findNoteLink(noteId)
  pendingNoteFocus = !trigger && loading.value ? noteId : null
  const target = trigger || queryInput.value
  target?.focus()
}

function findNoteLink(noteId) {
  return listElement.value?.querySelector(`[data-note-id="${noteId}"]`)
}
async function load() {
  listRequest?.abort()
  listRequest = new AbortController()
  const { signal } = listRequest
  const target = page.value
  loading.value = true
  error.value = ''
  try {
    const data = await api.knowledgeNotes(props.projectId, {
      q: keyword.value, tag: tag.value, sort: sort.value, page: target, page_size: pageSize,
    }, signal)
    if (signal.aborted) return
    total.value = data.total
    const last = Math.max(1, Math.ceil(data.total / pageSize))
    if (target > last) {
      await router.replace({ query: { ...listQuery.value, note: selected.value || undefined, page: last > 1 ? last : undefined } })
      return
    }
    rows.value = data.items
  } catch (failure) {
    if (!signal.aborted) error.value = failure.message
  } finally {
    if (!signal.aborted) loading.value = false
  }
}

async function loadDetail(noteId) {
  detailRequest?.abort()
  detail.value = null
  detailError.value = ''
  detailsLoading.value = Boolean(noteId)
  if (!noteId) return
  detailRequest = new AbortController()
  const { signal } = detailRequest
  try {
    const found = await api.knowledgeNote(props.projectId, noteId, signal)
    if (!signal.aborted) detail.value = found
  } catch (failure) {
    if (!signal.aborted) detailError.value = failure.message
  } finally {
    if (!signal.aborted) detailsLoading.value = false
  }
}

async function openEditor(note = null) {
  editing.value = note?.id ?? null
  Object.assign(form, note ? { ...note, tags: note.tags.join('，'), report_id: note.report_id ?? '',
    deployment_run_id: note.deployment_run_id ?? '' } : empty)
  formError.value = ''
  optionalLinks.value = { reports: [], runs: [] }
  editor.value.showModal()
  await loadLinks()
}

async function loadLinks() {
  linksRequest?.abort()
  linksRequest = new AbortController()
  const { signal } = linksRequest
  linksError.value = ''
  try {
    const [reports, runs] = await Promise.all([api.reports(props.projectId, 1, {}, signal), api.deploymentRuns(props.projectId, {}, signal)])
    if (!signal.aborted) optionalLinks.value = { reports: reports.items || reports, runs: runs.items || runs }
  } catch (failure) {
    if (!signal.aborted) linksError.value = '无法读取可关联的证据。' + failure.message
  }
}

async function save() {
  if (saving.value) return
  formError.value = ''
  saving.value = true
  try {
    const payload = {
      title: form.title.trim(), symptom: form.symptom, cause: form.cause, remediation: form.remediation,
      tags: form.tags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean),
      report_id: Number(form.report_id) || null, deployment_run_id: Number(form.deployment_run_id) || null,
    }
    if (!payload.title) throw new Error('请输入问题标题。')
    const note = editing.value ? await api.updateKnowledgeNote(props.projectId, editing.value, payload)
      : await api.createKnowledgeNote(props.projectId, payload)
    notice.value = '问题记录已保存'
    editor.value.close()
    await load()
    if (selected.value === note.id) detail.value = note
    else await changeList({ note: note.id })
  } catch (failure) {
    formError.value = failure.message
  } finally {
    saving.value = false
  }
}

async function remove(note) {
  if (removing.value) return
  removing.value = true
  try {
    const accepted = await confirmAction('「' + note.title + '」将从常见问题中移除。', { title: '删除问题记录', confirmLabel: '删除记录' })
    if (!accepted) return
    await api.deleteKnowledgeNote(props.projectId, note.id)
    await router.replace({ query: listQuery.value })
    notice.value = '问题记录已删除'
    await load()
  } catch (failure) {
    detailError.value = failure.message
  } finally {
    removing.value = false
  }
}

async function copy(value, label) {
  try {
    await navigator.clipboard.writeText(value)
    notice.value = label + '已复制'
  } catch {
    notice.value = '浏览器无法访问剪贴板，请在详情中手动复制' + label + '。'
  }
}

function search() {
  const q = filters.q || undefined
  const exactTag = filters.tag || undefined
  if (q === listQuery.value.q && exactTag === listQuery.value.tag && page.value === 1) return load()
  return changeList({ q, tag: exactTag, page: undefined })
}

const currentProject = () => route.name === 'knowledge' && Number(route.params.projectId) === props.projectId
watch([keyword, tag, sort, page], () => {
  if (!currentProject()) return
  pendingNoteFocus = null
  Object.assign(filters, { q: keyword.value, tag: tag.value })
  load()
}, { immediate: true })
watch(selected, noteId => {
  if (!currentProject()) return
  if (noteId) pendingNoteFocus = null
  loadDetail(noteId)
  if (noteId) nextTick(() => detailHeading.value?.focus())
}, { immediate: true })
watch(loading, active => {
  if (active || !pendingNoteFocus) return
  const noteId = pendingNoteFocus
  pendingNoteFocus = null
  if (currentProject() && !selected.value && document.activeElement === queryInput.value) findNoteLink(noteId)?.focus()
}, { flush: 'post' })
onBeforeUnmount(() => {
  listRequest?.abort()
  detailRequest?.abort()
  linksRequest?.abort()
})
</script>

<template>
  <PageHeader title="常见问题" description="按症状查找修复步骤和关联的验证证据。">
    <template #actions><button v-if="mayEdit" class="primary" type="button" @click="openEditor()"><Plus :size="16" />新建记录</button></template>
  </PageHeader>
  <p v-if="notice" class="operation-summary" role="status">{{ notice }}</p>

  <div class="knowledge-workspace" :class="{ 'has-detail': selected }">
    <section class="surface" aria-labelledby="knowledge-title">
      <header class="section-heading"><h2 id="knowledge-title">问题记录</h2><span class="muted">{{ total }} 条</span></header>
      <form class="toolbar knowledge-filters" @submit.prevent="search">
        <div><label for="knowledge-query">关键字</label><input id="knowledge-query" ref="queryInput" v-model.trim="filters.q" maxlength="200"
          placeholder="标题、症状或修复步骤" @input="pendingNoteFocus = null" /></div>
        <div><label for="knowledge-tag">标签</label><input id="knowledge-tag" v-model.trim="filters.tag" maxlength="40" placeholder="精确标签" /></div>
        <div><label for="knowledge-sort">创建顺序</label><select id="knowledge-sort" :value="sort"
          @change="changeList({ sort: $event.target.value === 'oldest' ? 'oldest' : undefined, page: undefined })">
          <option value="newest">最新优先</option><option value="oldest">最早优先</option>
        </select></div>
        <button type="submit"><Search :size="15" />搜索</button>
        <button v-if="keyword || tag || sort === 'oldest'" type="button"
          @click="changeList({ q: undefined, tag: undefined, sort: undefined, page: undefined })">清除条件</button>
      </form>
      <StatePanel v-if="error" kind="error" title="无法读取问题记录" :detail="error"><button @click="load()">重试</button></StatePanel>
      <StatePanel v-else-if="loading" kind="loading" title="正在读取问题记录" />
      <StatePanel v-else-if="!rows.length" :title="keyword || tag ? '没有匹配的问题记录' : '尚未记录常见问题'" />
      <ul v-else ref="listElement" class="knowledge-list">
        <li v-for="row in rows" :key="row.id" :class="{ selected: row.id === selected }">
          <RouterLink :to="{ query: { ...listQuery, note: row.id } }" :data-note-id="row.id"
            :aria-current="row.id === selected ? 'true' : undefined"><strong>{{ row.title }}</strong><span class="muted mono">#{{ row.id }}</span></RouterLink>
          <p v-if="row.symptom">{{ row.symptom }}</p>
          <div v-if="row.tags.length" class="knowledge-tags">
            <button v-for="rowTag in row.tags" :key="rowTag" type="button" class="text-button badge" :aria-label="'按标签筛选 ' + rowTag"
              @click="changeList({ tag: rowTag, page: undefined })">{{ rowTag }}</button>
          </div>
          <time class="muted" :datetime="row.updated_at || row.created_at" :title="formatTime(row.updated_at || row.created_at)">
            {{ relativeTime(row.updated_at || row.created_at) }} · {{ formatTime(row.updated_at || row.created_at) }}
          </time>
        </li>
      </ul>
      <nav v-if="total > pageSize" class="pagination" aria-label="问题分页">
        <button :disabled="page <= 1 || loading" type="button" @click="changeList({ page: page > 2 ? page - 1 : undefined })">上一页</button>
        <span>第 {{ page }} / {{ Math.ceil(total / pageSize) }} 页</span>
        <button :disabled="page * pageSize >= total || loading" type="button" @click="changeList({ page: page + 1 })">下一页</button>
      </nav>
    </section>

    <section v-if="selected" class="surface" aria-label="问题详情">
      <header class="section-heading"><h2 ref="detailHeading" tabindex="-1">{{ detail?.title || '问题详情' }}</h2>
        <div class="row">
          <button v-if="detail && mayEdit" type="button" @click="openEditor(detail)">编辑</button>
          <button type="button" @click="closeDetail">关闭详情</button>
        </div>
      </header>
      <StatePanel v-if="detailError" kind="error" title="无法完成问题操作" :detail="detailError">
        <button v-if="!detail" type="button" @click="loadDetail(selected)">重试详情</button>
      </StatePanel>
      <StatePanel v-else-if="detailsLoading" kind="loading" title="正在读取问题详情" />
      <div v-if="detail" class="knowledge-detail">
        <div class="row"><span class="muted mono">#{{ detail.id }}</span>
          <button type="button" @click="copy(String(detail.id), '记录编号')"><ClipboardCopy :size="15" />复制记录编号</button>
        </div>
        <section v-if="detail.symptom"><h3>症状</h3><p>{{ detail.symptom }}</p></section>
        <section v-if="detail.cause"><h3>原因</h3><p>{{ detail.cause }}</p></section>
        <section v-if="detail.remediation">
          <div class="row"><h3>修复步骤</h3><button type="button" @click="copy(detail.remediation, '修复步骤')"><ClipboardCopy :size="15" />复制步骤</button></div>
          <p>{{ detail.remediation }}</p>
        </section>
        <section v-if="detail.report_id || detail.deployment_run_id"><h3>关联证据</h3>
          <div class="row">
            <RouterLink v-if="detail.report_id" :to="{ name: 'reports', params: { projectId }, query: { report: detail.report_id } }">报告 #{{ detail.report_id }}</RouterLink>
            <RouterLink v-if="detail.deployment_run_id" :to="{ name: 'deployment-detail', params: { projectId, runId: detail.deployment_run_id } }">部署 #{{ detail.deployment_run_id }}</RouterLink>
            <RouterLink v-for="entry in detail.validation_attempts || []" :key="entry.attempt_id"
              :to="{ name: 'validation-attempt-detail', params: { projectId, taskId: entry.task_id, attemptId: entry.attempt_id } }">
              验证任务 #{{ entry.task_id }} · 尝试 #{{ entry.attempt_id }}
            </RouterLink>
          </div>
        </section>
        <button v-if="mayEdit" type="button" class="danger-outline" :aria-disabled="removing" @click="remove(detail)">删除记录</button>
      </div>
    </section>
  </div>

  <dialog v-if="mayEdit" ref="editor" class="confirm-dialog recipe-dialog" aria-labelledby="knowledge-editor-title"
    @cancel.prevent="!saving && editor.close()" @close="linksRequest?.abort()">
    <form class="dialog-form" @submit.prevent="save">
      <h2 id="knowledge-editor-title">{{ editing ? '编辑问题记录' : '新建问题记录' }}</h2>
      <div class="form-grid">
        <label>问题标题<input v-model="form.title" maxlength="200" required autofocus /></label>
        <label>标签<input v-model="form.tags" placeholder="多个标签以逗号分隔" /></label>
      </div>
      <div v-if="linksError" class="row"><p class="inline-error" role="alert">{{ linksError }}</p>
        <button type="button" @click="loadLinks">重试关联证据</button>
      </div>
      <label>症状<textarea v-model="form.symptom" rows="2" /></label>
      <label>原因<textarea v-model="form.cause" rows="2" /></label>
      <label>修复步骤<textarea v-model="form.remediation" rows="4" /></label>
      <div class="form-grid">
        <label>关联报告<select v-model="form.report_id">
          <option value="">选择报告</option>
          <option v-if="form.report_id && !optionalLinks.reports.some(row => row.id === form.report_id)" :value="form.report_id">报告 #{{ form.report_id }}</option>
          <option v-for="row in optionalLinks.reports" :key="row.id" :value="row.id">报告 #{{ row.id }} · {{ row.title || row.verdict }}</option>
        </select></label>
        <label>关联部署<select v-model="form.deployment_run_id">
          <option value="">选择部署</option>
          <option v-if="form.deployment_run_id && !optionalLinks.runs.some(row => row.id === form.deployment_run_id)" :value="form.deployment_run_id">部署 #{{ form.deployment_run_id }}</option>
          <option v-for="row in optionalLinks.runs" :key="row.id" :value="row.id">部署 #{{ row.id }} · {{ row.state }}</option>
        </select></label>
      </div>
      <p v-if="formError" class="inline-error" role="alert">{{ formError }}</p>
      <div class="dialog-actions">
        <button type="button" :disabled="saving" @click="editor.close()">取消</button>
        <button class="primary" :disabled="saving">{{ saving ? '正在保存' : '保存问题' }}</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.knowledge-workspace { display: grid; align-items: start; gap: var(--space-4); }
.knowledge-workspace.has-detail { grid-template-columns: minmax(0, .95fr) minmax(0, 1.2fr); }
.knowledge-filters { align-items: end; border-bottom: 1px solid var(--line); }
.knowledge-filters > div { display: grid; gap: 4px; }
.knowledge-filters > div, .knowledge-filters input { min-width: 0; max-width: 100%; }
.knowledge-list { padding: 0; margin: 0; list-style: none; }
.knowledge-list li { padding: var(--space-3) var(--space-4); }
.knowledge-list li + li { border-top: 1px solid var(--line); }
.knowledge-list li.selected { background: var(--brand-soft); }
.knowledge-list a { display: flex; justify-content: space-between; gap: var(--space-3); text-decoration: none; overflow-wrap: anywhere; }
.knowledge-list a strong { display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; }
.knowledge-list a span { flex: none; white-space: nowrap; }
.knowledge-list p { color: var(--muted); display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden; overflow-wrap: anywhere; }
.knowledge-tags { display: flex; gap: 4px; flex-wrap: wrap; }
.knowledge-tags button { min-height: 25px; }
.knowledge-detail { display: grid; gap: var(--space-4); padding: var(--space-4); }
.knowledge-detail h3 { font-size: 14px; }
.knowledge-workspace .section-heading { flex-wrap: wrap; }
.knowledge-workspace .section-heading h2 { overflow-wrap: anywhere; }
.knowledge-detail p { margin-block-start: 5px; white-space: pre-wrap; overflow-wrap: anywhere; }
.knowledge-detail > button { justify-self: start; }
@media (max-width: 980px) {
  .knowledge-workspace.has-detail { grid-template-columns: minmax(0, 1fr); }
  .knowledge-workspace.has-detail > :first-child { display: none; }
}
</style>

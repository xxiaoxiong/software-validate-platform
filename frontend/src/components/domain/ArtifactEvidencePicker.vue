<script setup>
import { onBeforeUnmount, ref } from 'vue'
import { RouterLink } from 'vue-router'
import { api } from '../../api'
import DataTable from '../ui/DataTable.vue'
import StatePanel from '../ui/StatePanel.vue'

const props = defineProps({ projectId: Number, modelValue: Object })
const emit = defineEmits(['update:modelValue'])
const dialog = ref(null)
const lookup = ref('')
const search = ref('')
const result = ref(null)
const loading = ref(false)
const error = ref('')
let request

async function load(page = 1) {
  request?.abort()
  const current = new AbortController()
  request = current
  error.value = ''
  loading.value = true
  try {
    const data = await api.artifacts(props.projectId, { page, q: search.value }, current.signal)
    if (!current.signal.aborted) result.value = data
  } catch (failure) {
    if (!current.signal.aborted) error.value = failure.message
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}

function open() {
  lookup.value = ''
  search.value = ''
  result.value = null
  dialog.value.showModal()
  load()
}

function choose(artifact) {
  emit('update:modelValue', artifact)
  dialog.value.close()
}

onBeforeUnmount(() => request?.abort())
</script>

<template>
  <div class="evidence-picker">
    <span class="muted">验收证据</span>
    <div class="row">
      <button type="button" @click="open">{{ modelValue ? '更换证据制品' : '选择证据制品' }}</button>
      <button v-if="modelValue" type="button" class="text-button" @click="emit('update:modelValue', null)">移除关联</button>
    </div>
    <span v-if="modelValue" class="evidence-name">{{ modelValue.name || '制品 #' + modelValue.id }}</span>
    <Teleport to="body">
      <dialog ref="dialog" class="confirm-dialog evidence-dialog" aria-labelledby="evidence-picker-title" @close="request?.abort()">
        <div class="dialog-form">
          <h2 id="evidence-picker-title">选择证据制品</h2>
          <form class="row" @submit.prevent="search = lookup.trim(); load()">
            <label for="evidence-picker-search">查找制品</label>
            <input id="evidence-picker-search" v-model="lookup" placeholder="文件名或制品编号" maxlength="160" autofocus />
            <button type="submit" :disabled="loading">搜索</button>
          </form>
          <StatePanel v-if="error" kind="error" title="证据列表加载失败" :detail="error"><button type="button" @click="load()">重试</button></StatePanel>
          <StatePanel v-else-if="loading" kind="loading" title="正在读取已归档制品" />
          <DataTable v-else-if="result?.items.length" class="evidence-results" label="可关联的项目制品">
            <thead><tr><th scope="col">制品</th><th scope="col">SHA-256</th><th scope="col">操作</th></tr></thead>
            <tbody><tr v-for="artifact in result.items" :key="artifact.id">
              <th scope="row"><span class="muted">#{{ artifact.id }}</span> {{ artifact.name }}</th>
              <td><code v-if="artifact.sha256">{{ artifact.sha256 }}</code><span v-else class="muted">摘要不可用</span></td>
              <td><button type="button" :disabled="!artifact.sha256" :aria-label="`关联制品 #${artifact.id}`" @click="choose(artifact)">关联</button></td>
            </tr></tbody>
          </DataTable>
          <StatePanel v-else title="没有匹配的制品" />
          <nav v-if="result && result.total > result.page_size" class="pagination" aria-label="证据制品分页">
            <button type="button" :disabled="loading || result.page === 1" @click="load(result.page - 1)">上一页</button>
            <span>第 {{ result.page }} / {{ Math.ceil(result.total / result.page_size) }} 页</span>
            <button type="button" :disabled="loading || result.page * result.page_size >= result.total" @click="load(result.page + 1)">下一页</button>
          </nav>
          <div class="dialog-actions">
            <RouterLink class="button" :to="{ name: 'products', params: { projectId }, query: { tab: 'artifacts' } }" target="_blank" rel="noopener noreferrer">打开制品库</RouterLink>
            <button type="button" @click="dialog.close()">取消</button>
          </div>
        </div>
      </dialog>
    </Teleport>
  </div>
</template>

<style scoped>
.evidence-picker { display: grid; gap: var(--space-1); min-width: 0; }
.evidence-name, .evidence-results code { white-space: normal; overflow-wrap: anywhere; }
.evidence-dialog { width: min(760px, calc(100vw - 32px)); }
.evidence-results { max-height: 21rem; }
</style>

<script setup>
import { nextTick, ref } from 'vue'
import { ArrowDown, ArrowUp, Plus, Trash2 } from '@lucide/vue'
import { api } from '../../api'

const props = defineProps({ projectId: { type: Number, required: true }, versionId: Number })
const emit = defineEmits(['saved'])
const modal = ref(null)
const draft = ref(null)
const saving = ref(false)
const error = ref('')
const editedId = ref(null)
const copiedFrom = ref(null)
const expectedRevision = ref('')
const variables = ref([])
const assets = ref([])
const supported = {
  systemd: { label: 'systemd 服务', fields: [{ key: 'service', label: '服务名' }] },
  process: { label: '进程', fields: [{ key: 'pattern', label: '进程模式' }] },
  port: { label: '监听端口', fields: [{ key: 'port', label: '端口', min: 1, max: 65535 }] },
  http: { label: 'HTTP 响应', fields: [{ key: 'url', label: 'Guest 可访问 URL' }, { key: 'status', label: '预期状态码', min: 100, max: 599 }] },
  file: { label: '文件', fields: [{ key: 'path', label: 'Guest 路径' }, { key: 'contains', label: '内容包含（可选）', optional: true }] },
  disk: { label: '磁盘余量', fields: [{ key: 'min_free_mb', label: '最小余量（MiB）', min: 1, max: 104857600 }] },
  container: { label: '容器', fields: [{ key: 'container', label: '容器名' }, { key: 'max_restarts', label: '最大重启次数', min: 0, max: 100000, optional: true }] },
  external: { label: '已授权依赖', fields: [{ key: 'host', label: '授权主机' }, { key: 'port', label: '端口', min: 1, max: 65535 }] },
  log: { label: '日志内容', fields: [{ key: 'command', label: 'Guest 日志命令' }, { key: 'contains', label: '必须包含（可选）', optional: true }, { key: 'not_contains', label: '不得包含（可选）', optional: true }] },
}

function addStep() {
  draft.value.spec.steps.push({ name: '', command: '', timeout_seconds: 600, required: true })
}
function addCheck() {
  draft.value.spec.checks.push({ type: 'http', name: '', required: true, url: '', status: 200 })
}
function switchCheck(index, type) {
  const old = draft.value.spec.checks[index]
  const initial = { http: { status: 200 }, disk: { min_free_mb: 1024 }, container: { max_restarts: 0 } }[type] || {}
  draft.value.spec.checks[index] = { ...initial, type, name: old.name, required: old.required, when_path_exists: old.when_path_exists }
}
function move(collection, index, delta) {
  const target = index + delta
  if (target < 0 || target >= collection.length) return
  collection.splice(target, 0, collection.splice(index, 1)[0])
}

async function open(recipe, copy = false) {
  error.value = ''
  editedId.value = !copy ? recipe?.id ?? null : null
  copiedFrom.value = copy ? recipe?.id ?? null : null
  expectedRevision.value = editedId.value && recipe?.state === 'draft' ? recipe.updated_at : ''
  const spec = JSON.parse(JSON.stringify(recipe?.spec || {}))
  variables.value = Object.entries(spec.variables || {}).map(([name, value]) => ({ name, value }))
  assets.value = (spec.assets || []).map(asset => {
    const name = typeof asset === 'string' ? asset : asset.name
    return asset.sha256 ? { name, sha256: asset.sha256 } : { name, sha256: '', legacyName: name }
  })
  draft.value = {
    name: recipe ? recipe.name + (copy ? ' 副本' : '') : '',
    mode: recipe?.mode || 'native',
    spec: { ...spec, steps: spec.steps || [], checks: spec.checks || [] },
  }
  for (const check of draft.value.spec.checks) {
    if (check.type === 'container' && !check.container) check.container = check.name_pattern || ''
  }
  if (!draft.value.spec.steps.length) addStep()
  await nextTick()
  modal.value.showModal()
}

async function save(asDraft = false) {
  if (saving.value) return
  error.value = ''
  saving.value = true
  try {
    if (!props.versionId || !draft.value.name.trim()) throw new Error('请绑定产品版本并填写配方名称。')
    if (!asDraft && !draft.value.spec.steps.length) throw new Error('请添加至少一个部署步骤。')
    const spec = Object.fromEntries(Object.entries(draft.value.spec).filter(([, value]) => value !== ''))
    const names = variables.value.map(variable => variable.name)
    if (names.length !== new Set(names).size) throw new Error('环境变量名不能重复。')
    if (variables.value.length) spec.variables = Object.fromEntries(variables.value.map(({ name, value }) => [name, value]))
    else delete spec.variables
    if (assets.value.length) {
      spec.assets = assets.value.map(({ name, sha256, legacyName }) => !sha256 && name === legacyName ? name : { name, sha256 })
    } else delete spec.assets
    spec.steps = spec.steps.map(step => {
      const entry = Object.fromEntries(Object.entries(step).filter(([, value]) => value !== ''))
      const refs = typeof step.credential_refs === 'string' ? step.credential_refs.split(/\s+/).filter(Boolean) : step.credential_refs
      if (refs?.length) entry.credential_refs = refs
      else delete entry.credential_refs
      return entry
    })
    spec.checks = spec.checks.map(check => {
      const entry = Object.fromEntries(Object.entries(check).filter(([, value]) => value !== ''))
      if (entry.required !== false) delete entry.when_path_exists
      return entry
    })
    const payload = {
      name: draft.value.name.trim(), mode: draft.value.mode, spec, save_as_draft: asDraft,
      ...(expectedRevision.value ? { expected_updated_at: expectedRevision.value } : {}),
      ...(copiedFrom.value ? { copied_from_id: copiedFrom.value } : {}),
    }
    const result = editedId.value
      ? await api.saveRecipe(props.projectId, editedId.value, payload)
      : await api.createRecipe(props.projectId, props.versionId, payload)
    emit('saved', result)
    modal.value.close()
  } catch (failure) {
    error.value = failure.message
  } finally {
    saving.value = false
  }
}

defineExpose({ open })
</script>

<template>
  <dialog ref="modal" class="confirm-dialog recipe-dialog" aria-labelledby="recipe-title" @cancel.prevent="!saving && modal.close()">
    <form v-if="draft" class="dialog-form" @submit.prevent="save()">
      <h2 id="recipe-title">{{ expectedRevision ? '编辑配方草稿' : editedId ? '发布配方新版本' : '新建部署配方' }}</h2>
      <p class="muted">发布前执行静态校验，已发布版本固定保留。需要部署验证时，请选择已发布配方。</p>
      <div class="form-grid">
        <label>配方名称<input v-model.trim="draft.name" required maxlength="160" autofocus /></label>
        <label>部署模式<select v-model="draft.mode" :disabled="Boolean(editedId)"><option value="native">原生部署</option><option value="docker">Docker Compose</option></select></label>
        <label>制品在 Guest 的路径<input v-model.trim="draft.spec.artifact_path" :required="draft.mode === 'docker'" placeholder="/opt/app/package.tar" /></label>
        <label>工作目录<input v-model.trim="draft.spec.remote_dir" placeholder="/opt/vvp-app" /></label>
        <label v-if="draft.mode === 'native'">systemd 服务（可选）<input v-model.trim="draft.spec.service" /></label>
        <label v-else>Compose 文件名<input v-model.trim="draft.spec.compose_file" placeholder="docker-compose.yml" /></label>
      </div>
      <label class="row"><input v-model="draft.spec.offline_only" type="checkbox" />要求隔离网络和离线安装</label>
      <template v-if="draft.mode === 'docker'">
        <label>Compose 内容（可选）<textarea v-model="draft.spec.compose_content" rows="4" spellcheck="false" /></label>
        <label>离线 Docker 安装命令（可选）<textarea v-model="draft.spec.install_docker" rows="2" spellcheck="false" /></label>
        <label>启动后等待秒数<input v-model.number="draft.spec.settle_seconds" type="number" min="0" max="300" placeholder="5" /></label>
      </template>
      <details class="editor-fieldset" :open="assets.length > 0">
        <summary>离线依赖文件</summary>
        <p class="muted">填写已存入执行服务离线资产目录的文件名和 SHA-256。校验通过的文件会传到 Guest 的 <code>/opt/vvp-assets/</code>，供配方命令使用。</p>
        <div v-for="(asset, index) in assets" :key="index" class="recipe-asset-row">
          <label>依赖文件名<input v-model.trim="asset.name" maxlength="160" required spellcheck="false" /></label>
          <label>依赖 SHA-256<input v-model.trim="asset.sha256" pattern="[a-f0-9]{64}" maxlength="64" :required="asset.name !== asset.legacyName" :placeholder="asset.legacyName ? '历史依赖可补填摘要' : ''" spellcheck="false" /></label>
          <button type="button" class="text-button" :aria-label="'移除依赖 ' + (index + 1)" @click="assets.splice(index, 1)">移除</button>
        </div>
        <button type="button" :disabled="assets.length >= 32" @click="assets.push({ name: '', sha256: '' })"><Plus :size="15" />添加依赖</button>
      </details>
      <details class="editor-fieldset">
        <summary>非敏感环境变量</summary>
        <div v-for="(variable, index) in variables" :key="index" class="form-grid">
          <label>变量名<input v-model.trim="variable.name" pattern="[A-Za-z_][A-Za-z0-9_]{0,63}" required /></label>
          <label>变量值<input v-model="variable.value" /></label>
          <button type="button" class="text-button" :aria-label="'移除变量 ' + (index + 1)" @click="variables.splice(index, 1)">移除</button>
        </div>
        <button type="button" @click="variables.push({ name: '', value: '' })"><Plus :size="15" />添加变量</button>
      </details>
      <div class="section-heading"><h3>部署步骤</h3><button type="button" @click="addStep"><Plus :size="15" />添加步骤</button></div>
      <fieldset v-for="(step, index) in draft.spec.steps" :key="index" class="editor-fieldset">
        <legend>步骤 {{ index + 1 }}</legend>
        <div class="form-grid">
          <label>步骤名称<input v-model.trim="step.name" required maxlength="160" /></label>
          <label>超时（秒）<input v-model.number="step.timeout_seconds" type="number" min="1" max="7200" :placeholder="String(600)" /></label>
          <label>执行身份<select :value="step.run_as || 'guest'" @change="step.run_as = $event.target.value">
            <option value="guest">沙箱用户</option><option value="root">Guest root</option>
          </select></label>
          <label>预期退出码<input v-model.number="step.expected_exit_code" type="number" min="0" max="255" placeholder="0" /></label>
        </div>
        <label>Guest 命令<textarea v-model="step.command" rows="2" required spellcheck="false" /></label>
        <label>项目凭据名（可选）
          <input :value="Array.isArray(step.credential_refs) ? step.credential_refs.join(' ') : step.credential_refs || ''"
            @input="step.credential_refs = $event.target.value" spellcheck="false" placeholder="用空格分隔凭据名" />
        </label>
        <p v-if="step.credential_refs?.length" class="muted">启用隔离离线模式后，步骤可从 <code>$CREDENTIALS_DIRECTORY</code> 读取对应文件。此步骤的命令输出会隐藏。</p>
        <div class="row">
          <label><input type="checkbox" :checked="step.required !== false" @change="step.required = $event.target.checked" />失败时停止</label>
          <button type="button" :disabled="!index" :aria-label="'上移步骤 ' + (index + 1)" @click="move(draft.spec.steps, index, -1)"><ArrowUp :size="14" /></button>
          <button type="button" :disabled="index === draft.spec.steps.length - 1" :aria-label="'下移步骤 ' + (index + 1)" @click="move(draft.spec.steps, index, 1)"><ArrowDown :size="14" /></button>
          <button type="button" :disabled="draft.spec.steps.length < 2" :aria-label="'移除步骤 ' + (index + 1)" @click="draft.spec.steps.splice(index, 1)"><Trash2 :size="14" /></button>
        </div>
      </fieldset>
      <div class="section-heading"><h3>自动检查</h3><button type="button" @click="addCheck"><Plus :size="15" />添加检查</button></div>
      <label>稳定性复测间隔（秒）<input v-model.number="draft.spec.observe_seconds" min="0" max="300" type="number" placeholder="5" /></label>
      <fieldset v-for="(check, index) in draft.spec.checks" :key="index" class="editor-fieldset">
        <legend>检查 {{ index + 1 }}</legend>
        <div class="form-grid">
          <label>检查名称<input v-model.trim="check.name" required /></label>
          <label>类型<select :value="check.type" @change="switchCheck(index, $event.target.value)"><option v-for="(kind, key) in supported" :key="key" :value="key">{{ kind.label }}</option></select></label>
          <label v-for="field in supported[check.type]?.fields" :key="field.key">{{ field.label }}
            <input v-if="field.min !== undefined" v-model.number="check[field.key]" type="number" :min="field.min" :max="field.max" :required="!field.optional" />
            <input v-else v-model.trim="check[field.key]" :required="!field.optional" />
          </label>
        </div>
        <div class="row">
          <label><input type="checkbox" :checked="check.required !== false" @change="check.required = $event.target.checked" />必需检查</label>
          <button type="button" :aria-label="'移除检查 ' + (index + 1)" @click="draft.spec.checks.splice(index, 1)"><Trash2 :size="14" /></button>
        </div>
        <label v-if="check.required === false">
          仅在此 Guest 路径存在时检查（可选）
          <input v-model.trim="check.when_path_exists" maxlength="512" placeholder="/opt/app/optional-module" />
        </label>
      </fieldset>
      <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
      <div class="dialog-actions">
        <button type="button" :disabled="saving" @click="modal.close()">取消</button>
        <button type="button" :disabled="saving" @click="save(true)">保存草稿</button>
        <button class="primary" :disabled="saving">{{ saving ? '发布中…' : '发布配方' }}</button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.recipe-asset-row { display: grid; grid-template-columns: minmax(9rem, .8fr) minmax(0, 1.5fr) auto; gap: var(--space-2); align-items: end; }
.recipe-asset-row > label { min-width: 0; }
.recipe-asset-row input { width: 100%; }
@media (max-width: 640px) {
  .recipe-asset-row { grid-template-columns: minmax(0, 1fr); }
  .recipe-asset-row > button { justify-self: start; }
}
</style>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { CircleAlert, CircleCheck, LoaderCircle, Play, Plus, RefreshCw, Trash2 } from '@lucide/vue'
import { api } from '../../api'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import { formatBytes } from '../diagnostics/filterCodec'
import { groupPreflight } from './preflightModel'
import type { DraftShape } from './flowHelpers'

const props = withDefaults(defineProps<{
  draft: DraftShape
  preflight: Record<string, unknown> | null
  preflightBusy: boolean
  preflightStale: boolean
  preflightError: string
  starting: boolean
  startError: string
  confirmNote: string
  acknowledgeRisks: boolean
  canConfirmRole: boolean
  recipes?: Array<Record<string, unknown>>
  recipeBusy?: boolean
  bundleFiles?: Array<Record<string, unknown>>
  envLabel?: string
  productLabel?: string
}>(), {
  recipes: () => [], recipeBusy: false, bundleFiles: () => [], envLabel: '', productLabel: '',
})

const emit = defineEmits<{
  patch: [partial: Partial<DraftShape>]
  'update:confirmNote': [value: string]
  'update:acknowledgeRisks': [value: boolean]
  'run-preflight': []
  submit: []
  'recipe-selected': [recipeId: number | null]
  'go-step': [step: number]
}>()

const MODE_LABELS: Record<string, string> = {
  docker_compose: 'Compose/镜像（自动）', script: '上传脚本（自动）',
  commands: '粘贴命令（自动）', manual: '手工终端（探索/诊断）',
}

function inputVal(e: Event): string {
  return (e.target as HTMLInputElement).value
}
function numVal(e: Event): number {
  return Number((e.target as HTMLInputElement).value)
}
const nodeOptions = ref<Array<Record<string, unknown>>>([])
onMounted(async () => {
  try {
    const data = await api.nodes() as Record<string, unknown> | Array<Record<string, unknown>>
    const list = Array.isArray(data) ? data : ((data?.items || data?.nodes || []) as Array<Record<string, unknown>>)
    nodeOptions.value = list.filter(n => n && Number(n.id) > 0 && n.enabled !== false)
  } catch {
    nodeOptions.value = []
  }
})

function selectVal(e: Event): string {
  return (e.target as HTMLSelectElement).value
}

const allFiles = computed(() => {
  const fromBundle = Array.isArray(props.bundleFiles) && props.bundleFiles.length ? props.bundleFiles : []
  const pf = (props.preflight?.bundle as { files?: Array<Record<string, unknown>> } | undefined)?.files || []
  return fromBundle.length ? fromBundle : pf
})
const composeOptions = computed(() => allFiles.value.filter(f => f.role === 'compose' || f.kind === 'compose' || /compose\.ya?ml$/i.test(String(f.logical_path || ''))))
const envOptions = computed(() => allFiles.value.filter(f => f.role === 'env' || /\.env(\..*)?$/.test(String(f.logical_path || ''))))
const scriptOptions = computed(() => allFiles.value.filter(f => f.role === 'script' || /\.(sh|bash|py)$/i.test(String(f.logical_path || ''))))
const suggestedMode = computed(() => {
  const d = props.preflight?.deploy as Record<string, unknown> | undefined
  return d && d.suggested_mode ? String(d.suggested_mode) : ''
})
const suggestedEndpoints = computed(() => {
  const list = (props.preflight?.endpoints as { suggested?: Array<Record<string, unknown>> } | undefined)?.suggested || []
  return Array.isArray(list) ? list : []
})
const groups = computed(() => groupPreflight(props.preflight))
const ready = computed(() => Boolean(props.preflight?.ready && !props.preflightStale))
const estimate = computed(() => (props.preflight?.estimate || {}) as Record<string, unknown>)
const templateCandidates = computed(() => Array.isArray(estimate.value.template_candidates) ? estimate.value.template_candidates as Array<Record<string, unknown>> : [])
const checks = computed(() => Array.isArray(props.preflight?.checks) ? props.preflight!.checks as Array<Record<string, unknown>> : [])
const passedChecksCount = computed(() => checks.value.filter(c => ['ready', 'pass', 'succeeded'].includes(String(c.status || ''))).length)
const hasRisks = computed(() => groups.value.risks.length > 0)

const capacityLower = computed(() => Number(estimate.value.lower_bytes || estimate.value.bundle_bytes || 0))
const capacityUpper = computed(() => Number(estimate.value.estimated_guest_need_bytes || estimate.value.upper_bytes || estimate.value.bundle_bytes || 0))

function setMode(mode: string) {
  emit('patch', { deploy_mode: mode })
}

function onNonWebChange(checked: boolean) {
  emit('patch', { non_web: checked, endpoint_policy: checked ? 'none' : 'required' })
}

function addEntrypoint(template: Record<string, unknown> = {}) {
  const port = Number(template.port || 8080)
  if (props.draft.entrypoints.some(e => Number(e.port) === port)) return
  emit('patch', {
    entrypoints: [...props.draft.entrypoints, {
      name: String(template.name || '应用入口'), port,
      protocol: String(template.protocol || 'http'), path: String(template.path || '/'), required: true,
    }],
  })
}

function updateEntrypoint(index: number, key: string, value: unknown) {
  const next = props.draft.entrypoints.map((ep, i) => i === index ? { ...ep, [key]: value } : ep)
  emit('patch', { entrypoints: next })
}

function removeEntrypoint(index: number) {
  emit('patch', { entrypoints: props.draft.entrypoints.filter((_, i) => i !== index) })
}

function addCommand() {
  emit('patch', {
    commands: [...props.draft.commands, {
      name: `步骤 ${props.draft.commands.length + 1}`, command: '', cwd: '', run_as: 'guest',
      timeout_seconds: 600, expected_exit_code: 0, required: true,
    }],
  })
}

function updateCommand(index: number, key: string, value: unknown) {
  emit('patch', { commands: props.draft.commands.map((c, i) => i === index ? { ...c, [key]: value } : c) })
}

function removeCommand(index: number) {
  emit('patch', { commands: props.draft.commands.filter((_, i) => i !== index) })
}

function moveCommand(index: number, delta: number) {
  const list = [...props.draft.commands]
  const target = index + delta
  if (target < 0 || target >= list.length) return
  const [item] = list.splice(index, 1)
  list.splice(target, 0, item)
  emit('patch', { commands: list })
}

function blockerStep(row: Record<string, unknown>): number | null {
  const code = String(row.code || row.key || row.action || '')
  if (/snapshot|environment|profile|os_|node|template|image/.test(code)) return 1
  if (/bundle|artifact|product|version|file|upload|compose|script/.test(code)) return 2
  return null
}

function blockerActionText(row: Record<string, unknown>): string {
  const action = String(row.action || '')
  if (action.startsWith('admin_')) return '由平台管理员在系统管理中补齐后点击「重新预检」'
  const step = blockerStep(row)
  if (step === 1) return '去第 1 步检查目标环境'
  if (step === 2) return '去第 2 步完善软件交付'
  return ''
}

function provenanceText(rule: Record<string, unknown>): string {
  const provList = Array.isArray(props.preflight?.rule_provenance) ? (props.preflight!.rule_provenance as Array<Record<string, unknown>>) : []
  const hit = provList.find(p => String(p.rule_id) === String(rule.id))
  if (hit) {
    const scopeText = String(hit.scope || '') === 'delivery_target_compatibility' || String(hit.scope || '').includes('consistency')
      ? '客户画像/目标一致性约束' : (String(hit.scope || '') || '适用范围未标')
    const conf = hit.confidence !== undefined ? ` · 置信度 ${Math.round(Number(hit.confidence) * 100)}%` : ''
    return `${hit.source || '来源未标'} · ${scopeText}${conf}`
  }
  if (rule.source || rule.scope) return `${rule.source || '来源未标'} · ${rule.scope || ''}`
  return String(rule.rationale || rule.note || '候选规则依据')
}
</script>

<template>
  <div class="deploy-confirm-wrap" data-testid="deploy-confirm-step">
    <div class="dc-main v4-page-stack">
      <section class="v4-card dc-section" aria-labelledby="deploy-mode-title">
        <header class="sec-head">
          <div><h2 id="deploy-mode-title">安装与验证方式</h2><p class="muted small">四种方式统一入口，均绑定同一验证工作区；推荐项由自动分析给出，可直接调整。</p></div>
          <span v-if="suggestedMode" class="v4-tag" data-tone="active">建议：{{ MODE_LABELS[suggestedMode] || suggestedMode }}</span>
        </header>

        <div class="mode-grid" role="group" aria-label="统一安装方式">
          <button type="button" class="mode-card" :aria-pressed="draft.deploy_mode === 'docker_compose'" data-testid="mode-docker_compose" @click="setMode('docker_compose')">
            <strong>Compose/镜像（自动）</strong><span>离线加载镜像归档，按 Compose 启动并检查健康状态</span>
          </button>
          <button type="button" class="mode-card" :aria-pressed="draft.deploy_mode === 'script'" data-testid="mode-script" @click="setMode('script')">
            <strong>上传脚本（自动）</strong><span>执行交付包内 install.sh 等安装脚本（脚本自管 Docker 时不重复安装）</span>
          </button>
          <button type="button" class="mode-card" :aria-pressed="draft.deploy_mode === 'commands'" data-testid="mode-commands" @click="setMode('commands')">
            <strong>粘贴命令（自动）</strong><span>按明确的命令步骤自动在隔离 Guest 内顺序执行</span>
          </button>
          <button type="button" class="mode-card" :aria-pressed="draft.deploy_mode === 'manual'" data-testid="mode-manual" @click="setMode('manual')">
            <strong>手工终端（探索/诊断）</strong><span>备好环境与文件后停在终端，人工安装并记录过程，可提炼配方</span>
          </button>
        </div>

        <div v-if="draft.deploy_mode === 'docker_compose'" class="mode-form" data-testid="form-compose">
          <label>Compose 文件
            <select :value="draft.compose_file" data-testid="compose-file-select" @change="emit('patch', { compose_file: selectVal($event) })">
              <option value="">请选择交付包内 Compose 文件</option>
              <option v-for="row in composeOptions" :key="String(row.logical_path)" :value="row.logical_path">{{ row.logical_path }}</option>
              <option v-if="draft.compose_file && !composeOptions.some(r => r.logical_path === draft.compose_file)" :value="draft.compose_file">{{ draft.compose_file }}</option>
            </select>
          </label>
          <label>环境变量文件（可选）
            <select :value="draft.env_file" @change="emit('patch', { env_file: selectVal($event) })">
              <option value="">不使用 .env 文件</option>
              <option v-for="row in envOptions" :key="String(row.logical_path)" :value="row.logical_path">{{ row.logical_path }}</option>
              <option v-if="draft.env_file && !envOptions.some(r => r.logical_path === draft.env_file)" :value="draft.env_file">{{ draft.env_file }}</option>
            </select>
          </label>
          <label>Compose 项目名（可选）<input :value="draft.compose_project_name" maxlength="48" @input="emit('patch', { compose_project_name: inputVal($event) })" /></label>
          <p class="muted small">离线策略：<code>--pull never --no-build</code>，平台逐个核对镜像架构，缺失镜像先阻断不隐式联网拉取。</p>
        </div>

        <div v-else-if="draft.deploy_mode === 'script'" class="mode-form form-3col" data-testid="form-script">
          <label>安装脚本文件
            <select :value="draft.script_path" data-testid="script-file-select" @change="emit('patch', { script_path: selectVal($event) })">
              <option value="">请选择交付包内脚本</option>
              <option v-for="row in scriptOptions" :key="String(row.logical_path)" :value="row.logical_path">{{ row.logical_path }}</option>
              <option v-if="draft.script_path && !scriptOptions.some(r => r.logical_path === draft.script_path)" :value="draft.script_path">{{ draft.script_path }}</option>
            </select>
          </label>
          <label>解释器
            <select :value="draft.interpreter" @change="emit('patch', { interpreter: selectVal($event) })">
              <option value="bash">bash</option><option value="sh">sh</option><option value="python3">python3</option><option value="direct">直接执行（校验权限与 shebang）</option>
            </select>
          </label>
          <label>执行身份
            <select :value="draft.script_run_as" @change="emit('patch', { script_run_as: selectVal($event) })">
              <option value="guest">guest（推荐，按需 sudo）</option><option value="root">Guest root</option>
            </select>
          </label>
          <label>参数（可选）<input :value="draft.script_args" maxlength="1000" placeholder="例如：--mode silent" @input="emit('patch', { script_args: inputVal($event) })" /></label>
          <label>相对工作目录（可选）<input :value="draft.script_cwd" maxlength="256" placeholder="如 install" @input="emit('patch', { script_cwd: inputVal($event) })" /></label>
          <label>超时（秒）<input :value="draft.script_timeout_seconds" type="number" min="1" max="7200" @input="emit('patch', { script_timeout_seconds: numVal($event) })" /></label>
          <label>systemd 服务名（可选）<input :value="draft.service" maxlength="120" placeholder="如 myapp.service" @input="emit('patch', { service: inputVal($event) })" /></label>
        </div>

        <div v-else-if="draft.deploy_mode === 'commands'" class="mode-form" data-testid="form-commands">
          <div v-for="(cmd, index) in draft.commands" :key="index" class="cmd-row">
            <div class="cmd-top">
              <input :value="cmd.name" aria-label="步骤名称" maxlength="128" @input="updateCommand(index, 'name', inputVal($event))" />
              <select :value="cmd.run_as" aria-label="执行身份" @change="updateCommand(index, 'run_as', selectVal($event))"><option value="guest">guest</option><option value="root">root</option></select>
              <input :value="cmd.timeout_seconds" type="number" min="1" max="7200" class="timeout-input" aria-label="超时秒" @input="updateCommand(index, 'timeout_seconds', numVal($event))" />
              <button type="button" class="link-btn" :disabled="index === 0" @click="moveCommand(index, -1)">上移</button>
              <button type="button" class="link-btn" :disabled="index === draft.commands.length - 1" @click="moveCommand(index, 1)">下移</button>
              <button type="button" class="link-btn danger" @click="removeCommand(index)"><Trash2 :size="13" />删除</button>
            </div>
            <textarea :value="cmd.command" rows="2" maxlength="8000" placeholder="在隔离 Guest 中执行的命令（用户确认授权）" aria-label="命令内容" @input="updateCommand(index, 'command', inputVal($event))" />
            <div class="cmd-sub">
              <input :value="cmd.cwd" placeholder="相对工作目录（可选，如 /opt/vvp-app）" aria-label="工作目录" @input="updateCommand(index, 'cwd', inputVal($event))" />
              <label class="inline-check"><input type="checkbox" :checked="cmd.required" @change="updateCommand(index, 'required', ($event.target as HTMLInputElement).checked)" />必须成功</label>
            </div>
          </div>
          <button type="button" class="add-btn" data-testid="add-command-btn" @click="addCommand"><Plus :size="14" />添加命令步骤</button>
        </div>

        <div v-else-if="draft.deploy_mode === 'manual'" class="mode-form">
          <p class="muted manual-note">确认后平台会创建隔离环境、复采比对并把交付文件传到 Guest，然后停在「等待手工安装」。你将在本任务详情页的「终端」与「文件」标签中安装、启动和检查，完成后执行复检，也可提炼为可重放配方。</p>
        </div>

        <div v-if="draft.deploy_mode && draft.deploy_mode !== 'commands'" class="nonweb-box">
          <label class="inline-check strong-check">
            <input type="checkbox" :checked="draft.non_web" data-testid="non-web-toggle" @change="onNonWebChange(($event.target as HTMLInputElement).checked)" />
            非 Web 应用（无浏览器入口，以命令/自动检查与业务验收为准，不提示“可直接访问”）
          </label>
        </div>

        <div v-if="!draft.non_web && draft.deploy_mode" class="endpoint-editor" data-testid="endpoint-editor">
          <div class="row-between">
            <strong>应用入口声明 <small class="muted">（部署后分层探测：监听 → HTTP → 健康 → 中继/网关；非健康不误报）</small></strong>
            <button type="button" class="add-btn" @click="addEntrypoint()"><Plus :size="14" />添加应用入口</button>
          </div>
          <div v-if="suggestedEndpoints.length" class="suggest-strip">
            <span class="muted small">分析建议：</span>
            <button v-for="s in suggestedEndpoints" :key="Number(s.port)" type="button" class="suggest-chip" @click="addEntrypoint(s)">
              {{ s.name || '入口' }} :{{ s.port }}{{ s.path || '/' }}
            </button>
          </div>
          <div v-for="(ep, index) in draft.entrypoints" :key="index" class="ep-row">
            <input :value="ep.name" aria-label="入口名称" placeholder="名称" @input="updateEntrypoint(index, 'name', inputVal($event))" />
            <input :value="ep.port" type="number" min="1" max="65535" class="port-input" aria-label="端口" @input="updateEntrypoint(index, 'port', numVal($event))" />
            <select :value="ep.protocol" aria-label="协议" @change="updateEntrypoint(index, 'protocol', selectVal($event))"><option value="http">http</option><option value="https">https</option></select>
            <input :value="ep.path" aria-label="路径" placeholder="/" @input="updateEntrypoint(index, 'path', inputVal($event))" />
            <label class="inline-check" title="必需入口失败时不得报告整体可直接访问"><input type="checkbox" :checked="ep.required !== false" @change="updateEntrypoint(index, 'required', ($event.target as HTMLInputElement).checked)" />必需</label>
            <button type="button" class="link-btn danger" aria-label="移除入口" @click="removeEntrypoint(index)"><Trash2 :size="13" /></button>
          </div>
          <p v-if="!draft.entrypoints.length" class="muted small">未声明入口时，除非标记为非 Web 应用，否则入口阶段会明确阻断而不会提示可直接访问。</p>
        </div>

        <details class="adv-details">
          <summary>高级设置：复用已发布方案与环境有效期</summary>
          <div class="adv-body">
            <label>复用已发布部署方案（可选）
              <select :value="draft.recipe_id ?? ''" :disabled="recipeBusy" data-testid="recipe-select" @change="emit('recipe-selected', ($event.target as HTMLSelectElement).value ? Number(($event.target as HTMLSelectElement).value) : null)">
                <option value="">不套用已有方案（按所选方式生成）</option>
                <option v-for="r in recipes" :key="Number(r.id)" :value="Number(r.id)">#{{ r.id }} {{ r.name }} · {{ r.mode }}/{{ (r.spec as Record<string, unknown>)?.install_strategy || '—' }}</option>
              </select>
            </label>
            <label>环境有效期（小时）<input :value="draft.ttl_hours" type="number" min="1" max="720" @input="emit('patch', { ttl_hours: numVal($event) })" /></label>
          </div>
        </details>
      </section>

      <!-- 预检结果 -->
      <section class="v4-card dc-section" aria-labelledby="preflight-title" data-testid="preflight-panel">
        <header class="sec-head">
          <div><h2 id="preflight-title">就绪预检与确认依据</h2><p class="muted small">草稿变更会自动使旧预检失效并触发重新检查；只显示当前仍存在的阻断/风险项。</p></div>
          <button type="button" :disabled="preflightBusy" data-testid="rerun-preflight-btn" @click="emit('run-preflight')">
            <RefreshCw :size="14" aria-hidden="true" />{{ preflightBusy ? '正在预检…' : '重新预检' }}
          </button>
        </header>

        <div class="status-banner" :data-state="preflightBusy ? 'loading' : (ready ? 'ready' : (preflight ? 'blocked' : 'none'))" role="status">
          <LoaderCircle v-if="preflightBusy" :size="18" class="motion-spin" aria-hidden="true" />
          <CircleCheck v-else-if="ready" :size="18" aria-hidden="true" />
          <CircleAlert v-else :size="18" aria-hidden="true" />
          <div>
            <strong v-if="preflightBusy && preflightStale">草稿已修改，正在重新预检…</strong>
            <strong v-else-if="ready">预检就绪：可以确认并开始部署验证</strong>
            <strong v-else-if="preflight">预检未就绪：{{ groups.blockers.length }} 个阻断项{{ groups.risks.length ? `，${groups.risks.length} 个风险项` : '' }}</strong>
            <strong v-else>尚未获得有效预检结果</strong>
            <p class="small">草稿修订 #{{ (preflight as Record<string, unknown> | null)?.draft_revision ?? '—' }}；确认提交时服务端会在行锁内再次核验草稿与证据指纹。</p>
          </div>
        </div>
        <p v-if="preflightError" class="inline-error" role="alert">{{ preflightError }}</p>
        <p v-if="startError" class="inline-error" role="alert">{{ startError }}</p>

        <div v-if="groups.blockers.length" class="group-block blocker-group" role="alert" data-testid="blocker-group">
          <h3>阻断项（必须处理后重检）<span class="count-pill">{{ groups.blockers.length }}</span></h3>
          <div v-for="(b, i) in groups.blockers" :key="i" class="item-card bad">
            <strong>{{ b.label }}</strong>
            <p v-if="b.detail">{{ b.detail }}</p>
            <div class="item-foot">
              <code>{{ b.code || b.key || '' }}</code>
              <button v-if="blockerStep(b)" type="button" class="link-btn" @click="emit('go-step', blockerStep(b)!)">{{ blockerActionText(b) }}</button>
              <span v-else class="muted small">{{ blockerActionText(b) }}</span>
            </div>
          </div>
        </div>

        <div v-if="groups.risks.length || ((preflight?.unverified_facts as unknown[]) || []).length" class="group-block risk-group" data-testid="risk-group">
          <h3>风险与待确认项<span class="count-pill">{{ groups.risks.length }}</span></h3>
          <div v-for="(r, i) in groups.risks" :key="i" class="item-card warn">
            <strong>{{ r.label }}</strong><p v-if="r.detail">{{ r.detail }}</p>
          </div>
          <ul v-if="((preflight?.unverified_facts as Array<Record<string, unknown>> | undefined) || []).length" class="unverified-list">
            <li v-for="(u, i) in ((preflight?.unverified_facts as Array<Record<string, unknown>>) || [])" :key="i">未验证事实：{{ JSON.stringify(u) }}</li>
          </ul>
          <label class="ack-row" data-testid="risk-ack-row">
            <input type="checkbox" :checked="acknowledgeRisks" data-testid="risk-ack-checkbox" @change="emit('update:acknowledgeRisks', ($event.target as HTMLInputElement).checked)" />
            <span>我已阅读并确认知悉上述风险项（确认行为与风险标记将写入审计）</span>
          </label>
        </div>

        <div v-if="preflight" class="passed-summary">
          <span class="v4-tag" :data-tone="passedChecksCount > 0 ? 'good' : 'warn'">已通过检查 {{ passedChecksCount }} 项</span>
          <span v-if="!groups.blockers.length && !groups.risks.length" class="muted small">当前没有额外阻断或风险提示</span>
        </div>

        <details v-if="checks.length" class="adv-details">
          <summary>查看全部 {{ checks.length }} 项预检明细</summary>
          <ul class="check-list">
            <li v-for="(c, i) in checks" :key="i"><StatusBadge :status="String(c.status || '').toUpperCase()" :label="String({ ready: '就绪', missing: '缺少', blocked: '阻断', needs_review: '待确认' }[String(c.status || '')] || c.status || '—')" /><div><strong>{{ c.label }}</strong><p v-if="c.detail" class="muted small">{{ c.detail }}</p></div></li>
          </ul>
        </details>

        <details v-if="((preflight?.contract as Record<string, unknown> | undefined)?.rules as unknown[] || []).length" class="adv-details">
          <summary>候选兼容性规则与来源（{{ ((preflight?.contract as Record<string, unknown>)?.rules as unknown[])?.length }} 条，确认时发布并记录依据）</summary>
          <div class="data-table v4-local-scroll">
            <table>
              <thead><tr><th>规则</th><th>事实</th><th>期望</th><th>级别</th><th>来源/适用范围</th></tr></thead>
              <tbody>
                <tr v-for="(rule, idx) in (((preflight?.contract as Record<string, unknown>)?.rules || []) as Array<Record<string, unknown>>)" :key="idx">
                  <td>{{ rule.title || rule.id }}</td><td><code>{{ rule.fact_key }}</code></td><td><code>{{ JSON.stringify(rule.expected) }}</code></td><td>{{ rule.severity }}</td>
                  <td class="muted small">{{ provenanceText(rule) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </details>
      </section>
    </div>

    <!-- 右侧固定摘要（窄屏自动堆叠） -->
    <aside class="v4-sticky-aside v4-card summary-aside" data-testid="confirm-summary-aside" aria-label="提交摘要">
      <h3>确认摘要</h3>
      <dl class="sum-dl">
        <div><dt>目标环境</dt><dd>{{ envLabel || '未选择（诊断模式）' }}</dd></div>
        <div><dt>交付集合</dt><dd>{{ productLabel || (draft.bundle_id ? '交付 #' + draft.bundle_id : '未绑定') }}<small v-if="bundleFiles.length" class="block muted">{{ bundleFiles.length }} 个文件</small></dd></div>
        <div><dt>包大小</dt><dd>{{ estimate.bundle_bytes ? formatBytes(Number(estimate.bundle_bytes)) : '待预检估算' }}</dd></div>
        <div><dt>空间估算区间</dt><dd>{{ capacityLower ? `${formatBytes(capacityLower)} ~ ${formatBytes(capacityUpper)}` : '待预检估算' }}<small class="block muted">估算区间非精确承诺，未知因子见详情</small></dd></div>
        <div><dt>复现路线</dt><dd>{{ ((preflight?.plan as Record<string, unknown>)?.route) || '待预检' }} · 节点 {{ (preflight?.plan as Record<string, unknown>)?.selected_node_id || '自动' }}</dd></div>
        <div><dt>入口策略</dt><dd>{{ draft.non_web ? '非 Web（不检查 Web 入口）' : `${draft.entrypoints.length} 个声明入口（必需 ${draft.entrypoints.filter(e => e.required !== false).length} 个）` }}</dd></div>
      </dl>

      <label v-if="templateCandidates.length" class="aside-label">环境模板
        <select :value="draft.template_id || ''" data-testid="aside-template-select" @change="emit('patch', { template_id: ($event.target as HTMLSelectElement).value ? Number(($event.target as HTMLSelectElement).value) : null })">
          <option value="">自动匹配模板</option>
          <option v-for="t in templateCandidates" :key="Number(t.id)" :value="Number(t.id)" :disabled="t.eligible === false || t.disk_ok === false">
            #{{ t.id }} {{ t.name }}（{{ t.vcpu }}C/{{ t.memory_mb }}M/{{ t.disk_gb }}G）
          </option>
        </select>
      </label>

      <label v-if="nodeOptions.length || draft.node_id" class="aside-label">执行节点（可选）
        <select :value="draft.node_id || ''" data-testid="aside-node-select" @change="emit('patch', { node_id: ($event.target as HTMLSelectElement).value ? Number(($event.target as HTMLSelectElement).value) : null })">
          <option value="">自动选择满足能力的节点</option>
          <option v-for="n in nodeOptions" :key="Number(n.id)" :value="Number(n.id)">
            #{{ n.id }} {{ n.name || ('节点 ' + n.id) }}{{ n.backend ? ' · ' + String(n.backend).toUpperCase() : '' }}{{ n.status ? ' · ' + n.status : '' }}
          </option>
          <option v-if="draft.node_id && !nodeOptions.some(n => Number(n.id) === Number(draft.node_id))" :value="Number(draft.node_id)">已指定节点 #{{ draft.node_id }}</option>
        </select>
      </label>

      <label class="aside-label">确认说明（写入审计）
        <textarea :value="confirmNote" rows="2" maxlength="2000" placeholder="例如：按客户环境与交付集合确认使用 Compose 离线方案" @input="emit('update:confirmNote', inputVal($event))" />
      </label>

      <div class="aside-status-line">
        <StatusBadge v-if="ready" status="SUCCEEDED" label="预检有效且就绪" />
        <StatusBadge v-else-if="preflightBusy" status="RUNNING" label="预检更新中" />
        <StatusBadge v-else status="NEEDS_REVIEW" label="确认前将自动重检" />
      </div>

      <button v-if="canConfirmRole" type="button" class="primary confirm-btn" :disabled="starting || preflightBusy" data-testid="confirm-start-btn" @click="emit('submit')">
        <Play :size="15" aria-hidden="true" />{{ starting ? '正在确认并提交…' : '确认方案并开始部署验证' }}
      </button>
      <p v-else class="muted small">当前角色可保存草稿与查看预检；确认提交需要工程师或管理员权限。</p>
      <p class="muted tiny-note">一次确认即进入后台队列，关闭浏览器不中断；双击/网络重试通过幂等键复用同一执行尝试。</p>
    </aside>
  </div>
</template>

<style scoped>
.deploy-confirm-wrap { display: grid; grid-template-columns: minmax(0, 1fr) minmax(280px, 330px); gap: 16px; align-items: start; }
@media (max-width: 1150px) { .deploy-confirm-wrap { grid-template-columns: 1fr; } .v4-sticky-aside { position: static; } }
.dc-section { display: grid; gap: 12px; padding: 16px 18px; }
.sec-head { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 10px; align-items: flex-start; }
.sec-head h2 { font-size: 16px; margin-bottom: 4px; }
.small { font-size: 12px; }
.mode-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(200px, 100%), 1fr)); gap: 10px; }
.mode-card { display: grid; gap: 5px; text-align: left; padding: 11px 12px; background: var(--panel); border: 1px solid var(--line); border-radius: 6px; cursor: pointer; min-height: 78px; }
.mode-card strong { font-size: 13.5px; color: var(--text); }
.mode-card span { font-size: 12px; color: var(--muted); line-height: 1.45; }
.mode-card[aria-pressed="true"] { border-color: var(--brand); background: var(--brand-soft); box-shadow: inset 0 0 0 1px var(--brand); }
.mode-form { border-top: 1px solid var(--line); padding-top: 12px; display: grid; gap: 10px; }
.form-3col { grid-template-columns: repeat(auto-fit, minmax(min(210px, 100%), 1fr)); }
.mode-form label, .adv-body label { display: grid; gap: 4px; font-size: 12.5px; }
.mode-form input, .mode-form select, .mode-form textarea { font-size: 12.5px; }
.manual-note { font-size: 13px; line-height: 1.6; }
.nonweb-box { border-top: 1px solid var(--line); padding-top: 10px; }
.inline-check { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; font-weight: 400; }
.strong-check { font-size: 12.5px; font-weight: 550; color: var(--text); }
.cmd-row { border: 1px solid var(--line); border-radius: 5px; padding: 8px; display: grid; gap: 6px; }
.cmd-top { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.cmd-top input:first-child { flex: 1; min-width: 140px; }
.timeout-input { width: 90px; }
.cmd-sub { display: flex; gap: 12px; align-items: center; }
.cmd-sub input { flex: 1; }
.link-btn { border: 0; background: transparent; color: var(--brand-text); cursor: pointer; display: inline-flex; align-items: center; gap: 3px; font-size: 12px; padding: 2px 5px; }
.link-btn.danger { color: var(--fail); }
.add-btn { justify-self: start; min-height: 32px; font-size: 12px; display: inline-flex; align-items: center; gap: 4px; }
.endpoint-editor { border-top: 1px solid var(--line); padding-top: 10px; display: grid; gap: 8px; }
.row-between { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; font-size: 13px; }
.suggest-strip { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.suggest-chip { min-height: 28px; font-size: 12px; padding: 2px 8px; background: var(--brand-soft); color: var(--brand-text); border-color: var(--brand-line); }
.ep-row { display: grid; grid-template-columns: minmax(90px, 1.2fr) 88px 86px minmax(80px, 1fr) auto auto; gap: 6px; align-items: center; }
@media (max-width: 760px) { .ep-row { grid-template-columns: 1fr 80px 80px; } }
.adv-details { border: 1px solid var(--line); border-radius: 5px; padding: 8px 10px; }
.adv-details summary { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--brand-text); }
.adv-body { padding-top: 10px; display: grid; grid-template-columns: 1fr 180px; gap: 10px; }
.status-banner { display: flex; align-items: flex-start; gap: 10px; padding: 10px 12px; border-radius: 6px; background: var(--panel-muted); border: 1px solid var(--line); font-size: 13px; }
.status-banner[data-state="ready"] { background: var(--pass-soft); color: var(--pass); border-color: var(--pass-line); }
.status-banner[data-state="blocked"] { background: var(--fail-soft); color: var(--fail); border-color: var(--fail-line); }
.status-banner[data-state="loading"] { background: var(--brand-soft); color: var(--brand-text); border-color: var(--brand-line); }
.status-banner p { margin: 2px 0 0; color: var(--text); }
.group-block { display: grid; gap: 8px; }
.group-block h3 { font-size: 13.5px; display: flex; align-items: center; gap: 8px; }
.count-pill { background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 0 7px; font-size: 11px; }
.item-card { border: 1px solid var(--line); border-radius: 5px; padding: 8px 10px; font-size: 12.5px; display: grid; gap: 4px; }
.item-card.bad { border-left: 3px solid var(--fail); }
.item-card.warn { border-left: 3px solid var(--warn); background: var(--warn-soft); }
.item-card p { margin: 0; color: var(--text); }
.item-foot { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; align-items: center; font-size: 11px; color: var(--muted); }
.ack-row { display: flex; align-items: flex-start; gap: 8px; font-size: 12.5px; font-weight: 500; background: var(--warn-soft); padding: 8px 10px; border-radius: 5px; color: var(--warn); }
.unverified-list { margin: 0; padding-left: 18px; font-size: 12px; color: var(--warn); }
.passed-summary { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
.check-list { list-style: none; margin: 8px 0 0; padding: 0; display: grid; gap: 6px; }
.check-list li { display: flex; align-items: flex-start; gap: 8px; font-size: 12.5px; }
.summary-aside { display: grid; gap: 12px; padding: 14px; }
.summary-aside h3 { font-size: 15px; }
.sum-dl { display: grid; gap: 8px; margin: 0; font-size: 12.5px; }
.sum-dl div { border-bottom: 1px dashed var(--line); padding-bottom: 6px; }
.sum-dl dt { color: var(--muted); font-size: 11.5px; margin-bottom: 2px; }
.sum-dl dd { margin: 0; font-weight: 550; color: var(--text); overflow-wrap: anywhere; }
.block { display: block; font-weight: 400; }
.aside-label { display: grid; gap: 4px; font-size: 12px; }
.aside-status-line { display: flex; gap: 6px; }
.confirm-btn { width: 100%; min-height: 42px; font-size: 14px; font-weight: 650; justify-content: center; }
.tiny-note { font-size: 11.5px; line-height: 1.45; }

</style>

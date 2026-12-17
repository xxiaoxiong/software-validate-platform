<script setup>
import { computed, onMounted, ref } from 'vue'
import { ArrowRight, Boxes, ChevronRight, CircleCheck, CircleDashed, Database, HardDrive, Plus, RefreshCw, Server } from '@lucide/vue'
import { RouterLink } from 'vue-router'
import { api } from '../api'
import { errorMessage, formatTime, jobLabel } from '../app/presentation'
import PageHeader from '../components/ui/PageHeader.vue'
import DataTable from '../components/ui/DataTable.vue'
import StatePanel from '../components/ui/StatePanel.vue'
import StatusBadge from '../components/ui/StatusBadge.vue'

const props = defineProps({ projectId: Number, user: Object, projectRole: String })
const data = ref(null)
const extras = ref({})
const loading = ref(false)
const error = ref('')
const admin = computed(() => props.user?.role === 'admin')
const mayStart = computed(() => ['admin', 'engineer', 'delivery'].includes(props.user?.role) &&
  ['admin', 'engineer', 'delivery'].includes(props.projectRole))
const metrics = computed(() => {
  const jobs = data.value?.job_counts || {}
  const tasks = data.value?.validation_counts || {}
  return [
    { label: '运行中', value: jobs.RUNNING ?? 0, target: 'jobs', query: { status: 'RUNNING' }, tone: 'active' },
    { label: '待验收', value: tasks.pending_acceptance, target: 'wizard', query: { pending_acceptance: 'true' }, tone: 'warn' },
    { label: '阻断验证', value: tasks.blocked, target: 'wizard', query: { status: 'BLOCKED' }, tone: 'bad' },
    { label: '失败任务', value: jobs.FAILED ?? 0, target: 'jobs', query: { status: 'FAILED' }, tone: 'bad' },
  ]
})
const readiness = computed(() => {
  const counts = data.value?.counts || {}
  return [
    { title: '执行节点', icon: Server, amount: extras.value.nodes?.filter(n => n.status === 'ONLINE' && n.enabled).length,
      unit: '台可接单节点', target: admin.value ? 'admin' : '', hint: admin.value ? '查看能力与同步记录' : '由管理员维护' },
    { title: '系统镜像', icon: HardDrive, amount: extras.value.images?.filter(image => image.verified).length,
      unit: '个标记已验证', target: admin.value ? 'admin' : '', hint: '还需核对节点与镜像' },
    { title: '环境快照', icon: Database, amount: counts.snapshots, unit: '份快照', target: 'environments', hint: '导入报告或查看事实' },
    { title: '软件资产', icon: Boxes, amount: counts.published_recipes, unit: '个已发布配方', target: 'products',
      hint: counts.artifacts == null ? '查看制品、契约和配方' : `${counts.artifacts} 个已登记制品` },
  ]
})

async function load() {
  if (loading.value) return
  loading.value = true
  error.value = ''
  const settle = promise => promise.catch(() => null)
  try {
    const [overview, nodes, images] = await Promise.all([
      api.dashboard(props.projectId), admin.value ? settle(api.nodes()) : null,
      settle(api.images(props.projectId)),
    ])
    data.value = overview
    extras.value = { nodes, images }
  } catch (failure) {
    if (failure.name !== 'AbortError') error.value = failure.message
  } finally {
    loading.value = false
  }
}

function quota(key, unit = '') {
  const limit = data.value?.project_quota?.[key]
  return limit == null ? '未设项目上限' : `项目上限 ${limit}${unit ? ` ${unit}` : ''}`
}

onMounted(load)
</script>

<template>
  <div>
    <PageHeader title="总览" description="准备验证资源，跟踪执行进度并查看最新报告。">
      <template #actions>
        <button type="button" :disabled="loading" @click="load"><RefreshCw :size="15" />刷新</button>
        <RouterLink v-if="mayStart" class="button primary" :to="{ name: 'wizard', params: { projectId }, query: { new: '1' } }">
          <Plus :size="16" aria-hidden="true" /> 新建验证任务
        </RouterLink>
      </template>
    </PageHeader>

    <StatePanel v-if="error" kind="error" title="总览加载失败" :detail="error"><button @click="load">重试</button></StatePanel>
    <StatePanel v-else-if="!data && loading" kind="loading" title="正在读取项目状态" />

    <template v-if="data">
      <section class="surface readiness" aria-labelledby="prepare-heading">
        <header class="section-heading"><div><h2 id="prepare-heading">验证准备</h2><p>从客户快照和软件资产开始，确认可以分配执行资源。</p></div></header>
        <div class="readiness-grid">
          <component v-for="item in readiness" :key="item.title" :is="item.target ? RouterLink : 'div'" class="readiness-item"
            :to="item.target ? { name: item.target, params: { projectId } } : undefined">
            <div class="readiness-icon"><component :is="item.icon" :size="18" aria-hidden="true" /></div>
            <div class="readiness-detail">
              <strong>{{ item.title }}</strong>
              <span>{{ item.amount == null ? '状态不可见' : item.amount + ' ' + item.unit }}</span>
              <small>{{ item.hint }}</small>
            </div>
            <ChevronRight v-if="item.target" :size="16" class="muted" aria-hidden="true" />
          </component>
        </div>
      </section>

      <section class="surface metric-strip" aria-label="项目任务统计">
        <RouterLink v-for="metric in metrics" :key="metric.label" class="metric" :data-tone="metric.tone"
          :to="{ name: metric.target, params: { projectId }, query: metric.query }">
          <span>{{ metric.label }}</span><strong>{{ metric.value ?? '—' }}</strong>
        </RouterLink>
      </section>

      <div class="dashboard-columns">
        <section class="surface">
          <header class="section-heading"><div><h2>最近报告</h2><p>查看报告结论与生成时间</p></div>
            <RouterLink :to="{ name: 'reports', params: { projectId } }">全部报告 <ArrowRight :size="14" aria-hidden="true" /></RouterLink>
          </header>
          <DataTable v-if="data.recent_reports.length" label="最近报告">
            <thead><tr><th scope="col">报告</th><th scope="col">结论</th><th scope="col">生成时间</th></tr></thead>
            <tbody><tr v-for="report in data.recent_reports" :key="report.id">
              <td><RouterLink :to="{ name: 'reports', params: { projectId }, query: { report: report.id } }">{{ report.title || '报告 #' + report.id }}</RouterLink></td>
              <td><StatusBadge :status="report.verdict" /></td>
              <td class="time-cell"><time :datetime="report.created_at">{{ formatTime(report.created_at) }}</time></td>
            </tr></tbody>
          </DataTable>
          <StatePanel v-else title="暂无报告" detail="完成一次验证后，可以在任务中生成报告。" />
        </section>

        <section class="surface">
          <header class="section-heading"><div><h2>最近异常</h2><p>可从错误记录进入任务事件</p></div>
            <RouterLink :to="{ name: 'jobs', params: { projectId } }">任务中心 <ArrowRight :size="14" aria-hidden="true" /></RouterLink>
          </header>
          <ul v-if="data.recent_failures.length" class="activity-list">
            <li v-for="job in data.recent_failures" :key="job.id">
              <div class="activity-title"><RouterLink :to="{ name: 'jobs', params: { projectId, jobId: job.id } }">{{ jobLabel(job.type) }} <code>#{{ job.id }}</code></RouterLink><StatusBadge :status="job.status" /></div>
              <p class="activity-message">{{ errorMessage(job.error) || job.stage || '请查看任务详情。' }}</p>
              <time v-if="job.created_at" :datetime="job.created_at">{{ formatTime(job.created_at) }}</time>
            </li>
          </ul>
          <StatePanel v-else title="暂无异常记录" detail="任务失败、超时或需要人工恢复时会显示在此处。" />
        </section>
      </div>

      <section class="surface nodes-panel">
        <header class="section-heading"><div><h2>执行资源</h2><p>项目预留量来自当前记录，节点容量以最近同步记录为准。</p></div></header>
        <dl class="resource-strip">
          <div><dt>预留 vCPU</dt><dd>{{ data.reservations.vcpu }}<small class="muted quota-limit">{{ quota('vcpu') }}</small></dd></div>
          <div><dt>预留内存</dt><dd>{{ data.reservations.memory_mb }} MiB<small class="muted quota-limit">{{ quota('memory_mb', 'MiB') }}</small></dd></div>
          <div><dt>预留存储</dt><dd>{{ data.reservations.disk_gb }} GiB<small class="muted quota-limit">{{ quota('disk_gb', 'GiB') }}</small></dd></div>
          <div><dt>预留沙箱</dt><dd>{{ data.reserved_sandboxes }}<small class="muted quota-limit">{{ quota('count', '台') }} · 运行中 {{ data.sandbox_states.RUNNING }} 台</small></dd></div>
        </dl>
        <DataTable v-if="extras.nodes?.length" label="执行节点">
          <thead><tr><th scope="col">节点</th><th scope="col">登记状态</th><th scope="col">架构</th><th scope="col">KVM 能力</th>
            <th scope="col">准入上限</th><th scope="col">上次同步采样</th><th scope="col">最后同步</th></tr></thead>
          <tbody><tr v-for="node in extras.nodes" :key="node.id">
            <td><strong>{{ node.name }}</strong></td><td><StatusBadge :status="node.status" /></td><td><code>{{ node.arch }}</code></td>
            <td><span class="cap-label"><component :is="node.capabilities?.kvm ? CircleCheck : CircleDashed" :size="15" aria-hidden="true" />{{ node.capabilities?.kvm ? '已登记' : '未登记' }}</span></td>
            <td v-if="node.capabilities?.limits">{{ node.capabilities.limits.max_vcpu }} vCPU<div class="muted">{{ node.capabilities.limits.max_memory_mb }} MiB</div></td>
            <td v-else class="muted">待同步</td>
            <td v-if="node.capabilities?.logical_cpus != null">{{ node.capabilities.logical_cpus }} 逻辑 CPU
              <div class="muted">可用内存 {{ node.capabilities.mem_available_mib ?? '—' }} MiB</div></td>
            <td v-else class="muted">无采样</td>
            <td class="time-cell"><time :datetime="node.capabilities?.capabilities_synced_at">{{ formatTime(node.capabilities?.capabilities_synced_at) }}</time></td>
          </tr></tbody>
        </DataTable>
        <StatePanel v-else title="未读取执行节点" :detail="admin ? '检查系统管理中的节点与连通性。' : '执行节点详情由管理员查看。'" />
      </section>
      <p class="page-footnote">总览更新时间 <time :datetime="data.updated_at">{{ formatTime(data.updated_at) }}</time></p>
    </template>
  </div>
</template>

<style scoped>
.quota-limit { display: block; font-weight: 400; }
</style>

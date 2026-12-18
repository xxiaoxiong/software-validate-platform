<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { artifactArchitectures } from '../../app/presentation'
import DataTable from '../ui/DataTable.vue'
import StatusBadge from '../ui/StatusBadge.vue'

const props = defineProps({ artifact: { type: Object, required: true } })
defineEmits(['close'])
const area = ref(null)
const analysis = computed(() => props.artifact.analysis || {})
const details = computed(() => analysis.value.details || {})
const architectures = computed(() => artifactArchitectures(props.artifact))
const images = computed(() => details.value.images || [])
const dependencies = computed(() => [...new Set(['needed', 'requires', 'depends', 'pre_depends']
  .flatMap(key => Array.isArray(details.value[key]) ? details.value[key] : []))])
const valid = computed(() => analysis.value.status === 'OK')
const labels = { 'docker-archive': 'Docker 镜像归档', 'oci-image': 'OCI 镜像布局', deb: 'DEB 安装包', rpm: 'RPM 安装包',
  binary: '可执行文件', script: '脚本', compose: 'Docker Compose', tar: 'Tar 归档', 'offline-bundle': '离线部署包', config: '配置文件' }
const format = computed(() => {
  if (details.value.format) return labels[details.value.format] || details.value.format
  if (details.value.machine) return 'ELF'
  return valid.value ? labels[props.artifact.kind] || '未识别' : '未识别'
})

watch(() => props.artifact.id, async () => {
  await nextTick()
  area.value?.focus()
}, { immediate: true })
</script>

<template>
  <section ref="area" class="surface artifact-analysis" aria-labelledby="artifact-analysis-title" tabindex="-1">
    <header class="section-heading">
      <h2 id="artifact-analysis-title">制品分析 · #{{ artifact.id }} {{ artifact.name }}</h2>
      <button type="button" @click="$emit('close')">关闭分析</button>
    </header>
    <dl class="analysis-summary">
      <div><dt>架构</dt><dd>{{ architectures.length ? architectures.join('、') : '未识别' }}</dd></div>
      <div><dt>格式</dt><dd>{{ format }}</dd></div>
      <div><dt>操作系统</dt><dd>{{ analysis.os || '未识别' }}</dd></div>
      <div><dt>静态分析</dt><dd><StatusBadge :status="valid ? 'VERIFIED' : 'UNVERIFIED'" :label="valid ? '已解析' : '待确认'" /></dd></div>
    </dl>
    <section class="analysis-section" aria-labelledby="dependencies-title">
      <h3 id="dependencies-title">依赖摘要</h3>
      <DataTable v-if="images.length" label="镜像平台与层">
        <thead><tr><th scope="col">架构</th><th scope="col">系统</th><th scope="col">变体</th><th scope="col">层数</th></tr></thead>
        <tbody><tr v-for="(image, index) in images" :key="image.digest || index">
          <th scope="row">{{ image.architecture || '未识别' }}</th><td>{{ image.os || '未识别' }}</td>
          <td>{{ image.variant || '—' }}</td><td>{{ image.layers ?? '未识别' }}</td>
        </tr></tbody>
      </DataTable>
      <p v-if="details.interpreter || details.shebang" class="muted">解释器 <code>{{ details.interpreter || details.shebang }}</code></p>
      <ul v-if="dependencies.length" class="dependency-list">
        <li v-for="item in dependencies" :key="item"><code>{{ item }}</code></li>
      </ul>
      <p v-if="!images.length && !dependencies.length && !details.interpreter && !details.shebang" class="muted">静态分析未列出依赖。</p>
    </section>
    <section class="analysis-section" aria-labelledby="artifact-risks-title">
      <h3 id="artifact-risks-title">风险与待确认项</h3>
      <ul v-if="analysis.errors?.length" class="inline-error"><li v-for="(item, index) in analysis.errors" :key="index">{{ item }}</li></ul>
      <ul v-if="analysis.warnings?.length"><li v-for="(item, index) in analysis.warnings" :key="index">{{ item }}</li></ul>
      <p v-if="!analysis.errors?.length && !analysis.warnings?.length" class="muted">当前分析未记录警告。</p>
    </section>
    <details class="analysis-evidence">
      <summary>详细证据</summary>
      <p class="muted">分析器 v{{ analysis.analyzer_version || '未知' }} · SHA-256 <code>{{ artifact.sha256 }}</code></p>
      <pre tabindex="0" aria-label="静态分析明细">{{ JSON.stringify(details, null, 2) }}</pre>
    </details>
  </section>
</template>

<style scoped>
.artifact-analysis { display: grid; gap: var(--space-4); padding: var(--space-4); min-width: 0; }
.artifact-analysis h2 { overflow-wrap: anywhere; }
.analysis-summary { margin: 0; display: grid; grid-template-columns: repeat(auto-fit, minmax(9rem, 1fr)); gap: var(--space-2); }
.analysis-summary > div { padding: var(--space-3); border: 1px solid var(--line); border-radius: var(--r); }
.analysis-summary dt { color: var(--muted); }
.analysis-summary dd { margin: var(--space-1) 0 0; }
.analysis-section { display: grid; gap: var(--space-2); }
.analysis-section > :is(h3, p, ul) { margin: 0; }
.dependency-list { display: flex; flex-wrap: wrap; gap: var(--space-2); list-style: none; padding: 0; }
.dependency-list li { padding: 3px 7px; border: 1px solid var(--line); border-radius: var(--r); overflow-wrap: anywhere; }
.analysis-evidence { padding: var(--space-3); border: 1px solid var(--line); border-radius: var(--r); }
.analysis-evidence p { overflow-wrap: anywhere; }
.analysis-evidence pre { max-height: 25rem; overflow: auto; }
</style>

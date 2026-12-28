<script setup lang="ts">
import { CircleAlert } from '@lucide/vue'
import StatusBadge from '../../components/ui/StatusBadge.vue'
import DiagnosticId from '../../components/ui/DiagnosticId.vue'
import type { FailureViewModel } from './diagnostics'

defineProps<{
  vm: FailureViewModel
  canExport?: boolean
  copiedFeedback?: string
}>()

const emit = defineEmits<{
  copy: []
  'view-diagnostics': []
  export: []
}>()
</script>

<template>
  <section class="surface ws-fail-card" role="alert" data-testid="ws-failure-card">
    <div class="ws-fail-head">
      <div class="ws-fail-title">
        <CircleAlert :size="18" color="var(--fail)" aria-hidden="true" />
        <strong>{{ vm.failureClassLabel }}</strong>
        <span v-if="vm.stageLabel" class="muted">· 阶段：{{ vm.stageLabel }}</span>
      </div>
      <StatusBadge status="FAILED" :label="vm.errorCode || '失败/阻断'" />
    </div>
    <div class="ws-fail-grid">
      <div><span>错误码</span><code>{{ vm.errorCode || '未提供' }}</code></div>
      <div><span>失败阶段</span><strong>{{ vm.stageLabel || '未指明' }}</strong></div>
      <div><span>可恢复性</span><strong>{{ vm.recoverable ? '可尝试恢复动作' : '需人工核对或新建尝试' }}</strong></div>
    </div>
    <p v-if="vm.message" style="margin: 0">{{ vm.message }}</p>
    <p v-if="vm.recoveryHint" class="muted" style="margin: 0">恢复建议：{{ vm.recoveryHint }}</p>

    <div class="ws-diag-box" data-testid="ws-diag-box">
      <div class="ws-diag-box-row">
        <strong>诊断 ID（request_id）：</strong>
        <code data-testid="failure-request-id">{{ vm.requestId || '未随错误响应返回（可在诊断时间线查看事件 request_id）' }}</code>
        <DiagnosticId :request-id="vm.requestId" />
      </div>
      <div class="ws-diag-box-row wrap">
        <button type="button" class="primary-soft" data-testid="copy-diagnostics" @click="emit('copy')">复制诊断信息</button>
        <button type="button" @click="emit('view-diagnostics')">查看诊断</button>
        <button v-if="canExport" type="button" data-testid="export-current-attempt" @click="emit('export')">导出当前尝试诊断包</button>
        <span v-if="copiedFeedback" role="status" style="color: var(--pass)">{{ copiedFeedback }}</span>
      </div>
    </div>
  </section>
</template>

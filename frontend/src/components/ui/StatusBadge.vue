<script setup lang="ts">
import { computed } from 'vue'
import { CircleAlert, CircleCheck, CircleDashed, CircleHelp, CirclePause, Loader } from '@lucide/vue'
import { jobStatusLabels } from '../../app/job-status'

const props = defineProps<{ status?: string | null; label?: string }>()
type Kind = 'good' | 'active' | 'bad' | 'warn' | 'neutral' | 'pending'
const states: Record<string, [string, Kind]> = {
  RUNNING: [jobStatusLabels.RUNNING, 'active'], CLAIMED: [jobStatusLabels.CLAIMED, 'active'], CREATING: ['创建中', 'active'],
  QUEUED: [jobStatusLabels.QUEUED, 'pending'], CANCEL_REQUESTED: [jobStatusLabels.CANCEL_REQUESTED, 'pending'], WAITING_USER: [jobStatusLabels.WAITING_USER, 'warn'],
  SUCCEEDED: [jobStatusLabels.SUCCEEDED, 'good'], PASS: ['通过', 'good'], COLLECTED: ['已采集', 'good'], VERIFIED: ['复现已验证', 'good'],
  PASS_IN_SCOPE: ['范围内通过', 'good'], ONLINE: ['在线', 'active'], FAILED: [jobStatusLabels.FAILED, 'bad'],
  FAIL: ['失败', 'bad'], ERROR: ['错误', 'bad'], BLOCKED: ['阻断', 'bad'], CHECKS_FAILED: ['检查失败', 'bad'],
  TIMED_OUT: [jobStatusLabels.TIMED_OUT, 'bad'], NEEDS_MANUAL_RECOVERY: [jobStatusLabels.NEEDS_MANUAL_RECOVERY, 'warn'], INCOMPLETE: ['未完成', 'warn'],
  CONDITIONAL: ['有条件通过', 'warn'], DEGRADED: ['存在复现差异', 'warn'], RISK: ['有风险', 'warn'], WARNING: ['需关注', 'warn'],
  PASS_WITH_RISK: ['通过，有风险', 'warn'], NOT_APPLICABLE: ['不适用', 'neutral'],
  STABLE: ['稳定', 'good'], DRIFT_DETECTED: ['存在漂移', 'warn'], UNKNOWN: ['未知', 'neutral'],
  SKIP: ['已跳过', 'neutral'], NOT_TESTED: ['未测试', 'neutral'], DIFFERENT: ['有差异', 'warn'],
  DRAFT: ['待确认', 'pending'], DRAFT_MANUAL_REVIEW: ['需人工核对', 'warn'], CONFIRMED: ['已确认', 'good'], SIGNED: ['已签验', 'good'],
  UNVERIFIED: ['未验证', 'neutral'], CANCELLED: [jobStatusLabels.CANCELLED, 'neutral'], STOPPED: ['已停止', 'neutral'],
  SUPERSEDED: ['已替换', 'neutral'],
  READY: ['已解析', 'good'], ANALYZED_WITH_WARNINGS: ['解析有警告', 'warn'],
  DELETED: ['已删除', 'neutral'], OFFLINE: ['离线', 'neutral'], DIAGNOSTIC: ['诊断运行', 'warn'],
  ACTIVE: ['可访问', 'good'], REVOKED: ['已撤销', 'neutral'], EXPIRED: ['已过期', 'warn'], REVOKING: ['清理中', 'warn'],
  HTTP_UNHEALTHY: ['HTTP 非健康', 'bad'], AUTH_OR_REDIRECT: ['需认证或跳转', 'warn'],
  NEEDS_REVIEW: ['待复核', 'warn'], FINALIZING: ['校验分析中', 'active'], QUEUED_EXPORT: ['排队导出中', 'pending'],
  SANDBOX_NOT_RUNNING: ['环境未运行', 'warn'], GATEWAY_ERROR: ['通道异常', 'bad'],
  WAITING_ACCEPTANCE: ['待业务验收', 'warn'], LISTEN_LOCAL_ONLY: ['仅本地监听', 'warn'],
  RUNNING_STAGE: ['执行中', 'active'], STALE: ['证据已过期', 'warn'],
}
const icons = { good: CircleCheck, active: Loader, bad: CircleAlert, warn: CircleAlert, neutral: CircleHelp, pending: CirclePause }
const state = computed<[string, Kind]>(() => states[props.status || ''] || [props.status || '未知', 'neutral'])
</script>

<template>
  <span class="status-badge" :data-tone="state[1]" :title="status || undefined">
    <component :is="status ? icons[state[1]] : CircleDashed" :size="13" aria-hidden="true" />
    <span>{{ label || state[0] }}</span>
  </span>
</template>

/** 状态标签纯映射（C07 / V10）：对齐 state-contract.md 与现有投影枚举，不发明后端状态。 */
import { jobStatusLabels } from './job-status'

export type StatusTone = 'good' | 'active' | 'bad' | 'warn' | 'neutral' | 'pending'
export type StatusIconKey = 'spin' | 'check' | 'alert' | 'clock' | 'pause' | 'help' | 'dot' | 'ban'

export interface StatusPresentation {
  label: string
  tone: StatusTone
  iconKey: StatusIconKey
  busy: boolean
}

type Entry = [string, StatusTone, StatusIconKey, boolean?]

const BUSY = true

const TABLE: Record<string, Entry> = {
  // Job / 尝试真实后台执行中（仅 busy=true 旋转）
  RUNNING: [jobStatusLabels.RUNNING, 'active', 'spin', BUSY],
  RUNNING_STAGE: ['执行中', 'active', 'spin', BUSY],
  CLAIMED: [jobStatusLabels.CLAIMED, 'active', 'spin', BUSY],
  CREATING: ['创建中', 'active', 'spin', BUSY],
  FINALIZING: ['校验分析中', 'active', 'spin', BUSY],
  DELETING: ['删除中', 'active', 'spin', BUSY],
  REVOKING: ['清理中', 'active', 'spin', BUSY],
  UPLOADING: ['上传中', 'active', 'spin', BUSY],
  VERIFYING: ['校验中', 'active', 'spin', BUSY],
  ANALYZING: ['分析中', 'active', 'spin', BUSY],
  INSTALLING: ['安装中', 'active', 'spin', BUSY],
  DEPLOYING: ['部署中', 'active', 'spin', BUSY],
  PROBING: ['探测中', 'active', 'spin', BUSY],

  // 排队/等待取消：时钟，绝不旋转
  QUEUED: [jobStatusLabels.QUEUED, 'pending', 'clock'],
  PENDING: ['等待中', 'pending', 'clock'],
  QUEUED_EXPORT: ['排队导出中', 'pending', 'clock'],
  INIT: ['待开始', 'pending', 'clock'],
  CANCEL_REQUESTED: [jobStatusLabels.CANCEL_REQUESTED, 'warn', 'clock'],

  // 等待人工 / 暂停：静态暂停图标 + 明确文字
  WAITING_USER: [jobStatusLabels.WAITING_USER, 'warn', 'pause'],
  WAITING_MANUAL: ['等待手工安装', 'warn', 'pause'],
  WAITING_ACCEPTANCE: ['待业务验收', 'warn', 'pause'],
  PAUSED: ['已暂停', 'warn', 'pause'],
  DRAFT_MANUAL_REVIEW: ['需人工核对', 'warn', 'alert'],
  NEEDS_MANUAL_RECOVERY: [jobStatusLabels.NEEDS_MANUAL_RECOVERY, 'warn', 'alert'],

  // 在线 / 健康 / 完成 / 签验：静态勾 + good 色（ONLINE 不再用 Loader）
  ONLINE: ['在线', 'good', 'check'],
  HEALTHY: ['健康', 'good', 'check'],
  REACHABLE: ['可达', 'good', 'check'],
  SUCCEEDED: [jobStatusLabels.SUCCEEDED, 'good', 'check'],
  COMPLETED: ['已完成', 'good', 'check'],
  PASS: ['通过', 'good', 'check'],
  COLLECTED: ['已采集', 'good', 'check'],
  VERIFIED: ['复现已验证', 'good', 'check'],
  PASS_IN_SCOPE: ['范围内通过', 'good', 'check'],
  STABLE: ['稳定', 'good', 'check'],
  CONFIRMED: ['已确认', 'good', 'check'],
  SIGNED: ['已签验', 'good', 'check'],
  UNSIGNED: ['未签验', 'neutral', 'dot'],
  READY: ['已解析', 'good', 'check'],
  ACTIVE: ['可访问', 'good', 'check'],

  // 警告 / 有条件 / 风险 / 漂移 / 需要复核
  CONDITIONAL: ['有条件通过', 'warn', 'alert'],
  INCOMPLETE: ['未完成', 'warn', 'alert'],
  DEGRADED: ['存在复现差异', 'warn', 'alert'],
  DRIFT_DETECTED: ['存在漂移', 'warn', 'alert'],
  RISK: ['有风险', 'warn', 'alert'],
  WARNING: ['需关注', 'warn', 'alert'],
  PASS_WITH_RISK: ['通过，有风险', 'warn', 'alert'],
  DIAGNOSTIC: ['诊断运行', 'warn', 'alert'],
  EXPIRED: ['已过期', 'warn', 'alert'],
  STALE: ['证据已过期', 'warn', 'alert'],
  NEEDS_REVIEW: ['待复核', 'warn', 'alert'],
  ANALYZED_WITH_WARNINGS: ['解析有警告', 'warn', 'alert'],
  DIFFERENT: ['有差异', 'warn', 'alert'],
  HTTP_UNHEALTHY: ['HTTP 非健康', 'bad', 'alert'],
  AUTH_OR_REDIRECT: ['需认证或跳转', 'warn', 'alert'],
  SANDBOX_NOT_RUNNING: ['环境未运行', 'warn', 'alert'],

  // 失败 / 阻断 / 错误
  FAILED: [jobStatusLabels.FAILED, 'bad', 'alert'],
  FAIL: ['失败', 'bad', 'alert'],
  ERROR: ['错误', 'bad', 'alert'],
  BLOCKED: ['阻断', 'bad', 'alert'],
  CHECKS_FAILED: ['检查失败', 'bad', 'alert'],
  TIMED_OUT: [jobStatusLabels.TIMED_OUT, 'bad', 'alert'],
  GATEWAY_ERROR: ['通道异常', 'bad', 'alert'],

  // 草稿 / 中性 / 取消停止类
  DRAFT: ['待确认', 'neutral', 'dot'],
  NOT_APPLICABLE: ['不适用', 'neutral', 'dot'],
  UNKNOWN: ['未知', 'neutral', 'help'],
  SKIP: ['已跳过', 'neutral', 'dot'],
  SKIPPED: ['已跳过', 'neutral', 'dot'],
  NOT_TESTED: ['未测试', 'neutral', 'dot'],
  UNVERIFIED: ['未验证', 'neutral', 'dot'],
  CANCELLED: [jobStatusLabels.CANCELLED, 'neutral', 'ban'],
  STOPPED: ['已停止', 'neutral', 'pause'],
  CREATED: ['已创建', 'neutral', 'dot'],
  SUPERSEDED: ['已替换', 'neutral', 'dot'],
  DELETED: ['已删除', 'neutral', 'dot'],
  OFFLINE: ['离线', 'neutral', 'dot'],
  REVOKED: ['已撤销', 'neutral', 'ban'],
  LISTEN_LOCAL_ONLY: ['仅本地监听', 'warn', 'alert'],
}

export function resolveStatusPresentation(status?: string | null, labelOverride?: string): StatusPresentation {
  const key = status || ''
  const entry = TABLE[key]
  if (!entry) {
    return { label: labelOverride || key || '未知', tone: 'neutral', iconKey: 'help', busy: false }
  }
  const busy = Boolean(entry[3])
  return {
    label: labelOverride || entry[0],
    tone: entry[1],
    iconKey: busy ? 'spin' : entry[2],
    busy,
  }
}

export function isBusyStatus(status?: string | null): boolean {
  return resolveStatusPresentation(status).busy
}

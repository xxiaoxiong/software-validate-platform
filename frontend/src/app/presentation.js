const timeFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })
const secondFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium' })
const relativeFormat = new Intl.RelativeTimeFormat('zh-CN', { numeric: 'auto' })

export function artifactArchitectures(artifact) {
  const analysis = artifact?.analysis || {}
  if (Array.isArray(analysis.architectures)) return analysis.architectures
  const architecture = analysis.architecture || artifact?.arch
  return architecture ? [architecture] : []
}

export const validationPhaseLabel = { assets: '准备资产', precheck: '预检', plan: '复现计划', sandbox: '沙箱',
  deployment: '部署', acceptance: '验收', report: '报告' }

export function formatTime(value, { includeSeconds = false } = {}) {
  const time = value ? new Date(value) : null
  return time && Number.isFinite(time.getTime()) ? (includeSeconds ? secondFormat : timeFormat).format(time) : '—'
}

export function relativeTime(value, now = Date.now()) {
  const seconds = (new Date(value).getTime() - now) / 1000
  if (!value || !Number.isFinite(seconds)) return '—'
  if (Math.abs(seconds) < 60) return '刚刚'
  const [size, unit] = [[86400, 'day'], [3600, 'hour'], [60, 'minute']].find(([size]) => Math.abs(seconds) >= size)
  return relativeFormat.format(Math.trunc(seconds / size), unit)
}

export function remainingTime(value, now = Date.now()) {
  if (!value) return '未设置'
  const left = new Date(value).getTime() - now
  if (!Number.isFinite(left)) return '未设置'
  if (left <= 0) return '已过期'
  const minutes = Math.ceil(left / 60000)
  const hours = Math.floor(minutes / 60)
  return hours ? `${hours} 小时 ${minutes % 60} 分` : `${minutes} 分钟`
}

export const jobTypes = {
  'sandbox.create': '创建沙箱', 'sandbox.start': '启动沙箱', 'sandbox.stop': '停止沙箱',
  'sandbox.delete': '删除沙箱', 'sandbox.reset': '重置沙箱', 'sandbox.snapshot': '创建快照',
  'deployment.execute': '执行部署', 'deployment.checks': '运行检查', 'report.generate': '生成报告',
  'image.validate': '系统镜像实测', 'node.reconcile': '执行节点对账', 'sandbox.reap': '清理过期沙箱',
  'sandbox.guest_collect': '采集 Guest 事实（历史）', 'sandbox.environment_config': '应用环境配置',
  'sandbox.profile_repair': '启动校正', 'sandbox.collect': '采集 Guest 事实',
}

export function jobLabel(type) {
  return jobTypes[type] || type || '任务'
}

const finishedJobs = new Set(['SUCCEEDED', 'FAILED', 'TIMED_OUT', 'CANCELLED', 'NEEDS_MANUAL_RECOVERY'])
const stageLabels = {
  started: '正在执行', initializing: '初始化', cleanup: '正在清理',
  image_identifying: '读取节点镜像', image_hashing: '计算镜像摘要', image_archiving: '归档镜像实测',
}
const sandboxStageLabels = {
  sandbox_reserving: '节点与资源预留', sandbox_booting: '覆盖盘与虚拟机启动', sandbox_ssh: 'SSH 就绪检查',
  sandbox_configuring: 'Guest 配置', sandbox_collecting: 'Guest 事实采集', sandbox_verifying: '配置与复现核验',
}

export function jobStage(job) {
  if (job.status === 'SUCCEEDED') return '任务结束'
  return sandboxStageLabels[job.stage] || (finishedJobs.has(job.status) ? '任务结束' : (stageLabels[job.stage] || job.stage || '—'))
}

export function errorMessage(error) {
  if (typeof error === 'string') return error
  return error?.message || error?.error_code || ''
}

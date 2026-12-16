const timeFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'short' })

export function formatTime(value) {
  const time = value ? new Date(value) : null
  return time && Number.isFinite(time.getTime()) ? timeFormat.format(time) : '—'
}

const jobTypes = {
  'sandbox.create': '创建沙箱', 'sandbox.start': '启动沙箱', 'sandbox.stop': '停止沙箱',
  'sandbox.delete': '删除沙箱', 'sandbox.reset': '重置沙箱', 'sandbox.snapshot': '创建快照',
  'deployment.execute': '执行部署', 'deployment.checks': '运行检查', 'report.generate': '生成报告',
}

export function jobLabel(type) {
  return jobTypes[type] || type || '任务'
}

export function errorMessage(error) {
  if (typeof error === 'string') return error
  return error?.message || error?.error_code || ''
}

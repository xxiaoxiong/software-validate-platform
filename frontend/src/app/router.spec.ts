import { describe, expect, it } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { routes, router } from './router'

function makeTestRouter() {
  return createRouter({ history: createMemoryHistory(), routes })
}

describe('V4 路由与旧入口兼容（B02/CG04/D29）', () => {
  it('旧 Wizard 命名路由重定向到验证工作区并保留 taskId 与筛选 query', async () => {
    const r = makeTestRouter()
    await r.push({ name: 'validation-task', params: { projectId: 3, taskId: 42 }, query: { tab: 'logs' } })
    expect(r.currentRoute.value.name).toBe('validation-workspace')
    expect(String(r.currentRoute.value.params.projectId)).toBe('3')
    expect(String(r.currentRoute.value.params.taskId)).toBe('42')
    expect(r.currentRoute.value.query.tab).toBe('logs')
  })

  it('直接路径访问 /wizard/:taskId 同样重定向并保留 query', async () => {
    const r = makeTestRouter()
    await r.push('/projects/5/wizard/88?attempt_id=12')
    expect(r.currentRoute.value.path).toBe('/projects/5/validation/88')
    expect(r.currentRoute.value.query.attempt_id).toBe('12')
  })

  it('日志与诊断、app-auth、attempt 深链和高级工具路由均注册有效', async () => {
    const names = router.getRoutes().map(r => r.name)
    for (const name of [
      'dashboard', 'environments', 'products', 'reports', 'diagnostics', 'admin',
      'app-auth', 'project-app-auth', 'validation-attempt-detail', 'validation-attempt-modern',
      'sandbox-detail', 'deployment-detail', 'validation-workspace', 'validation-new',
    ]) {
      expect(names).toContain(name)
    }
    const r = makeTestRouter()
    await r.push('/projects/3/diagnostics')
    expect(r.currentRoute.value.name).toBe('diagnostics')
    await r.push('/projects/3/audit-logs')
    expect(r.currentRoute.value.name).toBe('diagnostics')
    expect(r.currentRoute.value.query.tab).toBe('audit')
  })
})

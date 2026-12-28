import { createRouter, createWebHistory } from 'vue-router'
import { groups } from './navigation'

const views = {
  dashboard: () => import('../views/Workbench.vue'),
  environments: () => import('../views/Environments.vue'),
  products: () => import('../views/Products.vue'),
  sandboxes: () => import('../views/Sandboxes.vue'),
  deployments: () => import('../views/Deployments.vue'),
  reports: () => import('../views/Reports.vue'),
  compatibility: () => import('../views/Compatibility.vue'),
  diagnostics: () => import('../views/DiagnosticsCenter.vue'),
  admin: () => import('../views/Admin.vue'),
}

const routes = groups.flatMap(group => group.items.map(item => ({
  path: '/projects/:projectId(\\d+)/' + item.name,
  name: item.name,
  component: views[item.name],
  meta: { title: item.label, group: group.label, admin: item.admin === true },
})))
routes.push(
  {
    path: '/projects/:projectId(\\d+)/audit-logs',
    redirect: to => ({ name: 'diagnostics', params: { projectId: to.params.projectId }, query: { ...to.query, tab: 'audit' } }),
  },
  {
    path: '/projects/:projectId(\\d+)/validation/new',
    name: 'validation-new',
    component: () => import('../views/NewValidation.vue'),
    meta: { title: '新建部署验证', group: '验证', parent: 'dashboard' },
  },
  {
    path: '/projects/:projectId(\\d+)/validation/:taskId(\\d+)',
    name: 'validation-workspace',
    component: () => import('../views/TaskWorkspace.vue'),
    meta: { title: '验证工作区', group: '验证', parent: 'dashboard' },
  },
  {
    // CG04/D29：旧九步向导 URL 兼容重定向到新验证工作区，保留 taskId、query 与 hash；不再加载旧 Wizard 业务实现
    path: '/projects/:projectId(\\d+)/wizard/:taskId(\\d+)',
    name: 'validation-task',
    redirect: to => ({
      name: 'validation-workspace',
      params: { projectId: to.params.projectId, taskId: to.params.taskId },
      query: { ...to.query },
      hash: to.hash,
    }),
  },
  {
    path: '/projects/:projectId(\\d+)/wizard/:taskId(\\d+)/attempts/:attemptId(\\d+)',
    name: 'validation-attempt-detail',
    component: () => import('../views/ValidationAttemptDetail.vue'),
    meta: { title: '验证尝试', group: '验证', parent: 'dashboard' },
  },
  {
    path: '/projects/:projectId(\\d+)/validation/:taskId(\\d+)/attempts/:attemptId(\\d+)',
    name: 'validation-attempt-modern',
    component: () => import('../views/ValidationAttemptDetail.vue'),
    meta: { title: '验证尝试', group: '验证', parent: 'dashboard' },
  },
  {
    path: '/projects/:projectId(\\d+)/sandboxes/:sandboxId(\\d+)',
    name: 'sandbox-detail',
    component: () => import('../views/SandboxDetail.vue'),
    meta: { title: '沙箱详情', group: '执行与结果', parent: 'sandboxes' },
  },
  {
    path: '/projects/:projectId(\\d+)/deployments/:runId(\\d+)',
    name: 'deployment-detail',
    component: views.deployments,
    meta: { title: '部署详情', group: '执行与结果', parent: 'deployments' },
  },
  {
    path: '/projects/:projectId(\\d+)/environments/:snapshotId(\\d+)',
    name: 'environment-detail',
    component: views.environments,
    meta: { title: '快照详情', group: '资产准备', parent: 'environments' },
  },
  {
    path: '/projects/:projectId(\\d+)/products/:productId(\\d+)',
    name: 'product-detail',
    component: views.products,
    meta: { title: '产品详情', group: '资产准备', parent: 'products' },
  },
  {
    path: '/projects/:projectId(\\d+)/app-auth',
    name: 'project-app-auth',
    redirect: to => ({ name: 'app-auth', query: { ...to.query, project_id: to.params.projectId } }),
  },
  {
    path: '/app-auth',
    name: 'app-auth',
    component: () => import('../views/AppAuthRedirect.vue'),
    meta: { title: '应用访问授权' },
  },
  { path: '/', name: 'home', component: { render: () => null } },
  { path: '/login', name: 'login', component: { render: () => null } },
  { path: '/:pathMatch(.*)*', name: 'not-found', component: { render: () => null } },
)

export { routes }

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, from, saved) {
    return saved || (to.path === from.path ? false : { top: 0 })
  },
})

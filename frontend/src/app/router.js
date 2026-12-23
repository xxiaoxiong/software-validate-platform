import { createRouter, createWebHistory } from 'vue-router'
import { groups } from './navigation'

const views = {
  dashboard: () => import('../views/Workbench.vue'),
  environments: () => import('../views/Environments.vue'),
  products: () => import('../views/Products.vue'),
  wizard: () => import('../views/ValidationTasks.vue'),
  sandboxes: () => import('../views/Sandboxes.vue'),
  deployments: () => import('../views/Deployments.vue'),
  reports: () => import('../views/Reports.vue'),
  compatibility: () => import('../views/Compatibility.vue'),
  knowledge: () => import('../views/Knowledge.vue'),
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
    path: '/projects/:projectId(\\d+)/wizard/:taskId(\\d+)',
    name: 'validation-task',
    component: () => import('../views/Wizard.vue'),
    meta: { title: '验证工作区', group: '工作台', parent: 'wizard' },
  },
  {
    path: '/projects/:projectId(\\d+)/wizard/:taskId(\\d+)/attempts/:attemptId(\\d+)',
    name: 'validation-attempt-detail',
    component: () => import('../views/ValidationAttemptDetail.vue'),
    meta: { title: '验证尝试', group: '工作台', parent: 'wizard' },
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
    path: '/projects/:projectId(\\d+)/jobs/:jobId(\\d+)?',
    name: 'jobs',
    component: () => import('../views/Jobs.vue'),
    meta: { title: '任务中心', group: '工作台' },
  },
  { path: '/', name: 'home', component: { render: () => null } },
  { path: '/login', name: 'login', component: { render: () => null } },
  { path: '/:pathMatch(.*)*', name: 'not-found', component: { render: () => null } },
)

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior(to, from, saved) {
    return saved || (to.path === from.path ? false : { top: 0 })
  },
})

import { Activity, Boxes, ClipboardCheck, Database, FlaskConical, Gauge, Grid2X2, Library, ListChecks, Server, Settings2 } from '@lucide/vue'

export const groups = [
  { label: '验证', items: [
    { name: 'dashboard', label: '验证工作台', icon: Gauge },
    { name: 'wizard', label: '验证任务', icon: FlaskConical },
  ] },
  { label: '资产中心', items: [
    { name: 'environments', label: '客户环境', icon: Database },
    { name: 'products', label: '产品与交付包', icon: Boxes },
  ] },
  { label: '结果中心', items: [
    { name: 'reports', label: '报告与验收', icon: ClipboardCheck },
    { name: 'compatibility', label: '兼容性矩阵', icon: Grid2X2 },
  ] },
  { label: '高级工具', items: [
    { name: 'sandboxes', label: '沙箱与终端', icon: Server },
    { name: 'deployments', label: '部署与检查', icon: Activity },
    { name: 'jobs', label: '任务事件', icon: ListChecks },
    { name: 'knowledge', label: '常见问题', icon: Library },
  ] },
  { label: '管理设置', items: [
    { name: 'admin', label: '系统管理', icon: Settings2, admin: true },
  ] },
]

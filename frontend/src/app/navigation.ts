import { Activity, Boxes, ClipboardCheck, Database, FlaskConical, Gauge, Grid2X2, Library, Server, Settings2 } from '@lucide/vue'

export const groups = [
  { label: '工作台', items: [
    { name: 'dashboard', label: '总览', icon: Gauge },
    { name: 'wizard', label: '验证任务', icon: FlaskConical },
  ] },
  { label: '资产准备', items: [
    { name: 'environments', label: '客户环境', icon: Database },
    { name: 'products', label: '产品与制品', icon: Boxes },
  ] },
  { label: '执行与结果', items: [
    { name: 'sandboxes', label: '沙箱与终端', icon: Server },
    { name: 'deployments', label: '部署与检查', icon: Activity },
    { name: 'reports', label: '报告与验收', icon: ClipboardCheck },
    { name: 'compatibility', label: '兼容性矩阵', icon: Grid2X2 },
  ] },
  { label: '管理与沉淀', items: [
    { name: 'knowledge', label: '常见问题', icon: Library },
    { name: 'admin', label: '系统管理', icon: Settings2, admin: true },
  ] },
]

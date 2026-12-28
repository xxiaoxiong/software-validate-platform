import { Activity, Boxes, ClipboardCheck, Database, Gauge, Grid2X2, ScrollText, Server, Settings2 } from '@lucide/vue'

export const groups = [
  { label: '验证', items: [
    { name: 'dashboard', label: '验证工作台', icon: Gauge },
  ] },
  { label: '资产中心', items: [
    { name: 'environments', label: '环境资产', icon: Database },
    { name: 'products', label: '软件交付', icon: Boxes },
  ] },
  { label: '结果中心', items: [
    { name: 'reports', label: '报告', icon: ClipboardCheck },
    { name: 'diagnostics', label: '日志与诊断', icon: ScrollText },
  ] },
  { label: '高级工具', items: [
    { name: 'compatibility', label: '兼容性矩阵', icon: Grid2X2 },
    { name: 'sandboxes', label: '沙箱与终端', icon: Server },
    { name: 'deployments', label: '部署与检查', icon: Activity },
  ] },
  { label: '设置', items: [
    { name: 'admin', label: '系统管理', icon: Settings2, admin: true },
  ] },
]

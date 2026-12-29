import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { resolveStatusPresentation, isBusyStatus } from './statusMap'
import StatusBadge from '../components/ui/StatusBadge.vue'

describe('状态与忙碌图标映射（C07 / V10）', () => {
  it('只有真实后台忙碌状态旋转，ONLINE/排队/等待人工/完成/取消/失败均不旋转', () => {
    for (const busy of ['RUNNING', 'CLAIMED', 'CREATING', 'RUNNING_STAGE', 'FINALIZING', 'DELETING', 'REVOKING', 'UPLOADING']) {
      const p = resolveStatusPresentation(busy)
      expect(p.busy).toBe(true)
      expect(p.iconKey).toBe('spin')
    }
    for (const idle of ['ONLINE', 'QUEUED', 'PENDING', 'WAITING_USER', 'WAITING_MANUAL', 'WAITING_ACCEPTANCE', 'CANCEL_REQUESTED', 'SUCCEEDED', 'COMPLETED', 'FAILED', 'BLOCKED', 'CANCELLED', 'STOPPED', 'READY']) {
      const p = resolveStatusPresentation(idle)
      expect(p.busy).toBe(false)
      expect(p.iconKey).not.toBe('spin')
      expect(isBusyStatus(idle)).toBe(false)
    }
  })

  it('ONLINE 使用 good 勾图标而非 Loader；QUEUED 使用时钟而非暂停图标；WAITING_MANUAL 有中文标签', () => {
    expect(resolveStatusPresentation('ONLINE')).toMatchObject({ label: '在线', tone: 'good', iconKey: 'check', busy: false })
    expect(resolveStatusPresentation('QUEUED')).toMatchObject({ label: '等待执行', iconKey: 'clock', busy: false })
    expect(resolveStatusPresentation('WAITING_MANUAL')).toMatchObject({ label: '等待手工安装', iconKey: 'pause', tone: 'warn' })
  })

  it('state-contract 全部聚合状态与沙箱/部署状态均有中文映射，不回退英文裸码', () => {
    const contractStates = [
      'RUNNING', 'QUEUED', 'WAITING_MANUAL', 'BLOCKED', 'FAILED', 'NEEDS_MANUAL_RECOVERY',
      'WAITING_ACCEPTANCE', 'NEEDS_REVIEW', 'SIGNED', 'COMPLETED', 'CANCELLED', 'DRAFT',
      'CREATING', 'STOPPED', 'ERROR', 'DELETING', 'DELETED', 'CREATED', 'CHECKS_FAILED',
      'PENDING', 'SKIPPED', 'SUCCEEDED', 'PASS', 'FAIL', 'NOT_TESTED', 'CONDITIONAL', 'INCOMPLETE',
    ]
    for (const s of contractStates) {
      const p = resolveStatusPresentation(s)
      expect(p.label).not.toBe(s)
      expect(p.label.length).toBeGreaterThan(0)
    }
  })

  it('StatusBadge 组件输出 data-busy 并仅在 busy 时给图标 motion-spin 类', () => {
    const running = mount(StatusBadge, { props: { status: 'RUNNING' } })
    expect(running.attributes('data-busy')).toBe('true')
    expect(running.find('svg').classes()).toContain('motion-spin')

    const online = mount(StatusBadge, { props: { status: 'ONLINE' } })
    expect(online.attributes('data-busy')).toBe('false')
    expect(online.find('svg').classes()).not.toContain('motion-spin')
    expect(online.text()).toContain('在线')
  })

  it('StatusBadge 默认不注入冗余 data-state，语义由既有 title 表达且外部显式 attrs 仍透传', () => {
    const b = mount(StatusBadge, { props: { status: 'RUNNING' } })
    expect(b.attributes('title')).toBe('RUNNING')
    expect(b.attributes('data-state')).toBeUndefined()
    const external = mount(StatusBadge, { props: { status: 'RUNNING' }, attrs: { 'data-state': 'saving' } })
    expect(external.attributes('data-state')).toBe('saving')
  })
})

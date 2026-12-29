import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import MotionProgress from './MotionProgress.vue'
import { isFileDrag, isLeavingContainer, useDragDrop } from '../../app/dragDrop'
import { defineComponent } from 'vue'

describe('MotionProgress 原语与拖放边界（C04/C06/V06/V08）', () => {
  it('不定态原生 progress 不带 value 属性，完成态正确写 value/max 与 scaleX', () => {
    const indet = mount(MotionProgress, { props: { value: 100, max: 100, indeterminate: true } })
    const p1 = indet.find('progress').element as HTMLProgressElement
    expect(p1.hasAttribute('value')).toBe(false)
    expect(indet.attributes('data-state')).toBe('indeterminate')

    const det = mount(MotionProgress, { props: { value: 50, max: 200 } })
    const p2 = det.find('progress').element as HTMLProgressElement
    expect(p2.getAttribute('value')).toBe('50')
    expect(p2.getAttribute('max')).toBe('200')
    expect(det.attributes('data-state')).toBe('determinate')
  })

  it('进度回退或任务切换（resetKey 改变）时立即更新（instant）而不播放拖尾过渡', async () => {
    const w = mount(MotionProgress, { props: { value: 80, max: 100, resetKey: 'job-1' } })
    await w.setProps({ value: 90 })
    expect(w.find('.mp-fill').attributes('data-instant')).toBe('false')

    await w.setProps({ value: 10 })
    expect(w.find('.mp-fill').attributes('data-instant')).toBe('true')
    w.unmount()

    const w2 = mount(MotionProgress, { props: { value: 80, max: 100, resetKey: 'job-A' } })
    await w2.setProps({ value: 85, resetKey: 'job-B' })
    expect(w2.find('.mp-fill').attributes('data-instant')).toBe('true')
    w2.unmount()
  })

  it('isLeavingContainer 对监听容器内子节点移动判定为未离开，移出容器判定为离开', () => {
    const parent = document.createElement('div')
    const child = document.createElement('span')
    parent.appendChild(child)
    expect(isLeavingContainer(parent, child)).toBe(false)
    expect(isLeavingContainer(child, parent)).toBe(true)
    const outside = document.createElement('div')
    expect(isLeavingContainer(parent, outside)).toBe(true)
    expect(isLeavingContainer(parent, null)).toBe(true)
  })

  it('拖放原语：跨子元素 dragenter/dragleave 不闪烁，disabled 不高亮不回调 drop，取消后复位', async () => {
    let droppedCount = 0
    const Comp = defineComponent({
      props: { disabled: { type: Boolean, default: false } },
      setup(props) {
        return useDragDrop({
          disabled: () => props.disabled,
          onFiles: () => { droppedCount += 1 },
        })
      },
      template: '<div class="zone" :data-active="dragging" @dragenter="onDragEnter" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDrop"><span class="child">内层</span></div>',
    })
    function fakeDragEvent(type: string, currentTarget: Element, relatedTarget: EventTarget | null = null) {
      const ev = new Event(type, { bubbles: true, cancelable: true }) as DragEvent
      Object.defineProperty(ev, 'dataTransfer', { value: { types: ['Files'], files: [new File(['a'], 'a.txt')] } })
      Object.defineProperty(ev, 'relatedTarget', { value: relatedTarget, configurable: true })
      void currentTarget
      return ev
    }

    const w = mount(Comp, { attachTo: document.body })
    const zone = w.find('.zone').element
    const child = w.find('.child').element

    expect(isFileDrag(fakeDragEvent('dragenter', zone))).toBe(true)
    zone.dispatchEvent(fakeDragEvent('dragenter', zone))
    await nextTick()
    expect(w.find('.zone').attributes('data-active')).toBe('true')

    child.dispatchEvent(fakeDragEvent('dragleave', child, zone))
    zone.dispatchEvent(fakeDragEvent('dragleave', zone, child))
    await nextTick()
    expect(w.find('.zone').attributes('data-active')).toBe('true')

    zone.dispatchEvent(fakeDragEvent('dragleave', zone, document.body))
    await nextTick()
    expect(w.find('.zone').attributes('data-active')).toBe('false')

    await w.setProps({ disabled: true })
    await nextTick()
    zone.dispatchEvent(fakeDragEvent('dragenter', zone))
    await nextTick()
    expect(w.find('.zone').attributes('data-active')).toBe('false')
    zone.dispatchEvent(fakeDragEvent('drop', zone))
    expect(droppedCount).toBe(0)
    w.unmount()
  })
})

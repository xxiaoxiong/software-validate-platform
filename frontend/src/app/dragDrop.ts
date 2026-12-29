/** 拖放状态原语（C04 / V06）：跨子元素边界不闪烁、窗口外取消自动复位、disabled 不误亮。 */
import { onBeforeUnmount, ref } from 'vue'

export function isFileDrag(event: DragEvent): boolean {
  const types = event.dataTransfer?.types
  if (!types) return false
  return Array.from(types as ArrayLike<string>).some(t => String(t).toLowerCase() === 'files')
}

export function isLeavingContainer(currentTarget: EventTarget | null, relatedTarget: EventTarget | null): boolean {
  if (!(currentTarget instanceof Node) || !relatedTarget || !(relatedTarget instanceof Node)) return true
  if (relatedTarget === currentTarget) return false
  return !currentTarget.contains(relatedTarget)
}

export function useDragDrop(options: {
  disabled?: () => boolean
  onFiles: (files: FileList, event: DragEvent) => void
}) {
  const dragging = ref(false)

  function reset() {
    dragging.value = false
  }

  function onDragEnter(e: DragEvent) {
    if (options.disabled?.()) return
    if (!isFileDrag(e)) return
    e.preventDefault()
    dragging.value = true
  }

  function onDragOver(e: DragEvent) {
    if (options.disabled?.() || !isFileDrag(e)) return
    e.preventDefault()
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy'
    dragging.value = true
  }

  function onDragLeave(e: DragEvent) {
    if (!dragging.value) return
    // 纯无状态包含判断：relatedTarget 在容器内（或即容器自身）则忽略子元素冒泡，离开容器或窗口才复位
    if (!isLeavingContainer(e.currentTarget, e.relatedTarget)) return
    reset()
  }

  function onDrop(e: DragEvent) {
    e.preventDefault()
    const disabled = Boolean(options.disabled?.())
    reset()
    if (disabled) return
    if (e.dataTransfer?.files?.length) options.onFiles(e.dataTransfer.files, e)
  }

  function onWindowBlur() {
    reset()
  }

  window.addEventListener('blur', onWindowBlur)
  onBeforeUnmount(() => {
    window.removeEventListener('blur', onWindowBlur)
    reset()
  })

  return { dragging, onDragEnter, onDragOver, onDragLeave, onDrop, reset }
}

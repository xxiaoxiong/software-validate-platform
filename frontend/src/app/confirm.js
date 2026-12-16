import { reactive } from 'vue'

export const confirmation = reactive({ message: '', title: '', confirmLabel: '' })
let resolveAnswer

export function confirmAction(message, { title = '', confirmLabel = '' } = {}) {
  finishConfirmation(false)
  Object.assign(confirmation, { message, title, confirmLabel })
  return new Promise(resolve => { resolveAnswer = resolve })
}

export function finishConfirmation(confirmed) {
  const answer = resolveAnswer
  resolveAnswer = undefined
  confirmation.message = ''
  answer?.(confirmed)
}

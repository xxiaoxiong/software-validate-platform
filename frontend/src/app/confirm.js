import { reactive } from 'vue'

export const confirmation = reactive({ message: '', title: '', confirmLabel: '', open: false, seq: 0 })
let resolveAnswer
let currentSeq = 0

export function confirmAction(message, { title = '', confirmLabel = '' } = {}) {
  finishConfirmation(false)
  currentSeq += 1
  Object.assign(confirmation, { message, title, confirmLabel, open: true, seq: currentSeq })
  return new Promise(resolve => {
    resolveAnswer = resolve
  })
}

export function finishConfirmation(confirmed) {
  const answer = resolveAnswer
  resolveAnswer = undefined
  confirmation.open = false
  confirmation.message = ''
  answer?.(Boolean(confirmed))
}

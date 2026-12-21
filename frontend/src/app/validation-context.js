export function validationContext(query) {
  const context = {}
  for (const key of ['snapshot', 'source_product', 'source_version']) {
    const value = query[key]
    if (typeof value === 'string' && /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) > 0) {
      context[key] = Number(value)
    }
  }
  return context
}

// Tabs (APG, automatic activation): the arrow keys, Home and End pick the next tab, which the caller selects and
// focuses; the selected tab is the one Tab stop (tabindex 0, the others -1). Undefined for any other key.
export function nextTab<T>(e: KeyboardEvent, names: readonly T[], cur: T): T | undefined {
  const i = names.indexOf(cur)
  const step = ({ ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 } as Record<string, number>)[e.key]
  const j = step ? (i + step + names.length) % names.length : e.key === 'Home' ? 0 : e.key === 'End' ? names.length - 1 : -1
  if (j < 0) return undefined
  e.preventDefault()
  return names[j]
}

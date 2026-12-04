export function fmtBytes(n: number | null | undefined): string {
  if (n === null || n === undefined) return '—'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(i && n < 10 ? 1 : 0)} ${units[i]}`
}

/** Absolute local time; accepts ISO strings (API rows) and epoch seconds (stats, runtime). */
export function fmtTime(v: string | number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  const d = new Date(typeof v === 'number' ? v * 1000 : v)
  return Number.isNaN(d.getTime()) ? String(v) : d.toLocaleString()
}

export function fmtAgo(v: string | null | undefined): string {
  if (!v) return 'never'
  const s = (Date.now() - new Date(v).getTime()) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}

export function downloadBlob(filename: string, blob: Blob): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function downloadJson(filename: string, data: unknown): void {
  downloadBlob(filename, new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
}

/** Deep copy of plain JSON data (also unwraps reactive proxies). */
export function clone<T>(v: T): T {
  return JSON.parse(JSON.stringify(v)) as T
}

/** True when a keyboard event targets a text field, so single-letter hotkeys must not fire. */
export function isTyping(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null
  if (!t) return false
  if (t instanceof HTMLInputElement) return !['checkbox', 'radio', 'button'].includes(t.type)
  return t.isContentEditable || ['TEXTAREA', 'SELECT'].includes(t.tagName)
}

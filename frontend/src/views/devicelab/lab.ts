// Small helpers shared by the Device Lab pages.
import { onBeforeUnmount } from 'vue'
import { apiUrl } from '../../api/client'
import { onEvent } from '../../api/events'
import type { LabEntity } from '../../api/types'

export const DEVICE_TYPES = ['desktop', 'laptop', 'phone', 'tablet', 'other'] as const
export const PLATFORMS = ['windows', 'macos', 'linux', 'android', 'ios', 'ipados', 'chromeos', 'other'] as const

/** A value as text: strings as is, everything else as compact JSON; null/undefined as a dash. */
export function full(v: unknown): string {
  return v === null || v === undefined ? '—' : typeof v === 'string' ? v : JSON.stringify(v)
}
export function show(v: unknown, max = 160): string {
  const s = full(v)
  return s.length > max ? `${s.slice(0, max)}…` : s
}
export const fmtNum = (n: number | null | undefined, digits = 2): string => (n === null || n === undefined ? '—' : n.toFixed(digits))

/** GET export link (the server sends it as an attachment). */
export function exportHref(kind: 'device' | 'snapshot' | 'benchmarks' | 'profile', id: string): string {
  const u = apiUrl('device-lab/export')
  u.searchParams.set('kind', kind)
  u.searchParams.set('id', id)
  return u.href
}

/** Reload when the server reports a change of one of these entities (and after a reconnect). */
export function onLabChange(entities: LabEntity[], reload: () => void): void {
  const off = onEvent((e) => {
    if (e.type === 'ws.resync' || (e.type === 'device_lab.changed' && entities.includes(e.entity))) reload()
  })
  onBeforeUnmount(off)
}

import { defineStore } from 'pinia'
import { ref } from 'vue'
import { ApiError } from '../api/client'

export interface Toast {
  id: number
  kind: 'info' | 'success' | 'error'
  title: string
  message?: string
  hint?: string
}

export interface ConfirmRequest {
  title: string
  message: string
  confirmLabel?: string
  danger?: boolean
  // a checkbox in the dialog; the caller reads `value` after the dialog resolves
  option?: { label: string; value: boolean }
  // password fields in the dialog; the caller reads each `value` after the dialog resolves
  inputs?: { label: string; value: string; autocomplete: 'current-password' | 'new-password' }[]
  resolve: (ok: boolean) => void
}

export const useUi = defineStore('ui', () => {
  const toasts = ref<Toast[]>([])
  const confirmRequest = ref<ConfirmRequest | null>(null)
  // Open modals; page hotkeys are ignored while one is open.
  const modalDepth = ref(0)
  let nextId = 1
  // Success and info toasts close after 5 s of not being hovered or focused; errors stay until dismissed (WCAG 2.2.1).
  const timers = new Map<number, { left: number; since: number; handle?: ReturnType<typeof setTimeout> }>()

  function dismiss(id: number): void {
    clearTimeout(timers.get(id)?.handle)
    timers.delete(id)
    toasts.value = toasts.value.filter((t) => t.id !== id)
  }

  function resume(id: number): void {
    const t = timers.get(id)
    if (!t || t.handle) return
    t.since = Date.now()
    t.handle = setTimeout(() => dismiss(id), t.left)
  }

  function pause(id: number): void {
    const t = timers.get(id)
    if (!t?.handle) return
    clearTimeout(t.handle)
    t.handle = undefined
    t.left = Math.max(0, t.left - (Date.now() - t.since))
  }

  function toast(t: Omit<Toast, 'id'>): void {
    const id = nextId++
    for (const old of toasts.value.slice(0, -5)) dismiss(old.id)
    toasts.value = [...toasts.value.slice(-5), { ...t, id }]
    if (t.kind !== 'error') {
      timers.set(id, { left: 5_000, since: 0 })
      resume(id)
    }
  }

  function error(e: unknown, title = 'Request failed'): void {
    if (e instanceof ApiError) {
      if (e.status === 401) return // the router already sends the user to the login page
      toast({ kind: 'error', title, message: e.message, hint: e.hint })
    } else {
      toast({ kind: 'error', title, message: e instanceof Error ? e.message : String(e) })
    }
  }

  function confirm(req: Omit<ConfirmRequest, 'resolve'>): Promise<boolean> {
    confirmRequest.value?.resolve(false)
    return new Promise((resolve) => {
      confirmRequest.value = { ...req, resolve }
    })
  }

  function settleConfirm(ok: boolean): void {
    confirmRequest.value?.resolve(ok)
    confirmRequest.value = null
  }

  return { toasts, confirmRequest, modalDepth, toast, error, dismiss, pause, resume, confirm, settleConfirm }
})

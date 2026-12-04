// Live event stream (api/v1/ws, cookie auth) with exponential reconnect backoff.
import { ref } from 'vue'
import { wsUrl } from './client'
import type { LdsEvent } from './types'

type Listener = (e: LdsEvent) => void

const listeners = new Set<Listener>()
export const wsState = ref<'connecting' | 'open' | 'closed'>('closed')

let socket: WebSocket | null = null
let timer: ReturnType<typeof setTimeout> | undefined
let attempt = 0
let everOpened = false
let wanted = false
let onAuthLost: () => void = () => undefined

export function onEvent(fn: Listener): () => void {
  listeners.add(fn)
  return () => listeners.delete(fn)
}

function emit(e: LdsEvent): void {
  for (const fn of listeners) fn(e)
}

export function connectEvents(authLost: () => void): void {
  onAuthLost = authLost
  wanted = true
  if (!socket) open()
}

export function disconnectEvents(): void {
  wanted = false
  everOpened = false
  clearTimeout(timer)
  socket?.close()
  socket = null
  wsState.value = 'closed'
}

function open(): void {
  wsState.value = 'connecting'
  const ws = new WebSocket(wsUrl('ws'))
  socket = ws
  ws.onopen = () => {
    attempt = 0
    wsState.value = 'open'
    if (everOpened) emit({ type: 'ws.resync' })
    everOpened = true
  }
  ws.onmessage = (m: MessageEvent<string>) => {
    let e: LdsEvent
    try {
      e = JSON.parse(m.data) as LdsEvent
    } catch {
      return
    }
    emit(e)
  }
  ws.onclose = (ev) => {
    if (socket !== ws) return
    socket = null
    wsState.value = 'closed'
    if (!wanted) return
    if (ev.code === 4401) onAuthLost()
    timer = setTimeout(open, Math.min(30_000, 1000 * 2 ** attempt++))
  }
}

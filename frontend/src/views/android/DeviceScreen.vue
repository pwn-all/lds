<script setup lang="ts">
// Live Android screen (PNG frames over api/v1/devices/{id}/screen). Click = tap, drag = swipe, typing =
// text input; coordinates are device pixels, mapped from the image's natural size.
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { wsUrl } from '../../api/client'
import { useUi } from '../../stores/ui'

const props = defineProps<{ deviceId: string }>()
const ui = useUi()
const img = ref<HTMLImageElement>()
const frame = ref('')
const error = ref('')
const state = ref<'connecting' | 'live' | 'closed'>('connecting')
let ws: WebSocket | null = null

function connect(): void {
  ws?.close()
  error.value = ''
  state.value = 'connecting'
  const sock = new WebSocket(wsUrl(`devices/${encodeURIComponent(props.deviceId)}/screen`))
  ws = sock
  sock.onmessage = (m: MessageEvent<string>) => {
    const msg = JSON.parse(m.data) as { type: string; data?: string; message?: string }
    if (msg.type === 'frame' && msg.data) {
      frame.value = `data:image/png;base64,${msg.data}`
      error.value = '' // a frame after an error: the stream has recovered
      state.value = 'live'
    } else if (msg.type === 'error') error.value = msg.message ?? 'screen error'
    else if (msg.type === 'input_error') ui.toast({ kind: 'error', title: 'Input failed', message: msg.message })
  }
  sock.onclose = () => {
    if (ws === sock) state.value = 'closed'
  }
}

function send(msg: Record<string, unknown>): void {
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg))
}

function point(e: MouseEvent): { x: number; y: number } {
  const el = img.value!
  const r = el.getBoundingClientRect()
  return {
    x: Math.round(((e.clientX - r.left) / r.width) * el.naturalWidth),
    y: Math.round(((e.clientY - r.top) / r.height) * el.naturalHeight),
  }
}

let down: { x: number; y: number; t: number } | null = null
function onDown(e: MouseEvent): void {
  img.value?.parentElement?.focus()
  down = { ...point(e), t: performance.now() }
}
function onUp(e: MouseEvent): void {
  if (!down) return
  const up = point(e)
  const moved = Math.hypot(up.x - down.x, up.y - down.y) > 12
  if (moved) {
    const ms = Math.round(Math.min(2000, Math.max(100, performance.now() - down.t)))
    send({ type: 'swipe', x: down.x, y: down.y, x2: up.x, y2: up.y, ms })
  } else send({ type: 'tap', x: up.x, y: up.y })
  down = null
}

function onKey(e: KeyboardEvent): void {
  if (e.ctrlKey || e.metaKey || e.altKey) return
  if (e.key.length === 1) send({ type: 'text', text: e.key })
  else if (e.key === 'Enter') send({ type: 'key', key: 'enter' })
  else if (e.key === 'Backspace') send({ type: 'key', key: 'del' })
  else return
  e.preventDefault()
}

onMounted(connect)
onBeforeUnmount(() => {
  const sock = ws
  ws = null
  sock?.close()
})
</script>

<template>
  <div
    tabindex="0"
    class="relative flex h-[34rem] items-center justify-center overflow-hidden rounded-xl bg-black/90 outline-none focus-visible:ring-2 focus-visible:ring-accent"
    aria-label="Android screen. Click to tap, drag to swipe; typed text goes to the device while focused."
    @keydown="onKey"
  >
    <img
      v-if="frame"
      ref="img"
      :src="frame"
      alt=""
      draggable="false"
      class="max-h-full max-w-full cursor-pointer select-none"
      @mousedown.prevent="onDown"
      @mouseup="onUp"
    />
    <div v-if="state !== 'live' || error" class="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-black/60 text-white">
      <p>{{ error || (state === 'connecting' ? 'Waiting for the first frame…' : 'Screen stream disconnected') }}</p>
      <button v-if="state === 'closed'" class="btn" @click="connect">Reconnect</button>
    </div>
  </div>
</template>

<script setup lang="ts">
// Live view of one page: frames (JPEG from CDP Page.screencastFrame, or a WebKit session's PNG) drawn on a canvas,
// mouse/wheel/keyboard forwarded as input events in page CSS pixels. `path`: another stream (a Device Lab WebKit
// session's); `touch`: the device is a touch screen, so the mouse's press, drag and release are one finger's touches.
import { onBeforeUnmount, ref, watch } from 'vue'
import { wsUrl } from '../../api/client'
import type { FlowStep } from '../../api/types'

const props = defineProps<{ profileId?: string; targetId: string | null; path?: string; touch?: boolean; readOnly?: boolean }>()
const emit = defineEmits<{ started: [targetId: string]; share: [expiresAt: number]; step: [value: FlowStep]; recording: [active: boolean] }>()

const canvas = ref<HTMLCanvasElement>()
const state = ref<'connecting' | 'live' | 'closed'>('connecting')
const error = ref('')
let ws: WebSocket | null = null
let meta = { deviceWidth: 0, deviceHeight: 0 }
let retries = 0
let retryTimer: ReturnType<typeof setTimeout> | undefined

interface ServerMsg {
  type: 'started' | 'frame' | 'error' | 'exit' | 'url' | 'share' | 'step' | 'recording'
  step?: FlowStep
  active?: boolean
  expires_at?: number
  target_id?: string
  data?: string
  format?: string
  metadata?: { deviceWidth: number; deviceHeight: number }
  message?: string
  error?: string
}

function connect(): void {
  ws?.close()
  error.value = ''
  state.value = 'connecting'
  const q = new URLSearchParams({ max_width: '1600', max_height: '1000', quality: '60' })
  if (props.targetId) q.set('target_id', props.targetId)
  const path = props.path ?? `profiles/${encodeURIComponent(props.profileId ?? '')}/screencast`
  const sock = new WebSocket(`${wsUrl(path)}?${q}`)
  ws = sock
  sock.onmessage = (m: MessageEvent<string>) => {
    const msg = JSON.parse(m.data) as ServerMsg
    if (msg.type === 'started') {
      state.value = 'live'
      retries = 0
      if (msg.target_id) emit('started', msg.target_id)
    } else if (msg.type === 'step' && msg.step) {
      emit('step', msg.step)
    } else if (msg.type === 'recording') {
      emit('recording', Boolean(msg.active))
    } else if (msg.type === 'share' && msg.expires_at) {
      emit('share', msg.expires_at)
    } else if (msg.type === 'frame' && msg.data && msg.metadata) {
      meta = msg.metadata
      void draw(msg.data, msg.format ?? 'jpeg')
    } else if (msg.type === 'error' || msg.type === 'exit') {
      error.value = msg.message ?? msg.error ?? (msg.type === 'exit' ? 'the session ended' : 'screencast error')
    }
  }
  sock.onclose = (e) => {
    if (ws !== sock) return
    // A tab opened a moment ago may not be attached yet: retry a few times before giving up.
    if (state.value === 'connecting' && !error.value && e.code !== 4401 && retries < 3) {
      retries++
      retryTimer = setTimeout(connect, 700)
      return
    }
    state.value = 'closed'
    emit('recording', false)
    if (e.code === 4401) error.value = 'Session expired'
    if (e.code === 4410) error.value = 'This link has ended'
    if (e.code === 4409) error.value = 'The link has reached its viewer limit'
  }
}

// Decode off the main path; if frames arrive faster than they decode, keep only the newest.
let decoding = false
let queued: [string, string] | null = null
async function draw(b64: string, format: string): Promise<void> {
  if (decoding) {
    queued = [b64, format]
    return
  }
  decoding = true
  try {
    const bin = atob(b64)
    const bytes = new Uint8Array(bin.length)
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i)
    const bmp = await createImageBitmap(new Blob([bytes], { type: `image/${format}` }))
    const c = canvas.value
    if (c) {
      if (c.width !== bmp.width || c.height !== bmp.height) {
        c.width = bmp.width
        c.height = bmp.height
      }
      c.getContext('2d')?.drawImage(bmp, 0, 0)
    }
    bmp.close()
  } catch {
    // a corrupt frame: skip it
  } finally {
    decoding = false
  }
  if (queued) {
    const next = queued
    queued = null
    void draw(...next)
  }
}

function send(msg: Record<string, unknown>): void {
  if (!props.readOnly && ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg))
}

const mods = (e: MouseEvent | KeyboardEvent): number =>
  (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0)

function at(e: MouseEvent): { x: number; y: number } {
  const r = canvas.value!.getBoundingClientRect()
  return {
    x: Math.round(((e.clientX - r.left) / r.width) * meta.deviceWidth),
    y: Math.round(((e.clientY - r.top) / r.height) * meta.deviceHeight),
  }
}

const BUTTON = ['left', 'middle', 'right'] as const
function heldButton(e: MouseEvent): string {
  return e.buttons & 1 ? 'left' : e.buttons & 4 ? 'middle' : e.buttons & 2 ? 'right' : 'none'
}

// On a touch screen (props.touch) the primary button is a finger: press, drag and release are its touch sequence.
let touching = false
function mouse(event: 'mousePressed' | 'mouseReleased', e: MouseEvent): void {
  if (event === 'mousePressed') canvas.value?.focus()
  if (props.touch && e.button === 0) {
    if (event === 'mouseReleased' && !touching) return
    touching = event === 'mousePressed'
    send({ type: 'touch', event: touching ? 'touchStart' : 'touchEnd', ...at(e), id: 0, modifiers: mods(e) })
    return
  }
  send({ type: 'mouse', event, ...at(e), button: BUTTON[e.button] ?? 'left', clickCount: e.detail || 1, modifiers: mods(e) })
}

// One mouseMoved (or touchMove) per animation frame at most.
let moveFrame = 0
let lastMove: MouseEvent | null = null
function move(e: MouseEvent): void {
  lastMove = e
  moveFrame ||= requestAnimationFrame(() => {
    moveFrame = 0
    if (!lastMove) return
    if (props.touch) {
      if (touching) send({ type: 'touch', event: 'touchMove', ...at(lastMove), id: 0, modifiers: mods(lastMove) })
      return // a finger does not hover
    }
    send({ type: 'mouse', event: 'mouseMoved', ...at(lastMove), button: heldButton(lastMove), clickCount: 0, modifiers: mods(lastMove) })
  })
}

function wheel(e: WheelEvent): void {
  const scale = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1
  send({ type: 'wheel', ...at(e), deltaX: e.deltaX * scale, deltaY: e.deltaY * scale, modifiers: mods(e) })
}

function key(event: 'keyDown' | 'keyUp', e: KeyboardEvent): void {
  if (e.ctrlKey && e.key === ']') {
    canvas.value?.blur() // the documented way out: every other key belongs to the remote page
    return
  }
  e.preventDefault()
  send({ type: 'key', event, key: e.key, code: e.code, keyCode: e.keyCode, modifiers: mods(e) })
  const printable = e.key.length === 1 && !e.ctrlKey && !e.metaKey
  if (event === 'keyDown' && (printable || e.key === 'Enter')) {
    send({ type: 'key', event: 'char', key: e.key, code: e.code, text: printable ? e.key : '\r', keyCode: e.keyCode, modifiers: mods(e) })
  }
}

defineExpose({ send, reconnect: connect })
watch(() => [props.profileId, props.path, props.targetId] as const, () => {
  clearTimeout(retryTimer) // a retry of the previous stream would replace this one
  retries = 0
  connect()
}, { immediate: true, flush: 'post' })
onBeforeUnmount(() => {
  clearTimeout(retryTimer)
  cancelAnimationFrame(moveFrame)
  const sock = ws
  ws = null
  sock?.close()
})
</script>

<template>
  <div class="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden rounded-xl bg-black/90">
    <canvas v-if="readOnly" ref="canvas" class="max-h-full max-w-full" role="img" aria-label="Shared browser tab" />
    <canvas
      v-else
      ref="canvas"
      tabindex="0"
      class="max-h-full max-w-full cursor-default outline-none focus-visible:ring-2 focus-visible:ring-accent"
      aria-label="Remote page. Keyboard input goes to the page while focused; press Ctrl+] to release focus."
      @mousedown.prevent="mouse('mousePressed', $event)"
      @mouseup="mouse('mouseReleased', $event)"
      @mousemove="move"
      @wheel.prevent="wheel"
      @contextmenu.prevent
      @keydown="key('keyDown', $event)"
      @keyup="key('keyUp', $event)"
    />
    <div v-if="state !== 'live' || error" class="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/60 text-white">
      <p>{{ error || (state === 'connecting' ? 'Connecting to the page…' : 'Live view disconnected') }}</p>
      <button v-if="state === 'closed'" class="btn" @click="connect">Reconnect</button>
    </div>
  </div>
</template>

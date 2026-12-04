<script setup lang="ts">
// The camera's frame: the source placed by fit, zoom and pan (framing.ts, the backend's own arithmetic). Drag the
// picture to move it, wheel or +/- to zoom, arrows to nudge; "What pages get" is the frame LDS renders for these
// settings (POST cameras/frame), so the editor never guesses.
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { apiBlob, ApiError } from '../../api/client'
import type { CameraFit, CameraSettings, CameraSource } from '../../api/types'
import InfoTip from '../../components/InfoTip.vue'
import { panBy, place, type Placement } from './framing'

const props = defineProps<{ source: CameraSource; settings: CameraSettings }>()
const emit = defineEmits<{ change: [Partial<CameraSettings>] }>()

const s = computed(() => props.settings)
const sourceUrl = ref<string | null>(null)
const natural = ref({ w: 0, h: 0 })
const resultUrl = ref<string | null>(null)
const problem = ref('')
const busy = ref(false)
const stage = ref<HTMLDivElement | null>(null)
// a stream LDS receives: a frame only on request (fetching listens on the camera's port for up to 20 s)
const manual = computed(() => props.source.listen)

const box = computed<Placement>(() => place(natural.value.w, natural.value.h, s.value))
const boxStyle = computed(() => ({
  left: `${(box.value.x / s.value.width) * 100}%`,
  top: `${(box.value.y / s.value.height) * 100}%`,
  width: `${(box.value.w / s.value.width) * 100}%`,
  height: `${(box.value.h / s.value.height) * 100}%`,
}))

async function frame(kind: 'source' | 'camera'): Promise<string | null> {
  try {
    const blob = await apiBlob('cameras/frame', { method: 'POST', body: { source: props.source, settings: props.settings, stage: kind } })
    problem.value = ''
    return URL.createObjectURL(blob)
  } catch (e) {
    problem.value = e instanceof ApiError ? `${e.message}${e.hint ? ` — ${e.hint}` : ''}` : String(e)
    return null
  }
}

function swap(target: typeof sourceUrl, url: string | null): void {
  if (target.value) URL.revokeObjectURL(target.value)
  target.value = url
}

async function loadSource(): Promise<void> {
  busy.value = true
  swap(sourceUrl, await frame('source'))
  busy.value = false
  if (sourceUrl.value) await loadResult()
}
async function loadResult(): Promise<void> {
  swap(resultUrl, await frame('camera'))
}

// what feeds the frame (source, crop, turn, mirror) needs a new source picture; anything else only a new result
let sourceTimer: ReturnType<typeof setTimeout> | undefined
let resultTimer: ReturnType<typeof setTimeout> | undefined
watch(
  () => JSON.stringify([props.source, s.value.crop, s.value.rotate, s.value.mirror]),
  () => {
    clearTimeout(sourceTimer)
    if (!manual.value) sourceTimer = setTimeout(loadSource, 500)
  },
  { immediate: true },
)
watch(
  () => JSON.stringify(props.settings),
  () => {
    clearTimeout(resultTimer)
    if (sourceUrl.value) resultTimer = setTimeout(loadResult, 700)
  },
)
onBeforeUnmount(() => {
  clearTimeout(sourceTimer)
  clearTimeout(resultTimer)
  swap(sourceUrl, null)
  swap(resultUrl, null)
})

function onLoad(e: Event): void {
  const img = e.target as HTMLImageElement
  natural.value = { w: img.naturalWidth, h: img.naturalHeight }
}

const round = (v: number, step: number) => Math.round(v / step) * step
function zoomTo(z: number): void {
  emit('change', { zoom: round(Math.max(0.1, Math.min(8, z)), 0.01) })
}
function setFit(fit: CameraFit): void {
  emit('change', { fit, zoom: 1, pan_x: 0, pan_y: 0 })
}

let drag: { x: number; y: number; from: Placement } | null = null
function down(e: PointerEvent): void {
  if (!sourceUrl.value) return
  stage.value?.setPointerCapture(e.pointerId)
  drag = { x: e.clientX, y: e.clientY, from: box.value }
}
function move(e: PointerEvent): void {
  if (!drag || !stage.value) return
  const k = s.value.width / stage.value.clientWidth // screen px -> camera px
  const pan = panBy(drag.from, s.value, (e.clientX - drag.x) * k, (e.clientY - drag.y) * k)
  emit('change', { pan_x: round(pan.pan_x, 0.001), pan_y: round(pan.pan_y, 0.001) })
}
function up(): void {
  drag = null
}
function wheel(e: WheelEvent): void {
  zoomTo(s.value.zoom * Math.exp(-e.deltaY * 0.0015))
}
function key(e: KeyboardEvent): void {
  const nudge = { ArrowLeft: [-0.05, 0], ArrowRight: [0.05, 0], ArrowUp: [0, -0.05], ArrowDown: [0, 0.05] }[e.key]
  if (nudge) {
    const clamp = (v: number) => Math.max(-1, Math.min(1, round(v, 0.001)))
    emit('change', { pan_x: clamp(s.value.pan_x + nudge[0]!), pan_y: clamp(s.value.pan_y + nudge[1]!) })
  } else if (e.key === '+' || e.key === '=') zoomTo(s.value.zoom * 1.1)
  else if (e.key === '-') zoomTo(s.value.zoom / 1.1)
  else return
  e.preventDefault()
}

const FITS: { value: CameraFit; label: string; hint: string }[] = [
  { value: 'contain', label: 'Fit', hint: 'The whole picture, the background around it' },
  { value: 'cover', label: 'Fill', hint: 'Fills the frame, what overflows is cut: no bars, as a real camera' },
  { value: 'stretch', label: 'Stretch', hint: 'To the frame’s shape (distorts a picture of another shape)' },
]
</script>

<template>
  <div class="grid gap-3 md:grid-cols-[3fr_2fr]">
    <div class="space-y-2">
      <div
        ref="stage"
        class="relative w-full cursor-move touch-none select-none overflow-hidden rounded-lg bg-black outline-none ring-accent focus-visible:ring-2"
        :style="{ aspectRatio: `${s.width} / ${s.height}` }"
        tabindex="0"
        role="application"
        :aria-label="`Camera frame ${s.width}×${s.height}: drag or use the arrow keys to move the picture, the wheel or + and - to zoom`"
        @pointerdown="down"
        @pointermove="move"
        @pointerup="up"
        @pointercancel="up"
        @wheel.prevent="wheel"
        @keydown="key"
      >
        <img
          v-if="sourceUrl && s.background === 'blur'"
          :src="sourceUrl"
          alt=""
          draggable="false"
          class="absolute inset-0 h-full w-full scale-110 object-cover opacity-90 blur-lg"
        />
        <img v-if="sourceUrl" :src="sourceUrl" alt="The source in the camera's frame" draggable="false" class="absolute max-w-none" :style="boxStyle" @load="onLoad" />
        <p v-if="!sourceUrl" class="absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-white/80">
          {{ busy ? 'Getting a frame of the source…' : problem || (manual ? 'Start sending from the program, then get a frame.' : 'No frame yet.') }}
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-1">
        <!-- what each fit does: in the (?) after them, by click and keyboard (never on hover only) -->
        <button
          v-for="f in FITS"
          :key="f.value"
          type="button"
          class="btn btn-sm"
          :aria-pressed="s.fit === f.value"
          :class="s.fit === f.value ? 'border-transparent bg-accent-soft text-on-accent-soft' : ''"
          @click="setFit(f.value)"
        >
          {{ f.label }}
        </button>
        <InfoTip label="Fit, Fill and Stretch">
          <dl>
            <template v-for="f in FITS" :key="f.value"><dt>{{ f.label }}</dt><dd>{{ f.hint }}</dd></template>
          </dl>
        </InfoTip>
        <button type="button" class="btn btn-sm" data-tip="Centre the picture" @click="emit('change', { pan_x: 0, pan_y: 0 })">Centre<span class="sr-only"> the picture</span></button>
        <label class="ml-2 flex items-center gap-1 text-xs">
          Zoom
          <input
            type="range"
            min="0.1"
            max="4"
            step="0.01"
            class="w-28 accent-accent"
            :value="s.zoom"
            aria-label="Zoom"
            @input="zoomTo(Number(($event.target as HTMLInputElement).value))"
          />
          <output class="w-10 tabular-nums">{{ s.zoom.toFixed(2) }}×</output>
        </label>
        <label class="flex items-center gap-1 text-xs">
          Around a smaller picture
          <select class="input w-auto" :value="s.background" @change="emit('change', { background: ($event.target as HTMLSelectElement).value as CameraSettings['background'] })">
            <option value="black">black</option>
            <option value="blur">the picture, blurred</option>
          </select>
        </label>
        <button v-if="manual" type="button" class="btn btn-sm" :disabled="busy" @click="loadSource">Get a frame</button>
      </div>
      <p v-if="problem && sourceUrl" class="text-xs text-danger" role="alert">{{ problem }}</p>
    </div>
    <figure class="space-y-1">
      <div class="flex items-center justify-center overflow-hidden rounded-lg bg-black" :style="{ aspectRatio: `${s.width} / ${s.height}` }">
        <img v-if="resultUrl" :src="resultUrl" alt="The camera's frame as pages get it" class="max-h-full max-w-full" />
      </div>
      <figcaption class="text-xs text-muted">What pages get, rendered by LDS ({{ s.width }}×{{ s.height }}).</figcaption>
    </figure>
  </div>
</template>

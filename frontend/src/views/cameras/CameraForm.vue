<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api, ApiError } from '../../api/client'
import type { Camera, SourceKind } from '../../api/types'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import MediaPicker from '../../components/MediaPicker.vue'
import Modal from '../../components/Modal.vue'
import Section from '../../components/Section.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { useCatalog } from '../../stores/catalog'
import { useUi } from '../../stores/ui'
import { BACKENDS, draftFrom, PATTERNS, PRESETS, streamPresets, toBody, WEBCAM_FPS } from './cameraDraft'
import FramingEditor from './FramingEditor.vue'

const props = defineProps<{ camera?: Camera }>()
const emit = defineEmits<{ close: []; saved: [Camera] }>()
const ui = useUi()
const catalog = useCatalog()
const d = ref(draftFrom(props.camera))
const errors = ref<Record<string, string>>({})
const busy = ref(false)
const setInvalid = provideFieldErrors(errors)

const SOURCES: { value: SourceKind; label: string }[] = [
  { value: 'test_pattern', label: 'Test pattern' },
  { value: 'synthetic', label: 'Synthetic animation' },
  { value: 'file', label: 'Video file' },
  { value: 'image', label: 'Still image' },
  { value: 'v4l2_device', label: 'Physical camera (/dev/videoN)' },
  { value: 'rtsp', label: 'RTSP stream' },
  { value: 'stream', label: 'Network stream (HTTP/HLS/MJPEG, RTMP, SRT, UDP)' },
]
const STREAMS = streamPresets()
const preset = ref('')
const presetHow = computed(() => STREAMS.find((p) => p.id === preset.value)?.how ?? '')
function usePreset(id: string): void {
  const p = STREAMS.find((x) => x.id === id)
  if (!p) return
  preset.value = id
  Object.assign(d.value.source, { kind: p.kind, url: p.url, listen: p.listen })
}
const streamy = computed(() => d.value.source.kind === 'stream' || d.value.source.kind === 'rtsp')
const urlHint = computed(() =>
  d.value.source.listen
    ? 'rtmp://, rtsp://, udp://, rtp:// on 127.0.0.1 only (no authentication); from another device srt://0.0.0.0:PORT?passphrase=… (10–79 characters)'
    : 'http(s):// (HLS, MJPEG, MP4), rtsp://, rtmp(s)://, srt://, udp://, rtp://',
)
const capStatus = (feature: string) => catalog.capabilities.find((c) => c.feature === feature)
const s = computed(() => d.value.settings)
if (!props.camera) {
  d.value.backend = BACKENDS.find((b) => capStatus(b.feature)?.status === 'AVAILABLE')?.value ?? 'chromium_fake_capture'
}

// host_device is the OS camera itself; test patterns need a matching pattern name.
watch(
  () => d.value.backend,
  (b) => {
    if (b === 'host_device') d.value.source.kind = 'v4l2_device'
  },
)
watch(
  () => d.value.source.kind,
  (k) => {
    if ((k === 'test_pattern' || k === 'synthetic') && !PATTERNS[k].includes(d.value.source.pattern)) {
      d.value.source.pattern = PATTERNS[k][0]!
    }
  },
)

function toggleCrop(on: boolean): void {
  d.value.settings.crop = on ? { x: 0, y: 0, width: s.value.width, height: s.value.height } : null
}

async function save(): Promise<void> {
  busy.value = true
  errors.value = {}
  try {
    const body = toBody(d.value)
    const cam = props.camera
      ? await api<Camera>(`cameras/${encodeURIComponent(props.camera.id)}`, { method: 'PUT', body })
      : await api<Camera>('cameras', { method: 'POST', body })
    await catalog.loadCameras()
    ui.toast({ kind: 'success', title: `Camera ${cam.name} saved` })
    emit('saved', cam)
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Camera not saved')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Modal :title="camera ? `Edit camera — ${camera.name}` : 'New camera'" size="lg" variant="sheet" @close="emit('close')">
    <template v-if="camera?.status === 'running' || camera?.status === 'ready'" #header>
      <InfoTip label="Editing a running camera">
        A new picture (photo, video, stream, effects) applies to the running camera live — browsers keep it open.
      </InfoTip>
      <InfoTip kind="warn" label="Editing a running camera">A different size, name or backend restarts it.</InfoTip>
    </template>
    <form id="camera-form" class="space-y-6" @submit.prevent="save">
      <p v-if="errors['']" class="text-xs text-danger" role="alert">{{ errors[''] }}</p>
      <div class="grid gap-4 sm:grid-cols-2">
        <Field label="Internal name (LDS only)" path="name" hint="How LDS lists the camera; pages never see it">
          <input v-model="d.name" class="input" maxlength="128" required autofocus />
        </Field>
        <Field label="Backend" path="backend">
          <select v-model="d.backend" class="input">
            <option v-for="b in BACKENDS" :key="b.value" :value="b.value" :disabled="capStatus(b.feature)?.status !== 'AVAILABLE'">
              {{ b.label }}{{ capStatus(b.feature)?.status === 'AVAILABLE' ? '' : ` (${capStatus(b.feature)?.reason || 'unavailable'})` }}
            </option>
          </select>
        </Field>
        <Field
          v-if="d.backend === 'v4l2loopback'"
          label="OS device name (registered in the OS)"
          path="os_label"
          hint="1–31 letters, digits, spaces, . ( ) -."
          help="Browsers show it as the camera label. Empty: the internal name."
        >
          <input v-model="d.os_label" class="input" maxlength="31" pattern="[\w .\(\)\-]{1,31}" />
        </Field>
        <Field
          v-else-if="d.backend === 'chromium_fake_capture'"
          label="Camera name (as pages read it)"
          path="os_label"
          help="Any printable name up to 127 bytes, e.g. a device's own: “FaceTime HD Camera”, “Камера MacBook Air (0000:0001)”. LDS builds show it; other Chromium builds show fake_device_0. Empty: the internal name."
        >
          <input v-model="d.os_label" class="input" maxlength="127" />
        </Field>
        <p v-else class="self-end pb-1 text-xs text-muted">The physical camera keeps its own OS name.</p>
      </div>

      <Section hid="h-cam-source" title="Source" :level="3">
        <template v-if="streamy && d.backend === 'chromium_fake_capture'" #help>
          <InfoTip label="Live streams in the browser">
            Live in the browser: pages get what the stream shows now; when it stops, the
            last picture stays and LDS reconnects.
          </InfoTip>
        </template>
        <div class="grid gap-4 sm:grid-cols-2">
          <Field label="Kind" path="source.kind">
            <select v-model="d.source.kind" class="input" :disabled="d.backend === 'host_device'">
              <option v-for="k in SOURCES" :key="k.value" :value="k.value">{{ k.label }}</option>
            </select>
          </Field>
          <Field v-if="d.source.kind === 'test_pattern' || d.source.kind === 'synthetic'" label="Pattern" path="source.pattern">
            <select v-model="d.source.pattern" class="input">
              <option v-for="p in PATTERNS[d.source.kind]" :key="p" :value="p">{{ p }}</option>
            </select>
          </Field>
          <Field
            v-else-if="d.source.kind === 'file' || d.source.kind === 'image'"
            :label="d.source.kind === 'image' ? 'Photo' : 'Video'"
            path="source"
            :hint="d.source.kind === 'image' ? 'Replacing the photo in the media library updates the running camera' : undefined"
          >
            <MediaPicker v-model="d.source.path" :kind="d.source.kind === 'image' ? 'image' : 'video'" :label="d.source.kind === 'image' ? 'Photo' : 'Video'" />
          </Field>
          <Field v-else-if="d.source.kind === 'v4l2_device'" label="Device" path="source">
            <input v-model.trim="d.source.device" class="input font-mono" placeholder="/dev/video0" pattern="/dev/video\d{1,3}" required />
          </Field>
          <template v-else-if="streamy">
            <Field label="Program" path="source.listen" hint="Fills the address; edit it as the program needs">
              <select class="input" :value="preset" @change="usePreset(($event.target as HTMLSelectElement).value)">
                <option value="">— your own address —</option>
                <option v-for="p in STREAMS" :key="p.id" :value="p.id">{{ p.label }}</option>
              </select>
            </Field>
            <Field
              :label="d.source.listen ? 'Address LDS listens on' : d.source.kind === 'rtsp' ? 'RTSP URL' : 'Stream URL'"
              path="source"
              class="sm:col-span-2"
              :hint="d.source.listen ? undefined : urlHint"
              :help="d.source.listen ? urlHint : undefined"
            >
              <input v-model.trim="d.source.url" class="input font-mono" placeholder="https://example.org/live/index.m3u8" required />
            </Field>
            <label class="opt-label sm:col-span-2">
              <input v-model="d.source.listen" type="checkbox" />
              LDS receives the stream: the program sends to LDS (OBS, vMix, Larix, ffmpeg)
            </label>
            <p v-if="presetHow" class="text-xs text-muted sm:col-span-2">{{ presetHow }}</p>
          </template>
          <label v-if="d.source.kind === 'file'" class="opt-label"><input v-model="d.settings.loop" type="checkbox" /> Loop the file</label>
        </div>
      </Section>

      <Section hid="h-cam-output" title="Output" :level="3">
        <div class="space-y-4">
          <div class="flex flex-wrap items-center gap-1.5">
            <span class="label w-full">Camera mode (real webcams offer only these)</span>
            <button
              v-for="p in PRESETS"
              :key="`${p.width}x${p.height}`"
              type="button"
              class="chip tabular-nums"
              :aria-pressed="s.width === p.width && s.height === p.height"
              :class="s.width === p.width && s.height === p.height ? 'bg-accent-soft font-medium text-on-accent-soft' : ''"
              @click="Object.assign(d.settings, p)"
            >
              <Icon v-if="s.width === p.width && s.height === p.height" name="check" :size="14" />{{ p.width }}×{{ p.height }}
            </button>
          </div>
          <div class="grid gap-4 sm:grid-cols-3">
            <Field label="Resolution" path="settings.width">
              <output class="input tabular-nums">{{ d.settings.width }}×{{ d.settings.height }}</output>
            </Field>
            <Field label="FPS" path="settings.fps">
              <select v-model.number="d.settings.fps" class="input">
                <option v-for="f in WEBCAM_FPS" :key="f" :value="f">{{ f }}</option>
              </select>
            </Field>
            <Field label="Rotate" path="settings.rotate">
              <select v-model.number="d.settings.rotate" class="input">
                <option v-for="r in [0, 90, 180, 270]" :key="r" :value="r">{{ r }}°</option>
              </select>
            </Field>
          </div>
          <div class="grid gap-4 sm:grid-cols-2">
            <Field :label="`Brightness ${s.brightness.toFixed(2)}`" path="settings.brightness">
              <input v-model.number="d.settings.brightness" type="range" min="-1" max="1" step="0.05" class="w-full accent-accent" />
            </Field>
            <Field :label="`Contrast ${s.contrast.toFixed(2)}`" path="settings.contrast">
              <input v-model.number="d.settings.contrast" type="range" min="0" max="3" step="0.05" class="w-full accent-accent" />
            </Field>
          </div>
          <div class="flex flex-wrap items-center gap-x-6 gap-y-2">
            <label class="opt-label"><input v-model="d.settings.mirror" type="checkbox" /> Mirror</label>
            <label class="opt-label"><input v-model="d.settings.timestamp" type="checkbox" /> Timestamp overlay</label>
            <label class="opt-label">
              <input type="checkbox" :checked="s.crop !== null" @change="toggleCrop(($event.target as HTMLInputElement).checked)" />
              Crop the source before scaling
            </label>
          </div>
          <div v-if="d.settings.crop" class="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <Field label="Crop x" path="settings.crop.x"><input v-model.number="d.settings.crop.x" class="input" type="number" min="0" required /></Field>
            <Field label="Crop y" path="settings.crop.y"><input v-model.number="d.settings.crop.y" class="input" type="number" min="0" required /></Field>
            <Field label="Crop width" path="settings.crop.width"><input v-model.number="d.settings.crop.width" class="input" type="number" min="16" required /></Field>
            <Field label="Crop height" path="settings.crop.height"><input v-model.number="d.settings.crop.height" class="input" type="number" min="16" required /></Field>
          </div>
        </div>
      </Section>

      <Section hid="h-cam-framing" title="Framing" :level="3">
        <FramingEditor
          v-if="d.backend !== 'host_device'"
          :source="d.source"
          :settings="d.settings"
          @change="(patch) => Object.assign(d.settings, patch)"
        />
      </Section>
    </form>
    <template #footer>
      <button class="btn btn-text" @click="emit('close')">Cancel</button>
      <button class="btn btn-primary" form="camera-form" :disabled="busy">{{ camera ? 'Save' : 'Create camera' }}</button>
    </template>
  </Modal>
</template>

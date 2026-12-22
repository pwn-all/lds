<script setup lang="ts">
// Capture options: a row of chips that says what is on, and a panel that changes it — a bottom sheet on phones, a card
// anchored to the chips on wider screens. A native <dialog> opened with showModal(): the page behind is inert (focus
// stays inside), Escape, the backdrop and the close buttons close it, and the browser gives the focus back to the chips.
import { computed, ref, useId } from 'vue'
import type { DeviceHint } from '../../core/types'
import Tip from './Tip.vue'

export interface CaptureOpts {
  benchmarks: boolean
  media: boolean
  deep: boolean
  lfa: boolean
  publicStun: boolean
}
const props = defineProps<{ opts: CaptureOpts; device: DeviceHint; lfaSupported: boolean; staticMode: boolean; autosave: boolean; disabled: boolean; stunHost: string }>()

type Key = keyof CaptureOpts
interface Row { key: Key; chip: string; title: string; line: string; tip: string; warn?: boolean; icon: string }
// Material Symbols-style 24 px paths: speed, photo_camera, match_case, public
const ICON = {
  speed: 'M20.38 8.57l-1.23 1.85a8 8 0 0 1-.22 7.58H5.07A8 8 0 0 1 15.58 6.85l1.85-1.23A10 10 0 0 0 3.35 19a2 2 0 0 0 1.72 1h13.85a2 2 0 0 0 1.74-1 10 10 0 0 0-.27-10.44zm-9.79 6.84a2 2 0 0 0 2.83 0l5.66-8.49-8.49 5.66a2 2 0 0 0 0 2.83z',
  camera: 'M12 15.2a3.2 3.2 0 1 0 0-6.4 3.2 3.2 0 0 0 0 6.4zM9 2 7.17 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V6a2 2 0 0 0-2-2h-3.17L15 2H9zm3 15a5 5 0 1 1 0-10 5 5 0 0 1 0 10z',
  chip: 'M9 3v2H7a2 2 0 0 0-2 2v2H3v2h2v2H3v2h2v2a2 2 0 0 0 2 2h2v2h2v-2h2v2h2v-2h2a2 2 0 0 0 2-2v-2h2v-2h-2v-2h2V9h-2V7a2 2 0 0 0-2-2h-2V3h-2v2h-2V3H9zM7 7h10v10H7V7zm2 2v6h6V9H9z',
  font: 'M2.5 4v3h5v12h3V7h5V4h-13zm19 5h-9v3h3v7h3v-7h3V9z',
  public: 'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm-1 17.93A8 8 0 0 1 4 12c0-.62.08-1.21.21-1.79L9 15v1a2 2 0 0 0 2 2v1.93zm6.9-2.54A2 2 0 0 0 16 16h-1v-3a1 1 0 0 0-1-1H8v-2h2a1 1 0 0 0 1-1V7h2a2 2 0 0 0 2-2v-.41A8 8 0 0 1 17.9 17.39z',
}
const rows = computed<Row[]>(() => [
  { key: 'benchmarks', chip: 'Benchmarks', icon: ICON.speed, title: 'Benchmarks', line: 'CPU, JavaScript, GPU and audio timings',
    tip: "Timings in each run, compared with real devices of the same class, and for LDS's performance profile. About ten seconds per run on a phone." },
  { key: 'media', chip: 'Camera & mic', icon: ICON.camera, title: 'Camera and microphone', line: 'Names, facing and modes',
    tip: (props.autosave ? 'This page requests access on opening. ' : '') +
      'With this option on, the capture requests access to check camera and microphone names, controls, formats, resolutions and frame rates. No image or sound is kept.' },
  { key: 'deep', chip: 'Hardware detail', icon: ICON.chip, title: 'Hardware and system detail', line: 'Caches, cores, codecs, GPU arithmetic, text pixels',
    tip: 'Once after the runs, about half a minute: what the processor, the graphics chip, the encoders and the system\'s text and fonts do, measured rather than asked. Keep the page in front. A desktop browser may ask to see your screens (their names and places).' },
  ...(props.lfaSupported ? [{ key: 'lfa' as Key, chip: 'All fonts', icon: ICON.font, title: 'Every installed font', line: 'The full list through Local Font Access',
    tip: 'The browser asks for Local Font Access when the capture starts; the page then has the complete list of installed fonts instead of a probe of known names.' }] : []),
  ...(props.staticMode ? [{ key: 'publicStun' as Key, chip: 'Public STUN', icon: ICON.public, title: 'Public address through WebRTC', line: 'One request to a public STUN server', warn: true,
    tip: `Sends one WebRTC (STUN) request to ${props.stunHost}, a third party, which sees your IP address. Off by default; with your own server the page uses its own STUN.` }] : []),
])
const on = computed(() => rows.value.filter((r) => props.opts[r.key]).map((r) => r.chip))

const dialog = ref<HTMLDialogElement>()
const opener = ref<HTMLButtonElement>()
const isOpen = ref(false)
const uid = useId()

function open(): void {
  const d = dialog.value
  const b = opener.value?.getBoundingClientRect()
  if (!d || !b) return
  d.showModal()
  isOpen.value = true
  // wider screens: under the chips (or above them when the room below is short), inside the viewport
  const w = d.offsetWidth
  const h = d.offsetHeight
  let top = b.bottom + 8
  if (top + h > innerHeight - 16) top = Math.max(16, Math.min(b.top - 8 - h, innerHeight - 16 - h))
  d.style.setProperty('--top', `${Math.max(16, top)}px`)
  d.style.setProperty('--left', `${Math.max(16, Math.min(b.left, innerWidth - 16 - w))}px`)
}
const close = () => dialog.value?.close()
// a click on the dialog element itself (not its content) is a click on the backdrop
const onClick = (e: MouseEvent) => e.target === dialog.value && close()
</script>

<template>
  <button ref="opener" type="button" class="opt-summary" aria-haspopup="dialog" :aria-expanded="isOpen" :aria-controls="`${uid}-sheet`" @click="open">
    <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M3 17v2h6v-2H3zM3 5v2h10V5H3zm10 16v-2h8v-2h-8v-2h-2v6h2zM7 9v2H3v2h4v2h2V9H7zm14 4v-2H11v2h10zm-6-4h2V7h4V5h-4V3h-2v6z" /></svg>
    <span class="sr-only">Options:</span>
    <span v-for="c in on" :key="c" class="opt-chip">{{ c }}</span>
    <span v-if="!on.length" class="opt-chip opt-chip-off">Options</span>
  </button>

  <dialog :id="`${uid}-sheet`" ref="dialog" class="sheet" :aria-labelledby="`${uid}-title`" @close="isOpen = false" @click="onClick">
    <div class="sheet-in">
      <span class="grabber" aria-hidden="true" />
      <div class="sheet-head">
        <h2 :id="`${uid}-title`">Capture options</h2>
        <button type="button" class="icon-btn" @click="close">
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M19 6.41 17.59 5 12 10.59 6.41 5 5 6.41 10.59 12 5 17.59 6.41 19 12 13.41 17.59 19 19 17.59 13.41 12z" /></svg>
          <span class="sr-only">Close options</span>
        </button>
      </div>
      <ul class="opt-list">
        <li v-for="r in rows" :key="r.key" class="opt-item">
          <span class="opt-icon" :data-on="opts[r.key]"><svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true"><path :d="r.icon" /></svg></span>
          <span class="opt-text">
            <label :for="`${uid}-${r.key}`" class="opt-title">{{ r.title }}</label>
            <span class="opt-line">{{ r.line }}</span>
          </span>
          <Tip :label="r.title" :text="r.tip" :kind="r.warn ? 'warn' : 'help'" />
          <input :id="`${uid}-${r.key}`" v-model="opts[r.key]" type="checkbox" role="switch" class="switch" :disabled="disabled">
        </li>
      </ul>
      <section class="opt-device" :aria-labelledby="`${uid}-device`">
        <div class="row">
          <h3 :id="`${uid}-device`">For the LDS export</h3>
          <Tip label="device fields" text="How LDS's Device Lab will name and file this device. Nothing else uses them." />
        </div>
        <label class="field">Device name<input v-model="device.name" type="text" maxlength="128" autocomplete="off"></label>
        <div class="field-pair">
          <label class="field">Type
            <select v-model="device.device_type"><option v-for="t in ['desktop', 'laptop', 'phone', 'tablet', 'other']" :key="t" :value="t">{{ t }}</option></select>
          </label>
          <label class="field">Platform
            <select v-model="device.platform"><option v-for="p in ['windows', 'macos', 'linux', 'android', 'ios', 'ipados', 'chromeos', 'other']" :key="p" :value="p">{{ p }}</option></select>
          </label>
        </div>
      </section>
      <div class="sheet-foot">
        <button type="button" class="btn btn-filled" @click="close">Done</button>
      </div>
    </div>
  </dialog>
</template>

<script setup lang="ts">
import { computed, onMounted, watch } from 'vue'
import { useRouter } from 'vue-router'
import type { ProfileEditable } from '../../../api/types'
import Field from '../../../components/Field.vue'
import Icon from '../../../components/Icon.vue'
import InfoTip from '../../../components/InfoTip.vue'
import MediaPicker from '../../../components/MediaPicker.vue'
import Section from '../../../components/Section.vue'
import { useCatalog } from '../../../stores/catalog'

const props = defineProps<{ d: ProfileEditable }>()
const catalog = useCatalog()
const caps = computed(() => catalog.capabilities.find((c) => c.feature === 'media.virtual_microphone'))
// a virtual microphone always has a source; a tone until the user picks something else
watch(
  () => props.d.media.microphone,
  (m) => {
    if (m === 'virtual' && !props.d.media.microphone_source) {
      props.d.media.microphone_source = { kind: 'tone', path: null, url: null, loop: true, frequency: 440 }
    }
  },
  { immediate: true },
)
// rendered only while a source exists (the watch above creates one)
const src = computed(() => props.d.media.microphone_source!)
const studio = useRouter().resolve({ name: 'camera' }).href
const cam = computed(() => (props.d.camera_id ? catalog.cameraById.get(props.d.camera_id) : undefined))
onMounted(() => void catalog.loadCameras().catch(() => undefined))
const SOURCES = [
  ['file', 'Audio file'],
  ['stream', 'Audio stream (URL)'],
  ['tone', 'Test tone'],
  ['silence', 'Silence'],
] as const
</script>

<template>
  <div class="space-y-5">
    <Field label="Virtual camera" path="camera_id" class="md:w-1/2">
      <select v-model="d.camera_id" class="input">
        <option :value="null">None (Chromium default devices)</option>
        <option v-for="c in catalog.cameras" :key="c.id" :value="c.id">{{ c.name }} — {{ c.backend }} ({{ c.status }})</option>
      </select>
      <a :href="studio" target="_blank" rel="noopener" class="link mt-1 inline-block text-xs">Manage cameras in Camera Studio ↗</a>
      <template v-if="cam" #help>
        The camera starts with the profile if it is not running. Grant the camera permission (Permissions tab) to skip the prompt.
      </template>
    </Field>
    <div v-if="cam" class="space-y-1 rounded-xl bg-low p-4 text-xs">
      <p><b>{{ cam.name }}</b> · {{ cam.backend }} · {{ cam.settings.width }}×{{ cam.settings.height }} @ {{ cam.settings.fps }} fps</p>
      <p>Pages see it as: {{ cam.backend === 'v4l2loopback' ? `“${cam.os_label}”` : cam.compatibility.browser_label ?? 'the physical device name' }}</p>
      <InfoTip v-if="cam.compatibility.visibility" kind="warn" label="Visibility" lazy trigger-class="chip-caveat">
        <template #trigger><Icon name="alert-triangle" :size="14" />Visibility</template>
        <b>Visibility:</b> {{ cam.compatibility.visibility }}
      </InfoTip>
    </div>
    <Field label="Microphone" path="media.microphone" class="md:w-1/2">
      <select v-model="d.media.microphone" class="input">
        <option value="none">The host's devices</option>
        <option value="virtual" :disabled="caps?.status !== 'AVAILABLE'">
          Virtual microphone and speakers{{ caps && caps.status !== 'AVAILABLE' ? ` (${caps.reason || 'unavailable'})` : '' }}
        </option>
        <option value="fake_file">Chromium fake capture from a WAV file</option>
      </select>
    </Field>
    <Section
      v-if="d.media.microphone === 'virtual' && d.media.microphone_source"
      hid="h-virtual-mic"
      title="Virtual microphone — pages see only these two devices"
      :level="3"
    >
      <div class="grid gap-4 md:grid-cols-2">
        <Field label="Microphone name" path="media.microphone_label" hint="As pages list it, e.g. Microphone Array (Realtek(R) Audio)">
          <input v-model="d.media.microphone_label" class="input" maxlength="63" required />
        </Field>
        <Field label="Speakers name" path="media.speakers_label" hint="The audio output pages see">
          <input v-model="d.media.speakers_label" class="input" maxlength="63" required />
        </Field>
        <fieldset class="md:col-span-2">
          <legend class="label mb-1">Sound from</legend>
          <div class="seg">
            <label v-for="[value, text] in SOURCES" :key="value"><input v-model="src.kind" type="radio" name="sound-from" :value="value" /><span>{{ text }}</span></label>
          </div>
        </fieldset>
        <Field v-if="src.kind === 'file'" label="Audio file" path="media.microphone_source">
          <MediaPicker v-model="src.path" kind="audio" label="Audio file" />
          <label class="opt-label mt-1 text-xs"><input v-model="src.loop" type="checkbox" /> Loop (else silence after the end)</label>
        </Field>
        <Field
          v-else-if="src.kind === 'stream'"
          label="Stream URL"
          path="media.microphone_source"
          help="http(s):// (Icecast, MP3/AAC/OGG, HLS), rtsp://, rtmp(s)://, srt://, udp:// — reconnects on its own; silence while it is down"
        >
          <input v-model.trim="src.url" class="input font-mono" placeholder="https://radio.example.org/live.mp3" required />
        </Field>
        <Field v-else-if="src.kind === 'tone'" label="Frequency (Hz)" path="media.microphone_source.frequency">
          <input v-model.number="src.frequency" class="input" type="number" min="20" max="20000" />
        </Field>
        <div v-else class="hidden md:block" />
        <Field label="Sample rate" path="media.sample_rate" hint="Real microphones: 44.1 or 48 kHz">
          <select v-model.number="d.media.sample_rate" class="input"><option :value="48000">48000 Hz</option><option :value="44100">44100 Hz</option></select>
        </Field>
        <Field label="Channels" path="media.channels">
          <select v-model.number="d.media.channels" class="input"><option :value="1">Mono</option><option :value="2">Stereo</option></select>
        </Field>
      </div>
    </Section>
    <Field v-if="d.media.microphone === 'fake_file'" label="WAV file path (on the LDS host)" path="media.microphone_file">
      <input v-model.trim="d.media.microphone_file" class="input font-mono" placeholder="/path/to/audio.wav" />
    </Field>
  </div>
</template>


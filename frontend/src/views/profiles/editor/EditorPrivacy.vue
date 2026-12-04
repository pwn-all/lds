<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../../../api/client'
import type { GpuIdentityMode, LabList, ProfileEditable, WebGLIdentity } from '../../../api/types'
import CopyButton from '../../../components/CopyButton.vue'
import Field from '../../../components/Field.vue'
import InfoTip from '../../../components/InfoTip.vue'
import NumInput from '../../../components/NumInput.vue'
import Section from '../../../components/Section.vue'
import type { Observation } from '../../../../../capture/src/core/types'
import { useDeviceLab } from '../../../stores/deviceLab'
import { useUi } from '../../../stores/ui'
import { IDENTITY_KEYS, WEBGPU_KEYS, identityFor, identityMode } from './draft'

const props = defineProps<{ d: ProfileEditable; isNew: boolean }>()
const ui = useUi()
const lab = useDeviceLab()

const env = computed(() => props.d.environment)
const mode = computed<GpuIdentityMode>({
  get: () => identityMode(env.value.webgl_identity),
  set: (m) => (env.value.webgl_identity = identityFor(m, env.value.webgl_identity)),
})
const id = computed(() => env.value.webgl_identity as WebGLIdentity) // device mode only
const UNMASKED_KEYS = ['unmasked_vendor', 'unmasked_renderer'] as const
const LABELS: Record<(typeof IDENTITY_KEYS)[number], string> = {
  vendor: 'VENDOR (getParameter)',
  renderer: 'RENDERER (getParameter)',
  unmasked_vendor: 'UNMASKED_VENDOR_WEBGL',
  unmasked_renderer: 'UNMASKED_RENDERER_WEBGL',
}

// Device Lab snapshots to copy the strings from (the Device Lab may be off: then the picker is hidden).
const labOk = ref(false)
const snapshotId = ref('')
const copied = ref('')
onMounted(async () => {
  try {
    await Promise.all([lab.loadSnapshots(), lab.loadDevices()])
    labOk.value = true
  } catch {
    labOk.value = false
  }
})
async function copyFrom(sid: string): Promise<void> {
  copied.value = ''
  if (!sid) return
  try {
    const obs = (await api<LabList<Observation>>(`device-lab/snapshots/${encodeURIComponent(sid)}/observations`)).items
    const get = (cat: string, name: string) => obs.find((o) => o.category === cat && o.name === name && o.status === 'available')?.value
    const val = (name: string) => get('gpu', name)
    const str = (v: unknown) => (typeof v === 'string' && v.trim() ? v : null)
    const engine = str(get('browser', 'engine'))
    if (engine && engine !== 'blink') {
      // Safari's "Apple GPU" or Firefox's strings in a Chrome profile: a combination no Chrome reports
      copied.value = `Not copied: this snapshot is of ${str(get('browser', 'family')) ?? 'a browser'} (${engine}), whose GPU strings Chrome never reports. Choose a snapshot of Chrome or another Chromium browser.`
      return
    }
    const adapter = val('webgpu.adapter')
    const a: Record<string, unknown> = adapter && typeof adapter === 'object' && !Array.isArray(adapter) ? adapter : {}
    const webgpu = Object.fromEntries(WEBGPU_KEYS.map((k) => [k, str(a[k])]))
    const next: WebGLIdentity = { mode: 'device', webgpu }
    // VENDOR/RENDERER stay empty: every Chrome reports 'WebKit'/'WebKit WebGL', the build's own
    for (const k of UNMASKED_KEYS) next[k] = str(val(`webgl.${k}`))
    env.value.webgl_identity = next
    const missing = [...UNMASKED_KEYS.filter((k) => !next[k]), ...WEBGPU_KEYS.filter((k) => !webgpu[k]).map((k) => `webgpu.${k}`)]
    copied.value = missing.length
      ? `Copied. The snapshot has no ${missing.join(', ')}: those stay this host's values unless you fill them in.`
      : 'Copied every string from the snapshot.'
  } catch (e) {
    ui.error(e, 'Could not read the snapshot')
  }
}

async function newSeed(): Promise<void> {
  const ok = await ui.confirm({
    title: 'Draw a new noise seed?',
    message:
      (env.value.noise === 'profile'
        ? "This profile's canvas, WebGL and audio fingerprint will change on every site: sites that recognised it by that " +
          'fingerprint will see a different browser.'
        : 'The noise mode is device, so nothing changes now: the new seed takes effect only when you switch the noise mode to ' +
          'profile.') + ' The old seed cannot be restored. The new seed is drawn when you save.',
    confirmLabel: 'New seed',
    danger: true,
  })
  if (ok) env.value.noise_seed = null
}
</script>

<template>
  <div>
    <Section hid="h-gpu-identity" title="GPU identity (WebGL and WebGPU strings)" :level="3">
      <div class="space-y-4">
        <!-- the selected option is the visible mode line; the (?) holds the selected mode's paragraph -->
        <Field label="GPU identity mode" path="environment.webgl_identity" class="md:w-1/2">
          <select v-model="mode" class="input">
            <option value="host">Host: pages read this machine's GPU strings</option>
            <option value="masked">Masked: a generalised GPU of this machine's class</option>
            <option value="device">Device: pages read the strings below</option>
          </select>
          <template #help>
            <template v-if="mode === 'host'">Nothing is changed: WebGL and WebGPU report this machine's GPU and driver.</template>
            <template v-else-if="mode === 'masked'">
              Pages read one representative GPU of this machine's vendor and generation (LDS's table gpu_buckets.json, like Safari's
              "Apple GPU" or Firefox's sanitised renderer): its strings, WebGPU adapter info, WebGL limits and extension set, the same
              for every LDS profile of that bucket. WEBGL_debug_renderer_info stays offered, as in Chrome. Limits and extensions are only
              lowered, never raised; rendering and shader precision stay this machine's. Without a GPU, WebGL runs in software on
              SwiftShader and pages read the software bucket, not SwiftShader. A GPU in no bucket gets WEBGL_debug_renderer_info
              removed (the validation says so).
            </template>
            <template v-else>
              Reported strings only: rendering, extensions, limits and speed stay this machine's GPU, so a page that measures the GPU can
              see that it does not match.
            </template>
          </template>
          <template v-if="mode !== 'host'" #block>
            Needs the LDS Chromium build (webgl_identity); without it the profile does not start, so pages never see this machine's strings in its place.
          </template>
        </Field>
        <template v-if="mode === 'device'">
          <Field
            v-if="labOk && lab.snapshots.length"
            label="Copy from a Device Lab snapshot"
            class="md:w-1/2"
            help="Fills the fields with the strings captured on that device (overwrites them). Snapshots of Chrome or another Chromium browser only."
          >
            <select v-model="snapshotId" class="input" @change="copyFrom(snapshotId)">
              <option value="">Choose a snapshot of one of your devices…</option>
              <option v-for="s in lab.snapshots" :key="s.id" :value="s.id">{{ lab.snapshotLabel(s.id) }}</option>
            </select>
          </Field>
          <p v-if="copied" class="text-xs" role="status">{{ copied }}</p>
          <div class="grid gap-4 break-words md:grid-cols-2">
            <Field v-for="k in IDENTITY_KEYS" :key="k" :label="LABELS[k]" :path="`environment.webgl_identity.${k}`">
              <input v-model="id[k]" class="input font-mono text-xs" maxlength="256" placeholder="this host's value" />
            </Field>
            <Field v-for="k in WEBGPU_KEYS" :key="`gpu-${k}`" :label="`WebGPU adapter ${k}`" :path="`environment.webgl_identity.webgpu.${k}`">
              <input
                :value="id.webgpu?.[k] ?? ''"
                class="input font-mono text-xs"
                maxlength="256"
                placeholder="this host's value"
                @input="id.webgpu = { ...id.webgpu, [k]: ($event.target as HTMLInputElement).value }"
              />
            </Field>
          </div>
          <p class="hint">An empty field keeps this host's value, which may contradict the strings you set.</p>
        </template>
      </div>
    </Section>

    <Section hid="h-noise" title="Fingerprint noise (canvas, WebGL, audio)" :level="3">
      <div class="space-y-4">
        <div class="grid gap-4 md:grid-cols-2">
          <Field label="Noise mode" path="environment.noise">
            <select v-model="d.environment.noise" class="input">
              <option value="device">Device: original output, nothing added</option>
              <option value="profile">Profile: LDS noise from this profile's seed</option>
            </select>
            <template #help>
              <template v-if="d.environment.noise === 'device'">Canvas, WebGL and audio read back exactly what this machine produces.</template>
              <template v-else>
                Canvas exports (toDataURL, toBlob, and WebGL readPixels of the canvas itself, not of framebuffers it renders into) change
                in the lowest bit of a few pixels, and OfflineAudioContext output in its lowest bits, chosen by the seed: the same on every
                site, reload and session, different between profiles. It also changes when the LDS Chromium build, the GPU driver or the
                fonts change. What pages display or play stays exact, and so does getImageData unless you turn on “Noise on getImageData too” below.
              </template>
            </template>
            <template v-if="d.environment.noise === 'profile'" #block>
              Needs the LDS Chromium build (profile_noise):
              without it the profile does not start.
            </template>
            <template v-if="d.environment.noise === 'profile'" #caveat>
              Not undetectable: a script that clears the lowest bits, or (without noise on getImageData) compares an export with
              getImageData, gets this machine's original values back and can link profiles that run on it.
            </template>
          </Field>
          <div class="flex items-start gap-1">
            <!-- the buttons stay outside the <label>: their text would become part of the field's name -->
            <Field label="Seed" path="environment.noise_seed" class="flex-1" hint="The seed is stored in the profile: kept on edits and exports, new for a clone.">
              <input
                class="input font-mono text-xs"
                readonly
                :value="d.environment.noise_seed ?? (isNew ? 'drawn when the profile is created' : 'new seed: drawn when you save')"
              />
            </Field>
            <CopyButton v-if="d.environment.noise_seed" :value="d.environment.noise_seed" what="seed" class="mt-6" />
            <button type="button" class="btn mt-6 shrink-0" :disabled="isNew || !d.environment.noise_seed" @click="newSeed">New seed</button>
          </div>
        </div>
        <div class="opt" data-tip-host>
          <label class="opt-label">
            <input v-model="d.environment.noise_readback" type="checkbox" class="switch" :disabled="d.environment.noise !== 'profile'" />
            Noise on getImageData too
          </label>
          <InfoTip label="Noise on getImageData too">
            With profile noise, getImageData of a 2D canvas returns what the canvas would export, with the same static noise, so
            reading a canvas and exporting it agree; putImageData of those pixels is not noised again. WebGL readPixels from
            framebuffers a page renders into stays exact (pages keep data there).
          </InfoTip>
          <!-- one caveat trigger, red as its blocking part -->
          <InfoTip kind="block" label="Noise on getImageData too">
            <div class="tip-part">
              Needs the LDS Chromium build
              (profile_noise_readback): without it the profile does not start.
            </div>
            <div class="tip-part">
              A page that draws a gradient or photo and
              reads it back can tell that this profile changes readouts, which Chrome does not.
            </div>
            <div class="tip-part">
              A page that reads back a canvas of random pixels finds a changed pixel in about one page load in ten,
              on every host.
            </div>
          </InfoTip>
        </div>
      </div>
    </Section>

    <Section hid="h-quiet" title="Browser requests and device APIs" :level="3">
      <div class="opt" data-tip-host>
        <label class="opt-label">
          <input v-model="d.environment.disable_background_networking" type="checkbox" class="switch" />
          Turn off Chromium's own background requests
        </label>
        <InfoTip label="Turn off Chromium's own background requests">
          Chromium's switches --disable-background-networking and --disable-component-update: no component updates
          (update.googleapis.com) and the other updates these switches cover; what Chromium 157 still asks Google for at
          start is off too (stock features NetworkTimeServiceQuerying, PreconnectToSearch, the AI Mode eligibility check, and
          no default spell-check dictionary): a started profile requests nothing the page or you did not cause. Spell check
          turned on for a language in the browser's settings downloads its dictionary then. On for new profiles; pages are not affected.
        </InfoTip>
        <InfoTip kind="warn" label="Turn off Chromium's own background requests">
          Security lists stop
          updating too: a new profile gets no certificate revocation list (CRLSet), only Chromium's small built-in block list,
          a list a profile already downloaded is no longer updated, and the Certificate Transparency log list is not updated
          either.
        </InfoTip>
      </div>
      <div class="opt" data-tip-host>
        <label class="opt-label"><input v-model="d.environment.block_sensors" type="checkbox" class="switch" /> Block motion sensors</label>
        <InfoTip label="Block motion sensors">
          Chromium's sensors permission is denied for every site: the Generic Sensor API (Accelerometer, Gyroscope,
          Magnetometer…) and devicemotion/deviceorientation give no readings, and the permission reads "denied", as when a user
          blocks it. Overrides the sensor rows of the Permissions tab. A choice made for one site in this profile's browser
          stays and wins; new and ephemeral profiles have none.
        </InfoTip>
      </div>
    </Section>

    <Section hid="h-tracking" title="Tracking protection" :level="3">
      <div class="space-y-3">
        <div class="grid gap-4 md:grid-cols-2">
          <Field
            label="WebGPU"
            path="environment.webgpu"
            help="Off: navigator.gpu stays, but no adapter is offered (requestAdapter() resolves null in pages and workers), as in Chrome on a machine without WebGPU support."
          >
            <select v-model="d.environment.webgpu" class="input">
              <option value="gpu">On (this machine's GPU)</option>
              <option value="disabled">Off</option>
            </select>
          </Field>
          <Field label="Battery status" path="environment.battery">
            <select v-model="d.environment.battery" class="input">
              <option value="host">This machine's battery</option>
              <option value="fixed">Fixed: plugged in, 100%</option>
            </select>
            <template #help>Fixed: navigator.getBattery() reports a device plugged in and fully charged and never changes (like Vanadium).</template>
            <template #caveat>Needs the LDS Chromium build (battery_fixed).</template>
          </Field>
          <Field
            label="Network information"
            path="environment.netinfo"
            help="4G: navigator.connection and the ECT/RTT/Downlink hints report Chromium's typical 4G network instead of measured speed, with Chromium's own rounding and ±10% per-site noise."
          >
            <select v-model="d.environment.netinfo" class="input">
              <option value="host">Measured (this connection)</option>
              <option value="4g">Typical 4G</option>
            </select>
          </Field>
          <Field
            label="Do Not Track"
            path="environment.do_not_track"
            help="The DNT: 1 header and navigator.doNotTrack (Chromium's own setting, written before each start). Few sites honour it."
          >
            <select v-model="d.environment.do_not_track" class="input">
              <option :value="null">Not managed (the profile's Chromium setting)</option>
              <option :value="true">Send DNT: 1</option>
              <option :value="false">Do not send</option>
            </select>
          </Field>
        </div>
        <div>
          <div class="opt" data-tip-host>
            <label class="opt-label"><input v-model="d.environment.global_privacy_control" type="checkbox" class="switch" /> Global Privacy Control</label>
            <InfoTip label="Global Privacy Control">
              Sends Sec-GPC: 1 with every request and sets navigator.globalPrivacyControl, a legal opt-out of sale and
              sharing in some US states (Chromium's GlobalPrivacyControlForce feature, checked with Chromium 157 only).
            </InfoTip>
          </div>
          <div class="opt" data-tip-host>
            <label class="opt-label"><input v-model="d.environment.strip_tracking_params" type="checkbox" class="switch" /> Remove tracking parameters from links</label>
            <InfoTip label="Remove tracking parameters from links">
              Click IDs and campaign tags (fbclid, gclid, msclkid, utm_*, … — Brave's list) are taken off a page
              opened from another site, typed, or reached by a redirect from another site, before the request is sent. Needs the LDS
              Chromium build (strip_tracking_params).
            </InfoTip>
          </div>
        </div>
        <p class="hint">WebRTC can be turned off entirely on the Browser tab (WebRTC IP handling: off).</p>
      </div>
    </Section>

    <Section hid="h-slowdown" title="Speed" :level="3">
      <Field label="Static CPU slowdown (main thread)" path="environment.cpu_throttling_rate" class="md:w-1/2">
        <div class="relative">
          <NumInput v-model="d.environment.cpu_throttling_rate" :min="1" :max="20" :step="0.1" placeholder="off" class="pr-8" />
          <span class="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-muted" aria-hidden="true">×</span>
        </div>
        <template #help>Each page's main thread runs about this many times slower (DevTools CPU throttling, 1–20; empty: off).</template>
        <template #caveat>Workers, audio rendering and the GPU keep this machine's speed.</template>
      </Field>
    </Section>
  </div>
</template>


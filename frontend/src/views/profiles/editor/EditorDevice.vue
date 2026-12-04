<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api } from '../../../api/client'
import type { EnvironmentRanges, ProfileEditable, WebGLCaps } from '../../../api/types'
import Field from '../../../components/Field.vue'
import InfoTip from '../../../components/InfoTip.vue'
import ListInput from '../../../components/ListInput.vue'
import NumInput from '../../../components/NumInput.vue'
import SizeInput from './SizeInput.vue'

const props = defineProps<{ d: ProfileEditable }>()

// What a real Chrome of the selected build reports on the OS this profile presents (from the server).
const ranges = ref<EnvironmentRanges | null>(null)
let timer: ReturnType<typeof setTimeout> | undefined
async function loadRanges(): Promise<void> {
  try {
    ranges.value = await api<EnvironmentRanges>('profiles/ranges', {
      method: 'POST',
      body: { environment: props.d.environment, browser_build_id: props.d.browser_build_id },
    })
  } catch {
    ranges.value = null
  }
}
watch(
  () => [props.d.environment.user_agent, props.d.environment.client_hints?.platform, props.d.environment.platform, props.d.environment.mobile, props.d.browser_build_id],
  () => {
    clearTimeout(timer)
    timer = setTimeout(loadRanges, 300)
  },
  { immediate: true },
)
onBeforeUnmount(() => clearTimeout(timer))

const where = computed(() => (ranges.value ? `Chrome ${ranges.value.chrome_major} on ${ranges.value.os}` : 'Chrome'))
const memOptions = computed(() => ranges.value?.device_memory ?? [0.25, 0.5, 1, 2, 4, 8, 16, 32])
const depthOptions = computed(() => ranges.value?.color_depth ?? [24, 30])
const outside = (list: number[], v: number | null): boolean => v !== null && !list.includes(v)

// SIZE_LIMITS in environment.py (every build lowers them; WEBGL_LIMITS lists all patch 0020 sets, the server checks the minimums)
const LIMITS = ['MAX_TEXTURE_SIZE', 'MAX_CUBE_MAP_TEXTURE_SIZE', 'MAX_RENDERBUFFER_SIZE', 'MAX_VIEWPORT_DIMS', 'MAX_3D_TEXTURE_SIZE', 'MAX_ARRAY_TEXTURE_LAYERS']
const caps = computed(() => props.d.environment.webgl_caps as WebGLCaps) // only while restricted
function toggleCaps(on: boolean): void {
  props.d.environment.webgl_caps = on ? { webgl2: true, ext1: null, ext2: null, limits: {}, precision: {}, samples: {} } : null
}
// an empty allow-list means "no filtering" (null): a device with no WebGL extension at all does not exist
function setExt(k: 'ext1' | 'ext2', v: string[]): void {
  caps.value[k] = v.length ? v : null
}
function setLimit(name: string, v: number | null): void {
  const { [name]: _, ...rest } = caps.value.limits
  caps.value.limits = v === null ? rest : { ...rest, [name]: v }
}

function toggleGeo(on: boolean): void {
  props.d.environment.geolocation = on ? { latitude: 52.52, longitude: 13.405, accuracy: 50 } : null
}
</script>

<template>
  <div class="space-y-5">
    <div class="grid gap-4 md:grid-cols-3">
      <Field label="Viewport (CSS px)" path="environment.viewport" hint="Empty: the window size">
        <SizeInput v-model="d.environment.viewport" label="Viewport" />
      </Field>
      <Field label="Screen (CSS px)" path="environment.screen">
        <SizeInput v-model="d.environment.screen" label="Screen" />
      </Field>
      <Field
        label="Device pixel ratio"
        path="environment.device_scale_factor"
        :hint="ranges?.device_scale_factor.typical.length ? `Displays on ${ranges.os}: ${ranges.device_scale_factor.typical.join(', ')}` : undefined"
      >
        <NumInput v-model="d.environment.device_scale_factor" :min="0.5" :max="5" :step="0.25" />
      </Field>
      <Field label="Platform (navigator.platform)" path="environment.platform" :hint="ranges?.platform.length ? `${where} reports ${ranges.platform.join(' or ')}` : undefined">
        <select v-model="d.environment.platform" class="input">
          <option :value="null">Browser default</option>
          <option v-for="p in ranges?.platform ?? []" :key="p" :value="p">{{ p }}</option>
          <option v-if="d.environment.platform && !(ranges?.platform ?? []).includes(d.environment.platform)" :value="d.environment.platform">
            {{ d.environment.platform }} — not reported by {{ where }}
          </option>
        </select>
      </Field>
      <Field label="Vendor (navigator.vendor)" path="environment.vendor">
        <input v-model.trim="d.environment.vendor" class="input" list="vendor-list" maxlength="128" placeholder="build default (Google Inc.)" />
        <datalist id="vendor-list"><option value="Google Inc." /><option value="Apple Computer, Inc." /></datalist>
        <template #help>Chrome reports Google Inc., Safari Apple Computer, Inc.</template>
        <template #caveat>Needs the LDS Chromium build; without it the build's own value stays (warning).</template>
      </Field>
      <Field label="Hardware concurrency (CPU threads)" path="environment.hardware_concurrency" hint="Real CPUs: even counts (Apple chips may be odd)">
        <NumInput v-model="d.environment.hardware_concurrency" :min="ranges?.hardware_concurrency.min ?? 1" :max="ranges?.hardware_concurrency.max ?? 256" :step="1" />
      </Field>
      <Field label="Device memory (GiB)" path="environment.device_memory" :hint="`Values ${where} reports`">
        <select v-model="d.environment.device_memory" class="input">
          <option :value="null">Not set</option>
          <option v-for="m in memOptions" :key="m" :value="m">{{ m }}</option>
          <option v-if="outside(memOptions, d.environment.device_memory)" :value="d.environment.device_memory">
            {{ d.environment.device_memory }} — not reported by {{ where }}
          </option>
        </select>
      </Field>
      <Field label="Color depth (bits)" path="environment.color_depth" hint="24, or 30 on an HDR display">
        <select v-model="d.environment.color_depth" class="input">
          <option :value="null">Not set</option>
          <option v-for="c in depthOptions" :key="c" :value="c">{{ c }}</option>
        </select>
      </Field>
      <Field label="Touch" path="environment.touch" hint="Auto: on when mobile">
        <select v-model="d.environment.touch" class="input">
          <option :value="null">Auto</option><option :value="true">Touch screen</option><option :value="false">No touch</option>
        </select>
      </Field>
      <Field label="Max touch points" path="environment.max_touch_points" :hint="ranges ? `Touch screens on ${ranges.os}: ${ranges.max_touch_points.typical.join(' or ')}` : undefined">
        <input v-model.number="d.environment.max_touch_points" class="input" type="number" min="1" max="16" required />
      </Field>
    </div>
    <label class="opt-label">
      <input v-model="d.environment.mobile" type="checkbox" class="switch" />
      Mobile metrics (meta viewport, overlay scrollbars, mobile layout)
    </label>

    <div>
      <div class="opt" data-tip-host>
        <label class="opt-label">
          <input type="checkbox" class="switch" :checked="d.environment.geolocation !== null" @change="toggleGeo(($event.target as HTMLInputElement).checked)" />
          Override geolocation
        </label>
        <InfoTip label="Override geolocation">
          The page also needs the geolocation permission (Permissions tab). The Network tab can fill in where the network's exit is.
        </InfoTip>
      </div>
      <div v-if="d.environment.geolocation" class="mt-3 ml-[46px] grid gap-4 md:grid-cols-3">
        <Field label="Latitude" path="environment.geolocation.latitude">
          <input v-model.number="d.environment.geolocation.latitude" class="input" type="number" step="any" min="-90" max="90" required />
        </Field>
        <Field label="Longitude" path="environment.geolocation.longitude">
          <input v-model.number="d.environment.geolocation.longitude" class="input" type="number" step="any" min="-180" max="180" required />
        </Field>
        <Field label="Accuracy (m)" path="environment.geolocation.accuracy">
          <input v-model.number="d.environment.geolocation.accuracy" class="input" type="number" step="any" min="0" required />
        </Field>
      </div>
    </div>

    <div>
      <div class="opt" data-tip-host>
        <label class="opt-label">
          <input type="checkbox" class="switch" :checked="d.environment.webgl_caps !== null" @change="toggleCaps(($event.target as HTMLInputElement).checked)" />
          Restrict WebGL to a weaker device
        </label>
        <InfoTip label="Restrict WebGL to a weaker device">
          Only lowers what this machine's GPU offers: extensions outside the lists are unavailable, the limits below are lowered and
          enforced, in canvases, OffscreenCanvas and workers.
        </InfoTip>
        <InfoTip kind="warn" label="Restrict WebGL to a weaker device">
          Shader limits, precision and GPU strings stay this machine's. Needs the
          LDS Chromium build; without it only "WebGL2 off" applies, to HTML canvases (warning).
        </InfoTip>
      </div>
      <div v-if="d.environment.webgl_caps" class="mt-3 ml-[46px] space-y-4">
        <label class="opt-label"><input v-model="caps.webgl2" type="checkbox" /> WebGL2 available</label>
        <div class="grid gap-4 md:grid-cols-2">
          <Field label="WebGL1 extensions allowed" path="environment.webgl_caps.ext1" hint="One per line; empty: no filtering">
            <ListInput :model-value="caps.ext1 ?? []" multiline placeholder="ANGLE_instanced_arrays" @update:model-value="setExt('ext1', $event)" />
          </Field>
          <Field label="WebGL2 extensions allowed" path="environment.webgl_caps.ext2" hint="One per line; empty: no filtering">
            <ListInput :model-value="caps.ext2 ?? []" multiline placeholder="EXT_color_buffer_float" @update:model-value="setExt('ext2', $event)" />
          </Field>
        </div>
        <div class="grid gap-4 md:grid-cols-3">
          <Field v-for="name in LIMITS" :key="name" :label="name" :path="`environment.webgl_caps.limits.${name}`">
            <NumInput :model-value="caps.limits[name] ?? null" :min="1" :max="65536" :step="1" placeholder="this machine's" @update:model-value="setLimit(name, $event)" />
          </Field>
        </div>
      </div>
    </div>
  </div>
</template>

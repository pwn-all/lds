<script setup lang="ts">
// Capture UI shared by the standalone capture page and the SPA: consent, device hint, scan, benchmarks, local checks.
import { computed, reactive, ref, shallowRef } from 'vue'
import ProgressBar from '../components/ProgressBar.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { SUITE_NAMES } from '../../../capture/src/core/bench'
import { buildDoc, runBenchmarks, scanDevice, trackConditions } from '../../../capture/src/core/capture'
import type { CollectorError, Progress } from '../../../capture/src/core/capture'
import { FONT_CANDIDATES, hasLocalFontAccess, requestLocalFonts } from '../../../capture/src/core/fontCandidates'
import type { BenchmarkResult, Category, DeviceHint, DeviceSnapshotDoc, MeasurementConditions, Observation } from '../../../capture/src/core/types'
import { validateLocal } from '../../../capture/src/core/validate'

const emit = defineEmits<{ doc: [doc: DeviceSnapshotDoc] }>()

const CONSENT: [Category, string, string][] = [
  ['platform', 'Platform', 'operating system family and version, CPU architecture, device model if the browser reports it, user-agent string'],
  ['cpu', 'CPU', 'number of logical processors, approximate memory, timer resolution, WebAssembly support, the results of fixed Math functions and the sign of NaN (the CPU model is never read; you may type it)'],
  ['gpu', 'GPU', 'WebGL, WebGL2 and WebGPU availability, GPU vendor and renderer strings, extensions and limits'],
  ['display', 'Display', 'screen and window sizes, pixel ratio, colour depth and gamut, measured refresh rate'],
  ['audio', 'Audio', 'output sample rate, channels and latency, a hash and a sum of fixed offline renders, whether the browser adds noise to them, the number of output devices (no microphone access)'],
  ['fonts', 'Fonts', `which families from a fixed list of ${FONT_CANDIDATES.length} render here; the complete list only if you allow Local Font Access`],
  ['browser', 'Browser', 'browser family and version, languages, time zone, locale, input and accessibility preferences, storage quota'],
  ['capabilities', 'Capabilities', 'which web APIs and media codecs this browser exposes'],
  ['render', 'Rendering', 'hashes of fixed canvas drawings, text and image encodings, text measurements, and whether the browser adds noise to canvas readouts (no page content is read)'],
]
const DEVICE_TYPES = ['desktop', 'laptop', 'phone', 'tablet', 'other'] as const
const PLATFORMS = ['windows', 'macos', 'linux', 'android', 'ios', 'ipados', 'chromeos', 'other'] as const

const acceptedAt = ref('')
const device = reactive<DeviceHint>({ name: '', device_type: 'other', platform: 'other', description: '' })
const cpuModel = ref('')
const userNote = ref('')
const useLfa = ref(false)
const lfaSupported = hasLocalFontAccess()

const busy = ref(false)
const progress = ref<Progress | null>(null)
const observations = shallowRef<Observation[]>([])
const benchmarks = shallowRef<BenchmarkResult[]>([])
const scanErrors = shallowRef<CollectorError[]>([])
const benchErrors = shallowRef<CollectorError[]>([])
const conditions = shallowRef<MeasurementConditions | null>(null)
const report = shallowRef<ReturnType<typeof validateLocal> | null>(null)
let snapshot: ReturnType<typeof trackConditions> | null = null

const errors = computed(() => [...scanErrors.value, ...benchErrors.value])
const doc = computed<DeviceSnapshotDoc | null>(() =>
  conditions.value && (observations.value.length || benchmarks.value.length)
    ? buildDoc({
        device: { ...device, name: device.name.trim() },
        acceptedAt: acceptedAt.value,
        conditions: { ...conditions.value, user_note: userNote.value.slice(0, 1000) },
        observations: observations.value,
        benchmarks: benchmarks.value,
        errors: errors.value,
      })
    : null,
)

function accept(): void {
  acceptedAt.value = new Date().toISOString()
}

async function run(job: () => Promise<void>): Promise<void> {
  busy.value = true
  report.value = null
  snapshot ??= trackConditions()
  try {
    await job()
    conditions.value = await snapshot()
    if (doc.value) emit('doc', doc.value)
  } finally {
    busy.value = false
    progress.value = null
  }
}

function scan(): Promise<void> {
  // queryLocalFonts() needs the click's user activation, so it starts before anything is awaited.
  const localFonts = useLfa.value ? requestLocalFonts() : null
  return run(async () => {
    const r = await scanDevice({ localFonts, cpuModel: cpuModel.value }, (p) => (progress.value = p))
    observations.value = r.observations
    scanErrors.value = r.errors
  })
}

function bench(): Promise<void> {
  return run(async () => {
    const r = await runBenchmarks(SUITE_NAMES, false, (p) => (progress.value = p))
    benchmarks.value = r.benchmarks
    benchErrors.value = r.errors
  })
}

function validate(): void {
  if (doc.value) report.value = validateLocal(doc.value)
}

const full = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v))
const show = (v: unknown) => (full(v).length > 160 ? `${full(v).slice(0, 160)}…` : full(v))
const fmt = (n: number | undefined, digits = 2) => (n === undefined ? '—' : n.toFixed(digits))
</script>

<template>
  <div class="space-y-3">
    <section v-if="!acceptedAt" class="card space-y-2 p-3" aria-labelledby="lds-consent">
      <h2 id="lds-consent" class="text-base font-semibold">What this page collects</h2>
      <p>Scanning reads the following from this browser. Each value is stored with its status, the API it came from and how it was obtained; values the browser does not expose are recorded as unavailable, never guessed.</p>
      <ul class="list-disc space-y-0.5 pl-5">
        <li v-for="[key, label, text] in CONSENT" :key="key"><span class="font-semibold">{{ label }}</span>: {{ text }}</li>
        <li>
          <span class="font-semibold">Measurement conditions</span>: start and finish time, page visibility and focus, timer
          resolution, secure-context and cross-origin-isolation flags, number of logical processors, battery level and
          charging state if the browser exposes them, and your optional note
        </li>
      </ul>
      <p>Benchmarks (CPU, JavaScript runtime, GPU, audio rendering) run only when you press Run Benchmarks; they take about a minute and use the CPU and GPU fully.</p>
      <p>No camera, microphone, location, files, cookies or browsing data are read. <span class="font-semibold">Nothing leaves this device</span> unless you export the result or send it to LDS yourself.</p>
      <button class="btn btn-primary" type="button" @click="accept">I agree, continue</button>
    </section>

    <template v-else>
      <section class="card grid gap-2 p-3 sm:grid-cols-2" aria-label="Device">
        <label class="block">
          <span class="label">Device name</span>
          <input v-model="device.name" class="input" maxlength="128" placeholder="e.g. Work laptop" required />
        </label>
        <label class="block">
          <span class="label">CPU model (optional, stored as declared by you)</span>
          <input v-model="cpuModel" class="input" maxlength="200" placeholder="e.g. Apple M4" />
        </label>
        <label class="block">
          <span class="label">Device type</span>
          <select v-model="device.device_type" class="input">
            <option v-for="t in DEVICE_TYPES" :key="t" :value="t">{{ t }}</option>
          </select>
        </label>
        <label class="block">
          <span class="label">Platform</span>
          <select v-model="device.platform" class="input">
            <option v-for="p in PLATFORMS" :key="p" :value="p">{{ p }}</option>
          </select>
        </label>
        <label class="block sm:col-span-2">
          <span class="label">Description</span>
          <textarea v-model="device.description" class="input" rows="2" maxlength="4000" />
        </label>
        <label class="block sm:col-span-2">
          <span class="label">Note about the conditions (optional, e.g. "on battery, other apps open")</span>
          <input v-model="userNote" class="input" maxlength="1000" />
        </label>
        <label v-if="lfaSupported" class="flex items-center gap-2 sm:col-span-2">
          <input v-model="useLfa" type="checkbox" />
          <span>Read the complete font list with Local Font Access (the browser asks for permission when you scan)</span>
        </label>
      </section>

      <div class="flex flex-wrap items-center gap-2">
        <button class="btn btn-primary" type="button" :disabled="busy || !device.name.trim()" @click="scan">Scan Device</button>
        <button class="btn" type="button" :disabled="busy || !device.name.trim()" @click="bench">Run Benchmarks</button>
        <button class="btn" type="button" :disabled="busy || !doc" @click="validate">Validate</button>
        <slot name="actions" :doc="doc" :busy="busy" />
        <span v-if="!device.name.trim()" class="text-xs text-muted">Enter a device name first.</span>
      </div>

      <div v-if="progress" class="space-y-1" role="status" aria-live="polite">
        <ProgressBar :value="progress.total ? progress.done / progress.total : 0" :label="`${progress.phase} progress`" />
        <p class="text-xs text-muted">
          {{ progress.phase === 'scan' ? 'Scanning' : 'Benchmarking' }}: {{ progress.label }} ({{ progress.done }}/{{ progress.total }}).
          Keep this page visible.
        </p>
      </div>
      <p v-else-if="doc" class="text-xs text-muted" role="status">
        Ready: {{ observations.length }} observations, {{ benchmarks.length }} benchmarks, {{ errors.length }} errors.
      </p>

      <section v-if="report" class="card" aria-label="Local validation">
        <div class="card-title flex items-center gap-2">Local validation <StatusBadge :status="report.status" /></div>
        <p v-if="!report.issues.length" class="p-3">No problems found. LDS validates the snapshot again when it is saved.</p>
        <ul v-else class="space-y-1 p-3">
          <li v-for="(i, n) in report.issues" :key="n" class="flex gap-2">
            <StatusBadge :status="i.severity" />
            <span>{{ i.message }}</span>
          </li>
        </ul>
      </section>

      <section v-if="errors.length" class="card" aria-label="Collector errors">
        <div class="card-title">Errors</div>
        <ul class="space-y-0.5 p-3 font-mono text-xs">
          <li v-for="(e, n) in errors" :key="n">{{ e.collector }}: {{ e.message }}</li>
        </ul>
      </section>

      <section v-if="benchmarks.length" class="card overflow-x-auto" aria-label="Benchmarks">
        <div class="card-title">Benchmarks</div>
        <table class="tbl">
          <thead>
            <tr>
              <th>Benchmark</th><th>Median ms</th><th>p95 ms</th><th>CV</th><th>Samples</th><th>Timing</th><th>Stability</th>
              <th>Correct</th><th>Notes</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="b in benchmarks" :key="b.name">
              <td class="font-mono" :title="b.description">{{ b.name }}</td>
              <td>{{ fmt(b.stats?.median) }}</td>
              <td>{{ fmt(b.stats?.p95) }}</td>
              <td>{{ fmt(b.stats?.cv, 3) }}</td>
              <td>{{ b.samples.length }} (+{{ b.warmup }} warm-up)</td>
              <td>{{ b.timing }}</td>
              <td><StatusBadge :status="b.stability" /></td>
              <td>{{ b.correct === null ? '—' : b.correct ? 'yes' : 'no' }}</td>
              <td class="text-xs text-muted">{{ b.error || (b.outliers.length ? `${b.outliers.length} outliers` : '') }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section v-if="observations.length" class="card overflow-x-auto" aria-label="Observations">
        <div class="card-title">Observations</div>
        <table class="tbl">
          <thead>
            <tr><th>Parameter</th><th>Value</th><th>Status</th><th>Source</th><th>Method</th><th>Note</th></tr>
          </thead>
          <tbody>
            <tr v-for="o in observations" :key="`${o.category}.${o.name}`">
              <td class="font-mono whitespace-nowrap">{{ o.category }}.{{ o.name }}</td>
              <td class="font-mono text-xs break-all" :title="o.value === null ? '' : full(o.value).slice(0, 4000)">{{ o.value === null ? '—' : show(o.value) }}</td>
              <td><StatusBadge :status="o.status" /></td>
              <td class="text-xs">{{ o.source }}</td>
              <td class="text-xs">{{ o.method }}</td>
              <td class="text-xs text-muted">{{ o.note }}</td>
            </tr>
          </tbody>
        </table>
      </section>
    </template>
  </div>
</template>

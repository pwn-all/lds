<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api, ApiError } from '../../api/client'
import type {
  GpuIdentityMode,
  LabAdapter,
  LabCpuClass,
  LabDimensionSource,
  LabHistoryEntry,
  LabList,
  LabProfile,
  LabProfileBody,
  LabRecommendation,
  LabResolved,
  LabSnapshot,
  LabSurface,
  Size,
} from '../../api/types'
import CaveatsChip from '../../components/CaveatsChip.vue'
import Field from '../../components/Field.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import ListInput from '../../components/ListInput.vue'
import NumInput from '../../components/NumInput.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import SectionIndex from '../../components/SectionIndex.vue'
import TruncText from '../../components/TruncText.vue'
import { vRoving } from '../../components/roving'
import UnsavedBar from '../../components/UnsavedBar.vue'
import AccuracyBadge from '../../components/AccuracyBadge.vue'
import AccuracyHelp from '../../components/AccuracyHelp.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { provideFieldErrors } from '../../components/fieldErrors'
import { CATEGORIES } from '../../../../capture/src/core/types'
import type { BenchCategory, Category, ExpectedRow } from '../../../../capture/src/core/types'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { clone, fmtTime } from '../../util'
import IssueList from './IssueList.vue'
import LabPrivacyNote from './LabPrivacyNote.vue'
import { exportHref, full, onLabChange, show } from './lab'

const props = defineProps<{ id: string }>()
const lab = useDeviceLab()
const ui = useUi()
const router = useRouter()

const profile = shallowRef<LabProfile | null>(null)
const draft = ref<LabProfileBody | null>(null)
const base = shallowRef<LabProfileBody | null>(null) // the saved version the draft started from
const resolved = shallowRef<LabResolved | null>(null)
const history = shallowRef<LabHistoryEntry[]>([])
const errors = ref<Record<string, string>>({})
const busy = ref(false)
const planFilter = ref('')
const missing = ref(false) // 404: deleted, or a stale link
const setInvalid = provideFieldErrors(errors)

const ADAPTERS: [LabAdapter, string][] = [
  ['browser', 'Browser: languages, time zone, CPU threads, device memory, touch, identity (Chrome snapshots only)'],
  ['display', 'Display: screen, viewport, pixel ratio, colour depth'],
  ['webgl', 'WebGL: backend, extension allow-list, limit clamps, WebGL2 off, GPU identity (reported strings only)'],
  ['audio', 'Audio: output sample rate and channels'],
  ['fonts', 'Fonts: per-profile font set'],
  ['performance', 'Performance: main-thread CPU throttling'],
]
const BENCH_CATEGORIES: BenchCategory[] = ['cpu', 'runtime', 'gpu', 'audio']
const AS_CAPTURED = 'as captured'

function body(p: LabProfile): LabProfileBody {
  const { name, description, source_snapshot_id, enabled_adapters, configuration_settings, performance_settings } = p
  return clone({ name, description, source_snapshot_id, enabled_adapters, configuration_settings, performance_settings })
}
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
const dirty = computed(() => !!base.value && !!draft.value && !same(draft.value, base.value))
function discard(): void {
  if (!profile.value) return
  errors.value = {} // a refused save's field errors go with its edits
  base.value = body(profile.value)
  draft.value = body(profile.value)
}
/** What the user changed since the draft began, on top of the latest saved version: a calibration saved by a session
 * meanwhile (calibration, rate, target) survives unless the user changed that same field. */
function changes(): Partial<LabProfileBody> {
  const d = draft.value!
  const b = base.value!
  const out: Partial<Record<keyof LabProfileBody, unknown>> = {}
  for (const k of Object.keys(d) as (keyof LabProfileBody)[]) if (!same(d[k], b[k])) out[k] = d[k]
  if (out.performance_settings) {
    const perf: Record<string, unknown> = { ...profile.value!.performance_settings }
    for (const [k, v] of Object.entries(d.performance_settings)) {
      if (!same(v, b.performance_settings[k as keyof typeof b.performance_settings])) perf[k] = v
    }
    out.performance_settings = perf
  }
  return out as Partial<LabProfileBody>
}
const calibration = computed(() => profile.value?.performance_settings.calibration ?? null)
const composite = computed(() => {
  const d = draft.value
  return !!d && Object.values(d.configuration_settings.sources).some((v) => v && v !== d.source_snapshot_id)
})

async function load(): Promise<void> {
  const asked = props.id
  const id = encodeURIComponent(asked)
  try {
    const [p, r, h] = await Promise.all([
      api<LabProfile>(`device-lab/profiles/${id}`),
      api<LabResolved>(`device-lab/profiles/${id}/resolved`),
      api<LabList<LabHistoryEntry>>(`device-lab/profiles/${id}/history`),
    ])
    if (p.id !== props.id) return // a reload of the previous profile answered after a route change
    // a change saved elsewhere must not drop unsaved edits here; edits of another profile (route change) never carry over
    const keep = dirty.value && profile.value?.id === p.id
    profile.value = p
    missing.value = false
    if (!keep) discard()
    resolved.value = r
    history.value = h.items
  } catch (e) {
    if (asked !== props.id) return
    // only the profile itself can be missing: resolved and history answer for any existing profile
    if (!(e instanceof ApiError && e.status === 404)) return ui.error(e, 'Could not load the configuration profile')
    profile.value = null
    missing.value = true
  }
}
watch(() => props.id, load, { immediate: true })
onLabChange(['profile', 'snapshot', 'font'], () => void load())

async function save(): Promise<void> {
  if (!draft.value) return
  busy.value = true
  errors.value = {}
  try {
    profile.value = await api<LabProfile>(`device-lab/profiles/${encodeURIComponent(props.id)}`, { method: 'PATCH', body: changes() })
    discard()
    ui.toast({ kind: 'success', title: `Saved ${profile.value.name} (v${profile.value.profile_version})`, message: `Validation: ${profile.value.validation_status}` })
    await load()
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Profile not saved') // 422 bad_reference: a composed or target snapshot is gone
  } finally {
    busy.value = false
  }
}

/** The draft as a separate profile (a variant: another time zone, languages, ...); this one stays as it is. */
async function saveAsNew(): Promise<void> {
  if (!draft.value || !profile.value) return
  busy.value = true
  errors.value = {}
  const name = draft.value.name === profile.value.name ? `${draft.value.name} (variant)`.slice(0, 128) : draft.value.name
  try {
    const created = await api<LabProfile>('device-lab/profiles', { method: 'POST', body: { ...draft.value, name } })
    discard() // this profile keeps its saved version
    ui.toast({ kind: 'success', title: `Saved as ${created.name}`, message: `${profile.value.name} is unchanged. Validation: ${created.validation_status}` })
    await router.push({ name: 'lab-profile', params: { id: created.id } })
  } catch (e) {
    if (e instanceof ApiError && e.status === 422) setInvalid(e)
    ui.error(e, 'Profile not saved')
  } finally {
    busy.value = false
  }
}

async function validate(): Promise<void> {
  busy.value = true
  try {
    await api<LabProfile>(`device-lab/profiles/${encodeURIComponent(props.id)}/validate`, { method: 'POST' })
    await load()
  } catch (e) {
    ui.error(e, 'Validation failed')
  } finally {
    busy.value = false
  }
}

// ---- form helpers: null means "as captured" -----------------------------------------------------------------
const cfg = () => draft.value!.configuration_settings
const languages = computed<string[]>({
  get: () => draft.value?.configuration_settings.browser.languages ?? [],
  set: (v) => (cfg().browser.languages = v.length ? v : null),
})
const families = computed<string[]>({
  get: () => draft.value?.configuration_settings.fonts.families ?? [],
  set: (v) => (cfg().fonts.families = v.length ? v : null),
})
function dim(key: 'screen' | 'viewport', which: 'width' | 'height') {
  return computed<number | null>({
    get: () => draft.value?.configuration_settings.display[key]?.[which] ?? null,
    set: (v) => {
      const d = cfg().display
      const next = { width: d[key]?.width ?? null, height: d[key]?.height ?? null, [which]: v }
      // a half-filled size goes to the server as is and comes back as a field error
      d[key] = next.width === null && next.height === null ? null : (next as Size)
      if (d.source === 'device') d.source = 'custom' // a typed value is a custom one
    },
  })
}
const screenW = dim('screen', 'width')
const screenH = dim('screen', 'height')
const viewW = dim('viewport', 'width')
const viewH = dim('viewport', 'height')

function setSource(c: Category, id: string): void {
  const sources = cfg().sources
  if (id) sources[c] = id
  else delete sources[c]
}
// ---- per dimension: the device's, a saved device of the profile's platform, custom, this host's ----
/** The profile's platform: its source snapshot's OS. Every value of the profile comes from a device of it. */
const platform = computed(() => lab.snapshotById.get(draft.value?.source_snapshot_id ?? '')?.os_family ?? null)
/** Saved snapshots of that platform (not the source itself): the only devices a dimension may take values from. */
const eligible = computed(() =>
  lab.snapshots.filter((s) => s.id !== draft.value?.source_snapshot_id && s.os_family !== null && s.os_family === platform.value),
)
/** Eligible devices for `cat`, and a composed one that is not (another platform, saved before the rule): the save is refused. */
function saved(cat: Category): LabSnapshot[] {
  const cur = draft.value?.configuration_settings.sources[cat]
  const other = cur && cur !== draft.value?.source_snapshot_id && !eligible.value.some((s) => s.id === cur) ? lab.snapshotById.get(cur) : undefined
  return other ? [...eligible.value, other] : eligible.value
}
const savedLabel = (s: LabSnapshot) =>
  `from ${lab.snapshotLabel(s.id)}${s.os_family !== platform.value ? ` (a ${s.os_family ?? 'unknown'} device: refused)` : ''}`
/** This host runs the profile's platform: its own values may be chosen (elsewhere they would be another platform's). */
const hostOk = computed(() => platform.value !== null && resolved.value?.host.host_os === platform.value)
const hostNote = computed(() => (hostOk.value ? '' : ` — only on a ${platform.value ?? 'matching'} host`))
/** masked is the bucket of the profile's OS (resolve.OS_BUCKETS) on any host; a Linux profile's this host's. */
const maskedOk = computed(() => hostOk.value || ['windows', 'macos', 'android', 'ios'].includes(platform.value ?? ''))
const CPU_CLASSES: LabCpuClass[] = ['arm64', 'arm64-apple', 'x64-ml3', 'x64-ml4']
const CLASS_OS: Record<string, LabCpuClass[]> = {
  android: ['arm64'],
  ios: ['arm64', 'arm64-apple'],
  macos: ['arm64-apple', 'x64-ml3', 'x64-ml4'],
  windows: ['arm64', 'x64-ml3', 'x64-ml4'],
  linux: ['arm64', 'x64-ml3', 'x64-ml4'],
  chromeos: ['arm64', 'x64-ml3', 'x64-ml4'],
}
const fits = (c: LabCpuClass) => (CLASS_OS[platform.value ?? ''] ?? []).includes(c)
const SURFACES: [LabSurface, string][] = [
  ['canvas', 'Canvas'],
  ['webgl', 'WebGL readback'],
  ['audio', 'Offline audio'],
]

/** A dimension's select: "saved:<id>" takes the category from another saved device (sources), else the dimension's mode. */
function dimension(cat: Category, mode: () => string, setMode: (v: string) => void) {
  return computed<string>({
    get: () => {
      const sid = draft.value?.configuration_settings.sources[cat]
      return sid && sid !== draft.value?.source_snapshot_id ? `saved:${sid}` : draft.value ? mode() : ''
    },
    set: (v) => {
      setSource(cat, v.startsWith('saved:') ? v.slice(6) : '')
      setMode(v.startsWith('saved:') ? 'device' : v)
    },
  })
}
const displaySource = dimension(
  'display',
  () => {
    const d = cfg().display // values an older LDS saved with source device are custom ones
    return d.source === 'device' && (d.screen || d.viewport || d.device_scale_factor !== null) ? 'custom' : d.source
  },
  (v) => {
    const d = cfg().display
    d.source = v as LabDimensionSource
    if (v !== 'custom') Object.assign(d, { screen: null, viewport: null, device_scale_factor: null })
  },
)
const gpuStrings = dimension('gpu', () => cfg().webgl.identity, (v) => (cfg().webgl.identity = v as GpuIdentityMode))
const cpuClass = dimension('cpu', () => cfg().cpu.cpu_class, (v) => (cfg().cpu.cpu_class = v as LabCpuClass))
const fontSet = dimension('fonts', () => cfg().fonts.source, (v) => (cfg().fonts.source = v as 'device' | 'preset' | 'host'))
const audioSource = dimension(
  'audio',
  () => {
    const a = cfg().audio
    return a.source === 'device' && (a.sample_rate !== null || a.channels !== null) ? 'custom' : a.source
  },
  (v) => {
    const a = cfg().audio
    a.source = v as LabDimensionSource
    if (v !== 'custom') Object.assign(a, { sample_rate: null, channels: null })
  },
)

const recommendations = computed(() => resolved.value?.recommendations ?? [])
/** The draft's [section, key] a recommendation names ("fonts.source"). */
const settingOf = (r: LabRecommendation): [Record<string, unknown>, string] | null => {
  const [section, key] = r.setting.split('.')
  const obj = (cfg() as unknown as Record<string, Record<string, unknown> | undefined>)[section ?? '']
  return obj ? [obj, key ?? ''] : null
}
const followed = (r: LabRecommendation) => {
  const t = settingOf(r)
  return !!t && t[0][t[1]] === r.value
}
function applyRecommendation(r: LabRecommendation): void {
  const t = settingOf(r)
  if (t) t[0][t[1]] = r.value
}

function toggleCategory(c: BenchCategory, on: boolean): void {
  const perf = draft.value!.performance_settings
  perf.categories = BENCH_CATEGORIES.filter((x) => (x === c ? on : perf.categories.includes(x))) // fixed order: no false "unsaved"
}

// ---- resolved preview (the saved version) -------------------------------------------------------------------
const rows = computed(() => (resolved.value?.rows ?? []).filter((r) => !planFilter.value || r.plan === planFilter.value))
const sizeText = (s: Size | null) => (s ? `${s.width}×${s.height}` : AS_CAPTURED)

/** The profile's own setting for a row (saved version): device values and applied values are separate columns. */
function setting(r: ExpectedRow): string {
  const p = profile.value
  if (!p) return ''
  const c = p.configuration_settings
  const perf = p.performance_settings
  if (r.parameter === '*') return 'adapter off'
  switch (r.parameter) {
    case 'browser.languages':
      return c.browser.languages?.join(', ') ?? AS_CAPTURED
    case 'browser.timezone':
      return c.browser.timezone ?? "the session exit's zone"
    case 'platform.user_agent':
    case 'client_hints':
    case 'platform.navigator_platform':
      return c.browser.apply_identity ? 'apply identity' : 'identity off'
    case 'display.source':
      return `screen ${c.display.source}`
    case 'audio.output':
      return `output ${c.audio.source}`
    case 'audio.input':
      return `microphone ${c.audio.input}`
    case 'fonts.rendering':
      return `text ${c.fonts.rendering}`
    case 'cpu.class':
      return `CPU class ${c.cpu.cpu_class}`
    case 'display.screen':
      return sizeText(c.display.screen)
    case 'display.viewport':
      return sizeText(c.display.viewport)
    case 'display.device_pixel_ratio':
      return c.display.device_scale_factor === null ? AS_CAPTURED : String(c.display.device_scale_factor)
    case 'gpu.backend':
      return `backend ${c.webgl.backend}`
    case 'gpu.webgl2.available':
      return c.webgl.webgl2 === null ? AS_CAPTURED : c.webgl.webgl2 ? 'on' : 'off'
    case 'audio.sample_rate':
      return c.audio.sample_rate === null ? AS_CAPTURED : `${c.audio.sample_rate} Hz`
    case 'audio.max_channel_count':
      return c.audio.channels === null ? AS_CAPTURED : String(c.audio.channels)
    case 'fonts.families':
      return c.fonts.families ? `${c.fonts.families.length} families` : c.fonts.source === 'device' ? AS_CAPTURED : `font set: ${c.fonts.source}`
    case 'cpu_throttling_rate':
    case 'throttling.gpu':
      return perf.mode === 'manual' ? `manual ×${perf.cpu_rate}` : perf.mode === 'relative' ? `relative, tolerance ${Math.round(perf.tolerance * 100)} %` : 'off'
  }
  if (/^gpu\.(webgl\.(unmasked_)?(vendor|renderer)|webgpu\.adapter)$/.test(r.parameter)) return `GPU identity ${c.webgl.identity ?? 'auto'}`
  if (r.parameter === 'fingerprint.noise') return `noise ${c.noise ?? 'device'}`
  if (r.parameter === 'fingerprint.noise_readback') return c.noise_readback ? 'getImageData noised' : 'off'
  if (/^gpu\.webgl2?\.extensions/.test(r.parameter)) return `extensions: ${c.webgl.extensions}`
  if (/^gpu\.(webgl\.limits|webgl\.precision|webgl2\.samples)/.test(r.parameter)) return `limits: ${c.webgl.limits}`
  return '—'
}
// ---- header: chips and the section index -------------------------------------------------------------------
const issueCount = computed(() => {
  const n = profile.value?.validation.issues?.length ?? 0
  return n ? `${n} issue${n === 1 ? '' : 's'}` : null
})
const identity = computed(() => draft.value?.configuration_settings.webgl.identity ?? '')
const gpuDevice = computed(() => !['auto', 'host', 'masked'].includes(identity.value)) // the device-mode lead shows
const gpuBlock = computed(() => !['host', 'auto'].includes(identity.value)) // needs the webgl_identity build
/** Scrolls to a field or section heading and focuses it (an item of the caveats chip, whose popover closes). */
function goTo(id: string): () => void {
  return () => {
    document.querySelector<HTMLElement>('[popover]:popover-open')?.hidePopover()
    const el = document.getElementById(id)
    if (!el) return
    el.scrollIntoView({ block: 'center' })
    if (el.tabIndex < 0 && !el.hasAttribute('tabindex')) el.setAttribute('tabindex', '-1')
    el.focus({ preventScroll: true })
  }
}
// the conditional (!) of this page by field label only (design/SPEC.md §3.20); their texts stay on their fields
const caveats = computed(() => {
  const d = draft.value
  if (!d) return []
  const out: { label: string; kind: 'warn' | 'block'; go: () => void }[] = []
  if (gpuBlock.value) out.push({ label: 'GPU strings', kind: 'block', go: goTo('lp-gpu') })
  if (d.configuration_settings.noise === 'profile') out.push({ label: 'Noise mode', kind: 'block', go: goTo('lp-noise') })
  if (composite.value) out.push({ label: 'composite — not one physical device', kind: 'warn', go: goTo('h-sources') })
  const foreign = Object.values(d.configuration_settings.sources).some(
    (id) => id && id !== d.source_snapshot_id && lab.snapshotById.get(id)?.os_family !== platform.value,
  )
  if (foreign) out.push({ label: 'Sources per category', kind: 'warn', go: goTo('h-sources') })
  return out
})
const index = computed(() => [
  { id: 'h-general', label: 'General' },
  { id: 'h-adapters', label: 'Adapters' },
  { id: 'h-browser', label: 'Browser' },
  { id: 'h-display', label: 'Display' },
  { id: 'h-webgl', label: 'WebGL' },
  { id: 'h-cpu', label: 'CPU' },
  { id: 'h-audio', label: 'Audio' },
  { id: 'h-noise', label: 'Noise' },
  { id: 'h-fonts', label: 'Fonts' },
  { id: 'h-sources', label: 'Sources' },
  { id: 'h-perf', label: 'Performance' },
  ...(resolved.value && recommendations.value.length ? [{ id: 'h-recommend', label: 'Recommended' }] : []),
  { id: 'h-validation', label: 'Validation' },
  ...(resolved.value ? [{ id: 'h-resolved', label: 'Preview' }] : []),
  { id: 'h-history', label: 'History' },
])

/** "from <snapshot>" when the row's category comes from another snapshot of a composite profile. */
function from(r: ExpectedRow): string {
  const cat = r.parameter.split('.')[0] as Category
  const sid = resolved.value?.sources[cat]
  return sid && profile.value && sid !== profile.value.source_snapshot_id ? `from ${lab.snapshotLabel(sid)}` : ''
}
</script>

<template>
  <div v-if="profile && draft" class="space-y-4">
    <PageHeader
      sticky
      :back="{ label: 'All configuration profiles', to: { name: 'lab-profiles' } }"
      :title="profile.name"
      :subtitle="`Configuration profile v${profile.profile_version} · source ${lab.snapshotLabel(profile.source_snapshot_id)}`"
    >
      <template #meta>
        <StatusBadge :status="profile.validation_status" :reason="issueCount" />
        <span v-if="composite" class="chip-caveat"><Icon name="alert-triangle" :size="14" />composite — not one physical device</span>
        <CaveatsChip :items="caveats" />
      </template>
      <span class="inline-flex items-center">
        <button class="btn btn-tonal" :disabled="busy" @click="validate">Validate</button>
        <InfoTip label="Validating again">Validate the saved version against this host again</InfoTip>
      </span>
      <button class="btn" @click="router.push({ name: 'lab-sessions', query: { profile: profile.id } })"><Icon name="play" />Start session…</button>
      <a class="btn btn-text" :href="exportHref('profile', profile.id)" download><Icon name="download" />Export</a>
    </PageHeader>
    <p v-if="profile.archived_at" class="text-xs text-muted">Archived {{ fmtTime(profile.archived_at) }}.</p>

    <div class="grid items-start gap-6 min-[1440px]:grid-cols-[minmax(0,1fr)_360px]">
      <form id="lab-profile-editor" class="min-w-0 space-y-4" @submit.prevent="save">
        <p v-if="errors['']" class="text-xs text-danger" role="alert">{{ errors[''] }}</p>
        <Section hid="h-general" title="General" card>
          <div class="grid gap-4 sm:grid-cols-2">
            <Field label="Name" path="name"><input v-model="draft.name" class="input" maxlength="128" required /></Field>
            <Field label="Source snapshot" path="source_snapshot_id">
              <select v-model="draft.source_snapshot_id" class="input">
                <option v-for="s in lab.snapshots" :key="s.id" :value="s.id">{{ lab.snapshotLabel(s.id) }}</option>
              </select>
            </Field>
            <Field label="Description" path="description" class="sm:col-span-2">
              <textarea v-model="draft.description" class="input" rows="1" maxlength="4000" />
            </Field>
          </div>
        </Section>

        <Section hid="h-adapters" title="Adapters (what this profile applies)" card>
          <div class="grid gap-x-6 wide:grid-cols-2">
            <div v-for="[a, text] in ADAPTERS" :key="a" class="opt">
              <label class="opt-label"><input v-model="draft.enabled_adapters[a]" type="checkbox" class="switch" /> {{ text }}</label>
            </div>
          </div>
        </Section>

        <Section hid="h-browser" title="Browser" card>
          <template v-if="!draft.enabled_adapters.browser" #badges><span class="chip-status" data-tone="warn">Adapter off: not applied</span></template>
          <div class="grid gap-4 sm:grid-cols-2">
            <div class="opt sm:col-span-2" data-tip-host>
              <label class="opt-label"><input v-model="draft.configuration_settings.browser.follow_exit" type="checkbox" class="switch" /> Follow the exit</label>
              <InfoTip label="Follow the exit">
                The session takes the time zone, geolocation, languages and locale of the country its
                exit is in (the base profile's network, else this machine's IP), not the captured ones.
              </InfoTip>
            </div>
            <Field label="Languages" path="configuration_settings.browser.languages" hint="Comma-separated; empty: as captured">
              <ListInput v-model="languages" placeholder="as captured" />
            </Field>
            <Field
              label="Locale"
              path="configuration_settings.browser.locale"
              hint="Empty: as captured"
              help="Chrome's UI language: the Intl locale, and on a Mac or Windows identity the system's language (voice names and default voice, camera and microphone names, Chrome's generic fonts)."
            >
              <input
                class="input"
                :value="draft.configuration_settings.browser.locale ?? ''"
                placeholder="as captured"
                @input="draft.configuration_settings.browser.locale = ($event.target as HTMLInputElement).value.trim() || null"
              />
            </Field>
            <Field
              label="Time zone"
              path="configuration_settings.browser.timezone"
              hint="IANA name."
              help="Empty: a zone is location state (a phone takes it from its network), so the session takes the exit's zone from the network check at start (the base profile's network, else this machine's exit check)."
            >
              <input
                class="input"
                :value="draft.configuration_settings.browser.timezone ?? ''"
                placeholder="the exit's zone"
                @input="draft.configuration_settings.browser.timezone = ($event.target as HTMLInputElement).value.trim() || null"
              />
            </Field>
            <!-- a constraint on what applies stays visible (§4: a hint under 80 ch) -->
            <div class="sm:col-span-2" data-tip-host>
              <div class="opt">
                <label class="opt-label"><input v-model="draft.configuration_settings.browser.apply_identity" type="checkbox" class="switch" /> Apply the User-Agent, Client Hints and navigator.platform</label>
              </div>
              <span id="lp-identity-hint" class="hint mt-0 pl-[46px]" data-desc>Only from a Chrome snapshot; the version is this build's.</span>
            </div>
          </div>
        </Section>

        <Section hid="h-display" title="Display (empty: as captured)" card>
          <template v-if="!draft.enabled_adapters.display" #badges><span class="chip-status" data-tone="warn">Adapter off: not applied</span></template>
          <div class="grid gap-4 sm:grid-cols-2 wide:grid-cols-3">
            <Field label="Screen source" path="configuration_settings.display.source" class="sm:col-span-2 wide:col-span-1">
              <select v-model="displaySource" class="input">
                <option value="device">the device's (source snapshot)</option>
                <option v-for="x in saved('display')" :key="x.id" :value="`saved:${x.id}`">{{ savedLabel(x) }}</option>
                <option value="custom">custom values</option>
                <option value="host" :disabled="!hostOk">this host's own screen and window{{ hostNote }}</option>
              </select>
            </Field>
            <template v-if="['device', 'custom'].includes(displaySource)">
              <Field label="Screen width" path="configuration_settings.display.screen"><NumInput v-model="screenW" :min="200" placeholder="as captured" /></Field>
              <Field label="Screen height"><NumInput v-model="screenH" :min="200" placeholder="as captured" /></Field>
              <Field label="Viewport width" path="configuration_settings.display.viewport"><NumInput v-model="viewW" :min="200" placeholder="as captured" /></Field>
              <Field label="Viewport height"><NumInput v-model="viewH" :min="200" placeholder="as captured" /></Field>
              <Field label="Device pixel ratio" path="configuration_settings.display.device_scale_factor">
                <NumInput v-model="draft.configuration_settings.display.device_scale_factor" :min="0.5" :max="5" placeholder="as captured" />
              </Field>
            </template>
          </div>
        </Section>

        <Section hid="h-webgl" title="WebGL" card>
          <template v-if="!draft.enabled_adapters.webgl" #badges><span class="chip-status" data-tone="warn">Adapter off: not applied</span></template>
          <div class="grid gap-4 sm:grid-cols-2 wide:grid-cols-3">
            <Field label="GPU rendering" path="configuration_settings.webgl.backend">
              <select v-model="draft.configuration_settings.webgl.backend" class="input">
                <option value="auto">auto (as captured: on or off; host GPU, software rendering without one)</option>
                <option value="gpu">host GPU</option>
                <option value="swiftshader">SwiftShader (software)</option>
                <option value="disabled">disabled</option>
              </select>
            </Field>
            <Field label="WebGL2" path="configuration_settings.webgl.webgl2" hint="LDS can turn WebGL2 off, never on where the host lacks it">
              <select v-model="draft.configuration_settings.webgl.webgl2" class="input">
                <option :value="null">as captured</option>
                <option :value="true">on (host permitting)</option>
                <option :value="false">off</option>
              </select>
            </Field>
            <Field label="Extensions" path="configuration_settings.webgl.extensions">
              <select v-model="draft.configuration_settings.webgl.extensions" class="input">
                <option value="snapshot">restrict to the captured list</option>
                <option value="host">keep the host's</option>
              </select>
            </Field>
            <Field label="Size limits" path="configuration_settings.webgl.limits" hint="Clamped down only: min(host, captured)">
              <select v-model="draft.configuration_settings.webgl.limits" class="input">
                <option value="snapshot">clamp to the captured values</option>
                <option value="host">keep the host's</option>
              </select>
            </Field>
            <!-- the selected mode's text only (today's v-if chain); in device mode its lead stays visible; the build line
                 follows it in source, so each text exists once -->
            <Field label="GPU strings" path="configuration_settings.webgl.identity" class="sm:col-span-2 wide:col-span-2">
              <template v-if="!gpuDevice" #help>
                <template v-if="draft.configuration_settings.webgl.identity === 'auto'">
                  On a machine whose GPU renders WebGL, pages read the snapshot's GPU strings and WebGPU adapter info (device), or a
                  generalised GPU where the snapshot has none (masked): this machine's GPU strings never reach a page. Without a GPU
                  WebGL renders on SwiftShader and keeps its strings, the same on every LDS host.
                </template>
                <template v-else-if="draft.configuration_settings.webgl.identity === 'host'">GPU vendor/renderer strings, precision and WebGPU stay this host's.</template>
                <template v-else>
                  Pages read one representative GPU of the profile's OS (Windows: Direct3D 11 on an Intel UHD 770, macOS: Apple M4,
                  Android: Pixel 9a, iOS: WebKit's Apple GPU; a Linux profile this host's vendor and generation): strings, WebGPU adapter
                  info, and WebGL limits and extensions where the profile sets none, lowered only, the same in every LDS profile of that
                  bucket; rendering and precision stay this host's GPU, or software rendering on SwiftShader. Where the OS has no bucket
                  for what renders here (a Windows identity on a GPU no Windows bucket covers) the plan is Invalid.
                </template>
              </template>
              <select id="lp-gpu" v-model="gpuStrings" class="input">
                <option value="auto">auto: the device's GPU strings (a generalised GPU where the snapshot has none)</option>
                <option value="device">device: the snapshot's GPU strings (reported only)</option>
                <option v-for="x in saved('gpu')" :key="x.id" :value="`saved:${x.id}`">{{ savedLabel(x) }}</option>
                <option value="masked" :disabled="!maskedOk">masked: a generalised GPU of the profile's OS{{ maskedOk ? '' : hostNote }}</option>
                <option value="host" :disabled="!hostOk">host: this machine's GPU strings{{ hostNote }}</option>
              </select>
              <p v-if="gpuDevice" class="hint flex flex-wrap items-center">
                Reported strings only
                <InfoTip label="GPU strings">
                  Pages read the snapshot's unmasked vendor/renderer and WebGPU adapter info,
                  but rendering, precision, extensions beyond the allow-list and speed stay this host's GPU.
                </InfoTip>
              </p>
              <template v-if="gpuBlock" #block>
                Needs the LDS Chromium build (webgl_identity); without it the plan is Invalid and the session does not start (422
                webgl_identity_unsupported), so pages never see this host's strings in place of the requested ones.
              </template>
            </Field>
          </div>
        </Section>

        <!-- CPU and Audio, two short sections, side by side at >= 1440 px -->
        <div class="grid items-start gap-4 wide:grid-cols-2 [&>.sec+.sec]:mt-0">
        <Section hid="h-cpu" title="CPU (the device class)" card>
          <Field label="CPU class" path="configuration_settings.cpu.cpu_class" hint="Canvas raster code paths, WebAudio's DSP class, libm and the default NaN sign">
            <select v-model="cpuClass" class="input">
              <option value="device">the device's class (source snapshot)</option>
              <option v-for="x in saved('cpu')" :key="x.id" :value="`saved:${x.id}`">{{ savedLabel(x) }}</option>
              <option value="host" :disabled="!hostOk">this host's own: no class switch{{ hostNote }}</option>
              <option v-for="c in CPU_CLASSES" :key="c" :value="c" :disabled="!fits(c)">
                {{ c }}{{ c === 'arm64-apple' ? ' (Apple Silicon: arm64 raster, the Mac\'s audio)' : '' }}{{ fits(c) ? '' : ` — not a ${platform ?? 'known'} class` }}
              </option>
            </select>
          </Field>
        </Section>

        <Section hid="h-audio" title="Audio (empty: as captured)" card>
          <template v-if="!draft.enabled_adapters.audio" #badges><span class="chip-status" data-tone="warn">Adapter off: not applied</span></template>
          <div class="grid gap-4 sm:grid-cols-2">
            <Field label="Audio output" path="configuration_settings.audio.source">
              <select v-model="audioSource" class="input">
                <option value="device">the device's format (source snapshot)</option>
                <option v-for="x in saved('audio')" :key="x.id" :value="`saved:${x.id}`">{{ savedLabel(x) }}</option>
                <option value="custom">custom sample rate and channels</option>
                <option value="host" :disabled="!hostOk">this host's own format{{ hostNote }}</option>
              </select>
            </Field>
            <Field label="Microphone" path="configuration_settings.audio.input" hint="Where the device had one, under its names">
              <select v-model="draft.configuration_settings.audio.input" class="input">
                <option value="file">the device's microphone playing a file (the base profile's source, else silence)</option>
                <option value="live">live: the same microphone fed while the session runs</option>
                <option value="none">none</option>
              </select>
            </Field>
            <template v-if="audioSource === 'custom'">
              <Field label="Sample rate (Hz)" path="configuration_settings.audio.sample_rate">
                <NumInput v-model="draft.configuration_settings.audio.sample_rate" :min="8000" :max="192000" :step="1" placeholder="as captured" />
              </Field>
              <Field label="Channels" path="configuration_settings.audio.channels">
                <NumInput v-model="draft.configuration_settings.audio.channels" :min="1" :max="8" :step="1" placeholder="as captured" />
              </Field>
            </template>
          </div>
        </Section>
        </div>

        <Section hid="h-noise" title="Fingerprint noise (every session of this profile)" card>
          <div class="space-y-3">
            <Field label="Noise mode" path="configuration_settings.noise">
              <select id="lp-noise" v-model="draft.configuration_settings.noise" class="input">
                <option value="device">device: original output, nothing added</option>
                <option value="profile">profile: LDS noise from this profile's seed</option>
              </select>
              <template #help>
                <template v-if="draft.configuration_settings.noise === 'device'">Canvas, WebGL and audio read back exactly what this host produces.</template>
                <template v-else>
                  Canvas/WebGL exports and offline audio change in their lowest bits, the same in every session of this profile (seed
                  {{ draft.configuration_settings.noise_seed ?? 'drawn when you save' }}). Their hashes then show the profile's values, not the
                  device's: the report lists them as Info.
                </template>
              </template>
              <template v-if="draft.configuration_settings.noise !== 'device'" #caveat>A script that clears the lowest bits gets this host's own values back.</template>
              <template v-if="draft.configuration_settings.noise !== 'device'" #block>
                Needs the LDS Chromium build (profile_noise); without it the plan is Invalid and the session does not start (422
                noise_unsupported), so pages never see this host's own output in place of the noise.
              </template>
            </Field>
            <div class="opt" data-tip-host>
              <label class="opt-label">
                <input v-model="draft.configuration_settings.noise_readback" type="checkbox" class="switch" :disabled="draft.configuration_settings.noise !== 'profile'" />
                Noise on getImageData too (opt-in)
              </label>
              <InfoTip label="Noise on getImageData">
                getImageData of a 2D canvas returns what the canvas would export, with the same static noise (putImageData of it
                is not noised again); WebGL readPixels from framebuffer objects stays exact. Privacy noise, not the device's output:
                plausible, as the noise row, and the report lists it as Info.
              </InfoTip>
              <InfoTip :kind="draft.configuration_settings.noise_readback ? 'block' : 'warn'" label="Noise on getImageData">
                Needs an LDS build with it; without it the session does not start (422
                noise_readback_unsupported). A page's pixel read-back test sees it in about one page load in ten.
              </InfoTip>
            </div>
            <div class="opt" data-tip-host>
              <label class="opt-label">
                <input
                  v-model="draft.configuration_settings.noise_realtime"
                  type="checkbox"
                  class="switch"
                  :disabled="draft.configuration_settings.noise !== 'profile' && draft.configuration_settings.surfaces.audio !== 'noise'"
                />
                Noise on realtime audio inputs too (opt-in)
              </label>
              <InfoTip label="Noise on realtime audio">
                With noise on audio, what an AnalyserNode, ScriptProcessor or AudioWorklet reads in a running AudioContext gets the
                same static noise as an offline render, so the two cannot be compared; what plays, records or goes to WebRTC stays
                exact.
              </InfoTip>
              <InfoTip :kind="draft.configuration_settings.noise_realtime ? 'block' : 'warn'" label="Noise on realtime audio">
                Needs an LDS build with it; without it the plan
                is Invalid (noise_realtime_unsupported).
              </InfoTip>
            </div>
            <div class="grid gap-4 sm:grid-cols-3">
              <Field v-for="[sf, text] in SURFACES" :key="sf" :label="text" :path="`configuration_settings.surfaces.${sf}`">
                <select v-model="draft.configuration_settings.surfaces[sf]" class="input">
                  <option :value="null">as the profile's noise above</option>
                  <option value="noise">noise: this profile's static noise</option>
                  <option value="config">config: the device class's output</option>
                  <option value="host" :disabled="!hostOk">host: this host's own{{ hostNote }}</option>
                </select>
              </Field>
            </div>
          </div>
        </Section>

        <Section hid="h-fonts" title="Fonts" card>
          <template v-if="!draft.enabled_adapters.fonts" #badges><span class="chip-status" data-tone="warn">Adapter off: not applied</span></template>
          <div class="grid gap-4 sm:grid-cols-2">
            <Field label="Font set" path="configuration_settings.fonts.source">
              <select v-model="fontSet" class="input">
                <option value="device">the device's (source snapshot)</option>
                <option v-for="x in saved('fonts')" :key="x.id" :value="`saved:${x.id}`">{{ savedLabel(x) }}</option>
                <option value="preset">the {{ platform ?? 'platform' }} preset (a default installation)</option>
                <option value="host" :disabled="!hostOk">this host's system fonts{{ hostNote }}</option>
              </select>
            </Field>
            <Field label="Text rendering" path="configuration_settings.fonts.rendering">
              <select v-model="draft.configuration_settings.fonts.rendering" class="input">
                <option value="portable">portable: LDS's text stack, the same on every host</option>
                <option value="system" :disabled="!hostOk">system: this host's native text stack (CoreText, DirectWrite, fontconfig){{ hostNote }}</option>
              </select>
            </Field>
            <Field
              label="Font families"
              path="configuration_settings.fonts.families"
              class="sm:col-span-2"
              hint="One per line, over the set; empty: the set's list."
              help="Missing ones can be uploaded to the font library (Import / Export)."
            >
              <ListInput v-model="families" multiline placeholder="as captured" />
            </Field>
          </div>
        </Section>

        <!-- closed while every category comes from the source snapshot (its summary says so); a composite profile opens it -->
        <Section
          hid="h-sources"
          title="Sources per category"
          card
          collapsible
          :default-open="false"
          :force-open="composite || Object.keys(errors).some((k) => k.startsWith('configuration_settings.sources'))"
          :summary="composite ? 'composite' : 'all from the source snapshot'"
        >
          <template #help>
            <InfoTip label="Sources per category">
              Take a category from another saved device of the profile's platform ({{ platform ?? 'unknown' }}: only its devices are
              listed; the dimensions above set display, gpu, cpu, fonts and audio).
            </InfoTip>
            <InfoTip kind="warn" label="Sources per category">
              Such a composite profile does not describe one
              physical device; another platform's device is refused, another engine makes the profile Invalid.
            </InfoTip>
          </template>
          <div class="grid gap-4 sm:grid-cols-2 wide:grid-cols-3">
            <Field v-for="c in CATEGORIES" :key="c" :label="c" :path="`configuration_settings.sources.${c}`">
              <select class="input" :value="draft.configuration_settings.sources[c] ?? ''" @change="setSource(c, ($event.target as HTMLSelectElement).value)">
                <option value="">the source snapshot</option>
                <option v-for="x in saved(c)" :key="x.id" :value="x.id">{{ savedLabel(x).replace(/^from /, '') }}</option>
              </select>
            </Field>
          </div>
        </Section>

        <Section hid="h-perf" title="Performance (CPU throttling)" card>
          <template #help>
            <InfoTip kind="warn" label="CPU throttling">
              DevTools throttling slows only the page's main thread: GPU and audio cannot be throttled (reported Unsupported), and nothing can run faster than this host.
            </InfoTip>
          </template>
          <template v-if="!draft.enabled_adapters.performance" #badges><span class="chip-status" data-tone="warn">Adapter off: not applied</span></template>
          <div class="space-y-4">
            <fieldset class="seg max-w-full flex-wrap max-sm:rounded-2xl">
              <legend class="sr-only">Throttling mode</legend>
              <label><input v-model="draft.performance_settings.mode" type="radio" value="off" /> Off</label>
              <label><input v-model="draft.performance_settings.mode" type="radio" value="manual" /> Manual rate</label>
              <label><input v-model="draft.performance_settings.mode" type="radio" value="relative" /> Relative to a snapshot (calibrated)</label>
            </fieldset>
            <!-- the mode's fields and the categories in one row at >= 1440 px -->
            <div class="grid gap-4 sm:grid-cols-2 wide:grid-cols-3">
              <Field v-if="draft.performance_settings.mode === 'manual'" label="Rate (×slower, 1–20)" path="performance_settings.cpu_rate">
                <NumInput v-model="draft.performance_settings.cpu_rate" :min="1" :max="20" required />
              </Field>
              <template v-if="draft.performance_settings.mode === 'relative'">
                <Field label="Target snapshot" path="performance_settings.target_snapshot_id" hint="Its control-set benchmarks are the target">
                  <select v-model="draft.performance_settings.target_snapshot_id" class="input">
                    <option :value="null">the source snapshot</option>
                    <option v-for="s in lab.snapshots" :key="s.id" :value="s.id">{{ lab.snapshotLabel(s.id) }}</option>
                  </select>
                </Field>
                <Field label="Tolerance (0.25 = 25 %)" path="performance_settings.tolerance">
                  <NumInput v-model="draft.performance_settings.tolerance" :min="0.01" :max="1" :step="0.01" />
                </Field>
              </template>
              <fieldset>
                <legend class="label">Categories</legend>
                <div class="flex min-h-8 flex-wrap items-center gap-x-4 gap-y-1">
                  <label v-for="c in BENCH_CATEGORIES" :key="c" class="flex items-center gap-2">
                    <input type="checkbox" :checked="draft.performance_settings.categories.includes(c)" @change="toggleCategory(c, ($event.target as HTMLInputElement).checked)" />
                    {{ c }}
                  </label>
                </div>
              </fieldset>
            </div>
            <!-- the saved calibration: sessions write it, the editor never does -->
            <div v-if="calibration" class="note text-xs" role="status" aria-label="Last calibration">
              <span class="font-semibold">Last calibration:</span>
              ×{{ calibration.rate.toFixed(2) }}, error {{ Math.round(calibration.error * 100) }} % (tolerance
              {{ Math.round(calibration.tolerance * 100) }} %)
              <StatusBadge :status="calibration.status.toUpperCase()" />
              on {{ calibration.host }}, {{ fmtTime(calibration.measured_at) }}, target {{ lab.snapshotLabel(calibration.target_snapshot_id) }}
            </div>
          </div>
        </Section>
      </form>

      <!-- at >= 1440 px a sticky right column; below it these follow the form -->
      <div class="min-w-0 space-y-4 min-[1440px]:sticky min-[1440px]:top-[calc(var(--lds-sticky-h,0px)+16px)] min-[1440px]:max-h-[calc(100vh-var(--lds-sticky-h,0px)-88px)] min-[1440px]:overflow-y-auto min-[1440px]:p-1">
        <div class="hidden min-[1440px]:block"><SectionIndex :key="index.length" :items="index" class="static" /></div>
        <Section v-if="resolved && recommendations.length" hid="h-recommend" title="Recommended on this host" card>
          <template #help>
            <InfoTip label="Recommended on this host">
              <p>
                A {{ resolved.platform ?? 'unknown' }} profile on this {{ resolved.host.host_os }} host<template v-if="!resolved.host_choices">:
                  this host's own values are not offered (they would be another platform's)</template>.
              </p>
            </InfoTip>
          </template>
          <ul class="-mx-4 -mb-4 list">
            <li v-for="r in recommendations" :key="r.setting + r.level" class="flex-wrap !gap-y-1">
              <span class="min-w-0 flex-1">
                <span class="block font-mono text-xs">{{ r.setting }} = {{ r.value }}</span>
                <span class="block text-xs text-muted">{{ r.reason }}</span>
              </span>
              <span v-if="r.level === 'warning'" class="chip-caveat">warning</span>
              <button v-else type="button" class="btn btn-sm btn-text" :disabled="followed(r)" @click="applyRecommendation(r)">
                {{ followed(r) ? 'Set' : 'Apply' }}
              </button>
            </li>
          </ul>
        </Section>
        <Section hid="h-validation" title="Validation (saved version)" card>
          <template #badges><StatusBadge :status="profile.validation_status" /></template>
          <IssueList :issues="profile.validation.issues ?? []" compact />
        </Section>
      </div>
    </div>

    <Section v-if="resolved" hid="h-resolved" title="What a session will apply on this host" card>
      <template #actions>
        <select v-model="planFilter" class="input w-44" aria-label="Filter by plan">
          <option value="">All plans</option>
          <option v-for="p in ['APPLY', 'UNSUPPORTED', 'INFO', 'NOT_REQUESTED']" :key="p" :value="p">{{ p }}</option>
        </select>
      </template>
      <p v-if="dirty" class="note mb-2 text-xs">Unsaved changes: save to update this preview.</p>
      <template #help>
        <InfoTip label="This host">
          Host: {{ resolved.host.host_os }}, Chromium {{ resolved.host.build?.version ?? 'none registered' }}
          (features: {{ resolved.host.build?.features.join(', ') || 'none' }}), PulseAudio {{ resolved.host.pulseaudio ? 'yes' : 'no' }},
          {{ resolved.host.font_families }} font families.
          <template v-if="resolved.host.webgl_host">This host's WebGL extensions and limits are known: targets above them are Unsupported rows.</template>
        </InfoTip>
        <AccuracyHelp />
      </template>
      <p v-if="!resolved.host.webgl_host" class="note note-warn mb-2 flex flex-wrap items-center text-xs">
        This host's WebGL extensions and limits are not known yet, so targets above them cannot be flagged here (the session
        report shows them as Mismatch).
        <InfoTip label="Unknown WebGL limits">
          LDS learns them, until it restarts, when it verifies a session that leaves WebGL
          unrestricted: WebGL adapter off, or extensions and size limits set to keep the host's.
        </InfoTip>
      </p>
      <LabPrivacyNote :env="resolved.env" class="mb-3" />
      <!-- Plan next to Parameter and the value columns capped, so a row's outcome needs no sideways scroll -->
      <div v-roving class="tbl-scroll -mx-4 -mb-4 max-h-[40vh] rounded-b-xl">
        <table class="tbl tbl-dense">
          <thead>
            <tr><th>Adapter</th><th>Parameter</th><th>Plan</th><th>Device value</th><th>Profile setting</th><th>Will apply</th><th>Mechanism</th><th>Accuracy</th><th>Reason</th><th>Alternative</th></tr>
          </thead>
          <tbody>
            <tr v-for="(r, n) in rows" :key="n">
              <td>{{ r.adapter }}</td>
              <td class="font-mono text-xs"><div class="max-w-52 min-w-32 [overflow-wrap:anywhere]">{{ r.parameter }}</div></td>
              <td><StatusBadge :status="r.plan" /></td>
              <td>
                <div class="max-w-40"><TruncText :text="show(r.source, 120)" :full="full(r.source).slice(0, 4000)" mono class="text-xs" /></div>
                <span v-if="from(r)" class="chip-caveat mt-0.5">{{ from(r) }}</span>
              </td>
              <td class="text-xs">{{ setting(r) }}</td>
              <td>
                <div class="max-w-40">
                  <TruncText v-if="r.plan === 'APPLY'" :text="show(r.requested, 120)" :full="full(r.requested).slice(0, 4000)" mono class="text-xs" />
                  <span v-else class="font-mono text-xs">— (not applied)</span>
                </div>
              </td>
              <td><StatusBadge v-if="r.mechanism" :status="r.mechanism" /></td>
              <td><AccuracyBadge :accuracy="r.accuracy" /></td>
              <td><div class="max-w-60 text-xs"><TruncText v-if="r.reason" :text="r.reason" /></div></td>
              <td><div class="max-w-48 text-xs text-muted"><TruncText v-if="r.alternative" :text="r.alternative" /></div></td>
            </tr>
          </tbody>
        </table>
      </div>
    </Section>

    <Section hid="h-history" title="History" card>
      <div v-roving class="-mx-4 -mb-4 overflow-x-auto rounded-b-xl">
        <table class="tbl tbl-dense">
          <thead><tr><th>When</th><th>Who</th><th>Action</th><th>Details</th></tr></thead>
          <tbody>
            <tr v-for="h in history" :key="h.id">
              <td class="whitespace-nowrap">{{ fmtTime(h.ts) }}</td>
              <td>{{ h.actor }}</td>
              <td>{{ h.action.replace(/^device_lab\.profile\./, '') }} <StatusBadge v-if="h.outcome !== 'ok'" :status="h.outcome" /></td>
              <td><div class="max-w-[40rem]"><TruncText v-if="h.details" :text="show(h.details, 200)" :full="full(h.details)" mono class="text-xs" /></div></td>
            </tr>
          </tbody>
        </table>
      </div>
    </Section>

    <UnsavedBar :dirty="dirty" :busy="busy" form="lab-profile-editor" @discard="discard">
      <span class="inline-flex items-center">
        <button type="button" class="btn btn-tonal" :disabled="busy" @click="saveAsNew">Save as new profile</button>
        <InfoTip label="Saving as a new profile">Keep this profile as it is and save the changes as a separate configuration profile</InfoTip>
      </span>
    </UnsavedBar>
  </div>
  <p v-else-if="missing" class="text-muted">
    This configuration profile does not exist (deleted?).
    <RouterLink class="link" :to="{ name: 'lab-profiles' }">All configuration profiles</RouterLink>
  </p>
  <p v-else class="text-muted">Loading…</p>
</template>

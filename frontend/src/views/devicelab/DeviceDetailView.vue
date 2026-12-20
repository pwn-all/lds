<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../api/client'
import type { LabSnapshot } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import SectionIndex from '../../components/SectionIndex.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import TruncText from '../../components/TruncText.vue'
import { vRoving } from '../../components/roving'
import { CATEGORIES } from '../../../../capture/src/core/types'
import type { Availability } from '../../../../capture/src/core/types'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import IssueList from './IssueList.vue'
import { exportHref, fmtNum, full, onLabChange, show } from './lab'

const props = defineProps<{ id: string }>()
const lab = useDeviceLab()
const ui = useUi()
const route = useRoute()
const router = useRouter()
const STATUSES: Availability[] = ['available', 'unavailable', 'unsupported', 'denied', 'error', 'user_declared']

const device = computed(() => lab.deviceById.get(props.id))
const snapshots = computed(() =>
  lab.snapshots.filter((s) => s.device_id === props.id).sort((a, b) => b.captured_at.localeCompare(a.captured_at)),
)
const selectedId = computed(() => (typeof route.query.snapshot === 'string' ? route.query.snapshot : snapshots.value[0]?.id))
const snap = shallowRef<LabSnapshot | null>(null)
const category = ref('')
const note = ref<{ id: string; text: string } | null>(null) // the snapshot note being edited
const status = ref('')
const observations = computed(() =>
  (snap.value?.data?.observations ?? []).filter(
    (o) => (!category.value || o.category === category.value) && (!status.value || o.status === status.value),
  ),
)

async function load(): Promise<void> {
  const id = selectedId.value
  snap.value = null
  if (!id) return
  try {
    const row = await api<LabSnapshot>(`device-lab/snapshots/${encodeURIComponent(id)}`)
    if (id !== selectedId.value) return
    snap.value = row
  } catch (e) {
    if (id !== selectedId.value) return
    snap.value = null
    ui.error(e, 'Could not load the snapshot')
  }
}
watch(selectedId, load, { immediate: true })
onLabChange(['snapshot'], () => void load())

function select(id: string): void {
  void router.replace({ query: { ...route.query, snapshot: id } })
}

async function removeSnapshot(s: LabSnapshot): Promise<void> {
  const ok = await ui.confirm({
    title: `Delete the snapshot of ${fmtTime(s.captured_at)}?`,
    message: 'Configuration profiles built from it are deleted too. This cannot be undone.',
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  try {
    await api(`device-lab/snapshots/${encodeURIComponent(s.id)}`, { method: 'DELETE' })
    await lab.loadAll()
    if (selectedId.value === s.id) void router.replace({ query: {} })
  } catch (e) {
    ui.error(e, 'Snapshot not deleted') // 409: the message names the profiles that still use it
  }
}

async function saveNote(): Promise<void> {
  const n = note.value
  if (!n) return
  try {
    await api(`device-lab/snapshots/${encodeURIComponent(n.id)}`, { method: 'PATCH', body: { note: n.text.trim() } })
    note.value = null
    await lab.loadSnapshots()
  } catch (e) {
    ui.error(e, 'Note not saved')
  }
}

async function removeDevice(): Promise<void> {
  const d = device.value
  if (!d) return
  const ok = await ui.confirm({
    title: `Delete device ${d.name}?`,
    message: `Its ${d.snapshot_count} snapshot(s) and the configuration profiles built from them are deleted too.`,
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  try {
    await api(`device-lab/devices/${encodeURIComponent(d.id)}`, { method: 'DELETE' })
    await lab.loadAll()
    void router.push({ name: 'lab-devices' })
  } catch (e) {
    ui.error(e, 'Device not deleted')
  }
}

// "On this page" at >= 1440 px (names without counts)
const index = computed(() => {
  const d = snap.value?.data
  const items = [{ id: 'h-snapshots', label: 'Snapshots' }]
  if (d) {
    items.push({ id: 'h-conditions', label: 'Snapshot' }, { id: 'h-validation', label: 'Validation' })
    items.push({ id: 'h-obs', label: 'Observations' }, { id: 'h-bench', label: 'Benchmarks' })
    if (d.errors.length) items.push({ id: 'h-errors', label: 'Collector errors' })
  }
  return items
})

const ORIGIN: Record<string, string> = {
  capture: 'captured in this LDS',
  lan: 'sent over LAN capture',
  import: 'imported: hardware origin not proven',
}
</script>

<template>
  <div v-if="device" class="space-y-4">
    <PageHeader
      sticky
      :back="{ label: 'All devices', to: { name: 'lab-devices' } }"
      :title="device.name"
      :subtitle="`${device.device_type} · ${device.platform} (declared)${device.archived_at ? ' · archived' : ''}`"
    >
      <RouterLink class="btn btn-text" :to="{ name: 'lab-capture', query: { device: device.id } }"><Icon name="refresh-cw" />Rescan</RouterLink>
      <a class="btn btn-text" :href="exportHref('device', device.id)" download><Icon name="download" />Export device (JSON)</a>
      <button class="btn btn-text danger" @click="removeDevice"><Icon name="trash-2" />Delete device</button>
    </PageHeader>
    <p v-if="device.description" class="text-xs">{{ device.description }}</p>

    <div class="gap-6 min-[1440px]:grid min-[1440px]:grid-cols-[minmax(0,1fr)_176px]">
      <div class="min-w-0 space-y-4">
        <Section hid="h-snapshots" :title="`Snapshots (${snapshots.length})`" card>
          <div class="-mx-4 -mb-4 overflow-x-auto rounded-b-xl">
            <table class="tbl">
              <thead>
                <tr><th>Captured</th><th>Origin</th><th>Collector</th><th>Validation</th><th>SHA-256</th><th>Note</th><th><span class="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                <tr v-for="s in snapshots" :key="s.id" :class="{ 'bg-accent-soft': s.id === selectedId }">
                  <td class="whitespace-nowrap">
                    <button class="link" :aria-pressed="s.id === selectedId" @click="select(s.id)">{{ fmtTime(s.captured_at) }}</button>
                  </td>
                  <td class="whitespace-nowrap">
                    <span class="font-mono text-xs">{{ s.origin }}</span><InfoTip kind="info" lazy label="What this origin means" :text="ORIGIN[s.origin]" />
                    <span v-if="s.origin === 'import'" class="chip-caveat">(origin not proven)</span>
                  </td>
                  <td class="font-mono text-xs">{{ s.collector_version }}</td>
                  <td><StatusBadge :status="s.validation_status" /></td>
                  <td><TruncText :text="s.sha256" mode="middle" mono copy class="text-xs" /></td>
                  <td class="text-xs">
                    <form v-if="note?.id === s.id" class="flex items-center gap-1" @submit.prevent="saveNote">
                      <input v-model="note.text" class="input" maxlength="4000" aria-label="Snapshot note" />
                      <button class="btn btn-sm btn-tonal">Save</button>
                      <button class="btn btn-sm btn-text" type="button" @click="note = null">Cancel</button>
                    </form>
                    <template v-else>
                      {{ s.note }}
                      <button class="link ml-1" :aria-label="`Edit the note of snapshot ${fmtTime(s.captured_at)}`" @click="note = { id: s.id, text: s.note }">Edit</button>
                    </template>
                  </td>
                  <td>
                    <div class="flex flex-wrap justify-end">
                      <a class="btn btn-sm btn-text" :href="exportHref('snapshot', s.id)" download>Export JSON</a>
                      <a class="btn btn-sm btn-text" :href="exportHref('benchmarks', s.id)" download>Export benchmarks</a>
                      <button class="btn btn-sm btn-text danger" :aria-label="`Delete snapshot ${fmtTime(s.captured_at)}`" @click="removeSnapshot(s)">Delete</button>
                    </div>
                  </td>
                </tr>
                <tr v-if="!snapshots.length"><td colspan="7" class="py-4 text-center text-muted">No snapshots. Rescan or import a capture file.</td></tr>
              </tbody>
            </table>
          </div>
        </Section>

        <template v-if="snap?.data">
          <Section hid="h-conditions" :title="`Snapshot of ${fmtTime(snap.captured_at)}`" card>
            <dl class="grid grid-cols-1 gap-x-4 gap-y-1 break-words sm:grid-cols-[max-content_minmax(0,1fr)]">
              <dt class="text-xs text-muted">Origin</dt><dd>{{ ORIGIN[snap.origin] ?? snap.origin }}</dd>
              <dt class="text-xs text-muted">Device as declared on capture</dt><dd>{{ snap.data.device.name }} ({{ snap.data.device.device_type }}, {{ snap.data.device.platform }})</dd>
              <dt class="text-xs text-muted">Consent</dt><dd>{{ fmtTime(snap.data.consent.accepted_at) }}: {{ snap.data.consent.categories.join(', ') || 'none' }}{{ snap.data.consent.benchmarks ? ', benchmarks' : '' }}</dd>
              <dt class="text-xs text-muted">Conditions</dt>
              <dd>
                page {{ snap.data.conditions.visibility || '?' }}, focused {{ full(snap.data.conditions.focused) }}, secure context
                {{ full(snap.data.conditions.secure_context) }}, timer resolution {{ fmtNum(snap.data.conditions.timer_resolution_ms, 3) }} ms,
                battery {{ snap.data.conditions.battery ? full(snap.data.conditions.battery) : 'not exposed' }}
                <span v-if="snap.data.conditions.throttling_rate">, LDS throttling ×{{ snap.data.conditions.throttling_rate }}</span>
              </dd>
              <template v-if="snap.data.conditions.user_note"><dt class="text-xs text-muted">Note</dt><dd>{{ snap.data.conditions.user_note }}</dd></template>
            </dl>
          </Section>

          <Section hid="h-validation" title="Validation" card>
            <template #badges><StatusBadge :status="snap.validation_status" /></template>
            <div class="overflow-x-auto"><IssueList :issues="snap.validation.issues ?? []" /></div>
          </Section>

          <Section hid="h-obs" :title="`Observations (${observations.length})`" card>
            <template #actions>
              <select v-model="category" class="input w-40" aria-label="Filter by category">
                <option value="">All categories</option>
                <option v-for="c in CATEGORIES" :key="c" :value="c">{{ c }}</option>
              </select>
              <select v-model="status" class="input w-40" aria-label="Filter by status">
                <option value="">All statuses</option>
                <option v-for="s in STATUSES" :key="s" :value="s">{{ s }}</option>
              </select>
            </template>
            <!-- the value column capped, so Method and Note stay in view -->
            <div v-roving class="tbl-scroll -mx-4 -mb-4 max-h-[40vh] rounded-b-xl">
              <table class="tbl tbl-dense">
                <thead><tr><th>Parameter</th><th>Device value</th><th>Status</th><th>Source</th><th>Method</th><th>Note</th></tr></thead>
                <tbody>
                  <tr v-for="o in observations" :key="`${o.category}.${o.name}`">
                    <td class="font-mono text-xs whitespace-nowrap">{{ o.category }}.{{ o.name }}</td>
                    <td><div class="max-w-48"><TruncText :text="show(o.value)" :full="full(o.value).slice(0, 4000)" mono copy class="text-xs" /></div></td>
                    <td><StatusBadge :status="o.status" /></td>
                    <td class="text-xs">{{ o.source }}</td>
                    <td class="text-xs">{{ o.method }}</td>
                    <td class="min-w-48 text-xs text-muted">{{ o.note }}</td>
                  </tr>
                  <tr v-if="!observations.length"><td colspan="6" class="py-4 text-center text-muted">No observations match.</td></tr>
                </tbody>
              </table>
            </div>
          </Section>

          <Section hid="h-bench" :title="`Benchmarks (${snap.data.benchmarks.length})`" card>
            <div v-roving class="tbl-scroll -mx-4 -mb-4 max-h-[40vh] rounded-b-xl">
              <table class="tbl tbl-dense">
                <thead>
                  <tr>
                    <th>Benchmark</th><th class="text-right">Median ms</th><th class="text-right">p95 ms</th><th class="text-right">Min–max ms</th>
                    <th class="text-right">CV</th><th>Samples</th><th>Timing</th><th>Stability</th><th>Correct</th><th>Notes</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="b in snap.data.benchmarks" :key="b.name">
                    <td class="whitespace-nowrap"><TruncText :text="b.name" :full="b.description || undefined" mono class="text-xs" /> <span class="text-xs text-muted">v{{ b.version }}</span></td>
                    <td class="text-right">{{ fmtNum(b.stats?.median) }}</td>
                    <td class="text-right">{{ fmtNum(b.stats?.p95) }}</td>
                    <td class="text-right whitespace-nowrap">{{ fmtNum(b.stats?.min) }}–{{ fmtNum(b.stats?.max) }}</td>
                    <td class="text-right">{{ fmtNum(b.stats?.cv, 3) }}</td>
                    <td class="whitespace-nowrap">{{ b.samples.length }} (+{{ b.warmup }} warm-up)</td>
                    <td>{{ b.timing }}</td>
                    <td><StatusBadge :status="b.stability" /></td>
                    <td>{{ b.correct === null ? '—' : b.correct ? 'yes' : 'no' }}</td>
                    <td class="text-xs text-muted">{{ b.error || (b.outliers.length ? `${b.outliers.length} outliers` : '') }}</td>
                  </tr>
                  <tr v-if="!snap.data.benchmarks.length"><td colspan="10" class="py-4 text-center text-muted">No benchmarks were run for this snapshot.</td></tr>
                </tbody>
              </table>
            </div>
          </Section>

          <Section v-if="snap.data.errors.length" hid="h-errors" title="Collector errors" card>
            <ul class="space-y-0.5 font-mono text-xs">
              <li v-for="(e, n) in snap.data.errors" :key="n">{{ e.collector }}: {{ e.message }}</li>
            </ul>
          </Section>
        </template>
      </div>
      <div class="hidden min-[1440px]:block">
        <SectionIndex :key="index.length" :items="index" class="top-24" />
      </div>
    </div>
  </div>
  <p v-else-if="lab.devicesLoaded" class="text-muted">
    This device does not exist (deleted?). <RouterLink class="link" :to="{ name: 'lab-devices' }">All devices</RouterLink>
  </p>
  <p v-else class="text-muted">Loading…</p>
</template>

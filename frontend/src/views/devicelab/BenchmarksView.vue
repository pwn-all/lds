<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { api } from '../../api/client'
import type { LabCompare } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import BenchChart from './BenchChart.vue'
import { fmtNum, show } from './lab'

const MAX = 20 // the server's limit; the chart shows the first CHART_MAX (categorical colours), the table all
const CHART_MAX = 8
const lab = useDeviceLab()
const ui = useUi()
const picked = ref<string[]>([]) // in click order: the first is the baseline of the ratios
const result = shallowRef<LabCompare | null>(null)

const groups = computed(() =>
  lab.devices
    .map((d) => ({ device: d, snapshots: lab.snapshots.filter((s) => s.device_id === d.id) }))
    .filter((g) => g.snapshots.length),
)
const labels = computed(() => (result.value?.snapshots ?? []).map((s) => `${s.device_name} · ${fmtTime(s.captured_at)}`))
// One row per benchmark, one cell per snapshot in selection order (null: not measured there). The server's ratio base
// is the first snapshot with a median for that benchmark, not always the first selected.
const table = computed(() =>
  (result.value?.benchmarks ?? []).map((b) => {
    const cells = (result.value?.snapshots ?? []).map((s) => b.values.find((v) => v.snapshot_id === s.id) ?? null)
    return { ...b, cells, base: cells.findIndex((v) => !!v?.median) }
  }),
)
const chart = computed(() => (result.value ? { ...result.value, snapshots: result.value.snapshots.slice(0, CHART_MAX) } : null))

function toggle(id: string, on: boolean): void {
  picked.value = on ? [...picked.value, id] : picked.value.filter((x) => x !== id)
}

// A snapshot deleted meanwhile (here, in another tab or by a cascade) leaves the selection.
watch(
  () => lab.snapshotById,
  (ids) => {
    if (picked.value.some((id) => !ids.has(id))) picked.value = picked.value.filter((id) => ids.has(id))
  },
)
watch(picked, async (ids) => {
  if (ids.length < 2) return void (result.value = null)
  try {
    result.value = await api<LabCompare>('device-lab/compare', { query: { snapshot_ids: ids.join(',') } })
  } catch (e) {
    result.value = null // never a stale comparison next to another selection
    ui.error(e, 'Comparison failed')
  }
})
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Benchmarks" subtitle="Compare measured benchmark results of two or more snapshots">
      <template #help>
        <InfoTip label="Benchmarks">
          Only measured numbers are compared: each snapshot's own median and p95 in milliseconds (lower is faster) and the ratio of
          its median to the baseline's: the first selected snapshot that has that benchmark (marked in each row). Nothing is estimated or extrapolated; runs on different browsers, power states
          or with unstable results are not directly comparable — check stability and the measurement conditions.
        </InfoTip>
      </template>
    </PageHeader>

    <Section hid="h-pick" :title="`Snapshots (${picked.length} selected, up to ${MAX})`" card>
      <div class="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <fieldset v-for="g in groups" :key="g.device.id" class="min-w-0 space-y-1">
          <legend class="mb-1 font-semibold">{{ g.device.name }} <span class="text-xs font-normal text-muted">{{ g.device.platform }}</span></legend>
          <label v-for="s in g.snapshots" :key="s.id" class="flex flex-wrap items-center gap-2">
            <input
              type="checkbox"
              :checked="picked.includes(s.id)"
              :disabled="!picked.includes(s.id) && picked.length >= MAX"
              @change="toggle(s.id, ($event.target as HTMLInputElement).checked)"
            />
            {{ fmtTime(s.captured_at) }}
            <StatusBadge :status="s.validation_status" />
            <span v-if="picked[0] === s.id" class="chip">(first: baseline)</span>
          </label>
        </fieldset>
        <p v-if="!groups.length" class="text-muted">No snapshots yet.</p>
      </div>
    </Section>

    <div v-if="picked.length < 2" class="card empty">
      <span class="empty-icon"><Icon name="cpu" :size="20" /></span>
      <p class="text-muted">Select at least two snapshots.</p>
    </div>
    <template v-else-if="result">
      <Section hid="h-chart" title="Benchmark chart" card>
        <template #help>
          <InfoTip label="Benchmark chart">Log scale in ms, lower is faster. Solid bar: median; dashed extension: up to the p95. Hover a bar for its numbers.</InfoTip>
        </template>
        <BenchChart v-if="chart" :compare="chart" :labels="labels" />
        <p v-if="CHART_MAX < result.snapshots.length" class="hint">
          The chart shows the first {{ CHART_MAX }} snapshots; the table has all {{ result.snapshots.length }}.
        </p>
      </Section>

      <Section hid="h-table" title="Results (median / p95 ms, CV, stability, ratio to the baseline)" card>
        <div class="-mx-4 -mb-4 overflow-x-auto rounded-b-xl">
          <table class="tbl tbl-dense">
            <thead>
              <tr>
                <th>Benchmark</th>
                <th v-for="(l, i) in labels" :key="i">{{ l }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="b in table" :key="`${b.name}@${b.version}`">
                <td class="font-mono text-xs whitespace-nowrap">{{ b.name }} <span class="text-muted">v{{ b.version }}</span></td>
                <td v-for="(v, i) in b.cells" :key="i" class="text-xs whitespace-nowrap">
                  <span v-if="!v" class="text-muted">not measured</span>
                  <template v-else>
                    {{ fmtNum(v.median) }} / {{ fmtNum(v.p95) }} · cv {{ fmtNum(v.cv, 3) }}
                    <StatusBadge :status="v.stability" />
                    <span v-if="v.correct === false" class="text-danger"> wrong result</span>
                    <span class="ml-1 font-semibold">{{ v.ratio == null ? '' : `×${v.ratio.toFixed(2)}` }}</span>
                    <span v-if="i === b.base" class="text-muted"> baseline</span>
                  </template>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </Section>

      <Section hid="h-obs" title="Key observations (device values)" card>
        <div class="-mx-4 -mb-4 overflow-x-auto rounded-b-xl">
          <table class="tbl tbl-dense">
            <thead><tr><th>Parameter</th><th v-for="(l, i) in labels" :key="i">{{ l }}</th></tr></thead>
            <tbody>
              <tr v-for="o in result.observations" :key="`${o.category}.${o.name}`">
                <td class="font-mono text-xs whitespace-nowrap">{{ o.category }}.{{ o.name }}</td>
                <td v-for="v in o.values" :key="v.snapshot_id" class="font-mono text-xs break-all">
                  <template v-if="v.status === 'available' || v.status === 'user_declared'">{{ show(v.value, 80) }}</template>
                  <StatusBadge v-if="v.status !== 'available'" :status="v.status" />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </Section>
    </template>
  </div>
</template>

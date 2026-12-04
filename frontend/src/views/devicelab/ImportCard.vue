<script setup lang="ts">
import { ref, shallowRef } from 'vue'
import { api, formData } from '../../api/client'
import type { LabImportItem, LabImportResult } from '../../api/types'
import Field from '../../components/Field.vue'
import FilePicker from '../../components/FilePicker.vue'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import Section from '../../components/Section.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import TruncText from '../../components/TruncText.vue'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'

// Two steps: a dry run shows every item and what would happen to it, the user decides per item, then apply.
type Decision = 'copy' | 'replace' | 'skip'
const lab = useDeviceLab()
const ui = useUi()
const file = ref<File | null>(null)
const deviceId = ref('')
const decisions = ref<Record<string, Decision>>({})
const preview = shallowRef<LabImportResult | null>(null)
const applied = shallowRef<LabImportResult | null>(null) // the last apply: what happened to each item
const busy = ref(false)
const picker = ref<InstanceType<typeof FilePicker>>()

/** Choices per item; '' = the server's default (new: create; identical/conflict: skip). Snapshots are never replaced. */
function choices(it: LabImportItem): [string, string][] {
  if (it.action === 'invalid') return []
  if (it.action === 'new') return [['', 'create'], ['skip', 'skip']]
  const out: [string, string][] = [['', 'skip'], ['copy', 'copy (new id)']]
  if (it.action === 'conflict' && it.kind !== 'snapshot') out.push(['replace', 'replace the existing one'])
  return out
}

function post(mode: 'dry_run' | 'apply'): Promise<LabImportResult> {
  return api<LabImportResult>('device-lab/import', {
    method: 'POST',
    body: formData(file.value!, { mode, decisions: JSON.stringify(decisions.value), device_id: deviceId.value || null }),
  })
}

async function dryRun(): Promise<void> {
  if (!file.value) return
  busy.value = true
  try {
    preview.value = await post('dry_run')
  } catch (e) {
    preview.value = null
    ui.error(e, 'Import rejected')
  } finally {
    busy.value = false
  }
}

async function apply(): Promise<void> {
  busy.value = true
  try {
    const r = await post('apply')
    const c = r.counts
    ui.toast({ kind: 'success', title: 'Imported', message: `${c.created ?? 0} created, ${c.copied ?? 0} copied, ${c.replaced ?? 0} replaced, ${c.skipped ?? 0} skipped` })
    applied.value = r
    preview.value = null
    file.value = null
    decisions.value = {}
    picker.value?.clear()
    await lab.loadAll()
  } catch (e) {
    ui.error(e, 'Import failed')
  } finally {
    busy.value = false
  }
}

/** Where an imported item now lives (its new id when copied). */
function link(it: LabImportItem): { name: string; params: { id: string } } | null {
  if (it.result === 'skipped' || it.kind === 'snapshot') return null
  return { name: it.kind === 'device' ? 'lab-device' : 'lab-profile', params: { id: it.new_id ?? it.id } }
}
const emptyDevice = (it: LabImportItem) => it.kind === 'device' && it.result !== 'skipped' && lab.deviceById.get(it.new_id ?? it.id)?.snapshot_count === 0

function pick(e: Event): void {
  applied.value = null
  file.value = (e.target as HTMLInputElement).files?.[0] ?? null
  decisions.value = {}
  void dryRun()
}

function decide(id: string, value: string): void {
  const next = { ...decisions.value }
  if (value) next[id] = value as Decision
  else delete next[id]
  decisions.value = next
  void dryRun() // the planned results follow the decisions
}
</script>

<template>
  <Section hid="h-import" title="Import" card>
    <template #help>
      <InfoTip label="Import">
        <p>An export (.json), a bundle (.ldslab), a file saved by the capture page or a run of the capture service (with the
          microphone's latency of an older page).</p>
        <p>Nothing is executed; snapshots are never overwritten.</p>
      </InfoTip>
      <InfoTip kind="warn" label="Import">
        Imported snapshots are marked as imported because their hardware
        origin cannot be proven.
      </InfoTip>
    </template>
    <div class="space-y-4">
      <div class="grid gap-4 md:grid-cols-2">
        <Field label="File (.json, .ldslab)">
          <FilePicker ref="picker" accept=".json,.ldslab,application/json,application/zip" @change="pick" />
        </Field>
        <label class="block min-w-0">
          <span class="label">Device for a capture-page file</span>
          <select v-model="deviceId" class="input" @change="dryRun">
            <option value="">a new device (from the file)</option>
            <option v-for="d in lab.devices" :key="d.id" :value="d.id">{{ d.name }}</option>
          </select>
        </label>
      </div>

      <div v-if="preview" class="overflow-x-auto rounded-lg bg-low" role="status" aria-label="Import preview">
        <p class="flex items-center gap-1 px-3 py-2 font-semibold">
          Preview (dry run, nothing imported yet): {{ preview.kind }}
          <InfoTip label="Copied devices">
            A copied device gets only the snapshots that are created or copied with it; a skipped snapshot (for example one that is
            already here, identical) stays where it is. Choose "copy" for those snapshots too to have them under the new device.
          </InfoTip>
        </p>
        <table class="tbl tbl-dense">
          <thead><tr><th>Kind</th><th>Name</th><th>Id</th><th>Here</th><th>Validation</th><th>Decision</th><th>Planned</th><th>Warnings</th></tr></thead>
          <tbody>
            <tr v-for="it in preview.items" :key="`${it.kind}:${it.id}`">
              <td>{{ it.kind }}</td>
              <td>{{ it.name }}</td>
              <td><TruncText :text="it.id" mode="middle" mono copy class="text-xs" /></td>
              <td><StatusBadge :status="it.action" /></td>
              <td><StatusBadge v-if="it.validation_status" :status="it.validation_status" /></td>
              <td>
                <select
                  v-if="choices(it).length"
                  class="input w-48"
                  :aria-label="`Decision for ${it.kind} ${it.name}`"
                  :value="decisions[it.id] ?? ''"
                  :disabled="busy"
                  @change="decide(it.id, ($event.target as HTMLSelectElement).value)"
                >
                  <option v-for="[v, l] in choices(it)" :key="v" :value="v">{{ l }}</option>
                </select>
                <span v-else class="text-muted">skipped (invalid)</span>
              </td>
              <td>{{ it.result }}</td>
              <td>
                <InfoTip v-if="it.warnings.length" kind="warn" lazy :label="`Warnings of ${it.name}`" trigger-class="chip-caveat">
                  <template #trigger><Icon name="alert-triangle" :size="14" />{{ it.warnings.length }} warning{{ it.warnings.length === 1 ? '' : 's' }}</template>
                  {{ it.warnings.join('; ') }}
                </InfoTip>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div v-if="applied" class="overflow-x-auto rounded-lg bg-low" role="status" aria-label="Import result">
        <p class="px-3 py-2 font-semibold">Imported: {{ applied.kind }}</p>
        <table class="tbl tbl-dense">
          <thead><tr><th>Kind</th><th>Name</th><th>Result</th><th>Id here</th><th>Warnings</th></tr></thead>
          <tbody>
            <tr v-for="it in applied.items" :key="`${it.kind}:${it.id}`">
              <td>{{ it.kind }}</td>
              <td>
                <RouterLink v-if="link(it)" class="link" :to="link(it)!">{{ it.name }}</RouterLink>
                <template v-else>{{ it.name }}</template>
                <span v-if="emptyDevice(it)" class="chip-caveat ml-1.5">no snapshots: all of them were skipped</span>
              </td>
              <td>{{ it.result }}</td>
              <td>
                <span v-if="it.result === 'skipped'">—</span>
                <TruncText v-else :text="it.new_id ?? it.id" mode="middle" mono copy class="text-xs" />
              </td>
              <td>
                <InfoTip v-if="it.warnings.length" kind="warn" lazy :label="`Warnings of ${it.name}`" trigger-class="chip-caveat">
                  <template #trigger><Icon name="alert-triangle" :size="14" />{{ it.warnings.length }} warning{{ it.warnings.length === 1 ? '' : 's' }}</template>
                  {{ it.warnings.join('; ') }}
                </InfoTip>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <!-- the reason a disabled Apply waits stays visible -->
      <div class="flex flex-wrap items-center gap-3">
        <button class="btn btn-primary" :disabled="busy || !preview" @click="apply">Apply import</button>
        <span v-if="!preview && !busy" class="hint mt-0">Choose a file first: its preview comes before the import.</span>
      </div>
    </div>
  </Section>
</template>

<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import { api } from '../../api/client'
import Icon from '../../components/Icon.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import type { ValidationReport } from '../../../../capture/src/core/types'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import IssueList from './IssueList.vue'

const lab = useDeviceLab()
const ui = useUi()
const selected = ref<{ kind: 'snapshot' | 'profile' | 'file'; id: string; title: string } | null>(null)
const fileReport = shallowRef<ValidationReport | null>(null)
const busy = ref(false)
const fileInput = ref<HTMLInputElement>()

const report = computed<ValidationReport | null>(() => {
  const s = selected.value
  if (!s) return null
  if (s.kind === 'file') return fileReport.value
  if (s.kind === 'snapshot') return lab.snapshotById.get(s.id)?.validation ?? null
  return lab.profiles.find((p) => p.id === s.id)?.validation ?? null
})
const count = (r: ValidationReport | undefined, sev: string) => r?.summary?.[sev] ?? r?.issues?.filter((i) => i.severity === sev).length ?? 0

async function revalidate(kind: 'snapshot' | 'profile', id: string): Promise<void> {
  await api(`device-lab/${kind}s/${encodeURIComponent(id)}/validate`, { method: 'POST' })
}

async function run(job: () => Promise<void>, title: string): Promise<void> {
  busy.value = true
  try {
    await job()
  } catch (e) {
    ui.error(e, title)
  } finally {
    busy.value = false
    await Promise.all([lab.loadSnapshots(), lab.loadProfiles()]).catch(() => undefined)
  }
}

function revalidateAll(): Promise<void> {
  return run(async () => {
    for (const s of lab.snapshots) await revalidate('snapshot', s.id)
    for (const p of lab.profiles.filter((x) => !x.archived_at)) await revalidate('profile', p.id)
    ui.toast({ kind: 'success', title: 'Everything validated again' })
  }, 'Validation failed')
}

async function validateFile(): Promise<void> {
  const file = fileInput.value?.files?.[0]
  if (!file) return
  busy.value = true
  try {
    let doc: unknown
    try {
      doc = JSON.parse(await file.text())
    } catch {
      throw new Error(`${file.name} is not a JSON document`)
    }
    fileReport.value = await api<ValidationReport>('device-lab/validate', { method: 'POST', body: doc })
    selected.value = { kind: 'file', id: file.name, title: `${file.name} (not saved)` }
  } catch (e) {
    ui.error(e, 'Could not validate the file')
  } finally {
    busy.value = false
    if (fileInput.value) fileInput.value.value = ''
  }
}
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Configuration Validator" subtitle="Structure, logic, performance and apply checks of snapshots and configuration profiles">
      <input ref="fileInput" type="file" accept=".json,application/json" class="sr-only" tabindex="-1" aria-label="Snapshot file to validate" @change="validateFile" />
      <button class="btn" :disabled="busy" @click="fileInput?.click()"><Icon name="file-up" />Validate a file…</button>
      <button class="btn btn-tonal" :disabled="busy" @click="revalidateAll"><Icon name="refresh-cw" />Validate all again</button>
    </PageHeader>

    <div class="grid items-start gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
      <div class="min-w-0 space-y-4">
        <Section hid="h-vs" title="Snapshots" card>
          <div class="-mx-4 -mb-4 overflow-x-auto rounded-b-xl">
            <table class="tbl tbl-dense">
              <thead><tr><th>Snapshot</th><th>Status</th><th class="text-right">Errors</th><th class="text-right">Warnings</th><th>Checked</th><th><span class="sr-only">Actions</span></th></tr></thead>
              <tbody>
                <tr v-for="s in lab.snapshots" :key="s.id" :class="{ 'bg-accent-soft': selected?.id === s.id }">
                  <td>
                    <button class="link text-left" @click="selected = { kind: 'snapshot', id: s.id, title: lab.snapshotLabel(s.id) }">{{ lab.snapshotLabel(s.id) }}</button>
                    <span v-if="s.origin === 'import'" class="ml-1 text-xs text-muted">(imported)</span>
                  </td>
                  <td><StatusBadge :status="s.validation_status" /></td>
                  <td class="text-right">{{ count(s.validation, 'error') }}</td>
                  <td class="text-right">{{ count(s.validation, 'warning') }}</td>
                  <td class="text-xs whitespace-nowrap">{{ fmtTime(s.validation.checked_at) }}</td>
                  <td class="text-right">
                    <button class="btn btn-sm btn-text" :disabled="busy" :aria-label="`Validate ${lab.snapshotLabel(s.id)} again`" @click="run(() => revalidate('snapshot', s.id), 'Validation failed')">Revalidate</button>
                  </td>
                </tr>
                <tr v-if="!lab.snapshots.length"><td colspan="6" class="py-4 text-center text-muted">No snapshots.</td></tr>
              </tbody>
            </table>
          </div>
        </Section>

        <Section hid="h-vp" title="Configuration profiles" card>
          <div class="-mx-4 -mb-4 overflow-x-auto rounded-b-xl">
            <table class="tbl tbl-dense">
              <thead><tr><th>Profile</th><th>Status</th><th class="text-right">Errors</th><th class="text-right">Warnings</th><th>Checked</th><th><span class="sr-only">Actions</span></th></tr></thead>
              <tbody>
                <tr v-for="p in lab.profiles.filter((x) => !x.archived_at)" :key="p.id" :class="{ 'bg-accent-soft': selected?.id === p.id }">
                  <td><button class="link text-left" @click="selected = { kind: 'profile', id: p.id, title: p.name }">{{ p.name }}</button></td>
                  <td><StatusBadge :status="p.validation_status" /></td>
                  <td class="text-right">{{ count(p.validation, 'error') }}</td>
                  <td class="text-right">{{ count(p.validation, 'warning') }}</td>
                  <td class="text-xs whitespace-nowrap">{{ fmtTime(p.validation.checked_at) }}</td>
                  <td class="text-right">
                    <button class="btn btn-sm btn-text" :disabled="busy" :aria-label="`Validate ${p.name} again`" @click="run(() => revalidate('profile', p.id), 'Validation failed')">Revalidate</button>
                  </td>
                </tr>
                <tr v-if="!lab.profiles.length"><td colspan="6" class="py-4 text-center text-muted">No configuration profiles.</td></tr>
              </tbody>
            </table>
          </div>
        </Section>
      </div>

      <!-- a right column at >= 1280 px, below the lists otherwise; a region, never a sheet -->
      <Section v-if="selected" hid="h-issues" :title="`Issues: ${selected.title}`" card class="min-w-0 xl:sticky xl:top-0">
        <template #badges><StatusBadge v-if="report" :status="report.status" /></template>
        <IssueList v-if="report" :issues="report.issues ?? []" compact />
        <p v-if="report" class="pt-2 text-xs text-muted">Validator {{ report.validator_version }}, checked {{ fmtTime(report.checked_at) }}.</p>
      </Section>
      <div v-else class="card empty">
        <span class="empty-icon"><Icon name="shield" :size="20" /></span>
        <p class="text-muted">Select a snapshot or profile to see its issues, or validate an unsaved capture file.</p>
      </div>
    </div>
  </div>
</template>

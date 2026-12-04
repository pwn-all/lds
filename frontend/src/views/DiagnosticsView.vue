<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { BrowserDiagnostics, DoctorReport, ReportFull, ReportSummary } from '../api/types'
import CapabilityTable from '../components/CapabilityTable.vue'
import EmptyState from '../components/EmptyState.vue'
import Icon from '../components/Icon.vue'
import Modal from '../components/Modal.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { useCatalog } from '../stores/catalog'
import { useProfiles } from '../stores/profiles'
import { useUi } from '../stores/ui'
import { downloadJson, fmtTime } from '../util'
import BrowserReport from './diagnostics/BrowserReport.vue'
import DoctorChecks from './diagnostics/DoctorChecks.vue'

const catalog = useCatalog()
const profiles = useProfiles()
const ui = useUi()
const doctor = ref<DoctorReport | null>(null)
const running = ref(false)
const reports = ref<ReportSummary[]>([])
const viewing = ref<ReportFull | null>(null)
const capsBad = computed(() => catalog.capabilities.filter((c) => c.status !== 'AVAILABLE').length)

async function loadReports(): Promise<void> {
  reports.value = await api<ReportSummary[]>('diagnostics/reports')
}

async function runDoctor(): Promise<void> {
  running.value = true
  try {
    doctor.value = await api<DoctorReport>('diagnostics')
    await loadReports()
  } catch (e) {
    ui.error(e, 'Doctor failed')
  } finally {
    running.value = false
  }
}

async function fetchReport(id: string): Promise<ReportFull | null> {
  try {
    return await api<ReportFull>(`diagnostics/reports/${encodeURIComponent(id)}`)
  } catch (e) {
    ui.error(e, 'Could not load the report')
    return null
  }
}

async function view(r: ReportSummary): Promise<void> {
  viewing.value = await fetchReport(r.id)
}

async function exportReport(r: ReportSummary): Promise<void> {
  const full = await fetchReport(r.id)
  if (full) downloadJson(`lds-${full.kind}-report-${full.id}.json`, full)
}

const target = (r: ReportSummary): string =>
  r.target_type === 'profile' && r.target_id ? (profiles.byId.get(r.target_id)?.name ?? r.target_id) : (r.target_id ?? 'host')

onMounted(() => {
  Promise.all([loadReports(), catalog.loadCapabilities()]).catch((e: unknown) => ui.error(e, 'Diagnostics'))
  if (!profiles.items.length) profiles.load().catch(() => undefined)
})
</script>

<template>
  <div class="page space-y-6">
    <PageHeader title="Diagnostics" subtitle="Host self-check, capabilities and saved reports">
      <button class="btn btn-primary" :disabled="running" @click="runDoctor">{{ running ? 'Running doctor…' : 'Run doctor' }}</button>
    </PageHeader>

    <Section v-if="doctor" hid="h-doctor" title="Doctor" card>
      <template #badges><StatusBadge :status="doctor.status" /></template>
      <DoctorChecks :report="doctor" />
    </Section>

    <!-- remounted when the capabilities arrive, so it opens by itself when one of them is not available -->
    <Section
      :key="String(capsBad > 0)"
      hid="h-caps"
      :title="`Capabilities on this host (${catalog.hostOs})`"
      card
      collapsible
      :default-open="capsBad > 0"
      :summary="`${catalog.capabilities.length - capsBad} available · ${capsBad} unavailable`"
    >
      <div class="tbl-scroll -mx-4 -mb-4 rounded-b-xl"><CapabilityTable class="tbl-dense" :capabilities="catalog.capabilities" /></div>
    </Section>

    <Section hid="h-reports" title="Saved reports" card>
      <div class="-mx-4 -mb-4 overflow-x-auto">
        <table class="tbl tbl-dense">
          <thead><tr><th>Created</th><th>Kind</th><th>Target</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>
            <tr v-for="r in reports" :key="r.id">
              <td class="whitespace-nowrap">{{ fmtTime(r.created_at) }}</td>
              <td>{{ r.kind }}</td>
              <td>{{ target(r) }}</td>
              <td><StatusBadge :status="r.status" /></td>
              <td class="whitespace-nowrap">
                <button class="btn btn-text btn-sm" @click="view(r)">View</button>
                <button class="btn btn-text btn-sm" @click="exportReport(r)">Export JSON</button>
              </td>
            </tr>
            <tr v-if="!reports.length"><td colspan="5"><EmptyState icon="stethoscope" title="No reports yet" /></td></tr>
          </tbody>
        </table>
      </div>
    </Section>

    <Modal v-if="viewing" :title="`${viewing.kind} report — ${fmtTime(viewing.created_at)}`" size="xl" @close="viewing = null">
      <DoctorChecks v-if="viewing.kind === 'doctor'" :report="viewing.data as DoctorReport" />
      <BrowserReport v-else-if="viewing.kind === 'browser'" :report="viewing.data as BrowserDiagnostics" />
      <pre v-else class="overflow-auto font-mono text-xs">{{ JSON.stringify(viewing.data, null, 2) }}</pre>
      <template #footer>
        <button class="btn btn-text" @click="viewing = null">Close</button>
        <button class="btn btn-tonal" @click="downloadJson(`lds-${viewing.kind}-report-${viewing.id}.json`, viewing)"><Icon name="download" />Export JSON</button>
      </template>
    </Modal>
  </div>
</template>

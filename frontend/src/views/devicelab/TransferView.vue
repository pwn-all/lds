<script setup lang="ts">
import { computed, ref } from 'vue'
import { apiBlob } from '../../api/client'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import Section from '../../components/Section.vue'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { downloadBlob } from '../../util'
import FontLibraryCard from './FontLibraryCard.vue'
import ImportCard from './ImportCard.vue'
import LanCaptureCard from './LanCaptureCard.vue'

const lab = useDeviceLab()
const ui = useUi()
const devices = ref<string[]>([])
const snapshots = ref<string[]>([])
const profiles = ref<string[]>([])
const busy = ref(false)
const activeProfiles = computed(() => lab.profiles.filter((p) => !p.archived_at))
const stamp = () => new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15)

async function download(title: string, name: string, job: () => Promise<Blob>): Promise<void> {
  busy.value = true
  try {
    downloadBlob(name, await job())
  } catch (e) {
    ui.error(e, title) // 413 for a bundle over the import limits, 409 when the capture page is not built
  } finally {
    busy.value = false
  }
}

const bundle = () =>
  download('Bundle not exported', `lds-device-lab-${stamp()}.ldslab`, () =>
    apiBlob('device-lab/export/bundle', { method: 'POST', body: { device_ids: devices.value, snapshot_ids: snapshots.value, profile_ids: profiles.value } }),
  )
const capturePage = () => download('Capture page not available', 'lds-capture.html', () => apiBlob('device-lab/capture-page'))
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Import / Export" subtitle="Move devices, snapshots and profiles between LDS installations; capture other devices" />

    <ImportCard />

    <Section hid="h-bundle" title="Export a bundle (.ldslab)" card>
      <template #help>
        <InfoTip label="Export a bundle">
          A device brings all its snapshots and the profiles built on them; a single snapshot brings its device record; a profile
          brings the snapshots it uses and their devices.
        </InfoTip>
      </template>
      <div class="grid gap-4 md:grid-cols-3">
        <fieldset class="min-w-0 space-y-1">
          <legend class="label mb-1">Devices</legend>
          <label v-for="d in lab.devices" :key="d.id" class="flex items-center gap-2">
            <input v-model="devices" type="checkbox" :value="d.id" /> {{ d.name }} <span class="text-xs text-muted">({{ d.snapshot_count }})</span>
          </label>
          <p v-if="!lab.devices.length" class="text-muted">No devices.</p>
        </fieldset>
        <fieldset class="min-w-0 space-y-1">
          <legend class="label mb-1">Single snapshots</legend>
          <label v-for="s in lab.snapshots" :key="s.id" class="flex items-start gap-2">
            <input v-model="snapshots" type="checkbox" class="mt-0.5" :value="s.id" /> {{ lab.snapshotLabel(s.id) }}
          </label>
          <p v-if="!lab.snapshots.length" class="text-muted">No snapshots.</p>
        </fieldset>
        <fieldset class="min-w-0 space-y-1">
          <legend class="label mb-1">Configuration profiles</legend>
          <label v-for="p in activeProfiles" :key="p.id" class="flex items-center gap-2">
            <input v-model="profiles" type="checkbox" :value="p.id" /> {{ p.name }}
          </label>
          <p v-if="!activeProfiles.length" class="text-muted">No profiles.</p>
        </fieldset>
      </div>
      <div class="mt-4 flex flex-wrap items-center gap-3">
        <button class="btn btn-primary" :disabled="busy || (!devices.length && !snapshots.length && !profiles.length)" @click="bundle">
          <Icon name="download" />Download bundle
        </button>
        <span v-if="!busy && !devices.length && !snapshots.length && !profiles.length" class="hint mt-0">Select at least one device, snapshot or profile.</span>
      </div>
    </Section>

    <Section hid="h-capture-page" title="Capture page for another device" card>
      <template #help>
        <InfoTip label="Capture page">
          A single HTML file: open it on the device from its files (file://), scan, run benchmarks, export the JSON and import it
          here. Nothing is sent anywhere by the page.
        </InfoTip>
      </template>
      <button class="btn" :disabled="busy" @click="capturePage"><Icon name="download" />Download capture page</button>
    </Section>

    <LanCaptureCard />
    <FontLibraryCard />
  </div>
</template>

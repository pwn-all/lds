<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api } from '../../api/client'
import type { LabSnapshot } from '../../api/types'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import CapturePanel from '../../devicelab/CapturePanel.vue'
import type { DeviceSnapshotDoc } from '../../../../capture/src/core/types'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'

const lab = useDeviceLab()
const ui = useUi()
const route = useRoute()
const router = useRouter()
// Rescan from My Devices preselects the device; the component is reused when only the query changes.
const target = ref('')
watch(
  () => route.query.device,
  (d) => (target.value = typeof d === 'string' ? d : ''),
  { immediate: true },
)
const saving = ref(false)
const devices = computed(() => lab.devices.filter((d) => !d.archived_at || d.id === target.value))

async function save(doc: DeviceSnapshotDoc): Promise<void> {
  saving.value = true
  try {
    const s = await api<LabSnapshot>('device-lab/snapshots', {
      method: 'POST',
      body: target.value ? { device_id: target.value, doc } : { doc },
    })
    ui.toast({ kind: 'success', title: 'Snapshot saved', message: `Validation: ${s.validation_status}` })
    void router.push({ name: 'lab-device', params: { id: s.device_id }, query: { snapshot: s.id } })
  } catch (e) {
    ui.error(e, 'Snapshot not saved')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="Device Capture" subtitle="Scan this browser and run benchmarks, then save the snapshot to a device">
      <template #help>
        <InfoTip label="Device Capture">
          <p>
            This page measures the browser you are using right now. To capture another device (a phone, another computer), download the
            capture page or start a LAN capture on <RouterLink class="link" :to="{ name: 'lab-transfer' }">Import / Export</RouterLink>.
          </p>
        </InfoTip>
      </template>
      <RouterLink class="btn btn-text" :to="{ name: 'lab-transfer' }">Import / Export</RouterLink>
    </PageHeader>
    <CapturePanel>
      <template #actions="{ doc, busy }">
        <label class="flex items-center gap-2">
          <span class="text-xs text-muted">Save to</span>
          <select v-model="target" class="input w-56" aria-label="Save to device">
            <option value="">A new device (name and type above)</option>
            <option v-for="d in devices" :key="d.id" :value="d.id">{{ d.name }}</option>
          </select>
        </label>
        <button class="btn btn-primary" type="button" :disabled="busy || saving || !doc" @click="doc && save(doc)">
          {{ saving ? 'Saving…' : 'Save snapshot' }}
        </button>
      </template>
    </CapturePanel>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { api } from '../../api/client'
import type { LabDevice } from '../../api/types'
import ContextMenu from '../../components/ContextMenu.vue'
import Icon from '../../components/Icon.vue'
import type { MenuItem } from '../../components/menu'
import InfoTip from '../../components/InfoTip.vue'
import PageHeader from '../../components/PageHeader.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { useDeviceLab } from '../../stores/deviceLab'
import { useUi } from '../../stores/ui'
import { fmtTime } from '../../util'
import DeviceForm from './DeviceForm.vue'

const lab = useDeviceLab()
const ui = useUi()
const archived = ref(false)
const editing = ref<LabDevice | null | undefined>(undefined) // null: new device
const rows = computed(() => lab.devices.filter((d) => archived.value || !d.archived_at))
const menu = ref<{ d: LabDevice; x: number; y: number; anchor: HTMLElement } | null>(null)
function openMenu(d: LabDevice, e: MouseEvent): void {
  const el = e.currentTarget as HTMLElement
  const r = el.getBoundingClientRect()
  menu.value = menu.value?.d.id === d.id ? null : { d, x: r.right - 176, y: r.bottom + 4, anchor: el }
}
function closeMenu(): void {
  menu.value?.anchor.focus()
  menu.value = null
}
const menuItems = (d: LabDevice): MenuItem[] => [
  { label: d.archived_at ? 'Restore' : 'Archive', icon: d.archived_at ? 'rotate-ccw' : 'archive', action: () => void setArchived(d, !d.archived_at) },
  { label: 'Delete', icon: 'trash-2', danger: true, separator: true, action: () => void remove(d) },
]

async function setArchived(d: LabDevice, on: boolean): Promise<void> {
  try {
    await api(`device-lab/devices/${encodeURIComponent(d.id)}`, { method: 'PATCH', body: { archived: on } })
    await lab.loadDevices()
  } catch (e) {
    ui.error(e, on ? 'Device not archived' : 'Device not restored')
  }
}

async function remove(d: LabDevice): Promise<void> {
  const ok = await ui.confirm({
    title: `Delete device ${d.name}?`,
    message: `Its ${d.snapshot_count} snapshot(s) and the ${d.profile_ids.length} configuration profile(s) built from them are deleted too. This cannot be undone.`,
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  try {
    await api(`device-lab/devices/${encodeURIComponent(d.id)}`, { method: 'DELETE' })
    await lab.loadAll()
  } catch (e) {
    ui.error(e, 'Device not deleted') // 409: the message names the profiles that still use its snapshots
  }
}
</script>

<template>
  <div class="space-y-4">
    <PageHeader title="My Devices" subtitle="Your real devices and their measured snapshots">
      <template #help>
        <InfoTip label="My Devices">
          Rescan opens Device Capture for this browser; for another device, open the capture page on it (Import / Export) and import the result into the device.
        </InfoTip>
      </template>
      <label class="opt-label text-xs"><input v-model="archived" type="checkbox" /> Show archived</label>
      <RouterLink class="btn btn-text" :to="{ name: 'lab-capture' }">Capture this browser</RouterLink>
      <button class="btn btn-primary" @click="editing = null"><Icon name="plus" />Add device</button>
    </PageHeader>
    <div class="card overflow-x-auto">
      <table v-if="rows.length" class="tbl">
        <thead>
          <tr>
            <th>Name</th><th>Type</th><th>Platform (declared)</th><th class="text-right">Snapshots</th><th>Last measured</th><th>Validation</th>
            <th class="text-right">Profiles</th><th><span class="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="d in rows" :key="d.id">
            <td class="min-w-44">
              <RouterLink class="row-link" :to="{ name: 'lab-device', params: { id: d.id } }">{{ d.name }}</RouterLink>
              <span v-if="d.archived_at" class="chip ml-1.5">archived</span>
            </td>
            <td>{{ d.device_type }}</td>
            <td>{{ d.platform }}</td>
            <td class="text-right">{{ d.snapshot_count }}</td>
            <td class="whitespace-nowrap">{{ fmtTime(d.last_captured_at) }}</td>
            <td><StatusBadge v-if="d.last_validation_status" :status="d.last_validation_status" /><span v-else class="text-muted">—</span></td>
            <td class="text-right">{{ d.profile_ids.length }}</td>
            <td>
              <!-- Rescan, Edit and ⋯ (Archive or Restore, Delete): one line at every width, as the Profiles rows -->
              <div class="flex items-center justify-end gap-1 whitespace-nowrap">
                <RouterLink class="btn btn-sm btn-text" :to="{ name: 'lab-capture', query: { device: d.id } }" :aria-label="`Rescan ${d.name}`">Rescan</RouterLink>
                <button class="btn btn-sm btn-text" :aria-label="`Edit ${d.name}`" @click="editing = d">Edit</button>
                <button
                  class="btn btn-icon btn-sm"
                  aria-haspopup="menu"
                  :aria-expanded="menu?.d.id === d.id"
                  :aria-label="`More actions for ${d.name}`"
                  data-tip="More actions"
                  data-tip-end
                  @click="openMenu(d, $event)"
                >
                  <Icon name="more-horizontal" />
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else class="empty">
        <span class="empty-icon"><Icon name="smartphone" :size="20" /></span>
        <p class="text-sm font-semibold">No devices yet.</p>
        <p class="text-muted"><RouterLink class="link" :to="{ name: 'lab-capture' }">Capture this browser</RouterLink> or import a capture file.</p>
      </div>
    </div>
    <ContextMenu
      v-if="menu"
      :x="menu.x"
      :y="menu.y"
      :items="menuItems(menu.d)"
      :label="`Actions for ${menu.d.name}`"
      :anchor="menu.anchor"
      @close="closeMenu"
    />
    <DeviceForm v-if="editing !== undefined" :device="editing ?? undefined" @close="editing = undefined" />
  </div>
</template>

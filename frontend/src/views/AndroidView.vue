<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import type { AndroidDevice, AndroidSdk } from '../api/types'
import CapabilityTable from '../components/CapabilityTable.vue'
import EmptyState from '../components/EmptyState.vue'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import StatusBadge from '../components/StatusBadge.vue'
import { useCatalog } from '../stores/catalog'
import { useUi } from '../stores/ui'
import DeviceCreateDialog from './android/DeviceCreateDialog.vue'
import DevicePanel from './android/DevicePanel.vue'

const catalog = useCatalog()
const ui = useUi()
const devices = ref<AndroidDevice[]>([])
const sdk = ref<AndroidSdk | null>(null)
const selectedId = ref<string | null>(null)
const creating = ref(false)
const busy = ref<string | null>(null)
const selected = computed(() => devices.value.find((d) => d.id === selectedId.value))
const caps = computed(() => catalog.featuresOf('android.'))
// what the closed Capabilities section shows of itself
const capsSummary = computed(() => `${caps.value.filter((c) => c.status === 'AVAILABLE').length} of ${caps.value.length} available`)
const softwareCpu = computed(() => sdk.value?.accel_mode === 'software')
const accelProblem = computed(() => {
  const s = sdk.value
  if (!s || softwareCpu.value) return null
  if (s.accel_mode === 'unavailable') return s.accel_reason || 'hardware acceleration is not available'
  if (s.emulator?.accel_ok === false) return s.emulator.accel || 'hardware acceleration is not available'
  return s.kvm ? null : '/dev/kvm is missing'
})

async function loadDevices(): Promise<void> {
  devices.value = await api<AndroidDevice[]>('devices')
}
async function loadSdk(): Promise<void> {
  sdk.value = await api<AndroidSdk>('devices/sdk')
}

const path = (d: AndroidDevice, action = '') => `devices/${encodeURIComponent(d.id)}${action}`

async function act(d: AndroidDevice, label: string, run: () => Promise<unknown>): Promise<void> {
  busy.value = d.id
  try {
    await run()
  } catch (e) {
    ui.error(e, `${label} ${d.name} failed`)
  } finally {
    busy.value = null
    await loadDevices().catch(() => undefined)
  }
}
const start = (d: AndroidDevice) => act(d, 'Start', () => api(path(d, '/start'), { method: 'POST', query: { wait: false } }))
const stop = (d: AndroidDevice) => act(d, 'Stop', () => api(path(d, '/stop'), { method: 'POST' }))

async function remove(d: AndroidDevice): Promise<void> {
  const ok = await ui.confirm({
    title: `Delete device ${d.name}?`,
    message: `The AVD ${d.avd_name} and all its data (apps, snapshots) are deleted.`,
    confirmLabel: 'Delete',
    danger: true,
  })
  if (ok) await act(d, 'Delete', () => api(path(d), { method: 'DELETE' }))
}

function created(d: AndroidDevice): void {
  creating.value = false
  selectedId.value = d.id
  void loadDevices()
}

// device.status carries the new state; created/deleted only ids: reload the short list.
let timer: ReturnType<typeof setTimeout> | undefined
const off = onEvent((e) => {
  if (e.type === 'device.status') {
    devices.value = devices.value.map((d) => (d.id === e.id ? { ...d, status: e.status, status_reason: e.reason } : d))
  }
  if (e.type === 'device.status' || e.type === 'device.created' || e.type === 'device.deleted' || e.type === 'ws.resync') {
    clearTimeout(timer) // a status change also changes the console port and adb serial
    timer = setTimeout(() => void loadDevices().catch(() => undefined), 200)
  }
})

onMounted(() => {
  Promise.all([loadDevices(), loadSdk(), catalog.loadCapabilities()]).catch((e: unknown) => ui.error(e, 'Android'))
})
onBeforeUnmount(() => {
  off()
  clearTimeout(timer)
})
</script>

<template>
  <div class="page space-y-4">
    <PageHeader title="Android" subtitle="Real Android systems in the Android Emulator (AVD); each device is a VM">
      <template v-if="softwareCpu" #meta>
        <InfoTip label="Software emulation (no KVM)" kind="warn" trigger-class="chip-caveat">
          <template #trigger><Icon name="alert-triangle" :size="14" />Software emulation (no KVM)</template>
          Android uses software CPU emulation when KVM is unavailable. Startup, input and app installs can take longer.
          Saving and loading emulator snapshots requires KVM.
        </InfoTip>
      </template>
      <button class="btn btn-primary" @click="creating = true">New device</button>
    </PageHeader>

    <div v-if="accelProblem" class="note note-danger flex gap-3" role="alert">
      <Icon name="alert-octagon" :size="20" class="mt-0.5 text-danger" />
      <div>
        <p class="font-semibold">Android devices cannot start on this host</p>
        <p class="mt-0.5">{{ accelProblem }}</p>
        <p class="mt-0.5 text-xs">
          Enable KVM or set <code>LDS_ANDROID_SOFTWARE_FALLBACK=1</code> on the server to allow slow software emulation.
        </p>
      </div>
    </div>

    <Section hid="h-devices" title="Devices" card>
      <div class="tbl-flush -mx-4 -mb-4 overflow-x-auto rounded-b-xl">
        <table class="tbl" aria-label="Android devices">
          <thead><tr><th>Name</th><th>AVD</th><th>System image</th><th>Status</th><th>Actions</th></tr></thead>
          <tbody>
            <tr v-for="d in devices" :key="d.id" :class="{ 'bg-accent-soft': d.id === selectedId }" @click="selectedId = d.id">
              <td class="font-medium">
                <button class="text-left hover:underline" :aria-pressed="d.id === selectedId" @click.stop="selectedId = d.id">{{ d.name }}</button>
              </td>
              <td class="font-mono text-xs">{{ d.avd_name }}</td>
              <td class="font-mono text-xs">{{ d.system_image.replace('system-images;', '') }}</td>
              <td class="max-w-80">
                <StatusBadge :status="d.status" />
                <span v-if="d.status_reason" class="mt-0.5 block text-xs text-muted">{{ d.status_reason }}</span>
              </td>
              <td class="whitespace-nowrap" @click.stop>
                <button
                  v-if="d.status === 'running' || d.status === 'starting'"
                  class="btn btn-sm"
                  :disabled="busy === d.id"
                  :aria-label="`Stop ${d.name}`"
                  @click="stop(d)"
                >
                  Stop
                </button>
                <button v-else class="btn btn-sm" :disabled="busy === d.id || d.status === 'stopping'" :aria-label="`Start ${d.name}`" @click="start(d)">
                  Start
                </button>
                <button
                  class="btn btn-text btn-sm danger ml-1"
                  :disabled="busy === d.id || ['running', 'starting', 'stopping'].includes(d.status)"
                  :aria-label="`Delete ${d.name}`"
                  @click="remove(d)"
                >
                  Delete
                </button>
              </td>
            </tr>
            <tr v-if="!devices.length">
              <td colspan="5">
                <!-- the header's New device is the one create action -->
                <EmptyState icon="smartphone" title="No devices yet." text="Create one with New device." />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </Section>

    <DevicePanel v-if="selected" :key="selected.id" :device="selected" @close="selectedId = null" />

    <Section hid="h-sdk" title="Android SDK" card>
      <dl v-if="sdk" class="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1.5">
        <dt class="text-muted">SDK path</dt><dd class="font-mono text-xs break-all">{{ sdk.sdk ?? 'not found' }}</dd>
        <template v-if="sdk.tools">
          <dt class="text-muted">Tools</dt>
          <dd class="flex flex-wrap gap-x-3 gap-y-1">
            <span v-for="(ok, tool) in sdk.tools" :key="tool" class="inline-flex items-center gap-1"><StatusBadge :status="ok ? 'ok' : 'missing'" /> {{ tool }}</span>
          </dd>
        </template>
        <dt class="text-muted">Emulator</dt><dd>{{ sdk.emulator?.installed ? (sdk.emulator.version ?? 'installed') : 'not installed' }}</dd>
        <dt class="text-muted">Acceleration</dt>
        <dd><StatusBadge :status="accelProblem ? 'failed' : softwareCpu ? 'warning' : 'ok'" /> {{ softwareCpu ? 'Software CPU emulation' : sdk.emulator?.accel || (sdk.kvm ? 'KVM present' : 'no /dev/kvm') }}</dd>
        <dt class="text-muted">Webcams</dt><dd>{{ sdk.emulator?.webcams?.map((w) => `${w.name} (${w.device})`).join(', ') || 'none listed' }}</dd>
        <dt class="text-muted">System images</dt>
        <dd>
          <ul>
            <li v-for="i in sdk.system_images ?? []" :key="i.package" class="font-mono text-xs">{{ i.package.replace('system-images;', '') }} <span class="text-muted">r{{ i.revision }}</span></li>
            <li v-if="!sdk.system_images?.length" class="text-muted">none installed</li>
          </ul>
        </dd>
      </dl>
      <p v-else class="text-muted">Loading…</p>
    </Section>

    <Section hid="h-android-caps" title="Capabilities (android.*)" card collapsible :default-open="false" :summary="capsSummary" class="[&:has(>div[hidden])>header]:mb-0 [&:has(>div[hidden])>header]:border-b-0 [&:has(>div[hidden])>header]:pb-0">
      <div class="overflow-x-auto"><CapabilityTable class="tbl-dense" :capabilities="caps" /></div>
    </Section>

    <DeviceCreateDialog v-if="creating" :sdk="sdk" @close="creating = false" @created="created" />
  </div>
</template>

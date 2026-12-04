<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { api, apiBlob } from '../../api/client'
import type { AndroidDevice } from '../../api/types'
import Icon from '../../components/Icon.vue'
import InfoTip from '../../components/InfoTip.vue'
import StatusBadge from '../../components/StatusBadge.vue'
import { nextTab } from '../../components/tabs'
import { useUi } from '../../stores/ui'
import { downloadBlob } from '../../util'
import DeviceApps from './DeviceApps.vue'
import DeviceControls from './DeviceControls.vue'
import DeviceScreen from './DeviceScreen.vue'
import DeviceSnapshots from './DeviceSnapshots.vue'

const props = defineProps<{ device: AndroidDevice }>()
const emit = defineEmits<{ close: [] }>()
const ui = useUi()
const TABS = ['Screen', 'Controls', 'Snapshots', 'Apps', 'Logcat'] as const
const tab = ref<(typeof TABS)[number]>('Screen')
function onTabKey(e: KeyboardEvent): void {
  const next = nextTab(e, TABS, tab.value)
  if (!next) return
  tab.value = next
  void nextTick(() => document.getElementById(`device-tab-${next}`)?.focus())
}
const running = computed(() => props.device.status === 'running')
const base = computed(() => `devices/${encodeURIComponent(props.device.id)}`)
const shooting = ref(false)
const rotating = ref(false)
const recording = ref(false)
const logcat = ref('')

async function input(body: Record<string, unknown>): Promise<void> {
  try {
    await api(`${base.value}/input`, { method: 'POST', body })
  } catch (e) {
    ui.error(e, 'Input failed')
  }
}
const key = (k: string) => input({ type: 'key', key: k })
async function rotate(): Promise<void> {
  rotating.value = true // one at a time: a rotate reads the orientation, then sets it
  await input({ type: 'rotate', quarter_turns: 1 }) // relative to the current orientation
  rotating.value = false
}

async function screenshot(): Promise<void> {
  shooting.value = true
  try {
    downloadBlob(`${props.device.name}-screen.png`, await apiBlob(`${base.value}/screen.png`))
  } catch (e) {
    ui.error(e, 'Screenshot failed')
  } finally {
    shooting.value = false
  }
}

async function record(): Promise<void> {
  recording.value = true
  try {
    downloadBlob(`${props.device.name}-screen.webm`, await apiBlob(`${base.value}/record`, { method: 'POST', query: { seconds: 10 } }))
  } catch (e) {
    ui.error(e, 'Recording failed')
  } finally {
    recording.value = false
  }
}

async function loadLogcat(): Promise<void> {
  try {
    logcat.value = (await api<{ log: string }>(`${base.value}/logcat`, { query: { lines: 300 } })).log
  } catch (e) {
    ui.error(e, 'Could not read logcat')
  }
}
watch([tab, running], ([t, r]) => {
  if (t === 'Logcat' && r) void loadLogcat()
})
</script>

<template>
  <section class="card" :aria-label="`Device ${device.name}`">
    <header class="flex flex-wrap items-center gap-x-2 gap-y-1 px-4 pt-3 pb-2">
      <h2 class="text-base font-semibold">{{ device.name }}</h2>
      <StatusBadge :status="device.status" :reason="device.status_reason" />
      <span class="text-xs text-muted">{{ device.adb_serial ?? 'no adb serial' }} · {{ device.config.device }} · {{ device.config.ram_mb }} MiB · {{ device.config.cores }} cores</span>
      <span class="flex-1" />
      <button class="btn btn-icon" aria-label="Close device panel" data-tip="Close device panel" @click="emit('close')"><Icon name="x" /></button>
    </header>

    <div v-if="!running" class="empty border-t border-line" role="status">
      <span class="empty-icon"><Icon name="smartphone" :size="20" /></span>
      <p class="flex items-center gap-1 font-medium">
        Device controls need a running emulator — this device is {{ device.status }}.
        <InfoTip label="Device controls">
          Screen, input, sensors, battery, network shaping, SMS/call simulation, snapshots, apps, logcat and recordings
          become available once the device has booted.
        </InfoTip>
      </p>
      <p v-if="device.status_reason" class="text-danger">{{ device.status_reason }}</p>
    </div>

    <template v-else>
      <div role="tablist" aria-label="Device sections" class="tabs px-3" @keydown="onTabKey">
        <button
          v-for="t in TABS"
          :id="`device-tab-${t}`"
          :key="t"
          role="tab"
          :tabindex="tab === t ? 0 : -1"
          :aria-selected="tab === t"
          :aria-controls="tab === t ? 'device-panel' : undefined"
          @click="tab = t"
        >
          {{ t }}
        </button>
      </div>
      <div id="device-panel" class="p-4" role="tabpanel" :aria-labelledby="`device-tab-${tab}`">
        <div v-if="tab === 'Screen'" class="flex flex-wrap gap-4">
          <div class="min-w-80 flex-1"><DeviceScreen :device-id="device.id" /></div>
          <div class="flex w-40 flex-col gap-1.5">
            <button class="btn btn-sm justify-start" @click="key('home')">Home</button>
            <button class="btn btn-sm justify-start" @click="key('back')">Back</button>
            <button class="btn btn-sm justify-start" @click="key('app_switch')">App switch</button>
            <button class="btn btn-sm justify-start" @click="key('power')">Power</button>
            <button class="btn btn-sm justify-start" :disabled="rotating" @click="rotate"><Icon name="rotate-ccw" class="-scale-x-100" />Rotate 90°</button>
            <hr class="my-1.5 border-line" />
            <button class="btn btn-sm justify-start" :disabled="shooting" @click="screenshot"><Icon name="camera" />{{ shooting ? 'Taking screenshot…' : 'Screenshot' }}</button>
            <button class="btn btn-sm justify-start" :disabled="recording" @click="record">{{ recording ? 'Recording 10 s…' : 'Record 10 s' }}</button>
          </div>
        </div>
        <DeviceControls v-else-if="tab === 'Controls'" :device-id="device.id" />
        <DeviceSnapshots v-else-if="tab === 'Snapshots'" :device-id="device.id" :software-cpu="device.config.software_cpu" />
        <DeviceApps v-else-if="tab === 'Apps'" :device-id="device.id" />
        <div v-else class="space-y-2">
          <button class="btn btn-text btn-sm" @click="loadLogcat"><Icon name="refresh-cw" />Refresh (last 300 lines)</button>
          <pre class="max-h-[32rem] overflow-auto rounded-lg bg-low p-3 font-mono text-xs">{{ logcat || 'empty' }}</pre>
        </div>
      </div>
    </template>
  </section>
</template>

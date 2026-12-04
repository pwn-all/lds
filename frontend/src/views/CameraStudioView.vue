<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from '../api/client'
import type { Camera, CameraCheck } from '../api/types'
import CapabilityTable from '../components/CapabilityTable.vue'
import EmptyState from '../components/EmptyState.vue'
import Icon from '../components/Icon.vue'
import InfoTip from '../components/InfoTip.vue'
import PageHeader from '../components/PageHeader.vue'
import Section from '../components/Section.vue'
import StatusBadge from '../components/StatusBadge.vue'
import TruncText from '../components/TruncText.vue'
import { useCatalog } from '../stores/catalog'
import { useUi } from '../stores/ui'
import { fmtTime } from '../util'
import CameraCheckResult from './cameras/CameraCheckResult.vue'
import CameraForm from './cameras/CameraForm.vue'
import MediaLibraryCard from './cameras/MediaLibraryCard.vue'
import CameraPreview from './cameras/CameraPreview.vue'

const catalog = useCatalog()
const ui = useUi()
const selectedId = ref<string | null>(null)
const editing = ref<Camera | 'new' | null>(null)
const busy = ref<string | null>(null)
const checking = ref(false)
const selected = computed(() => (selectedId.value ? catalog.cameraById.get(selectedId.value) : undefined))
const caps = computed(() => catalog.featuresOf('camera.'))
const BACKEND_LABEL: Record<string, string> = {
  v4l2loopback: 'v4l2loopback',
  chromium_fake_capture: 'fake capture',
  host_device: 'host device',
}

const path = (c: Camera, action = '') => `cameras/${encodeURIComponent(c.id)}${action}`

async function act(c: Camera, label: string, run: () => Promise<unknown>): Promise<void> {
  busy.value = c.id
  try {
    await run()
    await catalog.loadCameras()
  } catch (e) {
    ui.error(e, `${label} ${c.name} failed`)
  } finally {
    busy.value = null
  }
}
const start = (c: Camera) => act(c, 'Start', () => api(path(c, '/start'), { method: 'POST' }))
const stop = (c: Camera) => act(c, 'Stop', () => api(path(c, '/stop'), { method: 'POST' }))
const pause = (c: Camera, paused: boolean) =>
  act(c, paused ? 'Pause' : 'Resume', () => api(path(c, '/pause'), { method: 'POST', query: { paused } }))

async function remove(c: Camera): Promise<void> {
  const ok = await ui.confirm({
    title: `Delete camera ${c.name}?`,
    message: 'The feed stops and its OS device (if any) is removed. Profiles or devices bound to it block the delete.',
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  await act(c, 'Delete', () => api(path(c), { method: 'DELETE' }))
  if (selectedId.value === c.id) selectedId.value = null
}

async function check(c: Camera): Promise<void> {
  checking.value = true
  try {
    await api<CameraCheck>(path(c, '/check'), { method: 'POST' })
    await catalog.loadCameras() // the result is stored as last_check
  } catch (e) {
    ui.error(e, 'Camera check failed')
  } finally {
    checking.value = false
  }
}

const running = (c: Camera) => c.status === 'running' || c.status === 'paused'
const startable = (c: Camera) => c.status === 'stopped' || c.status === 'error'

function saved(c: Camera): void {
  editing.value = null
  selectedId.value = c.id
}

onMounted(() => {
  Promise.all([catalog.loadCameras(), catalog.loadCapabilities()]).catch((e: unknown) => ui.error(e, 'Camera Studio'))
})
</script>

<template>
  <div class="page flex flex-col gap-4">
    <PageHeader title="Camera Studio" subtitle="Virtual cameras that profiles and Android devices use as their webcam">
      <button class="btn btn-primary" @click="editing = 'new'">New camera</button>
    </PageHeader>

    <!-- closed by default; its chips are the summary of what the host offers -->
    <Section hid="h-cam-backends" title="Backends on this host:" :level="3" card collapsible :default-open="false" class="[&:has(>div[hidden])>header]:mb-0 [&:has(>div[hidden])>header]:border-b-0 [&:has(>div[hidden])>header]:pb-0">
      <template #badges>
        <span v-for="c in caps" :key="c.feature" class="inline-flex items-center gap-1 text-xs">
          {{ c.feature.replace('camera.', '') }} <StatusBadge :status="c.status" :reason="c.reason || null" :of="c.feature.replace('camera.', '')" />
        </span>
      </template>
      <div class="overflow-x-auto"><CapabilityTable class="tbl-dense" :capabilities="caps" /></div>
    </Section>

    <!-- the detail panel is a right column at >= 1280 px and stacks below the table otherwise -->
    <div class="flex flex-col gap-4 xl:flex-row xl:items-start">
      <div class="card min-w-0 flex-1 overflow-x-auto">
        <table class="tbl" aria-label="Cameras">
          <thead>
            <tr><th>Internal name</th><th>OS device name</th><th>Backend</th><th>Status</th><th>Device path</th><th>Actions</th></tr>
          </thead>
          <tbody>
            <tr v-for="c in catalog.cameras" :key="c.id" :class="{ 'bg-accent-soft': c.id === selectedId }" @click="selectedId = c.id">
              <td class="font-medium">
                <button class="text-left hover:underline" :aria-pressed="c.id === selectedId" @click.stop="selectedId = c.id">{{ c.name }}</button>
              </td>
              <td>{{ c.backend === 'v4l2loopback' ? c.os_label : '—' }}</td>
              <td><span class="chip font-mono">{{ BACKEND_LABEL[c.backend] ?? c.backend }}</span></td>
              <td><StatusBadge :status="c.status" /></td>
              <td class="text-xs" @click.stop>
                <div class="max-w-36"><TruncText :text="c.device_path ?? '—'" mono copy /></div>
              </td>
              <td class="whitespace-nowrap" @click.stop>
                <button v-if="startable(c)" class="btn btn-sm" :disabled="busy === c.id" :aria-label="`Start ${c.name}`" @click="start(c)">Start</button>
                <button v-else class="btn btn-sm" :disabled="busy === c.id" :aria-label="`Stop ${c.name}`" @click="stop(c)">Stop</button>
                <button
                  v-if="running(c)"
                  class="btn btn-text btn-sm ml-1"
                  :disabled="busy === c.id"
                  :aria-label="`${c.status === 'paused' ? 'Resume' : 'Pause'} ${c.name}`"
                  @click="pause(c, c.status !== 'paused')"
                >
                  {{ c.status === 'paused' ? 'Resume' : 'Pause' }}
                </button>
              </td>
            </tr>
            <tr v-if="!catalog.cameras.length">
              <td colspan="6">
                <EmptyState icon="camera" title="No cameras yet." />
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <aside v-if="selected" class="card w-full shrink-0 space-y-6 p-4 xl:w-[420px]" :aria-label="`Camera ${selected.name}`">
        <div class="flex items-start gap-1">
          <div class="mr-auto min-w-0">
            <h2 class="text-base font-semibold">{{ selected.name }}</h2>
            <p class="text-xs text-muted">{{ selected.backend }} · {{ selected.settings.width }}×{{ selected.settings.height }} @ {{ selected.settings.fps }} fps</p>
          </div>
          <StatusBadge :status="selected.status" class="mt-1 mr-1" />
          <button class="btn btn-text btn-sm" :aria-label="`Edit ${selected.name}`" @click="editing = selected">Edit</button>
          <button class="btn btn-text btn-sm danger" :aria-label="`Delete ${selected.name}`" @click="remove(selected)">Delete</button>
          <button class="btn btn-icon" aria-label="Close details" data-tip="Close details" @click="selectedId = null"><Icon name="x" /></button>
        </div>

        <CameraPreview :camera="selected" />

        <Section hid="h-cam-compat" title="Compatibility" :level="3">
          <template v-if="selected.compatibility.visibility" #badges>
            <InfoTip label="Visibility" kind="warn" lazy trigger-class="chip-caveat">
              <template #trigger><Icon name="alert-triangle" :size="14" />Visibility</template>
              <p><b>Visibility:</b> {{ selected.compatibility.visibility }}</p>
            </InfoTip>
          </template>
          <dl class="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
            <dt class="text-muted">OS device name</dt><dd>{{ selected.compatibility.os_device_name ?? '—' }}</dd>
            <dt class="text-muted">Browser label</dt><dd>{{ selected.compatibility.browser_label ?? 'the physical device name' }}</dd>
            <dt class="text-muted">Real MediaStream</dt><dd>{{ selected.compatibility.real_mediastream ? 'yes' : 'no' }}</dd>
            <dt class="text-muted">Android bridge</dt><dd>{{ selected.compatibility.android_bridge ?? 'not possible' }}</dd>
          </dl>
        </Section>

        <Section hid="h-cam-check" title="What Chromium sees" :level="3">
          <template #actions>
            <button class="btn btn-tonal btn-sm" :disabled="checking || (selected.backend === 'v4l2loopback' && !running(selected))" @click="check(selected)">
              {{ checking ? 'Checking… (about 10 s)' : 'Check in Chromium' }}
            </button>
          </template>
          <p v-if="selected.backend === 'v4l2loopback' && !running(selected)" class="hint mt-0 mb-2">Start the camera first: the check opens the live device.</p>
          <p class="text-xs text-muted">
            Opens the camera in a throwaway headless Chromium and reports what getUserMedia delivers.
            {{ selected.last_check ? `Last result below (updated ${fmtTime(selected.updated_at)}).` : '' }}
          </p>
          <CameraCheckResult v-if="selected.last_check" :camera="selected" :check="selected.last_check" class="mt-4" />
        </Section>
      </aside>
    </div>

    <MediaLibraryCard />
    <CameraForm v-if="editing" :camera="editing === 'new' ? undefined : editing" @close="editing = null" @saved="saved" />
  </div>
</template>

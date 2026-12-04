// Reference data shared by several views: networks, cameras, device templates, browser builds, capabilities.
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api, ApiError } from '../api/client'
import { onEvent } from '../api/events'
import type { BrowserBuild, Camera, Capability, DeviceTemplate, Network } from '../api/types'

export const useCatalog = defineStore('catalog', () => {
  const networks = ref<Network[]>([])
  const cameras = ref<Camera[]>([])
  const templates = ref<DeviceTemplate[]>([])
  const builds = ref<BrowserBuild[]>([])
  const capabilities = ref<Capability[]>([])
  const hostOs = ref('')

  const networkById = computed(() => new Map(networks.value.map((n) => [n.id, n])))
  const cameraById = computed(() => new Map(cameras.value.map((c) => [c.id, c])))
  const templateById = computed(() => new Map(templates.value.map((t) => [t.id, t])))
  const buildById = computed(() => new Map(builds.value.map((b) => [b.id, b])))
  // what the server picks for a profile without its own build: the newest verified LDS build (stock ones never start)
  const defaultBuild = computed(() => builds.value.find((b) => b.available && b.lds_patch && !b.lds_patch.unverified))

  async function loadNetworks(): Promise<void> {
    networks.value = await api<Network[]>('networks')
  }
  async function loadCameras(): Promise<void> {
    try {
      cameras.value = await api<Camera[]>('cameras')
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 503)) throw e
      cameras.value = [] // camera subsystem absent on this platform
    }
  }
  async function loadTemplates(): Promise<void> {
    templates.value = await api<DeviceTemplate[]>('device-templates')
  }
  async function loadBuilds(): Promise<void> {
    builds.value = await api<BrowserBuild[]>('browser-builds')
  }
  async function loadCapabilities(): Promise<void> {
    const r = await api<{ host_os: string; capabilities: Capability[] }>('capabilities')
    capabilities.value = r.capabilities
    hostOs.value = r.host_os
  }
  async function loadAll(): Promise<void> {
    await Promise.all([loadNetworks(), loadCameras(), loadTemplates(), loadBuilds(), loadCapabilities()])
  }

  /** Capabilities of an optional subsystem ("android." / "camera."), empty when it is not installed. */
  function featuresOf(prefix: string): Capability[] {
    return capabilities.value.filter((c) => c.feature.startsWith(prefix))
  }

  // Events carry ids only: reload the (short) lists, debounced.
  const timers = new Map<() => Promise<void>, ReturnType<typeof setTimeout>>()
  function soon(load: () => Promise<void>): void {
    clearTimeout(timers.get(load))
    timers.set(load, setTimeout(() => void load().catch(() => undefined), 200))
  }
  onEvent((e) => {
    if (e.type.startsWith('network.')) soon(loadNetworks)
    else if (e.type.startsWith('camera.')) soon(loadCameras)
    else if (e.type === 'ws.resync') {
      soon(loadNetworks)
      soon(loadCameras)
    }
  })

  return {
    networks,
    cameras,
    templates,
    builds,
    capabilities,
    hostOs,
    networkById,
    cameraById,
    templateById,
    buildById,
    defaultBuild,
    loadNetworks,
    loadCameras,
    loadTemplates,
    loadBuilds,
    loadCapabilities,
    loadAll,
    featuresOf,
  }
})

// Device Lab lists shared by its pages: devices, snapshots and configuration (lab) profiles, archived ones included
// (pages filter). Events carry ids only, so the short lists reload, debounced.
import { defineStore } from 'pinia'
import { computed, ref, shallowRef } from 'vue'
import { api } from '../api/client'
import { onEvent } from '../api/events'
import type { LabDevice, LabList, LabProfile, LabSnapshot } from '../api/types'
import { fmtTime } from '../util'

export const useDeviceLab = defineStore('deviceLab', () => {
  // shallowRef: whole lists are replaced on reload (and deep Json types would make ref() unwrapping too deep)
  const devices = shallowRef<LabDevice[]>([])
  const snapshots = shallowRef<LabSnapshot[]>([])
  const profiles = shallowRef<LabProfile[]>([])
  const devicesLoaded = ref(false) // an empty list means "none" only after the first load

  const deviceById = computed(() => new Map(devices.value.map((d) => [d.id, d])))
  const snapshotById = computed(() => new Map(snapshots.value.map((s) => [s.id, s])))

  async function loadDevices(): Promise<void> {
    devices.value = (await api<LabList<LabDevice>>('device-lab/devices', { query: { archived: true } })).items
    devicesLoaded.value = true
  }
  async function loadSnapshots(): Promise<void> {
    snapshots.value = (await api<LabList<LabSnapshot>>('device-lab/snapshots')).items
  }
  async function loadProfiles(): Promise<void> {
    profiles.value = (await api<LabList<LabProfile>>('device-lab/profiles', { query: { archived: true } })).items
  }
  async function loadAll(): Promise<void> {
    await Promise.all([loadDevices(), loadSnapshots(), loadProfiles()])
  }

  /** "Device name · captured at" for pickers and tables. */
  function snapshotLabel(id: string | null | undefined): string {
    const s = id ? snapshotById.value.get(id) : undefined
    if (!s) return id ? `missing snapshot ${id.slice(0, 8)}` : '—'
    return `${deviceById.value.get(s.device_id)?.name ?? 'unknown device'} · ${fmtTime(s.captured_at)}`
  }

  const timers = new Map<() => Promise<void>, ReturnType<typeof setTimeout>>()
  function soon(load: () => Promise<void>): void {
    clearTimeout(timers.get(load))
    timers.set(load, setTimeout(() => void load().catch(() => undefined), 200))
  }
  onEvent((e) => {
    if (e.type === 'ws.resync') return soon(loadAll)
    if (e.type !== 'device_lab.changed') return
    // Deleting a device or snapshot cascades to profiles; counts and profile ids live on the device rows.
    if (e.entity === 'device' || e.entity === 'snapshot' || e.entity === 'profile') soon(loadAll)
  })

  return { devices, devicesLoaded, snapshots, profiles, deviceById, snapshotById, loadDevices, loadSnapshots, loadProfiles, loadAll, snapshotLabel }
})

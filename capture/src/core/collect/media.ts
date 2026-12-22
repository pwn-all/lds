// The session's own cameras and microphone for a verify run (CaptureApp), read as the public capture page
// (lds-capture, capture/src/app/session.ts) reads the device's once the person granted capture, in its shapes
// (lds.devicelab.resolve.camera_modes, camera_photos, microphone_view). Not in CATALOG: scanDevice also runs on the
// public page and offline, where capture needs the person's consent.
import { none, observe, probe, withTimeout } from './catalog'
import type { Observation } from '../types'

type Obj = Record<string, unknown>

const RES = [[640, 480], [1280, 720], [1920, 1080], [2560, 1440], [3840, 2160]] as const
const PHOTO = ['redEyeReduction', 'imageHeight', 'imageWidth', 'fillLightMode']
const UNGRANTED = none('unavailable', 'capture not granted to the page: a request would prompt')

const err = (e: unknown) => ({ name: (e as Error | null)?.name || 'Error', message: String((e as Error | null)?.message ?? e).slice(0, 300) })
// "Ivan's AirPods" -> "AirPods": the person's name is not device data
const clean = (l: string) => l.replace(/^.+?['’]s\s+/, '')
const pick = (o: Obj, keys: readonly string[]) => Object.fromEntries(keys.filter((k) => o[k] !== undefined).map((k) => [k, o[k]]))
// the device's ids are not kept
const bare = (o: object | undefined) => (o ? Object.fromEntries(Object.entries(o).filter(([k]) => k !== 'deviceId' && k !== 'groupId')) : null)
const stop = (s: MediaStream) => s.getTracks().forEach((t) => t.stop())

// LDS grants both when the page asks it (POST /capture, diagnostics/browser.py); never a prompt without it
async function granted(name: string): Promise<boolean> {
  try {
    return (await withTimeout(navigator.permissions.query({ name } as unknown as PermissionDescriptor), 3000)).state === 'granted'
  } catch {
    return false
  }
}

function gum(c: MediaStreamConstraints): Promise<MediaStream> {
  const p = navigator.mediaDevices.getUserMedia(c)
  // a stream that arrives after its timeout is stopped at once (the camera must not stay on)
  return withTimeout(p, 10000).catch((e: unknown) => {
    void p.then(stop, () => {})
    throw e
  })
}

interface ImageCaptureLike {
  getPhotoCapabilities(): Promise<Obj>
  getPhotoSettings(): Promise<Obj>
}

// A camera track as opened: its settings and capabilities, the screen's orientation and the window then, and
// ImageCapture's photo state (fields copied: older engines return interfaces, which JSON drops); Safari has none
async function camState(t: MediaStreamTrack): Promise<Obj> {
  const o: Obj = {
    settings: bare(t.getSettings()),
    capabilities: bare(t.getCapabilities?.()),
    screen_orientation: screen.orientation ? { type: screen.orientation.type, angle: screen.orientation.angle } : null,
    window_orientation: typeof window.orientation === 'number' ? window.orientation : null,
    inner: { width: innerWidth, height: innerHeight },
  }
  const IC = (window as unknown as { ImageCapture?: new (t: MediaStreamTrack) => ImageCaptureLike }).ImageCapture
  if (typeof IC !== 'function') return { ...o, photo: 'unsupported' }
  const plain = (x: unknown) => (Array.isArray(x) ? [...x] : x && typeof x === 'object' ? pick(x as Obj, ['min', 'max', 'step']) : x)
  try {
    const ic = new IC(t)
    const caps = await withTimeout(ic.getPhotoCapabilities(), 5000)
    const set = await withTimeout(ic.getPhotoSettings(), 5000)
    o.photo = { capabilities: Object.fromEntries(PHOTO.map((k) => [k, plain(caps[k])])), settings: pick(set, PHOTO) }
  } catch (e) {
    o.photo = { error: err(e) }
  }
  return o
}

/** capabilities.camera_modes, camera_default and microphone_modes; "unavailable" where the page was not granted
 * capture. The ladder keeps no measured frame rate: Device Lab reads only its settings. */
/** The scan's capabilities.media_devices listed again once capture is granted (a browser names no device before;
 * without names a camera has no facing), as the public capture page lists them after the person's consent: kind,
 * label, facing, groupId class (devices of one class share a groupId; numbered in list order, the ids not kept). */
async function relist(): Promise<Obj[]> {
  if (!(await granted('camera'))) return []
  const list: Obj[] = []
  const groups: string[] = []
  for (const d of await navigator.mediaDevices.enumerateDevices()) {
    const caps = 'getCapabilities' in d ? (d as InputDeviceInfo).getCapabilities() : null
    const facing = caps && Array.isArray(caps.facingMode) && caps.facingMode.length ? String(caps.facingMode[0]) : null
    if (d.groupId && !groups.includes(d.groupId)) groups.push(d.groupId)
    list.push({ kind: d.kind, label: d.label, facing: d.label ? facing : null, group: d.groupId ? groups.indexOf(d.groupId) : null })
  }
  return list
}

export async function mediaModes(scan: Observation[] = []): Promise<Observation[]> {
  // the runtime grants capture now, after the scan: its ICE candidates are those of a page without it, as the device's
  const nonce = new URLSearchParams(location.search).get('nonce') ?? ''
  if (nonce) await withTimeout(fetch(`/capture?nonce=${encodeURIComponent(nonce)}`, { method: 'POST' }), 15000).catch(() => undefined) // LDS's verify page only
  // the camera names and facing in capabilities.media_devices' row: written only by a list that came in time
  const listed = scan.find((o) => o.category === 'capabilities' && o.name === 'media_devices')
  const list = listed ? await withTimeout(relist(), 10000).catch(() => []) : []
  if (listed && list.some((d) => d.label)) {
    listed.value = JSON.parse(JSON.stringify(list)) as Observation['value']
    listed.note = 'listed again once the page was granted capture'
  }
  let mainId: string | undefined
  const modes = async () => {
    if (!(await granted('camera'))) return UNGRANTED
    const s = await gum({ video: { width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 30 } } })
    const vt = s.getVideoTracks()[0]!
    mainId = vt.getSettings().deviceId
    const main = { label: clean(vt.label), settings: bare(vt.getSettings()), capabilities: bare(vt.getCapabilities?.()), ladder: [] as Obj[] }
    try {
      for (const [w, h] of RES) {
        const requested = `${w}x${h}@60`
        try {
          await vt.applyConstraints({ width: { ideal: w }, height: { ideal: h }, frameRate: { ideal: 60 } })
          main.ladder.push({ requested, settings: pick(vt.getSettings() as Obj, ['width', 'height', 'frameRate', 'aspectRatio', 'resizeMode']) })
        } catch (e) {
          main.ladder.push({ requested, error: err(e) })
        }
      }
    } finally {
      stop(s) // many Android phones cannot open a second camera while one is live
    }
    const cameras: Obj[] = []
    for (const d of (await navigator.mediaDevices.enumerateDevices()).filter((x) => x.kind === 'videoinput').slice(0, 8)) {
      if (d.deviceId === mainId) {
        cameras.push({ label: clean(d.label), same_as_main: true })
        continue
      }
      try {
        const c = await gum({ video: { deviceId: { exact: d.deviceId } } })
        try {
          cameras.push({ label: clean(d.label), ...(await camState(c.getVideoTracks()[0]!)) })
        } finally {
          stop(c)
        }
      } catch (e) {
        cameras.push({ label: clean(d.label), error: err(e) })
      }
    }
    return { main, cameras }
  }
  // getUserMedia({video: true}) before any constraint, after the ladder's camera was closed
  const first = async () => {
    if (!(await granted('camera'))) return UNGRANTED
    const s = await gum({ video: true })
    const t = s.getVideoTracks()[0]!
    try {
      return { label: clean(t.label), same_as_main: t.getSettings().deviceId === mainId, ...(await camState(t)) }
    } finally {
      stop(s)
    }
  }
  const microphone = async () => {
    if (!(await granted('microphone'))) return UNGRANTED
    const s = await gum({ audio: true })
    const t = s.getAudioTracks()[0]!
    try {
      return { settings: bare(t.getSettings()), capabilities: bare(t.getCapabilities?.()) }
    } finally {
      stop(s)
    }
  }
  const src = 'getUserMedia(): getSettings(), getCapabilities()'
  return [
    await observe('capabilities', 'camera_modes',
      probe(`${src}, applyConstraints() 640x480..3840x2160`, modes, 'measurement', 60000)),
    await observe('capabilities', 'camera_default',
      probe('getUserMedia({video: true}): getSettings(), getCapabilities(), screen.orientation, ImageCapture', first)),
    await observe('capabilities', 'microphone_modes', probe(`${src} of the microphone track`, microphone)),
  ]
}

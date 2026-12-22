import { errText, none, ok, probe, withTimeout } from './catalog'
import { probes as globals } from './globals'
import { probes as mediaTypes } from './mediaTypes'
import { probes as surfaces } from './surfaces'
import { probes as system } from './system'
import type { Probes } from './catalog'
import type { Json } from '../types'

const VIDEO = [
  'video/mp4; codecs="avc1.42E01E"', 'video/mp4; codecs="avc1.4D401F"', 'video/mp4; codecs="avc1.640028"',
  'video/mp4; codecs="hvc1.1.6.L93.B0"', 'video/webm; codecs="vp8"', 'video/webm; codecs="vp9"',
  'video/mp4; codecs="vp09.00.10.08"', 'video/mp4; codecs="av01.0.05M.08"', 'video/webm; codecs="av01.0.05M.08"',
]
const AUDIO = [
  'audio/mp4; codecs="mp4a.40.2"', 'audio/mp4; codecs="mp4a.40.5"', 'audio/mpeg', 'audio/webm; codecs="opus"',
  'audio/mp4; codecs="opus"', 'audio/webm; codecs="vorbis"', 'audio/mp4; codecs="flac"', 'audio/mp4; codecs="ac-3"',
  'audio/mp4; codecs="ec-3"',
]

// MediaCapabilities.decodingInfo for 1080p30 files: powerEfficient is true where the device decodes in hardware
const DECODE = [
  'video/mp4; codecs="avc1.640028"', 'video/webm; codecs="vp8"', 'video/webm; codecs="vp09.00.10.08"',
  'video/mp4; codecs="av01.0.05M.08"', 'video/mp4; codecs="hvc1.1.6.L93.B0"',
]

async function decoding(): Promise<unknown> {
  if (!('mediaCapabilities' in navigator)) return none('unsupported', 'navigator.mediaCapabilities is not exposed')
  const out: Record<string, Json> = {}
  for (const contentType of DECODE) {
    try {
      const video = { contentType, width: 1920, height: 1080, bitrate: 5_000_000, framerate: 30 }
      const r = await navigator.mediaCapabilities.decodingInfo({ type: 'file', video })
      out[contentType] = { supported: r.supported, smooth: r.smooth, power_efficient: r.powerEfficient }
    } catch {
      out[contentType] = null // the browser refuses the configuration
    }
  }
  return out
}

function mse(types: string[]): unknown {
  const MS = window.MediaSource ?? (window as unknown as { ManagedMediaSource?: typeof MediaSource }).ManagedMediaSource
  if (!MS) return none('unsupported', 'Media Source Extensions are not exposed')
  return ok(Object.fromEntries(types.map((t) => [t, MS.isTypeSupported(t)])),
    window.MediaSource ? '' : 'ManagedMediaSource', window.MediaSource ? undefined : 'ManagedMediaSource.isTypeSupported')
}

const has = (o: unknown, k: string) => typeof o === 'object' && o !== null && k in o
const proto = (w: Record<string, unknown>, name: string) => (w[name] as { prototype?: object } | undefined)?.prototype

function platformApis(w: Record<string, unknown>, n: Record<string, unknown>): Record<string, boolean> {
  const md = n.mediaDevices
  return {
    web_share: 'share' in n,
    contacts: 'contacts' in n,
    web_nfc: typeof w.NDEFReader !== 'undefined',
    digital_goods: 'getDigitalGoodsService' in w,
    barcode_detector: typeof w.BarcodeDetector !== 'undefined',
    eye_dropper: typeof w.EyeDropper !== 'undefined',
    document_pip: 'documentPictureInPicture' in w,
    compute_pressure: typeof w.PressureObserver !== 'undefined',
    get_display_media: has(md, 'getDisplayMedia'),
    capture_controller: typeof w.CaptureController !== 'undefined',
    capture_handle: has(md, 'setCaptureHandleConfig'),
    region_capture: typeof w.CropTarget !== 'undefined',
    element_capture: typeof w.RestrictionTarget !== 'undefined',
    content_index: typeof w.ContentIndex !== 'undefined',
    file_system_observer: typeof w.FileSystemObserver !== 'undefined',
    language_model: typeof w.LanguageModel !== 'undefined',
    summarizer: typeof w.Summarizer !== 'undefined',
    translator: typeof w.Translator !== 'undefined',
    sink_id: has(proto(w, 'HTMLMediaElement'), 'setSinkId'),
    media_capture: has(proto(w, 'HTMLInputElement'), 'capture'),
    register_protocol_handler: 'registerProtocolHandler' in n,
    downlink_max: has(proto(w, 'NetworkInformation'), 'downlinkMax'),
    notification_image: has(proto(w, 'Notification'), 'image'),
    orientation_event: 'onorientationchange' in w,
    aria_notify: has(proto(w, 'Element'), 'ariaNotify'),
    aria_actions: has(proto(w, 'Element'), 'ariaActionsElements'),
    accent_color: typeof CSS !== 'undefined' && CSS.supports('color', 'AccentColor'),
    speech_phrases: typeof w.SpeechRecognitionPhrase !== 'undefined',
  }
}

/** What platform APIs answer a page with nobody acting: calls that open no prompt, picker, chooser or
 * share sheet on any device. A permission name the platform lacks rejects with a TypeError. */
interface AnswerApis {
  bluetooth?: { getAvailability(): Promise<boolean> }
  contacts?: { getProperties?(): Promise<string[]> }
  getDigitalGoodsService?: (method: string) => Promise<unknown>
  ApplePaySession?: { canMakePayments(): boolean }
}

async function answers(): Promise<Json> {
  const n = navigator as unknown as AnswerApis
  const w = window as unknown as AnswerApis
  const fail = (e: unknown) => (e instanceof Error ? `${e.name}: ${e.message}` : String(e))
  const perm = (name: string) => navigator.permissions
    ? navigator.permissions.query({ name } as unknown as PermissionDescriptor)
      .then((s) => s.state as string, (e: unknown) => (e instanceof TypeError ? 'TypeError' : fail(e)))
    : Promise.resolve(null)
  const pay = (s: { canMakePayments(): boolean }) => { try { return s.canMakePayments() } catch (e) { return fail(e) } }
  const out: Record<string, Json> = {
    // Safari: whether the device can pay with Apple Pay (collector 1.10.0); it opens no payment sheet
    'apple_pay.can_make_payments': w.ApplePaySession ? pay(w.ApplePaySession) : null,
    'bluetooth.availability': n.bluetooth ? await n.bluetooth.getAvailability().catch(fail) : null,
    'contacts.properties': n.contacts?.getProperties ? await n.contacts.getProperties().catch(fail) : null,
    digital_goods: typeof w.getDigitalGoodsService === 'function'
      ? await w.getDigitalGoodsService('https://play.google.com/billing').then(() => 'resolved', fail)
      : null,
  }
  for (const name of ['nfc', 'keyboard-lock', 'pointer-lock', 'local-fonts']) out[`permission.${name}`] = await perm(name)
  return out
}

/** The kind of an ICE candidate's address: an mDNS name (Safari's and Chrome's host candidates), or an IP version.
 * Only the kind is kept: the capture never stores the device's addresses. */
const addressKind = (a: string) => (a.endsWith('.local') ? 'mdns' : a.includes(':') ? 'ipv6' : /^[\d.]+$/.test(a) ? 'ipv4' : 'name')

/** What the browser's ICE agent offers without a STUN server: candidate types, transports, the kinds of
 * host addresses, whether related addresses are hidden. Gathering stops after 3 s. */
async function iceShape(): Promise<unknown> {
  const PC = (window as unknown as { RTCPeerConnection?: typeof RTCPeerConnection }).RTCPeerConnection
  if (!PC) return none('unsupported', 'RTCPeerConnection is not exposed')
  const pc = new PC({ iceServers: [] })
  const lines: string[] = []
  try {
    pc.onicecandidate = (e) => { if (e.candidate?.candidate) lines.push(e.candidate.candidate) }
    pc.createDataChannel('lds')
    await withTimeout(pc.createOffer().then((o) => pc.setLocalDescription(o)), 4000)
    await new Promise<void>((done) => {
      const t = setTimeout(done, 3000)
      pc.onicegatheringstatechange = () => { if (pc.iceGatheringState === 'complete') { clearTimeout(t); done() } }
    })
  } finally {
    pc.close()
  }
  const tokens = lines.map((l) => l.split(' '))
  const kinds = (pick: (t: string[]) => boolean, f: (t: string[]) => string) =>
    [...new Set(tokens.filter(pick).map(f))].sort()
  return ok({
    types: kinds(() => true, (t) => t[7] ?? ''),
    protocols: kinds(() => true, (t) => (t[2] ?? '').toLowerCase()),
    host: kinds((t) => t[7] === 'host', (t) => addressKind(t[4] ?? '')),
    raddr_hidden: tokens.every((t) => !t.includes('raddr') || ['0.0.0.0', '::'].includes(t[t.indexOf('raddr') + 1] ?? '')),
  }, `${lines.length} candidates in 3 s, no STUN server`)
}

/** Read before the page asks for the camera, when it will: with the camera allowed a browser gives host candidates by
 *  address instead of an mDNS name, and an ordinary page has no camera. */
let early: Promise<unknown>[] | null = null
/** One reading per run, by an agent of its own each, so that the runs can still differ. */
export const readIceEarly = (runs: number): Promise<unknown> =>
  Promise.all((early ??= Array.from({ length: runs }, () => iceShape().catch((e) => none('error', `before the camera request: ${errText(e)}`)))))

export function probes(): Probes<'capabilities'> {
  const w = window as unknown as Record<string, unknown>
  const n = navigator as unknown as Record<string, unknown>
  return {
    apis: probe('feature detection (typeof / in)', () => ok({
      webgl: typeof WebGLRenderingContext !== 'undefined',
      webgl2: typeof WebGL2RenderingContext !== 'undefined',
      webgpu: 'gpu' in navigator,
      offscreen_canvas: typeof OffscreenCanvas !== 'undefined',
      workers: typeof Worker !== 'undefined',
      shared_workers: typeof w.SharedWorker !== 'undefined',
      service_workers: 'serviceWorker' in navigator,
      wasm: typeof WebAssembly === 'object',
      webrtc: typeof w.RTCPeerConnection !== 'undefined',
      web_audio: typeof w.AudioContext !== 'undefined' || typeof w.webkitAudioContext !== 'undefined',
      audio_worklet: typeof w.AudioWorkletNode !== 'undefined',
      media_devices: 'mediaDevices' in navigator,
      bluetooth: 'bluetooth' in n,
      usb: 'usb' in n,
      serial: 'serial' in n,
      hid: 'hid' in n,
      xr: 'xr' in n,
      notifications: typeof w.Notification !== 'undefined',
      push: typeof w.PushManager !== 'undefined',
      payment_request: typeof w.PaymentRequest !== 'undefined',
      local_font_access: 'queryLocalFonts' in window,
      compression_streams: typeof w.CompressionStream !== 'undefined',
      file_system_access: 'showOpenFilePicker' in window,
      // engine-distinguishing navigator surface (Blink exposes these; WebKit/Safari does not, and vice-versa)
      user_agent_data: 'userAgentData' in navigator,
      device_memory: 'deviceMemory' in navigator,
      battery: 'getBattery' in navigator,
      network_info: 'connection' in navigator,
      web_sql: typeof w.openDatabase === 'function',
      standalone: 'standalone' in navigator,
      audio_session: 'audioSession' in n,
      credentials: 'credentials' in navigator,
      wake_lock: 'wakeLock' in navigator,
      locks: 'locks' in navigator,
      media_session: 'mediaSession' in navigator,
      media_capabilities: 'mediaCapabilities' in navigator,
      user_activation: 'userActivation' in navigator,
      clipboard: 'clipboard' in navigator,
      permissions: 'permissions' in navigator,
      ink: 'ink' in n,
      scheduling: 'scheduling' in n,
      virtual_keyboard: 'virtualKeyboard' in n,
      window_controls_overlay: 'windowControlsOverlay' in n,
      idle_detection: typeof w.IdleDetector !== 'undefined',
      gpu_webgpu: 'gpu' in navigator,
      brave: 'brave' in navigator, // Brave's own marker: it farbles canvas and audio readouts unless Shields are down
      // Safari's event surface (collector 1.3.0): Touch Events (none on macOS), GestureEvent and its
      // handlers, window.orientation, device orientation and motion with iOS's permission request and compass
      touch_event: typeof w.TouchEvent !== 'undefined',
      gesture_event: typeof w.GestureEvent !== 'undefined',
      gesture_handlers: 'ongesturestart' in window,
      orientation_event: 'orientation' in window,
      device_orientation: typeof w.DeviceOrientationEvent !== 'undefined',
      device_motion: typeof w.DeviceMotionEvent !== 'undefined',
      orientation_permission: typeof (w.DeviceOrientationEvent as { requestPermission?: unknown } | undefined)?.requestPermission === 'function',
      compass_heading: typeof w.DeviceOrientationEvent === 'function' && 'webkitCompassHeading' in (w.DeviceOrientationEvent as { prototype: object }).prototype,
      // Safari's API set (collector 1.4.0): an iPhone has ManagedMediaSource but no MediaSource, Safari's
      // window.browser is a WebPageNamespace, AirPlay and the video presentation mode API, iOS's own CSS
      media_source: typeof w.MediaSource !== 'undefined',
      managed_media_source: typeof w.ManagedMediaSource !== 'undefined',
      web_page_namespace: String(w.browser) === '[object WebPageNamespace]',
      gamepad: typeof n.getGamepads === 'function',
      speech_synthesis: 'speechSynthesis' in window,
      speech_recognition: typeof w.webkitSpeechRecognition !== 'undefined',
      airplay: typeof w.WebKitPlaybackTargetAvailabilityEvent !== 'undefined' && 'webkitShowPlaybackTargetPicker' in HTMLMediaElement.prototype,
      video_presentation_mode: 'webkitSupportsPresentationMode' in HTMLVideoElement.prototype,
      ios_css: typeof CSS !== 'undefined' && CSS.supports('-webkit-touch-callout', 'none'),
      // 1.10.0: Safari's Apple Pay and the standard Picture-in-Picture API
      apple_pay: typeof w.ApplePaySession !== 'undefined',
      picture_in_picture: 'pictureInPictureEnabled' in document,
      // 1.2.0: APIs whose presence Chrome decides by platform (Blink runtime features)
      ...platformApis(w, n),
    }, 'whether the API is exposed, not whether it works or is permitted')),
    video_codecs: probe('MediaSource.isTypeSupported', () => mse(VIDEO)),
    audio_codecs: probe('MediaSource.isTypeSupported', () => mse(AUDIO)),
    media_decoding: probe('navigator.mediaCapabilities.decodingInfo (file, 1920x1080, 30 fps)', decoding),
    answers: probe('answers without a person: no prompt, picker, chooser or sheet opens', answers),
    ...surfaces(),
    ...system(),
    ...globals(),
    ...mediaTypes(),
    webrtc_ice: probe('RTCPeerConnection ICE candidates (data channel offer, no STUN server)', () => early?.shift() ?? iceShape(), 'api', 12000),
  }
}

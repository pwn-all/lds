// Which members an engine reads from the options of each call, and in which order. Web IDL reads every member it knows of
// a dictionary and no other, so the list tells the engine's release and its build flags where no interface shows them.
// No call here asks for a permission, shows anything, opens a connection or keeps anything.
import { limit, packed } from './util.js'

const plain = (v) => v !== null && typeof v === 'object' && Object.getPrototypeOf(v) === Object.prototype
/** An options object that notes what is read from it: `a b.c` for a and its member c, `?a` for "is there an a". */
function spy(base, seen, path = '') {
  const note = (k, mark = '') => typeof k === 'string' && seen.push(mark + path + k)
  return new Proxy(base, {
    get(t, k) {
      note(k)
      const v = t[k]
      return plain(v) ? spy(v, seen, `${path}${String(k)}.`) : Array.isArray(v) ? v.map((x) => (plain(x) ? spy(x, seen, `${path}${String(k)}[].`) : x)) : v
    },
    has(t, k) {
      note(k, '?')
      return k in t
    },
    ownKeys(t) {
      seen.push(`${path}*`)
      return Reflect.ownKeys(t)
    },
  })
}

const canvas = (w = 4, h = 4) => Object.assign(document.createElement('canvas'), { width: w, height: h })
const box = () => document.createElement('div')
const drawn = () => {
  const c = canvas()
  c.getContext('2d').fillRect(0, 0, 4, 4)
  return c
}
const over = (v) => v?.close?.()
const rtc = (f) => {
  const p = new RTCPeerConnection()
  try {
    return f(p)
  } finally {
    p.close()
  }
}
const track = () => canvas().captureStream(0).getVideoTracks()[0]
const video = { contentType: 'video/mp4; codecs="avc1.42E01E"', width: 640, height: 360, bitrate: 1e6, framerate: 30 }
const audio = { contentType: 'audio/mp4; codecs="mp4a.40.2"' }
const point = { x: 0, y: 0, width: 1, height: 1 }
const credential = { challenge: 'AAAA', extensions: { largeBlob: {}, prf: { eval: { first: 'AAAA' } }, payment: {}, credBlob: '' } }

/** name: [the call, given the options object; the members it cannot do without]. */
const CALLS = {
  // graphics
  'getContext 2d': [(o) => canvas().getContext('2d', o)],
  'getContext webgl': [(o) => canvas().getContext('webgl', o)?.getExtension('WEBGL_lose_context')?.loseContext()],
  'getContext webgl2': [(o) => canvas().getContext('webgl2', o)?.getExtension('WEBGL_lose_context')?.loseContext()],
  'getContext webgpu configure': [
    async (o) => {
      const device = await (await navigator.gpu.requestAdapter()).requestDevice()
      try {
        canvas().getContext('webgpu').configure(new Proxy(o, { get: (t, k) => (k === 'device' ? (t[k], device) : t[k]) }))
      } finally {
        device.destroy()
      }
    },
    { format: 'bgra8unorm', toneMapping: {} },
  ],
  'gpu.requestAdapter': [(o) => navigator.gpu.requestAdapter(o)],
  'adapter.requestDevice': [async (o) => (await (await navigator.gpu.requestAdapter()).requestDevice(o)).destroy(), { defaultQueue: {} }],
  createImageBitmap: [async (o) => over(await createImageBitmap(drawn(), o))],
  convertToBlob: [(o) => { const c = new OffscreenCanvas(1, 1); c.getContext('2d'); return c.convertToBlob(o) }],
  ImageData: [(o) => new ImageData(1, 1, o)],
  getImageData: [(o) => canvas().getContext('2d').getImageData(0, 0, 1, 1, o)],
  'Path2D.addPath': [(o) => new Path2D().addPath(new Path2D(), o)],
  'DOMMatrix.fromMatrix': [(o) => DOMMatrix.fromMatrix(o)],
  'DOMPoint.fromPoint': [(o) => DOMPoint.fromPoint(o)],
  'DOMRect.fromRect': [(o) => DOMRect.fromRect(o)],
  'DOMQuad.fromQuad': [(o) => DOMQuad.fromQuad(o)],
  // media
  'VideoFrame of an image': [(o) => over(new VideoFrame(drawn(), o)), { timestamp: 0, visibleRect: point }],
  'VideoFrame of a buffer': [
    (o) => over(new VideoFrame(new Uint8Array(64), o)),
    { format: 'RGBA', codedWidth: 4, codedHeight: 4, timestamp: 0, colorSpace: {}, visibleRect: point, layout: [{ offset: 0, stride: 16 }] },
  ],
  'VideoFrame.copyTo': [(o) => { const f = new VideoFrame(drawn(), { timestamp: 0 }); const p = f.copyTo(new Uint8Array(64), o); return p.finally(() => f.close()) }],
  AudioData: [(o) => over(new AudioData(o)), { format: 'f32', sampleRate: 8000, numberOfFrames: 1, numberOfChannels: 1, timestamp: 0, data: new Float32Array(1) }],
  VideoColorSpace: [(o) => new VideoColorSpace(o)],
  'VideoEncoder.isConfigSupported': [(o) => VideoEncoder.isConfigSupported(o), { codec: 'avc1.42E01E', width: 16, height: 16, avc: {}, hevc: {}, av1: {} }],
  'VideoDecoder.isConfigSupported': [(o) => VideoDecoder.isConfigSupported(o), { codec: 'avc1.42E01E', colorSpace: {} }],
  'AudioEncoder.isConfigSupported': [(o) => AudioEncoder.isConfigSupported(o), { codec: 'opus', sampleRate: 48000, numberOfChannels: 1, opus: {}, aac: {}, flac: {} }],
  'AudioDecoder.isConfigSupported': [(o) => AudioDecoder.isConfigSupported(o), { codec: 'opus', sampleRate: 48000, numberOfChannels: 1 }],
  EncodedVideoChunk: [(o) => new EncodedVideoChunk(o), { type: 'key', timestamp: 0, data: new Uint8Array(1) }],
  EncodedAudioChunk: [(o) => new EncodedAudioChunk(o), { type: 'key', timestamp: 0, data: new Uint8Array(1) }],
  ImageDecoder: [(o) => over(new ImageDecoder(o)), { type: 'image/png', data: new Uint8Array(8) }],
  MediaRecorder: [(o) => new MediaRecorder(canvas().captureStream(0), o)],
  'mediaCapabilities.decodingInfo': [(o) => navigator.mediaCapabilities.decodingInfo(o), { type: 'file', video, audio, keySystemConfiguration: { keySystem: 'org.w3.clearkey', video: {}, audio: {} } }],
  'mediaCapabilities.encodingInfo': [(o) => navigator.mediaCapabilities.encodingInfo(o), { type: 'record', video, audio }],
  requestMediaKeySystemAccess: [(o) => navigator.requestMediaKeySystemAccess('org.w3.clearkey', [o]), { videoCapabilities: [video] }],
  'track.applyConstraints': [(o) => track().applyConstraints(o), { advanced: [{}], width: {}, facingMode: {} }],
  MediaMetadata: [(o) => new MediaMetadata(o), { artwork: [{ src: '/x' }], chapterInfo: [{}] }],
  setPositionState: [(o) => { navigator.mediaSession.setPositionState(o); navigator.mediaSession.setPositionState() }, { duration: 1, playbackRate: 1, position: 0 }],
  OfflineAudioContext: [(o) => new OfflineAudioContext(o), { length: 1, sampleRate: 44100 }],
  AudioBuffer: [(o) => new AudioBuffer(o), { length: 1, sampleRate: 44100 }],
  // connections, without one
  RTCPeerConnection: [(o) => new RTCPeerConnection(o).close(), { iceServers: [{ urls: 'stun:localhost' }] }],
  createOffer: [(o) => rtc((p) => p.createOffer(o))],
  createDataChannel: [(o) => rtc((p) => p.createDataChannel('', o))],
  addTransceiver: [(o) => rtc((p) => p.addTransceiver('video', o)), { sendEncodings: [{}] }],
  setParameters: [
    (o) => rtc((p) => { const { sender } = p.addTransceiver('video'); const v = sender.getParameters(); return sender.setParameters(new Proxy(o, { get: (t, k) => (t[k], v[k]) })) }),
  ],
  RTCIceCandidate: [(o) => new RTCIceCandidate(o), { candidate: '', sdpMid: '' }],
  RTCSessionDescription: [(o) => new RTCSessionDescription(o), { type: 'offer' }],
  generateCertificate: [(o) => RTCPeerConnection.generateCertificate(o), { name: 'ECDSA', namedCurve: 'P-256' }],
  Request: [(o) => new Request('/', o)],
  Response: [(o) => new Response(null, o)],
  URLPattern: [(o) => new URLPattern(o)],
  // identity and payment: only made or parsed
  parseCreationOptionsFromJSON: [
    (o) => PublicKeyCredential.parseCreationOptionsFromJSON(o),
    { ...credential, rp: { name: 'x' }, user: { id: 'AAAA', name: 'x', displayName: 'x' }, pubKeyCredParams: [{ type: 'public-key', alg: -7 }], authenticatorSelection: {}, excludeCredentials: [{ type: 'public-key', id: 'AAAA' }] },
  ],
  parseRequestOptionsFromJSON: [(o) => PublicKeyCredential.parseRequestOptionsFromJSON(o), { ...credential, allowCredentials: [{ type: 'public-key', id: 'AAAA' }] }],
  PaymentRequest: [(o) => new PaymentRequest([o], { total: { label: 'x', amount: { currency: 'USD', value: '1' } } }), { supportedMethods: 'https://example.com/pay' }],
  'PaymentRequest options': [(o) => new PaymentRequest([{ supportedMethods: 'https://example.com/pay' }], { total: { label: 'x', amount: { currency: 'USD', value: '1' } } }, o)],
  'PaymentRequest details': [
    (o) => new PaymentRequest([{ supportedMethods: 'https://example.com/pay' }], o),
    { total: { label: 'x', amount: { currency: 'USD', value: '1' } }, displayItems: [{ label: 'x', amount: { currency: 'USD', value: '1' } }], shippingOptions: [], modifiers: [] },
  ],
  'permissions.query': [(o) => navigator.permissions.query(o), { name: 'push', userVisibleOnly: true }],
  'permissions.query midi': [(o) => navigator.permissions.query(o), { name: 'midi' }],
  canShare: [(o) => navigator.canShare(o)],
  // storage: nothing is written
  'cookieStore.get': [(o) => cookieStore.get(o), { name: 'lds_none' }],
  'cookieStore.set': [(o) => cookieStore.set(o), { name: 'lds_none', value: '', expires: 1 }],
  'cookieStore.delete': [(o) => cookieStore.delete(o), { name: 'lds_none' }],
  'locks.request': [(o) => navigator.locks.request('lds_none', o, () => {})],
  'caches.match': [(o) => caches.match('/lds_none', o)],
  // elements out of the page
  addEventListener: [(o) => new EventTarget().addEventListener('x', () => {}, o)],
  attachShadow: [(o) => box().attachShadow(o), { mode: 'open' }],
  getHTML: [(o) => box().getHTML(o)],
  setHTML: [(o) => box().setHTML('x', o), { sanitizer: {} }],
  setHTMLUnsafe: [(o) => box().setHTMLUnsafe('x', o)],
  Sanitizer: [(o) => new Sanitizer(o)],
  checkVisibility: [(o) => box().checkVisibility(o)],
  scrollIntoView: [(o) => box().scrollIntoView(o)],
  scrollTo: [(o) => box().scrollTo(o)],
  focus: [(o) => box().focus(o)],
  createElement: [(o) => document.createElement('b', o)],
  importNode: [(o) => document.importNode(box(), o)],
  getAnimations: [(o) => box().getAnimations(o)],
  animate: [(o) => box().animate([], o).cancel()],
  KeyframeEffect: [(o) => new KeyframeEffect(null, [], o)],
  DocumentTimeline: [(o) => new DocumentTimeline(o)],
  ScrollTimeline: [(o) => new ScrollTimeline(o)],
  ViewTimeline: [(o) => new ViewTimeline(o)],
  'MutationObserver.observe': [(o) => { const m = new MutationObserver(() => {}); m.observe(box(), o); m.disconnect() }, { childList: true }],
  IntersectionObserver: [(o) => new IntersectionObserver(() => {}, o)],
  'ResizeObserver.observe': [(o) => { const r = new ResizeObserver(() => {}); r.observe(box(), o); r.disconnect() }],
  'PerformanceObserver.observe': [(o) => { const p = new PerformanceObserver(() => {}); p.observe(o); p.disconnect() }, { type: 'mark' }],
  'performance.mark': [(o) => { performance.mark('lds_none', o); performance.clearMarks('lds_none') }],
  'performance.measure': [(o) => { performance.measure('lds_none', o); performance.clearMeasures('lds_none') }, { start: 0 }],
  CSSStyleSheet: [(o) => new CSSStyleSheet(o)],
  FontFace: [(o) => new FontFace('x', 'local(x)', o)],
  EditContext: [(o) => new EditContext(o)],
  Touch: [(o) => new Touch(new Proxy(o, { get: (t, k) => (k === 'target' ? (t[k], document) : t[k]) })), { identifier: 1 }],
  requestIdleCallback: [(o) => cancelIdleCallback(requestIdleCallback(() => {}, o))],
  'scheduler.postTask': [(o) => scheduler.postTask(() => {}, o)],
  'scheduler.yield': [(o) => scheduler.yield(o)],
  TaskController: [(o) => new TaskController(o)],
  structuredClone: [(o) => structuredClone(1, o)],
  // streams, texts, language
  ReadableStream: [(o) => new ReadableStream(o)],
  'ReadableStream strategy': [(o) => new ReadableStream({}, o)],
  WritableStream: [(o) => new WritableStream(o)],
  TransformStream: [(o) => new TransformStream(o)],
  getReader: [(o) => new ReadableStream().getReader(o)],
  pipeTo: [(o) => new ReadableStream({ start: (c) => c.close() }).pipeTo(new WritableStream(), o)],
  Blob: [(o) => new Blob([], o)],
  File: [(o) => new File([], 'x', o)],
  TextDecoder: [(o) => new TextDecoder('utf-8', o)],
  'TextDecoder.decode': [(o) => new TextDecoder().decode(new Uint8Array(1), o)],
  Error: [(o) => new Error('x', o)],
  ArrayBuffer: [(o) => new ArrayBuffer(1, o)],
  'WebAssembly.Memory': [(o) => new WebAssembly.Memory(o), { initial: 0 }],
  'WebAssembly.Table': [(o) => new WebAssembly.Table(o), { initial: 0, element: 'anyfunc' }],
  'WebAssembly.compile': [(o) => WebAssembly.compile(new Uint8Array([0, 97, 115, 109, 1, 0, 0, 0]), o)],
  'Iterator.zip': [(o) => Iterator.zip([], o)],
  'Date.toLocaleString': [(o) => new Date(0).toLocaleString('en', o)],
  'Number.toLocaleString': [(o) => (1).toLocaleString('en', o)],
  'Temporal.PlainDate.from': [(o) => Temporal.PlainDate.from(o), { year: 2026, month: 1, day: 1 }],
  'Temporal.Duration.round': [(o) => new Temporal.Duration(1).round(o), { largestUnit: 'day' }],
  'crypto.generateKey': [(o) => crypto.subtle.generateKey(o, false, ['sign']), { name: 'ECDSA', namedCurve: 'P-256' }],
  'crypto.digest': [(o) => crypto.subtle.digest(o, new Uint8Array(1)), { name: 'SHA-256' }],
}

const NEEDS = {
  FormDataEvent: () => ({ formData: new FormData() }),
  PromiseRejectionEvent: () => ({ promise: Promise.resolve() }),
  RTCDataChannelEvent: () => ({ channel: null }),
  MediaKeyMessageEvent: () => ({ messageType: 'license-request', message: new ArrayBuffer(1) }),
  MediaStreamTrackEvent: () => ({ track: track() }),
  BlobEvent: () => ({ data: new Blob([]) }),
  DeviceMotionEvent: () => ({ acceleration: {}, accelerationIncludingGravity: {}, rotationRate: {} }),
}
const INTL = { DisplayNames: { type: 'region' }, NumberFormat: { style: 'unit', unit: 'meter' } }

/** Every call's name with the members read from its options, or the name of the error where the call is not there. */
export async function optionMembers() {
  const out = {}
  const ask = async (name, call, base = {}) => {
    const seen = []
    let error = ''
    try {
      await limit(Promise.resolve(call(spy(base, seen))), 2000)
    } catch (e) {
      error = e?.name ?? String(e)
    }
    out[name] = seen.length || !error ? seen.join(' ') : `!${error}`
  }
  for (const [name, [call, base]] of Object.entries(CALLS)) await ask(name, call, base)
  for (const name of Object.getOwnPropertyNames(window).filter((n) => /^[A-Z]\w*$/.test(n) && n.endsWith('Event')).sort()) {
    await ask(name, (o) => new window[name]('x', o), NEEDS[name]?.() ?? {})
  }
  for (const name of Object.getOwnPropertyNames(Intl).filter((n) => typeof Intl[n] === 'function' && Intl[n].prototype).sort()) {
    await ask(`Intl.${name}`, (o) => new Intl[name]('en', o), INTL[name] ?? {})
  }
  const context = typeof OfflineAudioContext === 'function' ? new OfflineAudioContext(1, 1, 44100) : null
  for (const name of context ? Object.getOwnPropertyNames(window).filter((n) => /^[A-Z]\w*Node$/.test(n) && typeof window[n] === 'function').sort() : []) {
    await ask(name, (o) => new window[name](context, o))
  }
  const text = JSON.stringify(out)
  return { calls: Object.keys(out).length, members: text.split(' ').length, ...(await packed(text)) }
}

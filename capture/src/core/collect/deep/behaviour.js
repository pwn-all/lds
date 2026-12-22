// Small answers that an engine picks by its operating system when it is built, not by what it is told: each is one line of
// page code, asks for no permission and leaves nothing behind.
import { guard, sleep } from './util.js'

/** f(element) with the element in the page, out of sight. */
function shown(html, f) {
  const host = document.createElement('div')
  host.style.cssText = 'position:absolute;left:-9999px;top:0'
  host.innerHTML = html
  document.body.append(host)
  let out
  try {
    return (out = f(host.firstElementChild))
  } finally {
    if (out instanceof Promise) out.finally(() => host.remove()).catch(() => {})
    else host.remove()
  }
}
// a GIF of two frames of 2 x 1 points, 100 and 200 ms, repeated for ever
const TWO_FRAMES = 'R0lGODlhAgABAIAAAP8AAAAA/yH/C05FVFNDQVBFMi4wAwEAAAAh+QQACgAAACwAAAAAAgABAAACAkQKACH5BAAUAAAALAAAAAACAAEAAAICDAoAOw=='
const css = (html, ...props) => shown(html, (e) => props.map((p) => getComputedStyle(e)[p] ?? null))
const make = (tag, props = {}) => Object.assign(document.createElement(tag), props)
/** f() or the name of what it throws. */
const outcome = async (f) => {
  try {
    return await f()
  } catch (e) {
    return e?.name ?? String(e)
  }
}
const schemes = ['light', 'dark']
const AAC = [64000, 96000, 128000, 160000, 192000]
const mask = (s) => `<span style="display:inline-block;font:40px serif;-webkit-text-security:${s}">a</span>`

/** By name; each stands alone, so that one that hangs or throws costs itself only. */
const QUESTIONS = {
  // text, keys and forms
  blob_native_ending: () => new Blob(['\n'], { endings: 'native' }).size,
  accel_key: () => ['metaKey', 'ctrlKey'].filter((k) => new KeyboardEvent('keydown', { [k]: true }).getModifierState('Accel')),
  access_key_label: () => make('b', { accessKey: 'x' }).accessKeyLabel ?? null,
  selection_direction: () =>
    shown('<input value="ab">', (i) => ['none', 'forward', 'backward'].map((d) => (i.setSelectionRange(0, 1, d), i.selectionDirection))),
  multiple_select_keys: () =>
    ['metaKey', 'ctrlKey'].filter((k) =>
      shown('<select multiple><option selected>a</option><option>b</option></select>', (s) => {
        s.options[1].dispatchEvent(new MouseEvent('mousedown', { [k]: true, bubbles: true }))
        return s.selectedOptions.length > 1
      }),
    ),
  date_messages: () =>
    [
      ['date', '2026-02-03', '2026-01-02'],
      ['time', '13:23', '12:00'],
      ['datetime-local', '2026-02-03T13:23', '2026-02-03T12:00'],
      ['month', '2026-02', '2026-01'],
      ['week', '2026-W06', '2026-W01'],
    ].map(([type, min, value]) => make('input', { type, min, value }).validationMessage),
  date_messages_en: () =>
    [
      ['time', '13:23', '12:00'],
      ['datetime-local', '2026-02-03T13:23', '2026-02-03T12:00'],
    ].map(([type, min, value]) => make('input', { type, lang: 'en-US', min, value }).validationMessage),
  mixed_bold: () =>
    shown('<div contenteditable><b>a</b>b</div>', (d) => {
      const s = getSelection(),
        r = document.createRange()
      r.selectNodeContents(d)
      const before = s.rangeCount ? s.getRangeAt(0) : null
      s.removeAllRanges()
      s.addRange(r)
      const out = [document.queryCommandState('bold'), document.queryCommandIndeterm('bold')]
      s.removeAllRanges()
      if (before) s.addRange(before)
      return out
    }),
  // style sheets and the system's theme
  focus_ring: () => schemes.map((c) => css(`<div style="color-scheme:${c};outline:1px solid -webkit-focus-ring-color"></div>`, 'outlineColor')[0]),
  focus_ring_auto: () => schemes.map((c) => css(`<div style="color-scheme:${c};outline:auto"></div>`, 'outlineColor', 'outlineWidth')),
  system_font_name: () => css('<div style="font-family:BlinkMacSystemFont,-apple-system,x"></div>', 'fontFamily')[0],
  smallest_font: () => ['0.25em', '1px', 'x-small'].map((s) => css(`<span style="font-size:${s}"></span>`, 'fontSize')[0]),
  monospace_size: () => css('<span style="font-family:monospace"></span>', 'fontSize')[0],
  textarea: () => css('<textarea></textarea>', 'resize', 'fontFamily', 'fontSize', 'width', 'height'),
  switch: () =>
    shown('<input type="checkbox" switch style="width:auto;height:7px">', (i) => [i.offsetWidth, i.offsetHeight]).concat(
      css('<input type="checkbox" switch style="appearance:none">', 'borderTopLeftRadius', 'width', 'height'),
    ),
  list_box: () => shown('<select size="6"><option>a</option></select>', (s) => [s.offsetWidth, s.offsetHeight]),
  select_radius: () => shown('<select style="height:32px;width:120px"><option>x</option></select>', (s) => (s.offsetHeight, getComputedStyle(s).borderTopLeftRadius)),
  svg_text_adjust: () => css('<svg style="-webkit-text-size-adjust:125%"><text>a</text></svg>', 'webkitTextSizeAdjust').concat(
      shown('<svg style="-webkit-text-size-adjust:125%"><text>a</text></svg>', (s) => getComputedStyle(s.firstElementChild).webkitTextSizeAdjust ?? null),
    ),
  maction: () => shown('<math><maction actiontype="toggle" selection="2"><mi>a</mi><mi>b</mi></maction></math>', (m) => m.querySelector('mi + mi').getBoundingClientRect().width > 0),
  text_security: () => ['circle', 'disc', 'square'].map((s) => shown(mask(s), (e) => e.offsetWidth)),
  thin_scrollbar: () =>
    ['auto', 'thin'].map((w) => shown(`<div style="width:100px;height:100px;overflow:scroll;scrollbar-width:${w}"></div>`, (d) => d.offsetWidth - d.clientWidth)),
  page_scrollbar: () => {
    const s = make('style', { textContent: 'html{overflow-y:scroll}html::-webkit-scrollbar{width:33px}' })
    document.head.append(s)
    const width = innerWidth - document.documentElement.clientWidth
    s.remove()
    return width
  },
  css_supports: () =>
    [
      ['text-transform', 'math-auto'],
      ['appearance', '-apple-pay-button'],
      ['-apple-pay-button-type', 'tip'],
      ['-apple-pay-button-type', 'subscribe'],
      ['-webkit-touch-callout', 'none'],
      ['font', 'caption'],
    ].filter(([p, v]) => CSS.supports(p, v)).map((x) => x.join(': ')),
  font_names: () => {
    const c = document.createElement('canvas').getContext('2d')
    const width = (f) => ((c.font = `72px ${f}`), c.measureText('mmmmmmmmmmlli').width)
    return ['MS Sans Serif', 'MS Serif', 'Courier', 'Helvetica', 'Times', 'Osaka'].filter((f) => width(`"${f}", monospace`) !== width('monospace'))
  },
  hyphen_widths: () => {
    const c = document.createElement('canvas').getContext('2d')
    c.font = '48px Times'
    return ['\u2010', '\u2011', '-'].map((t) => c.measureText(t).width)
  },
  arabic_in_arial: () => {
    const c = document.createElement('canvas').getContext('2d')
    return ['Arial', 'Times New Roman', 'Geeza Pro', 'serif'].map((f) => ((c.font = `40px "${f}"`), c.measureText('\u0628\u062a').width))
  },
  // canvas and WebGL
  desynchronized: () =>
    ['2d', 'webgl', 'webgl2'].map((k) => document.createElement('canvas').getContext(k, { desynchronized: true })?.getContextAttributes?.().desynchronized ?? null),
  small_buffers: () => {
    const g = document.createElement('canvas').getContext('webgl2')
    if (!g) return null
    const out = ['RGB565', 'RGBA4', 'RGB5_A1'].map((k) => {
      const r = g.createRenderbuffer()
      g.bindFramebuffer(g.FRAMEBUFFER, g.createFramebuffer())
      g.bindRenderbuffer(g.RENDERBUFFER, r)
      g.renderbufferStorage(g.RENDERBUFFER, g[k], 4, 4)
      g.framebufferRenderbuffer(g.FRAMEBUFFER, g.COLOR_ATTACHMENT0, g.RENDERBUFFER, r)
      return [g.IMPLEMENTATION_COLOR_READ_FORMAT, g.IMPLEMENTATION_COLOR_READ_TYPE].map((p) => g.getParameter(p))
        .concat([g.RENDERBUFFER_RED_SIZE, g.RENDERBUFFER_ALPHA_SIZE].map((p) => g.getRenderbufferParameter(g.RENDERBUFFER, p)))
    })
    g.getExtension('WEBGL_lose_context')?.loseContext()
    return out
  },
  svg_downscale: async () => {
    const c = make('canvas', { width: 256, height: 256 }),
      x = c.getContext('2d'),
      d = x.createImageData(256, 256)
    for (let i = 0; i < 65536; i++) d.data.set([(i * 7919) & 255, ((i * 7919) >> 3) & 255, (i ^ (i >> 5)) & 255, 255], i * 4)
    x.putImageData(d, 0, 0)
    const img = new Image()
    img.src = 'data:image/svg+xml,' + encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"><image width="40" height="40" href="${c.toDataURL()}"/></svg>`)
    await img.decode()
    const y = make('canvas', { width: 40, height: 40 }).getContext('2d')
    y.drawImage(img, 0, 0)
    const q = y.getImageData(0, 0, 40, 40).data
    let sum = 0,
      square = 0
    for (let i = 0; i < q.length; i += 4) ((sum += q[i]), (square += q[i] ** 2))
    return Math.round(square / 1600 - (sum / 1600) ** 2) // a bilinear step without smaller copies keeps far more contrast
  },
  // media
  fresh_volume: () => Object.assign(new Audio(), { volume: 0.25 }).volume,
  remote_prompt: () => outcome(async () => (await document.createElement('video').remote.prompt(), 'shown')),
  opus_complexity: async () => (await AudioEncoder.isConfigSupported({ codec: 'opus', sampleRate: 48000, numberOfChannels: 2, opus: {} })).config.opus.complexity ?? null,
  aac_bitrates: () =>
    Promise.all(AAC.map(async (bitrate) => (await AudioEncoder.isConfigSupported({ codec: 'mp4a.40.2', sampleRate: 48000, numberOfChannels: 2, bitrate })).supported)),
  xhe_aac: async () => {
    const type = 'audio/mp4; codecs="mp4a.40.42"'
    const decoder = globalThis.AudioDecoder && (await outcome(async () => (await AudioDecoder.isConfigSupported({ codec: 'mp4a.40.42', sampleRate: 48000, numberOfChannels: 2 })).supported))
    return [new Audio().canPlayType(type), globalThis.MediaSource?.isTypeSupported(type) ?? null, decoder ?? null]
  },
  hevc_record: () => ['hvc1.1.6.L93.B0', 'hev1.1.6.L93.B0', 'avc1.42E01E', 'av01.0.04M.08'].filter((c) => MediaRecorder.isTypeSupported(`video/mp4; codecs="${c}"`)),
  legacy_offer_options: async () => {
    const p = new RTCPeerConnection()
    let read = false
    await p.createOffer({ get offerToReceiveAudio() { return ((read = true), false) } }).catch(() => {})
    p.close()
    return read
  },
  image_decoder: async () => {
    const d = new ImageDecoder({ type: 'image/gif', data: Uint8Array.from(atob(TWO_FRAMES), (c) => c.charCodeAt(0)) })
    await d.tracks.ready
    await d.completed
    const t = d.tracks.selectedTrack
    const out = [d.tracks.length, t.frameCount, t.repetitionCount, t.animated]
    for (const frameIndex of [0, 1]) {
      const { image: f, complete } = await d.decode({ frameIndex })
      out.push([f.format, f.codedWidth, f.displayWidth, f.timestamp, f.duration, complete, f.colorSpace.toJSON()])
      f.close()
    }
    d.close()
    return out
  },
  // interfaces whose behaviour, not only name, follows the platform
  model_element: () =>
    shown('<model>x</model>', async (m) => {
      const s = getComputedStyle(m)
      const ready = m.ready && (await Promise.race([m.ready.then(() => 'ready', (e) => e?.name ?? String(e)), new Promise((ok) => setTimeout(ok, 300, 'pending'))]))
      return [m.constructor.name, m.offsetWidth, m.offsetHeight, s.display, s.width, s.objectFit, ready ?? null, m.complete ?? null, m.stageMode ?? null, m.currentTime ?? null, m.duration ?? null, m.paused ?? null]
    }),
  compression: () => ['brotli', 'deflate-raw'].flatMap((f) => [CompressionStream, DecompressionStream].map((S) => { try { return (new S(f), true) } catch { return false } })),
  manifest_link: () => make('link').relList.supports('manifest'),
  geolocation_accuracy: () => {
    let read = false
    // refused while its options are read: no position and no question to the person
    try { navigator.geolocation.getCurrentPosition(() => {}, () => {}, { get accuracyMode() { read = true; throw 0 }, get enableHighAccuracy() { throw 0 } }) } catch {}
    return read
  },
  orientation_init: () => {
    const e = document.createEvent('DeviceOrientationEvent')
    e.initDeviceOrientationEvent('x', false, false, 1, 2, 3, 42, 7)
    return [e.webkitCompassHeading ?? null, e.webkitCompassAccuracy ?? null, e.absolute ?? null]
  },
  apple_pay_request: () => outcome(() => (new ApplePaySession(3, {}), 'made')),
  payment_confirmation: async () => [
    await outcome(() => PaymentRequest.securePaymentConfirmationAvailability()),
    await outcome(async () => (await PaymentRequest.getSecurePaymentConfirmationCapabilities()).browserBoundKeyHardware),
  ],
  window_management: async () => (await navigator.permissions.query({ name: 'window-management' })).state,
  serial_connected: () => 'connected' in SerialPort.prototype,
  root_handle_clone: async () => {
    const root = await navigator.storage.getDirectory()
    return outcome(() => structuredClone(root).kind)
  },
  partitioned_cookie: () => {
    document.cookie = 'lds_p=1; Secure; SameSite=None; Partitioned; Path=/'
    const kept = /\blds_p=1/.test(document.cookie)
    document.cookie = 'lds_p=; Secure; SameSite=None; Partitioned; Path=/; Max-Age=0'
    return kept
  },
  // the members of an entry of the cookie store, and what a page hears when a partitioned cookie comes and goes
  cookie_entries: async () => {
    const heard = []
    const names = (list) => list.filter((c) => c.name === 'lds_p').map((c) => Object.keys(c).join(' '))
    const note = (e) => heard.push([names(e.changed), names(e.deleted)])
    cookieStore.addEventListener('change', note)
    document.cookie = 'lds_p=1; Secure; SameSite=None; Partitioned; Path=/; Max-Age=60'
    await sleep(150)
    const entry = await cookieStore.get('lds_p')
    document.cookie = 'lds_p=; Secure; SameSite=None; Partitioned; Path=/; Max-Age=0'
    await sleep(150)
    cookieStore.removeEventListener('change', note)
    return [entry && Object.keys(entry).join(' '), heard]
  },
  // a frame made of a buffer: which of its sizes and rows a visible part and a wider line leave
  video_frame_of_buffer: () =>
    [{ visibleRect: { x: 1, y: 1, width: 2, height: 2 } }, { layout: [{ offset: 4, stride: 20 }] }].map((init) => {
      const data = Uint8Array.from({ length: 84 }, (_, i) => (i % 4 === 3 ? 255 : i * 3))
      const f = new VideoFrame(data, { format: 'RGBA', codedWidth: 4, codedHeight: 4, timestamp: 0, ...init })
      const g = make('canvas', { width: 1, height: 2 }).getContext('2d')
      g.drawImage(f, 0, 0)
      const { x, y, width, height } = f.visibleRect
      const out = [f.codedWidth, f.codedHeight, x, y, width, height, f.displayWidth, f.displayHeight, ...g.getImageData(0, 0, 1, 2).data]
      f.close()
      return out
    }),
  mdns_candidate: () =>
    new Promise((ok) => {
      const p = new RTCPeerConnection()
      const end = (v) => (p.close(), ok(v))
      p.createDataChannel('')
      // only whether the address is hidden behind a name; the address itself is not kept
      p.onicecandidate = ({ candidate: c }) => (c ? c.candidate.includes(' typ host') && end(c.candidate.includes('.local')) : end(null))
      p.createOffer().then((o) => p.setLocalDescription(o))
    }),
  // WebKit has no limit and would draw these 12000 by 12000 pixels twice (1.1 GB): only Blink is asked
  decoded_image_limit: () =>
    !navigator.userAgentData ? null : shown(
      '<div style="width:20000px"><div style="float:left;width:12000px;height:12000px;shape-outside:linear-gradient(black,black)"></div><span>x</span></div>',
      (w) => w.lastElementChild.getBoundingClientRect().left > w.getBoundingClientRect().left,
    ),
}

export async function behaviour() {
  const out = {}
  for (const [name, ask] of Object.entries(QUESTIONS)) out[name] = await guard(ask, 1500)
  return out
}

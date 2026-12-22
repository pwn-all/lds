// Answers that follow the platform rather than the engine's release, and the request side: headers and load times.
import { errText, guard, limit, sleep, tryv } from './util.js'

const INPUT_TYPES = ['date', 'datetime-local', 'month', 'week', 'time', 'color', 'range', 'number', 'email', 'tel', 'url', 'search']
const CLIPBOARD = ['text/plain', 'text/html', 'image/png', 'image/svg+xml', 'image/jpeg', 'text/uri-list', 'web text/csv']

/** Small behaviours a page can see without asking: a volume iOS keeps to its buttons, a screen that cannot be locked,
 *  the pickers a browser has, Apple Pay's version. */
export async function quirks() {
  const video = document.createElement('video')
  const audio = document.createElement('audio')
  const input = document.createElement('input')
  const out = {}
  out.volume = tryv(() => ((audio.volume = 0.5), audio.volume)) // iOS: 1, the hardware buttons own it
  out.playback_rate_max = tryv(() => {
    for (const x of [16, 64, 100]) {
      try {
        audio.playbackRate = x
      } catch (e) {
        return [x, errText(e)]
      }
    }
    return null
  })
  out.video = tryv(() => ({
    preload: video.preload,
    inline: 'playsInline' in video ? video.playsInline : null,
    fast_seek: typeof video.fastSeek === 'function',
    remote: 'remote' in video ? video.remote.state : null,
  }))
  out.autoplay = tryv(() => (navigator.getAutoplayPolicy ? ['mediaelement', 'audiocontext'].map((t) => navigator.getAutoplayPolicy(t)) : null))
  out.input_types = INPUT_TYPES.filter((t) => ((input.type = t), input.type === t))
  out.sanitized = Object.fromEntries(['color', 'range', 'number'].map((t) => [t, ((input.type = t), (input.value = 'x'), input.value)]))
  out.capture = ['capture', 'webkitdirectory', 'showPicker', 'switch', 'colorSpace', 'incremental'].filter((k) => k in input)
  out.notification_actions = tryv(() => (typeof Notification === 'function' ? (Notification.maxActions ?? null) : null))
  out.clipboard_types = tryv(() =>
    typeof ClipboardItem === 'function' && ClipboardItem.supports ? CLIPBOARD.filter((t) => ClipboardItem.supports(t)) : null,
  )
  out.fullscreen = tryv(() => [
    document.fullscreenEnabled ?? null,
    document.webkitFullscreenEnabled ?? null,
    typeof video.webkitEnterFullscreen === 'function',
  ])
  out.picture_in_picture = tryv(() => [
    document.pictureInPictureEnabled ?? null,
    typeof video.webkitSupportsPresentationMode === 'function' ? video.webkitSupportsPresentationMode('picture-in-picture') : null,
  ])
  // refused at once: "not available on this device" on a desktop, "must be fullscreen" on Android
  out.orientation_lock = await limit(
    Promise.resolve().then(() => screen.orientation.lock('any')),
    1500,
  ).then(() => (screen.orientation.unlock(), 'locked'), errText)
  out.apple_pay_version = tryv(() => {
    const S = globalThis.ApplePaySession
    if (!S || typeof S.supportsVersion !== 'function') return null
    let max = 0
    for (let v = 1; v <= 40; v++) if (S.supportsVersion(v)) max = v
    return max
  })
  out.webauthn_extensions = await limit(
    Promise.resolve().then(() => PublicKeyCredential.getClientCapabilities()),
    1500,
  ).then(
    (c) =>
      Object.keys(c)
        .filter((k) => k.startsWith('extension:') && c[k])
        .sort(),
    () => null,
  )
  out.can_share = tryv(() =>
    navigator.canShare
      ? [
          ['a.png', 'image/png'],
          ['a.heic', 'image/heic'],
          ['a.pdf', 'application/pdf'],
          ['a.zip', 'application/zip'],
          ['a.txt', 'text/plain'],
          ['a.exe', 'application/x-msdownload'],
          ['a.webm', 'video/webm'],
          ['a.apk', 'application/vnd.android.package-archive'],
        ]
          .filter(([n, type]) => navigator.canShare({ files: [new File(['x'], n, { type })] }))
          .map(([, t]) => t)
      : null,
  )
  out.timezone_offsets = tryv(() => [1900, 1945, 1970, 2000, 2026].map((y) => new Date(Date.UTC(y, 6, 1)).getTimezoneOffset()))
  return out
}

/** The headers of a request per destination, in the order the browser sent them, as this page's server saw them; and
 *  those of the navigation that opened the page. */
export async function requestHeaders(base) {
  if (!base) return undefined
  const id = [...crypto.getRandomValues(new Uint8Array(16))].map((v) => v.toString(16).padStart(2, '0')).join('')
  const u = (d) => `${base}?id=${id}&d=${d}`
  const load = (tag, set, into = document.body) => {
    const e = document.createElement(tag)
    const done = new Promise((ok) => (e.onload = e.onerror = ok))
    set(e)
    into.append(e)
    return Promise.race([done, sleep(2500)]).finally(() => e.remove())
  }
  const hidden = (e) => (e.style.display = 'none')
  const opened = (make, close) =>
    new Promise((ok) => {
      try {
        const x = make()
        x.onerror = ok
        setTimeout(ok, 1500)
        return void Promise.resolve()
          .then(() => sleep(1500))
          .then(() => close(x))
      } catch {
        ok()
      }
    })
  // `more`: '', or what else the request carries. This page sends no Referer by itself and has no cookies.
  const common = (more) => {
    const referrerPolicy = /referer|both/.test(more) ? 'unsafe-url' : 'no-referrer'
    const el = (tag, set, into) => load(tag, (e) => ((e.referrerPolicy = referrerPolicy), set(e)), into)
    return [
      el('img', (e) => (hidden(e), (e.src = u('image' + more)))),
      el('link', (e) => ((e.rel = 'stylesheet'), (e.href = u('style' + more))), document.head),
      el('script', (e) => (e.src = u('script' + more)), document.head),
      el('script', (e) => ((e.type = 'module'), (e.src = u('module' + more))), document.head),
      el('iframe', (e) => (hidden(e), (e.src = u('iframe' + more)))),
      el('link', (e) => ((e.rel = 'preload'), (e.as = 'font'), (e.crossOrigin = 'anonymous'), (e.href = u('font' + more))), document.head),
      fetch(u('fetch' + more), { referrerPolicy }).catch(() => null),
      fetch(u('post' + more), { method: 'POST', body: '{}', headers: { 'Content-Type': 'application/json' }, referrerPolicy }).catch(() => null),
    ]
  }
  const all = Promise.all([
    ...common(''),
    Promise.race([
      new Promise((ok) => {
        const v = document.createElement('video')
        v.onerror = ok
        v.src = u('video')
        v.load()
      }),
      sleep(2500),
    ]),
    new Promise((ok) => {
      const x = new XMLHttpRequest()
      x.open('GET', u('xhr'))
      x.onloadend = ok
      x.send()
    }),
    opened(
      () => new Worker(u('worker')),
      (w) => w.terminate(),
    ),
    opened(
      () => new EventSource(u('eventsource')),
      (s) => s.close(),
    ),
  ])
  await Promise.race([all, sleep(9000)]) // a request that never ends is missing from the report, not the report itself
  // most requests on the web carry a Referer, a cookie or both, and in some browsers the order of all names follows
  const cookie = (v) => (document.cookie = `lds=1; path=${new URL(base, document.baseURI).pathname}; samesite=lax; max-age=${v}`)
  for (const more of ['-referer', '-cookie', '-both']) {
    if (more === '-cookie') tryv(() => cookie(60))
    await Promise.race([Promise.all(common(more)), sleep(3000)])
  }
  tryv(() => cookie(0))
  const beacon = !!navigator.sendBeacon && navigator.sendBeacon(u('beacon'), 'x')
  const report = (more) =>
    limit(
      fetch(`${base}?report=${id}${more}`, { cache: 'no-store' }).then((a) => a.json()),
      4000,
    )
  // a beacon is queued: it can arrive after the question for the report
  const t0 = performance.now()
  while (beacon && performance.now() - t0 < 4000 && !(await report('')).requests.beacon) await sleep(300)
  const seen = await report('&done=1')
  const nav = document.querySelector('meta[name="lds-navigation"]')
  return { navigation: nav ? JSON.parse(nav.content) : null, ...seen }
}

/** Where the time of loading this page went: a proxy or tunnel shows in the ratio of the TCP, TLS and answer times. */
export function loadTiming() {
  const pick = (e) =>
    e &&
    Object.fromEntries(
      [
        'nextHopProtocol',
        'startTime',
        'domainLookupStart',
        'domainLookupEnd',
        'connectStart',
        'secureConnectionStart',
        'connectEnd',
        'requestStart',
        'firstInterimResponseStart',
        'responseStart',
        'responseEnd',
        'domInteractive',
        'domContentLoadedEventEnd',
        'loadEventEnd',
        'transferSize',
        'encodedBodySize',
        'type',
        'deliveryType',
      ]
        .filter((k) => e[k] !== undefined)
        .map((k) => [k, typeof e[k] === 'number' ? Math.round(e[k] * 10) / 10 : e[k]]),
    )
  const nav = performance.getEntriesByType('navigation')[0]
  const paint = Object.fromEntries(performance.getEntriesByType('paint').map((e) => [e.name, Math.round(e.startTime * 10) / 10]))
  return nav ? { navigation: pick(nav), paint } : null
}

/** The fonts the system picks for the same characters per language (ink boxes: every CJK glyph is as wide as another),
 *  and Apple's text roles, whose sizes follow the system's text size. */
export function languageFonts() {
  const c = document.createElement('canvas')
  const host = document.createElement('div')
  host.style.cssText = 'position:absolute;left:-9999px;top:0'
  host.append(c)
  document.body.append(host)
  try {
    const g = c.getContext('2d')
    if (!g) return undefined
    const out = {}
    for (const lang of ['', 'ja', 'zh-Hans', 'zh-Hant', 'zh-HK', 'ko', 'ur', 'sr']) {
      c.lang = lang
      if ('lang' in g) g.lang = lang || 'inherit'
      const rows = {}
      for (const family of ['sans-serif', 'serif', 'system-ui', 'monospace', 'cursive', 'fantasy']) {
        g.font = `100px ${family}`
        rows[family] = [...'骨直令あ한'].concat('گھڑی', 'бгд').map((t) => {
          const m = g.measureText(t)
          return [m.width, m.actualBoundingBoxLeft, m.actualBoundingBoxRight, m.actualBoundingBoxAscent, m.actualBoundingBoxDescent].map(
            (v) => Math.round(v * 100) / 100,
          )
        })
      }
      out[lang || 'none'] = rows
    }
    out.roles = {}
    for (const role of [
      'body',
      'headline',
      'subheadline',
      'caption1',
      'caption2',
      'footnote',
      'short-body',
      'tall-body',
      'title0',
      'title1',
      'title2',
      'title3',
      'title4',
    ]) {
      const font = `-apple-system-${role}`
      if (!CSS.supports('font', font)) continue
      const e = document.createElement('span')
      e.style.font = font
      e.textContent = 'Hamburgefonstiv 0123'
      host.append(e)
      const s = getComputedStyle(e)
      out.roles[role] = [s.fontSize, s.fontWeight, s.lineHeight, Math.round(e.getBoundingClientRect().width * 100) / 100]
    }
    return out
  } finally {
    host.remove()
  }
}

/** enumerateDevices() before anything asked for the camera: what an ordinary page sees. No label or id is kept, only
 *  whether there is one. */
let early = null
export const readDevicesEarly = () => (early ??= guard(() => devicesNow('before the page asked for the camera'), 4000)) // a hidden tab gets no answer
async function devicesNow(phase) {
  if (!navigator.mediaDevices?.enumerateDevices) return undefined
  const state = async (name) =>
    navigator.permissions?.query({ name }).then(
      (p) => p.state,
      () => null,
    ) ?? null
  const permissions = { camera: await state('camera'), microphone: await state('microphone') }
  const groups = []
  const devices = (await navigator.mediaDevices.enumerateDevices()).map((d) => {
    if (d.groupId && !groups.includes(d.groupId)) groups.push(d.groupId)
    return { kind: d.kind, label: d.label !== '', id: d.deviceId !== '', group: d.groupId ? groups.indexOf(d.groupId) : null }
  })
  return { phase, permissions, devices }
}
export const devicesBefore = async () => (await early) ?? devicesNow('during the capture')

/** Every high-entropy Client Hint in a worker, a shared worker and a frame: an emulation that changes the page's alone
 *  shows here. */
export async function workerHints() {
  if (!navigator.userAgentData) return undefined
  const KEYS = ['architecture', 'bitness', 'formFactors', 'fullVersionList', 'model', 'platformVersion', 'uaFullVersion', 'wow64']
  const body = `const send = (p) => navigator.userAgentData ? navigator.userAgentData.getHighEntropyValues(${JSON.stringify(KEYS)}).then((v) => p.postMessage(v), (e) => p.postMessage({ error: String(e) })) : p.postMessage(null)
if ('onconnect' in self) onconnect = (e) => send(e.ports[0]); else send(self)`
  const url = URL.createObjectURL(new Blob([body], { type: 'text/javascript' }))
  const first = (port) =>
    limit(new Promise((ok, no) => ((port.onmessage = (e) => ok(e.data)), (port.onerror = () => no(new Error('failed'))))), 3000).catch((e) => ({
      error: errText(e),
    }))
  const frame = document.createElement('iframe')
  frame.style.display = 'none'
  let worker
  try {
    document.body.append(frame)
    worker = new Worker(url)
    const shared = typeof SharedWorker === 'function' ? new SharedWorker(url) : null
    // they answer by themselves: listened to before anything else is waited for
    const answers = [first(worker), shared ? first(shared.port) : null]
    const out = {
      page: await navigator.userAgentData.getHighEntropyValues(KEYS),
      frame: await limit(Promise.resolve(frame.contentWindow.navigator.userAgentData?.getHighEntropyValues(KEYS) ?? null), 3000).catch((e) => ({
        error: errText(e),
      })),
      worker: await answers[0],
      shared: await answers[1],
    }
    const page = JSON.stringify(out.page)
    return { ...out, same: Object.fromEntries(['frame', 'worker', 'shared'].map((k) => [k, out[k] && JSON.stringify(out[k]) === page])) }
  } finally {
    worker?.terminate()
    frame.remove()
    URL.revokeObjectURL(url)
  }
}

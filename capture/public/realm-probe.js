/* realm-probe.js: tampering checks for one JavaScript realm (a window, frame, or dedicated, shared or service worker).
   It knows no vendor. It reads HOW each fingerprint API is defined, from what an engine guarantees for its own native
   code: Function.prototype.toString text and name, own keys, property descriptors, receiver checks, error stacks
   (V8), and a fresh frame's pristine functions; and it reads the values that must agree between realms (navigator,
   Intl, WebGL in OffscreenCanvas, screen in windows). A JavaScript override (a stealth plugin, an extension, an
   antidetect browser's injected script) fails some of them; a native engine change passes them all.
   Defines globalThis.realmProbe(opts) -> Promise<JSON>; a worker answers a message with it. Plain script: a frame loads
   it with <script src>, a worker with its URL or a blob of this text. MIT, lds-capture. */
(() => {
  'use strict'
  const G = globalThis
  if (G.realmProbe) return
  const WIN = typeof Window === 'function' && G instanceof Window
  const kind = () => WIN ? (G === G.top ? 'top' : 'frame')
    : typeof ServiceWorkerGlobalScope === 'function' && G instanceof ServiceWorkerGlobalScope ? 'service'
    : typeof SharedWorkerGlobalScope === 'function' && G instanceof SharedWorkerGlobalScope ? 'shared' : 'dedicated'
  const FTS = Function.prototype.toString
  const hasOwn = (o, k) => Object.prototype.hasOwnProperty.call(o, k)
  const text = (f) => { try { return Reflect.apply(FTS, f, []) } catch (e) { return 'throws: ' + err(e) } }
  const err = (e) => String(e && e.message !== undefined ? e.message : e).slice(0, 200)
  // V8's stack lines ("    at f (url:1:2)") name every frame between a throw and its caller; other engines' do not
  const V8_STACK = /^\s+at /m.test(String(new Error('x').stack))
  const NATIVE = /^function ([^(]*)\(\) \{\s*\[native code\]\s*\}$/

  // [owner path, key, kind]: g getter, m method, c DOM constructor, b JavaScript builtin, B builtin constructor
  const NAV = WIN ? 'Navigator.prototype' : 'WorkerNavigator.prototype'
  const T = [
    ...['userAgent', 'appVersion', 'platform', 'vendor', 'hardwareConcurrency', 'deviceMemory', 'language', 'languages',
      'userAgentData', 'webdriver', 'maxTouchPoints', 'plugins', 'mimeTypes', 'pdfViewerEnabled', 'connection',
      'mediaDevices', 'doNotTrack', 'product', 'productSub', 'vendorSub', 'gpu'].map((k) => [NAV, k, 'g']),
    [NAV, 'getBattery', 'm'],
    ['NavigatorUAData.prototype', 'getHighEntropyValues', 'm'], ['NavigatorUAData.prototype', 'brands', 'g'],
    ['NavigatorUAData.prototype', 'mobile', 'g'], ['NavigatorUAData.prototype', 'platform', 'g'], ['NavigatorUAData.prototype', 'toJSON', 'm'],
    ...['width', 'height', 'availWidth', 'availHeight', 'availLeft', 'availTop', 'colorDepth', 'pixelDepth', 'orientation'].map((k) => ['Screen.prototype', k, 'g']),
    ...['devicePixelRatio', 'innerWidth', 'innerHeight', 'outerWidth', 'outerHeight', 'screenX', 'screenY', 'screen'].map((k) => ['Window', k, 'g']),
    ['Window', 'matchMedia', 'm'], ['Window', 'getComputedStyle', 'm'],
    ['Intl.DateTimeFormat.prototype', 'resolvedOptions', 'b'], ['Intl.DateTimeFormat.prototype', 'formatToParts', 'b'],
    ['Date.prototype', 'getTimezoneOffset', 'b'], ['Date.prototype', 'toString', 'b'], ['Date', 'now', 'b'],
    ['Function.prototype', 'toString', 'b'], ['Object', 'getOwnPropertyDescriptor', 'b'], ['Object', 'getOwnPropertyNames', 'b'],
    ['Object', 'defineProperty', 'b'], ['Reflect', 'get', 'b'], ['Reflect', 'apply', 'b'],
    ['Performance.prototype', 'now', 'm'],
    ...['WebGLRenderingContext.prototype', 'WebGL2RenderingContext.prototype'].flatMap((p) => [
      [p, 'getParameter', 'm'], [p, 'getExtension', 'm'], [p, 'getSupportedExtensions', 'm'],
      [p, 'getShaderPrecisionFormat', 'm'], [p, 'readPixels', 'm'], [p, 'getContextAttributes', 'm']]),
    ['HTMLCanvasElement.prototype', 'toDataURL', 'm'], ['HTMLCanvasElement.prototype', 'toBlob', 'm'], ['HTMLCanvasElement.prototype', 'getContext', 'm'],
    ...['getImageData', 'measureText', 'fillText', 'isPointInPath'].flatMap((k) => [
      ['CanvasRenderingContext2D.prototype', k, 'm'], ['OffscreenCanvasRenderingContext2D.prototype', k, 'm']]),
    ['OffscreenCanvas.prototype', 'convertToBlob', 'm'], ['OffscreenCanvas.prototype', 'getContext', 'm'],
    ['AudioBuffer.prototype', 'getChannelData', 'm'], ['AudioBuffer.prototype', 'copyFromChannel', 'm'],
    ['AnalyserNode.prototype', 'getFloatFrequencyData', 'm'], ['OfflineAudioContext.prototype', 'startRendering', 'm'],
    ['BaseAudioContext.prototype', 'createOscillator', 'm'], ['BaseAudioContext.prototype', 'sampleRate', 'g'],
    ['MediaDevices.prototype', 'enumerateDevices', 'm'], ['SpeechSynthesis.prototype', 'getVoices', 'm'],
    ['Element.prototype', 'getClientRects', 'm'], ['Element.prototype', 'getBoundingClientRect', 'm'],
    ['Range.prototype', 'getBoundingClientRect', 'm'], ['HTMLElement.prototype', 'offsetWidth', 'g'], ['HTMLElement.prototype', 'offsetHeight', 'g'],
    ['RTCPeerConnection.prototype', 'createOffer', 'm'], ['RTCPeerConnection.prototype', 'setLocalDescription', 'm'],
    ['RTCIceCandidate.prototype', 'candidate', 'g'], ['FontFaceSet.prototype', 'check', 'm'], ['Document.prototype', 'createElement', 'm'],
    ['HTMLIFrameElement.prototype', 'contentWindow', 'g'], ['Permissions.prototype', 'query', 'm'],
    ['HTMLMediaElement.prototype', 'canPlayType', 'm'],
    ...['RTCPeerConnection', 'OfflineAudioContext', 'AudioContext', 'Worker', 'SharedWorker', 'OffscreenCanvas', 'Image'].map((k) => ['', k, 'c']),
    ['', 'Date', 'B'], ['Intl', 'DateTimeFormat', 'B'], ['', 'Function', 'B'],
  ]
  const STATIC = new Set(['Object', 'Reflect', 'Date', 'Intl', ''])
  const resolve = (path) => path === '' ? G : path === 'Window' ? (WIN ? G : undefined) : path.split('.').reduce((o, k) => o == null ? o : o[k], G)

  // receivers: a member found on an instance itself (not on its prototype) was put there by a script
  const I = {}
  function instances() {
    const add = (k, f) => { try { const o = f(); if (o != null) I[k] = o } catch (e) { /* not in this realm */ } }
    add(NAV, () => navigator); add('NavigatorUAData.prototype', () => navigator.userAgentData)
    add('Performance.prototype', () => performance)
    if (!WIN) return
    add('Screen.prototype', () => screen); add('Document.prototype', () => document)
    add('MediaDevices.prototype', () => navigator.mediaDevices)
  }

  const shape = (d) => d && { get: !!d.get, set: !!d.set, writable: d.writable, enumerable: d.enumerable, configurable: d.configurable }
  function locate(o, key) { for (; o != null; o = Reflect.getPrototypeOf(o)) { const d = Reflect.getOwnPropertyDescriptor(o, key); if (d) return d } return null }
  /** a constructor check that never calls f: Reflect.construct checks IsConstructor(newTarget) first */
  const isCtor = (f) => { try { Reflect.construct(String, [], f); return true } catch (e) { return false } }
  function realmProbeInvoke(f, self, args) { return Reflect.apply(f, self, args) }
  /** V8 stack frames between the message and realmProbeInvoke: native code adds none, a JavaScript hook its own */
  function frames(e) {
    const lines = String(e && e.stack || '').split('\n'), i = lines.findIndex((l) => l.includes('realmProbeInvoke'))
    if (i < 0) return { marker: false, extra: 0 }
    return { marker: true, extra: lines.slice(1, i).filter((l) => /^\s+at /.test(l) && !/ \(<anonymous>\)$/.test(l)).length }
  }
  /** a promise-returning member rejects instead of throwing: the rejection counts */
  async function outcome(fn) {
    const info = (e) => ({ threw: true, typeError: e instanceof TypeError, ...frames(e) })
    try {
      const v = fn()
      if (v && typeof v.then === 'function') { try { await v; return { threw: false } } catch (e) { return info(e) } }
      return { threw: false }
    } catch (e) { return info(e) }
  }

  /** The flags of one target: what a native member never shows. */
  async function integrity(t) {
    const [path, key, k] = t, owner = resolve(path)
    if (owner == null) return null
    const d = locate(owner, key)
    if (!d) return null
    const f = d.get || (typeof d.value === 'function' ? d.value : null)
    const F = []
    if (!f) { if (k !== 'B' && k !== 'c') F.push('not-a-function'); return F }
    const ctorKind = k === 'c' || k === 'B', idl = k !== 'b' && k !== 'B'
    const t0 = text(f), m = NATIVE.exec(t0)
    let name
    try { name = f.name } catch (e) { name = null }
    if (!m) F.push('source-text') // its own source, or a Proxy's text without [native code]
    // JavaScriptCore writes a getter as "function userAgent()", V8 as "function get userAgent()"; V8 shows a Proxy as
    // "function () { [native code] }"
    else if (m[1].replace(/^[gs]et /, '') !== String(name).replace(/^[gs]et /, '')) F.push('text-name')
    if (typeof name !== 'string' || name.replace(/^get /, '') !== key) F.push('name')
    if (hasOwn(f, 'toString')) F.push('own-toString')
    try { if (f.toString() !== t0) F.push('toString-differs') } catch (e) { F.push('toString-throws') }
    if (!ctorKind && Reflect.getPrototypeOf(f) !== Function.prototype) F.push('foreign-proto')
    if (d.set && !NATIVE.test(text(d.set))) F.push('setter-text')
    if (ctorKind) { if (!isCtor(f)) F.push('not-constructible') }
    else {
      if (Reflect.ownKeys(f).map(String).sort().join() !== 'length,name') F.push('keys')
      if (isCtor(f)) F.push('constructible')
    }
    if (d.get && !(d.configurable && d.enumerable === idl)) F.push('descriptor')
    if ('value' in d && !(d.writable && d.configurable && (ctorKind ? !d.enumerable : d.enumerable === idl))) F.push('descriptor')
    const recv = I[path]
    if (recv != null && path !== 'Window' && hasOwn(recv, key)) F.push('instance-own')
    // a native member throws a TypeError of this realm on a receiver that is not its platform object; a hook that
    // returns its own value does not, and its frames show in a V8 stack
    if (!STATIC.has(path) && !ctorKind) {
      const r = await outcome(() => realmProbeInvoke(f, path === 'Window' ? {} : Object.create(owner), []))
      if (!r.threw) F.push('no-receiver-check')
      else if (V8_STACK && !r.marker) F.push('stack')
      else if (V8_STACK && r.extra) F.push('stack-frames')
      else if (!r.typeError) F.push('foreign-error')
    }
    if (k === 'c') { const r = await outcome(() => realmProbeInvoke(f, undefined, [])); if (!r.threw) F.push('callable') }
    return [...new Set(F)]
  }

  /** A canvas drawing (shapes, no text: workers have other font settings) read back, as an FNV-1a hash: noise or a
   *  hook that differs between realms changes it. */
  function canvasHash() {
    if (typeof OffscreenCanvas !== 'function') return undefined
    const g = new OffscreenCanvas(48, 24).getContext('2d', { willReadFrequently: true })
    if (!g) return null
    g.fillStyle = '#e8f0ff'; g.fillRect(0, 0, 48, 24)
    g.fillStyle = 'rgba(200, 40, 90, 0.8)'; g.beginPath(); g.arc(12, 12, 9.5, 0, Math.PI * 2); g.fill()
    g.strokeStyle = '#1060c0'; g.lineWidth = 2.5; g.beginPath(); g.moveTo(24, 4); g.bezierCurveTo(46, 1, 30, 23, 47, 20); g.stroke()
    let h = 0x811c9dc5
    for (const b of g.getImageData(0, 0, 48, 24).data) h = Math.imul(h ^ b, 16777619) >>> 0
    return h.toString(16)
  }

  /** Values that every realm of one browser reports the same; `opts.net`: the capture server's ./api/net, which answers
   *  with the headers this realm's request carried (a network override that misses workers shows there). */
  async function values(opts) {
    const v = {}, N = navigator
    const put = async (k, f) => { try { const x = await f(); if (x !== undefined) v[k] = x } catch (e) { v[k] = 'throws: ' + err(e) } }
    for (const k of ['userAgent', 'appVersion', 'platform', 'hardwareConcurrency', 'deviceMemory', 'language', 'webdriver'])
      await put('navigator.' + k, () => N[k])
    await put('navigator.languages', () => N.languages && [...N.languages])
    await put('uaData.brands', () => N.userAgentData && N.userAgentData.brands.map((b) => b.brand + ' ' + b.version).join(', '))
    await put('uaData.platform', () => N.userAgentData && N.userAgentData.platform)
    await put('uaData.mobile', () => N.userAgentData && N.userAgentData.mobile)
    await put('uaData.platformVersion', async () => N.userAgentData && (await N.userAgentData.getHighEntropyValues(['platformVersion'])).platformVersion)
    const dtf = Intl.DateTimeFormat().resolvedOptions()
    await put('intl.timeZone', () => dtf.timeZone); await put('intl.locale', () => dtf.locale)
    await put('date.offsets', () => [new Date(2026, 0, 1).getTimezoneOffset(), new Date(2026, 6, 1).getTimezoneOffset()].join(','))
    await put('intl.number', () => (1234567.891).toLocaleString())
    await put('webgl', () => {
      if (typeof OffscreenCanvas !== 'function') return undefined
      const gl = new OffscreenCanvas(8, 8).getContext('webgl')
      if (!gl) return null
      const dbg = gl.getExtension('WEBGL_debug_renderer_info')
      const out = dbg ? gl.getParameter(dbg.UNMASKED_VENDOR_WEBGL) + ' | ' + gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)
      const lose = gl.getExtension('WEBGL_lose_context'); if (lose) lose.loseContext()
      return out
    })
    if (WIN) {
      for (const k of ['width', 'height', 'availWidth', 'availHeight', 'colorDepth']) await put('screen.' + k, () => screen[k])
      await put('devicePixelRatio', () => G.devicePixelRatio)
      // a frame reports its top-level window's position
      await put('screenX', () => G.screenX); await put('screenY', () => G.screenY)
      // and its browser window's outer size, the device's pointer and the browser's plugins (antidetect sandbox frames
      // showed a desktop's)
      await put('screen.outer', () => G.outerWidth + 'x' + G.outerHeight)
      await put('pointer', () => ['fine', 'coarse', 'none'].find((p) => G.matchMedia('(pointer: ' + p + ')').matches) ?? '')
      await put('plugins', () => G.navigator.plugins?.length)
    }
    await put('canvas', canvasHash)
    // a text's width in a family every desktop and Android has (by alias): workers measure as the window does
    await put('text', () => {
      if (typeof OffscreenCanvas !== 'function') return undefined
      const g = new OffscreenCanvas(8, 8).getContext('2d')
      if (!g) return null
      g.font = '16px Arial'
      return g.measureText('Hamburgefonstiv 0123').width
    })
    if (opts && typeof opts.net === 'string' && typeof fetch === 'function') {
      await put('http', async () => {
        const r = await fetch(opts.net, { cache: 'no-store', credentials: 'omit' })
        const h = (await r.json()).headers || []
        const pick = (n) => { const x = h.find((p) => String(p[0]).toLowerCase() === n); return x ? String(x[1]) : null }
        // Client Hints go with the window's requests only (Chrome sends none from workers): the user agent and languages
        return ['user-agent', 'accept-language'].map((n) => n + ': ' + pick(n)).join('\n')
      })
    }
    return v
  }

  /** Window only: a fresh about:blank frame's own Function.prototype.toString applied to this realm's members. A
   *  hook that also patched this realm's toString shows its source there. */
  function crossRealmText() {
    if (!WIN || !document.body) return []
    const f = document.createElement('iframe')
    f.style.display = 'none'
    document.body.appendChild(f)
    try {
      const RFTS = f.contentWindow.Function.prototype.toString, out = []
      for (const [path, key] of T) {
        const owner = resolve(path), d = owner != null && locate(owner, key)
        const fn = d && (d.get || d.value)
        if (typeof fn !== 'function') continue
        let there
        try { there = Reflect.apply(RFTS, fn, []) } catch (e) { there = 'throws: ' + err(e) }
        if (there !== text(fn)) out.push(`${path || 'globalThis'}.${key}`)
      }
      return out
    } finally { f.remove() }
  }

  /** CSS media queries built from the JavaScript values must match in the CSS engine (window only). */
  function cssVsJs() {
    if (!WIN || !document.body) return []
    // ±1 px: a phone's CSS viewport is fractional (1080 px at DPR 2.625 is 411.43), innerWidth an integer; its height
    // follows the URL bar, so only widths are compared
    const near = (f, v) => `(min-${f}: ${v - 1}px) and (max-${f}: ${v + 1}px)`
    // (color) is bits per color component: colorDepth / 3 (24 → 8, 30 → 10); a depth not divisible by 3 matches nothing
    // Safari's innerWidth is the visual viewport: while the page is zoomed in, CSS sees innerWidth × the zoom
    const zoom = G.visualViewport && G.visualViewport.scale
    const widths = [...new Set([G.innerWidth, zoom && zoom !== 1 ? Math.round(G.innerWidth * zoom) : G.innerWidth])]
    const q = [near('device-width', screen.width), near('device-height', screen.height), `(resolution: ${G.devicePixelRatio}dppx)`, widths.map((w) => near('width', w)).join(', '), `(color: ${screen.colorDepth / 3})`]
    const el = document.createElement('div'), st = document.createElement('style')
    el.id = 'realm-probe-mq'
    st.textContent = q.map((m, i) => `@media ${m} { #realm-probe-mq { --q${i}: 1; } }`).join('\n')
    document.head.appendChild(st); document.body.appendChild(el)
    try {
      const cs = getComputedStyle(el)
      return q.filter((m, i) => cs.getPropertyValue('--q' + i).trim() !== '1' || !G.matchMedia(m).matches)
    } finally { st.remove(); el.remove() }
  }

  async function realmProbe(opts) {
    opts = opts || {}
    const t0 = Date.now(), out = { kind: kind(), flagged: {}, checked: 0 }
    instances()
    const limit = Error.stackTraceLimit
    Error.stackTraceLimit = 50 // a hook's frames must not push realmProbeInvoke out
    for (const t of T) {
      let flags
      try { flags = await integrity(t) } catch (e) { flags = ['probe-error: ' + err(e)] }
      if (flags === null) continue
      out.checked++
      if (flags.length) out.flagged[`${t[0] || 'globalThis'}.${t[1]}`] = flags
    }
    Error.stackTraceLimit = limit
    out.instanceOwn = [['navigator', G.navigator], ['screen', G.screen]].filter(([, o]) => o).flatMap(([n, o]) => Reflect.ownKeys(o).map((k) => n + '.' + String(k)))
    out.values = await values(opts)
    if (WIN) {
      out.crossRealmText = crossRealmText()
      out.cssMismatch = cssVsJs()
    }
    // a nested dedicated worker: a hook that only patched the realms it was injected into misses it
    if (opts.nested && typeof Worker === 'function') {
      out.nested = await new Promise((res) => {
        let w
        try { w = new Worker(opts.nested) } catch (e) { res({ error: err(e) }); return }
        const t = setTimeout(() => { w.terminate(); res({ error: 'no answer in 4 s' }) }, 4000)
        w.onmessage = (e) => { clearTimeout(t); w.terminate(); res(e.data) }
        w.onerror = (e) => { clearTimeout(t); w.terminate(); res({ error: err(e.message || 'worker error') }); e.preventDefault && e.preventDefault() }
        w.postMessage({})
      })
    }
    out.ms = Date.now() - t0
    return out
  }
  Object.defineProperty(G, 'realmProbe', { value: realmProbe, configurable: true, writable: true })

  // ---- worker hosts: a message runs the probe and answers with its result ----------------------------------------
  const run = (opts, reply) => realmProbe(opts).then(reply, (e) => reply({ kind: kind(), error: err(e) }))
  if (WIN) return
  if (kind() === 'shared') G.onconnect = (c) => { const p = c.ports[0]; p.onmessage = (m) => run(m.data, (r) => p.postMessage(r)) }
  else if (kind() === 'service') {
    G.addEventListener('install', () => G.skipWaiting())
    G.addEventListener('activate', (e) => e.waitUntil(G.clients.claim()))
    G.addEventListener('message', (e) => e.waitUntil(run(e.data, (r) => e.ports[0].postMessage(r))))
  } else G.onmessage = (m) => run(m.data, (r) => G.postMessage(r))
})()

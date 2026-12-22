// Page-side tests the analysis needs beyond the collectors (docs/SIGNALS.md): answers a native engine never gives
// (WebGL: GPU-10 to GPU-14), readback paths that must agree (NZ2, NZ3, NZ5, NZ6, NZ7, NZ9, NZ16), element geometry
// (NZ10, NZ11, NZ15, CNV-4), the cost of a hooked getter and the stack API (LIE-5, LIE-6), the WebP encoder (CNV-3)
// and Widevine's first message (DRM-1). Each runs once, after the three runs, on throwaway canvases, contexts and key
// sessions; nothing is stored.
import { withTimeout } from '../core/collect/catalog'

export interface WebglProbe {
  /** getParameter(UNMASKED_RENDERER_WEBGL) on a fresh context before getExtension: stock gives null */
  early: string | null
  /** getError() after a texture one texel above MAX_TEXTURE_SIZE: INVALID_VALUE (0x501) when enforced */
  over_limit_error: number
  /** extensions getSupportedExtensions() lists whose getExtension() is null */
  listed_null: string[]
  /** getExtension() returns the same object twice for every listed extension */
  same_object: boolean
  /** getParameter(UNMASKED_RENDERER_WEBGL) calls per ms (Chrome: about 8, it asks the GPU process) */
  rate: number | null
  /** a context with failIfMajorPerformanceCaveat was created (false: WebGL is software) */
  caveat: boolean
}
export interface Readback {
  /** pixels of a flat WebGL clear that read back other than cleared */
  flat_changed: number
  /** pixels where the PNG export, and drawImage into 2D, differ from readPixels */
  png_vs_read: number
  draw_vs_read: number
}
export interface CanvasPaths {
  /** pixels where a sub-rectangle read differs from the same pixels of a whole read */
  subrect_changed: number
  /** pixels where the same pixel-aligned drawing 64 px to the right differs */
  shift_changed: number
  /** pixels where an OffscreenCanvas differs from an element canvas with the same drawing; null: no OffscreenCanvas */
  offscreen_changed: number | null
  /** non-zero bytes of a cleared canvas */
  cleared_nonzero: number
}
export interface Geometry {
  /** getBoundingClientRect, getClientRects()[0] and IntersectionObserver's rect of one element disagree */
  rect_apis_differ: string[]
  /** the element's rect, set as 10.5, 20.25, 100.75 × 50.5 CSS px */
  rect: number[]
  /** measureText('') values that are not 0 */
  empty_metrics: string[]
  /** |canvas width − DOM width| of one text in one font, px */
  canvas_vs_dom: number | null
  /** DOM ÷ canvas width when two texts agree on it (a text-size setting scales all DOM text alike), else null */
  text_scale?: number | null
}
export interface Cost {
  /** median over rounds of (cost of navigator.userAgent) / (cost of navigator.onLine) */
  ratio: number | null
  prepare_stack_trace: boolean
  /** Error.stackTraceLimit (V8's default is 10, JavaScriptCore's 100), null when not a number */
  stack_trace_limit: number | null
}
export interface PageProbes {
  webgl: WebglProbe | null
  readback: Readback | null
  canvas: CanvasPaths | null
  geometry: Geometry | null
  /** samples of a known buffer played through AudioBufferSourceNode that come back changed */
  audio_replay: number | null
  cost: Cost | null
  /** canvas.toDataURL('image/webp') gives WebP (Safari gives PNG) */
  webp: boolean | null
  /** Widevine's first message (desktop Chromium under a Windows or macOS user agent; null elsewhere or when blocked) */
  widevine?: WidevineProbe | null
}
export interface WidevineProbe {
  /** SignedMessage type: 4 a service-certificate request (privacy mode: Google's VMP-signed Chrome, Edge), 1 a licence
   *  request with the client id in clear (a build without Google's VMP signature) */
  type: number | null
  /** the clear request's client_info: platform_name, architecture_name, model_name, widevine_cdm_version */
  client: Record<string, string>
}

const UNMASKED_RENDERER = 0x9246
const lose = (gl: WebGLRenderingContext | null) => gl?.getExtension('WEBGL_lose_context')?.loseContext()

function webgl(): WebglProbe | null {
  const gl = document.createElement('canvas').getContext('webgl')
  if (!gl) return null
  try {
    while (gl.getError() !== gl.NO_ERROR) { /* a fresh context's queue */ }
    const early = gl.getParameter(UNMASKED_RENDERER) as unknown
    gl.getError()
    const max = gl.getParameter(gl.MAX_TEXTURE_SIZE) as number
    const t = gl.createTexture()
    gl.bindTexture(gl.TEXTURE_2D, t)
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, max + 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, null)
    const overLimit = gl.getError()
    gl.deleteTexture(t)
    const listed = gl.getSupportedExtensions() ?? []
    const listedNull = listed.filter((n) => gl.getExtension(n) === null)
    const same = listed.every((n) => gl.getExtension(n) === gl.getExtension(n))
    const dbg = gl.getExtension('WEBGL_debug_renderer_info')
    let rate: number | null = null
    if (dbg) {
      const t0 = performance.now()
      let n = 0
      while (performance.now() - t0 < 20) {
        gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL)
        n++
      }
      rate = Math.round(n / (performance.now() - t0))
    }
    const caveatGl = document.createElement('canvas').getContext('webgl', { failIfMajorPerformanceCaveat: true })
    lose(caveatGl)
    return { early: early === null || early === undefined ? null : String(early), over_limit_error: overLimit, listed_null: listedNull,
      same_object: same, rate, caveat: caveatGl !== null }
  } finally {
    lose(gl)
  }
}

/** Pixels (RGBA groups) where a and b differ; `flipB`: b is bottom-up (readPixels) of a w×h image. */
function diff(a: ArrayLike<number>, b: ArrayLike<number>, w: number, h: number, flipB = false): number {
  let n = 0
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4
      const j = ((flipB ? h - 1 - y : y) * w + x) * 4
      if (a[i] !== b[j] || a[i + 1] !== b[j + 1] || a[i + 2] !== b[j + 2] || a[i + 3] !== b[j + 3]) n++
    }
  }
  return n
}

function ctx2d(w: number, h: number): CanvasRenderingContext2D | null {
  const c = document.createElement('canvas')
  c.width = w
  c.height = h
  return c.getContext('2d', { willReadFrequently: true })
}

/** A flat WebGL clear read with readPixels; then opaque scissored clears (no shader, exact bytes) read three ways. */
async function readback(): Promise<Readback | null> {
  const w = 32
  const c = document.createElement('canvas')
  c.width = c.height = w
  const gl = c.getContext('webgl', { preserveDrawingBuffer: true, antialias: false })
  if (!gl) return null
  try {
    gl.clearColor(51 / 255, 102 / 255, 153 / 255, 1)
    gl.clear(gl.COLOR_BUFFER_BIT)
    const flat = new Uint8Array(w * w * 4)
    gl.readPixels(0, 0, w, w, gl.RGBA, gl.UNSIGNED_BYTE, flat)
    let flatChanged = 0
    for (let p = 0; p < flat.length; p += 4) if (flat[p] !== 51 || flat[p + 1] !== 102 || flat[p + 2] !== 153 || flat[p + 3] !== 255) flatChanged++
    gl.enable(gl.SCISSOR_TEST)
    for (let i = 0; i < 64; i++) {
      const h = Math.imul(i + 7, 2654435761) >>> 0
      gl.scissor((i % 8) * 4, Math.floor(i / 8) * 4, 4, 4)
      gl.clearColor((h & 255) / 255, ((h >>> 8) & 255) / 255, ((h >>> 16) & 255) / 255, 1)
      gl.clear(gl.COLOR_BUFFER_BIT)
    }
    const read = new Uint8Array(w * w * 4)
    gl.readPixels(0, 0, w, w, gl.RGBA, gl.UNSIGNED_BYTE, read)
    const copy = ctx2d(w, w)
    const png = ctx2d(w, w)
    if (!copy || !png) return null
    copy.drawImage(c, 0, 0)
    const img = new Image()
    img.src = c.toDataURL('image/png')
    await img.decode()
    png.drawImage(img, 0, 0)
    return {
      flat_changed: flatChanged,
      png_vs_read: diff(png.getImageData(0, 0, w, w).data, read, w, w, true),
      draw_vs_read: diff(copy.getImageData(0, 0, w, w).data, read, w, w, true),
    }
  } finally {
    lose(gl)
  }
}

/** Shapes with anti-aliased edges and no text (fonts differ between canvases legitimately). */
function scene(g: CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D, x0: number): void {
  g.fillStyle = '#e8f0ff'
  g.fillRect(x0, 0, 64, 40)
  g.fillStyle = 'rgba(200, 40, 90, 0.8)'
  g.beginPath()
  g.arc(x0 + 20, 20, 14.5, 0, Math.PI * 2)
  g.fill()
  g.strokeStyle = '#1060c0'
  g.lineWidth = 2.5
  g.beginPath()
  g.moveTo(x0 + 34, 6)
  g.bezierCurveTo(x0 + 60, 2, x0 + 40, 38, x0 + 62, 34)
  g.stroke()
}

/** Translucent pixel-aligned rectangles: no edge to anti-alias. A curve's edges do change with its position in every
 *  engine (real Chrome 158: an arc moved by 64 px differs in 7 edge pixels, its points rounded in float at another
 *  magnitude), so only these can show noise keyed to the pixel's position. */
function aligned(g: CanvasRenderingContext2D, x0: number): void {
  for (let i = 0; i < 16; i++) {
    const h = Math.imul(i + 3, 2654435761) >>> 0
    g.fillStyle = `rgba(${h & 255}, ${(h >>> 8) & 255}, ${(h >>> 16) & 255}, ${(((h >>> 24) & 127) / 127) * 0.6 + 0.4})`
    g.fillRect(x0 + (i % 8) * 8, Math.floor(i / 8) * 20, 8, 20)
  }
}

function canvasPaths(): CanvasPaths | null {
  const g = ctx2d(128, 40)
  if (!g) return null
  scene(g, 0)
  const whole = g.getImageData(0, 0, 128, 40).data
  const sub = g.getImageData(10, 5, 40, 20).data
  let subChanged = 0
  for (let y = 0; y < 20; y++) {
    for (let x = 0; x < 40; x++) {
      const i = ((y + 5) * 128 + x + 10) * 4
      const j = (y * 40 + x) * 4
      if (whole[i] !== sub[j] || whole[i + 1] !== sub[j + 1] || whole[i + 2] !== sub[j + 2] || whole[i + 3] !== sub[j + 3]) subChanged++
    }
  }
  const left = g.getImageData(0, 0, 64, 40).data
  const s = ctx2d(128, 40)
  if (!s) return null
  aligned(s, 0)
  aligned(s, 64)
  const shift = diff(s.getImageData(0, 0, 64, 40).data, s.getImageData(64, 0, 64, 40).data, 64, 40)
  let offscreen: number | null = null
  if (typeof OffscreenCanvas === 'function') {
    const o = new OffscreenCanvas(64, 40).getContext('2d', { willReadFrequently: true })
    if (o) {
      scene(o, 0)
      offscreen = diff(o.getImageData(0, 0, 64, 40).data, left, 64, 40)
    }
  }
  const z = ctx2d(8, 8)
  let cleared = 0
  if (z) {
    z.fillStyle = '#336699'
    z.fillRect(0, 0, 8, 8)
    z.clearRect(0, 0, 8, 8)
    for (const b of z.getImageData(0, 0, 8, 8).data) if (b) cleared++
  }
  return { subrect_changed: subChanged, shift_changed: shift, offscreen_changed: offscreen, cleared_nonzero: cleared }
}

async function geometry(): Promise<Geometry | null> {
  if (!document.body) return null
  const el = document.createElement('div')
  el.setAttribute('aria-hidden', 'true')
  el.style.cssText = 'position:fixed;left:10.5px;top:20.25px;width:100.75px;height:50.5px;margin:0;padding:0;border:0;visibility:hidden;pointer-events:none'
  const span = document.createElement('span')
  span.setAttribute('aria-hidden', 'true')
  span.style.cssText = 'position:fixed;left:0;top:0;white-space:nowrap;font:16px serif;visibility:hidden;pointer-events:none'
  const text = 'Hamburgefonstiv 0123'
  span.textContent = text
  const span2 = span.cloneNode() as HTMLSpanElement
  const text2 = 'WWWW iiii 7777'
  span2.textContent = text2
  document.body.append(el, span, span2)
  try {
    const r = el.getBoundingClientRect()
    const list = el.getClientRects()[0]
    const io = await new Promise<DOMRectReadOnly | null>((resolve) => {
      if (typeof IntersectionObserver !== 'function') return resolve(null)
      const o = new IntersectionObserver((entries) => (o.disconnect(), resolve(entries[0]?.boundingClientRect ?? null)))
      o.observe(el)
      setTimeout(() => (o.disconnect(), resolve(null)), 1000)
    })
    const box = (b: DOMRectReadOnly | undefined | null) => (b ? [b.x, b.y, b.width, b.height] : null)
    const base = box(r)!
    const differ = ([['getClientRects', box(list)], ['IntersectionObserver', box(io)]] as const)
      .filter(([, b]) => b && b.some((n, i) => n !== base[i])).map(([n]) => n)
    const g = ctx2d(8, 8)
    let empty: string[] = []
    let canvasVsDom: number | null = null
    let scale: number | null = null
    if (g) {
      g.font = '16px serif'
      const m = g.measureText('')
      empty = (['width', 'actualBoundingBoxLeft', 'actualBoundingBoxRight', 'actualBoundingBoxAscent', 'actualBoundingBoxDescent'] as const)
        .filter((k) => typeof m[k] === 'number' && m[k] !== 0)
      const w1 = g.measureText(text).width
      const d1 = span.getBoundingClientRect().width
      canvasVsDom = Math.abs(w1 - d1)
      const r1 = d1 / w1
      const r2 = span2.getBoundingClientRect().width / g.measureText(text2).width
      scale = Math.abs(r1 - r2) < 0.002 ? r1 : null
    }
    return { rect_apis_differ: differ, rect: base, empty_metrics: empty, canvas_vs_dom: canvasVsDom, text_scale: scale }
  } finally {
    el.remove()
    span.remove()
    span2.remove()
  }
}

async function audioReplay(): Promise<number | null> {
  const OAC = (window as unknown as { OfflineAudioContext?: typeof OfflineAudioContext }).OfflineAudioContext
  if (!OAC) return null
  const ctx = new OAC(1, 256, 44100)
  const buf = ctx.createBuffer(1, 256, 44100)
  const want = Float32Array.from({ length: 256 }, (_, i) => Math.sin(i * 0.731) / 3) // low mantissa bits set
  buf.copyToChannel(want, 0)
  const src = ctx.createBufferSource()
  src.buffer = buf
  src.connect(ctx.destination)
  src.start()
  const got = (await ctx.startRendering()).getChannelData(0)
  let changed = 0
  for (let i = 0; i < 256; i++) if (got[i] !== want[i]) changed++
  return changed
}

function cost(): Cost {
  const n = navigator as unknown as Record<string, unknown>
  const time = (key: string, loops: number) => {
    const t0 = performance.now()
    let s = 0
    for (let i = 0; i < loops; i++) s += String(n[key]).length // the result is used: no dead-code removal
    return [performance.now() - t0, s] as const
  }
  // enough reads for a millisecond clock: an iPhone or a Mac reads 40000 in less than Safari's 1 ms step
  let loops = 40000
  while (time('onLine', loops)[0] < 12 && loops < 4e7) loops *= 2
  const ratios: number[] = []
  for (let round = 0; round < 5; round++) {
    const [ua] = time('userAgent', loops)
    const [on] = time('onLine', loops)
    if (on > 0) ratios.push(ua / on)
  }
  ratios.sort((a, b) => a - b)
  const E = Error as unknown as { prepareStackTrace?: unknown; stackTraceLimit?: unknown }
  return {
    ratio: ratios.length ? Math.round(ratios[ratios.length >> 1]! * 10) / 10 : null,
    prepare_stack_trace: E.prepareStackTrace !== undefined,
    stack_trace_limit: typeof E.stackTraceLimit === 'number' ? E.stackTraceLimit : null,
  }
}

// ---- Widevine's first message (DRM-1) ------------------------------------------------------------------------------
/** A protocol-buffer message as {field: [varint | bytes]}; null when it does not parse. */
export function protoFields(b: Uint8Array): Record<number, (number | Uint8Array)[]> | null {
  const out: Record<number, (number | Uint8Array)[]> = {}
  let i = 0
  const varint = () => {
    let n = 0
    for (let m = 1; m < 2 ** 53; m *= 128) {
      const x = b[i++]
      if (x === undefined) throw new Error('truncated')
      n += (x & 0x7f) * m
      if (x < 0x80) return n
    }
    throw new Error('varint')
  }
  try {
    while (i < b.length) {
      const key = varint()
      const wire = key % 8
      let v: number | Uint8Array
      if (wire === 0) v = varint()
      else if (wire === 2) {
        const len = varint() // before reading i: the length's own bytes move it
        const end = i + len
        if (end > b.length) return null
        v = b.subarray(i, end)
        i = end
      } else if (wire === 1 || wire === 5) { i += wire === 1 ? 8 : 4; continue } else return null
      ;(out[Math.floor(key / 8)] ??= []).push(v)
    }
  } catch {
    return null
  }
  return out
}
/** SignedMessage{1 type, 2 msg: LicenseRequest{1 client_id: ClientIdentification{3 client_info: {1 name, 2 value}}}} */
export function widevineMessage(m: Uint8Array): WidevineProbe {
  const bytes = (f: Record<number, (number | Uint8Array)[]> | null, n: number) => (f?.[n]?.[0] instanceof Uint8Array ? (f[n]![0] as Uint8Array) : null)
  const signed = protoFields(m)
  const type = typeof signed?.[1]?.[0] === 'number' ? (signed[1]![0] as number) : null
  const id = protoFields(bytes(protoFields(bytes(signed, 2) ?? new Uint8Array()), 1) ?? new Uint8Array())
  const client: Record<string, string> = {}
  const text = (u: Uint8Array | null) => (u && u.length <= 64 ? new TextDecoder().decode(u) : null)
  for (const nv of id?.[3] ?? []) {
    if (!(nv instanceof Uint8Array)) continue
    const f = protoFields(nv)
    const k = text(bytes(f, 1))
    const val = text(bytes(f, 2))
    if (k && val !== null && /^(platform_name|architecture_name|model_name|company_name|widevine_cdm_version)$/.test(k)) client[k] = val
  }
  return { type, client }
}
// a 'pssh' box for Widevine's system id with one key id: any key id makes the CDM speak first
const PSSH = new Uint8Array([0, 0, 0, 50, 0x70, 0x73, 0x73, 0x68, 0, 0, 0, 0, 0xed, 0xef, 0x8b, 0xa9, 0x79, 0xd6, 0x4a, 0xce, 0xa3, 0xc8,
  0x27, 0xdc, 0xd5, 0x1d, 0x21, 0xed, 0, 0, 0, 18, 0x12, 0x10, ...new Array<number>(16).fill(0x11)])
async function widevine(): Promise<WidevineProbe | null> {
  // desktop Chromium under a Windows or macOS user agent only: Android asks the person about protected content
  if (!('userAgentData' in navigator) || !/Windows NT|Macintosh/.test(navigator.userAgent) || /Android|Mobile/.test(navigator.userAgent)) return null
  const access = await navigator.requestMediaKeySystemAccess('com.widevine.alpha', [{ initDataTypes: ['cenc'],
    videoCapabilities: [{ contentType: 'video/mp4; codecs="avc1.42E01E"' }] }]).catch(() => null) // blocked protected content: nothing to read
  if (!access) return null
  const session = (await access.createMediaKeys()).createSession()
  try {
    const first = new Promise<ArrayBuffer | null>((done) => {
      session.addEventListener('message', (e) => done((e as MediaKeyMessageEvent).message), { once: true })
      setTimeout(() => done(null), 4000)
    })
    await session.generateRequest('cenc', PSSH)
    const m = await first
    return m ? widevineMessage(new Uint8Array(m)) : null
  } finally {
    void session.close().catch(() => {})
  }
}

export async function pageProbes(): Promise<PageProbes> {
  const safe = async <T>(f: () => T | Promise<T>): Promise<T | null> => {
    try {
      return await withTimeout(Promise.resolve().then(f), 15000)
    } catch {
      return null
    }
  }
  return {
    webgl: await safe(webgl),
    readback: await safe(readback),
    canvas: await safe(canvasPaths),
    geometry: await safe(geometry),
    audio_replay: await safe(audioReplay),
    cost: await safe(cost),
    webp: await safe(() => document.createElement('canvas').toDataURL('image/webp').startsWith('data:image/webp')),
    widevine: await safe(widevine),
  }
}

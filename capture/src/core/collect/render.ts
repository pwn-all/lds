// Engine output: fixed canvas, text and encoder recipes, each on a fresh default canvas read
// once (a page's canvas fingerprint), plus a known-answer image that shows whether the browser noises readouts.
import { none, ok, probe } from './catalog'
import type { Probes } from './catalog'
import type { Json } from '../types'

/** SHA-256 hex of a string; null without crypto.subtle (insecure context). */
export async function sha256(text: string): Promise<string | null> {
  if (!globalThis.crypto?.subtle) return null
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return [...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join('')
}

const NO_HASH = 'crypto.subtle needs a secure context (https or file)'

/** A 2D canvas; `cpu`: willReadFrequently, which Chromium draws on the CPU (Skia's raster code paths). */
function canvas2d(w: number, h: number, cpu = false): [HTMLCanvasElement, CanvasRenderingContext2D] | null {
  const c = document.createElement('canvas')
  c.width = w
  c.height = h
  const g = c.getContext('2d', cpu ? { willReadFrequently: true } : undefined)
  return g ? [c, g] : null
}

/** Gradients, multiply blending, arcs and an ellipse (sinf/cosf), a bezier stroke, a shadow, alpha. */
export function drawGeometry(cpu = false): HTMLCanvasElement | null {
  const cg = canvas2d(240, 120, cpu)
  if (!cg) return null
  const [c, g] = cg
  const lin = g.createLinearGradient(0, 0, 240, 120)
  lin.addColorStop(0, '#ff6a00')
  lin.addColorStop(1, '#2a6cff')
  g.fillStyle = lin
  g.fillRect(0, 0, 240, 120)
  g.globalCompositeOperation = 'multiply'
  for (const [x, color] of [[60, 'rgb(255,0,255)'], [120, 'rgb(0,255,255)'], [180, 'rgb(255,255,0)']] as const) {
    g.fillStyle = color
    g.beginPath()
    g.arc(x, 60, 50, 0, Math.PI * 2, true)
    g.closePath()
    g.fill()
  }
  g.globalCompositeOperation = 'source-over'
  const rad = g.createRadialGradient(120, 60, 5, 120, 60, 60)
  rad.addColorStop(0, 'rgba(255,255,255,0.8)')
  rad.addColorStop(1, 'rgba(0,0,0,0)')
  g.fillStyle = rad
  g.fillRect(0, 0, 240, 120)
  g.strokeStyle = 'rgba(20,40,60,0.7)'
  g.lineWidth = 3.5
  g.beginPath()
  g.moveTo(10, 110)
  g.bezierCurveTo(60, -30, 180, 170, 230, 10)
  g.stroke()
  g.beginPath()
  g.ellipse(120, 60, 100, 30, 0.3, 0.2, 5.9)
  g.stroke()
  g.globalAlpha = 0.5
  g.shadowColor = '#000'
  g.shadowBlur = 4
  g.fillStyle = '#3c3'
  g.fillRect(20, 20, 40, 30)
  return c
}

/** Latin, emoji, Greek, Cyrillic, CJK and Arabic in the generic families, a rotated line. */
function drawText(): HTMLCanvasElement | null {
  const cg = canvas2d(280, 72)
  if (!cg) return null
  const [c, g] = cg
  g.textBaseline = 'alphabetic'
  g.fillStyle = '#f60'
  g.fillRect(100, 1, 62, 20)
  g.fillStyle = '#069'
  g.font = '15px sans-serif'
  g.fillText('Cwm fjordbank glyphs vext quiz, \u{1F603}', 2, 18)
  g.fillStyle = 'rgba(102, 204, 0, 0.7)'
  g.font = 'italic 18px serif'
  g.fillText('Ωμέγα Жизнь 漢字 مرحبا', 4, 42)
  g.font = '13px monospace'
  g.rotate(0.05)
  g.fillText('0123456789 @#&% iIlL1', 6, 62)
  return c
}

async function exportHash(draw: () => HTMLCanvasElement | null, type?: string, quality?: number): Promise<unknown> {
  const c = draw()
  if (!c) return none('unsupported', 'no 2D canvas context')
  return (await sha256(c.toDataURL(type, quality))) ?? none('unavailable', NO_HASH)
}

/** An exact image: 1x1 opaque cells of distinct colours (no black), no two neighbours alike in any of the 8
 *  directions, so no pixel sits in a flat area (WebKit's CanvasNoiseInjection leaves flat areas alone). */
const PALETTE: [number, number, number][] = [
  [200, 30, 60], [30, 200, 90], [60, 90, 220], [220, 180, 40], [140, 40, 200], [40, 160, 160], [230, 120, 170], [100, 220, 30],
]
const cell = (x: number, y: number) => PALETTE[(x + 2 * y) % PALETTE.length]!

/** Draw the exact image with fillRect (the drawing path browsers noise), read it back twice. */
export function canvasNoise(): unknown {
  const cg = canvas2d(16, 16)
  if (!cg) return none('unsupported', 'no 2D canvas context')
  const g = cg[1]
  for (let y = 0; y < 16; y++) {
    for (let x = 0; x < 16; x++) {
      g.fillStyle = `rgb(${cell(x, y).join(',')})`
      g.fillRect(x, y, 1, 1)
    }
  }
  const a = g.getImageData(0, 0, 16, 16).data
  const b = g.getImageData(0, 0, 16, 16).data
  let changed = 0
  for (let i = 0; i < a.length; i++) {
    const p = i >> 2
    const want = i % 4 === 3 ? 255 : cell(p % 16, Math.floor(p / 16))[i % 4]
    if (a[i] !== want) changed++
  }
  const repeat = a.every((v, i) => v === b[i])
  return ok({ exact: changed === 0, changed, repeat_same: repeat },
    'opaque 1x1 fillRect cells read back with getImageData: every browser returns them exactly unless it noises readouts')
}

/** SHA-256 hex of bytes; null without crypto.subtle. */
async function sha256Bytes(bytes: Uint8ClampedArray): Promise<string | null> {
  if (!globalThis.crypto?.subtle) return null
  const d = await crypto.subtle.digest('SHA-256', Uint8Array.from(bytes))
  return [...new Uint8Array(d)].map((v) => v.toString(16).padStart(2, '0')).join('')
}

/** Multiply over every 8-bit value (lowp: each product rounded to 8 bits) and the modes that divide through a
 *  reciprocal estimate (color-dodge, color-burn, hue, luminosity) over a gradient. */
function drawBlend(): HTMLCanvasElement | null {
  const cg = canvas2d(256, 20, true)
  if (!cg) return null
  const [c, g] = cg
  const row = new ImageData(256, 4)
  for (let i = 0; i < 1024; i++) row.data.set([i % 256, i % 256, i % 256, 255], 4 * i)
  g.putImageData(row, 0, 0)
  g.globalCompositeOperation = 'multiply'
  g.fillStyle = 'rgb(100,203,17)'
  g.fillRect(0, 0, 256, 4)
  g.globalCompositeOperation = 'source-over'
  const base = g.createLinearGradient(0, 0, 256, 0)
  base.addColorStop(0, '#102030')
  base.addColorStop(1, '#f0e0d0')
  g.fillStyle = base
  g.fillRect(0, 4, 256, 16)
  for (const [mode, y] of [['color-dodge', 4], ['color-burn', 8], ['hue', 12], ['luminosity', 16]] as const) {
    g.globalCompositeOperation = mode
    const s = g.createLinearGradient(0, 0, 0, 256)
    s.addColorStop(0, 'rgba(250, 40, 90, 0.8)')
    s.addColorStop(1, 'rgba(30, 200, 240, 0.6)')
    g.fillStyle = s
    g.fillRect(0, y, 256, 4)
  }
  return c
}

/** CPU raster: canvases Chromium draws on the CPU, where the CPU's code paths show (NEON on arm64,
 *  an x86-64 level elsewhere). readback: getImageData of translucent shapes under a hue blend. */
export async function canvasCpu(): Promise<unknown> {
  const geometry = drawGeometry(true), blend = drawBlend(), shapes = canvas2d(64, 64, true)
  if (!geometry || !blend || !shapes) return none('unsupported', 'no 2D canvas context')
  const g = shapes[1]
  g.globalAlpha = 0.37
  g.fillStyle = '#c83cdc'
  g.beginPath()
  g.arc(32, 32, 27, 0, Math.PI * 2)
  g.fill()
  g.fillStyle = 'rgba(30, 220, 90, 0.55)'
  g.fillRect(8, 20, 48, 20)
  // translucent solid fills and unpremultiplying compute alike on every CPU; a non-separable blend does not
  g.globalCompositeOperation = 'hue'
  const rad = g.createRadialGradient(24, 30, 2, 32, 32, 34)
  rad.addColorStop(0, 'rgba(255, 210, 40, 0.9)')
  rad.addColorStop(1, 'rgba(20, 60, 255, 0.4)')
  g.fillStyle = rad
  g.fillRect(0, 0, 64, 64)
  const out = {
    geometry: await sha256(geometry.toDataURL()),
    blend: await sha256(blend.toDataURL()),
    readback: await sha256Bytes(g.getImageData(0, 0, 64, 64).data),
  }
  return out.geometry === null ? none('unavailable', NO_HASH) : out
}

/** A hidden fixed box at the viewport's origin for layout probes; removed by the caller. */
function stage(): HTMLDivElement {
  const s = document.createElement('div')
  s.style.cssText = 'position:fixed;left:0;top:0;width:800px;height:600px;visibility:hidden;pointer-events:none;overflow:hidden'
  document.body.append(s)
  return s
}

// Transformed boxes (CreepJS's domrect module: rotations, skews, scales, 3D) and a text in each generic family
const BOXES = [
  'width:100px;height:50px;transform:rotate(17deg)',
  'width:100px;height:50px;transform:skew(12deg, 7deg)',
  'width:100px;height:50px;transform:scale(1.123, 0.877) rotate(-33deg)',
  'width:100px;height:50px;transform:matrix(1.1, 0.2, -0.3, 0.9, 7.3, 11.7)',
  'width:100px;height:50px;transform:perspective(400px) rotateX(23deg) rotateY(31deg)',
  'width:73.3px;height:41.7px;transform:translate(3.3px, 7.7px) rotate(45deg)',
  'width:100px;height:50px;border:2.5px solid;padding:3.3px;transform:rotate3d(1, 2, 3, 37deg)',
  'width:61.7px;height:23.1px;transform:rotate(0.1deg) scale(1.00001)',
]
const RECT_TEXT = 'Hamburgefonstiv 0123 Жж 永 \u{1F603}'
const rect = (r: DOMRect) => [r.x, r.y, r.width, r.height]

/** getBoundingClientRect (and getClientRects, a Range's rect for the text) of fixed elements, full floats. */
export function domRects(): Json {
  const s = stage()
  try {
    const boxes = BOXES.map((css, i) => {
      const d = document.createElement('div')
      d.style.cssText = `position:absolute;left:${20 + (i % 4) * 180}px;top:${30 + Math.floor(i / 4) * 160}px;${css}`
      s.append(d)
      return d
    })
    const texts = ['serif', 'sans-serif', 'monospace'].map((family, i) => {
      const t = document.createElement('span')
      t.style.cssText = `position:absolute;left:10px;top:${400 + i * 40}px;font:16px ${family};white-space:nowrap`
      t.textContent = RECT_TEXT
      s.append(t)
      return [family, t] as const
    })
    const range = document.createRange()
    return {
      boxes: boxes.map((d) => rect(d.getBoundingClientRect())),
      text: Object.fromEntries(texts.map(([family, t]) => {
        range.selectNodeContents(t)
        return [family, { element: rect(t.getBoundingClientRect()), client_rects: [...t.getClientRects()].map(rect),
          range: rect(range.getBoundingClientRect()) }]
      })),
    }
  } finally {
    s.remove()
  }
}

// Emoji of several Unicode versions and kinds (ZWJ sequences, flags, skin tones, keycaps), as CreepJS and
// Fingerprint's emoji box measure them: the emoji set of the OS, and its version, shows in their metrics
const EMOJI = [
  '☺️', '☂️', '☃️', '⛑️', '✌️', '❤️', '#️⃣',
  '\u{1F004}', '\u{1F0CF}', '\u{1F30D}', '\u{1F3A8}', '\u{1F600}', '\u{1F603}', '\u{1F642}', '\u{1F44B}\u{1F3FD}',
  '\u{1F44D}\u{1F3FF}', '\u{1F468}‍\u{1F469}‍\u{1F467}‍\u{1F466}', '\u{1F3F3}️‍\u{1F308}',
  '\u{1F3F4}‍☠️', '\u{1F441}️‍\u{1F5E8}️', '\u{1F1FA}\u{1F1F3}', '\u{1F1EA}\u{1F1FA}',
  '\u{1F3F4}\u{E0067}\u{E0062}\u{E0065}\u{E006E}\u{E0067}\u{E007F}', '\u{1F98A}', '\u{1F9D1}‍\u{1F9B0}',
  '\u{1F431}‍\u{1F464}', '❤️‍\u{1F525}', '\u{1F408}‍⬛', '\u{1FAE0}', '\u{1FAE8}',
  '\u{1FABF}', '\u{1FACE}', '\u{1FABC}', '\u{1F426}‍\u{1F525}', '\u{1F34B}‍\u{1F7E9}',
  '\u{1F642}‍↔️', '\u{1F9D1}‍\u{1F9D1}‍\u{1F9D2}', '\u{1FAE9}', '\u{1FAC6}', '\u{1FA89}',
]

/** Per emoji: canvas measureText [width, actualBoundingBox left/right/ascent/descent, fontBoundingBox ascent/descent],
 *  a DOM span's [width, height], SVG text's [getComputedTextLength, getBBox x, y, width, height]. */
export function emojiMetrics(): unknown {
  const cg = canvas2d(8, 8)
  if (!cg) return none('unsupported', 'no 2D canvas context')
  const g = cg[1]
  g.font = '32px sans-serif'
  const s = stage()
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  svg.setAttribute('width', '800')
  svg.setAttribute('height', '100')
  s.append(svg)
  try {
    const items = EMOJI.map((e) => {
      const span = document.createElement('span')
      span.style.cssText = 'position:absolute;left:0;top:0;font:32px sans-serif;white-space:nowrap;line-height:normal'
      span.textContent = e
      s.append(span)
      const text = document.createElementNS('http://www.w3.org/2000/svg', 'text')
      text.setAttribute('x', '0')
      text.setAttribute('y', '50')
      text.style.font = '32px sans-serif'
      text.textContent = e
      svg.append(text)
      return [e, span, text] as const
    })
    const out: Record<string, Json> = {}
    for (const [e, span, text] of items) {
      const m = g.measureText(e)
      const r = span.getBoundingClientRect()
      const b = text.getBBox()
      out[e] = {
        canvas: [m.width, m.actualBoundingBoxLeft, m.actualBoundingBoxRight, m.actualBoundingBoxAscent,
          m.actualBoundingBoxDescent, m.fontBoundingBoxAscent ?? null, m.fontBoundingBoxDescent ?? null],
        dom: [r.width, r.height],
        svg: [text.getComputedTextLength(), b.x, b.y, b.width, b.height],
      }
    }
    return out
  } finally {
    s.remove()
  }
}

// collector 1.18.0: the engine's own form controls in a blank frame (no page stylesheet), as its UA
// stylesheet and theme draw them: Android's chooser-only date and time fields and mobile theme, a desktop OS's widths,
// borders and colours
const CONTROLS: [string, string][] = [
  ['text', '<input type="text">'], ['date', '<input type="date">'], ['time', '<input type="time">'],
  ['datetime-local', '<input type="datetime-local">'], ['month', '<input type="month">'], ['week', '<input type="week">'],
  ['number', '<input type="number">'], ['search', '<input type="search">'], ['range', '<input type="range">'],
  ['checkbox', '<input type="checkbox">'], ['radio', '<input type="radio">'], ['color', '<input type="color">'],
  ['file', '<input type="file">'], ['select', '<select><option>Option</option></select>'],
  ['button', '<button>Button</button>'], ['textarea', '<textarea></textarea>'],
  ['progress', '<progress value="0.5"></progress>'], ['meter', '<meter value="0.5"></meter>'],
]
const CONTROL_STYLE = ['display', 'appearance', 'width', 'height', 'background-color', 'color', 'border-top-width',
  'border-top-style', 'border-top-color', 'border-top-left-radius', 'padding-top', 'padding-left', 'font-family',
  'font-size', 'line-height', 'vertical-align']

/** {control: {box: [width, height], <computed style>}} of each control in CONTROLS, in a frame with no stylesheet. */
export function formControls(): unknown {
  const f = document.createElement('iframe')
  f.style.cssText = 'position:fixed;left:0;top:0;display:block;width:600px;height:1200px;border:0;visibility:hidden'
  document.body.append(f)
  try {
    const w = f.contentWindow!
    const d = w.document
    d.open()
    d.write(`<!doctype html><html><head><meta name="viewport" content="width=device-width, initial-scale=1"></head><body>${
      CONTROLS.map(([, html]) => `<div>${html}</div>`).join('')}</body></html>`)
    d.close()
    // through the CSSOM, not a style attribute: a CSP without 'unsafe-inline' (LDS's LAN page) refuses the attribute
    d.documentElement.style.setProperty('-webkit-text-size-adjust', '100%')
    d.documentElement.style.setProperty('text-size-adjust', '100%')
    const out: Record<string, Json> = {}
    const rows = Array.from(d.body.children)
    for (const [i, [name]] of CONTROLS.entries()) {
      const el = rows[i]?.firstElementChild
      if (!el) return none('unavailable', `missing ${name} control`)
      const cs = w.getComputedStyle(el)
      const r = el.getBoundingClientRect()
      if (name === 'text' && (!r.width || !r.height)) return none('unavailable', 'no form control layout')
      const round = (x: number) => Math.round(x * 1000) / 1000
      const style = Object.fromEntries(CONTROL_STYLE.map((p) => [p, cs.getPropertyValue(p)]))
      if (!style.appearance) style.appearance = cs.getPropertyValue('-webkit-appearance')
      out[name] = { box: [round(r.width), round(r.height)], ...style }
    }
    return out
  } finally {
    f.remove()
  }
}

export function probes(): Probes<'render'> {
  return {
    canvas_geometry: probe('canvas 2D shapes → toDataURL() → SHA-256', () => exportHash(drawGeometry), 'measurement'),
    canvas_text: probe('canvas 2D text → toDataURL() → SHA-256', () => exportHash(drawText), 'measurement'),
    canvas_encoders: probe('canvas 2D shapes → toDataURL(image/webp|image/jpeg, 0.8) → SHA-256', async () => {
      const webp = drawGeometry()
      if (!webp) return none('unsupported', 'no 2D canvas context')
      const url = webp.toDataURL('image/webp', 0.8)
      // a browser without a WebP encoder (Safari) returns a PNG: no WebP bytes to compare
      const webpHash = url.startsWith('data:image/webp') ? await sha256(url) : null
      const jpeg = await exportHash(drawGeometry, 'image/jpeg', 0.8)
      if (typeof jpeg !== 'string') return jpeg
      return ok({ webp: webpHash, jpeg }, webpHash === null ? 'no WebP encoder: toDataURL returned image/png' : '')
    }, 'measurement'),
    text_metrics: probe('CanvasRenderingContext2D.measureText per generic family', () => {
      const cg = canvas2d(8, 8)
      if (!cg) return none('unsupported', 'no 2D canvas context')
      const g = cg[1]
      const out: Record<string, number[]> = {}
      for (const f of ['serif', 'sans-serif', 'monospace', 'system-ui', 'cursive', 'fantasy']) {
        g.font = `16px ${f}`
        const m = g.measureText('Hamburgefonstiv 0123 Жж 永 \u{1F603}')
        out[f] = [m.width, m.actualBoundingBoxAscent, m.actualBoundingBoxDescent, m.actualBoundingBoxLeft, m.actualBoundingBoxRight]
      }
      return out
    }, 'measurement'),
    // the text_metrics string's runs apart: which script's fallback differs (Android's cursive Жж)
    text_scripts: probe('CanvasRenderingContext2D.measureText per generic family and script run', () => {
      const cg = canvas2d(8, 8)
      if (!cg) return none('unsupported', 'no 2D canvas context')
      const g = cg[1]
      const out: Record<string, number[]> = {}
      for (const f of ['serif', 'sans-serif', 'monospace', 'system-ui', 'cursive', 'fantasy']) {
        g.font = `16px ${f}`
        out[f] = ['Hamburgefonstiv', '0123', 'Жж', '永', '\u{1F603}'].map((s) => g.measureText(s).width)
      }
      return out
    }, 'measurement'),
    canvas_noise: probe('canvas 2D exact image → getImageData() twice', canvasNoise, 'probe'),
    canvas_cpu: probe('canvas 2D willReadFrequently: shapes, blend modes → toDataURL(), getImageData() → SHA-256',
      canvasCpu, 'measurement'),
    dom_rects: probe('getBoundingClientRect / getClientRects of transformed boxes and a text per family', domRects,
      'measurement'),
    emoji_metrics: probe('measureText, a span\'s box and SVG getComputedTextLength/getBBox of 40 emoji', emojiMetrics,
      'measurement'),
    form_controls: probe('getComputedStyle and getBoundingClientRect of 18 default form controls in a blank frame',
      formControls, 'measurement'),
  }
}

// Pixels and geometry kept whole: a hash says that two devices differ, these say where.
import { errText, fnv, guard, limit, tryv } from './util.js'

/** The engine's native form controls and page text as pixels: an SVG image with a foreignObject drawn into a canvas (a data: URL,
 *  which no engine taints). PNG data URL. */
export async function nativeControls() {
  try {
    const html = [
      '<input type="checkbox" checked="checked"/><input type="checkbox"/><input type="radio" checked="checked"/><input type="radio"/>',
      '<button>Button</button> <input type="submit" disabled="disabled"/>',
      '<select><option>Option</option></select>',
      '<input type="text" value="Text 0123"/>',
      '<input type="range"/>',
      '<progress value="0.5"></progress> <meter value="0.5"></meter>',
      '<input type="date"/>',
      '<input type="color"/>',
      '<input type="file"/>',
      '<select size="3"><option>a</option><option selected="selected">b</option><option>c</option></select>',
      '<fieldset><legend>Legend</legend>Text <a href="#">link</a> <mark>mark</mark></fieldset>',
      '<textarea>abc</textarea>',
    ]
      .map((x) => `<div>${x}</div>`)
      .join('')
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="360" height="460"><foreignObject width="360" height="460"><body xmlns="http://www.w3.org/1999/xhtml">${html}</body></foreignObject></svg>`
    const img = new Image()
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg)
    await Promise.race([img.decode(), new Promise((_, j) => setTimeout(() => j(new Error('timeout')), 4000))])
    const c = document.createElement('canvas')
    c.width = 360
    c.height = 460
    const g = c.getContext('2d', { willReadFrequently: true })
    g.fillStyle = '#fff'
    g.fillRect(0, 0, 360, 460)
    g.drawImage(img, 0, 0)
    try {
      return { png: c.toDataURL('image/png') }
    } catch (e) {
      return { tainted: String(e.name) }
    }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

/** Glyph pixels per generic family on a transparent and on an opaque canvas (only an opaque one may use LCD text: ClearType,
 *  FreeType), as PNG data URLs, and how many pixels are coloured. */
export async function textPixels() {
  try {
    const out = {}
    for (const alpha of [true, false]) {
      const c = document.createElement('canvas')
      c.width = 300
      c.height = 150
      const g = c.getContext('2d', { alpha, willReadFrequently: true })
      if (!g) return null
      g.fillStyle = '#fff'
      g.fillRect(0, 0, 300, 150)
      g.fillStyle = '#000'
      g.textBaseline = 'alphabetic'
      let y = 16
      for (const f of ['sans-serif', 'serif', 'monospace', 'system-ui'])
        for (const s of [11, 16]) {
          g.font = `${s}px ${f}`
          g.fillText('Hgil&@ae Wm8 \u0416\u0436 \u6c38\u9aa8', 3.3, y)
          y += s + 5
        }
      const d = g.getImageData(0, 0, 300, 150).data
      let coloured = 0
      for (let i = 0; i < d.length; i += 4) if (d[i] !== d[i + 1] || d[i + 1] !== d[i + 2]) coloured++
      out[alpha ? 'alpha' : 'opaque'] = { coloured, png: c.toDataURL('image/png') }
    }
    return out
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

/** One cell of the sheet below, 64 x 64, clipped to it. */
const CELLS = {
  circle: (g) => (g.arc(31.3, 32.7, 27, 0, 7), g.fill()),
  small_arcs: (g) => {
    for (let i = 0; i < 36; i++) {
      g.beginPath()
      g.arc(5.3 + (i % 6) * 10.1, 5.2 + Math.floor(i / 6) * 10.1, 0.4 + i * 0.13, 0, 7)
      g.fill()
    }
  },
  ellipse: (g) => ((g.lineWidth = 3.5), g.ellipse(32, 32, 27, 11, 0.5, 0.2, 5.9), g.stroke()),
  fan: (g) => {
    for (let i = 0; i < 16; i++) {
      g.lineWidth = 0.25 + i * 0.2
      g.beginPath()
      g.moveTo(3, 3)
      g.lineTo(3 + 58 * Math.cos(i * 0.1047), 3 + 58 * Math.sin(i * 0.1047))
      g.stroke()
    }
  },
  joins: (g) =>
    ['miter', 'round', 'bevel'].forEach((j, i) => {
      g.lineWidth = 5
      g.lineJoin = j
      g.lineCap = ['butt', 'round', 'square'][i]
      g.beginPath()
      g.moveTo(8, 18 + i * 18)
      g.lineTo(30, 6 + i * 18)
      g.lineTo(54, 17.5 + i * 18)
      g.stroke()
    }),
  curve: (g) => ((g.lineWidth = 2.2), g.moveTo(3, 60), g.bezierCurveTo(14, -40, 50, 110, 61, 4), g.stroke()),
  dashes: (g) => ((g.lineWidth = 3), g.setLineDash([5.5, 2.5, 1, 2.5]), (g.lineDashOffset = 1.7), g.roundRect(6, 6, 52, 52, 14), g.stroke()),
  star: (g) => {
    for (let i = 0; i < 5; i++) g.lineTo(32 + 29 * Math.sin(i * 2.5133), 32 - 29 * Math.cos(i * 2.5133))
    g.fill('evenodd')
  },
  offset_rects: (g) => {
    for (let i = 0; i < 6; i++) g.fillRect(4 + i * 10 + i * 0.17, 4 + i * 0.31, 6.4, 50 + i * 0.37)
  },
  linear: (g) => gradient(g, g.createLinearGradient(3, 5, 60, 47)),
  radial: (g) => gradient(g, g.createRadialGradient(20, 24, 4, 32, 32, 34)),
  conic: (g) => gradient(g, g.createConicGradient(0.4, 30, 33)),
  shadow: (g) => ((g.shadowColor = '#a0f'), (g.shadowBlur = 7), (g.shadowOffsetX = 5), (g.shadowOffsetY = 3), g.fillRect(12, 12, 30, 30)),
  layers: (g) => {
    ;['multiply', 'screen', 'overlay', 'color-dodge', 'soft-light', 'hue', 'luminosity', 'xor'].forEach((m, i) => {
      g.globalCompositeOperation = m
      g.fillStyle = `hsla(${i * 45 + 10} 80% 50% / .7)`
      g.beginPath()
      g.arc(14 + (i % 4) * 12, 18 + (i >> 2) * 26, 13, 0, 7)
      g.fill()
    })
  },
  clip: (g) => (g.arc(32, 32, 25.5, 0, 7), g.clip(), g.rotate(0.3), g.fillRect(14, -4, 40, 50)),
  image_smaller: (g, img) => (g.drawImage(img, 0, 0, 23, 23), (g.imageSmoothingQuality = 'medium'), g.drawImage(img, 32, 0, 23, 23), (g.imageSmoothingQuality = 'high'), g.drawImage(img, 0, 32, 23, 23)),
  image_larger: (g, img) => (g.drawImage(img, 40, 40, 9, 9, 0, 0, 64, 64)),
  image_turned: (g, img) => (g.translate(32, 32), g.rotate(0.7), g.drawImage(img, -26, -26, 52, 52)),
  text: (g) => {
    g.font = '13px sans-serif'
    g.fillText('Hgil&@ae', 2.3, 14.6)
    g.font = '27px serif'
    g.fillText('Rag\u0416', 2.3, 40.4)
    g.rotate(0.2)
    g.font = '11px sans-serif'
    g.strokeText('Wm8 iI', 14, 46)
  },
  filter: (g) => (((g.filter = 'blur(2.5px) contrast(1.4)'), g.fillRect(16, 16, 30, 24))),
}
function gradient(g, paint) {
  ;['#f60', 'rgba(20,200,90,.6)', '#26f'].forEach((c, i) => paint.addColorStop(i / 2, c))
  g.fillStyle = paint
  g.fillRect(2, 2, 60, 60)
}
/** Twenty kinds of drawing, one canvas each kind in a cell of the sheet; the context's own raster draws all of them. */
function sheet(willReadFrequently) {
  const c = Object.assign(document.createElement('canvas'), { width: 320, height: 256 })
  const g = c.getContext('2d', willReadFrequently ? { willReadFrequently } : undefined)
  const img = Object.assign(document.createElement('canvas'), { width: 64, height: 64 })
  const h = img.getContext('2d', willReadFrequently ? { willReadFrequently } : undefined)
  for (let i = 0; i < 256; i++) {
    h.fillStyle = `hsl(${(i * 47) % 360} 70% ${30 + ((i * 29) % 50)}%)`
    h.fillRect((i % 16) * 4, (i >> 4) * 4, 4, 4)
  }
  Object.values(CELLS).forEach((draw, i) => {
    g.save()
    g.translate((i % 5) * 64, Math.floor(i / 5) * 64)
    g.beginPath()
    g.rect(0, 0, 64, 64)
    g.clip()
    g.fillStyle = '#147'
    g.strokeStyle = '#a31'
    g.beginPath()
    draw(g, img)
    g.restore()
  })
  return c
}
/** The pixels of a canvas as the GPU draws it (the default) and of the same drawing for a page that reads it often (the
 *  processor's): a browser without a GPU gives the same twice. `recipes`: the canvases whose hashes render.canvas_* are. */
export async function canvasPixels(recipes) {
  const out = { cells: Object.keys(CELLS) }
  for (const [name, draw] of Object.entries({ ...recipes, sheet, sheet_cpu: () => sheet(true) })) {
    const url = draw().toDataURL('image/png')
    out[name] = url.slice(url.indexOf(',') + 1)
  }
  return out
}

/** 2D canvas colour management: 64 sRGB colours read back from a Display-P3 canvas and from drawing one into the other
 *  (skcms, CoreGraphics/ColorSync, qcms). */
export async function colorConversion() {
  try {
    const mk = (cs) => {
      const c = document.createElement('canvas')
      c.width = 64
      c.height = 1
      return [c, c.getContext('2d', { colorSpace: cs, willReadFrequently: true })]
    }
    const [a, ga] = mk('srgb'),
      [b, gb] = mk('display-p3')
    if (!gb.getContextAttributes || gb.getContextAttributes().colorSpace !== 'display-p3') return { p3: false }
    const px = ga.createImageData(64, 1)
    for (let i = 0; i < 64; i++) px.data.set([(i * 83 + 5) & 255, (i * 151 + 40) & 255, (i * 29 + 90) & 255, 255], i * 4)
    ga.putImageData(px, 0, 0)
    gb.drawImage(a, 0, 0)
    const p3 = gb.getImageData(0, 0, 64, 1, { colorSpace: 'display-p3' }).data
    gb.putImageData(new ImageData(new Uint8ClampedArray(px.data), 64, 1, { colorSpace: 'display-p3' }), 0, 0)
    const back = gb.getImageData(0, 0, 64, 1, { colorSpace: 'srgb' }).data
    return { p3: true, srgb_to_p3: btoa(String.fromCharCode(...p3)), p3_to_srgb: btoa(String.fromCharCode(...back)) }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

// one 8 x 8 image per format (JPEG 2000: 32 x 32)
const IMAGES = {
  png: [
    'image/png',
    'iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAIAAABLbSncAAAACXBIWXMAAAABAAAAAQBPJcTWAAAAEUlEQVR4nGOw21ePFTEMLQkA9aRewfZIF3wAAAAASUVORK5CYII=',
  ],
  jpg: [
    'image/jpeg',
    '/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYxLjE5LjEwMQD/2wBDAAgEBAQEBAUFBQUFBQYGBgYGBgYGBgYGBgYHBwcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABMAAEBAAAAAAAAAAAAAAAAAAAABQEBAQAAAAAAAAAAAAAAAAAABAYQAQAAAAAAAAAAAAAAAAAAAAARAQAAAAAAAAAAAAAAAAAAAAD/wAARCAAIAAgDASIAAhEAAxEA/9oADAMBAAIRAxEAPwCmAKhH/9k=',
  ],
  bmp: [
    'image/bmp',
    'Qk32AAAAAAAAADYAAAAoAAAACAAAAAgAAAABABgAAAAAAMAAAAAAAAAAAAAAAAAAAAAAAAAAf74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+f74+',
  ],
  webp: ['image/webp', 'UklGRh4AAABXRUJQVlA4TBEAAAAvB8ABAAfQ4AI1sP+BiOh/AAA='],
  avif: [
    'image/avif',
    'AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUIAAAD5bWV0YQAAAAAAAAAvaGRscgAAAAAAAAAAcGljdAAAAAAAAAAAAAAAAFBpY3R1cmVIYW5kbGVyAAAAAA5waXRtAAAAAAABAAAAHmlsb2MAAAAARAAAAQABAAAAAQAAASEAAAAWAAAAKGlpbmYAAAAAAAEAAAAaaW5mZQIAAAAAAQAAYXYwMUNvbG9yAAAAAGppcHJwAAAAS2lwY28AAAAUaXNwZQAAAAAAAAAIAAAACAAAABBwaXhpAAAAAAMICAgAAAAMYXYxQ4EADAAAAAATY29scm5jbHgAAgACAAIAAAAAF2lwbWEAAAAAAAAAAQABBAECgwQAAAAebWRhdAoFGAi/bAIyDRoAAABQAAAAAK39fHY=',
  ],
  jxl: ['image/jxl', '/wpBBgATiAIAwAC1nyAAABUqo4wbvJzr+fJDh8W0jesMbbVtYQljs70wSEg4g42LTNwcv8YdBmREJQk='],
  tiff: [
    'image/tiff',
    'SUkqAPQAAAAXPr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Fz6+fz6+fz6+fz6+fz6+fz6+fz6+fz6+fxc+vn8+vn8+vn8+vn8+vn8+vn8+vn8+vn8XPr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Fz6+fz6+fz6+fz6+fz6+fz6+fz6+fz6+fxc+vn8+vn8+vn8+vn8+vn8+vn8+vn8+vn8XPr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Pr5/Fz6+fz6+fz6+fz6+fz6+fz6+fz6+fz6+fwgACAAIAEgAAAABAAAASAAAAAEAAABMYXZjNjEuMTkuMTAxAA4A/gAEAAEAAAAAAAAAAAEEAAEAAAAIAAAAAQEEAAEAAAAIAAAAAgEDAAMAAADQAAAAAwEDAAEAAAAFgAAABgEDAAEAAAACAAAAEQEEAAEAAAAIAAAAFQEDAAEAAAADAAAAFgEEAAEAAABHAQAAFwEEAAEAAADIAAAAGgEFAAEAAADWAAAAGwEFAAEAAADeAAAAKAEDAAEAAAACAAAAMQECAA4AAADmAAAAAAAAAA==',
  ],
  jp2: [
    'image/jp2',
    'AAAADGpQICANCocKAAAAFGZ0eXBqcDIgAAAAAGpwMiAAAAAtanAyaAAAABZpaGRyAAAAIAAAACAAAwgHAAAAAAAPY29scgEAAAAAABIAAAC7anAyY/9P/1EALwAAAAAAIAAAACAAAAAAAAAAAAAAAQAAAAEAAAAAAAAAAAAAAwcBAQcCAgcCAv9SAAwAAAABAAYCAgAA/1wAKSJ/IH7gfuB+oHbwdvB2wG8AbwBu4GdQZ1BnaFAFUAVQR1fTV9NXYv9kABEAAUxhdmM2MS4xOS4xMDH/kAAKAAAAAAAyAAH/k8H7AQAAZ8H7AQAGysf4AwgtfwAAAAAAAAAAAAAAAAAAAAAAAP/Z',
  ],
}

/** Which image types the browser would load (picture/source selection: nothing is fetched beyond data: URLs) and the pixels of
 *  a fixed 4:2:0 JPEG as decoded (libjpeg-turbo, Apple's and others' IDCT and chroma upsampling). */
export async function imageDecode() {
  const JPEG =
    'data:image/jpeg;base64,/9j/4AAQSkZJRgABAQAAAQABAAD/4gHYSUNDX1BST0ZJTEUAAQEAAAHIAAAAAAQwAABtbnRyUkdCIFhZWiAH4AABAAEAAAAAAABhY3NwAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAA9tYAAQAAAADTLQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAlkZXNjAAAA8AAAACRyWFlaAAABFAAAABRnWFlaAAABKAAAABRiWFlaAAABPAAAABR3dHB0AAABUAAAABRyVFJDAAABZAAAAChnVFJDAAABZAAAAChiVFJDAAABZAAAAChjcHJ0AAABjAAAADxtbHVjAAAAAAAAAAEAAAAMZW5VUwAAAAgAAAAcAHMAUgBHAEJYWVogAAAAAAAAb6IAADj1AAADkFhZWiAAAAAAAABimQAAt4UAABjaWFlaIAAAAAAAACSgAAAPhAAAts9YWVogAAAAAAAA9tYAAQAAAADTLXBhcmEAAAAAAAQAAAACZmYAAPKnAAANWQAAE9AAAApbAAAAAAAAAABtbHVjAAAAAAAAAAEAAAAMZW5VUwAAACAAAAAcAEcAbwBvAGcAbABlACAASQBuAGMALgAgADIAMAAxADb/2wBDAA0JCgsKCA0LCgsODg0PEyAVExISEyccHhcgLikxMC4pLSwzOko+MzZGNywtQFdBRkxOUlNSMj5aYVpQYEpRUk//2wBDAQ4ODhMREyYVFSZPNS01T09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT09PT0//wAARCAAYACgDASIAAhEBAxEB/8QAGQAAAgMBAAAAAAAAAAAAAAAAAAQCAwUG/8QAIBAAAQQCAwADAAAAAAAAAAAAAAEDBBECQRIhMaHh8P/EABcBAQEBAQAAAAAAAAAAAAAAAAUGAwf/xAAfEQAABgIDAQAAAAAAAAAAAAAAAQIDBBESIRMxQfD/2gAMAwEAAhEDEQA/AOIaicdJQ83FqqQ1G4ipSLiTbi1pDNcng+6GUeXYVbiUtoPNxFTpTTbiUnlljcTivWKDa5PB90FY8uxhtxar9QHQ4Ra19ASRnWsqDzc3QjhEVF8+PB7CLxXrHQAOtLUWVeDkzDitCrCIqasdwiVoAJBpxRZV5QoWHFaDrcStAACa3VJOiCbbisR//9k='
  try {
    const PNG = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
    const types = {}
    for (const t of [
      'image/avif',
      'image/heic',
      'image/heif',
      'image/jxl',
      'image/tiff',
      'image/jp2',
      'image/webp',
      'image/apng',
      'image/bmp',
      'image/x-icon',
      'image/svg+xml',
      'image/vnd.ms-photo',
      'application/pdf',
      'image/heic-sequence',
      'video/mp4',
    ]) {
      const p = document.createElement('picture'),
        s = document.createElement('source'),
        i = document.createElement('img')
      s.type = t
      s.srcset = PNG + '#s'
      p.append(s, i)
      i.src = PNG + '#i'
      await Promise.race([
        new Promise((r) => {
          i.onload = i.onerror = r
        }),
        new Promise((r) => setTimeout(r, 1000)),
      ])
      types[t] = i.currentSrc.endsWith('#s')
    }
    const decoded = {}
    for (const [k, [type, data]] of Object.entries(IMAGES)) {
      const bytes = Uint8Array.from(atob(data), (c) => c.charCodeAt(0))
      decoded[k] = await limit(createImageBitmap(new Blob([bytes], { type })), 2000).then((m) => {
        const r = [m.width, m.height]
        m.close()
        return r
      }, errText)
    }
    let decoder = null
    if (typeof ImageDecoder === 'function') {
      decoder = {}
      for (const t of [...Object.keys(types), 'image/png', 'image/jpeg', 'image/gif'])
        decoder[t] = await limit(ImageDecoder.isTypeSupported(t), 1000).catch(errText)
    }
    const img = new Image()
    img.src = JPEG
    await Promise.race([img.decode(), new Promise((_, j) => setTimeout(() => j(new Error('timeout')), 3000))])
    const c = document.createElement('canvas')
    c.width = img.width
    c.height = img.height
    const g = c.getContext('2d', { willReadFrequently: true })
    g.drawImage(img, 0, 0)
    const d = g.getImageData(0, 0, c.width, c.height).data,
      rgb = []
    for (let i = 0; i < d.length; i += 4) rgb.push(d[i], d[i + 1], d[i + 2])
    return { types, decoded, decoder, jpeg_rgb: btoa(String.fromCharCode(...rgb)) }
  } catch (e) {
    return { error: String(e).slice(0, 200) }
  }
}

const PATHS = {
  cubic: 'M10,80 C40,10 65,10 95,80 S150,150 180,80',
  quad: 'M10,80 Q52.5,10 95,80 T180,80',
  arc: 'M20,20 A30,50 30 1,0 100,100',
  arc_small: 'M0,0 A1e-3,1e-3 0 0,1 2e-3,0',
  circle: 'M100,50 A50,50 0 1,1 0,50 A50,50 0 1,1 100,50',
  huge: 'M0,0 C1e6,0 1e6,1e6 0,1e6',
  tiny_loop: 'M0,0 C100,0 0,0.001 100,0.001',
  line: 'M0,0 L3,4 L3.3333333,4.1',
}

/** The lengths, points and boxes the graphics library computes for curves. */
export function pathGeometry() {
  return guard(() => {
    const NS = 'http://www.w3.org/2000/svg'
    const svg = document.createElementNS(NS, 'svg')
    svg.setAttribute('width', '200')
    svg.setAttribute('height', '200')
    svg.style.position = 'absolute'
    svg.style.left = '-9999px'
    svg.style.top = '0'
    document.body.append(svg)
    const out = { path: {}, shapes: {}, canvas: {} }
    try {
      for (const [k, d] of Object.entries(PATHS)) {
        const p = document.createElementNS(NS, 'path')
        p.setAttribute('d', d)
        p.setAttribute('fill', 'none')
        p.setAttribute('stroke', 'black')
        p.setAttribute('stroke-width', '3')
        svg.append(p)
        out.path[k] = tryv(() => {
          const len = p.getTotalLength()
          const pt = (f) => {
            const q = p.getPointAtLength(len * f)
            return [q.x, q.y]
          }
          const b = p.getBBox()
          const sb = tryv(() => {
            const s = p.getBBox({ stroke: true })
            return [s.x, s.y, s.width, s.height]
          })
          return {
            length: len,
            at_third: pt(1 / 3),
            at_0_9: pt(0.9),
            bbox: [b.x, b.y, b.width, b.height],
            stroke_bbox: sb,
            in_stroke: tryv(() => {
              const q = svg.createSVGPoint()
              const m = p.getPointAtLength(len / 2)
              q.x = m.x + 1.4
              q.y = m.y
              return p.isPointInStroke(q)
            }),
          }
        })
        p.remove()
      }
      const mk = (tag, attrs) => {
        const e = document.createElementNS(NS, tag)
        for (const [a, v] of Object.entries(attrs)) e.setAttribute(a, v)
        svg.append(e)
        return e
      }
      const shapes = {
        circle: mk('circle', { cx: 50, cy: 50, r: 33.3 }),
        ellipse: mk('ellipse', { cx: 50, cy: 50, rx: 40.5, ry: 17.25 }),
        rrect: mk('rect', { x: 1, y: 1, width: 90, height: 60, rx: 13.7, ry: 7.1 }),
        poly: mk('polygon', { points: '0,0 10.1,0.3 5.5,9.9' }),
      }
      for (const [k, e] of Object.entries(shapes))
        out.shapes[k] = tryv(() => ({
          length: e.getTotalLength(),
          at: (() => {
            const q = e.getPointAtLength(e.getTotalLength() * 0.37)
            return [q.x, q.y]
          })(),
        }))
      const c = document.createElement('canvas').getContext('2d')
      if (c && typeof Path2D === 'function') {
        const p = new Path2D(PATHS.cubic)
        c.lineWidth = 3
        let bitsStroke = '',
          bitsFill = ''
        for (let y = 20; y < 140; y += 6)
          for (let x = 5; x < 185; x += 6) {
            bitsStroke += c.isPointInStroke(p, x + 0.37, y + 0.11) ? 1 : 0
            bitsFill += c.isPointInPath(p, x + 0.37, y + 0.11, 'evenodd') ? 1 : 0
          }
        out.canvas = {
          stroke_hits: fnv(bitsStroke),
          stroke_count: bitsStroke.split('1').length - 1,
          fill_hits: fnv(bitsFill),
          fill_count: bitsFill.split('1').length - 1,
        }
      }
    } finally {
      svg.remove()
    }
    return out
  }, 4000)
}

/** One fixed tile (no text, no curves) as the browser's JPEG and WebP encoders write it at four qualities: sampling,
 *  tables and chunks belong to the encoder. */
export function encodedImages() {
  const c = document.createElement('canvas')
  c.width = 33
  c.height = 17
  const g = c.getContext('2d', { alpha: false, willReadFrequently: true })
  if (!g) return undefined
  const t = g.createImageData(33, 17)
  for (let i = 0; i < 33 * 17; i++) t.data.set([(i * 7) & 255, (i * 13 + (i >> 5) * 40) & 255, (255 - i * 3) & 255, 255], i * 4)
  g.putImageData(t, 0, 0)
  const out = {}
  for (const type of ['image/jpeg', 'image/webp', 'image/avif']) {
    for (const q of [undefined, 0.8, 0.99, 1]) {
      const url = c.toDataURL(type, q)
      if (!url.startsWith(`data:${type}`)) {
        out[type] = null // written as PNG: no such encoder
        break
      }
      ;(out[type] ??= {})[q ?? 'default'] = url.slice(url.indexOf(',') + 1)
    }
  }
  return out
}

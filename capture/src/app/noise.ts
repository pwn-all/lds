// Known-answer tests through the export paths. Noise that is the same on every read (a per-profile or per-site seed:
// Brave, LDS's profile noise, Safari's protection) never shows as a change between runs; it shows when a drawing with
// a known result comes back different through getImageData() or toDataURL(), or a constant through an offline render.
import { withTimeout } from '../core/collect/catalog'

export interface ExportNoise {
  /** pixels of a known image that come back different, through getImageData() and through the PNG export (of 2048
   *  read); null: not measurable */
  canvas: { changed: number; max: number } | null
  /** the largest deviation of an offline-rendered ConstantSourceNode(0.1) from float32 0.1; null: not measurable */
  audio: number | null
}

/** A known 32×32 image whose every pixel differs from its neighbours (noise that spares flat areas still lands on
 *  it): put with putImageData, read back with getImageData and through toDataURL() → <img> → a second canvas. */
async function canvasRoundTrip(): Promise<ExportNoise['canvas']> {
  const w = 32
  const known = new Uint8ClampedArray(w * w * 4)
  for (let i = 0; i < w * w; i++) {
    const h = Math.imul(i + 1, 2654435761) >>> 0
    known.set([h & 255, (h >>> 8) & 255, (h >>> 16) & 255, 255], i * 4) // opaque: no premultiplication loss
  }
  const c = document.createElement('canvas')
  c.width = c.height = w
  const x = c.getContext('2d', { willReadFrequently: true })
  if (!x) return null
  x.putImageData(new ImageData(known, w, w), 0, 0)
  const img = new Image()
  img.src = c.toDataURL('image/png')
  await img.decode()
  const back = document.createElement('canvas')
  back.width = back.height = w
  const y = back.getContext('2d', { willReadFrequently: true })
  if (!y) return null
  y.drawImage(img, 0, 0)
  let changed = 0
  let max = 0
  for (const read of [x.getImageData(0, 0, w, w).data, y.getImageData(0, 0, w, w).data]) {
    for (let p = 0; p < read.length; p += 4) {
      let d = 0
      for (let k = 0; k < 4; k++) d = Math.max(d, Math.abs(read[p + k]! - known[p + k]!))
      if (d) changed++
      max = Math.max(max, d)
    }
  }
  return { changed, max }
}

async function audioConstant(): Promise<number | null> {
  const OAC = (window as unknown as { OfflineAudioContext?: typeof OfflineAudioContext }).OfflineAudioContext
  if (!OAC) return null
  const ctx = new OAC(1, 256, 44100)
  if (typeof ctx.createConstantSource !== 'function') return null
  const src = ctx.createConstantSource()
  src.offset.value = 0.1 // float32 0.1 has low mantissa bits set: noise that spares round values still lands on it
  src.connect(ctx.destination)
  src.start()
  const data = (await ctx.startRendering()).getChannelData(0)
  const want = Math.fround(0.1)
  let max = 0
  for (const v of data) max = Math.max(max, Math.abs(v - want))
  return max
}

export async function exportNoise(): Promise<ExportNoise> {
  const safe = async <T>(f: () => Promise<T>): Promise<T | null> => {
    try {
      return await withTimeout(Promise.resolve().then(f), 15000)
    } catch {
      return null
    }
  }
  return { canvas: await safe(canvasRoundTrip), audio: await safe(audioConstant) }
}

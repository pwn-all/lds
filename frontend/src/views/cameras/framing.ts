// Where the source lands in the camera's frame: the arithmetic of backend/lds/media/cameras/pipeline.py frame_filter
// (scale by fit and zoom, then the pan places it: -1 left/top edge, 0 centred, 1 right/bottom edge).
import type { CameraSettings } from '../../api/types'

export interface Placement {
  x: number
  y: number
  w: number
  h: number
}

type Framing = Pick<CameraSettings, 'width' | 'height' | 'fit' | 'zoom' | 'pan_x' | 'pan_y'>

/** The picture's box in camera pixels for a source of `iw` x `ih` (only its shape matters). */
export function place(iw: number, ih: number, s: Framing): Placement {
  let w = s.width * s.zoom
  let h = s.height * s.zoom
  if (s.fit !== 'stretch' && iw > 0 && ih > 0) {
    const k = (s.fit === 'contain' ? Math.min : Math.max)(s.width / iw, s.height / ih) * s.zoom
    w = iw * k
    h = ih * k
  }
  return { x: ((s.width - w) * (1 + s.pan_x)) / 2, y: ((s.height - h) * (1 + s.pan_y)) / 2, w, h }
}

/** The pan that moves the picture by `dx`, `dy` camera pixels from `p` (none along an axis it exactly fills). */
export function panBy(p: Placement, s: Framing, dx: number, dy: number): { pan_x: number; pan_y: number } {
  const clamp = (v: number) => Math.max(-1, Math.min(1, v))
  const free = (room: number, at: number, d: number, old: number) =>
    Math.abs(room) < 0.5 ? old : clamp((2 * (at + d)) / room - 1)
  return { pan_x: free(s.width - p.w, p.x, dx, s.pan_x), pan_y: free(s.height - p.h, p.y, dy, s.pan_y) }
}

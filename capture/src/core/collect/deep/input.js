// What the person's own hand does while the page is open, and what the motion sensors say: every sample, nothing asked.
import { sleep } from './util.js'

const r = (v, k = 1000) => (typeof v === 'number' ? Math.round(v * k) / k : null)
const MAX = 400
const input = { order: [], pointer: [], coalesced: [], raw: [], touch: [], wheel: [], predicted: 0 }
const push = (a, v) => {
  if (a.length < MAX) a.push(v)
}
const COLUMNS = {
  order: ['type', 'time_ms', 'trusted', 'button', 'buttons', 'detail', 'fires_touch'],
  pointer: [
    'type',
    'pointer',
    'time_ms',
    'x',
    'y',
    'width',
    'height',
    'pressure',
    'tilt_x',
    'tilt_y',
    'altitude',
    'azimuth',
    'twist',
    'id',
    'primary',
    'device',
  ],
  coalesced: ['time_ms', 'x', 'y', 'pressure'],
  touch: ['type', 'time_ms', 'x', 'y', 'radius_x', 'radius_y', 'rotation', 'force', 'identifier', 'touch_type'],
  wheel: ['time_ms', 'delta_x', 'delta_y', 'mode', 'wheel_delta_y', 'ctrl'],
}

// PointerEvent.persistentDeviceId names one pen for good: only which of this page's devices it was is kept (0: no id)
const pens = []
const pen = (id) => (typeof id !== 'number' ? null : !id ? 0 : (pens.includes(id) || pens.push(id), pens.indexOf(id) + 1))
function onPointer(e) {
  push(input.pointer, [
    e.type.slice(7),
    e.pointerType,
    r(e.timeStamp, 10),
    r(e.clientX),
    r(e.clientY),
    r(e.width),
    r(e.height),
    r(e.pressure, 1e6),
    e.tiltX || 0,
    e.tiltY || 0,
    r(e.altitudeAngle),
    r(e.azimuthAngle),
    e.twist || 0,
    e.pointerId,
    e.isPrimary,
    pen(e.persistentDeviceId),
  ])
  if (e.type === 'pointermove' && e.getCoalescedEvents) {
    for (const x of e.getCoalescedEvents()) push(input.coalesced, [r(x.timeStamp, 10), r(x.clientX), r(x.clientY), r(x.pressure, 1e6)])
  }
  if (e.getPredictedEvents) input.predicted += e.getPredictedEvents().length
}
function onTouch(e) {
  for (const x of e.changedTouches) {
    push(input.touch, [
      e.type.slice(5),
      r(e.timeStamp, 10),
      r(x.clientX),
      r(x.clientY),
      r(x.radiusX),
      r(x.radiusY),
      r(x.rotationAngle),
      r(x.force, 1e6),
      x.identifier,
      x.touchType ?? null,
    ])
  }
}
function onAny(e) {
  push(input.order, [
    e.type,
    r(e.timeStamp, 10),
    e.isTrusted,
    e.button ?? null,
    e.buttons ?? null,
    e.detail ?? null,
    e.sourceCapabilities ? e.sourceCapabilities.firesTouchEvents : null,
  ])
}
function onWheel(e) {
  push(input.wheel, [r(e.timeStamp, 10), r(e.deltaX), r(e.deltaY), e.deltaMode, e.wheelDeltaY ?? null, e.ctrlKey])
}
/** From page load: listeners only, passive (they delay nothing). */
export function watchInput() {
  const on = (types, f) => {
    for (const t of types) addEventListener(t, f, { capture: true, passive: true })
  }
  on(['pointerdown', 'pointermove', 'pointerup', 'pointercancel'], onPointer)
  on(['pointerrawupdate'], (e) => push(input.raw, r(e.timeStamp, 10)))
  on(['touchstart', 'touchmove', 'touchend', 'touchcancel'], onTouch)
  on(['wheel'], onWheel)
  // the order of one press: a finger's differs from a mouse's and from an emulated finger's
  on(['pointerdown', 'pointerup', 'pointercancel', 'touchstart', 'touchend', 'mousedown', 'mouseup', 'click', 'contextmenu'], onAny)
}
/** Every pointer, coalesced, touch and wheel sample since the page opened (positions on this page only; no keys). */
export function inputEvents() {
  if (!input.order.length && !input.pointer.length && !input.wheel.length) return null
  return { columns: COLUMNS, ...structuredClone(input) }
}

/** Raw motion samples: the sensor's step, noise and rate. An emulator gives constants. */
export async function motionSamples(ms = 1500) {
  if (typeof DeviceMotionEvent === 'undefined') return undefined
  const motion = []
  const orientation = []
  let interval = null
  const v = (o, ...k) => k.map((n) => (o && typeof o[n] === 'number' ? o[n] : null))
  const onMotion = (e) => {
    interval ??= e.interval ?? null
    push(motion, [
      r(e.timeStamp, 10),
      ...v(e.accelerationIncludingGravity, 'x', 'y', 'z'),
      ...v(e.acceleration, 'x', 'y', 'z'),
      ...v(e.rotationRate, 'alpha', 'beta', 'gamma'),
    ])
  }
  // the compass heading is the person's own direction: only whether there is one is kept
  const onOrientation = (e) => push(orientation, [r(e.timeStamp, 10), ...v(e, 'beta', 'gamma'), typeof e.alpha, typeof e.webkitCompassHeading])
  addEventListener('devicemotion', onMotion)
  addEventListener('deviceorientation', onOrientation)
  await sleep(ms)
  removeEventListener('devicemotion', onMotion)
  removeEventListener('deviceorientation', onOrientation)
  if (!motion.length && !orientation.length) return null
  return {
    interval,
    motion_columns: ['time_ms', 'gx', 'gy', 'gz', 'ax', 'ay', 'az', 'alpha', 'beta', 'gamma'],
    motion,
    orientation_columns: ['time_ms', 'beta', 'gamma', 'alpha', 'compass'],
    orientation,
  }
}
